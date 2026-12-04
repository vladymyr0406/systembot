"""Режим технических работ: кнопки и команды отвечают «ведутся тех. работы», в канал уходит объявление,
у бота меняется статус. Администрация (если разрешено) может пользоваться ботом как обычно."""
import discord

from .util import chan, is_staff, make_embed

EXEMPT = {"setting", "status", "backup", "maintenance"}


def notice(s: dict) -> str:
    t = s.get("maintenance_text") or "Ведутся технические работы."
    if s.get("maintenance_until"):
        t += f"\n⏱ {s['maintenance_until']}"
    return "🛠 " + t


def blocked(s: dict, member) -> bool:
    """True — этому человеку сейчас пользоваться ботом нельзя."""
    if not s.get("maintenance_on"):
        return False
    return not (s.get("maintenance_staff_bypass", True) and isinstance(member, discord.Member) and is_staff(member, s))


async def apply(bot, guild: discord.Guild, on: bool, announce: bool = True):
    s = await bot.db.settings(guild.id)
    await refresh_presence(bot)
    ch = chan(guild, s.get("maintenance_channel"))
    if announce and ch and hasattr(ch, "send"):
        try:
            if on:
                e = make_embed(s, title="🛠 Технические работы", desc=s.get("maintenance_text") or "", color="#D97706")
                if s.get("maintenance_until"):
                    e.add_field(name="Ориентировочно", value=s["maintenance_until"], inline=False)
            else:
                e = make_embed(s, title="✅ Технические работы завершены", desc="Бот снова работает в обычном режиме.", color="#16A34A")
            await ch.send(embed=e)
        except discord.HTTPException:
            pass


async def refresh_presence(bot):
    on = False
    for g in bot.guilds:
        s = await bot.db.settings(g.id)
        if s.get("maintenance_on") and s.get("maintenance_presence", True):
            on = True
            break
    if on:
        await bot.change_presence(status=discord.Status.dnd, activity=discord.Activity(type=discord.ActivityType.playing, name="🛠 Технические работы"))
    else:
        await bot.change_presence(status=discord.Status.online, activity=discord.Activity(type=discord.ActivityType.watching, name="за порядком • /help"))
