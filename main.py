import asyncio
import logging

import discord
import uvicorn
from discord.ext import commands

import config
import db
from player import Player
from web.server import create_app

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


class MusicBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.default()
        intents.presences = intents.members = config.USE_PRESENCE
        super().__init__(command_prefix="m.", intents=intents)
        self.players: dict[int, Player] = {}
        self.nowplaying: dict[int, dict] = {}  # то, что присылает ПК-агент

    def get_player(self, guild: discord.Guild) -> Player:
        p = self.players.get(guild.id)
        if not p:
            p = self.players[guild.id] = Player(self, guild)
        return p

    async def setup_hook(self):
        db.dash_set(config.OWNER_ID, None, config.OWNER_ID)  # у владельца вечный дашборд
        await self.load_extension("cogs.music")
        await self.tree.sync()
        server = uvicorn.Server(uvicorn.Config(create_app(self), host=config.DASH_HOST, port=config.DASH_PORT, log_level="warning"))
        self._web = asyncio.create_task(server.serve())
        logging.info("Дашборд: %s", config.DASH_URL)

    async def on_ready(self):
        logging.info("Вошёл как %s", self.user)
        info = db.dash_info(config.OWNER_ID)
        logging.info("Ссылка владельца: %s/?t=%s", config.DASH_URL, info["token"])


if __name__ == "__main__":
    if not config.TOKEN:
        raise SystemExit("Задай DISCORD_TOKEN в переменных окружения или в .env")
    MusicBot().run(config.TOKEN, log_handler=None)
