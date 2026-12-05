"""
Where login secrets may live and how they leave again: the pinned platform
credential store, logout with an unreadable store, keyring writes only on
change, and taking over a login saved by a build with the optional keyring
mode.
"""

import base64
import json
import logging
import os
import shutil
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

SRC_ROOT = Path(__file__).resolve().parents[1]
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

import keyring  # noqa: E402

from core.config import Config  # noqa: E402
from utils import secret_storage  # noqa: E402

SERVICE = Config.KEYRING_SERVICE


class FakeStore:
    """An in-memory credential store that counts calls and can be made to fail."""

    priority = 5

    def __init__(self):
        self.store = {}
        self.calls = []
        self.read_error = None
        self.write_error = None
        self.delete_error = None

    def get_password(self, service, account):
        self.calls.append(("get", account))
        if self.read_error is not None:
            raise self.read_error
        return self.store.get((service, account))

    def set_password(self, service, account, value):
        self.calls.append(("set", account))
        if self.write_error is not None:
            raise self.write_error
        self.store[(service, account)] = value

    def delete_password(self, service, account):
        self.calls.append(("delete", account))
        if self.delete_error is not None:
            raise self.delete_error
        if (service, account) not in self.store:
            raise KeyError("no such entry")
        del self.store[(service, account)]

    def writes(self):
        return [call for call in self.calls if call[0] in ("set", "delete")]


class _DataFileCase(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.mkdtemp()
        self.path = os.path.join(self.directory, "DATA")
        self.store = FakeStore()

    def tearDown(self):
        shutil.rmtree(self.directory, ignore_errors=True)

    def _config(self):
        return Config(file_name=self.path, keyring_backend=self.store)

    def _write(self, data):
        with open(self.path, "w") as stream:
            json.dump(data, stream)

    def _read(self):
        with open(self.path) as stream:
            return json.load(stream)

    def _login(self, config):
        config.data.update(
            username="u", server_url="https://clip.example.com",
            cookie={"JSESSIONID": "session"}, csrf_token="csrf",
            hashed_password=b"k" * 32, password="",
        )


class LogoutTests(_DataFileCase):
    LEGACY = {
        "username": "u",
        "server_url": "http://127.0.0.1:8080",
        "cookie": {"JSESSIONID": "abc"},
        "csrf_token": "tok",
        "password": "pw",
        "hashed_password": base64.b64encode(b"k" * 32).decode("ascii"),
    }

    def test_logout_scrubs_plaintext_secrets_when_the_keyring_is_unreadable(self):
        self._write(self.LEGACY)
        config = self._config()
        for key in Config.SECRET_FIELDS:
            self.store.store[(SERVICE, config._secret_account(key))] = '"stored"'
        self.store.read_error = RuntimeError("denied")
        self.assertFalse(config.load())
        # Logging off must not write the old on-disk secrets back.
        self.assertTrue(config.clear_secrets())
        self.assertTrue(config.save())
        saved = self._read()
        for key in Config.SECRET_FIELDS:
            self.assertNotIn(key, saved)
        self.assertEqual(saved["username"], "u")
        # The entries were deleted even though they could not be read.
        deleted = {account for kind, account in self.store.calls if kind == "delete"}
        self.assertEqual(
            deleted, {config._secret_account(key) for key in Config.SECRET_FIELDS}
        )
        self.assertEqual(self.store.store, {})

    def test_logout_reports_entries_it_could_not_remove(self):
        self._write(self.LEGACY)
        self.store.store[(SERVICE, self._config()._secret_account("cookie"))] = '{"JSESSIONID": "x"}'
        self.store.read_error = RuntimeError("locked")
        self.store.delete_error = RuntimeError("locked")
        config = self._config()
        self.assertFalse(config.load())
        self.assertFalse(config.clear_secrets())
        attempts = len(self.store.calls)
        self.assertFalse(config.save())
        # The save right after the failed logout does not prompt a second time.
        self.assertEqual(len(self.store.calls), attempts)
        self.assertEqual(config.unremoved_secrets, Config.SECRET_FIELDS)
        # The DATA file is clean all the same.
        saved = self._read()
        for key in Config.SECRET_FIELDS:
            self.assertNotIn(key, saved)

    def test_logout_without_a_credential_store_cannot_confirm_removal(self):
        self._write(self.LEGACY)
        config = Config(file_name=self.path)
        with patch.object(secret_storage, "backend", side_effect=RuntimeError("none")):
            self.assertFalse(config.load())
            self.assertFalse(config.clear_secrets())
            self.assertFalse(config.save())
        for key in Config.SECRET_FIELDS:
            self.assertNotIn(key, self._read())

    def test_a_missing_entry_counts_as_removed(self):
        config = self._config()
        self._login(config)
        self.assertTrue(config.save())
        # "password" was never stored; deleting it raises in every backend.
        self.assertTrue(config.clear_secrets())
        self.assertTrue(config.save())
        self.assertEqual(self.store.store, {})
        self.assertEqual(config.unremoved_secrets, frozenset())

    def test_a_later_login_clears_the_failure(self):
        config = self._config()
        self._login(config)
        config.save()
        self.store.delete_error = RuntimeError("denied")
        self.store.read_error = RuntimeError("denied")
        self.assertFalse(config.clear_secrets())
        self.store.delete_error = self.store.read_error = None
        self._login(config)
        self.assertTrue(config.save())
        config.clear_secrets()
        self.assertTrue(config.save())
        self.assertEqual(self.store.store, {})


class PinnedBackendTests(_DataFileCase):
    """Config never uses the backend python-keyring would choose by itself."""

    def setUp(self):
        super().setUp()
        self.plaintext = MagicMock(name="python-keyring default backend")
        patches = [
            patch.object(keyring, "get_password", self.plaintext.get_password),
            patch.object(keyring, "set_password", self.plaintext.set_password),
            patch.object(keyring, "delete_password", self.plaintext.delete_password),
            patch.object(keyring, "get_keyring", self.plaintext.get_keyring),
            patch.dict(os.environ, {"PYTHON_KEYRING_BACKEND": "keyrings.alt.file.PlaintextKeyring"}),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

    def _assert_default_backend_untouched(self):
        self.assertEqual(self.plaintext.mock_calls, [])

    def test_secrets_go_to_the_platform_store_only(self):
        store = self.store
        with patch.object(secret_storage, "_platform_backends", return_value=[lambda: store]):
            config = Config(file_name=self.path)
            self._login(config)
            self.assertTrue(config.save())
            self.assertIs(config._keyring(), store)
            reloaded = Config(file_name=self.path)
            self.assertTrue(reloaded.load())
        self.assertEqual(reloaded.data["cookie"], {"JSESSIONID": "session"})
        self.assertEqual(reloaded.data["hashed_password"], b"k" * 32)
        self.assertEqual(len(store.store), 3)
        self._assert_default_backend_untouched()

    def test_no_fallback_when_the_platform_store_is_unusable(self):
        class Unusable:
            priority = 0

        with patch.object(secret_storage, "_platform_backends", return_value=[Unusable]):
            config = Config(file_name=self.path)
            self._login(config)
            self.assertFalse(config.save())
            self.assertIsNone(config._keyring())
            self.assertFalse(config.credentials_use_keyring)
            for key in Config.SECRET_FIELDS:
                self.assertNotIn(key, self._read())
            reloaded = Config(file_name=self.path)
            self.assertFalse(reloaded.load())
            self.assertTrue(reloaded.credential_load_error)
        self._assert_default_backend_untouched()

    def test_backend_takes_the_best_usable_store_in_the_fixed_list(self):
        class Broken:
            def __init__(self):
                raise RuntimeError("service not running")

        class Usable:
            priority = 4

        class Preferred:
            priority = 5.1

        class Unusable:
            priority = 0

        for stores, expected in (
            ([Broken, Usable], Usable), ([Usable, Preferred], Preferred),
            ([Preferred, Usable], Preferred), ([Unusable, Usable], Usable),
        ):
            with patch.object(secret_storage, "_platform_backends", return_value=stores):
                self.assertIsInstance(secret_storage.backend(), expected)
        with patch.object(secret_storage, "_platform_backends", return_value=[Broken, Unusable]):
            with self.assertRaisesRegex(RuntimeError, "service not running"):
                secret_storage.backend()
        with patch.object(secret_storage, "_platform_backends", return_value=[Unusable]):
            with self.assertRaisesRegex(RuntimeError, "unavailable"):
                secret_storage.backend()

    def test_the_fixed_list_holds_only_os_credential_stores(self):
        names = {f"{cls.__module__}.{cls.__name__}" for cls in secret_storage._platform_backends()}
        self.assertTrue(names)
        self.assertLessEqual(names, {
            "keyring.backends.macOS.Keyring",
            "keyring.backends.Windows.WinVaultKeyring",
            "keyring.backends.SecretService.Keyring",
            "keyring.backends.kwallet.DBusKeyring",
        })

    def test_startup_waits_for_a_credential_service_that_is_still_starting(self):
        config = self._config()
        self._login(config)
        config.save()
        not_ready = RuntimeError("service still starting")
        attempts = []
        store = self.store

        def open_store():
            attempts.append(1)
            if len(attempts) < 3:
                raise not_ready
            return store

        with patch.object(secret_storage, "backend", side_effect=open_store), patch.object(
            secret_storage, "is_service_unavailable", side_effect=lambda error: error is not_ready
        ), patch.object(secret_storage.time, "sleep") as sleep:
            reloaded = Config(file_name=self.path)
            self.assertTrue(reloaded.load())
        self.assertEqual(len(attempts), 3)
        self.assertEqual(sleep.call_count, 2)
        self.assertEqual(reloaded.data["cookie"], {"JSESSIONID": "session"})

    def test_a_service_that_stays_down_is_reported_not_treated_as_logged_out(self):
        config = self._config()
        self._login(config)
        config.save()
        down = RuntimeError("down")
        with patch.object(secret_storage, "backend", side_effect=down), patch.object(
            secret_storage, "is_service_unavailable", side_effect=lambda error: error is down
        ), patch.object(secret_storage.time, "sleep"):
            reloaded = Config(file_name=self.path)
            self.assertFalse(reloaded.load())
            self.assertEqual(reloaded.credential_load_error, "The credential service is unavailable.")
            reloaded.save()
        self.assertEqual(len(self.store.store), 3)


class KeyringWriteTests(_DataFileCase):
    def test_unchanged_secrets_are_not_written_again(self):
        config = self._config()
        self._login(config)
        self.assertTrue(config.save())
        self.store.calls.clear()
        for counter in range(1, 51):
            config.data["send_counter"] = counter
            self.assertTrue(config.save())
        self.assertEqual(self.store.calls, [])
        self.assertEqual(self._read()["send_counter"], 50)

    def test_saves_after_a_restart_do_not_touch_the_keyring(self):
        config = self._config()
        self._login(config)
        config.save()
        reloaded = self._config()
        self.assertTrue(reloaded.load())
        self.store.calls.clear()
        for counter in range(5):
            reloaded.data["send_counter"] = counter
            self.assertTrue(reloaded.save())
        self.assertEqual(self.store.calls, [])

    def test_only_the_changed_secret_is_written(self):
        config = self._config()
        self._login(config)
        config.save()
        self.store.calls.clear()
        config.data["csrf_token"] = "rotated"
        self.assertTrue(config.save())
        self.assertEqual(self.store.calls, [("set", config._secret_account("csrf_token"))])
        self.store.calls.clear()
        config.data["csrf_token"] = ""
        self.assertTrue(config.save())
        self.assertEqual(self.store.writes(), [("delete", config._secret_account("csrf_token"))])

    def test_a_failed_removal_is_not_repeated_on_every_save(self):
        config = self._config()
        self._login(config)
        config.data.update(password="hash", save_password=True)
        self.assertTrue(config.save())
        self.store.delete_error = RuntimeError("denied")
        self.store.read_error = RuntimeError("denied")
        with self.assertLogs(level=logging.WARNING):
            config.save_preferences({"save_password": False})
            config.data["password"] = ""
            self.assertFalse(config.save())
        self.store.calls.clear()
        with self.assertNoLogs(level=logging.WARNING):
            for counter in range(20):
                config.data["send_counter"] = counter
                self.assertFalse(config.save())
        self.assertEqual(self.store.calls, [])
        # A logout asks again.
        self.store.delete_error = self.store.read_error = None
        self.assertTrue(config.clear_secrets())
        self.assertTrue(config.save())
        self.assertEqual(self.store.store, {})

    def test_an_old_entry_that_cannot_be_deleted_is_left_for_the_next_start(self):
        ref = "0123456789abcdef"
        self._write({"username": "u", "server_url": "https://clip.example.com", "secret_ref": ref})
        self.store.store[(SERVICE, ref)] = "not json"
        self.store.delete_error = RuntimeError("denied")
        config = self._config()
        with self.assertLogs(level=logging.WARNING):
            self.assertTrue(config.load())
        self.store.calls.clear()
        for counter in range(5):
            config.data["send_counter"] = counter
            self.assertTrue(config.save())
        self.assertEqual(self.store.calls, [])
        self.assertEqual(self._read()["secret_ref"], ref)

    def test_a_failed_write_is_not_repeated_on_every_save(self):
        config = self._config()
        self._login(config)
        self.store.write_error = RuntimeError("locked")
        with self.assertLogs(level=logging.ERROR):
            self.assertFalse(config.save())
        # save() runs on every clipboard send: no OS prompt or error per copy.
        self.store.calls.clear()
        with self.assertNoLogs(level=logging.ERROR):
            for counter in range(20):
                config.data["send_counter"] = counter
                self.assertFalse(config.save())
        self.assertEqual(self.store.calls, [])
        # A new value is tried again.
        self.store.write_error = None
        config.data["cookie"] = {"JSESSIONID": "renewed"}
        self.assertFalse(config.save())
        self.assertEqual(self.store.writes(), [("set", config._secret_account("cookie"))])
        # So is everything after a logout and a new login.
        self.assertTrue(config.clear_secrets())
        self._login(config)
        self.assertTrue(config.save())
        self.assertEqual(len(self.store.store), 3)

    def test_without_a_store_the_error_is_logged_once_per_run(self):
        config = Config(file_name=self.path)
        self._login(config)
        with patch.object(
            secret_storage, "backend", side_effect=RuntimeError("no credential store")
        ):
            with self.assertLogs(level=logging.ERROR) as logs:
                for counter in range(5):
                    config.data["send_counter"] = counter
                    self.assertFalse(config.save())
        self.assertEqual(len(logs.output), 1)

    def test_data_file_is_replaced_atomically_and_owner_only(self):
        config = self._config()
        self._login(config)
        config.data["send_counter"] = 1
        self.assertTrue(config.save())
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)
        before = self._read()
        config.data["send_counter"] = 2
        with patch("core.config.os.replace", side_effect=OSError("disk full")):
            with self.assertLogs(level=logging.ERROR):
                self.assertFalse(config.save())
        # The old file is intact and no temporary file is left behind.
        self.assertEqual(self._read(), before)
        self.assertEqual(os.listdir(self.directory), ["DATA"])


class EarlierKeyringModeTests(_DataFileCase):
    """A build with the optional keyring mode kept the whole login in one entry."""

    REF = "0123456789abcdef0123456789abcdef"
    KEY = b"\x01" * 32

    def _old_install(self, **entry_overrides):
        self._write({
            "username": "alice", "server_url": "https://clip.example.com",
            "cipher_enabled": True, "use_keyring": True, "secret_ref": self.REF,
        })
        entry = {
            "server_url": "https://clip.example.com",
            "username": "alice",
            "secrets": {
                "hashed_password": base64.b64encode(self.KEY).decode("ascii"),
                "cookie": {"JSESSIONID": "old-session"},
                "password": "",
                "csrf_token": "old-csrf",
            },
        }
        entry.update(entry_overrides)
        self.store.store[(SERVICE, self.REF)] = json.dumps(entry)

    def test_login_is_moved_to_this_builds_entries(self):
        self._old_install()
        config = self._config()
        with self.assertLogs(level=logging.INFO) as logs:
            self.assertTrue(config.load())
        self.assertEqual(config.data["cookie"], {"JSESSIONID": "old-session"})
        self.assertEqual(config.data["csrf_token"], "old-csrf")
        self.assertEqual(config.data["hashed_password"], self.KEY)
        self.assertEqual(config.data["password"], "")
        # Stored under the new accounts, the old entry and its pointer gone.
        self.assertNotIn((SERVICE, self.REF), self.store.store)
        self.assertEqual(
            self.store.store[(SERVICE, config._secret_account("cookie"))],
            json.dumps({"JSESSIONID": "old-session"}),
        )
        self.assertEqual(
            self.store.store[(SERVICE, config._secret_account("hashed_password"))],
            base64.b64encode(self.KEY).decode("ascii"),
        )
        saved = self._read()
        self.assertNotIn("secret_ref", saved)
        self.assertNotIn("use_keyring", saved)
        for key in Config.SECRET_FIELDS:
            self.assertNotIn(key, saved)
        output = "\n".join(logs.output)
        for secret in ("old-session", "old-csrf", base64.b64encode(self.KEY).decode("ascii")):
            self.assertNotIn(secret, output)
        # The next start finds the login without the old entry.
        again = self._config()
        self.assertTrue(again.load())
        self.assertEqual(again.data["cookie"], {"JSESSIONID": "old-session"})

    def test_old_entry_is_kept_until_the_new_entries_are_written(self):
        self._old_install()
        self.store.write_error = RuntimeError("locked")
        config = self._config()
        with self.assertLogs(level=logging.ERROR):
            self.assertTrue(config.load())
        self.assertEqual(config.data["cookie"], {"JSESSIONID": "old-session"})
        self.assertIn((SERVICE, self.REF), self.store.store)
        self.assertEqual(self._read()["secret_ref"], self.REF)
        # Once the store accepts writes, the move completes.
        self.store.write_error = None
        retry = self._config()
        self.assertTrue(retry.load())
        self.assertNotIn((SERVICE, self.REF), self.store.store)
        self.assertNotIn("secret_ref", self._read())
        self.assertEqual(retry.data["hashed_password"], self.KEY)

    def test_entry_for_another_login_is_removed_without_being_used(self):
        self._old_install(username="mallory")
        config = self._config()
        self.assertTrue(config.load())
        self.assertIsNone(config.data["cookie"])
        self.assertIsNone(config.data["hashed_password"])
        self.assertEqual(self.store.store, {})
        self.assertNotIn("secret_ref", self._read())

    def test_a_newer_login_wins_over_the_old_entry(self):
        self._old_install()
        current = self._config()
        self.store.store[(SERVICE, current._secret_account("cookie"))] = json.dumps(
            {"JSESSIONID": "new-session"}
        )
        self.assertTrue(current.load())
        self.assertEqual(current.data["cookie"], {"JSESSIONID": "new-session"})
        self.assertEqual(current.data["csrf_token"], "")
        self.assertNotIn((SERVICE, self.REF), self.store.store)

    def test_malformed_entry_is_removed_without_being_used(self):
        self._old_install()
        self.store.store[(SERVICE, self.REF)] = "not json"
        config = self._config()
        with self.assertLogs(level=logging.WARNING):
            self.assertTrue(config.load())
        self.assertIsNone(config.data["cookie"])
        self.assertEqual(self.store.store, {})

    def test_unread_entry_survives_a_manual_login(self):
        self._old_install()
        self.store.read_error = RuntimeError("locked")
        config = self._config()
        self.assertFalse(config.load())
        self.store.read_error = None
        self._login(config)
        config.data["username"] = "alice"
        self.assertTrue(config.save())
        # Never read, so it may be the only copy: pointer and entry stay.
        self.assertIn((SERVICE, self.REF), self.store.store)
        self.assertEqual(self._read()["secret_ref"], self.REF)

    def test_logout_removes_the_old_entry_too(self):
        self._old_install()
        self.store.read_error = RuntimeError("locked")
        config = self._config()
        self.assertFalse(config.load())
        self.store.read_error = None
        self.assertTrue(config.clear_secrets())
        self.assertTrue(config.save())
        self.assertEqual(self.store.store, {})
        self.assertNotIn("secret_ref", self._read())

    def test_missing_entry_just_drops_the_pointer(self):
        self._write({"username": "u", "secret_ref": self.REF, "use_keyring": True})
        config = self._config()
        self.assertTrue(config.load())
        self.assertTrue(config.save())
        self.assertNotIn("secret_ref", self._read())


if __name__ == "__main__":
    unittest.main()
