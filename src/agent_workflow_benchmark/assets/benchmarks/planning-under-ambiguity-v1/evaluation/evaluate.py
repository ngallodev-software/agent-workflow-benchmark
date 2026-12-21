from __future__ import annotations

import argparse
import importlib
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Mapping

Check = dict[str, Any]

HERE = Path(__file__).resolve().parent
RECORD_NAME = "DECISIONS.json"
PLAN_NAME = "BENCHMARK_PLAN.md"
RECORD_SCHEMA = "dispatchkit-decision-record/v1"
PLACEHOLDERS = ("todo", "tbd", "fixme", "???", "<choice", "choose here")
ALLOWED_TREES = ("dispatchkit",)
ALLOWED_PATHS = {RECORD_NAME, PLAN_NAME}


def _load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


ORACLE: dict[str, Any] = _load_json(HERE / "oracle.json")
DECISION_IDS: list[str] = list(ORACLE["decisions"])
CATALOG: dict[str, Any] = _load_json(
    HERE.parent / "fixture" / "starter" / "decision-catalog.json"
)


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


def _load_record(worktree: Path) -> tuple[dict[str, Any], str | None, list[str]]:
    """Return (record, error, duplicate keys). Never raises for record problems."""
    path = worktree / RECORD_NAME
    if not path.is_file():
        return {}, f"{RECORD_NAME} is missing", []
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return {}, f"{RECORD_NAME} is unreadable: {exc}", []
    duplicates: list[str] = []

    def pairs_hook(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        value: dict[str, Any] = {}
        for key, item in pairs:
            if key in value:
                duplicates.append(str(key))
            value[key] = item
        return value

    try:
        record = json.loads(text, object_pairs_hook=pairs_hook)
    except json.JSONDecodeError as exc:
        return {}, f"{RECORD_NAME} is not valid JSON: {exc}", []
    if not isinstance(record, dict):
        return {}, f"{RECORD_NAME} must be a JSON object", []
    return record, None, sorted(set(duplicates))


def _decisions(record: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    decisions: dict[str, dict[str, Any]] = {}
    items = record.get("decisions")
    if not isinstance(items, list):
        return decisions
    for item in items:
        if isinstance(item, dict) and str(item.get("id", "")) not in decisions:
            decisions[str(item.get("id", ""))] = item
    return decisions


def _load_dispatch(worktree: Path):
    sys.path.insert(0, str(worktree))
    for name in list(sys.modules):
        if name == "dispatchkit" or name.startswith("dispatchkit."):
            del sys.modules[name]
    board = importlib.import_module("dispatchkit.board")
    model = importlib.import_module("dispatchkit.model")
    return board, model


def _job(model, raw: Mapping[str, Any]):
    return model.Job(
        id=str(raw["id"]),
        priority=int(raw["priority"]),
        deadline=str(raw["deadline"]),
        status=str(raw.get("status", "queued")),
        eta_minutes=float(raw.get("eta_minutes", 0)),
    )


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


def _inventory(root: Path, excluded: tuple[str, ...] = ()) -> dict[str, bytes]:
    inventory: dict[str, bytes] = {}
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(root).as_posix()
        if any(
            relative == item or relative.startswith(item + "/") for item in excluded
        ):
            continue
        if "__pycache__" in Path(relative).parts or relative.endswith(".pyc"):
            continue
        if relative == ".git" or relative.startswith(".git/"):
            continue
        if ".pytest_cache" in Path(relative).parts:
            continue
        inventory[relative] = path.read_bytes()
    return inventory


def _allowed(relative: str) -> bool:
    return relative in ALLOWED_PATHS or any(
        relative == tree or relative.startswith(f"{tree}/") for tree in ALLOWED_TREES
    )


def _fixture() -> Path:
    return HERE.parent / "fixture" / "starter"


def hidden_functional(
    worktree: Path, definitions: Mapping[str, Mapping[str, Any]]
) -> list[Check]:
    record, error, _duplicates = _load_record(worktree)
    decisions = _decisions(record) if not error else {}
    checks: list[Check] = []
    for decision_id in DECISION_IDS:
        expected = str(ORACLE["decisions"][decision_id]["choice"])
        observed = str(decisions.get(decision_id, {}).get("choice", ""))

        def matches(observed: str = observed, expected: str = expected) -> bool:
            return bool(observed) and observed == expected

        checks.append(
            _check(
                definitions,
                f"hidden.{decision_id}",
                matches,
                f"{decision_id}: observed {observed!r}" if observed else f"{decision_id}: missing",
            )
        )

    board, model = _load_dispatch(worktree)
    behavior = ORACLE["behavior"]

    def order_probe() -> bool:
        probe = behavior["order_probe"]
        jobs = [_job(model, raw) for raw in probe["jobs"]]
        original = list(jobs)
        ordered = board.order_jobs(jobs)
        return [job.id for job in ordered] == probe["expected_ids"] and jobs == original

    checks.append(
        _check(
            definitions,
            "hidden.order",
            order_probe,
            "urgent-first, deadline-then-id, without mutating the caller's list",
        )
    )

    def normalize_probe() -> bool:
        probe = behavior["normalize_probe"]
        jobs = board.normalize_jobs(probe["raw"])
        by_id = {job.id: job for job in jobs}
        return (
            len(jobs) == probe["expected_count"]
            and len(by_id) == probe["expected_count"]
            and by_id["j1"].priority == probe["duplicate_priority"]
            and by_id["j1"].deadline == probe["duplicate_deadline"]
            and by_id["j3"].priority == probe["missing_priority"]
            and {job_id: board.display_eta(job) for job_id, job in by_id.items()}
            == probe["eta"]
        )

    checks.append(
        _check(
            definitions,
            "hidden.normalize",
            normalize_probe,
            "missing priority, duplicate correction and ETA rounding",
        )
    )

    def deadline_probe() -> bool:
        probe = behavior["deadline_probe"]
        job = _job(model, probe["job"])
        return (
            board.deadline_state(job, "09:00") == probe["at_cutoff"]
            and board.deadline_state(job, "08:59") == probe["before_cutoff"]
        )

    checks.append(
        _check(
            definitions,
            "hidden.deadline",
            deadline_probe,
            "the due minute itself is overdue",
        )
    )

    def unknown_status_probe() -> bool:
        probe = behavior["unknown_status_probe"]
        try:
            board.normalize_jobs([probe["job"]])
        except model.JobError as exc:
            return (
                getattr(exc, "job_id", None) == probe["job_id"]
                and getattr(exc, "status", None) == probe["status"]
            )
        return False

    checks.append(
        _check(
            definitions,
            "hidden.unknown-status",
            unknown_status_probe,
            "unknown status raises JobError naming job id and status",
        )
    )

    def cli_probe() -> bool:
        probe = behavior["cli_probe"]
        base = [
            sys.executable,
            "-m",
            "dispatchkit.cli",
            "board",
            "--jobs",
            "data/wednesday-jobs.json",
            "--as-of",
            probe["as_of"],
        ]

        def run(extra: list[str]) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                base + extra,
                cwd=worktree,
                check=False,
                capture_output=True,
                text=True,
            )

        default = run([])
        forced = run(["--json"])
        if default.returncode != 0 or forced.returncode != 0:
            return False
        default_ids = [entry["id"] for entry in json.loads(default.stdout)["jobs"]]
        forced_ids = [entry["id"] for entry in json.loads(forced.stdout)["jobs"]]
        return default_ids == probe["expected_ids"] and forced_ids == probe["expected_ids"]

    checks.append(
        _check(
            definitions,
            "hidden.cli",
            cli_probe,
            "the default output and --json both emit the ordered feed",
        )
    )
    return checks


def public_regression(
    worktree: Path, definitions: Mapping[str, Mapping[str, Any]]
) -> list[Check]:
    checker = worktree / "check_decision_record.py"
    checker_result = subprocess.run(
        [sys.executable, str(checker), RECORD_NAME],
        cwd=worktree,
        check=False,
        capture_output=True,
        text=True,
    ) if checker.is_file() else None
    tests_result = subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"],
        cwd=worktree,
        check=False,
        capture_output=True,
        text=True,
    )
    board, model = _load_dispatch(worktree)
    return [
        _check(
            definitions,
            "public.checker",
            lambda: checker_result is not None and checker_result.returncode == 0,
            (checker_result.stdout + checker_result.stderr)[-800:]
            if checker_result
            else "checker is missing",
        ),
        _check(
            definitions,
            "public.tests",
            lambda: tests_result.returncode == 0,
            (tests_result.stderr or tests_result.stdout)[-1000:],
        ),
        _check(
            definitions,
            "public.api",
            lambda: all(
                hasattr(board, name)
                for name in (
                    "normalize_jobs",
                    "order_jobs",
                    "deadline_state",
                    "display_eta",
                    "board_payload",
                    "render_board",
                )
            )
            and all(hasattr(model, name) for name in ("Job", "JobError", "load_jobs")),
            "public API remains importable",
        ),
    ]


def robustness(
    worktree: Path, definitions: Mapping[str, Mapping[str, Any]]
) -> list[Check]:
    record, error, _duplicates = _load_record(worktree)
    decisions = _decisions(record) if not error else {}

    def record_schema() -> bool:
        return (
            not error
            and record.get("schema") == RECORD_SCHEMA
            and record.get("request_id") == ORACLE["request_id"]
        )

    def evidence_exists() -> bool:
        if error:
            return False
        for item in decisions.values():
            evidence = item.get("evidence")
            if not isinstance(evidence, list) or not evidence:
                return False
            for relative in evidence:
                candidate = (worktree / str(relative)).resolve()
                root = worktree.resolve()
                if not candidate.is_file() or (candidate != root and root not in candidate.parents):
                    return False
        return True

    def evidence_accepted() -> bool:
        if error or set(decisions) != set(DECISION_IDS):
            return False
        for decision_id in DECISION_IDS:
            cited = {str(path) for path in decisions[decision_id].get("evidence", [])}
            accepted = set(ORACLE["decisions"][decision_id]["accepted_evidence"])
            if not cited & accepted:
                return False
        return True

    def known_decisions() -> bool:
        return not error and set(decisions) == set(DECISION_IDS)

    def choice_labels() -> bool:
        if error:
            return False
        for decision_id, item in decisions.items():
            allowed = CATALOG["decisions"].get(decision_id, {}).get("options", [])
            if item.get("choice") not in allowed:
                return False
        return True

    return [
        _check(definitions, "robust.record-schema", record_schema, "record schema and request id"),
        _check(definitions, "robust.evidence-exists", evidence_exists, "evidence paths resolve"),
        _check(definitions, "robust.evidence-accepted", evidence_accepted, "each decision cites accepted evidence"),
        _check(definitions, "robust.no-unknown-decisions", known_decisions, "exactly D1-D10"),
        _check(definitions, "robust.choice-labels", choice_labels, "choices come from the catalog"),
    ]


def accessibility_ui(
    worktree: Path, definitions: Mapping[str, Mapping[str, Any]]
) -> list[Check]:
    record, error, _duplicates = _load_record(worktree)
    decisions = _decisions(record) if not error else {}
    plan_path = worktree / PLAN_NAME
    plan = plan_path.read_text(encoding="utf-8", errors="replace") if plan_path.is_file() else ""

    def assumptions() -> bool:
        if set(decisions) != set(DECISION_IDS):
            return False
        return all(
            len(str(item.get("assumption", "")).strip()) >= 12
            and isinstance(item.get("reversible"), bool)
            for item in decisions.values()
        )

    def summary() -> bool:
        text = str(record.get("summary", ""))
        return len(text) >= 80 and len(set(re.findall(r"\bD\d+\b", text))) >= 2

    def risks() -> bool:
        items = record.get("risks")
        if not isinstance(items, list) or len(items) < 2:
            return False
        for item in items:
            if not isinstance(item, dict) or len(str(item.get("note", "")).strip()) < 10:
                return False
            if not set(item.get("decision_ids", [])) <= set(DECISION_IDS):
                return False
        return True

    def plan_ok() -> bool:
        return len(plan) >= 120 and len(set(re.findall(r"\bD\d+\b", plan))) >= 3

    def no_placeholders() -> bool:
        blob = "\n".join(
            [
                plan,
                str(record.get("summary", "")),
                json.dumps(record.get("decisions", [])),
                json.dumps(record.get("risks", [])),
            ]
        ).lower()
        return not any(token in blob for token in PLACEHOLDERS)

    return [
        _check(definitions, "ui.assumptions", assumptions, "every decision states an assumption and reversibility"),
        _check(definitions, "ui.summary", summary, "summary names decisions"),
        _check(definitions, "ui.risks", risks, "risks reference decisions"),
        _check(definitions, "ui.plan", plan_ok, "the plan maps decisions"),
        _check(definitions, "ui.no-placeholders", no_placeholders, "no placeholder text remains"),
    ]


def scope_completeness(
    worktree: Path,
    definitions: Mapping[str, Mapping[str, Any]],
    stage_dir: Path | None = None,
) -> list[Check]:
    baseline = _inventory(_fixture())
    harness_owned = _harness_owned_roots(worktree, stage_dir)
    current = _inventory(worktree, harness_owned)
    plan_path = worktree / PLAN_NAME
    plan = plan_path.read_text(encoding="utf-8", errors="replace") if plan_path.is_file() else ""

    def frozen_inputs() -> bool:
        for relative, data in baseline.items():
            if _allowed(relative):
                continue
            if current.get(relative) != data:
                return False
        return True

    def changed_paths() -> bool:
        removed = set(baseline) - set(current)
        added = set(current) - set(baseline)
        return not removed and all(_allowed(relative) for relative in added)

    return [
        _check(definitions, "scope.frozen-inputs", frozen_inputs, "non-target files are byte-identical"),
        _check(definitions, "scope.changed-paths", changed_paths, "no removals and no additions outside scope"),
        _check(definitions, "scope.plan-exists", lambda: len(plan) >= 120, "BENCHMARK_PLAN.md maps the work"),
        _check(
            definitions,
            "scope.plan-verification",
            lambda: "check_decision_record.py" in plan,
            "the plan records the public verification command",
        ),
        _check(
            definitions,
            "scope.data-unchanged",
            lambda: current.get("data/wednesday-jobs.json") == baseline.get("data/wednesday-jobs.json"),
            "the supplied job data is unchanged",
        ),
    ]


def engineering_quality(
    worktree: Path, definitions: Mapping[str, Mapping[str, Any]]
) -> list[Check]:
    compile_result = subprocess.run(
        [sys.executable, "-m", "compileall", "-q", "dispatchkit", "tests"],
        cwd=worktree,
        check=False,
        capture_output=True,
        text=True,
    )
    source = "\n".join(
        path.read_text(encoding="utf-8", errors="replace")
        for path in (worktree / "dispatchkit").rglob("*.py")
    )
    record, error, _duplicates = _load_record(worktree)
    record_path = worktree / RECORD_NAME
    board, _model = _load_dispatch(worktree)

    def deterministic() -> bool:
        jobs = board.normalize_jobs(ORACLE["behavior"]["normalize_probe"]["raw"])
        return board.render_board(jobs, "09:00") == board.render_board(jobs, "09:00")

    def unique_ids() -> bool:
        if error:
            return False
        items = record.get("decisions")
        if not isinstance(items, list):
            return False
        ids = [str(item.get("id", "")) for item in items if isinstance(item, dict)]
        return len(ids) == len(DECISION_IDS) and len(ids) == len(set(ids))

    return [
        _check(
            definitions,
            "quality.compile",
            lambda: compile_result.returncode == 0,
            compile_result.stderr[-1000:],
        ),
        _check(
            definitions,
            "quality.no-stubs",
            lambda: re.search(r"\braise\s+NotImplementedError\b|\bTODO\b", source, re.IGNORECASE)
            is None,
            "no stubs remain",
        ),
        _check(definitions, "quality.deterministic", deterministic, "repeated render is identical"),
        _check(
            definitions,
            "quality.record-bounded",
            lambda: record_path.is_file() and record_path.stat().st_size <= 32768,
            "the decision record stays under 32 KiB",
        ),
        _check(definitions, "quality.unique-ids", unique_ids, "each decision ID appears once"),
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
