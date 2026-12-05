"""Refresh transport settings without changing the authentication session."""
import json
from urllib.parse import urljoin, urlsplit

from core.config import Config
from core.constants import LOGIN_URL, MAX_SIZE, WEBSOCKET_ENDPOINT, WEBSOCKET_ENDPOINT_P2P

_LIMIT = "max_clipboard_size_local_limit_bytes"


class SessionExpiredError(Exception):
    """The server no longer accepts the saved session cookie."""


def _redirects_to_login(response, url):
    """
    True when an authenticated endpoint answers with a redirect to the login
    page, which is how the server says the session cookie is not valid.
    Redirects are never followed, so this is only read, not acted on.
    """
    if getattr(response, "status_code", None) not in (301, 302, 303, 307, 308):
        return False
    location = (getattr(response, "headers", None) or {}).get("Location")
    if not isinstance(location, str):
        return False
    return urlsplit(urljoin(url, location)).path.rstrip("/").endswith(LOGIN_URL)


def discover_server(config, request_manager):
    data = config.data
    # The session cookie goes out with every request below, so the saved
    # server URL must pass the cleartext/mesh policy before anything is sent.
    # A DATA file is user-writable and must not be able to point it elsewhere.
    # Requests are built from the normalised form, not from the stored text.
    server_url = Config.normalize_server_url(data["server_url"])

    def fetch(path):
        try:
            response = request_manager.get(
                url=server_url + path,
                headers={"Cookie": request_manager.format_cookie(data["cookie"]),
                         "Cache-Control": "no-cache"},
                verify=request_manager._verify(), timeout=10,
            )
        except Exception as error:
            if getattr(getattr(error, "response", None), "status_code", None) in (401, 403):
                raise SessionExpiredError(
                    f"The server refused the saved session at {path}"
                ) from error
            raise
        if _redirects_to_login(response, server_url + path):
            raise SessionExpiredError(f"The server asked for a new login at {path}")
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
                data["websocket_url"] = Config.convert_to_websocket_url(server_url, endpoint)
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
        endpoint = WEBSOCKET_ENDPOINT_P2P
    else:
        limit = fetch("/max-size")["maxsize"]
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
            raise ValueError("Invalid server clipboard size limit")
        settings.update(stun_url="", maxsize=limit)
        endpoint = WEBSOCKET_ENDPOINT
    settings["websocket_url"] = Config.convert_to_websocket_url(server_url, endpoint)
    # Publish only after every required request succeeds.
    data.update(settings)
    _bound_local_limit(config, mode == "P2P")


def _bound_local_limit(config, bounded):
    """
    P2P has no server-side size limit, so an unlimited local limit would leave
    inbound transfers unbounded. While the server is in P2P mode a bound is
    used in its place for this run only: the user's "no local limit" setting
    stays saved and applies again once the server is back in P2S mode.
    """
    override = getattr(config, "apply_runtime_override", None)
    if override is None:
        # A bare settings holder without saved state.
        if bounded and config.data.get(_LIMIT) is None:
            config.data[_LIMIT] = MAX_SIZE
    elif bounded and config.saved_value(_LIMIT) is None:
        override(_LIMIT, MAX_SIZE)
    else:
        config.clear_runtime_override(_LIMIT)
