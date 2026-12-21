"""Record CLI review evidence for a planning task with no browser deliverable.

The browser visual-capture path does not apply to this benchmark. Until the
non-visual eligibility policy lands (MDF-001), a pilot run records this task as
visually inapplicable rather than fabricating a browser assessment.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--worktree", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    help_result = subprocess.run(
        [sys.executable, "-m", "dispatchkit.cli", "--help"],
        cwd=args.worktree,
        check=False,
        capture_output=True,
        text=True,
    )
    record = args.worktree / "DECISIONS.json"
    checks = [
        {
            "id": "cli.help",
            "passed": help_result.returncode == 0,
            "detail": (help_result.stdout or help_result.stderr)[-500:],
        },
        {
            "id": "record.present",
            "passed": record.is_file() and record.stat().st_size > 0,
            "detail": "DECISIONS.json present" if record.is_file() else "DECISIONS.json missing",
        },
        {
            "id": "browser.ui",
            "passed": False,
            "detail": "no browser UI is part of this benchmark",
        },
    ]
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "assessment.json").write_text(
        json.dumps(
            {
                "schema": "agent-workflow/visual-assessment/v1",
                "capture_state": "not-applicable",
                "ui_present": False,
                "checks": checks,
                "notes": [
                    "CLI-only task; browser capture is not applicable.",
                    "Eligibility under a non-visual policy is tracked by MDF-001.",
                ],
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
