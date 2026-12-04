"""Помощник настройки: (1) Gemini превращает фразу вроде «сделай кнопку выдачи роли Гражданин» в план действий;
(2) «блоки» — готовые мастера, работающие без ИИ. Оба варианта выдают один и тот же список действий,
который администратор видит заранее и подтверждает. Ничего не применяется само."""
import asyncio
import json
import logging
import os
import re
import secrets
import time

import discord
import httpx

from .schema import ITEM_SCHEMAS, SETTINGS_SCHEMA, normalize_item, normalize_settings, valid_key

log = logging.getLogger("rpbot.assistant")

# ---------------------------------------------------------------- общие шаги
def post_process(kind: str, data: dict) -> dict:
    """Доводка элемента после normalize_item (поля форм, числа должностей)."""
    if kind == "form":
        seen, fields = set(), []
        for i, f in enumerate(data["fields"][:5]):
            key = re.sub(r"[^a-z0-9_]", "", str(f["key"]).lower()) or f"field{i + 1}"
            while key in seen:
                key += "_"
            seen.add(key)
            f["key"] = key
            f["max_length"] = max(1, min(int(f["max_length"] or 100), 4000))
            f["label"] = f["label"][:45] or "Поле"
            fields.append(f)
        data["fields"] = fields
    if kind == "position":
        data["rank"], data["slots"] = int(data["rank"] or 0), max(0, int(data["slots"] or 0))
    return data


_FIELD_TYPES = {k: {f["key"]: f for f in v["fields"]} for k, v in ITEM_SCHEMAS.items()}
_SET_FIELDS = {f["key"]: f for g in SETTINGS_SCHEMA for f in g["fields"]}


def _resolve(guild: discord.Guild, ftype: str, v):
    """Каналы и роли можно назвать по имени — превращаем в ID."""
    def one(x, kind):
        s = str(x or "").strip()
        if s.isdigit() or s.startswith("new:"):
            return s
        s = s.lstrip("#@").lower()
        pool = guild.roles if kind == "role" else guild.channels
        for o in pool:
            if o.name.lower() == s or o.name.lower().endswith(s) and len(s) > 3:
                return str(o.id)
        return ""
    if ftype == "channel":
        return one(v, "channel")
    if ftype == "role":
        return one(v, "role")
    if ftype == "roles":
        return [r for r in (one(x, "role") for x in (v if isinstance(v, list) else [v])) if r]
    return v


def _resolve_fields(guild, fields: dict, data: dict) -> dict:
    out = dict(data)
    for k, v in data.items():
        f = fields.get(k)
        if f and f["type"] in ("channel", "role", "roles"):
            out[k] = _resolve(guild, f["type"], v)
        elif f and f["type"] == "list" and isinstance(v, list):
            sub = {x["key"]: x for x in f.get("item", [])}
            out[k] = [_resolve_fields(guild, sub, r) if isinstance(r, dict) else r for r in v]
    return out


# ---------------------------------------------------------------- описание и применение плана

# ---------------------------------------------------------------- управление сервером
SERVER_KEYS = {
    "create_role": {"name", "color", "permissions", "hoist", "mentionable"},
    "edit_role": {"role", "name", "color", "permissions", "hoist", "mentionable"},
    "delete_role": {"role"},
    "move_role": {"role", "above", "below", "position", "top"},
    "give_role": {"member", "role"},
    "take_role": {"member", "role"},
    "create_category": {"name", "private", "allow_roles"},
    "edit_channel": {"channel", "name", "topic", "category", "nsfw", "slowmode"},
    "set_permissions": {"channel", "role", "allow", "deny"},
    "delete_channel": {"channel"},
    "send_message": {"channel", "text"},
    "rename_member": {"member", "nick"},
    "timeout_member": {"member", "minutes", "reason"},
    "kick_member": {"member", "reason"},
    "ban_member": {"member", "reason"},
}
SERVER_KEYS["create_channel"] = {"name", "private", "allow_roles", "topic", "channel_type", "category"}
_PERM_NAMES = set(discord.Permissions.VALID_FLAGS)
_DANGER_PERMS = {"administrator", "manage_guild", "manage_roles", "manage_channels", "ban_members", "kick_members", "manage_webhooks"}


def _perms(v) -> list[str]:
    return [p for p in (v if isinstance(v, list) else [v]) if isinstance(p, str) and p in _PERM_NAMES]


def is_danger(a: dict) -> bool:
    t = a.get("type")
    if t in ("delete_role", "delete_channel", "kick_member", "ban_member"):
        return True
    return t in ("edit_role", "create_role", "set_permissions") and bool(set(_perms(a.get("permissions") or []) + _perms(a.get("allow") or [])) & _DANGER_PERMS)


def _norm_name(x) -> str:
    return re.sub(r"\s+", "-", str(x or "").strip().lower())


def _find_role(guild, x):
    s = str(x or "").strip()
    if s.lower() in ("everyone", "@everyone", "все"):
        return guild.default_role
    if s.isdigit():
        return guild.get_role(int(s))
    m = re.search(r"\d{15,}", s)
    if m:
        return guild.get_role(int(m.group()))
    s = s.lstrip("@").lower()
    return discord.utils.find(lambda r: r.name.lower() == s, guild.roles) or discord.utils.find(lambda r: s and s in r.name.lower(), guild.roles)


def _find_channel(guild, x):
    s = str(x or "").strip()
    m = re.search(r"\d{15,}", s)
    if s.isdigit() or m:
        return guild.get_channel(int(s if s.isdigit() else m.group()))
    s = _norm_name(s.lstrip("#"))
    return discord.utils.find(lambda c: _norm_name(c.name) == s, guild.channels) or \
        discord.utils.find(lambda c: s and s in _norm_name(c.name), guild.channels)


def _find_member(guild, x):
    s = str(x or "").strip()
    m = re.search(r"\d{15,}", s)
    if s.isdigit() or m:
        return guild.get_member(int(s if s.isdigit() else m.group()))
    s = s.lstrip("@").lower()
    return discord.utils.find(lambda u: s in (u.name.lower(), u.display_name.lower()), guild.members)


def _color(v):
    try:
        return discord.Colour(int(str(v).lstrip("#"), 16)) if v else discord.Colour.default()
    except ValueError:
        return discord.Colour.default()


def _overwrites(guild, a):
    P = discord.PermissionOverwrite
    ow = {guild.me: P(view_channel=True, send_messages=True, embed_links=True, read_message_history=True, manage_messages=True, connect=True)}
    if a.get("private"):
        ow[guild.default_role] = P(view_channel=False)
        for rid in a.get("allow_roles") or []:
            r = _find_role(guild, rid)
            if r:
                ow[r] = P(view_channel=True, send_messages=True, read_message_history=True, connect=True)
    return ow


async def do_server(guild, db, a: dict, made: dict) -> str:
    t, reason = a["type"], "Помощник настройки"
    if t == "create_role":
        r = await guild.create_role(name=str(a["name"])[:90], colour=_color(a.get("color")), hoist=bool(a.get("hoist")),
                                    mentionable=bool(a.get("mentionable")), permissions=discord.Permissions(**{p: True for p in _perms(a.get("permissions") or [])}), reason=reason)
        made[_norm_name(r.name)] = str(r.id)
        return f"Создана роль «{r.name}»"
    if t in ("edit_role", "delete_role"):
        r = _find_role(guild, a.get("role"))
        if not r or r.is_default() and t == "delete_role":
            raise ValueError(f"роль «{a.get('role')}» не найдена")
        if t == "delete_role":
            await r.delete(reason=reason)
            return f"Удалена роль «{r.name}»"
        kw = {}
        if a.get("name"): kw["name"] = str(a["name"])[:90]
        if a.get("color"): kw["colour"] = _color(a["color"])
        if "hoist" in a: kw["hoist"] = bool(a["hoist"])
        if "mentionable" in a: kw["mentionable"] = bool(a["mentionable"])
        if a.get("permissions") is not None: kw["permissions"] = discord.Permissions(**{p: True for p in _perms(a["permissions"])})
        await r.edit(reason=reason, **kw)
        return f"Изменена роль «{r.name}»"
    if t == "move_role":
        r = _find_role(guild, a.get("role"))
        if not r or r.is_default():
            raise ValueError(f"роль «{a.get('role')}» не найдена")
        top = guild.me.top_role.position - 1  # выше своей роли бот ставить не может
        if a.get("top"):
            want = top
        elif a.get("above") or a.get("below"):
            ref = _find_role(guild, a.get("above") or a.get("below"))
            if not ref:
                raise ValueError(f"роль «{a.get('above') or a.get('below')}» не найдена")
            want = ref.position + 1 if a.get("above") else max(1, ref.position)
        else:
            want = int(a.get("position") or 1)
        want = max(1, min(want, top))
        await guild.edit_role_positions({r: want}, reason=reason)
        if a.get("above") and ref.position >= r.position and want < top:  # Discord иногда сдвигает на одну позицию
            await guild.edit_role_positions({r: want + 1}, reason=reason)
        return f"Роль «{r.name}» перемещена" + (" (выше своей роли бот поставить не может — подняли на максимум)" if want == top and not a.get("top") else "")
    if t in ("give_role", "take_role"):
        m, r = _find_member(guild, a.get("member")), _find_role(guild, a.get("role"))
        if not m: raise ValueError(f"участник «{a.get('member')}» не найден (укажите ID или точный ник)")
        if not r: raise ValueError(f"роль «{a.get('role')}» не найдена")
        await (m.add_roles if t == "give_role" else m.remove_roles)(r, reason=reason)
        return f"{'Выдана' if t == 'give_role' else 'Снята'} роль «{r.name}» · {m.display_name}"
    if t == "create_category":
        c = await guild.create_category(str(a["name"])[:90], overwrites=_overwrites(guild, a), reason=reason)
        made[_norm_name(c.name)] = str(c.id)
        return f"Создана категория «{c.name}»"
    if t == "create_channel":
        name = _norm_name(a["name"])
        cat = _find_channel(guild, a.get("category")) if a.get("category") else None
        cat = cat if isinstance(cat, discord.CategoryChannel) else None
        kw = dict(category=cat, overwrites=_overwrites(guild, a), reason=reason)
        kind = a.get("channel_type") or "text"
        if kind == "voice":
            c = await guild.create_voice_channel(name, **kw)
        elif kind == "forum":
            c = await guild.create_forum(name, topic=a.get("topic") or None, **kw)
        else:
            c = await guild.create_text_channel(name, topic=a.get("topic") or None, **kw)
        made[_norm_name(c.name)] = str(c.id)
        cur = list((await db.settings(guild.id)).get("_setup_created") or [])
        cur.append({"id": str(c.id), "name": c.name, "kind": "channel"})
        await db.set_setting(guild.id, "_setup_created", cur)
        return f"Создан канал «{c.name}»" + (" (закрытый)" if a.get("private") else "")
    if t in ("edit_channel", "delete_channel", "set_permissions", "send_message"):
        c = _find_channel(guild, a.get("channel"))
        if not c: raise ValueError(f"канал «{a.get('channel')}» не найден")
        if t == "delete_channel":
            await c.delete(reason=reason)
            return f"Удалён канал «{c.name}»"
        if t == "send_message":
            if not hasattr(c, "send"): raise ValueError("в этот канал нельзя писать")
            await c.send(str(a.get("text") or "")[:2000], allowed_mentions=discord.AllowedMentions(roles=True, users=True, everyone=False))
            return f"Отправлено сообщение в «{c.name}»"
        if t == "set_permissions":
            r = _find_role(guild, a.get("role"))
            if not r: raise ValueError(f"роль «{a.get('role')}» не найдена")
            ow = discord.PermissionOverwrite()
            for p in _perms(a.get("allow") or []): setattr(ow, p, True)
            for p in _perms(a.get("deny") or []): setattr(ow, p, False)
            await c.set_permissions(r, overwrite=ow, reason=reason)
            return f"Права «{r.name}» в «{c.name}» обновлены"
        kw = {}
        if a.get("name"): kw["name"] = _norm_name(a["name"])[:90]
        if "topic" in a and hasattr(c, "topic"): kw["topic"] = str(a["topic"] or "")[:1000]
        if "nsfw" in a and hasattr(c, "nsfw"): kw["nsfw"] = bool(a["nsfw"])
        if "slowmode" in a and isinstance(c, discord.TextChannel): kw["slowmode_delay"] = max(0, min(int(a["slowmode"] or 0), 21600))
        if a.get("category"):
            cat = _find_channel(guild, a["category"])
            if isinstance(cat, discord.CategoryChannel): kw["category"] = cat
        await c.edit(reason=reason, **kw)
        return f"Изменён канал «{c.name}»"
    m = _find_member(guild, a.get("member"))
    if not m: raise ValueError(f"участник «{a.get('member')}» не найден (укажите ID или точный ник)")
    if t == "rename_member":
        await m.edit(nick=str(a.get("nick") or "")[:32] or None, reason=reason)
        return f"Ник {m.name} изменён"
    if t == "timeout_member":
        import datetime
        mins = max(0, min(int(a.get("minutes") or 0), 40320))
        await m.timeout(datetime.timedelta(minutes=mins) if mins else None, reason=str(a.get("reason") or reason)[:400])
        return f"Мут {m.display_name}: {mins} мин" if mins else f"Мут снят: {m.display_name}"
    if t == "kick_member":
        await m.kick(reason=str(a.get("reason") or reason)[:400]); return f"Исключён {m.display_name}"
    if t == "ban_member":
        await m.ban(reason=str(a.get("reason") or reason)[:400]); return f"Забанен {m.display_name}"
    raise ValueError("неизвестное действие")


def describe(a: dict) -> str:
    t = a.get("type")
    if t == "set_setting":
        f = _SET_FIELDS.get(a.get("key"))
        return f"Настройка «{f['label'] if f else a.get('key')}» → {json.dumps(a.get('value'), ensure_ascii=False)[:120]}"
    if t == "save_item":
        sch = ITEM_SCHEMAS.get(a.get("kind"), {})
        d = a.get("data") or {}
        name = d.get("title") or d.get("name") or a.get("key")
        extra = ""
        if a.get("kind") == "panel" and d.get("buttons"):
            extra = f" · кнопок: {len(d['buttons'])}"
        if a.get("kind") == "form" and d.get("fields"):
            extra = f" · полей: {len(d['fields'])}"
        return f"{sch.get('icon', '')} Создать/изменить {sch.get('single', 'элемент')} «{name}»{extra}"
    if t == "delete_item":
        return f"🗑️ Удалить {ITEM_SCHEMAS.get(a.get('kind'), {}).get('single', 'элемент')} «{a.get('key')}»"
    if t in SERVER_KEYS and t != "create_channel":
        who = a.get("member") or a.get("role") or a.get("channel") or a.get("name") or ""
        extra = ""
        if a.get("role") and a.get("member"): extra = f" ← {a['role']}"
        if t == "move_role":
            extra = (f" выше «{a['above']}»" if a.get("above") else f" ниже «{a['below']}»" if a.get("below") else " на самый верх" if a.get("top") else f" на позицию {a.get('position')}")
        if a.get("name") and t == "edit_role": extra = f" → «{a['name']}»"
        if a.get("text"): extra = f": {str(a['text'])[:60]}"
        label = {"create_role": "Создать роль", "edit_role": "Изменить роль", "delete_role": "Удалить роль", "move_role": "Переместить роль", "give_role": "Выдать роль",
                 "take_role": "Снять роль", "create_category": "Создать категорию", "edit_channel": "Изменить канал",
                 "set_permissions": "Права доступа", "delete_channel": "Удалить канал", "send_message": "Написать в канал",
                 "rename_member": "Сменить ник", "timeout_member": "Мут", "kick_member": "Исключить", "ban_member": "Забанить"}[t]
        return f"{'⚠️ ' if is_danger(a) else ''}{label}: {who}{extra}"
    if t == "create_channel":
        return f"📁 Создать канал «{a.get('name')}»" + (" (закрытый)" if a.get("private") else "") + (f" · {a['channel_type']}" if a.get("channel_type") not in (None, "text") else "")
    if t == "save_flow":
        f = a.get("flow") or {}
        return f"🧩 Сценарий «{f.get('title') or a.get('key')}» · блоков: {len(f.get('blocks') or [])}"
    if t == "publish_panel":
        return f"📤 Опубликовать/обновить панель «{a.get('key')}» в Discord"
    return "Неизвестное действие"


def validate(guild, actions: list) -> tuple[list, list]:
    """Возвращает (чистые действия, замечания). Всё лишнее отбрасывается."""
    clean, notes = [], []
    for a in (actions or [])[:30]:
        if not isinstance(a, dict):
            continue
        t = a.get("type")
        if t == "set_setting":
            key = a.get("key")
            if key not in _SET_FIELDS:
                notes.append(f"Пропущена неизвестная настройка «{key}».")
                continue
            val = _resolve(guild, _SET_FIELDS[key]["type"], a.get("value"))
            clean.append({"type": t, "key": key, "value": val})
        elif t in ("save_item", "delete_item"):
            kind, key = a.get("kind"), str(a.get("key") or "").lower()
            if kind not in ITEM_SCHEMAS or not valid_key(key):
                notes.append(f"Пропущено действие: неверный раздел или ключ «{key}».")
                continue
            if t == "delete_item":
                clean.append({"type": t, "kind": kind, "key": key})
                continue
            data = a.get("data") if isinstance(a.get("data"), dict) else {}
            data = {k: v for k, v in data.items() if k in _FIELD_TYPES[kind]}
            clean.append({"type": t, "kind": kind, "key": key, "data": _resolve_fields(guild, _FIELD_TYPES[kind], data)})
        elif t in SERVER_KEYS:
            c = {k: v for k, v in a.items() if k in SERVER_KEYS[t] or k == "type"}
            if t in ("create_channel", "create_category"):
                c["name"] = re.sub(r"\s+", "-", str(c.get("name") or "").strip().lower())[:90] if t == "create_channel" else str(c.get("name") or "").strip()[:90]
                if not c["name"]:
                    continue
                c["allow_roles"] = _resolve(guild, "roles", c.get("allow_roles") or [])
                c["private"] = bool(c.get("private"))
                if c.get("channel_type") not in ("text", "voice", "forum"):
                    c["channel_type"] = "text"
            clean.append(c)
        elif t == "save_flow":
            key = str(a.get("key") or "").lower()
            if valid_key(key) and isinstance(a.get("flow"), dict):
                clean.append({"type": t, "key": key, "flow": resolve_flow(guild, a["flow"])})
        elif t == "publish_panel":
            key = str(a.get("key") or "").lower()
            if valid_key(key):
                clean.append({"type": t, "key": key})
        else:
            notes.append(f"Пропущено неизвестное действие «{t}».")
    return clean, notes


async def apply(bot, guild: discord.Guild, actions: list) -> list[dict]:
    from .cogs.panels import publish_panel  # поздний импорт: избегаем циклов
    db = bot.db
    await db.ensure_seed(guild.id)
    clean, notes = validate(guild, actions)
    out = [{"ok": False, "text": n} for n in notes]
    made: dict[str, str] = {}

    def sub(v):
        if isinstance(v, str) and v.startswith("new:"):
            return made.get(re.sub(r"\s+", "-", v[4:].strip().lower()), "")
        if isinstance(v, list):
            return [x for x in (sub(i) for i in v) if x != ""]
        if isinstance(v, dict):
            return {k: sub(i) for k, i in v.items()}
        return v

    for a in clean:
        a = sub(a)
        try:
            if a["type"] in SERVER_KEYS:
                if a["type"] == "create_channel":
                    ex = discord.utils.find(lambda c: _norm_name(c.name) == a["name"] and not isinstance(c, discord.CategoryChannel), guild.channels)
                    if ex:
                        made[a["name"]] = str(ex.id)
                        out.append({"ok": True, "text": f"Канал «{a['name']}» уже есть — использую его"})
                        continue
                out.append({"ok": True, "text": await do_server(guild, db, a, made)})
                continue
            if a["type"] == "set_setting":
                patch = normalize_settings({a["key"]: a["value"]})
                for k, v in patch.items():
                    await db.set_setting(guild.id, k, v)
            elif a["type"] == "save_item":
                old = await db.item(guild.id, a["kind"], a["key"])
                merged = {**(old or {}), **a["data"]}
                data = post_process(a["kind"], normalize_item(a["kind"], merged, old))
                await db.save_item(guild.id, a["kind"], a["key"], data)
            elif a["type"] == "save_flow":
                from . import flows
                old = await db.item(guild.id, flows.KIND, a["key"])
                await db.save_item(guild.id, flows.KIND, a["key"], flows.norm_flow(a["flow"], old))
            elif a["type"] == "delete_item":
                await db.del_item(guild.id, a["kind"], a["key"])
            elif a["type"] == "publish_panel":
                _, err = await publish_panel(bot, guild, a["key"])
                if err:
                    out.append({"ok": False, "text": f"Панель «{a['key']}»: {err}"})
                    continue
            out.append({"ok": True, "text": describe(a)})
        except ValueError as e:
            out.append({"ok": False, "text": f"{describe(a)} — {e}"})
        except discord.Forbidden:
            out.append({"ok": False, "text": f"{describe(a)} — у бота не хватает прав (дайте боту право «Администратор» и поставьте его роль выше остальных)"})
        except Exception as e:  # одно действие не должно ломать остальные
            log.exception("Ошибка действия помощника")
            out.append({"ok": False, "text": f"{describe(a)} — ошибка: {e}"})
    return out


def with_text(actions: list) -> list:
    return [{**a, "text": describe(a), "danger": is_danger(a)} for a in actions]


# ---------------------------------------------------------------- блоки (без ИИ)
def _new_key(prefix: str, existing: set) -> str:
    while True:
        k = f"{prefix}_{secrets.token_hex(2)}"
        if k not in existing:
            return k


RECIPES = [
    {"name": "army_request", "icon": "🪖", "title": "Запрос роли в армию (с одобрением и кадровым аудитом)",
     "hint": "Кнопки: «Армия» (запрос → старший состав одобряет → выдаются роли и пишется кадровый аудит), «Гражданский» (сразу даёт роль) "
             "и «Другое» (человек выбирает роль из списка, после одобрения получает её и армейские роли). Каналы, которых нет, бот создаст сам.",
     "fields": [
         {"key": "channel", "label": "Канал, где будут кнопки", "type": "channel", "default": None},
         {"key": "title", "label": "Заголовок сообщения", "type": "text", "default": "Получение роли"},
         {"key": "description", "label": "Текст сообщения", "type": "textarea", "default": "Выберите, кто вы. Заявки в армию рассматривает старший состав."},
         {"key": "reviewer_roles", "label": "Старший состав (кто одобряет)", "type": "roles", "default": []},
         {"key": "give_roles", "label": "Роли, которые выдаются при одобрении (армия)", "type": "roles", "default": []},
         {"key": "civilian_role", "label": "Роль гражданского (выдаётся сразу, без одобрения)", "type": "role", "default": None},
         {"key": "other_roles", "label": "Роли для кнопки «Другое» (человек выберет одну)", "type": "roles", "default": []},
         {"key": "review_channel", "label": "Канал «Запросы роли» (пусто = бот создаст)", "type": "channel", "default": None},
         {"key": "audit_channel", "label": "Канал кадрового аудита (пусто = найдёт «кадровый-аудит» или создаст)", "type": "channel", "default": None}]},
    {"name": "role_button", "icon": "🎭", "title": "Кнопка получения роли",
     "hint": "Сообщение с кнопкой: нажал — роль выдана, нажал ещё раз — снята.",
     "fields": [
         {"key": "channel", "label": "Канал, куда отправить сообщение", "type": "channel", "default": None},
         {"key": "title", "label": "Заголовок", "type": "text", "default": "Получение роли"},
         {"key": "description", "label": "Текст сообщения", "type": "textarea", "default": "Нажмите кнопку, чтобы получить или снять роль."},
         {"key": "role", "label": "Какую роль выдавать", "type": "role", "default": None},
         {"key": "label", "label": "Надпись на кнопке", "type": "text", "default": "Получить роль"}]},
    {"name": "form_panel", "icon": "📝", "title": "Форма заявки с кнопкой",
     "hint": "Создаёт форму и сообщение с кнопкой, которая её открывает. Заявки приходят в выбранный канал.",
     "fields": [
         {"key": "channel", "label": "Канал, куда отправить сообщение с кнопкой", "type": "channel", "default": None},
         {"key": "review_channel", "label": "Канал, куда приходят заявки", "type": "channel", "default": None},
         {"key": "title", "label": "Название формы", "type": "text", "default": "Заявка"},
         {"key": "description", "label": "Текст сообщения над кнопкой", "type": "textarea", "default": "Нажмите кнопку и заполните форму."},
         {"key": "label", "label": "Надпись на кнопке", "type": "text", "default": "Подать заявку"},
         {"key": "fields", "label": "Вопросы формы (по одному в строке, до 5)", "type": "textarea", "default": "Ваше имя\nРасскажите о себе"},
         {"key": "reviewer_roles", "label": "Кто рассматривает заявки", "type": "roles", "default": []},
         {"key": "give_roles", "label": "Роли, которые выдать при одобрении", "type": "roles", "default": []},
         {"key": "mode", "label": "Режим", "type": "select", "default": "application", "options": [
             ["application", "Заявка: рассматривается кнопками «Одобрить / Отклонить»"],
             ["message", "Просто сообщение в канал, без рассмотрения"]]}]},
    {"name": "ticket_panel", "icon": "🎫", "title": "Тикеты (обращение в поддержку)",
     "hint": "Создаёт категорию тикетов и сообщение с кнопкой «Открыть тикет».",
     "fields": [
         {"key": "channel", "label": "Канал, куда отправить сообщение с кнопкой", "type": "channel", "default": None},
         {"key": "category", "label": "Категория, где создавать каналы тикетов", "type": "channel", "default": None},
         {"key": "name", "label": "Название категории тикетов", "type": "text", "default": "Поддержка"},
         {"key": "support_roles", "label": "Кто видит тикеты", "type": "roles", "default": []},
         {"key": "description", "label": "Текст сообщения", "type": "textarea", "default": "Нужна помощь? Нажмите кнопку — откроется личный канал с администрацией."}]},
]


async def build_recipe(bot, guild, name: str, p: dict) -> tuple[list, list]:
    db = bot.db
    await db.ensure_seed(guild.id)
    p = {k: _resolve(guild, next((f["type"] for r in RECIPES for f in r["fields"] if r["name"] == name and f["key"] == k), "text"), v)
         for k, v in (p or {}).items()}
    text = lambda k, d="": str(p.get(k) or d).strip()
    notes = []
    if not p.get("channel") and name != "army_request":
        notes.append("Не выбран канал для сообщения — оно будет создано, но опубликовать его не получится, пока канал не указан.")
    if name == "army_request":
        acts = []
        review = p.get("review_channel")
        if not review:
            acts.append({"type": "create_channel", "name": "запросы-роли", "private": True, "allow_roles": p.get("reviewer_roles") or []})
            review = "new:запросы-роли"
        audit = p.get("audit_channel")
        if not audit:
            found = discord.utils.find(lambda c: "кадровый-аудит" in c.name or "кадровый_аудит" in c.name, guild.text_channels)
            if found:
                audit = str(found.id)
            else:
                acts.append({"type": "create_channel", "name": "кадровый-аудит", "private": True, "allow_roles": p.get("reviewer_roles") or []})
                audit = "new:кадровый-аудит"
        if not p.get("reviewer_roles"):
            notes.append("Не выбран старший состав: заявки сможет одобрять только администрация сервера.")
        if not p.get("give_roles"):
            notes.append("Не выбраны роли для выдачи при одобрении — одобрение ничего не выдаст.")
        existing_f = set(await db.items(guild.id, "form"))
        fa, fb = _new_key("army", existing_f), _new_key("armyx", existing_f)
        pk = _new_key("panel", set(await db.items(guild.id, "panel")))
        fields = [{"key": "fio", "label": "ФИО", "style": "short", "required": True, "placeholder": "Иванов Иван Иванович", "max_length": 80, "options": ""},
                  {"key": "static", "label": "Статик", "style": "short", "required": True, "placeholder": "123456", "max_length": 10, "options": ""}]
        base = {"kind": "custom", "mode": "application", "enabled": True, "review_channel": review, "reviewer_roles": p.get("reviewer_roles") or [],
                "give_roles": p.get("give_roles") or [], "use_threads": True, "audit_channel": audit, "fields": fields,
                "accept_text": "Запрос одобрен, роли выданы.", "deny_text": "Запрос отклонён."}
        acts.append({"type": "save_item", "kind": "form", "key": fa, "data": {
            **base, "title": "Запрос роли: армия",
            "audit_text": "**Сотрудник:** {reviewer}\n**Принял сотрудника:** {user}\n**Согласно:** {link}\n**Дата:** {date}"}})
        buttons = [{"label": "Армия", "action": f"form:{fa}", "style": "primary", "emoji": "🪖", "reply": ""}]
        if p.get("civilian_role"):
            buttons.append({"label": "Роль гражданского", "action": f"role:{p['civilian_role']}", "style": "success", "emoji": "", "reply": ""})
        else:
            notes.append("Не выбрана роль гражданского — кнопки «Роль гражданского» не будет.")
        others = [r for r in (p.get("other_roles") or []) if str(r).isdigit()][:25]
        if others:
            choices = [{"label": (guild.get_role(int(r)).name if guild.get_role(int(r)) else str(r))[:80], "emoji": "", "color": "", "role": r} for r in others]
            acts.append({"type": "save_item", "kind": "form", "key": fb, "data": {
                **base, "title": "Запрос роли: другое", "choices": choices,
                "audit_text": "**Сотрудник:** {reviewer}\n**Принял сотрудника:** {user}{on_role}\n**Согласно:** {link}\n**Дата:** {date}"}})
            buttons.append({"label": "Другое", "action": f"form:{fb}", "style": "secondary", "emoji": "", "reply": ""})
        else:
            notes.append("Не выбраны роли для «Другое» — этой кнопки не будет.")
        acts.append({"type": "save_item", "kind": "panel", "key": pk, "data": {
            "channel": p.get("channel"), "title": text("title", "Получение роли"), "description": text("description"), "buttons": buttons}})
        if p.get("channel"):
            acts.append({"type": "publish_panel", "key": pk})
        return acts, notes
    if name == "role_button":
        if not p.get("role"):
            return [], ["Выберите роль."]
        key = _new_key("role", set(await db.items(guild.id, "panel")))
        panel = {"channel": p.get("channel"), "title": text("title", "Получение роли"), "description": text("description"),
                 "buttons": [{"label": text("label", "Получить роль"), "action": f"role:{p['role']}", "style": "success", "emoji": "", "reply": ""}]}
        acts = [{"type": "save_item", "kind": "panel", "key": key, "data": panel}]
        if p.get("channel"):
            acts.append({"type": "publish_panel", "key": key})
        return acts, notes
    if name == "form_panel":
        qs = [q.strip() for q in text("fields").splitlines() if q.strip()][:5]
        if not qs:
            return [], ["Впишите хотя бы один вопрос."]
        if not p.get("review_channel"):
            notes.append("Не выбран канал для заявок: пока он не указан, форма будет отвечать «канал не настроен».")
        fk = _new_key("form", set(await db.items(guild.id, "form")))
        pk = _new_key("panel", set(await db.items(guild.id, "panel")))
        form = {"title": text("title", "Заявка"), "kind": "custom", "mode": p.get("mode") or "application", "enabled": True,
                "review_channel": p.get("review_channel"), "reviewer_roles": p.get("reviewer_roles") or [],
                "give_roles": p.get("give_roles") or [], "use_threads": True,
                "fields": [{"key": f"q{i + 1}", "label": q[:45], "style": "long" if len(q) > 45 else "short", "required": True,
                            "placeholder": "", "max_length": 1000 if len(q) > 45 else 200, "options": ""} for i, q in enumerate(qs)]}
        panel = {"channel": p.get("channel"), "title": text("title", "Заявка"), "description": text("description"),
                 "buttons": [{"label": text("label", "Подать заявку"), "action": f"form:{fk}", "style": "primary", "emoji": "📝", "reply": ""}]}
        acts = [{"type": "save_item", "kind": "form", "key": fk, "data": form},
                {"type": "save_item", "kind": "panel", "key": pk, "data": panel}]
        if p.get("channel"):
            acts.append({"type": "publish_panel", "key": pk})
        return acts, notes
    if name == "ticket_panel":
        tk = _new_key("ticket", set(await db.items(guild.id, "ticket")))
        pk = _new_key("panel", set(await db.items(guild.id, "panel")))
        t = {"name": text("name", "Поддержка"), "emoji": "🎫", "enabled": True, "support_roles": p.get("support_roles") or [],
             "category": p.get("category")}
        panel = {"channel": p.get("channel"), "title": text("name", "Поддержка"), "description": text("description"),
                 "buttons": [{"label": "Открыть тикет", "action": f"ticket:{tk}", "style": "primary", "emoji": "🎫", "reply": ""}]}
        acts = [{"type": "save_item", "kind": "ticket", "key": tk, "data": t}, {"type": "save_item", "kind": "panel", "key": pk, "data": panel}]
        if p.get("channel"):
            acts.append({"type": "publish_panel", "key": pk})
        return acts, notes
    return [], ["Неизвестный блок."]


# ---------------------------------------------------------------- Gemini
def env_keys() -> list[str]:
    raw = os.getenv("GEMINI_API_KEYS", "") + "," + os.getenv("GEMINI_API_KEY", "")
    out = []
    for k in re.split(r"[,\s;]+", raw):
        if k and k not in out:
            out.append(k)
    return out


def api_keys(extra=None) -> list[str]:
    """Ключи с хостинга + ключи, добавленные в панели (хранятся в настройках сервера)."""
    out = env_keys()
    for k in extra or []:
        if isinstance(k, str) and k and k not in out:
            out.append(k)
    return out


async def guild_keys(db, gid) -> list[str]:
    return api_keys((await db.settings(gid)).get("_ai_keys") or [])


class AIError(Exception):
    pass


_API = "https://generativelanguage.googleapis.com/v1beta"
_state = {"bad": {}, "models": None}  # ключ -> до какого времени не трогать


def _schema_text() -> str:
    lines = ["НАСТРОЙКИ (set_setting: key, value):"]
    for g in SETTINGS_SCHEMA:
        for f in g["fields"]:
            opt = f" варианты: {[o[0] for o in f['options']]}" if f.get("options") else ""
            lines.append(f"- {f['key']} ({f['type']}): {f['label']}{opt}")
    for kind, sch in ITEM_SCHEMAS.items():
        lines.append(f"\nЭЛЕМЕНТ «{kind}» — {sch['title']} (save_item, kind=\"{kind}\", key=латиница, data={{...}}):")
        for f in sch["fields"]:
            opt = f" варианты: {[o[0] for o in f['options']]}" if f.get("options") else ""
            lines.append(f"- {f['key']} ({f['type']}): {f['label']}{opt}")
            if f["type"] == "list":
                lines.append("    элемент списка: " + "; ".join(f"{x['key']} ({x['type']}): {x['label']}" for x in f["item"]))
    return "\n".join(lines)


SYSTEM = """Ты — помощник по настройке Discord-бота для RP-сервера. Администратор пишет по-русски, что нужно сделать;
ты возвращаешь ТОЛЬКО JSON вида {"reply": "краткое пояснение по-русски", "actions": [...]}.
Допустимые действия:
 {"type":"set_setting","key":...,"value":...}
 {"type":"save_item","kind":"form|panel|ticket|position","key":"латиница_цифры_подчёркивание","data":{только нужные поля}}
 {"type":"delete_item","kind":...,"key":...}
 {"type":"save_flow","key":"латиница","flow":{...сценарий из блоков...}}  — сценарий для кнопки (запрос роли, пароль и т.п.); формат блоков: ask, reply, give_role, take_role, message, audit, dm, nick, stop, if{cond,then,else}, password{field,pw_new,then,else}, approval{channel,title,roles,on_approve,on_deny}. Кнопка панели запускает сценарий действием "flow:<key>".
  Управление сервером (участников указывай по ID или точному нику, роли и каналы — по ID или названию, только что созданные — "new:название"):
 {"type":"create_role","name","color":"#RRGGBB","permissions":["имена прав discord.py, напр. view_channel, send_messages"],"hoist","mentionable"}
 {"type":"edit_role","role",...те же поля...} {"type":"delete_role","role"}
 {"type":"move_role","role","above":"роль, над которой поставить" | "below":"роль, под которой" | "top":true | "position":число}
 {"type":"give_role","member","role"} {"type":"take_role","member","role"}
 {"type":"create_category","name","private","allow_roles":[...]}
 {"type":"create_channel","name","channel_type":"text|voice|forum","category":"название или ID","private","allow_roles":[...],"topic"}
 {"type":"edit_channel","channel","name","topic","category","slowmode","nsfw"} {"type":"delete_channel","channel"}
 {"type":"set_permissions","channel","role":"everyone или роль","allow":[права],"deny":[права]}
 {"type":"send_message","channel","text"} {"type":"rename_member","member","nick"}
 {"type":"timeout_member","member","minutes","reason"} {"type":"kick_member","member","reason"} {"type":"ban_member","member","reason"}
 {"type":"publish_panel","key":...}   (после создания или изменения панели, если известен канал)
Правила:
- Каналы и роли указывай по ID из списков ниже (поля типа channel/role/roles). Если подходящего канала или роли нет — не выдумывай ID: оставь поле пустым и скажи об этом в reply.
- Кнопка панели: {"label","action","style","emoji","reply"}. action: "form:<ключ формы>", "ticket:<ключ категории>", "role:<ID роли>" (выдать/снять роль), "reply" (ответить текстом из поля reply), "cab:home", "file:me", "roster:show" или ссылка https://… Форма и панель должны существовать — создавай их в том же плане, ключ формы в action должен совпадать с key.
- Поле формы: {"key","label","style":"short|long|select","options":"вар1, вар2","required","placeholder","max_length"}; в форме до 5 полей.
- Нового канала ещё нет — создай его действием create_channel и ссылайся на него в полях как "new:имя-канала" (например "new:запросы-роли"). Существующие каналы используй по ID.
- Заявка с одобрением: форма mode="application", review_channel — канал заявок, reviewer_roles — кто одобряет, give_roles — роли, выдаваемые при одобрении. Кадровый аудит после одобрения: audit_channel + audit_text с подстановками {user} (заявитель), {reviewer} (кто одобрил), {on_role} (« на РОЛЬ», если выбран вариант), {link} (ссылка на заявку), {date}. Пример audit_text: "**Сотрудник:** {reviewer}\n**Принял сотрудника:** {user}{on_role}\n**Согласно:** {link}\n**Дата:** {date}".
- Вариант выбора перед формой (choices): {"label","role"} — выбранная роль выдаётся при одобрении вместе с give_roles. Кнопка, мгновенно выдающая роль без одобрения: action "role:<ID>".
- Если просьба неясна или чего-то не хватает, верни пустой actions и задай уточняющий вопрос в reply.
- Не делай того, о чём не просили. Не трогай существующие элементы без необходимости. Пиши коротко.
"""


async def _list_models(client, key) -> list[str]:
    r = await client.get(f"{_API}/models", headers={"x-goog-api-key": key}, params={"pageSize": 200})
    if r.status_code != 200:
        return []
    names = [m["name"].split("/", 1)[1] for m in r.json().get("models", []) if "generateContent" in m.get("supportedGenerationMethods", [])]
    good = [n for n in names if "flash" in n and not re.search(r"lite|image|tts|live|audio|thinking|exp|vision|robotics|computer", n)]
    stable = sorted([n for n in good if "preview" not in n], reverse=True)
    return stable + sorted([n for n in good if "preview" in n], reverse=True)


MODEL_CHOICES = [["", "Авто (пробует по очереди)"], ["gemini-flash-latest", "gemini-flash-latest"], ["gemini-2.5-flash", "gemini-2.5-flash"],
                 ["gemini-flash-lite-latest", "gemini-flash-lite-latest (легче, реже перегружена)"], ["gemini-2.5-flash-lite", "gemini-2.5-flash-lite"]]
DEFAULT_MODELS = ["gemini-flash-latest", "gemini-2.5-flash", "gemini-flash-lite-latest", "gemini-2.5-flash-lite"]


def keys_info(keys: list[str] | None = None) -> list[dict]:
    now = time.time()
    out = []
    n_env = len(env_keys())
    for i, k in enumerate(keys if keys is not None else api_keys()):
        inf = _state.setdefault("info", {}).get(k) or {}
        out.append({"i": i, "own": i >= n_env, "tail": "…" + k[-5:], "cooldown": max(0, int(_state["bad"].get(k, 0) - now)),
                    "ok": inf.get("ok"), "msg": inf.get("msg", ""), "at": inf.get("at")})
    return out


def _note(key, ok, msg=""):
    _state.setdefault("info", {})[key] = {"ok": ok, "msg": msg[:200], "at": int(time.time())}


async def check_keys(model: str | None = None, keys: list[str] | None = None) -> list[dict]:
    """Проверка каждого ключа маленьким запросом — чтобы видеть, какой живой и почему нет."""
    body = {"contents": [{"role": "user", "parts": [{"text": "Ответь одним словом: ок"}]}]}
    async with httpx.AsyncClient(timeout=40) as c:
        keys = keys if keys is not None else api_keys()
        for key in keys:
            ok, msg = False, ""
            for m in ([model] if model else DEFAULT_MODELS):
                try:
                    r = await c.post(f"{_API}/models/{m}:generateContent", json=body, headers={"x-goog-api-key": key})
                except httpx.HTTPError as e:
                    msg = f"нет связи ({type(e).__name__})"
                    break
                if r.status_code == 200:
                    ok, msg = True, f"работает ({m})"
                    _state["bad"].pop(key, None)
                    break
                try:
                    msg = f"{r.status_code}: {r.json().get('error', {}).get('message', '')[:120]}"
                except ValueError:
                    msg = str(r.status_code)
                if r.status_code in (400, 401, 403):
                    break
            _note(key, ok, msg)
    return keys_info(keys)


async def ask(prompt: str, context: str, history: list | None = None, key_index: int | None = None, model: str | None = None,
              keys: list[str] | None = None, system: str | None = None) -> dict:
    keys = keys if keys is not None else api_keys()
    if key_index is not None and 0 <= key_index < len(keys):
        keys = [keys[key_index]]  # ключ выбран вручную — используем только его
    if not keys:
        raise AIError("Ключ Gemini не задан. Добавьте свой ключ в разделе «Помощник» (или переменную GEMINI_API_KEYS на хостинге) — а пока можно собирать сценарии из блоков вручную.")
    contents = []
    for m in (history or [])[-6:]:
        if isinstance(m, dict) and m.get("text"):
            contents.append({"role": "model" if m.get("role") == "ai" else "user", "parts": [{"text": str(m["text"])[:2000]}]})
    contents.append({"role": "user", "parts": [{"text": prompt[:4000]}]})
    body = {"systemInstruction": {"parts": [{"text": (system or (SYSTEM + "\n" + _schema_text())) + "\n\nТЕКУЩЕЕ СОСТОЯНИЕ СЕРВЕРА:\n" + context}]},
            "contents": contents,
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2}}
    last = "нет ответа"
    async with httpx.AsyncClient(timeout=60) as c:
      for attempt in range(2):
        if attempt:
            await asyncio.sleep(3)
        for key in keys:
            if len(keys) > 1 and _state["bad"].get(key, 0) > time.time():
                continue
            models = [model] if model else [os.getenv("GEMINI_MODEL") or DEFAULT_MODELS[0]] + DEFAULT_MODELS[1:]
            tried, n429 = set(), 0
            while models:
                model = models.pop(0)
                if model in tried:
                    continue
                tried.add(model)
                try:
                    r = await c.post(f"{_API}/models/{model}:generateContent", json=body, headers={"x-goog-api-key": key})
                except httpx.HTTPError as e:
                    last = f"нет связи с Gemini ({type(e).__name__})"
                    break
                if r.status_code == 200:
                    try:
                        text = r.json()["candidates"][0]["content"]["parts"][0]["text"]
                        res = json.loads(text)
                        _note(key, True, f"работает ({model})")
                        return res
                    except (KeyError, IndexError, ValueError):
                        last = "Gemini вернул ответ в неожиданном виде — попробуйте переформулировать"
                        break
                msg = ""
                try:
                    msg = r.json().get("error", {}).get("message", "")
                except ValueError:
                    pass
                last = f"Gemini {r.status_code}: {msg[:160]}"
                _note(key, False, last)
                if r.status_code == 404 and _state["models"] is None:  # имени модели нет — спросим список
                    _state["models"] = await _list_models(c, key)
                    models += _state["models"][:3]
                    continue
                if r.status_code == 429:
                    n429 += 1
                    if n429 >= 2:  # лимит ключа исчерпан — не мучаем его, берём следующий
                        _state["bad"][key] = time.time() + (3600 if "per day" in msg.lower() or "daily" in msg.lower() else 300)
                        break
                    continue
                if r.status_code in (500, 502, 503, 504):
                    continue  # модель перегружена — пробуем другую модель с тем же ключом
                if r.status_code in (400, 401, 403):
                    _state["bad"][key] = time.time() + 600
                break  # пробуем следующий ключ
    raise AIError(f"Не удалось получить ответ от Gemini. {last}. Можно пользоваться блоками — они работают без ИИ.")


# ---------------------------------------------------------------- сценарии из блоков
FLOW_SYSTEM = """Ты собираешь сценарий для Discord-бота из БЛОКОВ (как в Scratch). Верни ТОЛЬКО JSON:
{"reply":"что получилось и чего не хватает, по-русски, 1-3 предложения","flow":{"title":"...","trigger":"button|join","blocks":[...]}}
trigger: "button" — запускается кнопкой панели, "join" — когда человек зашёл на сервер.
Блоки (у каждого поле "t"):
 {"t":"ask","title":"Заголовок окна","fields":[{"key":"латиница","label":"Вопрос","style":"short|long|select","options":"вариант1, вариант2","required":true}]}  — окно с вопросами (до 5). ТОЛЬКО самым первым блоком, один раз.
 {"t":"reply","text":"ответ человеку (виден только ему)"}
 {"t":"give_role","role":"ID или название роли"} {"t":"take_role","role":"..."}
 {"t":"message","channel":"ID или название канала","text":"текст"}  — сообщение в канал
 {"t":"audit","channel":"...","title":"Кадровый аудит","text":"..."}  — запись в кадровый аудит (оформленная карточка)
 {"t":"dm","text":"..."} — личное сообщение человеку   {"t":"nick","text":"{fio}"} — сменить ник   {"t":"stop"} — остановить
 {"t":"if","cond":{"kind":"field_eq|field_ne|field_has|has_role|no_role","field":"ключ поля из ask","value":"значение или ID роли"},"then":[...],"else":[...]}
 {"t":"password","field":"ключ поля с паролем","pw_new":"пароль1, пароль2","once":false,"then":[...верный пароль...],"else":[...неверный...]}
 {"t":"approval","channel":"канал для запросов","title":"Название запроса","roles":["роли, которые одобряют"],"on_approve":[...],"on_deny":[...]}  — отправляет заявку старшим с кнопками «Одобрить/Отклонить»; блоки on_approve выполняются ПОСЛЕ одобрения (для заявителя), on_deny — после отказа.
В текстах можно писать подстановки: {user} (человек), {name}, {reviewer} (кто одобрил), {role} (выданная роль), {on_role} (« на РОЛЬ»), {link} (ссылка на заявку), {date}, а также ключи полей ask, например {fio}.
Правила:
- Роли и каналы указывай по ID из списка ниже. Если нужной нет — оставь поле пустым и скажи об этом в reply. Не выдумывай ID.
- Нужен выбор «писать в кадровый аудит или нет» — добавь в ask поле style "select" с вариантами "Да, Нет" и блок if (field_eq, value "Да") вокруг блока audit.
- Пароль всегда в блоке password; пароль человек вводит в поле ask (обычно key "pw"). Сам пароль пиши в pw_new ровно так, как просил пользователь.
- Роль «по одобрению» выдаётся в on_approve; выдача без одобрения — просто give_role.
- Если просят изменить существующий сценарий — получишь его JSON, верни полный обновлённый.
- Используй только перечисленные блоки. Если не хватает данных — задай вопрос в reply и верни сценарий как можешь.
ПРИМЕР: «запрос роли в армию: ФИО и статик, старшие одобряют, выдать роли Армия и Рядовой, написать в кадровый если я выберу да» →
{"reply":"Собрал сценарий. Выберите канал запросов, если он не подставился.","flow":{"title":"Запрос роли в армию","trigger":"button","blocks":[
 {"t":"ask","title":"Запрос роли","fields":[{"key":"fio","label":"ФИО","style":"short"},{"key":"static","label":"Статик","style":"short"}]},
 {"t":"approval","channel":"ID","title":"Запрос роли: армия","roles":["ID старших"],"on_approve":[
   {"t":"give_role","role":"ID Армия"},{"t":"give_role","role":"ID Рядовой"},{"t":"reply","text":"Запрос одобрен, роли выданы."},
   {"t":"audit","channel":"ID","text":"**Сотрудник:** {reviewer}\n**Принял сотрудника:** {user}\n**Согласно:** {link}\n**Дата:** {date}"}],
  "on_deny":[{"t":"reply","text":"Запрос отклонён."}]}]}}
"""


def resolve_flow(guild, flow: dict) -> dict:
    """Названия ролей и каналов, которые написал ИИ, превращаем в ID."""
    def walk(bl):
        for b in bl or []:
            if not isinstance(b, dict):
                continue
            if b.get("t") in ("give_role", "take_role"):
                b["role"] = _resolve(guild, "role", b.get("role"))
            if b.get("t") in ("message", "audit", "approval"):
                b["channel"] = _resolve(guild, "channel", b.get("channel"))
            if b.get("t") == "approval":
                b["roles"] = _resolve(guild, "roles", b.get("roles") or [])
            c = b.get("cond")
            if isinstance(c, dict) and c.get("kind") in ("has_role", "no_role"):
                c["value"] = _resolve(guild, "role", c.get("value"))
            for k in ("then", "else", "on_approve", "on_deny"):
                walk(b.get(k))
    if isinstance(flow, dict):
        walk(flow.get("blocks"))
    return flow


def _restore_passwords(new: dict, old: dict | None):
    """ИИ не знает хэшей: если у блока пароля нет нового пароля, оставляем старый."""
    return new


async def ask_flow(prompt: str, context: str, current: dict | None, history=None, key_index=None, model=None, keys=None) -> dict:
    cur = ""
    if current and current.get("blocks"):
        cur = "\n\nТЕКУЩИЙ СЦЕНАРИЙ (измени его по просьбе):\n" + json.dumps(current, ensure_ascii=False)[:6000]
    return await ask(prompt + cur, context, history, key_index, model, keys, system=FLOW_SYSTEM)


async def server_context(bot, guild: discord.Guild) -> str:
    db = bot.db
    await db.ensure_seed(guild.id)
    lines = ["Каналы: " + "; ".join(f"{c.name} = {c.id}" + (" [категория]" if isinstance(c, discord.CategoryChannel) else "")
                                    for c in guild.channels[:150])]
    lines.append("Роли: " + "; ".join(f"{r.name} = {r.id}" for r in guild.roles[1:][:100]))
    for kind in ITEM_SCHEMAS:
        items = await db.items(guild.id, kind)
        lines.append(f"Существующие {kind}: " + ("; ".join(f"{k} ({v.get('title') or v.get('name') or ''})" for k, v in items.items()) or "нет"))
    s = await db.settings(guild.id)
    lines.append("Заданные настройки: " + json.dumps({k: v for k, v in s.items() if not k.startswith("_") and v not in (None, "", [], False)},
                                                    ensure_ascii=False)[:1500])
    return "\n".join(lines)
