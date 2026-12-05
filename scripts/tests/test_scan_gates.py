"""Tests for the scan gates: scripts/pip-audit-gate.py and scripts/check-trivyignore.py.

Run from the repository root:
  python3 -m unittest discover -s scripts/tests -v
"""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

from _support import ROOT, load, run


class PipAuditGateTest(unittest.TestCase):
    NOW = "2026-12-04"

    def setUp(self):
        self.gate = load("pip-audit-gate")

    @staticmethod
    def report(*vulns, name="Requests", version="2.32.3"):
        return {"dependencies": [{"name": name, "version": version, "vulns": list(vulns)},
                                 {"name": "xxhash", "version": "3.5.0", "vulns": []}]}

    NETRC = {"id": "PYSEC-2026-1872", "aliases": ["CVE-2024-47081", "GHSA-9hjg-9r4m-mvj7"],
             "fix_versions": ["2.32.4"]}
    NETRC_GHSA = {"id": "GHSA-9hjg-9r4m-mvj7", "aliases": ["CVE-2024-47081", "PYSEC-2026-1872"],
                  "fix_versions": ["2.32.4"]}

    def test_clean_report_passes(self):
        self.assertEqual(self.gate.evaluate(self.report(), [], self.NOW), ([], []))

    def test_any_advisory_fails(self):
        failures, allowed = self.gate.evaluate(self.report(self.NETRC), [], self.NOW)
        self.assertEqual(len(failures), 1)
        self.assertIn("CVE-2024-47081", failures[0])
        self.assertIn("fixed in: 2.32.4", failures[0])
        self.assertEqual(allowed, [])

    def test_same_advisory_from_two_databases_counts_once(self):
        failures, _ = self.gate.evaluate(self.report(self.NETRC, self.NETRC_GHSA, self.NETRC), [], self.NOW)
        self.assertEqual(len(failures), 1)

    def test_exception_matches_any_alias_and_normalised_name(self):
        exception = {"ids": ["CVE-2024-47081"], "package": "requests", "reason": "test",
                     "review_by": "2027-01-01"}
        failures, allowed = self.gate.evaluate(self.report(self.NETRC), [exception], self.NOW)
        self.assertEqual(failures, [])
        self.assertEqual(len(allowed), 1)

    def test_exception_for_another_package_does_not_apply(self):
        exception = {"ids": ["CVE-2024-47081"], "package": "urllib3", "reason": "test",
                     "review_by": "2027-01-01"}
        failures, _ = self.gate.evaluate(self.report(self.NETRC), [exception], self.NOW)
        self.assertEqual(len(failures), 1)

    def test_expired_exception_fails_even_if_unused(self):
        exception = {"ids": ["CVE-2000-0001"], "package": "requests", "reason": "test",
                     "review_by": "2026-12-03"}
        failures, _ = self.gate.evaluate(self.report(), [exception], self.NOW)
        self.assertEqual(failures, ["exception for requests expired on 2026-12-03; review it"])

    def test_malformed_report_fails(self):
        for report in ({}, {"dependencies": None}, [], "text"):
            with self.subTest(report=report):
                failures, _ = self.gate.evaluate(report, [], self.NOW)
                self.assertEqual(len(failures), 1)

    def test_command_line_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "audit.json"
            path.write_text(json.dumps(self.report(self.NETRC)))
            self.assertEqual(run("pip-audit-gate.py", str(path)).returncode, 1)
            path.write_text(json.dumps(self.report()))
            self.assertEqual(run("pip-audit-gate.py", str(path)).returncode, 0)
            self.assertEqual(run("pip-audit-gate.py", str(Path(tmp) / "missing.json")).returncode, 1)
            path.write_text("not json")
            self.assertEqual(run("pip-audit-gate.py", str(path)).returncode, 1)

    def test_shipped_exceptions_are_complete(self):
        for exception in self.gate.EXCEPTIONS:
            with self.subTest(exception=exception):
                self.assertTrue(exception["ids"] and exception["package"] and exception["reason"])
                date.fromisoformat(exception["review_by"])


class TrivyIgnoreTest(unittest.TestCase):
    TODAY = date(2026, 12, 4)

    def setUp(self):
        self.tool = load("check-trivyignore")

    def test_entries_need_a_reason_and_a_future_date(self):
        text = (
            "# header\n\n"
            "# reason shared by two entries\n"
            "CVE-2026-1 exp:2027-01-01\n"
            "CVE-2026-2 exp:2027-01-01\n"
            "\n"
            "CVE-2026-3 exp:2027-01-01\n"
            "# reason\n"
            "CVE-2026-4\n"
            "# reason\n"
            "CVE-2026-5 exp:2026-12-03\n"
            "# reason\n"
            "CVE-2026-6 exp:2026-13-01\n"
            "#\n"
            "\n"
            "#\n"
            "GHSA-aaaa-bbbb-cccc exp:2027-01-01\n"
        )
        errors = self.tool.check(text, self.TODAY)
        self.assertEqual(
            errors,
            [
                "line 7: CVE-2026-3 has no reason comment above it",
                "line 9: expected 'ID exp:YYYY-MM-DD', got 'CVE-2026-4'",
                "line 11: CVE-2026-5 expired on 2026-12-03; review it",
                "line 13: CVE-2026-6 has an invalid date 2026-13-01",
                "line 17: GHSA-aaaa-bbbb-cccc has no reason comment above it",
            ],
        )

    def test_shipped_file_passes(self):
        result = run("check-trivyignore.py", str(ROOT / ".trivyignore"))
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
