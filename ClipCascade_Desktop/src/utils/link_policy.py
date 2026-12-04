"""Which links from remote project metadata the desktop app may open."""
import re

# Hosts a donation link from the remote metadata may point at. Kept in step
# with DONATE_HOSTS in the mobile app's networkPolicy.js.
DONATE_HOSTS = frozenset(
    {
        "github.com",
        "buymeacoffee.com",
        "ko-fi.com",
        "paypal.com",
        "www.paypal.com",
        "liberapay.com",
        "patreon.com",
        "opencollective.com",
    }
)

# https, a bare host name, then nothing or a path, query or fragment. No
# credentials, port, backslash or whitespace, so the host checked is the host
# the browser opens.
_HTTPS_LINK = re.compile(r"https://([A-Za-z0-9.-]+)(?:[/?#][^\s\\]*)?")


def allowed_donate_url(value):
    """Return value when it is an https link to an allowlisted host, else None."""
    if not isinstance(value, str):
        return None
    match = _HTTPS_LINK.fullmatch(value)
    if match is None or match.group(1).lower() not in DONATE_HOSTS:
        return None
    return value
