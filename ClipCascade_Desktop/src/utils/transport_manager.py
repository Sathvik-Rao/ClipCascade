"""Keep tray callbacks and reconnect workers stable across transport changes."""
import logging

from utils import session_recovery
from utils.reconnect import ReconnectMixin
from utils.server_discovery import SessionExpiredError, discover_server


class TransportManager(ReconnectMixin):
    def __init__(self, config, request_manager, stomp, p2p):
        self.config = config
        self.request_manager = request_manager
        self.managers = {"P2S": stomp, "P2P": p2p}
        self.active = None
        self.disconnected = False
        self.is_login_phase = True
        self.is_auto_reconnecting = False
        self._init_reconnect()
        self.session = session_recovery.SessionRecovery(config, request_manager, self._notify)
        for manager in self.managers.values():
            manager.reconnect_handler = self._start_reconnect

    @property
    def signed_out(self):
        return self.session.signed_out

    def _notify(self, title, message):
        from utils.notification_manager import NotificationManager

        NotificationManager(self.config).notify(title, message, preference=None)

    def _next_reconnect_delay(self):
        # While an automatic sign-in is backing off, wait for it instead of
        # polling the server with the dead session.
        return max(super()._next_reconnect_delay(), self.session.delay())

    def manual_reconnect(self):
        self.session.user_retry()
        super().manual_reconnect()

    def _discover(self):
        """
        Discover the transport, signing in again first if the session is gone.

        Returns None when discovery succeeded, else the reason it did not.
        """
        try:
            discover_server(self.config, self.request_manager)
            return None
        except SessionExpiredError as error:
            outcome = self.session.recover(interactive=self.is_login_phase)
            if outcome == session_recovery.RECOVERED:
                try:
                    discover_server(self.config, self.request_manager)
                    return None
                except SessionExpiredError as repeated:
                    return str(repeated)
            if outcome == session_recovery.SIGNED_OUT and not self.is_login_phase:
                # Nothing more can be done without the user: stop retrying.
                self._stop_reconnect()
                if self.active is not None:
                    self.active.disconnect()
                return "Signed out by the server"
            return str(error)

    @property
    def is_connected(self):
        return self.active is not None and self.active.is_connected

    def _connect_once(self):
        try:
            failure = self._discover()
            if failure is not None:
                logging.warning("Server discovery/connection failed: %s", failure)
                return False, failure
            if self.disconnected:
                return False, "Websocket disconnected"
            selected = self.managers[self.config.data["server_mode"]]
            if self.active is not None and self.active is not selected:
                old = self.active
                old.disconnect()
                # P2P cleanup is asynchronous; finish it before the new manager
                # installs clipboard listeners.
                pending = getattr(old, "_disconnect_future", None)
                if pending is not None:
                    pending.result(timeout=90)
            self.active = selected
            selected.disconnected = False
            if self.disconnected:
                selected.disconnect()
                return False, "Websocket disconnected"
            result = selected.connect()
            if self.disconnected:
                selected.disconnect()
                return False, "Websocket disconnected"
            if result[0]:
                selected.is_login_phase = False
                self.is_auto_reconnecting = False
                self._reconnect_attempts = 0
            elif getattr(selected, "permanent_failure", None) and not self.is_login_phase:
                # The transport has said that trying again cannot help (and
                # has told the user why). Stop instead of failing the same
                # way every few seconds; Reconnect in the tray tries again.
                logging.error("Stopped reconnecting: %s", selected.permanent_failure)
                self.disconnect()
            return result
        except Exception as error:
            logging.warning("Server discovery/connection failed: %s", error)
            return False, str(error)

    def disconnect(self):
        self._stop_reconnect()
        if self.active is not None:
            self.active.disconnect()

    def set_tray_ref(self, tray):
        for manager in self.managers.values():
            manager.set_tray_ref(tray)

    def get_stats(self):
        if self.session.signed_out:
            return "Signed out: restart ClipCascade to sign in"
        if self.active is not None:
            return self.active.get_stats()
        return "Disconnected"

    def get_total_timeout(self):
        return max(manager.get_total_timeout() for manager in self.managers.values()) + 20000
