"""Помощник настройки: (1) Gemini превращает фразу вроде «сделай кнопку выдачи роли Гражданин» в план действий;
(2) «блоки» — готовые мастера, работающие без ИИ. Оба варианта выдают один и тот же список действий,
который администратор видит заранее и подтверждает. Ничего не применяется само."""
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
        if s.isdigit():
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
    for a in clean:
        try:
            if a["type"] == "set_setting":
                patch = normalize_settings({a["key"]: a["value"]})
                for k, v in patch.items():
                    await db.set_setting(guild.id, k, v)
            elif a["type"] == "save_item":
                old = await db.item(guild.id, a["kind"], a["key"])
                merged = {**(old or {}), **a["data"]}
                data = post_process(a["kind"], normalize_item(a["kind"], merged, old))
                await db.save_item(guild.id, a["kind"], a["key"], data)
            elif a["type"] == "delete_item":
                await db.del_item(guild.id, a["kind"], a["key"])
            elif a["type"] == "publish_panel":
                _, err = await publish_panel(bot, guild, a["key"])
                if err:
                    out.append({"ok": False, "text": f"Панель «{a['key']}»: {err}"})
                    continue
            out.append({"ok": True, "text": describe(a)})
        except Exception as e:  # одно действие не должно ломать остальные
            log.exception("Ошибка действия помощника")
            out.append({"ok": False, "text": f"{describe(a)} — ошибка: {e}"})
    return out


def with_text(actions: list) -> list:
    return [{**a, "text": describe(a)} for a in actions]


# ---------------------------------------------------------------- блоки (без ИИ)
def _new_key(prefix: str, existing: set) -> str:
    while True:
        k = f"{prefix}_{secrets.token_hex(2)}"
        if k not in existing:
            return k


RECIPES = [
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
    if not p.get("channel"):
        notes.append("Не выбран канал для сообщения — оно будет создано, но опубликовать его не получится, пока канал не указан.")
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
def api_keys() -> list[str]:
    raw = os.getenv("GEMINI_API_KEYS", "") + "," + os.getenv("GEMINI_API_KEY", "")
    out = []
    for k in re.split(r"[,\s;]+", raw):
        if k and k not in out:
            out.append(k)
    return out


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
 {"type":"publish_panel","key":...}   (после создания или изменения панели, если известен канал)
Правила:
- Каналы и роли указывай по ID из списков ниже (поля типа channel/role/roles). Если подходящего канала или роли нет — не выдумывай ID: оставь поле пустым и скажи об этом в reply.
- Кнопка панели: {"label","action","style","emoji","reply"}. action: "form:<ключ формы>", "ticket:<ключ категории>", "role:<ID роли>" (выдать/снять роль), "reply" (ответить текстом из поля reply), "cab:home", "file:me", "roster:show" или ссылка https://… Форма и панель должны существовать — создавай их в том же плане, ключ формы в action должен совпадать с key.
- Поле формы: {"key","label","style":"short|long|select","options":"вар1, вар2","required","placeholder","max_length"}; в форме до 5 полей.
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


async def ask(prompt: str, context: str, history: list | None = None) -> dict:
    keys = api_keys()
    if not keys:
        raise AIError("Ключ Gemini не задан. Добавьте переменную GEMINI_API_KEYS на хостинге — а пока можно пользоваться блоками ниже.")
    contents = []
    for m in (history or [])[-6:]:
        if isinstance(m, dict) and m.get("text"):
            contents.append({"role": "model" if m.get("role") == "ai" else "user", "parts": [{"text": str(m["text"])[:2000]}]})
    contents.append({"role": "user", "parts": [{"text": prompt[:4000]}]})
    body = {"systemInstruction": {"parts": [{"text": SYSTEM + "\n" + _schema_text() + "\n\nТЕКУЩЕЕ СОСТОЯНИЕ СЕРВЕРА:\n" + context}]},
            "contents": contents,
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2}}
    last = "нет ответа"
    async with httpx.AsyncClient(timeout=60) as c:
        for key in keys:
            if _state["bad"].get(key, 0) > time.time():
                continue
            models = [os.getenv("GEMINI_MODEL") or "gemini-flash-latest", "gemini-2.5-flash"]
            tried = set()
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
                        return json.loads(text)
                    except (KeyError, IndexError, ValueError):
                        last = "Gemini вернул ответ в неожиданном виде — попробуйте переформулировать"
                        break
                msg = ""
                try:
                    msg = r.json().get("error", {}).get("message", "")
                except ValueError:
                    pass
                last = f"Gemini {r.status_code}: {msg[:160]}"
                if r.status_code == 404 and _state["models"] is None:  # имени модели нет — спросим список
                    _state["models"] = await _list_models(c, key)
                    models += _state["models"][:3]
                    continue
                if r.status_code in (400, 401, 403, 429, 500, 502, 503):
                    _state["bad"][key] = time.time() + (600 if r.status_code in (400, 401, 403) else 60)
                break  # пробуем следующий ключ
    raise AIError(f"Не удалось получить ответ от Gemini. {last}. Можно пользоваться блоками — они работают без ИИ.")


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
