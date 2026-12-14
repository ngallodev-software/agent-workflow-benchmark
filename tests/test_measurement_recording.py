from __future__ import annotations

import hashlib
import json
import threading

import pytest

import agent_workflow_benchmark.measurement.recording as measurement_recording
from agent_workflow_benchmark.measurement import UNAVAILABLE
from agent_workflow_benchmark.measurement.events import validate_event_tree
from agent_workflow_benchmark.measurement.experiment import MeasurementContractError
from agent_workflow_benchmark.measurement.recording import (
    EventRecorder,
    collect_reproducibility,
    ensure_reproducibility,
    experiment_id_for_plan,
    observed_tool_items,
    read_measurement_events,
)


def plan(**overrides) -> dict:
    value = {
        "run_id": "benchmark-run-1",
        "benchmark_id": "priority-picker",
        "benchmark_version": "3",
        "source": {
            "repository": "/repo",
            "base_ref": "master",
            "base_revision": "abc123",
        },
        "identities": {
            "spec_sha256": "spec",
            "fixture_sha256": "fixture",
            "task_prompt_sha256": "task",
            "environment_sha256": "environment",
            "tool_policy_sha256": "tool",
            "resource_policy_sha256": "resource",
        },
        "environment": {
            "platform": "Linux-6.0",
            "python": "3.12.0",
            "git": "git version 2.43.0",
            "sha256": "env-sha",
            "toolchain": {
                "agent-workflow": {
                    "version": "0.13.0",
                    "source_revision": "aw123",
                    "source_dirty": False,
                },
                "agent-workflow-benchmark": {
                    "version": "0.6.9",
                    "source_revision": "bm456",
                    "source_dirty": False,
                },
            },
        },
        "executor": {
            "provider": "openai",
            "executor": "codex",
            "executor_version": "1.2.3",
            "model": "gpt-x",
            "effort": "high",
            "authentication": {"mode": "subscription"},
            "billing": {"mode": "subscription"},
        },
        "phases": [{"id": "implement", "prompt_sha256": "phase", "timeout_seconds": 600}],
        "treatments": {
            "control_raw": {"runner_kind": "direct-executor"},
            "workflow_full": {"runner_kind": "agent-workflow"},
        },
        "policies": {"infrastructure_retries": 1, "human_assistance": "unassisted"},
        "codebase_memory_mode": "none",
        "pairs": [
            {
                "pair_id": "case-1-r01",
                "case_id": "case-1",
                "repetition": 1,
                "slot_order": ["control_raw", "workflow_full"],
                "arms": {
                    "control_raw": {
                        "prompts": [
                            {"phase_id": "implement", "effective_prompt_sha256": "control-prompt"}
                        ]
                    },
                    "workflow_full": {
                        "prompts": [
                            {"phase_id": "implement", "effective_prompt_sha256": "workflow-prompt"}
                        ]
                    },
                },
                "attempts": [
                    {
                        "attempt": 1,
                        "attempt_id": "case-1-r01-a01",
                        "pair_nonce": "secret-nonce-1",
                        "slot_order": ["control_raw", "workflow_full"],
                    }
                ],
            }
        ],
    }
    value.update(overrides)
    return value


def test_experiment_id_ignores_run_specific_data():
    first = plan()
    second = plan(run_id="benchmark-run-2")
    second["source"] = {**second["source"], "repository": "/other"}
    second["pairs"] = []
    second["created_at"] = "2026-12-13T00:00:00Z"
    assert experiment_id_for_plan(first) == experiment_id_for_plan(second)


def test_experiment_id_changes_with_configuration():
    changed = plan()
    changed["executor"] = {**changed["executor"], "model": "gpt-y"}
    assert experiment_id_for_plan(plan()) != experiment_id_for_plan(changed)


def test_collect_reproducibility_records_required_metadata():
    value = collect_reproducibility(plan(), plan_sha256="plan-sha")
    assert value["schema"] == "agent-workflow-benchmark/reproducibility/v1"
    assert value["plan_sha256"] == "plan-sha"
    assert value["experiment_id"] == experiment_id_for_plan(plan())
    assert value["source_commits"]["subject"]["base_revision"] == "abc123"
    assert value["source_commits"]["agent-workflow"] == "aw123"
    assert value["source_commits"]["agent-workflow-benchmark"] == "bm456"
    assert value["tool_versions"]["python"] == "3.12.0"
    assert value["tool_versions"]["agent-workflow"] == "0.13.0"
    assert value["model_provider"]["model"] == "gpt-x"
    assert value["model_provider"]["provider"] == "openai"
    expected_nonce = hashlib.sha256(b"secret-nonce-1").hexdigest()
    assert value["seeds"] == [
        {"pair_id": "case-1-r01", "attempt": 1, "pair_nonce_sha256": expected_nonce}
    ]
    assert value["execution_order"][0]["attempts"][0]["slot_order"] == [
        "control_raw",
        "workflow_full",
    ]
    assert len(value["prompts_digest"]) == 64


def test_reproducibility_does_not_store_raw_nonce():
    value = collect_reproducibility(plan())
    assert "secret-nonce-1" not in json.dumps(value)


def test_collect_reproducibility_records_executed_sources(monkeypatch):
    executed = {
        "agent-workflow": {
            "module": "agent_workflow",
            "path": "/executed/agent_workflow",
            "revision": "executed-aw",
            "dirty": True,
            "content_sha256": "a" * 64,
            "provenance": "imported-module",
        },
        "agent-workflow-benchmark": {
            "module": "agent_workflow_benchmark",
            "path": "/executed/agent_workflow_benchmark",
            "revision": "executed-bm",
            "dirty": False,
            "content_sha256": "b" * 64,
            "provenance": "imported-module",
        },
        "typesafe-sdk": {
            "module": "typesafe_sdk",
            "path": "/executed/typesafe_sdk",
            "revision": None,
            "dirty": None,
            "content_sha256": "c" * 64,
            "provenance": "imported-module",
        },
    }
    monkeypatch.setattr(measurement_recording, "executed_sources", lambda: executed)

    value = collect_reproducibility(plan())

    assert value["executed_sources"] == executed
    assert value["source_commits"]["agent-workflow"] == "aw123"
    assert value["source_commits"]["agent-workflow:executed"] == "executed-aw"
    assert value["source_commits"]["agent-workflow-benchmark:executed"] == "executed-bm"
    assert "typesafe-sdk:executed" not in value["source_commits"]


def test_collect_reproducibility_records_executor_version_provenance(monkeypatch):
    monkeypatch.setattr(measurement_recording, "executed_sources", lambda: {})
    value = plan()
    value["executor"] = {
        **value["executor"],
        "executor_version": "codex-cli 9.9.9",
        "executor_version_configured": "runtime-detected",
        "executor_version_source": "cli",
    }

    record = collect_reproducibility(value)

    assert record["model_provider"]["executor_version"] == "codex-cli 9.9.9"
    assert record["model_provider"]["executor_version_configured"] == "runtime-detected"
    assert record["model_provider"]["executor_version_source"] == "cli"


def test_ensure_reproducibility_is_write_once_and_rejects_plan_change(tmp_path):
    run_dir = tmp_path / "run"
    first = ensure_reproducibility(run_dir, plan(), plan_sha256="a")
    second = ensure_reproducibility(run_dir, plan(), plan_sha256="a")
    assert first == second
    with pytest.raises(MeasurementContractError):
        ensure_reproducibility(run_dir, plan(), plan_sha256="b")


def test_recorder_writes_valid_tree_with_parent_links(tmp_path):
    recorder = EventRecorder(tmp_path, experiment_id="xp-1", run_id="run-1")
    run_span = recorder.span("run")
    task_span = recorder.span("task", parent=run_span, task_id="task-1")
    call_span = recorder.span(
        "model_call", parent=task_span, agent_id="control_raw", attempt=1
    )
    recorder.record(
        call_span,
        started_at="2026-12-12T00:00:00Z",
        ended_at="2026-12-12T00:00:02Z",
        usage={
            "input_tokens": 10,
            "output_tokens": 2,
            "provider_billed_cost": 0.5,
            "currency": "USD",
        },
    )
    recorder.record(task_span, started_at="2026-12-12T00:00:00Z", ended_at="2026-12-12T00:00:03Z")
    recorder.record(run_span, started_at="2026-12-12T00:00:00Z", ended_at="2026-12-12T00:00:04Z")
    assert recorder.validate_session() == read_measurement_events(tmp_path)
    events = read_measurement_events(tmp_path)
    assert [event["kind"] for event in events] == ["model_call", "task", "run"]
    call = events[0]
    assert call["parent_event_id"] == task_span.event_id
    assert call["input_tokens"] == 10
    assert call["output_tokens"] == 2
    assert call["cached_input_tokens"] == UNAVAILABLE
    assert call["reasoning_tokens"] == UNAVAILABLE
    assert call["cost_billed"] == 0.5
    assert call["cost_estimated"] == UNAVAILABLE
    assert call["currency"] == "USD"
    assert events[1]["parent_event_id"] == run_span.event_id


def test_recorder_preserves_measured_zero(tmp_path):
    recorder = EventRecorder(tmp_path, experiment_id="xp-1", run_id="run-1")
    span = recorder.span("model_call")
    event = recorder.record(span, usage={"input_tokens": 0, "output_tokens": 0})
    assert event["input_tokens"] == 0
    assert event["output_tokens"] == 0
    assert event["reasoning_tokens"] == UNAVAILABLE


def test_recorder_reports_its_own_overhead(tmp_path):
    recorder = EventRecorder(tmp_path, experiment_id="xp-1", run_id="run-1")
    root = recorder.span("run")
    recorder.record(
        recorder.span("model_call", parent=root),
        started_at="2026-12-12T00:00:00Z",
        usage={"input_tokens": 1},
    )
    recorder.record(root, started_at="2026-12-12T00:00:00Z", ended_at="2026-12-12T00:00:01Z")
    value = recorder.instrumentation()
    assert value["schema"] == "agent-workflow-benchmark/instrumentation/v1"
    assert value["event_count"] == 2
    assert value["event_bytes"] > 0
    assert value["write_seconds"] >= 0
    assert value["by_kind"]["run"]["event_count"] == 1
    assert value["by_kind"]["model_call"]["event_bytes"] > 0
    assert value["model_token_overhead"] == 0
    assert value["observation_mode"] == "full"


def test_recorder_resume_continues_event_ids(tmp_path):
    first = EventRecorder(tmp_path, experiment_id="xp-1", run_id="run-1")
    first.record(first.span("run"), started_at="2026-12-12T00:00:00Z")
    second = EventRecorder(tmp_path, experiment_id="xp-1", run_id="run-1")
    second.record(second.span("run"), started_at="2026-12-12T00:00:01Z")
    events = read_measurement_events(tmp_path)
    assert [event["event_id"] for event in events] == ["e-000001", "e-000002"]
    validate_event_tree(events)


def test_recorder_is_thread_safe(tmp_path):
    recorder = EventRecorder(tmp_path, experiment_id="xp-1", run_id="run-1")
    parent = recorder.span("run")

    def emit(index: int) -> None:
        span = recorder.span("tool_call", parent=parent, attempt=index)
        recorder.record(span, started_at="2026-12-12T00:00:00Z", tool_name="command_execution")

    threads = [threading.Thread(target=emit, args=(index,)) for index in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    recorder.record(parent, started_at="2026-12-12T00:00:00Z", ended_at="2026-12-12T00:00:05Z")
    events = read_measurement_events(tmp_path)
    assert len({event["event_id"] for event in events}) == 9
    validate_event_tree(events)


def test_observed_tool_items_keeps_only_provider_reported_items():
    text = "\n".join(
        [
            json.dumps(
                {"type": "item.completed", "item": {"id": "i1", "type": "command_execution"}}
            ),
            json.dumps({"type": "item.completed", "item": {"type": "tool_call"}}),
            json.dumps({"type": "turn.completed"}),
            json.dumps({"type": "item.completed", "item": {"id": "i2", "type": "message"}}),
            "not json",
        ]
    )
    assert observed_tool_items(text) == [
        {"tool_name": "command_execution", "tool_id": "i1"},
        {"tool_name": "tool_call", "tool_id": None},
    ]


def test_execute_run_emits_run_events_and_reproducibility(tmp_path):
    from agent_workflow_benchmark.benchmarking.runner import execute_run

    run_dir = tmp_path / "run"
    run_dir.mkdir()
    value = plan(pairs=[])
    value["coordinator"] = {"run_dir": str(run_dir)}
    plan_path = run_dir / "run-plan.json"
    plan_path.write_text(json.dumps(value), encoding="utf-8")
    (run_dir / "run.json").write_text(
        json.dumps({"run_id": value["run_id"], "state": "planned", "pairs_total": 0}),
        encoding="utf-8",
    )
    state = execute_run(plan_path)
    assert state["state"] == "executed"
    events = read_measurement_events(run_dir)
    assert [event["kind"] for event in events] == ["state_transition", "run"]
    validate_event_tree(events)
    reproducibility = json.loads(
        (run_dir / "measurement" / "reproducibility.json").read_text(encoding="utf-8")
    )
    assert reproducibility["experiment_id"] == events[0]["experiment_id"]
    assert reproducibility["plan_sha256"] == hashlib.sha256(plan_path.read_bytes()).hexdigest()
    assert reproducibility["model_provider"]["executor_version"] == "1.2.3"
    benchmark_source = reproducibility["executed_sources"]["agent-workflow-benchmark"]
    assert benchmark_source["path"]
    assert benchmark_source["content_sha256"]
    aggregates = json.loads(
        (run_dir / "measurement" / "aggregates.json").read_text(encoding="utf-8")
    )
    assert aggregates["event_count"] == 2
    attribution = json.loads(
        (run_dir / "measurement" / "attribution.json").read_text(encoding="utf-8")
    )
    assert attribution["scope"] == "run"
    assert attribution["event_count"] == 2
    assert attribution["aggregates"] == aggregates
    instrumentation = json.loads(
        (run_dir / "measurement" / "instrumentation.json").read_text(encoding="utf-8")
    )
    assert instrumentation["event_count"] == 2
    assert instrumentation["model_token_overhead"] == 0
