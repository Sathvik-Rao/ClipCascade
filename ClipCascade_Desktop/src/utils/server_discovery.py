"""Refresh transport settings without changing the authentication session."""
import json

from core.config import Config
from core.constants import MAX_SIZE, WEBSOCKET_ENDPOINT, WEBSOCKET_ENDPOINT_P2P


def discover_server(config, request_manager):
    data = config.data
    # The session cookie goes out with every request below, so the saved
    # server URL must pass the cleartext/mesh policy before anything is sent.
    # A DATA file is user-writable and must not be able to point it elsewhere.
    Config.validate_server_url(data["server_url"])

    def fetch(path):
        response = request_manager.get(
            url=data["server_url"].rstrip("/") + path,
            headers={"Cookie": request_manager.format_cookie(data["cookie"]),
                     "Cache-Control": "no-cache"},
            verify=request_manager._verify(), timeout=10,
        )
        try:
            result = response.json()
        except json.JSONDecodeError as error:
            raise ValueError(
                f"Server discovery endpoint {path} returned invalid JSON "
                f"(HTTP {response.status_code}). Check the server URL and login session."
            ) from error
        if not isinstance(result, dict):
            raise ValueError(f"Server discovery endpoint {path} must return a JSON object")
        return result

    try:
        mode = fetch("/server-mode").get("mode")
    except Exception as error:
        # Only a missing endpoint permits legacy cached settings. Outages and
        # authentication failures must not silently select the wrong transport.
        if getattr(getattr(error, "response", None), "status_code", None) == 404:
            if data.get("server_mode") in ("P2P", "P2S") and data.get("websocket_url"):
                # Rebuild the socket URL from the validated server URL rather
                # than trusting the cached one, which would carry the cookie.
                endpoint = WEBSOCKET_ENDPOINT_P2P if data["server_mode"] == "P2P" else WEBSOCKET_ENDPOINT
                data["websocket_url"] = Config.convert_to_websocket_url(data["server_url"], endpoint)
                return
        raise
    if mode not in ("P2P", "P2S"):
        raise ValueError(f"Unsupported server mode: {mode}")
    settings = {"server_mode": mode}
    if mode == "P2P":
        stun = fetch("/stun-url")["url"]
        if not isinstance(stun, str):
            raise ValueError("Invalid server STUN URL")
        settings.update(stun_url=stun, maxsize=-1)
        if data.get("max_clipboard_size_local_limit_bytes") is None:
            # P2P has no server-side size limit, so an unlimited local limit
            # would leave inbound transfers unbounded.
            settings["max_clipboard_size_local_limit_bytes"] = MAX_SIZE
        endpoint = WEBSOCKET_ENDPOINT_P2P
    else:
        limit = fetch("/max-size")["maxsize"]
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
            raise ValueError("Invalid server clipboard size limit")
        settings.update(stun_url="", maxsize=limit)
        endpoint = WEBSOCKET_ENDPOINT
    settings["websocket_url"] = Config.convert_to_websocket_url(data["server_url"], endpoint)
    # Publish only after every required request succeeds.
    data.update(settings)
