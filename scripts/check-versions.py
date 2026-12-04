#!/usr/bin/env python3
"""Fail if ClipCascade component versions drift from version.json.

Platforms are versioned independently (upstream releases bump only the
platforms that changed), so each component is checked against its own key
rather than against one shared release number.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

PLATFORM_KEYS = ("android", "windows", "linux_gui", "linux_non_gui", "macos", "server")
DESKTOP_KEYS = ("windows", "macos", "linux_gui", "linux_non_gui")
SEMVER = re.compile(r"^\d+\.\d+\.\d+$")


def semver(value: str) -> tuple[int, int, int]:
    major, minor, patch = (int(part) for part in value.split("."))
    return major, minor, patch


def search(path: Path, pattern: str) -> re.Match[str] | None:
    return re.search(pattern, path.read_text(encoding="utf-8"))


def main() -> int:
    versions = json.loads((ROOT / "version.json").read_text(encoding="utf-8"))
    errors: list[str] = []

    for key in PLATFORM_KEYS + ("release",):
        value = versions.get(key)
        if not isinstance(value, str) or not SEMVER.match(value):
            errors.append(f"version.json {key}={value!r} is not a MAJOR.MINOR.PATCH string")
    if errors:
        return report(errors)

    newest = max(semver(versions[key]) for key in PLATFORM_KEYS)
    if semver(versions["release"]) != newest:
        errors.append(
            f"version.json release={versions['release']} is not the newest platform "
            f"version {'.'.join(map(str, newest))}"
        )

    server = ROOT / "ClipCascade_Server/ClipCascade_Backend/src/main/java/com/acme/clipcascade/constants/ServerConstants.java"
    if not search(server, rf'APP_VERSION\s*=\s*"{re.escape(versions["server"])}"'):
        errors.append(f"ServerConstants.APP_VERSION does not match server={versions['server']}")

    # The same anchors the release tooling uses to rewrite these constants.
    constants = ROOT / "ClipCascade_Desktop/src/core/constants.py"
    desktop_patterns = {
        "windows": r'if PLATFORM == WINDOWS:\s*\n\s*APP_VERSION\s*=\s*"([^"]+)"',
        "macos": r'elif PLATFORM == MACOS:\s*\n\s*APP_VERSION\s*=\s*"([^"]+)"',
        "linux_gui": r'if XMODE:\s*\n\s*APP_VERSION\s*=\s*"([^"]+)"',
        "linux_non_gui": r'else:\s*\n\s*APP_VERSION\s*=\s*"([^"]+)"',
    }
    for key, pattern in desktop_patterns.items():
        match = search(constants, pattern)
        if not match:
            errors.append(f"desktop constants.py has no {key} APP_VERSION")
        elif match.group(1) != versions[key]:
            errors.append(f"desktop constants.py {key}={match.group(1)} != {versions[key]}")

    # One wheel ships every desktop flavour; it carries the newest of them.
    desktop_newest = max((versions[key] for key in DESKTOP_KEYS), key=semver)
    pyproject = ROOT / "ClipCascade_Desktop/src/pyproject.toml"
    if not search(pyproject, rf'(?m)^version\s*=\s*"{re.escape(desktop_newest)}"'):
        errors.append(f"desktop pyproject version does not match {desktop_newest}")

    android = versions["android"]
    mobile_checks = [
        (ROOT / "ClipCascade_Mobile/src/AppVersion.js", rf"APP_VERSION = '{re.escape(android)}'", "AppVersion.js"),
        (ROOT / "ClipCascade_Mobile/src/package.json", rf'"version"\s*:\s*"{re.escape(android)}"', "mobile package.json"),
        (ROOT / "ClipCascade_Mobile/src/android/app/build.gradle", rf'versionName\s+"{re.escape(android)}"', "build.gradle versionName"),
    ]
    for path, pattern, label in mobile_checks:
        if not search(path, pattern):
            errors.append(f"{label} does not match android={android}")

    major, minor, patch = semver(android)
    code = major * 10000 + minor * 100 + patch
    gradle = ROOT / "ClipCascade_Mobile/src/android/app/build.gradle"
    if not search(gradle, rf"versionCode\s+{code}\b"):
        errors.append(f"build.gradle versionCode is not {code} for android={android}")

    if errors:
        return report(errors)

    summary = ", ".join(f"{key} {versions[key]}" for key in PLATFORM_KEYS)
    print(f"OK: components match version.json ({summary}; release {versions['release']})")
    return 0


def report(errors: list[str]) -> int:
    print("Version check failed:", file=sys.stderr)
    for err in errors:
        print(f"  - {err}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
