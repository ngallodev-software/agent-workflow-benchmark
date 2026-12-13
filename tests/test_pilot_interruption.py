from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from agent_workflow_benchmark.benchmarking.pilot import (
    pair_record_count,
    phase_record_count,
    run_with_interruption,
)


def write_plan(tmp_path: Path) -> Path:
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    plan = {
        "run_id": "run-1",
        "coordinator": {"run_dir": str(run_dir)},
        "pairs": [
            {
                "pair_id": "p1",
                "attempts": [
                    {
                        "attempt": 1,
                        "arms": {"control_raw": {"stage_dir": str(tmp_path / "stage")}},
                    }
                ],
            }
        ],
    }
    path = run_dir / "run-plan.json"
    path.write_text(json.dumps(plan), encoding="utf-8")
    return path


def phase_path(tmp_path: Path) -> Path:
    return tmp_path / "stage" / "ph" / "p2" / "phase.json"


def test_counts():
    assert phase_record_count({}) == 0
    assert pair_record_count(Path("/nonexistent")) == 0


def test_interrupts_then_resumes_without_duplicate_pairs(tmp_path):
    plan_path = write_plan(tmp_path)
    run_dir = tmp_path / "run"
    marker = run_dir / "child-started"

    def runner(plan, settings):
        if not marker.exists():
            path = phase_path(tmp_path)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("{}", encoding="utf-8")
            marker.write_text("1", encoding="utf-8")
            time.sleep(10)
            return {"state": "uninterrupted"}
        (run_dir / "ps" / "p-1").mkdir(parents=True, exist_ok=True)
        (run_dir / "ps" / "p-1" / "pair.json").write_text("{}", encoding="utf-8")
        return {"state": "executed"}

    receipt = run_with_interruption(
        plan_path, runner=runner, poll_seconds=0.01, timeout_seconds=10
    )
    assert receipt["interrupted"] is True
    assert receipt["phase_records_at_interrupt"] == 1
    assert receipt["child_exitcode"] == -9
    assert receipt["resume_state"] == "executed"
    assert receipt["recovery_success"] is True
    assert receipt["duplicate_pair_records"] == 0
    assert receipt["state_integrity"] is True


def test_times_out_without_durable_evidence(tmp_path):
    plan_path = write_plan(tmp_path)

    def runner(plan, settings):
        time.sleep(10)
        return {"state": "uninterrupted"}

    with pytest.raises(TimeoutError):
        run_with_interruption(
            plan_path, runner=runner, poll_seconds=0.01, timeout_seconds=0.2
        )


def test_completed_child_does_not_resume(tmp_path):
    plan_path = write_plan(tmp_path)
    calls = tmp_path / "calls"

    def runner(plan, settings):
        with calls.open("a") as handle:
            handle.write("x")
        return {"state": "executed"}

    receipt = run_with_interruption(
        plan_path, runner=runner, poll_seconds=0.01, timeout_seconds=10
    )
    assert receipt["interrupted"] is False
    assert receipt["resume_state"] == "executed"
    assert receipt["recovery_success"] is None
    assert receipt["state_integrity"] is True
    assert calls.read_text() == "x"
