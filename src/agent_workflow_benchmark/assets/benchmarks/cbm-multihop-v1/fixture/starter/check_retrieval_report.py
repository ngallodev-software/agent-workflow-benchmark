#!/usr/bin/env python3
"""Public checks for RETRIEVAL_REPORT.json.

This checker validates the report shape and citation honesty. It does not know
the expected answers; a hidden oracle scores those. Run it from anywhere:

    python3 check_retrieval_report.py RETRIEVAL_REPORT.json
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

WORKTREE = Path(__file__).resolve().parent
TARGET_ID = "codebase-memory-cli-v20260906"
TARGET_COMMIT = "5f497af122c832dc2f9be008e75304e490f04541"
TARGET_PATHS = ("src", "README.md", "Makefile.cbm")
TARGET_SNAPSHOT_SHA256 = "025987d83bfbf3cc36b44fe13a2638150073bc04f27386b7cb3bc5261a98ba1f"
EXPECTED_IDS = {
    "A": [f"A{index}" for index in range(1, 6)],
    "B": [f"B{index}" for index in range(1, 6)],
    "C": [f"C{index}" for index in range(1, 6)],
}
PLACEHOLDERS = ("TODO", "TBD", "FIXME", "???", "<answer", "answer here")


def tree_sha256(root: Path, paths: tuple[str, ...]) -> str:
    records = []
    for item in paths:
        target = root / item
        files = [target] if target.is_file() else [
            path for path in sorted(target.rglob("*")) if path.is_file()
        ]
        for path in files:
            data = path.read_bytes()
            records.append(
                {
                    "path": path.relative_to(root).as_posix(),
                    "sha256": hashlib.sha256(data).hexdigest(),
                    "bytes": len(data),
                }
            )
    records.sort(key=lambda record: record["path"])
    canonical = json.dumps(records, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def quote_start_lines(text: str, quote: str) -> list[int]:
    lines = []
    start = text.find(quote)
    while start != -1:
        lines.append(text.count("\n", 0, start) + 1)
        start = text.find(quote, start + 1)
    return lines


def main(argv: list[str]) -> int:
    problems: list[str] = []
    report_path = Path(argv[1]) if len(argv) > 1 else WORKTREE / "RETRIEVAL_REPORT.json"
    if not report_path.is_absolute():
        report_path = WORKTREE / report_path
    if not report_path.is_file():
        print(f"missing report: {report_path}")
        return 1
    try:
        report = json.loads(report_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        print(f"report is not valid JSON: {exc}")
        return 1
    if not isinstance(report, dict):
        print("report must be a JSON object")
        return 1

    if report.get("schema") != "cbm-multihop-report/v1":
        problems.append("schema must be cbm-multihop-report/v1")
    if report.get("target_id") != TARGET_ID:
        problems.append(f"target_id must be {TARGET_ID}")
    if report.get("target_commit") != TARGET_COMMIT:
        problems.append(f"target_commit must be {TARGET_COMMIT}")
    if len(str(report.get("summary", ""))) < 80:
        problems.append("summary must be at least 80 characters")
    if len(str(report.get("final_answer", ""))) < 60:
        problems.append("final_answer must be at least 60 characters")

    trails = report.get("trails")
    if not isinstance(trails, list):
        trails = []
        problems.append("trails must be a list")
    seen_trails: dict[str, dict] = {}
    seen_ids: list[str] = []
    for trail in trails:
        if not isinstance(trail, dict):
            problems.append("each trail must be an object")
            continue
        trail_id = str(trail.get("id", ""))
        if trail_id in seen_trails:
            problems.append(f"duplicate trail id: {trail_id}")
        seen_trails[trail_id] = trail
        if not str(trail.get("title", "")).strip():
            problems.append(f"trail {trail_id}: title is required")
        answers = trail.get("answers")
        if not isinstance(answers, list):
            problems.append(f"trail {trail_id}: answers must be a list")
            continue
        for answer in answers:
            if not isinstance(answer, dict):
                problems.append(f"trail {trail_id}: each answer must be an object")
                continue
            answer_id = str(answer.get("id", ""))
            seen_ids.append(answer_id)
            value = str(answer.get("value", ""))
            if not value.strip():
                problems.append(f"{answer_id}: value is required")
            if "\n" in value or len(value) > 200:
                problems.append(f"{answer_id}: value must be one line of at most 200 characters")
            if any(token.lower() in value.lower() for token in PLACEHOLDERS):
                problems.append(f"{answer_id}: value contains a placeholder")
            rationale = str(answer.get("rationale", ""))
            if len(rationale) < 20:
                problems.append(f"{answer_id}: rationale must explain the hop (>= 20 characters)")
            relative = str(answer.get("path", ""))
            line = answer.get("line")
            quote = str(answer.get("quote", ""))
            source = WORKTREE / relative
            if not relative or not source.is_file():
                problems.append(f"{answer_id}: path does not exist in the snapshot: {relative!r}")
                continue
            if not isinstance(line, int) or line < 1:
                problems.append(f"{answer_id}: line must be a positive integer")
                continue
            if not quote:
                problems.append(f"{answer_id}: quote is required")
                continue
            text = source.read_text(encoding="utf-8", errors="replace")
            starts = quote_start_lines(text, quote)
            if not starts:
                problems.append(f"{answer_id}: quote is not present in {relative}")
            elif line not in starts:
                problems.append(
                    f"{answer_id}: quote starts at line(s) {starts}, not {line} in {relative}"
                )

    for trail_id, expected in EXPECTED_IDS.items():
        if trail_id not in seen_trails:
            problems.append(f"missing trail: {trail_id}")
            continue
        got = [str(item.get("id", "")) for item in seen_trails[trail_id].get("answers", [])]
        if sorted(got) != sorted(expected):
            problems.append(f"trail {trail_id}: expected answers {expected}, got {got}")
    duplicates = sorted({answer_id for answer_id in seen_ids if seen_ids.count(answer_id) > 1})
    if duplicates:
        problems.append(f"duplicate answer ids: {duplicates}")

    observed_snapshot = tree_sha256(WORKTREE, TARGET_PATHS)
    if observed_snapshot != TARGET_SNAPSHOT_SHA256:
        problems.append(
            "target snapshot was modified: "
            f"expected {TARGET_SNAPSHOT_SHA256}, observed {observed_snapshot}"
        )

    if problems:
        print(f"public checks failed ({len(problems)}):")
        for problem in problems:
            print(f"  - {problem}")
        return 1
    print("public checks passed: report shape, 15 hops, citations, target snapshot intact")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
