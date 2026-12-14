from __future__ import annotations

import hashlib
from pathlib import Path

import agent_workflow_benchmark
from agent_workflow_benchmark.benchmarking.pairing import (
    attempt_state_dir,
    pair_fs_id,
    pair_state_dir,
    pair_state_path,
)
from agent_workflow_benchmark.benchmarking.runner import (
    _attempt_state_dir,
    _pair_state_dir,
)


def test_pair_state_layout_is_shared_by_runner_and_stages():
    pair = {"case_id": "standard", "repetition": 1}
    run_dir = Path("/run")
    plan = {"coordinator": {"run_dir": str(run_dir)}}
    expected = "p-" + hashlib.sha256(b"standard|1").hexdigest()[:8]
    assert pair_fs_id(pair) == expected
    assert pair_state_dir(run_dir, pair) == run_dir / "ps" / expected
    assert pair_state_path(run_dir, pair) == pair_state_dir(run_dir, pair) / "pair.json"
    assert attempt_state_dir(run_dir, pair, 2) == pair_state_dir(run_dir, pair) / "a02"
    assert _pair_state_dir(plan, pair) == pair_state_dir(run_dir, pair)
    assert _attempt_state_dir(plan, pair, {"attempt": 2}) == attempt_state_dir(
        run_dir, pair, 2
    )


def test_no_legacy_pair_state_literal():
    root = Path(agent_workflow_benchmark.__file__).parent / "benchmarking"
    offenders = [
        path.name for path in root.glob("*.py") if '"pair-state"' in path.read_text(encoding="utf-8")
    ]
    assert offenders == []
