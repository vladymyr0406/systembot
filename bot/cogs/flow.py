"""Сценарии: регистрация кнопок «Одобрить/Отклонить» и запуск сценариев при входе на сервер."""
from discord.ext import commands

from .. import flows


class Flow(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        bot.add_dynamic_items(flows.Decision)

    async def cog_unload(self):
        self.bot.remove_dynamic_items(flows.Decision)

    @commands.Cog.listener()
    async def on_member_join(self, member):
        if not member.bot:
            await flows.run_join(self.bot, member)


async def setup(bot):
    await bot.add_cog(Flow(bot))
