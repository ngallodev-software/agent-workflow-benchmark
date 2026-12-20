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
    destination = tmp_path / "security-boundary-v1"
    export_builtin_suite(destination, benchmark_id="security-boundary-v1")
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


def test_security_boundary_suite_exports_and_is_discriminating(tmp_path: Path) -> None:
    suite = _export(tmp_path)
    spec = validate_spec(suite / "benchmark-spec.json")
    assert spec["benchmark_id"] == "security-boundary-v1"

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
    failed = {check["id"] for check in starter_hidden["checks"] if not check["passed"]}
    assert {
        "hidden.reject-parent",
        "hidden.reject-absolute",
        "hidden.reject-symlink-parent",
        "hidden.reject-symlink-destination",
        "hidden.atomic-preflight",
    } <= failed
