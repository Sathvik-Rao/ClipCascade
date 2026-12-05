"""
Credential storage rules that the optional plaintext mode of other builds must
not bring back: secrets live only in the OS keyring, a secret the keyring
refused never newly lands on disk, preference saves never write secrets, and an
unreadable keyring is never mistaken for a logout.
"""

import base64
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

SRC_ROOT = Path(__file__).resolve().parents[1]
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from core.config import Config  # noqa: E402


class RecordingKeyring:
    def __init__(self, read_error=None, write_error=None):
        self.store = {}
        self.deleted = []
        self.read_error = read_error
        self.write_error = write_error

    def get_password(self, service, account):
        if self.read_error is not None:
            raise self.read_error
        return self.store.get((service, account))

    def set_password(self, service, account, value):
        if self.write_error is not None:
            raise self.write_error
        self.store[(service, account)] = value

    def delete_password(self, service, account):
        self.deleted.append(account)
        self.store.pop((service, account), None)


class ConfigStorageTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.mkdtemp()
        self.path = os.path.join(self.directory, "DATA")

    def tearDown(self):
        shutil.rmtree(self.directory, ignore_errors=True)

    def _write(self, data):
        with open(self.path, "w") as stream:
            json.dump(data, stream)

    def _read(self):
        with open(self.path) as stream:
            return json.load(stream)

    def test_refused_secret_never_newly_lands_on_disk(self):
        keyring = RecordingKeyring(write_error=RuntimeError("locked"))
        config = Config(file_name=self.path, keyring_backend=keyring)
        config.data["cookie"] = {"JSESSIONID": "fresh"}
        config.data["hashed_password"] = os.urandom(32)
        self.assertFalse(config.save())
        saved = self._read()
        for key in Config.SECRET_FIELDS:
            self.assertNotIn(key, saved)

    def test_refused_secret_keeps_only_the_original_disk_value(self):
        self._write({"username": "u", "cookie": {"JSESSIONID": "old"}})
        keyring = RecordingKeyring(write_error=RuntimeError("locked"))
        config = Config(file_name=self.path, keyring_backend=keyring)
        config.load()
        config.data["cookie"] = {"JSESSIONID": "fresh"}
        self.assertFalse(config.save())
        self.assertEqual(self._read()["cookie"], {"JSESSIONID": "old"})

    def test_stored_secrets_are_stripped_from_disk(self):
        key = os.urandom(32)
        self._write({
            "username": "u",
            "cookie": {"JSESSIONID": "old"},
            "hashed_password": base64.b64encode(key).decode("ascii"),
        })
        keyring = RecordingKeyring()
        config = Config(file_name=self.path, keyring_backend=keyring)
        self.assertTrue(config.load())
        saved = self._read()
        self.assertNotIn("cookie", saved)
        self.assertNotIn("hashed_password", saved)
        self.assertEqual(config.data["hashed_password"], key)

    def test_preference_save_writes_no_secret(self):
        config = Config(file_name=self.path, keyring_backend=RecordingKeyring())
        config.data.update(
            cookie={"JSESSIONID": "s"}, password="p", csrf_token="t",
            hashed_password=os.urandom(32),
        )
        self.assertTrue(config.save_preferences({"notification": False}))
        saved = self._read()
        self.assertFalse(saved["notification"])
        for key in Config.SECRET_FIELDS:
            self.assertNotIn(key, saved)

    def test_preference_save_refuses_secrets_and_storage_mode(self):
        config = Config(file_name=self.path, keyring_backend=RecordingKeyring())
        for updates in ({"cookie": {"JSESSIONID": "s"}}, {"password": "p"}, {"use_keyring": False}):
            with self.assertRaises(ValueError):
                config.save_preferences(updates)
        self.assertFalse(os.path.exists(self.path))

    def test_turning_off_save_password_deletes_the_stored_password(self):
        keyring = RecordingKeyring()
        config = Config(file_name=self.path, keyring_backend=keyring)
        config.data["password"] = "hash"
        config.data["save_password"] = True
        self.assertTrue(config.save())
        account = config._secret_account("password")
        self.assertIn((Config.KEYRING_SERVICE, account), keyring.store)
        self.assertTrue(config.save_preferences({"save_password": False}))
        self.assertNotIn((Config.KEYRING_SERVICE, account), keyring.store)

    def test_unreadable_keyring_fails_closed_and_keeps_entries(self):
        self._write({"username": "u", "server_url": "http://localhost:8080"})
        keyring = RecordingKeyring(read_error=RuntimeError("denied"))
        config = Config(file_name=self.path, keyring_backend=keyring)
        self.assertFalse(config.load())
        self.assertTrue(config.credential_load_error)
        # Empty in-memory secrets now mean "unknown", not "logged out".
        config.save()
        self.assertEqual(keyring.deleted, [])

    def test_storage_mode_left_by_other_builds_is_dropped(self):
        self._write({"username": "u", "use_keyring": False, "secret_ref": "abc"})
        config = Config(file_name=self.path, keyring_backend=RecordingKeyring())
        self.assertTrue(config.load())
        self.assertNotIn("use_keyring", config.data)
        self.assertNotIn("secret_ref", config.data)
        self.assertTrue(config.save())
        saved = self._read()
        self.assertNotIn("use_keyring", saved)
        self.assertNotIn("secret_ref", saved)


if __name__ == "__main__":
    unittest.main()
