"""Record CLI review evidence for a retrieval task with no browser deliverable.

The browser visual-capture path does not apply to this benchmark. Until the
non-visual eligibility policy lands (MDF-001), a pilot run records this task as
visually inapplicable rather than fabricating a browser assessment.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--worktree", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = args.worktree / "RETRIEVAL_REPORT.json"
    plan = args.worktree / "BENCHMARK_PLAN.md"
    checks = [
        {
            "id": "retrieval.report-present",
            "passed": report.is_file() and report.stat().st_size > 0,
            "detail": f"{report.name} present" if report.is_file() else f"{report.name} missing",
        },
        {
            "id": "retrieval.plan-present",
            "passed": plan.is_file() and plan.stat().st_size > 0,
            "detail": f"{plan.name} present" if plan.is_file() else f"{plan.name} missing",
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
                    "Retrieval-only task; browser capture is not applicable.",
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
