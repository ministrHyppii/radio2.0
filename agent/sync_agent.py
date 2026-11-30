"""ПК-агент (Windows 10/11). Читает системный медиа-плеер (то же, что показывает кнопка громкости) и
шлёт в дашборд: что играет, исполнитель, позиция, пауза. Работает с ВК, YouTube Music, Звуком, Spotify,
Яндекс Музыкой — всем, что умеет показывать трек в Windows.

Запуск:  python sync_agent.py http://адрес-дашборда:8080 ТВОЙ_ТОКЕН
Токен — из ссылки /dashboard (часть после ?t=). Потом в Discord: /sync → «ПК-агент».
"""
import asyncio
import json
import sys
import urllib.request

try:
    from winsdk.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as Manager
except ImportError:  # Python 3.13+: pip install winrt-runtime winrt-Windows.Media.Control winrt-Windows.Foundation
    from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as Manager

PLAYING = 4  # PlaybackStatus.PLAYING


def post(url: str, token: str, body: dict):
    req = urllib.request.Request(
        url + "/api/nowplaying", json.dumps(body).encode(), {"content-type": "application/json", "x-token": token}
    )
    urllib.request.urlopen(req, timeout=5).read()


async def main(url: str, token: str):
    mgr = await Manager.request_async()
    last = None
    while True:
        try:
            s = mgr.get_current_session()
            if s:
                props = await s.try_get_media_properties_async()
                body = {
                    "artist": props.artist or "",
                    "title": props.title or "",
                    "pos": s.get_timeline_properties().position.total_seconds(),
                    "playing": s.get_playback_info().playback_status == PLAYING,
                }
                await asyncio.to_thread(post, url, token, body)
                if (body["artist"], body["title"]) != last:
                    last = (body["artist"], body["title"])
                    print("▶", body["artist"], "—", body["title"])
        except Exception as e:
            print("ошибка:", e)
        await asyncio.sleep(3)


if __name__ == "__main__":
    if len(sys.argv) < 3:
        raise SystemExit(__doc__)
    asyncio.run(main(sys.argv[1].rstrip("/"), sys.argv[2]))
