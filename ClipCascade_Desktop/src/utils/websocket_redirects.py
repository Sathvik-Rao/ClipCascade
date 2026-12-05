"""Refuse HTTP redirects during the WebSocket opening handshake."""
from websocket import _core, _handshake


def disable_handshake_redirects():
    """
    Make websocket-client treat a 3xx handshake answer as a failed connection.

    websocket-client follows redirects on its own and replays every custom
    header, the session Cookie included, to whatever host the Location names.
    The server URL is checked against the cleartext and private-network policy
    before connecting; a redirect would bypass that check. Both modules keep
    their own reference to the status list, so both are cleared.
    """
    _handshake.SUPPORTED_REDIRECT_STATUSES = ()
    _core.SUPPORTED_REDIRECT_STATUSES = ()
