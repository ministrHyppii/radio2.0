import discord
from discord import app_commands
from discord.ext import commands

import config
import db
import sources

C = app_commands.Choice
SOURCES = [C(name=n, value=v) for n, v in [
    ("Авто (YouTube)", "auto"), ("Яндекс Музыка", "yandex"), ("ВКонтакте", "vk"), ("YouTube", "youtube"),
    ("SoundCloud", "soundcloud"), ("Hitmo", "hitmo"), ("Spotify", "spotify"), ("Звук (по ссылке)", "zvuk")]]
PERIODS = {"day": 86400, "week": 7 * 86400, "month": 30 * 86400, "year": 365 * 86400, "forever": None}
PERIOD_CHOICES = [C(name=n, value=v) for n, v in [
    ("День", "day"), ("Неделя", "week"), ("Месяц", "month"), ("Год", "year"), ("Навсегда", "forever")]]


class Music(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def join(self, i: discord.Interaction):
        """Подключаемся к каналу автора (после i.response.defer())."""
        if not (i.user.voice and i.user.voice.channel):
            await i.followup.send("Сначала зайди в голосовой канал.", ephemeral=True)
            return None
        ch, vc = i.user.voice.channel, i.guild.voice_client
        if not vc:
            await ch.connect(self_deaf=True)
        elif vc.channel != ch:
            await vc.move_to(ch)
        p = self.bot.get_player(i.guild)
        p.text_channel = i.channel
        return p

    def player(self, i):
        return self.bot.players.get(i.guild_id)

    # ---------------- воспроизведение ----------------
    @app_commands.command(name="play", description="Включить трек, ссылку или плейлист")
    @app_commands.describe(query="Название или ссылка", source="Где искать (если это название)")
    @app_commands.choices(source=SOURCES)
    @app_commands.guild_only()
    async def play(self, i: discord.Interaction, query: str, source: C[str] | None = None):
        await i.response.defer()
        p = await self.join(i)
        if not p:
            return
        try:
            tracks = await sources.resolve_input(query, source.value if source else "auto")
        except Exception as e:
            return await i.followup.send(f"❌ {e}")
        if not tracks:
            return await i.followup.send("Ничего не найдено.")
        for t in tracks:
            t.requester = i.user.id
        await p.add(tracks)
        more = f" и ещё {len(tracks) - 1}" if len(tracks) > 1 else ""
        await i.followup.send(f"✅ {tracks[0].label}{more}")

    @app_commands.command(name="radio", description="Включить радио: Comedy Radio, Европа Плюс и другие")
    @app_commands.describe(name="Станция из списка, любое название или прямая ссылка на поток")
    @app_commands.guild_only()
    async def radio(self, i: discord.Interaction, name: str):
        await i.response.defer()
        p = await self.join(i)
        if not p:
            return
        tracks = sources.direct(name) if name.startswith("http") else await sources.radio_find(name)
        if not tracks:
            return await i.followup.send("Станция не найдена. Попробуй другое название или пришли ссылку на поток.")
        tracks[0].requester = i.user.id
        await p.add(tracks)
        await i.followup.send(f"📻 {tracks[0].title}")

    @radio.autocomplete("name")
    async def radio_ac(self, i: discord.Interaction, cur: str):
        return [C(name=k, value=k) for k in sources.RADIO if cur.lower() in k.lower()][:25]

    # ---------------- управление ----------------
    @app_commands.command(name="panel", description="Показать панель управления заново")
    @app_commands.guild_only()
    async def panel(self, i: discord.Interaction):
        p = self.player(i)
        if not p:
            return await i.response.send_message("Бот не в голосовом канале.", ephemeral=True)
        await i.response.send_message("Панель ниже 👇", ephemeral=True)
        p.text_channel = i.channel
        await p.refresh_panel(resend=True)

    @app_commands.command(name="queue", description="Показать очередь")
    @app_commands.guild_only()
    async def queue(self, i: discord.Interaction):
        p = self.player(i)
        lines = [f"**Сейчас:** {p.cur.label}"] if p and p.cur else []
        lines += [f"{n}. {t.label}" for n, t in enumerate((p.queue if p else [])[:20], 1)]
        await i.response.send_message("\n".join(lines) or "Очередь пуста.", ephemeral=True)

    @app_commands.command(name="skip", description="Следующий трек")
    @app_commands.guild_only()
    async def skip(self, i: discord.Interaction):
        p = self.player(i)
        if not p:
            return await i.response.send_message("Ничего не играет.", ephemeral=True)
        await i.response.send_message("⏭")
        await p.act("next")

    @app_commands.command(name="stop", description="Остановить и очистить очередь")
    @app_commands.guild_only()
    async def stop(self, i: discord.Interaction):
        p = self.player(i)
        if p:
            await p.act("stop")
        await i.response.send_message("⏹")

    @app_commands.command(name="leave", description="Отключить бота от голосового канала")
    @app_commands.guild_only()
    async def leave(self, i: discord.Interaction):
        p = self.player(i)
        if p:
            await p.act("leave")
        await i.response.send_message("👋")

    @app_commands.command(name="volume", description="Громкость 0–200%")
    @app_commands.guild_only()
    async def volume(self, i: discord.Interaction, percent: app_commands.Range[int, 0, 200]):
        p = self.player(i)
        if not p:
            return await i.response.send_message("Бот не в голосовом канале.", ephemeral=True)
        await p.act("vol", percent)
        await i.response.send_message(f"🔊 {percent}%")

    @app_commands.command(name="bass", description="Бас от −12 до +12 дБ")
    @app_commands.guild_only()
    async def bass(self, i: discord.Interaction, db_gain: app_commands.Range[int, -12, 12]):
        p = self.player(i)
        if not p:
            return await i.response.send_message("Бот не в голосовом канале.", ephemeral=True)
        await i.response.defer()
        await p.act("bass", db_gain)
        await i.followup.send(f"🎚 Бас: {db_gain:+d} дБ")

    # ---------------- синхронизация ----------------
    @app_commands.command(name="sync", description="Бот повторяет то, что ты слушаешь")
    @app_commands.describe(mode="Откуда брать, что ты слушаешь")
    @app_commands.choices(mode=[
        C(name="Яндекс Музыка (ynison)", value="yandex"),
        C(name="ПК-агент: ВК, YouTube Music, Звук…", value="agent"),
        C(name="Статус Discord: Spotify / RPC", value="discord")])
    @app_commands.guild_only()
    async def sync(self, i: discord.Interaction, mode: C[str]):
        await i.response.defer()
        if mode.value == "discord" and not config.USE_PRESENCE:
            return await i.followup.send("Включи `USE_PRESENCE=1` и Presence + Server Members Intent в портале разработчика.")
        p = await self.join(i)
        if not p:
            return
        p.start_sync(i.user.id, mode.value)
        await i.followup.send(f"🔄 Синхронизация: {mode.name}. Останавливается командой `/unsync`.")

    @app_commands.command(name="unsync", description="Выключить синхронизацию")
    @app_commands.guild_only()
    async def unsync(self, i: discord.Interaction):
        p = self.player(i)
        if p:
            p.stop_sync()
        await i.response.send_message("Синхронизация выключена.")

    # ---------------- дашборд ----------------
    @app_commands.command(name="dashboard", description="Личная ссылка на твой дашборд")
    async def dashboard(self, i: discord.Interaction):
        info = db.dash_info(i.user.id)
        if not info:
            return await i.response.send_message("У тебя нет дашборда. Его выдаёт владелец бота.", ephemeral=True)
        until = f"до <t:{int(info['expires'])}:f>" if info["expires"] else "бессрочно"
        await i.response.send_message(f"🎛 {config.DASH_URL}/?t={info['token']}\nДоступ {until}. Ссылка личная — не передавай.", ephemeral=True)

    @app_commands.command(name="dash_create", description="[владелец] Выдать дашборд")
    @app_commands.choices(period=PERIOD_CHOICES)
    async def dash_create(self, i: discord.Interaction, user: discord.User, period: C[str]):
        if i.user.id != config.OWNER_ID:
            return await i.response.send_message("Только для владельца.", ephemeral=True)
        token = db.dash_set(user.id, PERIODS[period.value], i.user.id)
        link = f"{config.DASH_URL}/?t={token}"
        try:
            await user.send(f"🎛 Тебе выдан дашборд ({period.name.lower()}): {link}\nСсылка личная — не передавай.")
            sent = "Ссылка отправлена ему в личку."
        except discord.HTTPException:
            sent = "Личка закрыта — он получит ссылку командой `/dashboard`."
        await i.response.send_message(f"✅ Дашборд для {user.mention}: {period.name.lower()}. {sent}", ephemeral=True)

    @app_commands.command(name="dash_delete", description="[владелец] Удалить дашборд")
    async def dash_delete(self, i: discord.Interaction, user: discord.User):
        if i.user.id != config.OWNER_ID:
            return await i.response.send_message("Только для владельца.", ephemeral=True)
        if user.id == config.OWNER_ID:
            return await i.response.send_message("Дашборд владельца бессрочный и не удаляется.", ephemeral=True)
        ok = db.dash_del(user.id)
        await i.response.send_message("🗑 Удалён." if ok else "У него не было дашборда.", ephemeral=True)

    @app_commands.command(name="dash_list", description="[владелец] Список выданных дашбордов")
    async def dash_list(self, i: discord.Interaction):
        if i.user.id != config.OWNER_ID:
            return await i.response.send_message("Только для владельца.", ephemeral=True)
        rows = [f"<@{u}> — {'навсегда' if not e else f'до <t:{int(e)}:f>'}" for u, e in db.dash_all()]
        await i.response.send_message("\n".join(rows) or "Пока никого.", ephemeral=True)


async def setup(bot):
    await bot.add_cog(Music(bot))
