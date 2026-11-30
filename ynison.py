"""Ynison — неофициальный протокол синхронизации плееров Яндекс Музыки.
Бот подключается как «теневое» устройство (is_shadow), читает текущий трек и позицию, ничего не перехватывая.
Нужен OAuth-токен аккаунта. Протокол закрытый и может измениться — тогда /sync yandex перестанет работать.
"""
import json
import uuid

import websockets

REDIRECTOR = "wss://ynison.music.yandex.net/redirector.YnisonRedirectService/GetRedirectToYnison"


def _headers(token: str, proto: dict) -> dict:
    return {
        "Sec-WebSocket-Protocol": f"Bearer, v2, {json.dumps(proto)}",
        "Origin": "http://music.yandex.ru",
        "Authorization": f"OAuth {token}",
    }


async def ynison_state(token: str):
    """-> {'id', 'paused', 'progress' (сек)} или None, если сейчас ничего не играет."""
    dev = str(uuid.uuid4())
    proto = {"Ynison-Device-Id": dev, "Ynison-Device-Info": json.dumps({"app_name": "Chrome", "type": 1})}

    async with websockets.connect(REDIRECTOR, extra_headers=_headers(token, proto), open_timeout=10) as ws:
        redirect = json.loads(await ws.recv())

    proto["Ynison-Redirect-Ticket"] = redirect["redirect_ticket"]
    ver = {"device_id": dev, "version": 9021243204784341000, "timestamp_ms": 0}
    payload = {
        "update_full_state": {
            "player_state": {
                "player_queue": {
                    "current_playable_index": -1, "entity_id": "", "entity_type": "VARIOUS", "playable_list": [],
                    "options": {"repeat_mode": "NONE"}, "entity_context": "BASED_ON_ENTITY_BY_DEFAULT",
                    "version": ver, "from_optional": "",
                },
                "status": {"duration_ms": 0, "paused": True, "playback_speed": 1, "progress_ms": 0, "version": ver},
            },
            "device": {
                "capabilities": {"can_be_player": True, "can_be_remote_controllable": True, "volume_granularity": 0},
                "info": {"device_id": dev, "type": "WEB", "title": "Discord bot", "app_name": "Chrome"},
                "volume_info": {"volume": 0},
                "is_shadow": True,
            },
            "is_currently_active": False,
        },
        "rid": str(uuid.uuid4()),
        "player_action_timestamp_ms": 0,
        "activity_interception_type": "DO_NOT_INTERCEPT_BY_DEFAULT",
    }
    url = f"wss://{redirect['host']}/ynison_state.YnisonStateService/PutYnisonState"
    async with websockets.connect(url, extra_headers=_headers(token, proto), open_timeout=10) as ws:
        await ws.send(json.dumps(payload))
        st = json.loads(await ws.recv())

    ps = st.get("player_state") or {}
    q = ps.get("player_queue") or {}
    items, i = q.get("playable_list") or [], int(q.get("current_playable_index", -1))
    if not (0 <= i < len(items)):
        return None
    status = ps.get("status") or {}
    return {
        "id": items[i]["playable_id"],
        "paused": bool(status.get("paused", True)),
        "progress": int(status.get("progress_ms", 0)) / 1000,
    }
