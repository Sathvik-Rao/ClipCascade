"""
A size limit that only applies while the server is in P2P mode must not
replace the user's saved "no local limit" setting.
"""

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

SRC_ROOT = Path(__file__).resolve().parents[1]
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from core.config import Config  # noqa: E402
from utils import server_discovery  # noqa: E402


class _Store:
    def __init__(self):
        self.store = {}

    def get_password(self, service, account):
        return self.store.get((service, account))

    def set_password(self, service, account, value):
        self.store[(service, account)] = value

    def delete_password(self, service, account):
        self.store.pop((service, account), None)


class RuntimeLimitTests(unittest.TestCase):
    LIMIT = "max_clipboard_size_local_limit_bytes"

    def setUp(self):
        self.directory = tempfile.mkdtemp()
        self.path = os.path.join(self.directory, "DATA")

    def tearDown(self):
        shutil.rmtree(self.directory, ignore_errors=True)

    def _config(self):
        return Config(file_name=self.path, keyring_backend=_Store())

    def _read(self):
        with open(self.path) as stream:
            return json.load(stream)

    def _discover(self, config, mode):
        answers = {
            "/server-mode": {"mode": mode},
            "/stun-url": {"url": "stun:stun.example.com:3478"},
            "/max-size": {"maxsize": 5000},
        }
        requests = MagicMock()
        requests.get.side_effect = lambda url, **_: MagicMock(
            status_code=200, json=lambda: answers[url.rsplit("8080", 1)[-1]]
        )
        server_discovery.discover_server(config, requests)
        return server_discovery

    def _unlimited(self):
        config = self._config()
        config.data.update(
            server_url="http://192.168.1.5:8080", cookie={"JSESSIONID": "s"},
            clipboard_limit_display={"amount": "", "unit": "No local limit"},
        )
        config.data[self.LIMIT] = None
        return config

    def test_p2p_bound_applies_to_the_run_but_is_not_saved(self):
        config = self._unlimited()
        discovery = self._discover(config, "P2P")
        # The transports read a bounded value...
        self.assertEqual(config.data[self.LIMIT], discovery.MAX_SIZE)
        # ...while every save keeps the user's "no local limit".
        self.assertTrue(config.save())
        self.assertIsNone(self._read()[self.LIMIT])
        self.assertTrue(config.save_preferences({"notification": False}))
        self.assertIsNone(self._read()[self.LIMIT])
        self.assertEqual(config.data[self.LIMIT], discovery.MAX_SIZE)
        # A second discovery in the same mode keeps both values.
        self._discover(config, "P2P")
        self.assertEqual(config.data[self.LIMIT], discovery.MAX_SIZE)
        self.assertIsNone(config.saved_value(self.LIMIT))

    def test_unlimited_returns_when_the_server_is_back_in_relay_mode(self):
        config = self._unlimited()
        self._discover(config, "P2P")
        config.save()
        self._discover(config, "P2S")
        self.assertIsNone(config.data[self.LIMIT])
        self.assertEqual(config.data["maxsize"], 5000)
        config.save()
        self.assertIsNone(self._read()[self.LIMIT])

    def test_a_limit_the_user_chose_is_left_alone(self):
        config = self._unlimited()
        config.data[self.LIMIT] = 2048
        self._discover(config, "P2P")
        self.assertEqual(config.data[self.LIMIT], 2048)
        config.save()
        self.assertEqual(self._read()[self.LIMIT], 2048)

    def test_a_new_user_choice_replaces_the_run_only_value(self):
        config = self._unlimited()
        discovery = self._discover(config, "P2P")
        self.assertTrue(config.save_preferences({self.LIMIT: discovery.MAX_SIZE}))
        self.assertEqual(self._read()[self.LIMIT], discovery.MAX_SIZE)
        config.save()
        self.assertEqual(self._read()[self.LIMIT], discovery.MAX_SIZE)

    def test_the_login_form_edits_the_saved_value(self):
        config = self._unlimited()
        self._discover(config, "P2P")
        config.clear_runtime_override(self.LIMIT)  # what both login forms do on opening
        self.assertIsNone(config.data[self.LIMIT])


if __name__ == "__main__":
    unittest.main()
