"""
Login format 2 (docs/LOGIN_FORMAT_2.md): the credential, how a sign-in moves an
account that still has a format 1 password, and the cases that must fail
closed without sending anything weaker.
"""

import hashlib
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

from utils.login_credential import (  # noqa: E402
    LOGIN_FORMAT,
    LOGIN_ITERATIONS,
    derive_login_credential,
    is_legacy_login_credential,
    is_login_credential,
    legacy_login_credential,
)

# The vectors published in docs/LOGIN_FORMAT_2.md. The server, the Android app
# and the web pages are tested against the same values.
VECTORS = [
    ("admin", "test-admin-password",
     "ee03421f32d9912e373e907640bdc134eb00729de186c604d8b53686c209bb49"),
    ("alice", "correct horse battery staple",
     "c89198794905b60722d64a9b3182cc473dcde69be2fa7a4583ec76f0158803ef"),
    ("Ünïcødé", "пароль 🔑 Ünïcødé",
     "7c564f36879181cc603cf288a1e8b929c91180d6e90ce2b71b7c383c180adc4f"),
    ("admin", "admin123",
     "e4c7571b273fb9b4b27fa6c73f41e0055d9b042dfe412796ca8ee8a06b418b06"),
]

_HTTP_STACK = all(
    importlib.util.find_spec(name) is not None for name in ("requests", "bs4", "certifi")
)


class CredentialTests(unittest.TestCase):
    def test_published_vectors(self):
        for username, password, expected in VECTORS:
            self.assertEqual(derive_login_credential(username, password), expected, username)

    def test_definition(self):
        stretched = hashlib.pbkdf2_hmac(
            "sha256", b"pw", b"ClipCascade login 2\x00" + b"bob", LOGIN_ITERATIONS, 32
        )
        expected = hashlib.pbkdf2_hmac(
            "sha256", stretched, b"ClipCascade login credential 2", 1, 32
        ).hex()
        self.assertEqual(derive_login_credential("bob", "pw"), expected)
        self.assertEqual(LOGIN_ITERATIONS, 664937)

    def test_username_and_password_are_used_as_typed(self):
        base = derive_login_credential("bob", "pw")
        self.assertNotEqual(derive_login_credential("Bob", "pw"), base)
        self.assertNotEqual(derive_login_credential("bob ", "pw"), base)
        self.assertNotEqual(derive_login_credential("bob", "pw "), base)

    def test_credential_is_not_the_encryption_key_or_the_old_digest(self):
        from utils.cipher_manager import CipherManager

        config = types.SimpleNamespace(
            data={"username": "admin", "salt": "", "hash_rounds": LOGIN_ITERATIONS}
        )
        key = CipherManager(config).hash_password("test-admin-password")
        credential = derive_login_credential("admin", "test-admin-password")
        self.assertNotEqual(bytes.fromhex(credential), key)
        self.assertNotEqual(credential, legacy_login_credential("test-admin-password"))

    def test_formats_are_told_apart(self):
        credential = derive_login_credential("bob", "pw")
        legacy = legacy_login_credential("pw")
        self.assertEqual(len(credential), 64)
        self.assertEqual(len(legacy), 128)
        self.assertTrue(is_login_credential(credential))
        self.assertFalse(is_login_credential(legacy))
        self.assertFalse(is_login_credential(credential.upper()))
        self.assertFalse(is_login_credential(""))
        self.assertFalse(is_login_credential(None))
        self.assertTrue(is_legacy_login_credential(legacy))
        self.assertFalse(is_legacy_login_credential(credential))
        self.assertEqual(legacy, hashlib.sha3_512(b"pw").hexdigest())
        self.assertEqual(
            legacy_login_credential("test-admin-password"),
            "f1969f574c577146cf42845c916c647a2c3f1701ed7236feb23f5045853c3de8"
            "322de64dd1063cf3aeb6d7cf4382bd4e2815509c006998ab3fa55d330c3ccbd9",
        )


class _Response:
    def __init__(self, status_code, location=None, text="", body=None):
        self.status_code = status_code
        self.headers = {"Location": location} if location is not None else {}
        self.text = text if body is None else json.dumps(body)
        self._body = body

    @property
    def is_redirect(self):
        return "Location" in self.headers and self.status_code in (301, 302, 303, 307, 308)

    def json(self):
        if self._body is None:
            raise ValueError("no JSON")
        return self._body


UPGRADE = _Response(409, body={"error": "login_upgrade_required"})
HOME = _Response(302, "/")
FAILED = _Response(302, "/login?error")


class _Session:
    def __init__(self, posts, page_fields=None):
        self.posts = list(posts)
        self.forms = []
        self.gets = 0
        self.page_fields = {"_csrf": "csrf-token", "login_format": "2"}
        if page_fields is not None:
            self.page_fields = page_fields
        self.cookies = types.SimpleNamespace(get_dict=lambda: {"JSESSIONID": "authenticated"})

    def get(self, url, **kwargs):
        self.gets += 1
        inputs = "".join(
            f'<input type="hidden" name="{name}" value="{value}">'
            for name, value in self.page_fields.items()
        )
        return _Response(200, text=f"<form>{inputs}</form>")

    def post(self, url, **kwargs):
        self.forms.append(dict(kwargs["data"]))
        return self.posts.pop(0)


class RequestManagerLoginTests(unittest.TestCase):
    PASSWORD = "test-admin-password"

    def setUp(self):
        from utils import request_manager as request_module

        self.module = request_module
        self.config = types.SimpleNamespace(data={
            "server_url": "https://clip.example.com", "username": "admin",
            "password": VECTORS[0][2], "ssl_ca_bundle": "", "login_format_2_accounts": [],
        })

    def _login(self, session, password=None):
        manager = self.module.RequestManager(self.config)
        with patch.object(self.module.requests, "Session", lambda: session), \
                self.assertLogs(level="INFO"):
            result = manager.login(password=password)
        return manager, result

    def test_sends_the_format_2_credential_and_remembers_the_account(self):
        session = _Session([HOME])
        manager, (ok, _, cookie) = self._login(session)
        self.assertTrue(ok)
        self.assertEqual(cookie, {"JSESSIONID": "authenticated"})
        self.assertEqual(session.forms, [{
            "username": "admin", "password": VECTORS[0][2], "login_format": "2",
            "_csrf": "csrf-token",
        }])
        self.assertEqual(
            self.config.data["login_format_2_accounts"], ["https://clip.example.com\nadmin"]
        )
        self.assertFalse(manager.login_incompatible)

    def test_server_without_the_marker_gets_nothing(self):
        session = _Session([], page_fields={"_csrf": "csrf-token"})
        manager, (ok, message, cookie) = self._login(session)
        self.assertFalse(ok)
        self.assertIsNone(cookie)
        self.assertEqual(session.forms, [])
        self.assertTrue(manager.login_incompatible)
        self.assertFalse(manager.login_rejected)
        self.assertEqual(message, self.module.SERVER_FORMAT_TOO_OLD)

    def test_server_with_a_newer_format_gets_nothing(self):
        session = _Session([], page_fields={"_csrf": "csrf-token", "login_format": "3"})
        manager, (ok, message, _) = self._login(session)
        self.assertFalse(ok)
        self.assertEqual(session.forms, [])
        self.assertTrue(manager.login_incompatible)
        self.assertIn("newer sign-in format (3)", message)

    def test_upgrade_sends_the_old_digest_once_with_the_typed_password(self):
        session = _Session([UPGRADE, HOME])
        manager, (ok, _, _) = self._login(session, password=self.PASSWORD)
        self.assertTrue(ok)
        self.assertEqual(len(session.forms), 2)
        self.assertNotIn("legacy_password", session.forms[0])
        self.assertEqual(session.forms[1]["legacy_password"], legacy_login_credential(self.PASSWORD))
        self.assertEqual(session.forms[1]["password"], VECTORS[0][2])
        self.assertEqual(session.forms[1]["login_format"], "2")
        self.assertEqual(session.gets, 1)
        self.assertIn("https://clip.example.com\nadmin", self.config.data["login_format_2_accounts"])

    def test_upgrade_with_the_wrong_password_is_a_refused_login(self):
        session = _Session([UPGRADE, FAILED])
        manager, (ok, _, _) = self._login(session, password="wrong")
        self.assertFalse(ok)
        self.assertTrue(manager.login_rejected)
        self.assertEqual(self.config.data["login_format_2_accounts"], [])

    def test_a_saved_credential_never_moves_an_account(self):
        session = _Session([UPGRADE])
        manager, (ok, message, _) = self._login(session)
        self.assertFalse(ok)
        self.assertEqual(len(session.forms), 1)
        self.assertTrue(manager.login_incompatible)
        self.assertEqual(message, self.module.UPGRADE_NEEDS_PASSWORD)

    def test_an_account_already_moved_is_not_moved_again(self):
        self.config.data["login_format_2_accounts"] = ["https://clip.example.com\nadmin"]
        session = _Session([UPGRADE])
        manager, (ok, message, _) = self._login(session, password=self.PASSWORD)
        self.assertFalse(ok)
        self.assertEqual(len(session.forms), 1)
        self.assertNotIn("legacy_password", session.forms[0])
        self.assertTrue(manager.login_incompatible)
        self.assertEqual(message, self.module.UPGRADE_REFUSED)

    def test_the_memory_is_per_server_and_user(self):
        self.config.data["login_format_2_accounts"] = [
            "https://other.example.com\nadmin", "https://clip.example.com\nalice",
        ]
        session = _Session([UPGRADE, HOME])
        _, (ok, _, _) = self._login(session, password=self.PASSWORD)
        self.assertTrue(ok)
        self.assertIn("legacy_password", session.forms[1])

    def test_the_memory_is_bounded(self):
        self.config.data["login_format_2_accounts"] = [f"https://s{i}.example.com\nu" for i in range(40)]
        self._login(_Session([HOME]))
        accounts = self.config.data["login_format_2_accounts"]
        self.assertEqual(len(accounts), 32)
        self.assertEqual(accounts[-1], "https://clip.example.com\nadmin")

    def test_a_409_that_is_not_an_upgrade_request_sends_nothing_more(self):
        session = _Session([_Response(409, text="conflict")])
        manager, (ok, _, _) = self._login(session, password=self.PASSWORD)
        self.assertFalse(ok)
        self.assertEqual(len(session.forms), 1)

    def test_426_is_reported_as_incompatible(self):
        session = _Session([_Response(426, text="update")])
        manager, (ok, message, _) = self._login(session, password=self.PASSWORD)
        self.assertFalse(ok)
        self.assertTrue(manager.login_incompatible)
        self.assertIn("426", message)

    def test_an_old_saved_digest_is_never_sent(self):
        self.config.data["password"] = legacy_login_credential(self.PASSWORD)
        session = _Session([HOME])
        manager, (ok, _, _) = self._login(session)
        self.assertFalse(ok)
        self.assertEqual(session.forms, [])


class SessionRecoveryTests(unittest.TestCase):
    def _recovery(self, password, request_manager=None):
        from utils.session_recovery import SessionRecovery

        config = types.SimpleNamespace(data={"username": "u", "password": password}, save=lambda: True)
        notices = []
        recovery = SessionRecovery(
            config, request_manager or MagicMock(), lambda title, message: notices.append(message)
        )
        return recovery, notices

    def test_an_old_saved_digest_is_not_a_saved_login(self):
        recovery, _ = self._recovery(legacy_login_credential("pw"))
        self.assertFalse(recovery.has_saved_login())
        recovery, _ = self._recovery(derive_login_credential("u", "pw"))
        self.assertTrue(recovery.has_saved_login())

    def test_an_incompatible_server_signs_out_at_once_with_its_reason(self):
        from utils import session_recovery

        manager = MagicMock()
        manager.login.return_value = (False, "x", None)
        manager.login_incompatible = True
        manager.login_rejected = False
        manager.login_message = "The server still keeps this account in the old sign-in format."
        recovery, notices = self._recovery("a" * 64, manager)
        with self.assertLogs(level="WARNING"):
            self.assertEqual(recovery.recover(), session_recovery.SIGNED_OUT)
        self.assertEqual(len(notices), 1)
        self.assertIn("old sign-in format", notices[0])
        manager.login.assert_called_once_with()


class _UpgradeServer(http.server.BaseHTTPRequestHandler):
    """A server that keeps one account in format 1 until a sign-in moves it."""

    def log_message(self, *args):
        pass

    def _send(self, status, body=b"", headers=()):
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/login":
            return self._send(200, (
                b'<form><input type="hidden" name="_csrf" value="t">'
                b'<input type="hidden" name="login_format" value="2"></form>'
            ), [("Content-Type", "text/html")])
        self._send(404)

    def do_POST(self):
        state = self.server.state
        form = parse_qs(self.rfile.read(int(self.headers.get("Content-Length", 0))).decode())
        state["posts"].append(form)
        if form.get("login_format") != ["2"]:
            return self._send(426, b"update")
        credential = form["password"][0]
        if state["stored"][0] == "legacy":
            legacy = form.get("legacy_password", [None])[0]
            if legacy is None:
                return self._send(409, b'{"error":"login_upgrade_required"}',
                                  [("Content-Type", "application/json")])
            if legacy != state["stored"][1]:
                return self._send(302, headers=[("Location", "/login?error")])
            state["stored"] = ("v2", credential)
        elif credential != state["stored"][1]:
            return self._send(302, headers=[("Location", "/login?error")])
        self._send(302, headers=[("Location", "/"), ("Set-Cookie", "JSESSIONID=s1; Path=/")])


@unittest.skipUnless(_HTTP_STACK, "requests / bs4 are not installed")
class RealHttpUpgradeTests(unittest.TestCase):
    PASSWORD = "correct horse battery staple"

    def setUp(self):
        from core.config import Config
        from utils.request_manager import RequestManager

        self.state = {"stored": ("legacy", legacy_login_credential(self.PASSWORD)), "posts": []}
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _UpgradeServer)
        self.httpd.state = self.state
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.directory = tempfile.mkdtemp()
        store = MagicMock()
        store.get_password.return_value = None
        self.config = Config(file_name=os.path.join(self.directory, "DATA"), keyring_backend=store)
        self.config.data.update(
            server_url=f"http://127.0.0.1:{self.httpd.server_address[1]}", username="alice",
        )
        self.requests = RequestManager(self.config)

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        shutil.rmtree(self.directory, ignore_errors=True)

    def test_first_sign_in_moves_the_account_and_later_ones_use_format_2_only(self):
        self.config.data["password"] = derive_login_credential("alice", self.PASSWORD)
        with self.assertLogs(level="INFO"):
            ok, _, cookie = self.requests.login(password=self.PASSWORD)
        self.assertTrue(ok)
        self.assertEqual(cookie, {"JSESSIONID": "s1"})
        self.assertEqual(self.state["stored"], ("v2", VECTORS[1][2]))
        self.assertEqual(len(self.state["posts"]), 2)
        # The moved account is remembered with the address actually used.
        self.assertEqual(
            self.config.data["login_format_2_accounts"],
            [f"{self.config.data['server_url']}\nalice"],
        )
        with self.assertLogs(level="INFO"):
            ok, _, _ = self.requests.login(password=self.PASSWORD)
        self.assertTrue(ok)
        self.assertEqual(len(self.state["posts"]), 3)
        self.assertNotIn("legacy_password", self.state["posts"][2])

    def test_server_rolled_back_to_format_1_is_refused_by_a_device_that_moved(self):
        self.config.data["password"] = derive_login_credential("alice", self.PASSWORD)
        with self.assertLogs(level="INFO"):
            self.assertTrue(self.requests.login(password=self.PASSWORD)[0])
        self.state["stored"] = ("legacy", legacy_login_credential(self.PASSWORD))
        with self.assertLogs(level="ERROR"):
            ok, message, _ = self.requests.login(password=self.PASSWORD)
        self.assertFalse(ok)
        self.assertTrue(self.requests.login_incompatible)
        self.assertNotIn("legacy_password", self.state["posts"][-1])

    def test_the_memory_survives_a_restart(self):
        from core.config import Config

        self.config.data["password"] = derive_login_credential("alice", self.PASSWORD)
        with self.assertLogs(level="INFO"):
            self.assertTrue(self.requests.login(password=self.PASSWORD)[0])
        self.config.save()
        reloaded = Config(file_name=self.config.file_name, keyring_backend=MagicMock(
            get_password=MagicMock(return_value=None)))
        reloaded.load()
        self.assertEqual(
            reloaded.data["login_format_2_accounts"], self.config.data["login_format_2_accounts"]
        )


if __name__ == "__main__":
    unittest.main()
