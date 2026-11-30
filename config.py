import os
from dotenv import load_dotenv

load_dotenv()
g = os.getenv

TOKEN = g("DISCORD_TOKEN", "")
OWNER_ID = int(g("OWNER_ID", "1012623951719051284"))  # вечный дашборд + выдача дашбордов другим

DASH_HOST = g("DASH_HOST", "0.0.0.0")
DASH_PORT = int(g("DASH_PORT", "8080"))
DASH_URL = g("DASH_URL", f"http://localhost:{DASH_PORT}").rstrip("/")  # адрес, который бот показывает в ссылках

YANDEX_TOKEN = g("YANDEX_TOKEN", "")
VK_TOKEN = g("VK_TOKEN", "")
VK_UA = g("VK_UA", "KateMobileAndroid/56 lite-460 (Android 4.4.2; SDK 19; x86; unknown Android SDK built for x86; en)")
SPOTIFY_ID = g("SPOTIFY_CLIENT_ID", "")
SPOTIFY_SECRET = g("SPOTIFY_CLIENT_SECRET", "")
HITMO_BASE = g("HITMO_BASE", "https://rus.hitmotop.com").rstrip("/")
COOKIES = g("YT_COOKIES", "")  # путь к cookies.txt для YouTube (если сервер в списке блокировок)

# Нужен для /sync discord (Spotify-статус, WinYandexMusicRPC и т.п.).
# Включи Presence Intent и Server Members Intent в портале разработчика.
USE_PRESENCE = g("USE_PRESENCE", "0") == "1"

DATA = "data"
os.makedirs(DATA, exist_ok=True)
