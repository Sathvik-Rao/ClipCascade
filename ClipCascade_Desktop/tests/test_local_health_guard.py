import importlib.util
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

spec = importlib.util.spec_from_file_location('local_health_guard', Path(__file__).parents[1] / 'deploy/clipcascade_health_guard.py')
guard = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = guard
spec.loader.exec_module(guard)


class HealthTests(unittest.TestCase):
    def redirect_result(self, location):
        error = HTTPError('https://example.test', 302, 'redirect', {'Location': location}, None)
        with patch.object(guard, 'build_opener') as opener:
            opener.return_value.open.side_effect = error
            return guard.verify_auth_redirect()

    def test_expired_session_preserves_https_port_and_context(self):
        self.assertTrue(self.redirect_result('https://clipcascade.presley.nz:8443/clipcascade/login'))

    def test_expired_session_rejects_unreachable_backend_redirect(self):
        self.assertFalse(self.redirect_result('http://clipcascade.presley.nz:8080/clipcascade/login'))

    def test_expired_session_rejects_wrong_context(self):
        self.assertFalse(self.redirect_result('https://clipcascade.presley.nz:8443/login'))

    def evaluate(self, **overrides):
        values = dict(timestamp=time.time(), signaling_connected=True, remote_peer_count=1,
                      open_data_channels=1, verified_data_channels=1,
                      seconds_since_last_datachannel_proof=1)
        values.update(overrides)
        return guard.evaluate(guard.Telemetry(**values), android_running=True,
                              shizuku_running=True, foreground_running=True,
                              recovery_running=True, clipboard_listener_running=True,
                              release_build=True, now=time.time())

    def test_recent_verified_channel_is_healthy(self):
        self.assertEqual(self.evaluate(), [])

    def test_open_channel_without_proof_is_unhealthy(self):
        failures = self.evaluate(verified_data_channels=0, seconds_since_last_datachannel_proof=None)
        self.assertTrue(any('challenge/response' in failure for failure in failures))

    def test_stale_snapshot_is_not_healthy(self):
        self.assertTrue(any('telemetry stale' in failure for failure in self.evaluate(timestamp=time.time()-100)))
