import importlib.util
import os
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('dns_challenge', Path(__file__).parents[1] / 'deploy/dns_challenge.py')
hook = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hook)


class ChallengeTests(unittest.TestCase):
    @patch.dict(os.environ, {'CERTBOT_DOMAIN': 'clipcascade.presley.nz', 'CERTBOT_VALIDATION': 'proof'})
    @patch.object(hook.time, 'sleep')
    @patch.object(hook.subprocess, 'run')
    def test_auth_waits_for_dns_and_returns_record_id(self, run, sleep):
        run.return_value = subprocess.CompletedProcess([], 0, '123\n', '')
        with patch('sys.argv', ['hook', 'auth']), patch('builtins.print') as output:
            hook.main()
        self.assertIn('"validation": "proof"', run.call_args.kwargs['input'])
        output.assert_called_once_with('123', flush=True)
        sleep.assert_called_once_with(60)

    @patch.dict(os.environ, {'CERTBOT_DOMAIN': 'clipcascade.presley.nz', 'CERTBOT_VALIDATION': 'proof'})
    @patch.object(hook.subprocess, 'run')
    def test_dns_failure_is_not_reported_as_success(self, run):
        run.return_value = subprocess.CompletedProcess([], 1, '', 'private provider details')
        with patch('sys.argv', ['hook', 'auth']), self.assertRaisesRegex(RuntimeError, '^Certificate DNS challenge failed on Pi$'):
            hook.main()
