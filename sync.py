"""Три способа «синхронизации» — бот повторяет трек и позицию пользователя:
  yandex  — настоящий ynison (состояние плеера Яндекс Музыки)
  agent   — ПК-агент (agent/sync_agent.py) шлёт, что играет в Windows: ВК, YouTube Music, Звук, Spotify и т.д.
  discord — читаем статус Discord: Spotify-интеграция и RPC-программы (например WinYandexMusicRPC)
"""
import asyncio
import logging
import time

import discord

import config
import db
import sources
from ynison import ynison_state

log = logging.getLogger("sync")


async def snap(bot, p, uid: int, mode: str):
    if mode == "yandex":
        token = db.link_get(uid, "yandex") or (config.YANDEX_TOKEN if uid == config.OWNER_ID else "")
        if not token:
            raise RuntimeError("Нет токена Яндекса — привяжи его в дашборде (вкладка «Синк»)")
        s = await ynison_state(token)
        if not s:
            return None
        c = await sources.ym_client(token)
        tr = (await c.tracks([s["id"]]))[0]
        return {"key": f"ym{s['id']}", "track": sources._ym_track(tr), "pos": s["progress"], "playing": not s["paused"]}

    if mode == "agent":
        d = bot.nowplaying.get(uid)
        if not d or time.time() - d["ts"] > 20 or not d.get("title"):
            return None
        return {"key": f"{d['artist']}|{d['title']}", "q": f"{d['artist']} {d['title']}".strip(),
                "pos": d.get("pos", 0), "playing": d.get("playing", True)}

    if mode == "discord":
        m = p.guild.get_member(uid)
        for a in (m.activities if m else []):
            if isinstance(a, discord.Spotify):
                return {"key": a.track_id, "q": f"{a.artist.split(';')[0]} {a.title}",
                        "pos": (discord.utils.utcnow() - a.start).total_seconds(), "playing": True}
            if getattr(a, "type", None) == discord.ActivityType.listening and getattr(a, "details", None):
                return {"key": f"{a.name}|{a.details}|{a.state}", "q": f"{a.state or ''} {a.details}".strip(),
                        "pos": 0, "playing": True}
    return None


async def follow(bot, p, uid: int, mode: str):
    last = None
    while True:
        try:
            s = await snap(bot, p, uid, mode)
            if s:
                if s["key"] != last:
                    last = s["key"]
                    t = s.get("track") or await sources.search_best(s["q"])
                    if t and p.vc:
                        t.requester = uid
                        await p.start(t, max(0.0, s["pos"] + 2))  # +2 с на поиск и буферизацию
                        await p.refresh_panel()
                if p.cur:
                    if s["playing"] and p.paused:
                        p.resume()
                    elif not s["playing"] and not p.paused:
                        p.pause()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("sync %s: %s", mode, e)
        await asyncio.sleep(5)
