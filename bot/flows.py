"""Сценарии из блоков (как в Scratch): «когда нажали кнопку / зашёл на сервер» → цепочка блоков:
спросить данные, если/иначе, пароль, выдать/снять роль, написать в канал/в аудит, отправить на одобрение и т.д.
Сценарий хранится как JSON-дерево блоков (items: kind="flow")."""
import hashlib
import hmac
import json
import logging
import re
import secrets
import time

import discord

from .db import now
from .util import chan, has_any_role, is_staff, make_embed, to_int

log = logging.getLogger("rpbot.flows")

KIND = "flow"
BLOCK_TYPES = ["ask", "reply", "give_role", "take_role", "message", "audit", "dm", "nick", "if", "password", "approval", "stop"]
CONDS = ["field_eq", "field_ne", "field_has", "has_role", "no_role"]
MAX_DEPTH, MAX_BLOCKS = 6, 80


# ------------------------------------------------------------------ нормализация
def _s(v, n) -> str:
    return str(v if v is not None else "").strip()[:n]


def _key(v, i) -> str:
    return re.sub(r"[^a-z0-9_]", "", str(v or "").lower())[:24] or f"f{i + 1}"


def hash_pw(pw: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", pw.strip().encode(), bytes.fromhex(salt), 50_000).hex()


def _old_index(blocks, acc=None) -> dict:
    acc = {} if acc is None else acc
    for b in blocks or []:
        if isinstance(b, dict):
            acc[b.get("id")] = b
            for k in ("then", "else", "on_approve", "on_deny"):
                _old_index(b.get(k), acc)
    return acc


def norm_blocks(blocks, old: dict, depth=0, counter=None, plain=False) -> list:
    counter = counter if counter is not None else [0]
    out = []
    if not isinstance(blocks, list) or depth > MAX_DEPTH:
        return out
    for b in blocks:
        if not isinstance(b, dict) or b.get("t") not in BLOCK_TYPES or counter[0] >= MAX_BLOCKS:
            continue
        counter[0] += 1
        t = b["t"]
        n = {"t": t, "id": re.sub(r"[^a-f0-9]", "", str(b.get("id") or ""))[:8] or secrets.token_hex(4)}
        if t == "ask":
            seen, fields = set(), []
            for i, f in enumerate((b.get("fields") or [])[:5]):
                if not isinstance(f, dict):
                    continue
                k = _key(f.get("key"), i)
                while k in seen:
                    k += "_"
                seen.add(k)
                fields.append({"key": k, "label": _s(f.get("label"), 45) or "Поле",
                               "style": f.get("style") if f.get("style") in ("short", "long", "select") else "short",
                               "options": _s(f.get("options"), 1000), "required": bool(f.get("required", True))})
            n.update(title=_s(b.get("title"), 45) or "Заполните данные", fields=fields)
        elif t in ("reply", "dm", "nick"):
            n["text"] = _s(b.get("text"), 2000)
        elif t in ("give_role", "take_role"):
            n["role"] = _s(b.get("role"), 24)
        elif t in ("message", "audit"):
            n.update(channel=_s(b.get("channel"), 24), text=_s(b.get("text"), 2000))
            if t == "audit":
                n["title"] = _s(b.get("title"), 80) or "Кадровый аудит"
        elif t == "if":
            c = b.get("cond") if isinstance(b.get("cond"), dict) else {}
            n["cond"] = {"kind": c.get("kind") if c.get("kind") in CONDS else "field_eq",
                         "field": _s(c.get("field"), 24), "value": _s(c.get("value"), 200)}
            n["then"] = norm_blocks(b.get("then"), old, depth + 1, counter, plain)
            n["else"] = norm_blocks(b.get("else"), old, depth + 1, counter, plain)
        elif t == "password":
            prev = old.get(n["id"]) or {}
            pw = list(prev.get("pw") or []) if prev.get("t") == "password" else []
            new = [x.strip() for x in re.split(r"[\n,]", str(b.get("pw_new") or "")) if x.strip()][:50]
            if new and plain:  # черновик от ИИ: пароль показываем в редакторе, хэшируем при сохранении
                n["pw_new"] = ", ".join(new)
            elif new:
                salt = secrets.token_hex(8)
                pw = [{"s": salt, "h": hash_pw(x, salt)} for x in new]
            n.update(field=_s(b.get("field"), 24), pw=pw, once=bool(b.get("once")),
                     then=norm_blocks(b.get("then"), old, depth + 1, counter, plain),
                     **{"else": norm_blocks(b.get("else"), old, depth + 1, counter, plain)})
        elif t == "approval":
            n.update(channel=_s(b.get("channel"), 24), title=_s(b.get("title"), 80) or "Запрос",
                     roles=[_s(r, 24) for r in (b.get("roles") or []) if str(r).isdigit()][:10],
                     on_approve=norm_blocks(b.get("on_approve"), old, depth + 1, counter, plain),
                     on_deny=norm_blocks(b.get("on_deny"), old, depth + 1, counter, plain))
        out.append(n)
    return out


def norm_flow(data: dict, old: dict | None = None, plain: bool = False) -> dict:
    data = data if isinstance(data, dict) else {}
    idx = _old_index((old or {}).get("blocks"))
    return {"title": _s(data.get("title"), 60) or "Новый сценарий", "enabled": bool(data.get("enabled", True)),
            "trigger": data.get("trigger") if data.get("trigger") in ("button", "join") else "button",
            "blocks": norm_blocks(data.get("blocks"), idx, 0, None, plain)}


def public(flow: dict) -> dict:
    """Для веб-панели: хэши паролей наружу не отдаём."""
    f = json.loads(json.dumps(flow))

    def walk(bl):
        for b in bl:
            if b.get("t") == "password":
                b["pw_count"] = len(b.pop("pw", []) or [])
            for k in ("then", "else", "on_approve", "on_deny"):
                if k in b:
                    walk(b[k])
    walk(f.get("blocks") or [])
    return f


def lint(flow: dict) -> list[str]:
    """Подсказки автору: что в сценарии не заполнено."""
    w = []
    bl = flow.get("blocks") or []
    if any(b["t"] == "ask" for b in bl[1:]):
        w.append("Блок «Спросить» должен стоять самым первым в сценарии.")

    def walk(blocks, top=False):
        for i, b in enumerate(blocks):
            t = b["t"]
            if t == "ask" and not top:
                w.append("Блок «Спросить» работает только в самом начале (не внутри условий).")
            if t in ("give_role", "take_role") and not to_int(b.get("role")):
                w.append("В блоке роли не выбрана роль.")
            if t in ("message", "audit") and not to_int(b.get("channel")):
                w.append("В блоке «Написать в канал» не выбран канал.")
            if t == "approval" and not to_int(b.get("channel")):
                w.append("В блоке «На одобрение» не выбран канал для запросов.")
            if t == "password" and not b.get("pw") and not b.get("pw_new"):
                w.append("В блоке «Пароль» не задан ни один пароль.")
            if t == "if" and b["cond"]["kind"] in ("has_role", "no_role") and not to_int(b["cond"]["value"]):
                w.append("В блоке «Если» не выбрана роль.")
            for k in ("then", "else", "on_approve", "on_deny"):
                if k in b:
                    walk(b[k])
    walk(bl, True)
    return list(dict.fromkeys(w))


def find_block(blocks, bid):
    for b in blocks or []:
        if b.get("id") == bid:
            return b
        for k in ("then", "else", "on_approve", "on_deny"):
            r = find_block(b.get(k), bid)
            if r:
                return r
    return None


# ------------------------------------------------------------------ выполнение
class Ctx:
    def __init__(self, bot, guild, member, flow_key, flow, answers=None, interaction=None, reviewer=None, link="", dm_replies=False):
        self.bot, self.guild, self.member, self.flow_key, self.flow = bot, guild, member, flow_key, flow
        self.answers, self.interaction, self.reviewer, self.link, self.dm_replies = answers or {}, interaction, reviewer, link, dm_replies
        self.last_role: discord.Role | None = None
        self.errors: list[str] = []
        self.stopped = False
        self.said = False

    def vals(self) -> dict:
        v = dict(self.answers)
        v.update(user=self.member.mention, name=self.member.display_name, reviewer=self.reviewer.mention if self.reviewer else "—",
                 role=self.last_role.mention if self.last_role else "", on_role=f" на {self.last_role.mention}" if self.last_role else "",
                 link=f"[ссылка]({self.link})" if self.link else "—", date=f"<t:{int(time.time())}:f>")
        return v

    def fmt(self, text: str) -> str:
        D = type("D", (dict,), {"__missing__": lambda self, k: "{" + k + "}"})
        try:
            return str(text or "").format_map(D(self.vals()))
        except (ValueError, IndexError, KeyError):
            return str(text or "")

    async def say(self, text: str):
        text = self.fmt(text)[:2000]
        if not text:
            return
        self.said = True
        try:
            if self.interaction is not None:
                send = self.interaction.followup.send if self.interaction.response.is_done() else self.interaction.response.send_message
                await send(text, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
            elif self.dm_replies:
                await self.member.send(text)
        except discord.HTTPException:
            pass


_fails: dict[tuple, list[float]] = {}


def _locked(key) -> bool:
    ts = [t for t in _fails.get(key, []) if t > time.time() - 600]
    _fails[key] = ts
    return len(ts) >= 5


async def _cond(ctx: Ctx, c: dict) -> bool:
    k, val = c["kind"], c.get("value", "")
    ans = str(ctx.answers.get(c.get("field"), "")).strip().lower()
    if k == "field_eq":
        return ans == val.strip().lower()
    if k == "field_ne":
        return ans != val.strip().lower()
    if k == "field_has":
        return val.strip().lower() in ans
    has = any(r.id == to_int(val) for r in ctx.member.roles)
    return has if k == "has_role" else not has


async def run_blocks(ctx: Ctx, blocks: list):
    db = ctx.bot.db
    for b in blocks:
        if ctx.stopped:
            return
        t = b["t"]
        try:
            if t == "reply":
                await ctx.say(b.get("text"))
            elif t in ("give_role", "take_role"):
                role = ctx.guild.get_role(to_int(b.get("role")) or 0)
                if not role:
                    ctx.errors.append("роль не найдена (возможно, удалена)")
                elif role.permissions.administrator:
                    ctx.errors.append(f"роль «{role.name}» с правом «Администратор» нельзя выдавать сценариями")
                else:
                    await (ctx.member.add_roles if t == "give_role" else ctx.member.remove_roles)(role, reason=f"Сценарий «{ctx.flow.get('title')}»")
                    if t == "give_role":
                        ctx.last_role = role
            elif t in ("message", "audit"):
                ch = chan(ctx.guild, b.get("channel"))
                if not ch or not hasattr(ch, "send"):
                    ctx.errors.append("канал для сообщения не найден")
                elif t == "audit":
                    s = await db.settings(ctx.guild.id)
                    await ch.send(embed=make_embed(s, title=b.get("title") or "Кадровый аудит", desc=ctx.fmt(b.get("text"))[:4000]),
                                  allowed_mentions=discord.AllowedMentions.none())
                else:
                    await ch.send(ctx.fmt(b.get("text"))[:2000], allowed_mentions=discord.AllowedMentions.none())
            elif t == "dm":
                try:
                    await ctx.member.send(ctx.fmt(b.get("text"))[:2000])
                except discord.HTTPException:
                    ctx.errors.append("не удалось отправить личное сообщение (закрыты ЛС)")
            elif t == "nick":
                await ctx.member.edit(nick=ctx.fmt(b.get("text"))[:32] or None, reason="Сценарий")
            elif t == "stop":
                ctx.stopped = True
            elif t == "if":
                await run_blocks(ctx, b["then"] if await _cond(ctx, b["cond"]) else b["else"])
            elif t == "password":
                await _password(ctx, b)
            elif t == "approval":
                await _approval(ctx, b)
        except discord.Forbidden:
            ctx.errors.append("у бота не хватает прав (роль бота должна быть выше выдаваемых ролей, нужно «Управление ролями»)")
        except discord.HTTPException as e:
            ctx.errors.append(f"ошибка Discord: {e.text or e.status}")


async def _password(ctx: Ctx, b: dict):
    db, key = ctx.bot.db, (ctx.guild.id, ctx.member.id, b["id"])
    if _locked(key):
        await ctx.say("Слишком много неверных попыток. Попробуйте через 10 минут.")
        ctx.stopped = True
        return
    given = str(ctx.answers.get(b.get("field"), ""))
    ok = any(hmac.compare_digest(hash_pw(given, p["s"]), p["h"]) for p in b.get("pw") or []) if given.strip() else False
    if ok and b.get("once"):
        done = await db.one("SELECT 1 FROM flow_done WHERE guild_id=? AND flow_key=? AND block_id=? AND user_id=?",
                            (str(ctx.guild.id), ctx.flow_key, b["id"], str(ctx.member.id)))
        if done:
            await ctx.say("Вы уже использовали этот пароль.")
            ctx.stopped = True
            return
        await db.run("INSERT INTO flow_done(guild_id,flow_key,block_id,user_id,ts) VALUES(?,?,?,?,?)",
                     (str(ctx.guild.id), ctx.flow_key, b["id"], str(ctx.member.id), now()))
    if not ok:
        _fails.setdefault(key, []).append(time.time())
    else:
        _fails.pop(key, None)
    await run_blocks(ctx, b["then"] if ok else b["else"])


class Decision(discord.ui.DynamicItem[discord.ui.Button], template=r"rpfl:(?P<d>ok|no):(?P<id>\d+)"):
    def __init__(self, d: str, rid: int):
        ok = d == "ok"
        super().__init__(discord.ui.Button(label="Одобрить" if ok else "Отклонить", style=discord.ButtonStyle.success if ok else discord.ButtonStyle.danger,
                                           custom_id=f"rpfl:{d}:{rid}"))
        self.d, self.rid = d, rid

    @classmethod
    async def from_custom_id(cls, interaction, item, match, /):
        return cls(match["d"], int(match["id"]))

    async def callback(self, interaction: discord.Interaction):
        await decide(interaction, self.rid, self.d == "ok")


def request_embed(s, flow, block, ask_fields, answers, member, status="pending", reviewer=None):
    color = {"approved": "#16A34A", "denied": "#DC2626"}.get(status)
    e = make_embed(s, title=block.get("title") or flow.get("title"), color=color)
    e.set_author(name=f"{member.display_name} ({member.id})", icon_url=member.display_avatar.url)
    e.description = f"Заявитель: {member.mention}"
    for f in ask_fields:
        e.add_field(name=f["label"][:250], value=str(answers.get(f["key"]) or "—")[:1000], inline=f.get("style") != "long")
    txt = {"pending": "⏳ Ожидает рассмотрения", "approved": "✅ Одобрено", "denied": "❌ Отклонено"}[status]
    if reviewer:
        txt += f" · {reviewer.mention}"
    e.add_field(name="Статус", value=txt, inline=False)
    return e


async def _approval(ctx: Ctx, b: dict):
    db = ctx.bot.db
    ch = chan(ctx.guild, b.get("channel"))
    if not ch or not hasattr(ch, "send"):
        ctx.errors.append("канал для запросов не найден")
        return
    s = await db.settings(ctx.guild.id)
    cur = await db.run("INSERT INTO flow_requests(guild_id,flow_key,block_id,user_id,answers,status,created_at) VALUES(?,?,?,?,?, 'pending', ?)",
                       (str(ctx.guild.id), ctx.flow_key, b["id"], str(ctx.member.id), json.dumps(ctx.answers, ensure_ascii=False), now()))
    rid = cur
    ask = next((x for x in ctx.flow.get("blocks", []) if x["t"] == "ask"), None)
    fields = ask["fields"] if ask else []
    view = discord.ui.View(timeout=None)
    view.add_item(Decision("ok", rid))
    view.add_item(Decision("no", rid))
    pings = " ".join(f"<@&{r}>" for r in b.get("roles") or [])
    try:
        msg = await ch.send(pings or None, embed=request_embed(s, ctx.flow, b, fields, ctx.answers, ctx.member), view=view,
                            allowed_mentions=discord.AllowedMentions(roles=True))
    except discord.HTTPException:
        ctx.errors.append("не удалось отправить запрос в канал (нет доступа)")
        return
    await db.run("UPDATE flow_requests SET channel_id=?, message_id=? WHERE id=?", (str(ch.id), str(msg.id), rid))
    await ctx.say("📨 Запрос отправлен на рассмотрение. Результат придёт в личные сообщения.")
    ctx.stopped = True


async def decide(interaction: discord.Interaction, rid: int, approve: bool):
    bot, db = interaction.client, interaction.client.db
    r = await db.one("SELECT * FROM flow_requests WHERE id=?", (rid,))
    if not r:
        return await interaction.response.send_message("Запрос не найден.", ephemeral=True)
    if r["status"] != "pending":
        return await interaction.response.send_message("Этот запрос уже рассмотрен.", ephemeral=True)
    guild = interaction.guild
    flow = await db.item(guild.id, KIND, r["flow_key"])
    block = find_block((flow or {}).get("blocks"), r["block_id"]) if flow else None
    if not block:
        return await interaction.response.send_message("Сценарий изменён или удалён — запрос не может быть обработан.", ephemeral=True)
    s = await db.settings(guild.id)
    if not (is_staff(interaction.user, s) or has_any_role(interaction.user, block.get("roles") or [])):
        return await interaction.response.send_message("Рассматривать запросы может только назначенный состав.", ephemeral=True)
    await db.run("UPDATE flow_requests SET status=?, reviewer_id=?, decided_at=? WHERE id=?",
                 ("approved" if approve else "denied", str(interaction.user.id), now(), rid))
    answers = json.loads(r["answers"] or "{}")
    member = guild.get_member(int(r["user_id"]))
    if member is None:
        try:
            member = await guild.fetch_member(int(r["user_id"]))
        except discord.HTTPException:
            member = None
    if member is None:
        await interaction.response.edit_message(content="Заявитель уже не на сервере.", view=None)
        return
    ask = next((x for x in flow["blocks"] if x["t"] == "ask"), None)
    e = request_embed(s, flow, block, ask["fields"] if ask else [], answers, member, "approved" if approve else "denied", interaction.user)
    await interaction.response.edit_message(embed=e, view=None)
    ctx = Ctx(bot, guild, member, r["flow_key"], flow, answers, None, interaction.user, interaction.message.jump_url, dm_replies=True)
    await run_blocks(ctx, block["on_approve"] if approve else block["on_deny"])
    if ctx.errors:
        await interaction.followup.send("⚠️ " + "; ".join(dict.fromkeys(ctx.errors)), ephemeral=True)


class FlowModal(discord.ui.Modal):
    def __init__(self, bot, key, flow, ask):
        super().__init__(title=ask["title"][:45], timeout=900)
        self.bot, self.key, self.flow, self.ask_block = bot, key, flow, ask
        self.inputs = {}
        for f in ask["fields"][:5]:
            label = f["label"][:45]
            opts = [o.strip()[:100] for o in re.split(r"[,\n]", f.get("options") or "") if o.strip()][:25]
            if f["style"] == "select" and opts:
                sel = discord.ui.Select(options=[discord.SelectOption(label=o, value=o) for o in opts], required=bool(f["required"]), placeholder="Выберите…")
                self.add_item(discord.ui.Label(text=label, component=sel))
                self.inputs[f["key"]] = sel
            else:
                ti = discord.ui.TextInput(label=label, required=bool(f["required"]), max_length=1000 if f["style"] == "long" else 200,
                                          style=discord.TextStyle.paragraph if f["style"] == "long" else discord.TextStyle.short)
                self.add_item(ti)
                self.inputs[f["key"]] = ti

    async def on_submit(self, interaction: discord.Interaction):
        answers = {k: ((i.values[0] if i.values else "") if isinstance(i, discord.ui.Select) else (i.value or "")).strip() for k, i in self.inputs.items()}
        await execute(interaction, self.key, self.flow, answers, self.flow["blocks"][1:])


async def execute(interaction, key, flow, answers, blocks):
    await interaction.response.defer(ephemeral=True)
    ctx = Ctx(interaction.client, interaction.guild, interaction.user, key, flow, answers, interaction)
    await run_blocks(ctx, blocks)
    if ctx.errors:
        await interaction.followup.send("⚠️ " + "; ".join(dict.fromkeys(ctx.errors)), ephemeral=True)
    elif not ctx.said:
        await interaction.followup.send("✅ Готово.", ephemeral=True)


async def run_button(interaction: discord.Interaction, key: str):
    bot = interaction.client
    flow = await bot.db.item(interaction.guild_id, KIND, key)
    if not flow or not flow.get("enabled", True):
        return await interaction.response.send_message("Этот сценарий не найден или отключён.", ephemeral=True)
    blocks = flow.get("blocks") or []
    if blocks and blocks[0]["t"] == "ask":
        if not blocks[0]["fields"]:
            return await interaction.response.send_message("В сценарии пустой блок «Спросить».", ephemeral=True)
        return await interaction.response.send_modal(FlowModal(bot, key, flow, blocks[0]))
    await execute(interaction, key, flow, {}, blocks)


async def run_join(bot, member: discord.Member):
    for key, flow in (await bot.db.items(member.guild.id, KIND)).items():
        if flow.get("trigger") == "join" and flow.get("enabled", True):
            ctx = Ctx(bot, member.guild, member, key, flow, {}, None, dm_replies=True)
            await run_blocks(ctx, [b for b in flow["blocks"] if b["t"] != "ask"])
            if ctx.errors:
                log.warning("Сценарий %s: %s", key, "; ".join(ctx.errors))
