"""Which links from remote project metadata the desktop app may open."""
import logging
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


DONATE_UNAVAILABLE = "The donation link could not be loaded. Check your connection and try again."


def open_donate_link(fetch_url, open_url, report_error):
    """
    Look up the donation link and open it; called when the user picks Donate.

    The project metadata is requested only here, on demand. Nothing is fetched
    for it at startup or in the background, so a client that is merely running
    makes no request to the metadata host. fetch_url returns the link from the
    metadata (or None); it is opened only if it passes the allow-list.
    """
    try:
        url = allowed_donate_url(fetch_url())
    except Exception as error:
        logging.error("Could not load the donation link (%s)", type(error).__name__)
        url = None
    if url is None:
        report_error(DONATE_UNAVAILABLE)
        return False
    open_url(url)
    return True
