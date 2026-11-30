import os
import ssl
from typing import Any, Dict, Optional, Tuple, Union

from core.constants import MACOS, PLATFORM

if PLATFORM == MACOS:
    import certifi

    # Read while the bundle still exists. macOS may purge PyInstaller's temporary
    # extraction directory during a long-running session; contexts built later
    # must not reopen that file. Keep custom CA paths explicit and fail closed.
    with open(certifi.where(), encoding="ascii") as _ca_file:
        _MACOS_CA_DATA = _ca_file.read()


def _configured_file(config, field: str, description: str) -> str:
    path = (config.data.get(field) or "").strip()
    if path and not os.path.isfile(path):
        raise FileNotFoundError(f"{description} file not found: {path}")
    return path


def requests_verify_arg(config) -> Union[bool, str]:
    """Argument for requests' verify= when calling the user's server."""
    return _configured_file(config, "ssl_ca_bundle", "SSL CA bundle") or True


def client_certificate_paths(config) -> Optional[Tuple[str, Optional[str]]]:
    """(certificate, key) PEM paths for servers that require mutual TLS.

    The key may be empty when the certificate file also contains the key."""
    cert = _configured_file(config, "ssl_client_cert", "SSL client certificate")
    if not cert:
        return None
    key = _configured_file(config, "ssl_client_key", "SSL client key")
    return cert, key or None


def requests_cert_arg(config) -> Union[None, str, Tuple[str, str]]:
    """Argument for requests' cert= when calling the user's server."""
    paths = client_certificate_paths(config)
    if paths is None:
        return None
    cert, key = paths
    return (cert, key) if key else cert


def check_client_certificate(cert: str, key: str = "") -> None:
    """Raise ssl.SSLError/OSError if the certificate and key cannot be loaded."""
    ssl.create_default_context().load_cert_chain(cert, key or None)


def websocket_sslopt_for_config(config) -> Optional[Dict[str, Any]]:
    """sslopt for websocket_client run_forever; None uses the library/OS default."""
    path = _configured_file(config, "ssl_ca_bundle", "SSL CA bundle")
    client = client_certificate_paths(config)
    if path:
        ctx = ssl.create_default_context(cafile=path)
    elif PLATFORM == MACOS:
        ctx = ssl.create_default_context(cadata=_MACOS_CA_DATA)
    elif client:
        # Keep websocket_client's default trust and let it load the pair.
        return {"certfile": client[0], "keyfile": client[1]}
    else:
        return None
    if client:
        ctx.load_cert_chain(*client)
    return {"context": ctx}
