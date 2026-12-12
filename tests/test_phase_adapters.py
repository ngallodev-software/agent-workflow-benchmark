from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path

import pytest

from agent_workflow_benchmark.benchmarking.phase_adapters import (
    AgentWorkflowPhaseAdapter,
    NativePhaseAdapter,
    PhaseContext,
    PreparedPhase,
    _phase_event_drafts,
    phase_adapter_for,
)
from agent_workflow.errors import WorkflowError


def context(tmp_path: Path) -> PhaseContext:
    return PhaseContext(
        plan={"treatments": {"control_raw": {"runner_kind": "direct-executor"}}},
        pair={"pair_id": "case-1-r01"},
        attempt={"attempt": 1},
        arm={"arm": "control_raw", "worktree": str(tmp_path), "stage_dir": str(tmp_path / "stage")},
        phase={"id": "implement"},
        barrier=threading.Barrier(1),
        release={"monotonic": 0.0},
    )


def prepared(tmp_path: Path) -> PreparedPhase:
    return PreparedPhase(
        adapter="native",
        runner_kind="direct-executor",
        phase_id="implement",
        arm="control_raw",
        attempt=1,
        invocation=lambda: {},
    )


def test_adapter_registry_selects_runner_kind():
    assert isinstance(phase_adapter_for("direct-executor"), NativePhaseAdapter)
    assert isinstance(phase_adapter_for("agent-workflow"), AgentWorkflowPhaseAdapter)
    with pytest.raises(WorkflowError):
        phase_adapter_for("mystery")


def test_native_prepare_carries_phase_identity(tmp_path):
    value = NativePhaseAdapter().prepare(context(tmp_path))
    assert value.adapter == "native"
    assert value.runner_kind == "direct-executor"
    assert value.phase_id == "implement"
    assert value.arm == "control_raw"
    assert value.attempt == 1


def test_agent_workflow_prepare_requires_settings_only_when_executed(tmp_path):
    value = AgentWorkflowPhaseAdapter().prepare(context(tmp_path))
    with pytest.raises(WorkflowError):
        value.execute()


def test_phase_event_drafts_map_observed_evidence(tmp_path):
    stdout = tmp_path / "stdout.log"
    stdout.write_text(
        json.dumps(
            {"type": "item.completed", "item": {"id": "i1", "type": "command_execution"}}
        )
        + "\n",
        encoding="utf-8",
    )
    phase_json = tmp_path / "phase.json"
    phase_json.write_text("{}", encoding="utf-8")
    record = {
        "state": "completed",
        "started_at": "2026-12-12T00:00:00Z",
        "completed_at": "2026-12-12T00:00:02Z",
        "usage": {"input_tokens": 10, "output_tokens": 2},
        "stdout": str(stdout),
        "phase_json": str(phase_json),
    }
    drafts = _phase_event_drafts(prepared(tmp_path), record)
    assert [draft.kind for draft in drafts] == ["model_call", "tool_call", "artifact"]
    assert drafts[0].stage == "implement"
    assert drafts[0].usage == {"input_tokens": 10, "output_tokens": 2}
    assert drafts[1].tool_name == "command_execution"
    digest = hashlib.sha256(b"{}").hexdigest()
    assert drafts[2].artifact_refs == (f"{phase_json.as_posix()}#sha256={digest}",)


class _FakePaths:
    def __init__(self, root: Path):
        self.output_log = root / "worker-output.log"
        self.executor_stderr = root / "worker-stderr.log"


class _FakeRuntime:
    def __init__(self, run_root: Path, status: str = "completed"):
        self.run_root = run_root
        self.status = status
        self.delegated: list[dict] = []
        self.terminated = False

    def delegate(self, settings, **kwargs):
        self.delegated.append(kwargs)
        return {"state": "running"}

    def observe(self, settings, agent_run_id):
        return {"status": self.status}

    def terminate(self, settings, agent_run_id, grace_seconds):
        self.terminated = True
        self.status = "terminated"

    def run_dir(self, settings, agent_run_id):
        return self.run_root

    def paths(self, run_root):
        return _FakePaths(run_root)

    def terminal_statuses(self):
        return frozenset({"completed", "failed", "terminated"})


def test_agent_workflow_execution_uses_the_runtime_contract(tmp_path):
    import time

    from agent_workflow_benchmark.benchmarking.phase_adapters import (
        _run_agent_workflow_phase_arm,
    )

    run_dir = tmp_path / "run"
    run_dir.mkdir()
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    stage = tmp_path / "stage"
    stage.mkdir()
    prompt = stage / "prompt.md"
    prompt.write_text("do it", encoding="utf-8")
    aw_root = tmp_path / "aw-run"
    aw_root.mkdir()
    (aw_root / "worker-output.log").write_text("output", encoding="utf-8")
    runtime = _FakeRuntime(aw_root)
    plan = {
        "run_id": "run-1",
        "coordinator": {"run_dir": str(run_dir)},
        "executor": {
            "executor": "codex",
            "model": "gpt-x",
            "effort": None,
            "billing": {"mode": "synthetic"},
            "pricing": None,
            "currency": "USD",
            "price_catalog_id": None,
        },
        "treatments": {"control_raw": {"runner_kind": "agent-workflow", "agent_class": None}},
    }
    pair = {"pair_id": "case-1-r01", "base_revision": "a" * 40}
    attempt = {"attempt": 1, "attempt_id": "case-1-r01-a01"}
    arm = {
        "arm": "control_raw",
        "slot": "A",
        "worktree": str(worktree),
        "stage_dir": str(stage),
        "prompts": [{"phase_id": "implement", "path": str(prompt)}],
    }
    phase = {"id": "implement", "timeout_seconds": 30}
    record = _run_agent_workflow_phase_arm(
        object(),
        plan,
        pair,
        attempt,
        arm,
        phase,
        threading.Barrier(1),
        {"monotonic": time.monotonic()},
        runtime=runtime,
    )
    assert record["state"] == "completed"
    assert len(runtime.delegated) == 1
    assert runtime.delegated[0]["worker_mode"] == "headless"
    assert Path(record["phase_json"]).is_file()
    assert (stage / "ph" / "p2" / "agent-workflow-run.json").is_file()
