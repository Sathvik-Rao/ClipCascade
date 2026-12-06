"""
Server URL grammar and the cleartext (HTTP) allow-list.

The decision is taken on the raw string with a strict grammar, never on what a
URL parser makes of it. Parsers disagree: urllib.parse keeps a backslash in
the host, so "http://evil.com\\.ts.net" looked like a Tailscale name, while
urllib3 (the stack that sends the login) treats the backslash as the start of
the path and connects to evil.com. A string either is exactly
scheme://host[:port][/] or it is refused. The mobile client applies the same
grammar, apart from bracketed IPv6 hosts, which only the desktop accepts.
"""
import ipaddress
import os
import re

try:
    from urllib3.util import parse_url
except ImportError:
    # urllib3 is the HTTP stack (it comes with requests). Without it nothing
    # can be sent, so there is no second parser whose reading could differ.
    parse_url = None

_URL = re.compile(
    r"(https?)://"
    r"(\[[0-9A-Fa-f:.]{2,45}\]|[A-Za-z0-9.-]{1,253})"
    r"(?::([1-9][0-9]{0,4}))?"
    r"/?",
    # ASCII case folding only: with Unicode folding "[a-z]" also matches the
    # Kelvin sign and the long s.
    re.IGNORECASE | re.ASCII,
)
_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")
_OCTET = re.compile(r"0|[1-9][0-9]{0,2}")

# Private and mesh ranges that may be reached over plain HTTP. 100.64.0.0/10
# is the CGNAT block Tailscale assigns from. Link-local, "this network",
# benchmarking, reserved and multicast ranges are deliberately absent.
_HTTP_IPV4_NETWORKS = tuple(
    ipaddress.ip_network(network)
    for network in (
        "127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10",
    )
)
# Unique local addresses; Tailscale's fd7a:115c:a1e0::/48 is inside.
_HTTP_IPV6_NETWORK = ipaddress.ip_network("fc00::/7")
_IPV6_LOOPBACK = ipaddress.ip_address("::1")


class ServerUrl:
    """A server URL that passed the grammar, in normalised form."""

    __slots__ = ("scheme", "host", "port", "ip")

    def __init__(self, scheme, host, port, ip):
        self.scheme = scheme
        self.host = host  # lowercase; an IPv6 address without its brackets
        self.port = port  # int, or None when the URL names no port
        self.ip = ip  # ipaddress object for IP literals, else None

    @property
    def url(self):
        host = f"[{self.host}]" if isinstance(self.ip, ipaddress.IPv6Address) else self.host
        port = "" if self.port is None else f":{self.port}"
        return f"{self.scheme}://{host}{port}"


def _parse_ipv4(host):
    octets = host.split(".")
    if len(octets) != 4:
        return None
    for octet in octets:
        # No leading zeros: "010" is octal to some resolvers and decimal to others.
        if _OCTET.fullmatch(octet) is None or int(octet) > 255:
            return None
    return ipaddress.IPv4Address(host)


# Only ASCII whitespace is trimmed, on both clients. str.strip() and
# JavaScript's trim() each remove a different set of Unicode spaces, so the
# same pasted text was accepted on one client and refused on the other.
_EDGE_WHITESPACE = " \t\n\v\f\r"


def trim_edges(value):
    """value without the ASCII whitespace the login forms and the policy ignore."""
    return value.strip(_EDGE_WHITESPACE)


def parse_server_url(value):
    """Return a ServerUrl, or raise ValueError when value is not one."""
    if not isinstance(value, str) or not trim_edges(value):
        raise ValueError("Invalid server URL")
    match = _URL.fullmatch(trim_edges(value))
    if match is None:
        raise ValueError(
            "Invalid server URL. Use http(s)://host or http(s)://host:port, "
            "with no path, query, user name or other characters."
        )
    scheme = match.group(1).lower()
    host = match.group(2).lower()
    port = None
    if match.group(3) is not None:
        port = int(match.group(3))
        if port > 65535:
            raise ValueError("Invalid server URL: the port must be between 1 and 65535")

    if host.startswith("["):
        host = host[1:-1]
        try:
            ip = ipaddress.IPv6Address(host)
        except ValueError:
            raise ValueError("Invalid server URL: not a valid IPv6 address") from None
    else:
        labels = host.split(".")
        if any(_LABEL.fullmatch(label) is None for label in labels):
            raise ValueError("Invalid server URL: not a valid host name")
        ip = None
        if all(label.isdigit() for label in labels):
            # An all-numeric name is an address to every resolver, so it has
            # to be an unambiguous dotted quad.
            ip = _parse_ipv4(host)
            if ip is None:
                raise ValueError("Invalid server URL: not a valid IPv4 address")

    parsed = ServerUrl(scheme, host, port, ip)
    # The HTTP stack parses the URL again. Refuse anything it would read
    # differently, so the host that was checked is the host that is contacted.
    if parse_url is None:
        return parsed
    try:
        seen = parse_url(parsed.url)
        seen_host = (seen.host or "").lower()
        if seen_host.startswith("[") and seen_host.endswith("]"):
            seen_host = seen_host[1:-1]
        consistent = (
            seen_host == host
            and (seen.scheme or "").lower() == scheme
            and seen.port == port
            and seen.auth is None
            and not seen.path
            and seen.query is None
            and seen.fragment is None
        )
    except Exception:
        consistent = False
    if not consistent:
        raise ValueError("Invalid server URL: the host name is ambiguous")
    return parsed


def _is_loopback(parsed):
    if parsed.ip is None:
        return parsed.host == "localhost"
    if isinstance(parsed.ip, ipaddress.IPv4Address):
        return parsed.ip in _HTTP_IPV4_NETWORKS[0]
    return parsed.ip == _IPV6_LOOPBACK


def is_private_or_mesh_host(parsed):
    """True when plain HTTP to this host stays on the machine, the LAN or the tailnet."""
    if parsed.ip is None:
        host = parsed.host
        if host == "localhost" or host.endswith(".localhost"):
            return True
        # Tailscale MagicDNS. Suffix only: "ts.net" itself is a public domain.
        return host.endswith(".ts.net")
    if isinstance(parsed.ip, ipaddress.IPv4Address):
        return any(parsed.ip in network for network in _HTTP_IPV4_NETWORKS)
    # IPv6: loopback and unique-local only. IPv4-mapped, 6to4, Teredo, NAT64
    # and link-local forms are refused rather than interpreted.
    return parsed.ip == _IPV6_LOOPBACK or parsed.ip in _HTTP_IPV6_NETWORK


def allows_insecure_http(parsed):
    if parsed.scheme != "http":
        return True
    if os.environ.get("CLIPCASCADE_ALLOW_INSECURE_HTTP", "").lower() == "true":
        return True
    allow_private = os.environ.get("CLIPCASCADE_ALLOW_PRIVATE_HTTP", "true").lower()
    if allow_private in {"0", "false", "no"}:
        # Strict mode: only loopback unless ALLOW_INSECURE_HTTP.
        return _is_loopback(parsed)
    return is_private_or_mesh_host(parsed)


def normalize_server_url(value):
    """
    Check value against the grammar and the cleartext policy.

    Returns scheme://host[:port] with the scheme and host in lowercase and no
    trailing slash. Callers build request URLs from this, not from the text
    that was typed or stored.
    """
    parsed = parse_server_url(value)
    if not allows_insecure_http(parsed):
        raise ValueError(
            "Refusing insecure HTTP for non-private server. "
            "Use HTTPS, a Tailscale/LAN address (100.x / *.ts.net / RFC1918), "
            "or set CLIPCASCADE_ALLOW_INSECURE_HTTP=true."
        )
    return parsed.url
