"""What to do when the server no longer knows this device's session."""
import logging
import time

from utils.login_credential import is_login_credential

# Seconds between automatic sign-in attempts: quick at first, for a server
# that was only restarted, then slow, so a server that keeps dropping the
# session is not sent the password hash in a tight loop.
RELOGIN_DELAYS = (5, 15, 60, 300)
# A recovery this long after the previous one starts the schedule again.
_QUIET_PERIOD = 600
# The server answers a temporary lockout (its brute-force protection locks an
# account or an address for one to a few minutes) exactly like a wrong
# password. A refused automatic sign-in is tried once more after this long
# before the saved login is given up.
REFUSED_RETRY_DELAY = 120

RECOVERED = "recovered"
WAITING = "waiting"
FAILED = "failed"
SIGNED_OUT = "signed out"

SIGNED_OUT_TITLE = "ClipCascade: Signed out"
SIGNED_OUT_NO_LOGIN = (
    "The server ended this device's session, and no password is saved to sign "
    "in again. Clipboard sync is stopped. Quit ClipCascade and start it again "
    "to sign in."
)
SIGNED_OUT_INCOMPATIBLE_PREFIX = "The server ended this device's session and it could not sign in again. "
SIGNED_OUT_REFUSED = (
    "The server ended this device's session and refused the saved password. "
    "Clipboard sync is stopped. Quit ClipCascade and start it again to sign in."
)


class SessionRecovery:
    """
    Sign in again with the saved login when the session is gone.

    Used by the one place every connection attempt passes through, at startup
    and while running alike. A server restart forgets all sessions; before
    this, a running client kept asking for the server mode with the dead
    cookie for ever, and only a client that was restarted reached a login.
    """

    def __init__(self, config, request_manager, notify, clock=time.monotonic):
        self.config = config
        self.request_manager = request_manager
        self._notify = notify
        self._clock = clock
        self.signed_out = False
        self._notified = False
        self._attempts = 0
        self._last_attempt = None
        self._next_attempt = 0.0
        self._refused = False

    def has_saved_login(self):
        data = self.config.data
        # Only a format 2 credential can sign in. A format 1 digest saved by
        # an older version is never sent again.
        return bool(data.get("username")) and is_login_credential(data.get("password"))

    def delay(self):
        """Seconds until the next automatic sign-in may be tried."""
        return max(0.0, self._next_attempt - self._clock())

    def user_retry(self):
        """The user asked to connect: try at once, and report the outcome again."""
        self.signed_out = False
        self._notified = False
        self._attempts = 0
        self._next_attempt = 0.0
        self._refused = False

    def recover(self, interactive=False):
        """
        Handle a dead session; returns RECOVERED, WAITING, FAILED or SIGNED_OUT.

        interactive is the startup phase, where the caller shows the login
        form itself when this does not return RECOVERED: one attempt, no
        waiting and no notice.
        """
        if not self.has_saved_login():
            return self._sign_out(SIGNED_OUT_NO_LOGIN, interactive)
        now = self._clock()
        if not interactive:
            if now < self._next_attempt:
                return WAITING
            if self._last_attempt is not None and now - self._last_attempt > _QUIET_PERIOD:
                self._attempts = 0
            delay = RELOGIN_DELAYS[min(self._attempts, len(RELOGIN_DELAYS) - 1)]
            self._attempts += 1
            self._last_attempt = now
            self._next_attempt = now + delay
        logging.info("The server session has ended; signing in again with the saved login")
        succeeded, _, cookie = self.request_manager.login()
        if succeeded:
            self.config.data["cookie"] = cookie
            self.config.data["csrf_token"] = self.request_manager.get_csrf_token()
            if not self.config.save():
                logging.warning("The renewed session could not be saved")
            self.signed_out = False
            self._refused = False
            return RECOVERED
        if getattr(self.request_manager, "login_incompatible", False):
            # The server and this app do not share a sign-in format, or the
            # server wants the account moved, which needs the typed password.
            # Trying again with the saved credential cannot succeed.
            message = getattr(self.request_manager, "login_message", "") or SIGNED_OUT_REFUSED
            return self._sign_out(
                f"{SIGNED_OUT_INCOMPATIBLE_PREFIX}{message} Clipboard sync is stopped. "
                "Quit ClipCascade and start it again to sign in.",
                interactive,
            )
        if getattr(self.request_manager, "login_rejected", False):
            if interactive or self._refused:
                return self._sign_out(SIGNED_OUT_REFUSED, interactive)
            self._refused = True
            self._next_attempt = max(self._next_attempt, now + REFUSED_RETRY_DELAY)
            logging.warning(
                "The server refused the saved login. It may only be locked for a "
                "while; trying once more in %s seconds.", REFUSED_RETRY_DELAY,
            )
        return FAILED

    def _sign_out(self, message, interactive):
        if interactive:
            return SIGNED_OUT
        self.signed_out = True
        if not self._notified:
            self._notified = True
            logging.warning(message)
            self._notify(SIGNED_OUT_TITLE, message)
        return SIGNED_OUT
