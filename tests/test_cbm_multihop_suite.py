from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

from agent_workflow_benchmark.benchmarking.contracts import validate_spec
from agent_workflow_benchmark.benchmarking.planning import materialize_fixture
from agent_workflow_benchmark.benchmarking.service import export_builtin_suite


def _export(tmp_path: Path) -> Path:
    destination = tmp_path / "cbm-multihop-v1"
    export_builtin_suite(destination, benchmark_id="cbm-multihop-v1")
    return destination


def _score(
    suite: Path,
    worktree: Path,
    dimension: str,
    max_points: float,
    stage_dir: Path | None = None,
) -> dict:
    result = worktree.parent / f"{worktree.name}-{dimension}.json"
    argv = [
        sys.executable,
        str(suite / "evaluation" / "evaluate.py"),
        "--dimension",
        dimension,
        "--worktree",
        str(worktree),
        "--result",
        str(result),
        "--max-points",
        str(max_points),
        "--contract",
        str(suite / "scoring-contract.json"),
    ]
    if stage_dir is not None:
        argv.extend(["--stage-dir", str(stage_dir)])
    completed = subprocess.run(
        argv,
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr
    return json.loads(result.read_text(encoding="utf-8"))


def _dimensions(suite: Path) -> list[dict]:
    contract = json.loads((suite / "scoring-contract.json").read_text(encoding="utf-8"))
    return contract["dimensions"]


def test_cbm_multihop_suite_exports_and_is_discriminating(tmp_path: Path) -> None:
    suite = _export(tmp_path)
    spec = validate_spec(suite / "benchmark-spec.json")
    assert spec["benchmark_id"] == "cbm-multihop-v1"

    fixture = tmp_path / "fixture"
    materialize_fixture(suite / "benchmark-spec.json", fixture)

    starter = tmp_path / "starter"
    shutil.copytree(fixture, starter)
    solution = tmp_path / "solution"
    shutil.copytree(fixture, solution)
    shutil.copytree(
        suite / "executors" / "solutions" / "workflow",
        solution,
        dirs_exist_ok=True,
    )

    dimensions = _dimensions(suite)
    for dimension in dimensions:
        scored = _score(
            suite, solution, dimension["id"], float(dimension["max_points"])
        )
        failed = [check["id"] for check in scored["checks"] if not check["passed"]]
        assert scored["state"] == "pass", (dimension["id"], failed)
        assert scored["earned_points"] == dimension["max_points"]

    hidden = next(item for item in dimensions if item["id"] == "hidden_functional")
    starter_hidden = _score(
        suite, starter, "hidden_functional", float(hidden["max_points"])
    )
    assert starter_hidden["earned_points"] < 0.5 * hidden["max_points"]
    assert all(check["id"].startswith("hidden.") for check in starter_hidden["checks"])

    checker = subprocess.run(
        [
            sys.executable,
            str(solution / "check_retrieval_report.py"),
            str(solution / "RETRIEVAL_REPORT.json"),
        ],
        cwd=solution,
        check=False,
        capture_output=True,
        text=True,
    )
    assert checker.returncode == 0, checker.stdout + checker.stderr


def test_cbm_multihop_report_citations_are_honest(tmp_path: Path) -> None:
    suite = _export(tmp_path)
    report = json.loads(
        (suite / "executors" / "solutions" / "workflow" / "RETRIEVAL_REPORT.json").read_text(
            encoding="utf-8"
        )
    )
    answers = [
        answer
        for trail in report["trails"]
        for answer in trail["answers"]
    ]
    assert len(answers) == 15
    assert {answer["id"] for answer in answers} == {
        f"{trail}{hop}" for trail in "ABC" for hop in range(1, 6)
    }
    # Every hop cites a distinct trail file and its quote is at the reported line.
    paths = [answer["path"] for answer in answers]
    assert len(set(paths)) >= 8
    fixture = suite / "fixture" / "starter"
    for answer in answers:
        text = (fixture / answer["path"]).read_text(encoding="utf-8")
        lines = [
            index + 1
            for index, line in enumerate(text.splitlines())
            if answer["quote"] in line
        ]
        assert answer["line"] in lines, answer["id"]


def _scope_check(suite: Path, worktree: Path, stage_dir: Path | None) -> dict:
    scored = _score(
        suite, worktree, "scope_completeness", 10, stage_dir=stage_dir
    )
    return {check["id"]: check for check in scored["checks"]}


def test_cbm_multihop_scope_exempts_only_the_configured_stage_root(
    tmp_path: Path,
) -> None:
    suite = _export(tmp_path)
    fixture = tmp_path / "fixture"
    materialize_fixture(suite / "benchmark-spec.json", fixture)
    worktree = tmp_path / "worktree"
    shutil.copytree(fixture, worktree)
    shutil.copytree(
        suite / "executors" / "solutions" / "workflow",
        worktree,
        dirs_exist_ok=True,
    )

    stage = worktree / ".awb"
    (stage / "ph" / "p-00000000").mkdir(parents=True)
    (stage / "input.json").write_text("{}", encoding="utf-8")
    (stage / "ph" / "p-00000000" / "arm.json").write_text("{}", encoding="utf-8")

    # Mix git states: .awb/ is ignored, input.json is untracked, arm.json is
    # staged. The guardrail must not depend on which state the files are in.
    subprocess.run(["git", "init", "-q", str(worktree)], check=True)
    subprocess.run(
        ["git", "-C", str(worktree), "config", "user.name", "Benchmark"],
        check=True,
    )
    subprocess.run(
        [
            "git", "-C", str(worktree), "config", "user.email",
            "benchmark@example.invalid",
        ],
        check=True,
    )
    (worktree / ".git" / "info" / "exclude").write_text(
        ".awb/\n", encoding="utf-8"
    )
    subprocess.run(
        ["git", "-C", str(worktree), "add", "-f", ".awb/ph/p-00000000/arm.json"],
        check=True,
    )

    # The configured harness staging root is not a task change, whatever its
    # files' git states.
    checks = _scope_check(suite, worktree, stage)
    assert checks["scope.changed-paths"]["passed"], checks["scope.changed-paths"]

    # It is exempt because it was configured, not because it is a dot-directory.
    checks = _scope_check(suite, worktree, None)
    assert not checks["scope.changed-paths"]["passed"]

    (worktree / ".cache").mkdir()
    (worktree / ".cache" / "scratch.txt").write_text("scratch\n", encoding="utf-8")
    checks = _scope_check(suite, worktree, stage)
    assert not checks["scope.changed-paths"]["passed"]

    # A genuine write outside the declared writable scope still fails.
    shutil.rmtree(worktree / ".cache")
    (worktree / "rogue.txt").write_text("rogue\n", encoding="utf-8")
    checks = _scope_check(suite, worktree, stage)
    assert not checks["scope.changed-paths"]["passed"]
