from __future__ import annotations

import asyncio
import html as htmllib
import json
import os
import re
import tempfile
import time
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

import aiohttp
import yt_dlp

import config

SRC = {
    "youtube": "YouTube", "yandex": "Яндекс Музыка", "vk": "ВКонтакте", "soundcloud": "SoundCloud",
    "hitmo": "Hitmo", "spotify": "Spotify", "zvuk": "Звук", "radio": "Радио", "direct": "Ссылка",
}
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"}


@dataclass
class Track:
    title: str
    artist: str = ""
    duration: int = 0
    source: str = "youtube"
    ref: str = ""        # страница / id / запрос, по которому добываем поток
    stream: str = ""     # прямая ссылка на аудио
    thumb: str = ""
    live: bool = False   # радио/эфир: без перемотки
    requester: int = 0
    headers: dict = field(default_factory=dict)
    stream_at: float = 0.0

    @property
    def label(self) -> str:
        return f"{self.artist} — {self.title}" if self.artist else self.title

    def dump(self) -> dict:
        keep = self.source in ("radio", "direct")  # у остальных ссылки протухают — найдём заново
        return {"title": self.title, "artist": self.artist, "duration": self.duration, "source": self.source,
                "ref": self.ref, "thumb": self.thumb, "live": self.live, "stream": self.stream if keep else ""}

    @staticmethod
    def load(d: dict) -> "Track":
        return Track(d["title"], d.get("artist", ""), d.get("duration", 0), d.get("source", "youtube"),
                     d.get("ref", ""), d.get("stream", ""), d.get("thumb", ""), d.get("live", False))


async def _get(url, params=None, js=False, headers=None):
    async with aiohttp.ClientSession(headers=headers or UA, timeout=aiohttp.ClientTimeout(total=15)) as s:
        async with s.get(url, params=params) as r:
            r.raise_for_status()
            return await r.json(content_type=None) if js else await r.text()


# ======================= yt-dlp: YouTube / SoundCloud =======================
def _extract(q, **kw):
    o = {"format": "bestaudio/best", "quiet": True, "no_warnings": False, "noplaylist": True, "skip_download": True}
    if config.COOKIES:
        o["cookiefile"] = config.COOKIES
    o.update(kw)
    with yt_dlp.YoutubeDL(o) as y:
        return y.extract_info(q, download=False)


CACHE = Path(tempfile.gettempdir()) / "musicbot-cache"


def _download(url: str) -> str:
    """YouTube отдаёт ffmpeg 403, если он сам ходит по ссылке. Поэтому качаем аудио через yt-dlp
    (те же заголовки, cookies и клиент, что при поиске) и отдаём ffmpeg готовый файл."""
    CACHE.mkdir(parents=True, exist_ok=True)
    files = sorted(CACHE.iterdir(), key=lambda f: f.stat().st_mtime, reverse=True)
    for f in files[40:]:  # храним последние 40 файлов
        f.unlink(missing_ok=True)
    o = {"format": "bestaudio/best", "quiet": True, "no_warnings": False, "noplaylist": True, "retries": 3,
         "outtmpl": str(CACHE / "%(extractor)s-%(id)s.%(ext)s")}
    if config.COOKIES:
        o["cookiefile"] = config.COOKIES
    with yt_dlp.YoutubeDL(o) as y:
        info = y.extract_info(url, download=True)
        info = (info.get("entries") or [info])[0]
        path = info["requested_downloads"][0]["filepath"]
    os.utime(path)
    return path


def _yt_track(e: dict, src: str) -> Track:
    url = e.get("webpage_url") or e.get("url") or ""
    if src == "youtube" and e.get("id") and not url.startswith("http"):
        url = f"https://www.youtube.com/watch?v={e['id']}"
    thumb = e.get("thumbnail") or ((e.get("thumbnails") or [{}])[-1].get("url", ""))
    return Track(e.get("title") or "?", e.get("uploader") or e.get("channel") or "", int(e.get("duration") or 0),
                 src, url, thumb=thumb, live=bool(e.get("is_live")))


async def yt_search(src: str, q: str, n: int = 5):
    prefix = "ytsearch" if src == "youtube" else "scsearch"
    info = await asyncio.to_thread(_extract, f"{prefix}{n}:{q}", extract_flat=True)
    return [_yt_track(e, src) for e in (info.get("entries") or []) if e]


async def yt_url(url: str, src: str):
    plist = any(x in url for x in ("/playlist", "/sets/", "/albums"))
    info = await asyncio.to_thread(_extract, url, extract_flat="in_playlist", noplaylist=not plist)
    if info.get("entries"):
        return [_yt_track(e, src) for e in info["entries"][:100] if e]
    t = _yt_track(info, src)
    t.stream, t.headers, t.stream_at = info.get("url", ""), info.get("http_headers", {}), time.time()
    return [t]


# ======================= Яндекс Музыка =======================
_ym: dict = {}


async def ym_client(token: str | None = None):
    token = token or config.YANDEX_TOKEN
    if not token:
        raise RuntimeError("Яндекс: не задан YANDEX_TOKEN")
    if token not in _ym:
        from yandex_music import ClientAsync
        _ym[token] = await ClientAsync(token).init()
    return _ym[token]


def _ym_track(t) -> Track:
    cu = getattr(t, "cover_uri", None)
    return Track(t.title or "?", ", ".join(t.artists_name()), int((t.duration_ms or 0) / 1000), "yandex", str(t.id),
                 thumb=f"https://{cu.replace('%%', '400x400')}" if cu else "")


async def ym_search(q: str, n: int = 5):
    c = await ym_client()
    r = await c.search(q, type_="track")
    return [_ym_track(t) for t in (r.tracks.results[:n] if r and r.tracks else [])]


async def ym_stream(tid: str) -> str:
    c = await ym_client()
    tr = (await c.tracks([tid]))[0]
    infos = await tr.get_download_info_async(get_direct_links=True)
    mp3 = [i for i in infos if i.codec == "mp3"] or infos
    return max(mp3, key=lambda i: i.bitrate_in_kbps).direct_link


async def ym_url(url: str):
    c = await ym_client()
    if m := re.search(r"/track/(\d+)", url):
        return [_ym_track(t) for t in await c.tracks([m.group(1)])]
    if m := re.search(r"/album/(\d+)", url):
        a = await c.albums_with_tracks(int(m.group(1)))
        return [_ym_track(t) for v in (a.volumes or []) for t in v]
    if m := re.search(r"/users/([^/]+)/playlists/(\d+)", url):
        pl = await c.users_playlists(int(m.group(2)), m.group(1))
        pl = pl[0] if isinstance(pl, list) else pl
        return [_ym_track(s.track) for s in await pl.fetch_tracks_async() if s.track]
    return []


# ======================= ВКонтакте (vkpymusic, неофициально) =======================
_vk = None


async def vk_search(q: str, n: int = 5):
    global _vk
    if not config.VK_TOKEN:
        raise RuntimeError("ВК: не задан VK_TOKEN")
    if _vk is None:
        from vkpymusic import Service
        _vk = Service(config.VK_UA, config.VK_TOKEN)
    songs = await asyncio.to_thread(_vk.search_songs_by_text, q, n)
    return [Track(s.title, s.artist, int(s.duration or 0), "vk", str(getattr(s, "track_id", "")),
                  stream=s.url, stream_at=time.time()) for s in (songs or [])]


# ======================= Hitmo (парсинг, домен меняется -> HITMO_BASE) =======================
async def hitmo_search(q: str, n: int = 5):
    from bs4 import BeautifulSoup
    page = await _get(f"{config.HITMO_BASE}/search?q={urllib.parse.quote(q)}")
    out = []
    for li in BeautifulSoup(page, "html.parser").select("li.tracks__item")[:n]:
        a, ti, ar, du = (li.select_one(s) for s in ("a.track__download-btn", ".track__title", ".track__desc", ".track__fulltime"))
        if not (a and ti):
            continue
        secs = 0
        if du and ":" in du.text:
            m, s = du.text.strip().split(":")[-2:]
            secs = int(m) * 60 + int(s)
        out.append(Track(ti.text.strip(), ar.text.strip() if ar else "", secs, "hitmo", stream=a["href"],
                         stream_at=time.time(), headers={"Referer": config.HITMO_BASE + "/", **UA}))
    return out


# ======================= Spotify: только метаданные, звук берём с YouTube =======================
def _sp():
    if not (config.SPOTIFY_ID and config.SPOTIFY_SECRET):
        raise RuntimeError("Spotify: задай SPOTIFY_CLIENT_ID и SPOTIFY_CLIENT_SECRET")
    from spotipy import Spotify
    from spotipy.oauth2 import SpotifyClientCredentials
    return Spotify(auth_manager=SpotifyClientCredentials(client_id=config.SPOTIFY_ID, client_secret=config.SPOTIFY_SECRET))


def _sp_track(t: dict) -> Track:
    imgs = (t.get("album") or {}).get("images") or []
    return Track(t["name"], ", ".join(a["name"] for a in t["artists"]), int(t["duration_ms"] / 1000), "spotify",
                 t.get("external_urls", {}).get("spotify", ""), thumb=imgs[0]["url"] if imgs else "")


async def sp_search(q: str, n: int = 5):
    r = await asyncio.to_thread(lambda: _sp().search(q, limit=n, type="track"))
    return [_sp_track(t) for t in r["tracks"]["items"]]


async def sp_url(url: str):
    kind, _id = re.search(r"/(track|album|playlist)/(\w+)", url).groups()

    def work():
        sp = _sp()
        if kind == "track":
            return [_sp_track(sp.track(_id))]
        if kind == "album":
            alb = sp.album(_id)
            return [_sp_track({**t, "album": alb}) for t in alb["tracks"]["items"]]
        items = sp.playlist_items(_id, limit=100)["items"]
        return [_sp_track(i["track"]) for i in items if i.get("track")]

    return await asyncio.to_thread(work)


# ======================= Звук: читаем название со страницы, звук берём с YouTube =======================
async def zvuk_url(url: str):
    page = await _get(url)
    m = re.search(r'<meta[^>]+property="og:title"[^>]+content="([^"]+)"', page)
    if not m:
        raise RuntimeError("Звук: не смог прочитать ссылку — пришли название текстом")
    return [Track(htmllib.unescape(m.group(1)), "", 0, "zvuk", url)]


# ======================= Радио =======================
RADIO: dict = json.loads((Path(__file__).parent / "radio.json").read_text("utf-8"))
MIRRORS = ["https://de1.api.radio-browser.info", "https://fi1.api.radio-browser.info", "https://at1.api.radio-browser.info"]


async def _rb(name: str, ru: bool):
    params = {"name": name, "order": "votes", "reverse": "true", "hidebroken": "true", "limit": 8}
    if ru:
        params["countrycode"] = "RU"
    for m in MIRRORS:
        try:
            return await _get(f"{m}/json/stations/search", params, js=True)
        except Exception:
            continue
    return []


async def radio_find(name: str):
    key = next((k for k in RADIO if k.lower() == name.lower().strip()), None)
    preset = RADIO.get(key) if key else None
    if preset and preset.get("url"):  # вручную вписанная прямая ссылка важнее поиска
        return [Track(key, "Радио", 0, "radio", stream=preset["url"], live=True)]
    for term in (preset["search"] if preset else [name]):
        res = await _rb(term, ru=bool(preset))
        res.sort(key=lambda s: s["name"].strip().lower() != term.lower())  # точное имя вперёд, дальше по голосам
        if res:
            s = res[0]
            return [Track(s["name"].strip(), "Радио", 0, "radio", s.get("homepage", ""),
                          stream=s.get("url_resolved") or s["url"], thumb=s.get("favicon", ""), live=True)]
    return []


def direct(url: str):
    return [Track(url.rstrip("/").split("/")[-1] or url, "", 0, "direct", url, stream=url, live=True)]


# ======================= общий вход =======================
def detect(url: str) -> str:
    h = urllib.parse.urlparse(url).netloc.lower()
    if "music.yandex" in h:
        return "yandex"
    if "spotify.com" in h:
        return "spotify"
    if "zvuk.com" in h or "sber-zvuk" in h:
        return "zvuk"
    if "soundcloud.com" in h:
        return "soundcloud"
    if "youtu" in h or "vk.com" in h or "vk.ru" in h:  # у ВК yt-dlp умеет видео/клипы; музыка — только поиском
        return "youtube"
    return "direct"


async def search(src: str, q: str, n: int = 5):
    if src in ("auto", "youtube", "soundcloud"):
        return await yt_search("soundcloud" if src == "soundcloud" else "youtube", q, n)
    if src == "zvuk":
        raise RuntimeError("Звук: поиск по тексту недоступен — пришли ссылку zvuk.com/track/…")
    return await {"yandex": ym_search, "vk": vk_search, "hitmo": hitmo_search, "spotify": sp_search}[src](q, n)


async def resolve_input(q: str, src: str = "auto"):
    q = q.strip()
    if q.startswith(("http://", "https://")):
        k = detect(q)
        if k == "yandex":
            return await ym_url(q)
        if k == "spotify":
            return await sp_url(q)
        if k == "zvuk":
            return await zvuk_url(q)
        if k in ("youtube", "soundcloud"):
            return await yt_url(q, k)
        return direct(q)
    return (await search(src, q))[:1]


async def search_best(q: str):
    """Для синхронизации: ищем «исполнитель название» там, где вероятнее найти."""
    for s in (["yandex"] if config.YANDEX_TOKEN else []) + ["youtube", "soundcloud"]:
        try:
            r = await search(s, q, 1)
            if r:
                return r[0]
        except Exception:
            pass


async def _fallback(t: Track):
    if t.source in ("vk", "hitmo"):  # плейлист из БД: ссылки протухли — ищем заново в том же источнике
        try:
            r = await search(t.source, t.label, 1)
            if r:
                t.stream, t.headers = r[0].stream, r[0].headers
                return
        except Exception:
            pass
    info = await asyncio.to_thread(_extract, f"ytsearch1:{t.label} audio")
    e = (info.get("entries") or [info])[0]
    t.stream, t.headers = e["url"], e.get("http_headers", {})


async def ensure_stream(t: Track):
    if t.stream and (t.source in ("radio", "direct", "vk", "hitmo") or time.time() - t.stream_at < 1500):
        return
    if t.source in ("radio", "direct"):
        raise RuntimeError("У радио нет ссылки на поток")
    try:
        if t.source == "youtube" and not t.live:
            t.stream, t.headers = await asyncio.to_thread(_download, t.ref), {}
        elif t.source in ("youtube", "soundcloud"):
            info = await asyncio.to_thread(_extract, t.ref)
            info = (info.get("entries") or [info])[0]
            t.stream, t.headers, t.live = info["url"], info.get("http_headers", {}), bool(info.get("is_live"))
        elif t.source == "yandex":
            t.stream = await ym_stream(t.ref)
        else:
            raise LookupError
    except Exception:
        if t.source in ("youtube", "soundcloud"):
            raise
        await _fallback(t)  # Яндекс/ВК/Hitmo/Spotify/Звук: не вышло напрямую -> ищем звук на YouTube
    t.stream_at = time.time()
