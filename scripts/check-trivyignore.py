#!/usr/bin/env python3
"""Check that every .trivyignore entry carries a reason and a review date.

Format, one finding per line, with the reason in comment lines directly above
it (several entries may share one reason):

  # Why this cannot reach users of the image, and what would remove it.
  CVE-2026-12345 exp:2027-03-01

Trivy stops applying an entry after its exp: date, so the scan fails again
then; this check fails earlier and says which entry expired. It also refuses
an entry without a date or without a reason.

Usage: check-trivyignore.py [PATH]   (default: .trivyignore in the repo root)
"""

from __future__ import annotations

import re
import sys
from datetime import date, datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENTRY = re.compile(r"(?P<id>[A-Za-z0-9][A-Za-z0-9._:-]*)\s+exp:(?P<date>\d{4}-\d{2}-\d{2})")


def check(text: str, today: date) -> list[str]:
    errors: list[str] = []
    has_reason = False
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line:
            has_reason = False
            continue
        if line.startswith("#"):
            has_reason = has_reason or bool(line.lstrip("#").strip())
            continue
        match = ENTRY.fullmatch(line)
        if not match:
            errors.append(f"line {number}: expected 'ID exp:YYYY-MM-DD', got {line!r}")
            continue
        try:
            review_by = date.fromisoformat(match["date"])
        except ValueError:
            errors.append(f"line {number}: {match['id']} has an invalid date {match['date']}")
            continue
        if not has_reason:
            errors.append(f"line {number}: {match['id']} has no reason comment above it")
        if review_by < today:
            errors.append(f"line {number}: {match['id']} expired on {review_by}; review it")
    return errors


def main(argv: list[str]) -> int:
    path = Path(argv[1]) if len(argv) > 1 else ROOT / ".trivyignore"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        print(f".trivyignore check failed: {error}", file=sys.stderr)
        return 1
    errors = check(text, datetime.now(timezone.utc).date())
    if errors:
        print(f".trivyignore check failed ({path}):", file=sys.stderr)
        for error in errors:
            print(f"  - {error}", file=sys.stderr)
        return 1
    print(f"OK: every entry in {path} has a reason and a review date")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
