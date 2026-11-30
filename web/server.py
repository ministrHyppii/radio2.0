from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

import db
import sources
from sources import SRC, Track


class Cmd(BaseModel):
    a: str
    v: Any = None


class Play(BaseModel):
    q: str
    source: str = "auto"


class Name(BaseModel):
    name: str


class Link(BaseModel):
    service: str
    token: str


class NowPlaying(BaseModel):
    artist: str = ""
    title: str = ""
    pos: float = 0
    playing: bool = True


def tj(t: Track | None):
    if not t:
        return None
    return {"title": t.title, "artist": t.artist, "dur": t.duration, "src": SRC[t.source], "thumb": t.thumb, "live": t.live}


def create_app(bot) -> FastAPI:
    app = FastAPI(title="Music dashboard", docs_url=None, redoc_url=None)
    static = Path(__file__).parent / "static"

    def who(token) -> int:
        uid = db.dash_user(token or "")
        if not uid:
            raise HTTPException(401, "Дашборд не выдан или срок доступа истёк")
        return uid

    def find(uid: int):
        for g in bot.guilds:
            vc = g.voice_client
            if vc and vc.channel and uid in vc.channel.voice_states:
                return bot.get_player(g)

    async def join(uid: int):
        """Плеер сервера, где ты в голосовом канале. Если бота там нет — он зайдёт к тебе."""
        if p := find(uid):
            return p
        for g in bot.guilds:
            for ch in g.voice_channels:
                if uid in ch.voice_states:
                    if g.voice_client:
                        await g.voice_client.move_to(ch)
                    else:
                        await ch.connect(self_deaf=True)
                    return bot.get_player(g)
        raise HTTPException(400, "Зайди в голосовой канал на сервере, где есть бот")

    @app.get("/")
    async def index():
        return FileResponse(static / "index.html")

    @app.get("/api/state")
    async def state(x_token: str | None = Header(None)):
        uid = who(x_token)
        p = find(uid)
        out = {"uid": str(uid), "expires": db.dash_info(uid)["expires"], "pl": db.pl_list(uid),
               "radio": list(sources.RADIO), "yandex": bool(db.link_get(uid, "yandex")), "on": bool(p)}
        if p:
            out.update(guild=p.guild.name, paused=p.paused, pos=p.pos(), rate=p.rate(), loop=p.loop,
                       vol=int(p.volume * 100), bass=p.bass, mid=p.mid, treble=p.treble, speed=p.speed, fx=p.fx,
                       sync=p.sync_mode if p.sync_task else "", cur=tj(p.cur), queue=[tj(t) for t in p.queue[:100]])
        return out

    @app.post("/api/do")
    async def do(c: Cmd, x_token: str | None = Header(None)):
        uid = who(x_token)
        p = find(uid)
        if not p:
            raise HTTPException(400, "Ты не в голосовом канале с ботом")
        try:
            if c.a == "sync":
                p.start_sync(uid, str(c.v))
            elif c.a == "unsync":
                p.stop_sync()
            else:
                await p.act(c.a, c.v)
        except Exception as e:
            raise HTTPException(400, str(e))
        return {"ok": True}

    @app.post("/api/play")
    async def play(b: Play, x_token: str | None = Header(None)):
        uid = who(x_token)
        p = await join(uid)
        try:
            tracks = await sources.resolve_input(b.q, b.source)
        except Exception as e:
            raise HTTPException(400, str(e))
        if not tracks:
            raise HTTPException(404, "Ничего не найдено")
        for t in tracks:
            t.requester = uid
        await p.add(tracks)
        return {"n": len(tracks)}

    @app.post("/api/radio")
    async def radio(b: Name, x_token: str | None = Header(None)):
        uid = who(x_token)
        p = await join(uid)
        tracks = sources.direct(b.name) if b.name.startswith("http") else await sources.radio_find(b.name)
        if not tracks:
            raise HTTPException(404, "Станция не найдена")
        tracks[0].requester = uid
        await p.add(tracks)
        return {"ok": True}

    @app.post("/api/pl")
    async def pl_save(b: Name, x_token: str | None = Header(None)):
        uid = who(x_token)
        p = find(uid)
        tracks = (([p.cur] if p.cur else []) + p.queue) if p else []
        if not tracks:
            raise HTTPException(400, "Нечего сохранять — очередь пуста")
        db.pl_save(uid, b.name.strip()[:40] or "Плейлист", [t.dump() for t in tracks])
        return {"ok": True}

    @app.post("/api/pl/{pid}/load")
    async def pl_load(pid: int, x_token: str | None = Header(None)):
        uid = who(x_token)
        rows = db.pl_get(uid, pid)
        if not rows:
            raise HTTPException(404, "Плейлист пуст или не найден")
        p = await join(uid)
        tracks = [Track.load(d) for d in rows]
        for t in tracks:
            t.requester = uid
        await p.add(tracks)
        return {"n": len(tracks)}

    @app.delete("/api/pl/{pid}")
    async def pl_del(pid: int, x_token: str | None = Header(None)):
        db.pl_del(who(x_token), pid)
        return {"ok": True}

    @app.post("/api/link")
    async def link(b: Link, x_token: str | None = Header(None)):
        uid = who(x_token)
        if b.service != "yandex":
            raise HTTPException(400, "Пока поддерживается только yandex")
        db.link_set(uid, "yandex", b.token.strip())
        return {"ok": True}

    @app.post("/api/nowplaying")
    async def nowplaying(b: NowPlaying, x_token: str | None = Header(None)):
        bot.nowplaying[who(x_token)] = {**b.model_dump(), "ts": time.time()}
        return {"ok": True}

    return app
