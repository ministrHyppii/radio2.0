from __future__ import annotations

import asyncio
import logging
import random
import shlex
import time

import aiohttp
import discord
import imageio_ffmpeg

import db
from sources import SRC, Track, ensure_stream

log = logging.getLogger("player")
FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()  # ffmpeg приезжает с pip, ставить на сервер не нужно

# эффект -> (фильтр ffmpeg, во сколько раз эффект меняет скорость воспроизведения)
FX = {
    "none": ("", 1.0),
    "nightcore": ("aresample=48000,asetrate=48000*1.25,aresample=48000", 1.25),
    "slowed": ("aresample=48000,asetrate=48000*0.85,aresample=48000,aecho=0.8:0.85:70:0.35", 0.85),
    "8d": ("apulsator=hz=0.12", 1.0),
}


def fmt(s) -> str:
    s = int(s)
    return f"{s // 60:02d}:{s % 60:02d}"


async def lyrics(t: Track):
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as s:
            async with s.get("https://lrclib.net/api/search", params={"q": t.label}) as r:
                for x in await r.json():
                    if x.get("plainLyrics"):
                        return f"**{x.get('artistName', '')} — {x.get('trackName', '')}**\n{x['plainLyrics']}"
    except Exception:
        pass


class Player:
    def __init__(self, bot, guild: discord.Guild):
        self.bot, self.guild = bot, guild
        self.queue: list[Track] = []
        self.history: list[Track] = []
        self.cur: Track | None = None
        self.volume = 1.0
        self.loop = "off"  # off | queue | track
        self.bass = self.mid = self.treble = 0
        self.speed, self.fx = 1.0, "none"
        self.offset, self.t0, self.paused = 0.0, 0.0, False
        self._gen = 0  # номер запуска: колбэки старых источников игнорируем
        self.panel: discord.Message | None = None
        self.text_channel = None
        self.sync_task, self.sync_mode = None, ""

    @property
    def vc(self) -> discord.VoiceClient | None:
        return self.guild.voice_client

    # ---------- время ----------
    def rate(self) -> float:
        return self.speed * FX[self.fx][1]

    def pos(self) -> float:
        if not self.cur:
            return 0.0
        if self.paused or not self.t0:
            return self.offset
        return self.offset + (time.monotonic() - self.t0) * self.rate()

    # ---------- фильтры ----------
    def filters(self) -> str:
        f = []
        if self.fx != "none":
            f.append(FX[self.fx][0])
        if self.speed != 1:
            f.append(f"atempo={self.speed}")
        if self.bass:
            f.append(f"bass=g={self.bass}:f=110")
        if self.mid:
            f.append(f"equalizer=f=1000:t=q:w=0.8:g={self.mid}")
        if self.treble:
            f.append(f"treble=g={self.treble}:f=3500")
        if self.bass or self.mid or self.treble:
            f.append("alimiter=limit=0.95")
        return ",".join(f)

    # ---------- воспроизведение ----------
    async def start(self, track: Track, seek: float = 0.0):
        if not self.vc:
            raise RuntimeError("Бот не в голосовом канале")
        self._gen += 1
        gen = self._gen
        await ensure_stream(track)
        before = []
        if track.stream.startswith("http"):  # для локальных файлов эти опции ffmpeg не принимает
            before = ["-reconnect 1", "-reconnect_streamed 1", "-reconnect_delay_max 5"]
            if ua := track.headers.get("User-Agent"):
                before.append(f"-user_agent {shlex.quote(ua)}")
            if ref := track.headers.get("Referer"):
                before.append(f"-referer {shlex.quote(ref)}")
        if seek > 0 and not track.live:
            before.append(f"-ss {seek:.2f}")
        opts = "-vn"
        if af := self.filters():
            opts += f" -af {shlex.quote(af)}"
        src = discord.FFmpegPCMAudio(track.stream, executable=FFMPEG, before_options=" ".join(before), options=opts)
        src = discord.PCMVolumeTransformer(src, self.volume)
        if self.vc.is_playing() or self.vc.is_paused():
            self.vc.stop()
        self.cur, self.offset, self.t0, self.paused = track, seek if not track.live else 0.0, time.monotonic(), False
        self.vc.play(src, after=lambda e, g=gen: asyncio.run_coroutine_threadsafe(self._after(g, e), self.bot.loop))
        await self.refresh_panel()

    async def _after(self, gen: int, err):
        if gen != self._gen:
            return
        if err:
            log.warning("ffmpeg: %s", err)
        if self.cur and time.monotonic() - self.t0 < 3:  # оборвалось сразу — источник не отдал звук
            await self.say(f"❌ Не удалось проиграть: {self.cur.label}. Смотри лог бота.")
        await self.next(auto=True)

    async def add(self, tracks: list[Track]):
        self.queue.extend(tracks)
        if self.cur is None:
            await self.next()
        else:
            await self.refresh_panel()

    async def next(self, auto: bool = False):
        cur = self.cur
        if cur and auto and self.loop == "track":
            try:
                return await self.start(cur)
            except Exception as e:
                await self.say(f"❌ {e}")
        if cur:
            self.history = (self.history + [cur])[-30:]
            if self.loop == "queue":
                self.queue.append(cur)
        self.cur = None
        while self.queue:
            t = self.queue.pop(0)
            try:
                return await self.start(t)
            except Exception as e:
                await self.say(f"❌ {t.label}: {e}")
        self.t0, self._gen = 0.0, self._gen + 1
        if self.vc and (self.vc.is_playing() or self.vc.is_paused()):
            self.vc.stop()
        await self.refresh_panel()

    async def prev(self):
        if not self.history:
            return
        t = self.history.pop()
        if self.cur:
            self.queue.insert(0, self.cur)
        await self.start(t)

    async def seek(self, delta: float):
        if self.cur and not self.cur.live:
            await self.start(self.cur, max(0.0, min(self.pos() + delta, max(self.cur.duration - 1, 0) or 1e9)))

    async def reapply(self):
        """Фильтры ffmpeg нельзя менять на лету — перезапускаем поток с той же секунды."""
        if self.cur and self.vc:
            was_paused, pos = self.paused, self.pos()
            await self.start(self.cur, pos)
            if was_paused:
                self.pause()

    def pause(self):
        if self.vc and self.vc.is_playing():
            self.offset, self.paused = self.pos(), True
            self.vc.pause()

    def resume(self):
        if self.vc and self.vc.is_paused():
            self.t0, self.paused = time.monotonic(), False
            self.vc.resume()

    def set_volume(self, v: float):
        self.volume = max(0.0, min(2.0, v))
        if self.vc and self.vc.source:
            self.vc.source.volume = self.volume

    async def stop(self):
        self.queue.clear()
        self.cur, self.t0, self.paused = None, 0.0, False
        self._gen += 1
        if self.vc and (self.vc.is_playing() or self.vc.is_paused()):
            self.vc.stop()

    async def leave(self):
        self.stop_sync()
        await self.stop()
        if self.vc:
            await self.vc.disconnect()
        if self.panel:
            try:
                await self.panel.edit(embed=discord.Embed(description="Бот отключён.", color=0x1F2023), view=None)
            except discord.HTTPException:
                pass
        self.bot.players.pop(self.guild.id, None)

    # ---------- синхронизация ----------
    def start_sync(self, uid: int, mode: str):
        import sync
        self.stop_sync()
        self.sync_mode = mode
        self.sync_task = asyncio.create_task(sync.follow(self.bot, self, uid, mode))

    def stop_sync(self):
        if self.sync_task:
            self.sync_task.cancel()
        self.sync_task, self.sync_mode = None, ""

    # ---------- единая точка действий: кнопки в Discord и дашборд ----------
    async def act(self, a: str, v=None):
        if a == "shuffle":
            random.shuffle(self.queue)
        elif a == "vdown":
            self.set_volume(self.volume - 0.1)
        elif a == "vup":
            self.set_volume(self.volume + 0.1)
        elif a == "vol":
            self.set_volume(float(v) / 100)
        elif a == "loop":
            self.loop = {"off": "queue", "queue": "track", "track": "off"}[self.loop]
        elif a == "rew":
            await self.seek(-10)
        elif a == "fwd":
            await self.seek(10)
        elif a == "seekto":
            await self.seek(float(v) - self.pos())
        elif a == "prev":
            await self.prev()
        elif a == "pause":
            self.resume() if self.paused else self.pause()
        elif a == "next":
            await self.next()
        elif a == "stop":
            await self.stop()
        elif a == "leave":
            return await self.leave()
        elif a in ("bass", "mid", "treble"):
            setattr(self, a, max(-12, min(12, int(v))))
            await self.reapply()
        elif a == "speed":
            self.speed = max(0.5, min(1.5, float(v)))
            await self.reapply()
        elif a == "fx":
            self.fx = v if v in FX else "none"
            await self.reapply()
        elif a == "reset":
            self.bass = self.mid = self.treble = 0
            self.speed, self.fx = 1.0, "none"
            await self.reapply()
        elif a == "remove":
            if 0 <= int(v) < len(self.queue):
                self.queue.pop(int(v))
        elif a == "clear":
            self.queue.clear()
        else:
            raise ValueError(f"Неизвестное действие: {a}")
        await self.refresh_panel()

    # ---------- панель ----------
    async def say(self, text: str):
        if self.text_channel:
            try:
                await self.text_channel.send(text[:1900])
            except discord.HTTPException:
                pass

    def embed(self) -> discord.Embed:
        t = self.cur
        e = discord.Embed(color=0x1F2023)
        if not t:
            e.description = "Ничего не играет. Включи музыку: `/play` или `/radio`"
            return e
        e.set_author(name="Сейчас играет")
        e.title = t.title[:250]
        if t.ref.startswith("http"):
            e.url = t.ref
        e.description = f"{t.artist}\n\n**Длительность:** {'эфир' if t.live else fmt(t.duration)}"
        if t.thumb:
            e.set_thumbnail(url=t.thumb)
        who = self.guild.get_member(t.requester)
        e.set_footer(text=f"{SRC[t.source]} • {len(self.queue)} в очереди • Добавлен: {who.display_name if who else '—'}")
        return e

    async def refresh_panel(self, resend: bool = False):
        if not self.text_channel:
            return
        if resend and self.panel:
            try:
                await self.panel.delete()
            except discord.HTTPException:
                pass
            self.panel = None
        kw = {"embed": self.embed(), "view": Panel(self)}
        try:
            if self.panel:
                await self.panel.edit(**kw)
            else:
                self.panel = await self.text_channel.send(**kw)
        except discord.HTTPException:
            try:
                self.panel = await self.text_channel.send(**kw)
            except discord.HTTPException:
                pass


class Panel(discord.ui.View):
    """Три ряда по пять кнопок — как на скриншоте VK Music Bot."""

    def __init__(self, p: Player):
        super().__init__(timeout=None)
        self.p = p
        S, G, R, B = (discord.ButtonStyle.secondary, discord.ButtonStyle.success,
                      discord.ButtonStyle.danger, discord.ButtonStyle.primary)
        loop_icon = "🔂" if p.loop == "track" else "🔁"
        rows = [
            [("🔀", "shuffle", S), ("🔉", "vdown", S), (f"{int(p.volume * 100)}%", "vol", S), ("🔊", "vup", S),
             (loop_icon, "loop", S if p.loop == "off" else B)],
            [("⏪", "rew", S), ("⏮", "prev", S), ("⏯", "pause", S), ("⏭", "next", S), ("⏩", "fwd", S)],
            [("➕", "fav", G), ("📜", "queue", S), ("🔤", "lyrics", S), ("⏹", "stop", S), ("🚪", "leave", R)],
        ]
        for r, row in enumerate(rows):
            for lab, act, style in row:
                b = discord.ui.Button(style=style, row=r, disabled=(act == "vol" or (act == "prev" and not p.history)))
                if act == "vol":
                    b.label = lab
                else:
                    b.emoji = lab
                b.callback = lambda i, a=act: self.on(i, a)
                self.add_item(b)

    async def on(self, i: discord.Interaction, a: str):
        p, vc = self.p, self.p.vc
        if not (vc and i.user.voice and i.user.voice.channel == vc.channel):
            return await i.response.send_message("Зайди в мой голосовой канал.", ephemeral=True)
        if a == "queue":
            txt = "\n".join(f"{n}. {t.label}" for n, t in enumerate(p.queue[:15], 1)) or "Очередь пуста."
            return await i.response.send_message(txt[:1900], ephemeral=True)
        if a == "fav":
            if not p.cur:
                return await i.response.send_message("Ничего не играет.", ephemeral=True)
            db.fav_add(i.user.id, p.cur.dump())
            return await i.response.send_message("Добавлено в плейлист «Любимое».", ephemeral=True)
        if a == "lyrics":
            await i.response.defer(ephemeral=True, thinking=True)
            txt = await lyrics(p.cur) if p.cur else None
            return await i.followup.send((txt or "Текст не найден.")[:1900], ephemeral=True)
        await i.response.defer()
        try:
            await p.act(a)
        except Exception as e:
            await i.followup.send(f"❌ {e}", ephemeral=True)
