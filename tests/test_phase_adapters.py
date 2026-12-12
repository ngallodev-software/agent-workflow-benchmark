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
