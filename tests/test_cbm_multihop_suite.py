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


def _score(suite: Path, worktree: Path, dimension: str, max_points: float) -> dict:
    result = worktree.parent / f"{worktree.name}-{dimension}.json"
    completed = subprocess.run(
        [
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
        ],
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
