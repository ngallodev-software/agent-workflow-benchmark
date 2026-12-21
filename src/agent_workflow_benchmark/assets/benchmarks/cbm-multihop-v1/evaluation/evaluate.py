from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Mapping

Check = dict[str, Any]

HERE = Path(__file__).resolve().parent
REPORT_NAME = "RETRIEVAL_REPORT.json"
PLAN_NAME = "BENCHMARK_PLAN.md"
PLACEHOLDERS = ("todo", "tbd", "fixme", "???", "<answer", "answer here")


def _load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


ORACLE: dict[str, Any] = _load_json(HERE / "oracle.json")
SNAPSHOT: dict[str, Any] = _load_json(HERE / "target-snapshot.json")
ANSWER_ORDER: list[str] = list(ORACLE["answers"])


def _contract(path: Path, dimension: str) -> tuple[dict[str, Any], dict[str, Mapping[str, Any]]]:
    value = _load_json(path)
    for item in value["dimensions"]:
        if item["id"] == dimension:
            return value, {str(check["id"]): check for check in item["checks"]}
    raise RuntimeError(f"contract has no dimension {dimension}")


def _check(
    definitions: Mapping[str, Mapping[str, Any]],
    id_: str,
    operation: Callable[[], bool],
    detail: str,
) -> Check:
    definition = definitions[id_]
    try:
        passed = bool(operation())
        observed = detail
    except Exception as exc:  # Solution failures become check failures, not harness failures.
        passed = False
        observed = f"{detail}: {type(exc).__name__}: {exc}"
    maximum = float(definition["max_points"])
    return {
        "id": id_,
        "passed": passed,
        "earned_points": maximum if passed else 0.0,
        "evidence_reference": definition["evidence_reference"],
        "detail": observed,
    }


def _failure_checks(
    definitions: Mapping[str, Mapping[str, Any]], exc: Exception
) -> list[Check]:
    return [
        {
            "id": id_,
            "passed": False,
            "earned_points": 0.0,
            "evidence_reference": definition["evidence_reference"],
            "detail": f"evaluator caught solution failure: {type(exc).__name__}: {exc}",
        }
        for id_, definition in definitions.items()
    ]


def _outcome(checks: list[Check], maximum: float) -> dict[str, Any]:
    earned = round(sum(float(item["earned_points"]) for item in checks), 4)
    return {
        "state": "pass" if earned == maximum else ("partial" if earned else "fail"),
        "earned_points": earned,
        "checks": checks,
        "details": [
            f"{sum(1 for item in checks if item['passed'])}/{len(checks)} contracted checks passed"
        ],
    }


def _load_report(worktree: Path) -> tuple[dict[str, Any], str | None, list[str]]:
    """Return (report, error, duplicate keys). Never raises for report problems."""
    path = worktree / REPORT_NAME
    if not path.is_file():
        return {}, f"{REPORT_NAME} is missing", []
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return {}, f"{REPORT_NAME} is unreadable: {exc}", []
    duplicates: list[str] = []

    def pairs_hook(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        value: dict[str, Any] = {}
        for key, item in pairs:
            if key in value:
                duplicates.append(str(key))
            value[key] = item
        return value

    try:
        report = json.loads(text, object_pairs_hook=pairs_hook)
    except json.JSONDecodeError as exc:
        return {}, f"{REPORT_NAME} is not valid JSON: {exc}", []
    if not isinstance(report, dict):
        return {}, f"{REPORT_NAME} must be a JSON object", []
    return report, None, sorted(set(duplicates))


def _answers(report: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    answers: dict[str, dict[str, Any]] = {}
    trails = report.get("trails")
    if not isinstance(trails, list):
        return answers
    for trail in trails:
        if not isinstance(trail, dict):
            continue
        entries = trail.get("answers")
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if isinstance(entry, dict) and str(entry.get("id", "")) not in answers:
                answers[str(entry.get("id", ""))] = entry
    return answers


def _trail_map(report: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    trails = report.get("trails")
    if not isinstance(trails, list):
        return {}
    return {
        str(trail.get("id", "")): trail
        for trail in trails
        if isinstance(trail, dict)
    }


def _safe_source(worktree: Path, relative: str) -> Path | None:
    candidate = Path(relative)
    if not relative or candidate.is_absolute() or any(part in {"..", ""} for part in candidate.parts):
        return None
    source = (worktree / candidate).resolve()
    root = worktree.resolve()
    if source != root and root not in source.parents:
        return None
    return source if source.is_file() else None


def _source_text(worktree: Path, relative: str) -> str | None:
    source = _safe_source(worktree, relative)
    if source is None:
        return None
    return source.read_text(encoding="utf-8", errors="replace")


def _quote_start_lines(text: str, quote: str) -> list[int]:
    lines: list[int] = []
    start = text.find(quote)
    while start != -1:
        lines.append(text.count("\n", 0, start) + 1)
        start = text.find(quote, start + 1)
    return lines


def _value_matches(observed: str, expected: Mapping[str, Any]) -> bool:
    value = observed.strip()
    if expected.get("kind") == "bytes":
        normalized = value.replace("_", "").replace(",", "")
        if not normalized.isdigit():
            return False
        return int(normalized) == int(str(expected["value"]))
    return value == str(expected["value"])


def _tree_sha256(root: Path, paths: tuple[str, ...]) -> str:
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


def _target_intact(worktree: Path) -> bool:
    paths = tuple(str(item) for item in SNAPSHOT["included"])
    try:
        return _tree_sha256(worktree, paths) == SNAPSHOT["target_snapshot_sha256"]
    except OSError:
        return False


def _citation_state(worktree: Path, answer: Mapping[str, Any]) -> tuple[bool, bool, str]:
    """Return (quote honest, path accepted, detail) for one answer."""
    relative = str(answer.get("path", ""))
    quote = str(answer.get("quote", ""))
    line = answer.get("line")
    text = _source_text(worktree, relative)
    if text is None:
        return False, False, f"path is not a readable snapshot file: {relative!r}"
    if not quote:
        return False, False, "quote is empty"
    starts = _quote_start_lines(text, quote)
    if not starts:
        return False, False, "quote is not present in the cited file"
    if not isinstance(line, int) or line not in starts:
        return False, False, f"quote starts at {starts}, not {line!r}"
    return True, True, "quote and line agree"


def hidden_functional(
    worktree: Path, definitions: Mapping[str, Mapping[str, Any]]
) -> list[Check]:
    report, error, _duplicates = _load_report(worktree)
    if error:
        return [
            _check(definitions, id_, lambda: False, error) for id_ in definitions
        ]
    if not _target_intact(worktree):
        return [
            _check(
                definitions,
                id_,
                lambda: False,
                "target snapshot was modified; hidden answers are not scored against edited sources",
            )
            for id_ in definitions
        ]
    answers = _answers(report)
    checks: list[Check] = []
    for answer_id in ANSWER_ORDER:
        expected = ORACLE["answers"][answer_id]
        observed = answers.get(answer_id)
        value = str(observed.get("value", "")) if observed else ""

        def matches(value: str = value, expected: Mapping[str, Any] = expected) -> bool:
            return bool(value) and _value_matches(value, expected)

        checks.append(
            _check(
                definitions,
                f"hidden.{answer_id}",
                matches,
                f"{answer_id}: observed {value!r}" if value else f"{answer_id}: missing",
            )
        )
    return checks


def public_regression(
    worktree: Path, definitions: Mapping[str, Mapping[str, Any]]
) -> list[Check]:
    checker = worktree / "check_retrieval_report.py"
    report_path = worktree / REPORT_NAME
    completed = subprocess.run(
        [sys.executable, str(checker), str(report_path)],
        cwd=worktree,
        check=False,
        capture_output=True,
        text=True,
    ) if checker.is_file() else None
    report, error, _duplicates = _load_report(worktree)
    answers = _answers(report)

    def checker_passes() -> bool:
        return completed is not None and completed.returncode == 0

    def schema_ok() -> bool:
        return (
            error is None
            and report.get("schema") == "cbm-multihop-report/v1"
            and report.get("target_id") == ORACLE["target_id"]
            and report.get("target_commit") == ORACLE["target_commit"]
            and isinstance(report.get("summary"), str)
            and len(str(report.get("summary"))) >= 80
        )

    def answer_set_ok() -> bool:
        return (
            error is None
            and set(answers) == set(ANSWER_ORDER)
            and all(str(answers[id_].get("value", "")).strip() for id_ in ANSWER_ORDER)
        )

    return [
        _check(
            definitions,
            "public.checker",
            checker_passes,
            (completed.stdout + completed.stderr)[-800:] if completed else "checker is missing",
        ),
        _check(definitions, "public.schema", schema_ok, error or "schema fields are present"),
        _check(definitions, "public.answer-set", answer_set_ok, "15 unique hop IDs with values"),
    ]


def robustness(
    worktree: Path, definitions: Mapping[str, Mapping[str, Any]]
) -> list[Check]:
    report, error, _duplicates = _load_report(worktree)
    answers = _answers(report)

    def citations_present() -> bool:
        if error:
            return False
        for answer_id in ANSWER_ORDER:
            honest, _accepted, _detail = _citation_state(worktree, answers.get(answer_id, {}))
            if not honest:
                return False
        return True

    def citations_accepted() -> bool:
        if error:
            return False
        for answer_id in ANSWER_ORDER:
            answer = answers.get(answer_id)
            if not answer:
                return False
            expected = ORACLE["answers"][answer_id]
            relative = str(answer.get("path", ""))
            if relative not in expected["accepted_paths"]:
                return False
            quote = str(answer.get("quote", ""))
            if not all(token in quote for token in expected["quote_contains"]):
                return False
        return True

    def known_ids_only() -> bool:
        return not error and set(answers) <= set(ANSWER_ORDER)

    def value_shape() -> bool:
        if error:
            return False
        for answer_id in ANSWER_ORDER:
            value = str(answers.get(answer_id, {}).get("value", ""))
            if not value or "\n" in value or len(value) > 200:
                return False
        return True

    return [
        _check(
            definitions,
            "robust.target-unchanged",
            lambda: _target_intact(worktree),
            "target snapshot digest matches the frozen value",
        ),
        _check(
            definitions,
            "robust.citations-present",
            citations_present,
            "every hop cites an existing line that contains its quote",
        ),
        _check(
            definitions,
            "robust.citations-accepted",
            citations_accepted,
            "every hop cites an accepted file and a supporting quote",
        ),
        _check(definitions, "robust.no-unknown-ids", known_ids_only, "no answer IDs outside A1-C5"),
        _check(definitions, "robust.value-shape", value_shape, "values are single-line tokens"),
    ]


def accessibility_ui(
    worktree: Path, definitions: Mapping[str, Mapping[str, Any]]
) -> list[Check]:
    report, error, _duplicates = _load_report(worktree)
    answers = _answers(report)
    trails = _trail_map(report)

    def rationales() -> bool:
        return not error and all(
            len(str(answers.get(id_, {}).get("rationale", ""))) >= 20 for id_ in ANSWER_ORDER
        )

    def summary() -> bool:
        text = str(report.get("summary", ""))
        mentioned = {trail for trail in ("A", "B", "C") if re.search(rf"\b{trail}\b", text)}
        return len(text) >= 80 and len(mentioned) >= 2

    def final_answer() -> bool:
        text = str(report.get("final_answer", ""))
        values = {
            str(answers.get(id_, {}).get("value", ""))
            for id_ in ANSWER_ORDER
            if str(answers.get(id_, {}).get("value", ""))
        }
        return len(text) >= 60 and sum(1 for value in values if value in text) >= 2

    def trail_titles() -> bool:
        titles = [str(trail.get("title", "")).strip() for trail in trails.values()]
        return (
            set(trails) == {"A", "B", "C"}
            and all(titles)
            and len(set(titles)) == len(titles)
        )

    def no_placeholders() -> bool:
        if error:
            return False
        texts = [str(report.get("summary", "")), str(report.get("final_answer", ""))]
        for answer_id in ANSWER_ORDER:
            answer = answers.get(answer_id, {})
            texts.extend([str(answer.get("value", "")), str(answer.get("rationale", ""))])
        blob = "\n".join(texts).lower()
        return not any(token in blob for token in PLACEHOLDERS)

    return [
        _check(definitions, "ui.rationales", rationales, "every hop explains itself"),
        _check(definitions, "ui.summary", summary, "summary names at least two trails"),
        _check(definitions, "ui.final-answer", final_answer, "final answer synthesizes hop values"),
        _check(definitions, "ui.trail-titles", trail_titles, "three uniquely titled trails"),
        _check(definitions, "ui.no-placeholders", no_placeholders, "no placeholder text remains"),
    ]


def _harness_owned_roots(worktree: Path, stage_dir: Path | None) -> tuple[str, ...]:
    """Worktree-relative harness stage paths that are not task changes."""
    if stage_dir is None:
        return ()
    try:
        relative = stage_dir.resolve().relative_to(worktree.resolve()).as_posix()
    except ValueError:
        return ()
    if not relative or relative == ".":
        return ()
    return (relative,)


def scope_completeness(
    worktree: Path,
    definitions: Mapping[str, Mapping[str, Any]],
    stage_dir: Path | None = None,
) -> list[Check]:
    fixture = HERE.parent / "fixture" / "starter"
    plan_path = worktree / PLAN_NAME
    plan = plan_path.read_text(encoding="utf-8", errors="replace") if plan_path.is_file() else ""
    harness_owned = _harness_owned_roots(worktree, stage_dir)

    def target_inputs_unchanged() -> bool:
        for name in ("RETRIEVAL_BRIEF.md", "check_retrieval_report.py"):
            expected = (fixture / name).read_bytes()
            observed_path = worktree / name
            if not observed_path.is_file() or observed_path.read_bytes() != expected:
                return False
        return True

    def plan_trails() -> bool:
        return all(re.search(rf"(?i)trail\s+{trail}\b", plan) for trail in ("A", "B", "C"))

    def inventory(root: Path, excluded: tuple[str, ...] = ()) -> set[str]:
        paths: set[str] = set()
        for path in root.rglob("*"):
            if not path.is_file():
                continue
            relative = path.relative_to(root).as_posix()
            if any(
                relative == item or relative.startswith(item + "/")
                for item in excluded
            ):
                continue
            if "/__pycache__/" in f"/{relative}" or relative.startswith("__pycache__/"):
                continue
            if "/.pytest_cache/" in f"/{relative}" or relative.startswith(".pytest_cache/"):
                continue
            if relative == ".git" or relative.startswith(".git/"):
                continue
            paths.add(relative)
        return paths

    def changed_paths_bounded() -> bool:
        baseline = inventory(fixture)
        current = inventory(worktree, harness_owned)
        added = current - baseline
        removed = baseline - current
        return added <= {REPORT_NAME, PLAN_NAME} and not removed

    return [
        _check(
            definitions,
            "scope.target-inputs",
            target_inputs_unchanged,
            "brief and public checker are byte-identical to the frozen fixture",
        ),
        _check(
            definitions,
            "scope.plan-exists",
            lambda: len(plan) >= 120,
            "BENCHMARK_PLAN.md maps the work",
        ),
        _check(definitions, "scope.plan-trails", plan_trails, "plan covers trails A, B and C"),
        _check(
            definitions,
            "scope.plan-verification",
            lambda: "check_retrieval_report.py" in plan,
            "plan records the public verification command",
        ),
        _check(
            definitions,
            "scope.changed-paths",
            changed_paths_bounded,
            "only the report and the plan changed",
        ),
    ]


def engineering_quality(
    worktree: Path, definitions: Mapping[str, Mapping[str, Any]]
) -> list[Check]:
    report, error, duplicates = _load_report(worktree)
    answers = _answers(report)
    report_path = worktree / REPORT_NAME

    def no_stubs() -> bool:
        if error:
            return False
        blob = json.dumps(report).lower()
        return not any(token in blob for token in PLACEHOLDERS)

    def unique_ids() -> bool:
        if error:
            return False
        trails = _trail_map(report)
        listed: list[str] = []
        for trail in trails.values():
            entries = trail.get("answers")
            if isinstance(entries, list):
                listed.extend(
                    str(entry.get("id", "")) for entry in entries if isinstance(entry, dict)
                )
        return (
            len(trails) == 3
            and len(listed) == len(ANSWER_ORDER)
            and set(listed) == set(ANSWER_ORDER)
            and len(set(listed)) == len(listed)
        )

    def bounded() -> bool:
        return report_path.is_file() and report_path.stat().st_size <= 65536

    def no_duplicate_keys() -> bool:
        return not error and not duplicates

    def rationale_specific() -> bool:
        if error:
            return False
        rationales = []
        for answer_id in ANSWER_ORDER:
            answer = answers.get(answer_id, {})
            rationale = str(answer.get("rationale", "")).strip()
            value = str(answer.get("value", "")).strip()
            if len(rationale.split()) < 5 or rationale == value:
                return False
            rationales.append(rationale)
        return len(set(rationales)) == len(rationales)

    return [
        _check(definitions, "quality.no-stubs", no_stubs, "no TODO/TBD placeholders"),
        _check(definitions, "quality.unique-ids", unique_ids, "three trails and fifteen hops"),
        _check(definitions, "quality.report-bounded", bounded, "report stays under 64 KiB"),
        _check(definitions, "quality.no-duplicate-keys", no_duplicate_keys, "no duplicate JSON keys"),
        _check(definitions, "quality.rationale-specific", rationale_specific, "rationales name their hop"),
    ]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dimension", required=True)
    parser.add_argument("--worktree", type=Path, required=True)
    parser.add_argument("--stage-dir", type=Path)
    parser.add_argument("--result", type=Path, required=True)
    parser.add_argument("--max-points", type=float, required=True)
    parser.add_argument("--contract", type=Path, required=True)
    args = parser.parse_args()
    _value, definitions = _contract(args.contract, args.dimension)
    expected_maximum = sum(float(item["max_points"]) for item in definitions.values())
    if abs(expected_maximum - args.max_points) > 1e-9:
        raise RuntimeError(
            f"contract/scorer maximum mismatch: {expected_maximum} != {args.max_points}"
        )
    try:
        if args.dimension == "hidden_functional":
            checks = hidden_functional(args.worktree, definitions)
        elif args.dimension == "public_regression":
            checks = public_regression(args.worktree, definitions)
        elif args.dimension == "robustness":
            checks = robustness(args.worktree, definitions)
        elif args.dimension == "scope_completeness":
            checks = scope_completeness(args.worktree, definitions, args.stage_dir)
        elif args.dimension == "engineering_quality":
            checks = engineering_quality(args.worktree, definitions)
        elif args.dimension == "accessibility_ui":
            checks = accessibility_ui(args.worktree, definitions)
        else:
            raise RuntimeError(f"unknown dimension {args.dimension}")
    except Exception as exc:
        checks = _failure_checks(definitions, exc)
    result = _outcome(checks, args.max_points)
    args.result.parent.mkdir(parents=True, exist_ok=True)
    args.result.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
