import json
import os
import secrets
import sqlite3
import time

import config

_c = sqlite3.connect(os.path.join(config.DATA, "music.db"), check_same_thread=False)
_c.executescript(
    """
create table if not exists dash(user_id integer primary key, token text unique, expires real, by integer);
create table if not exists pl(id integer primary key autoincrement, user_id integer, name text, tracks text);
create table if not exists links(user_id integer, service text, token text, primary key(user_id, service));
"""
)


# ---------- дашборды ----------
def dash_set(uid: int, seconds: float | None, by: int) -> str:
    """Выдать/продлить дашборд. seconds=None — навсегда. Токен сохраняется при продлении."""
    row = _c.execute("select token from dash where user_id=?", (uid,)).fetchone()
    token = row[0] if row else secrets.token_urlsafe(24)
    exp = None if seconds is None else time.time() + seconds
    _c.execute("insert or replace into dash values(?,?,?,?)", (uid, token, exp, by))
    _c.commit()
    return token


def dash_info(uid: int):
    r = _c.execute("select token, expires from dash where user_id=?", (uid,)).fetchone()
    if not r or (r[1] and r[1] < time.time()):
        return None
    return {"token": r[0], "expires": r[1]}


def dash_user(token: str):
    r = _c.execute("select user_id, expires from dash where token=?", (token,)).fetchone()
    return r[0] if r and not (r[1] and r[1] < time.time()) else None


def dash_del(uid: int) -> bool:
    n = _c.execute("delete from dash where user_id=?", (uid,)).rowcount
    _c.commit()
    return n > 0


def dash_all():
    return _c.execute("select user_id, expires from dash order by user_id").fetchall()


# ---------- плейлисты ----------
def pl_save(uid: int, name: str, tracks: list, append: bool = False):
    row = _c.execute("select id, tracks from pl where user_id=? and name=?", (uid, name)).fetchone()
    if row:
        old = json.loads(row[1]) if append else []
        _c.execute("update pl set tracks=? where id=?", (json.dumps(old + tracks, ensure_ascii=False), row[0]))
    else:
        _c.execute("insert into pl(user_id, name, tracks) values(?,?,?)", (uid, name, json.dumps(tracks, ensure_ascii=False)))
    _c.commit()


def fav_add(uid: int, track: dict):
    pl_save(uid, "Любимое", [track], append=True)


def pl_list(uid: int):
    rows = _c.execute("select id, name, tracks from pl where user_id=? order by id", (uid,)).fetchall()
    return [{"id": r[0], "name": r[1], "n": len(json.loads(r[2]))} for r in rows]


def pl_get(uid: int, pid: int) -> list:
    r = _c.execute("select tracks from pl where user_id=? and id=?", (uid, pid)).fetchone()
    return json.loads(r[0]) if r else []


def pl_del(uid: int, pid: int):
    _c.execute("delete from pl where user_id=? and id=?", (uid, pid))
    _c.commit()


# ---------- привязанные аккаунты (токены лежат в открытом виде — храни data/ приватно) ----------
def link_set(uid: int, service: str, token: str):
    _c.execute("insert or replace into links values(?,?,?)", (uid, service, token))
    _c.commit()


def link_get(uid: int, service: str) -> str:
    r = _c.execute("select token from links where user_id=? and service=?", (uid, service)).fetchone()
    return r[0] if r else ""
