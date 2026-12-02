import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('installer', Path(__file__).with_name('install_samsung_release.py'))
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


class InstallerTests(unittest.TestCase):
    def test_invalid_android_home_falls_back_to_build_sdk(self):
        tool = Path('/opt/android-sdk/build-tools/37.0.0/aapt')
        with patch.dict('os.environ', {'ANDROID_HOME': '/config/not-an-sdk'}), \
                patch.object(Path, 'is_dir', return_value=False), \
                patch.object(Path, 'glob', autospec=True, return_value=iter([tool])) as glob:
            self.assertEqual(installer.aapt_path(), tool)
        self.assertEqual(glob.call_args.args[0], Path('/opt/android-sdk/build-tools'))

    def test_different_signer_is_rejected(self):
        with self.assertRaisesRegex(RuntimeError, 'different certificate'):
            installer.verify_certificate('unrelated certificate')

    def test_debug_apk_is_rejected(self):
        with self.assertRaisesRegex(RuntimeError, 'debuggable'):
            installer.verify_release_manifest("package: name='com.clipcascade' application-debuggable")
