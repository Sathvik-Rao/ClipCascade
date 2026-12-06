"""
A session the server has forgotten (a restart drops them all).

A running client used to ask for the server mode with the dead cookie for
ever; only a client that was restarted reached a login. Both now go through
one path: sign in again with the saved login, backing off, or stop once and
say so when there is no saved login or the server refuses it.
"""

import http.server
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs

SRC_ROOT = Path(__file__).resolve().parents[1]
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from utils import session_recovery  # noqa: E402
from utils import transport_manager as transport_module  # noqa: E402
from utils.server_discovery import SessionExpiredError, discover_server  # noqa: E402
from utils.transport_manager import TransportManager  # noqa: E402

SERVER = "http://127.0.0.1:8080"


def _credential(name):
    """A stand-in format 2 credential: 64 lowercase hexadecimal characters."""
    import hashlib

    return hashlib.sha256(name.encode()).hexdigest()


RIGHT = _credential("right")


class _HttpError(Exception):
    def __init__(self, status):
        super().__init__(f"{status} error")
        self.response = types.SimpleNamespace(status_code=status)


class FakeServerSide:
    """Stands in for RequestManager: one live session id, forgotten on restart()."""

    def __init__(self, password=RIGHT):
        self.password = password
        self.session = "session-1"
        self.counter = 1
        self.dead_status = 302
        self.login_error = None
        self.requests = []
        self.logins = 0
        self.login_rejected = False
        self.config = None

    def restart(self):
        self.session = None

    @staticmethod
    def format_cookie(cookie):
        return f"JSESSIONID={(cookie or {}).get('JSESSIONID', '')};"

    def _verify(self):
        return True

    def get(self, url, headers=None, verify=True, timeout=None):
        path = url[len(SERVER):]
        self.requests.append(path)
        if self.session is None or headers["Cookie"] != f"JSESSIONID={self.session};":
            if self.dead_status == 302:
                return types.SimpleNamespace(
                    status_code=302, headers={"Location": f"{SERVER}/login"},
                    json=MagicMock(side_effect=json.JSONDecodeError("no json", "", 0)),
                )
            raise _HttpError(self.dead_status)
        answers = {"/server-mode": {"mode": "P2S"}, "/max-size": {"maxsize": 1000}}
        return types.SimpleNamespace(status_code=200, headers={}, json=lambda: answers[path])

    def login(self):
        self.logins += 1
        self.login_rejected = False
        if self.login_error is not None:
            return False, self.login_error, None
        if self.config.data["password"] != self.password:
            self.login_rejected = True
            return False, "Login failed: 302", None
        self.counter += 1
        self.session = f"session-{self.counter}"
        return True, "Login successful", {"JSESSIONID": self.session}

    def get_csrf_token(self):
        return f"csrf-for-{self.session}"


class FakeConfig:
    def __init__(self, **data):
        self.data = dict(
            {"server_url": SERVER, "username": "u", "password": "",
             "cookie": {"JSESSIONID": "session-1"}, "csrf_token": "csrf-for-session-1"},
            **data,
        )
        self.saves = 0

    def save(self):
        self.saves += 1
        return True


class FakeTransport:
    def __init__(self):
        self.is_connected = False
        self.disconnected = False
        self.is_login_phase = True
        self.connects = 0
        self.disconnects = 0
        self.reconnect_handler = None

    def connect(self):
        self.connects += 1
        self.is_connected = True
        return True, "connected"

    def disconnect(self):
        self.disconnects += 1
        self.is_connected = False
        self.disconnected = True

    def set_tray_ref(self, tray):
        pass

    def get_stats(self):
        return "Connected" if self.is_connected else "Reconnecting…"

    def get_total_timeout(self):
        return 0


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class RunningClientTests(unittest.TestCase):
    """The client is past its login phase and the server restarts."""

    def _client(self, **data):
        self.server = FakeServerSide()
        self.config = FakeConfig(**data)
        self.server.config = self.config
        self.stomp = FakeTransport()
        self.notices = []
        manager = TransportManager(self.config, self.server, self.stomp, FakeTransport())
        manager._notify = lambda title, message: self.notices.append((title, message))
        manager.session._notify = manager._notify
        self.clock = Clock()
        manager.session._clock = self.clock
        self.assertEqual(manager.connect(), (True, "connected"))
        manager.is_login_phase = False
        self.server.requests.clear()
        return manager

    def test_dead_cookie_with_a_saved_login_signs_in_again_once(self):
        manager = self._client(password=RIGHT)
        self.server.restart()
        self.stomp.is_connected = False
        with self.assertLogs(level="INFO"):
            self.assertEqual(manager.connect(), (True, "connected"))
        self.assertEqual(self.server.logins, 1)
        self.assertEqual(self.config.data["cookie"], {"JSESSIONID": "session-2"})
        self.assertEqual(self.config.data["csrf_token"], "csrf-for-session-2")
        self.assertEqual(self.config.saves, 1)
        self.assertEqual(self.notices, [])
        self.assertFalse(manager.signed_out)
        self.assertFalse(manager.disconnected)
        # The dead-session answer, then discovery again with the new cookie.
        self.assertEqual(self.server.requests, ["/server-mode", "/server-mode", "/max-size"])

    def test_401_and_403_mean_the_same_as_the_redirect(self):
        for status in (401, 403):
            manager = self._client(password=RIGHT)
            self.server.restart()
            self.server.dead_status = status
            with self.assertLogs(level="INFO"):
                self.assertEqual(manager.connect(), (True, "connected"))
            self.assertEqual(self.server.logins, 1, status)

    def test_refused_saved_login_is_tried_once_more_then_stops_with_one_notice(self):
        manager = self._client(password=_credential("changed-on-the-server"))
        self.server.restart()
        self.stomp.is_connected = False
        with self.assertLogs(level="WARNING"):
            ok, _ = manager.connect()
        # A lockout looks the same as a wrong password: not given up yet.
        self.assertFalse(ok)
        self.assertEqual(self.server.logins, 1)
        self.assertFalse(manager.signed_out)
        self.assertEqual(self.notices, [])
        self.assertGreaterEqual(manager.session.delay(), session_recovery.REFUSED_RETRY_DELAY)
        self.clock.now += session_recovery.REFUSED_RETRY_DELAY - 1
        manager.connect()
        self.assertEqual(self.server.logins, 1)
        self.clock.now += 1
        with self.assertLogs(level="WARNING"):
            ok, _ = manager.connect()
        self.assertFalse(ok)
        self.assertEqual(self.server.logins, 2)
        self.assertTrue(manager.signed_out)
        self.assertTrue(manager.disconnected)
        self.assertEqual(self.stomp.disconnects, 1)
        self.assertEqual(
            self.notices,
            [(session_recovery.SIGNED_OUT_TITLE, session_recovery.SIGNED_OUT_REFUSED)],
        )
        self.assertIn("Signed out", manager.get_stats())
        # Nothing retries behind the user's back, and nothing is said twice.
        manager._start_reconnect()
        self.assertIsNone(manager._retry_thread)
        self.assertEqual(self.server.logins, 2)
        self.assertEqual(len(self.notices), 1)

    def test_a_lockout_that_has_ended_is_recovered_from(self):
        manager = self._client(password=RIGHT)
        self.server.restart()
        self.server.password = _credential("locked")  # refused while the lockout lasts
        with self.assertLogs(level="WARNING"):
            self.assertFalse(manager.connect()[0])
        self.server.password = RIGHT
        self.clock.now += session_recovery.REFUSED_RETRY_DELAY
        with self.assertLogs(level="INFO"):
            self.assertEqual(manager.connect(), (True, "connected"))
        self.assertEqual(self.server.logins, 2)
        self.assertEqual(self.notices, [])
        # A later refusal is again given one more try.
        self.server.restart()
        self.server.password = _credential("locked")
        self.clock.now += 3600
        with self.assertLogs(level="WARNING"):
            self.assertFalse(manager.connect()[0])
        self.assertFalse(manager.signed_out)

    def test_no_saved_login_stops_with_one_notice_and_no_loop(self):
        manager = self._client(password="")
        self.server.restart()
        self.stomp.is_connected = False
        # Run the real retry worker, as a lost connection would.
        with patch.object(transport_module.logging, "warning"), patch.object(
            session_recovery.logging, "warning"
        ):
            manager._start_reconnect()
            worker = manager._retry_thread
            if worker is not None:
                worker.join(timeout=10)
                self.assertFalse(worker.is_alive())
        self.assertEqual(self.server.requests, ["/server-mode"])
        self.assertEqual(self.server.logins, 0)
        self.assertTrue(manager.signed_out)
        self.assertTrue(manager.disconnected)
        self.assertIsNone(manager._retry_thread)
        self.assertEqual(
            self.notices,
            [(session_recovery.SIGNED_OUT_TITLE, session_recovery.SIGNED_OUT_NO_LOGIN)],
        )

    def test_choosing_connect_again_tries_again_and_reports_again(self):
        manager = self._client(password="")
        self.server.restart()
        with self.assertLogs(level="WARNING"):
            manager.connect()
        self.assertEqual(len(self.notices), 1)
        manager.session.user_retry()
        manager.disconnected = False
        self.assertFalse(manager.signed_out)
        with self.assertLogs(level="WARNING"):
            manager.connect()
        self.assertEqual(len(self.notices), 2)

    def test_sign_in_attempts_back_off(self):
        manager = self._client(password=RIGHT)
        self.server.restart()
        self.server.login_error = "An error occurred during login: connection reset"
        attempted_at = []
        start = self.clock.now
        with self.assertLogs(level="INFO"):
            for second in range(0, 1300):
                self.clock.now = start + second
                before = self.server.logins
                ok, _ = manager.connect()
                self.assertFalse(ok)
                if self.server.logins != before:
                    attempted_at.append(second)
                    # The reconnect worker waits for the next attempt.
                    self.assertGreaterEqual(manager._next_reconnect_delay(), manager.session.delay())
        self.assertEqual(attempted_at, [0, 5, 20, 80, 380, 680, 980, 1280])
        self.assertFalse(manager.signed_out)
        self.assertFalse(manager.disconnected)
        self.assertEqual(self.notices, [])
        # While waiting, the reconnect worker sleeps instead of polling.
        self.clock.now = start + 1281
        manager._reconnect_attempts = 3
        self.assertGreaterEqual(manager._next_reconnect_delay(), 299)

    def test_a_server_that_keeps_dropping_the_session_is_not_hammered(self):
        manager = self._client(password=RIGHT)
        start = self.clock.now
        logins_at = []
        with self.assertLogs(level="INFO"):
            for second in range(0, 400):
                self.clock.now = start + second
                self.server.restart()  # every new session dies at once
                before = self.server.logins
                manager.connect()
                if self.server.logins != before:
                    logins_at.append(second)
        self.assertEqual(logins_at, [0, 5, 20, 80, 380])

    def test_schedule_starts_again_after_a_quiet_period(self):
        manager = self._client(password=RIGHT)
        with self.assertLogs(level="INFO"):
            for second in (0, 5, 20):
                self.clock.now = 1000.0 + second
                self.server.restart()
                manager.connect()
            self.assertEqual(self.server.logins, 3)
            self.clock.now += 3600
            self.server.restart()
            manager.connect()
            self.clock.now += 5
            self.server.restart()
            manager.connect()
        self.assertEqual(self.server.logins, 5)


class StartupTests(unittest.TestCase):
    """The same path at startup, where the caller shows the login form itself."""

    def _client(self, **data):
        self.server = FakeServerSide()
        self.config = FakeConfig(**data)
        self.server.config = self.config
        self.stomp = FakeTransport()
        self.notices = []
        manager = TransportManager(self.config, self.server, self.stomp, FakeTransport())
        manager._notify = lambda title, message: self.notices.append((title, message))
        manager.session._notify = manager._notify
        self.server.restart()
        return manager

    def test_saved_login_is_used_without_showing_the_form(self):
        manager = self._client(password=RIGHT)
        with self.assertLogs(level="INFO"):
            self.assertEqual(manager.connect(), (True, "connected"))
        self.assertEqual(self.server.logins, 1)

    def test_no_saved_login_falls_through_to_the_form(self):
        manager = self._client(password="")
        with self.assertLogs(level="WARNING"):
            ok, _ = manager.connect()
        self.assertFalse(ok)
        self.assertEqual(self.server.logins, 0)
        # The form follows; no notice, and the manager stays usable for it.
        self.assertEqual(self.notices, [])
        self.assertFalse(manager.signed_out)
        self.assertFalse(manager.disconnected)

    def test_refused_saved_login_falls_through_to_the_form(self):
        manager = self._client(password=_credential("wrong"))
        with self.assertLogs(level="WARNING"):
            ok, _ = manager.connect()
        self.assertFalse(ok)
        self.assertEqual(self.server.logins, 1)
        self.assertEqual(self.notices, [])
        self.assertFalse(manager.disconnected)


class DeadSessionSignalTests(unittest.TestCase):
    def _discover(self, response=None, error=None):
        requests = MagicMock()
        if error is not None:
            requests.get.side_effect = error
        else:
            requests.get.return_value = response
        config = types.SimpleNamespace(
            data={"server_url": "https://clip.example.com", "cookie": {"JSESSIONID": "s"}}
        )
        discover_server(config, requests)

    def _redirect(self, status, location):
        return types.SimpleNamespace(
            status_code=status, headers={"Location": location},
            json=MagicMock(side_effect=json.JSONDecodeError("no json", "", 0)),
        )

    def test_redirect_to_the_login_page_is_a_dead_session(self):
        for location in ("/login", "https://clip.example.com/login", "http://clip.example.com/login",
                         "/login?expired", "login"):
            with self.subTest(location=location), self.assertRaises(SessionExpiredError):
                self._discover(self._redirect(302, location))

    def test_authentication_statuses_are_a_dead_session(self):
        for status in (401, 403):
            with self.subTest(status=status), self.assertRaises(SessionExpiredError):
                self._discover(error=_HttpError(status))

    def test_other_failures_are_not(self):
        for response in (
            self._redirect(301, "https://clip.example.com/server-mode"),
            self._redirect(302, "https://sso.example.com/authorize"),
            types.SimpleNamespace(status_code=302, headers={}, json=MagicMock(side_effect=json.JSONDecodeError("x", "", 0))),
        ):
            with self.assertRaises(ValueError) as caught:
                self._discover(response)
            self.assertNotIsInstance(caught.exception, SessionExpiredError)
        for error in (_HttpError(500), _HttpError(502), OSError("unreachable")):
            with self.assertRaises(Exception) as caught:
                self._discover(error=error)
            self.assertNotIsInstance(caught.exception, SessionExpiredError)


_HTTP_STACK = all(
    importlib.util.find_spec(name) is not None for name in ("requests", "bs4", "certifi")
)


class _Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _session(self):
        cookie = self.headers.get("Cookie", "")
        for part in cookie.split(";"):
            name, _, value = part.strip().partition("=")
            if name == "JSESSIONID":
                return value
        return None

    def _send(self, status, body=b"", headers=()):
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        state = self.server.state
        state["requests"].append(("GET", self.path))
        if self.path == "/login":
            return self._send(
                200, b'<form><input name="_csrf" value="form-token">'
                b'<input type="hidden" name="login_format" value="2"></form>',
                [("Content-Type", "text/html")],
            )
        if self._session() not in state["sessions"]:
            return self._send(302, headers=[("Location", "/login")])
        answers = {
            "/server-mode": {"mode": "P2S"}, "/max-size": {"maxsize": 4096},
            "/csrf-token": {"token": "fresh-csrf"},
        }
        if self.path in answers:
            return self._send(
                200, json.dumps(answers[self.path]).encode(), [("Content-Type", "application/json")]
            )
        self._send(404)

    def do_POST(self):
        state = self.server.state
        state["requests"].append(("POST", self.path))
        form = parse_qs(self.rfile.read(int(self.headers.get("Content-Length", 0))).decode())
        if (
            self.path == "/login"
            and form.get("login_format") == ["2"]
            and form.get("password") == [state["password"]]
        ):
            session = f"session-{len(state['sessions']) + state['restarts'] + 1}"
            state["sessions"].add(session)
            return self._send(
                302, headers=[("Location", "/"), ("Set-Cookie", f"JSESSIONID={session}; Path=/")]
            )
        self._send(302, headers=[("Location", "/login?error")])


@unittest.skipUnless(_HTTP_STACK, "requests / bs4 are not installed")
class RealHttpTests(unittest.TestCase):
    """The same three cases through the real RequestManager and a local HTTP server."""

    def setUp(self):
        from core.config import Config
        from utils.request_manager import RequestManager

        self.state = {"sessions": {"session-0"}, "restarts": 0, "password": RIGHT, "requests": []}
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.httpd.state = self.state
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.directory = tempfile.mkdtemp()
        store = MagicMock()
        store.get_password.return_value = None
        self.config = Config(file_name=os.path.join(self.directory, "DATA"), keyring_backend=store)
        self.config.data.update(
            server_url=f"http://127.0.0.1:{self.httpd.server_address[1]}", username="u",
            cookie={"JSESSIONID": "session-0"}, cipher_enabled=False,
        )
        self.stomp = FakeTransport()
        self.notices = []
        self.manager = TransportManager(
            self.config, RequestManager(self.config), self.stomp, FakeTransport()
        )
        self.manager._notify = lambda title, message: self.notices.append(message)
        self.manager.session._notify = self.manager._notify
        self.assertEqual(self.manager.connect(), (True, "connected"))
        self.manager.is_login_phase = False
        self.state["requests"].clear()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        shutil.rmtree(self.directory, ignore_errors=True)

    def _restart_server(self):
        self.state["sessions"].clear()
        self.state["restarts"] += 1
        self.stomp.is_connected = False

    def test_server_restart_with_a_saved_login_recovers_by_itself(self):
        self.config.data["password"] = RIGHT
        self._restart_server()
        with self.assertLogs(level="INFO"):
            self.assertEqual(self.manager.connect(), (True, "connected"))
        self.assertEqual(
            self.state["requests"],
            [("GET", "/server-mode"), ("GET", "/login"), ("POST", "/login"),
             ("GET", "/csrf-token"), ("GET", "/server-mode"), ("GET", "/max-size")],
        )
        self.assertIn(self.config.data["cookie"]["JSESSIONID"], self.state["sessions"])
        self.assertEqual(self.config.data["csrf_token"], "fresh-csrf")
        self.assertEqual(self.config.data["maxsize"], 4096)
        self.assertEqual(self.notices, [])

    def test_wrong_saved_password_stops_with_one_notice(self):
        clock = Clock()
        self.manager.session._clock = clock
        self.config.data["password"] = _credential("old")
        self._restart_server()
        with self.assertLogs(level="WARNING"):
            self.assertFalse(self.manager.connect()[0])
            self.assertEqual(self.notices, [])
            clock.now += session_recovery.REFUSED_RETRY_DELAY
            self.assertFalse(self.manager.connect()[0])
            self.manager._start_reconnect()
        self.assertEqual(self.notices, [session_recovery.SIGNED_OUT_REFUSED])
        self.assertTrue(self.manager.disconnected)
        self.assertEqual(
            [r for r in self.state["requests"] if r[0] == "POST"],
            [("POST", "/login"), ("POST", "/login")],
        )

    def test_no_saved_password_stops_with_one_notice_and_one_request(self):
        self._restart_server()
        with self.assertLogs(level="WARNING"):
            self.assertFalse(self.manager.connect()[0])
        self.assertEqual(self.notices, [session_recovery.SIGNED_OUT_NO_LOGIN])
        self.assertTrue(self.manager.signed_out)
        self.assertEqual(self.state["requests"], [("GET", "/server-mode")])


if __name__ == "__main__":
    unittest.main()
