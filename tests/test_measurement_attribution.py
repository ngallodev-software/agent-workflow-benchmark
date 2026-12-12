from __future__ import annotations

import pytest

from agent_workflow_benchmark.measurement import UNAVAILABLE
from agent_workflow_benchmark.measurement.attribution import (
    AGGREGATE_SCHEMA,
    ATTRIBUTION_SCHEMA,
    attribution_report,
    derive_aggregates,
)
from agent_workflow_benchmark.measurement.events import EVENT_SCHEMA
from agent_workflow_benchmark.measurement.experiment import MeasurementContractError


def event(event_id: str, parent: str | None = None, kind: str = "model_call", **extra) -> dict:
    value = {
        "schema": EVENT_SCHEMA,
        "event_id": event_id,
        "parent_event_id": parent,
        "experiment_id": "xp-1",
        "run_id": "run-1",
        "kind": kind,
        "started_at": "2026-12-12T00:00:00Z",
        "status": "completed",
    }
    value.update(extra)
    return value


def tree() -> list[dict]:
    return [
        event("root", kind="run", ended_at="2026-12-12T00:00:20Z"),
        event("task", parent="root", kind="task"),
        event("agent", parent="task", kind="agent", agent_id="control_raw"),
        event(
            "m1",
            parent="agent",
            agent_id="control_raw",
            stage="implement",
            started_at="2026-12-12T00:00:01Z",
            ended_at="2026-12-12T00:00:03Z",
            input_tokens=10,
            output_tokens=2,
            cached_input_tokens=5,
            cache_write_input_tokens=1,
            reasoning_tokens=UNAVAILABLE,
            provider_total_tokens=17,
            cost_billed=0.5,
            cost_estimated=UNAVAILABLE,
        ),
        event(
            "t1",
            parent="m1",
            kind="tool_call",
            tool_name="command_execution",
            started_at="2026-12-12T00:00:02Z",
        ),
        event(
            "m2",
            parent="agent",
            agent_id="control_raw",
            stage="verify",
            started_at="2026-12-12T00:00:04Z",
            ended_at="2026-12-12T00:00:06Z",
            input_tokens=UNAVAILABLE,
            output_tokens=3,
            cache_write_input_tokens=UNAVAILABLE,
            provider_total_tokens=UNAVAILABLE,
            cost_billed=UNAVAILABLE,
            cost_estimated=0.25,
        ),
    ]


def test_aggregates_keep_provider_total_separate_from_derived():
    value = derive_aggregates(tree())
    assert value["schema"] == AGGREGATE_SCHEMA
    assert value["event_count"] == 6
    assert value["tokens"]["input_tokens"] == {
        "available_sum": 10.0,
        "available_events": 1,
        "unavailable_events": 1,
    }
    assert value["tokens"]["output_tokens"] == {
        "available_sum": 5.0,
        "available_events": 2,
        "unavailable_events": 0,
    }
    assert value["tokens"]["reasoning_tokens"]["unavailable_events"] == 1
    assert value["provider_reported_total_tokens"]["available_sum"] == 17.0
    assert value["provider_reported_total_tokens"]["available_events"] == 1
    assert value["provider_reported_total_tokens"]["unavailable_events"] == 1
    derived = value["derived_total_tokens"]
    assert derived["available_sum"] == 12.0
    assert derived["available_events"] == 1
    assert derived["incomplete_events"] == 1
    assert derived["complete"] is False


def test_aggregates_preserve_measured_zero():
    events = [event("m1", input_tokens=0, output_tokens=0)]
    value = derive_aggregates(events)
    assert value["tokens"]["input_tokens"]["available_sum"] == 0.0
    assert value["tokens"]["input_tokens"]["available_events"] == 1
    assert value["derived_total_tokens"]["available_sum"] == 0.0
    assert value["derived_total_tokens"]["complete"] is True


def test_elapsed_excludes_container_spans():
    value = derive_aggregates(tree())
    assert value["elapsed_seconds"] == 4.0
    assert value["elapsed_events"] == 2


def test_attribution_inherits_stage_and_agent():
    report = attribution_report(tree())
    assert report["schema"] == ATTRIBUTION_SCHEMA
    assert report["scope"] == "run"
    stages = report["dimensions"]["stage"]
    assert stages["implement"]["event_count"] == 2
    assert stages["verify"]["event_count"] == 1
    agents = report["dimensions"]["agent"]
    assert agents["control_raw"]["event_count"] == 4
    assert report["unattributed_events"]["stage"] == 3
    assert report["unattributed_events"]["agent"] == 2


def test_attribution_records_skill_and_integration():
    events = [
        event(
            "m1",
            skill="jev-decision-support",
            integration="typesafe",
            input_tokens=4,
            output_tokens=1,
        ),
        event("t1", parent="m1", kind="tool_call", tool_name="web_search"),
    ]
    report = attribution_report(events)
    assert report["dimensions"]["skill"]["jev-decision-support"]["event_count"] == 2
    assert report["dimensions"]["integration"]["typesafe"]["counts_by_kind"] == {
        "model_call": 1,
        "tool_call": 1,
    }


def test_report_records_identity_and_limits():
    report = attribution_report(tree())
    assert report["experiment_ids"] == ["xp-1"]
    assert report["run_ids"] == ["run-1"]
    assert report["event_count"] == 6
    assert report["aggregates"]["event_count"] == 6
    assert any("zero-imputed" in item for item in report["limits"])


def test_attribution_rejects_broken_tree():
    with pytest.raises(MeasurementContractError):
        attribution_report([event("m1", parent="absent")])


def retry_tree() -> list[dict]:
    return [
        event("task", kind="task", task_id="case-1"),
        event("a1", parent="task", kind="agent", agent_id="workflow_full", attempt=1),
        event(
            "m1",
            parent="a1",
            agent_id="workflow_full",
            attempt=1,
            status="task_failed",
            input_tokens=10,
            output_tokens=1,
            cost_billed=0.1,
        ),
        event(
            "r1",
            parent="task",
            kind="retry",
            task_id="case-1",
            attempt=1,
            status="retried",
            error_class="infrastructure_failed",
        ),
        event("a2", parent="task", kind="agent", agent_id="workflow_full", attempt=2),
        event(
            "m2",
            parent="a2",
            agent_id="workflow_full",
            attempt=2,
            input_tokens=3,
            output_tokens=1,
            cost_billed=0.05,
        ),
    ]


def test_retry_and_failed_attempt_costs_are_kept():
    value = derive_aggregates(retry_tree())
    retry = value["retry_and_failure"]
    assert retry["retry_events"] == 1
    assert retry["retried_attempts"] == [{"task_id": "case-1", "attempt": 1}]
    assert retry["retried_attempt_tokens"]["input_tokens"] == {
        "available_sum": 10.0,
        "available_events": 1,
        "unavailable_events": 0,
    }
    assert retry["retried_attempt_costs"]["cost_billed"]["available_sum"] == 0.1
    assert retry["failed_attempt_events"] == 1
    assert retry["failed_attempt_tokens"]["input_tokens"]["available_sum"] == 10.0
    assert value["tokens"]["input_tokens"]["available_sum"] == 13.0


def test_coordination_and_transfer_are_counted_separately():
    events = [
        event(
            "m1",
            context_transfer_tokens=120,
            context_transfer_bytes=480,
            coordination_seconds=0,
        ),
        event("m2", context_transfer_tokens=UNAVAILABLE, coordination_seconds=2.5),
    ]
    section = derive_aggregates(events)["coordination_and_transfer"]
    assert section["context_transfer_tokens"] == {
        "available_sum": 120.0,
        "available_events": 1,
        "unavailable_events": 1,
    }
    assert section["context_transfer_bytes"]["available_sum"] == 480.0
    assert section["coordination_seconds"] == {
        "available_sum": 2.5,
        "available_events": 2,
        "unavailable_events": 0,
    }


def test_verify_reports_detects_tampering(tmp_path):
    import json

    from agent_workflow_benchmark.measurement.attribution import verify_reports
    from agent_workflow_benchmark.measurement.recording import EventRecorder, measurement_dir

    recorder = EventRecorder(tmp_path, experiment_id="xp-1", run_id="run-1")
    root = recorder.span("run")
    recorder.record(
        root, started_at="2026-12-12T00:00:00Z", ended_at="2026-12-12T00:00:01Z"
    )
    events = recorder.session_events()
    directory = measurement_dir(tmp_path)
    directory.mkdir(exist_ok=True)
    (directory / "aggregates.json").write_text(json.dumps(derive_aggregates(events)))
    (directory / "attribution.json").write_text(json.dumps(attribution_report(events)))
    assert verify_reports(tmp_path)["valid"] is True
    (directory / "aggregates.json").write_text(json.dumps({"event_count": 999}))
    result = verify_reports(tmp_path)
    assert result["valid"] is False
    assert result["aggregates_match"] is False
    assert result["attribution_match"] is True
