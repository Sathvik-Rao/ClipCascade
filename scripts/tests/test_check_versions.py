"""Tests for scripts/check-versions.py.

Run from the repository root:
  python3 -m unittest discover -s scripts/tests -v
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from _support import ROOT, run


class CheckVersionsIosTest(unittest.TestCase):
    """check-versions.py covers the iOS project as well as Android."""

    FILES = (
        "version.json",
        "ClipCascade_Server/ClipCascade_Backend/src/main/java/com/acme/clipcascade/constants/ServerConstants.java",
        "ClipCascade_Desktop/src/core/constants.py",
        "ClipCascade_Desktop/src/pyproject.toml",
        "ClipCascade_Mobile/src/AppVersion.js",
        "ClipCascade_Mobile/src/package.json",
        "ClipCascade_Mobile/src/android/app/build.gradle",
        "ClipCascade_Mobile/src/ios/ClipCascade.xcodeproj/project.pbxproj",
    )
    PBXPROJ = "ClipCascade_Mobile/src/ios/ClipCascade.xcodeproj/project.pbxproj"

    def setUp(self):
        self.tree = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tree)
        for relative in self.FILES:
            target = self.tree / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / relative, target)
        android = json.loads((ROOT / "version.json").read_text())["android"]
        major, minor, patch = (int(part) for part in android.split("."))
        self.android = android
        self.code = str(major * 10000 + minor * 100 + patch)

    def edit_pbxproj(self, old: str, new: str, count: int = -1):
        path = self.tree / self.PBXPROJ
        text = path.read_text()
        self.assertIn(old, text)
        path.write_text(text.replace(old, new, count))

    def check(self) -> subprocess.CompletedProcess:
        return run("check-versions.py", "--root", str(self.tree))

    def test_checkout_passes(self):
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"iOS {self.android} build {self.code}", result.stdout)

    def test_stale_marketing_version_in_one_configuration_fails(self):
        self.edit_pbxproj(f"MARKETING_VERSION = {self.android};", "MARKETING_VERSION = 3.2.0;", 1)
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            f"MARKETING_VERSION=3.2.0 != {self.android} (1 build configuration)", result.stderr
        )

    def test_build_number_not_derived_like_version_code_fails(self):
        self.edit_pbxproj(f"CURRENT_PROJECT_VERSION = {self.code};", "CURRENT_PROJECT_VERSION = 320;")
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            f"CURRENT_PROJECT_VERSION=320 != {self.code} (2 build configurations)", result.stderr
        )

    def test_missing_ios_version_fails(self):
        self.edit_pbxproj("MARKETING_VERSION", "MARKETING_VERSION_GONE")
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("iOS project.pbxproj has no MARKETING_VERSION", result.stderr)


if __name__ == "__main__":
    unittest.main()
