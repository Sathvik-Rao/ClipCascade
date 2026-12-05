#!/usr/bin/env python3
"""Fail on any known vulnerability that pip-audit reports, except the ones listed below.

pip-audit reports no severity, so every advisory counts. Every exception must
name the advisory, say why it cannot reach users, and carry a review date. An
expired exception fails the gate, so it cannot be forgotten.

Usage (from ClipCascade_Desktop/src):
  pip-audit -r requirements_linux.txt --strict -f json -o audit.json || true
  python3 ../../scripts/pip-audit-gate.py audit.json

pip-audit exits non-zero when it finds something, hence "|| true"; if it
failed before writing a report, this gate fails on the missing or unreadable
file instead.
"""

from __future__ import annotations

import json
import re
import sys
from datetime import datetime, timezone

# Each entry: "ids" (any advisory id or alias, e.g. GHSA-..., CVE-..., PYSEC-...),
# "package" (as on PyPI), "reason" (why it cannot reach users of the shipped
# clients), "review_by" (YYYY-MM-DD).
EXCEPTIONS: list[dict] = []


def normalize(name: str) -> str:
    # PEP 503 name normalisation: Requests, requests and requests_ are one project.
    return re.sub(r"[-_.]+", "-", name).lower()


def today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def evaluate(report: dict, exceptions: list[dict], now: str) -> tuple[list[str], list[str]]:
    """Return (failures, allowed) for a pip-audit JSON report."""
    if not isinstance(report, dict) or not isinstance(report.get("dependencies"), list):
        return ["unexpected pip-audit output (no 'dependencies' list)"], []

    failures: list[str] = []
    allowed: list[str] = []
    for exception in exceptions:
        if exception["review_by"] < now:
            failures.append(
                f"exception for {exception['package']} expired on {exception['review_by']}; review it"
            )

    seen: set[tuple[str, frozenset[str]]] = set()
    for dependency in report["dependencies"]:
        name = normalize(str(dependency.get("name", "")))
        for vuln in dependency.get("vulns") or []:
            ids = frozenset([vuln.get("id", "")] + list(vuln.get("aliases") or [])) - {""}
            # The same advisory often appears once per database (PYSEC and
            # GHSA) with each listing the other as an alias.
            if any(name == other and ids & other_ids for other, other_ids in seen):
                continue
            seen.add((name, ids))
            fixes = ", ".join(vuln.get("fix_versions") or []) or "none"
            line = (
                f"{dependency.get('name')} {dependency.get('version')} "
                f"{' / '.join(sorted(ids))} (fixed in: {fixes})"
            )
            match = next(
                (
                    e
                    for e in exceptions
                    if normalize(e["package"]) == name and ids & set(e["ids"])
                ),
                None,
            )
            (allowed if match else failures).append(line)
    return failures, allowed


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: pip-audit-gate.py AUDIT_JSON", file=sys.stderr)
        return 2
    try:
        with open(argv[1], encoding="utf-8") as handle:
            report = json.load(handle)
    except (OSError, ValueError) as error:
        print(f"pip-audit gate failed: cannot read {argv[1]}: {error}", file=sys.stderr)
        return 1

    failures, allowed = evaluate(report, EXCEPTIONS, today())
    for line in allowed:
        print(f"allowed (documented exception): {line}")
    if failures:
        print("pip-audit gate failed:", file=sys.stderr)
        for line in failures:
            print(f"  - {line}", file=sys.stderr)
        return 1
    print(f"pip-audit gate passed: {len(report['dependencies'])} packages, no unexcepted advisories.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
