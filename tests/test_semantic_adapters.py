from __future__ import annotations

import pytest

from agent_workflow_benchmark.benchmarking.semantic_adapters import (
    JevDecisionAdapter,
    SnapDecisionAdapter,
    snap_decide,
    validate_snap_questions,
)
from agent_workflow_benchmark.measurement.adapters import record_events
from agent_workflow_benchmark.measurement.experiment import MeasurementContractError
from agent_workflow_benchmark.measurement.recording import EventRecorder, read_measurement_events


def noul_question() -> dict:
    return {
        "urgent": {
            "type": "noul",
            "instructions": "Is this urgent?",
            "criteria": {"true": "blocks the user", "false": "can wait"},
        }
    }


def noul_response(value: float = 0.8) -> dict:
    return {"id": "resp-1", "model": "subq-snap-1.3", "answers": {"urgent": {"type": "noul", "noul": value}}}


def test_snap_questions_validate_all_primitives():
    questions = {
        "gate": {"type": "noul", "instructions": "Continue?"},
        "route": {"type": "choice", "instructions": "Owner?", "criteria": {"a": "A", "b": None}},
        "severity": {"type": "score", "instructions": "How bad?", "criteria": ["low", "high"]},
    }
    assert set(validate_snap_questions(questions)) == {"gate", "route", "severity"}


@pytest.mark.parametrize(
    "question",
    [
        {"type": "mystery", "instructions": "?"},
        {"type": "noul"},
        {"type": "choice", "instructions": "?", "criteria": {"only": "one"}},
        {"type": "score", "instructions": "?", "criteria": ["one"]},
    ],
)
def test_snap_questions_reject_invalid(question):
    with pytest.raises(MeasurementContractError):
        validate_snap_questions({"q": question})


def test_snap_decide_uses_transport_without_network():
    seen: list[dict] = []

    def transport(payload):
        seen.append(payload)
        return noul_response()

    result = snap_decide({"ticket": "T-1"}, noul_question(), transport=transport)
    assert result["answers"]["urgent"]["noul"] == 0.8
    assert seen[0]["model"] == "subq-snap-latest"
    assert seen[0]["state"] == {"ticket": "T-1"}


def test_snap_decide_rejects_invalid_response():
    def transport(payload):
        return {"answers": {"urgent": {"type": "noul", "noul": 2}}}

    with pytest.raises(MeasurementContractError):
        snap_decide("state", noul_question(), transport=transport)


def test_snap_decide_requires_api_key_without_transport(monkeypatch):
    monkeypatch.delenv("SUBQ_API_KEY", raising=False)
    with pytest.raises(RuntimeError):
        snap_decide("state", noul_question())


def test_snap_adapter_collects_events():
    adapter = SnapDecisionAdapter(decide=lambda **kwargs: noul_response())
    prepared = adapter.prepare(state="state", questions=noul_question())
    outcome = adapter.execute(prepared)
    assert outcome.status == "completed"
    assert outcome.request_id == "resp-1"
    drafts = adapter.collect_events(prepared, outcome)
    assert len(drafts) == 1
    draft = drafts[0]
    assert draft.kind == "model_call"
    assert draft.skill == "subq-snap"
    assert draft.integration == "subq"
    assert draft.provider == "subq"
    assert draft.status == "completed"


def test_snap_adapter_records_failure():
    def decide(**kwargs):
        raise RuntimeError("SubQ HTTP 429")

    adapter = SnapDecisionAdapter(decide=decide)
    prepared = adapter.prepare(state="state", questions=noul_question())
    outcome = adapter.execute(prepared)
    assert outcome.status == "failed"
    assert outcome.error_class == "RuntimeError"
    assert adapter.collect_events(prepared, outcome)[0].status == "failed"


def test_jev_adapter_collects_events():
    def executor(**kwargs):
        return {
            "status": "success",
            "request_id": "req-1",
            "request_sha256": "abc",
            "model": "jev-model",
            "answers": {"urgent": {"type": "noul", "noul": 0.9}},
            "usage": {"input_tokens": 10, "output_tokens": 2},
            "duration_ms": 12.5,
        }

    adapter = JevDecisionAdapter(executor=executor)
    prepared = adapter.prepare(state={"task": "x"}, questions=noul_question())
    outcome = adapter.execute(prepared)
    assert outcome.status == "completed"
    assert outcome.request_id == "req-1"
    assert outcome.answers == {"urgent": {"type": "noul", "noul": 0.9}}
    draft = adapter.collect_events(prepared, outcome)[0]
    assert draft.skill == "jev-decision-support"
    assert draft.integration == "typesafe"
    assert draft.usage == {"input_tokens": 10, "output_tokens": 2}


def test_jev_adapter_records_failure():
    def executor(**kwargs):
        raise RuntimeError("TYPESAFE_API_KEY is required")

    adapter = JevDecisionAdapter(executor=executor)
    prepared = adapter.prepare(state={"task": "x"}, questions=noul_question())
    outcome = adapter.execute(prepared)
    assert outcome.status == "failed"
    assert outcome.error_class == "RuntimeError"


def test_record_events_preserves_attribution(tmp_path):
    adapter = SnapDecisionAdapter(decide=lambda **kwargs: noul_response())
    prepared = adapter.prepare(state="state", questions=noul_question())
    outcome = adapter.execute(prepared)
    recorder = EventRecorder(tmp_path, experiment_id="xp-1", run_id="run-1")
    parent = recorder.span("task", task_id="task-1")
    record_events(recorder, parent, adapter.collect_events(prepared, outcome))
    recorder.record(parent, started_at="2026-12-12T00:00:00Z", ended_at="2026-12-12T00:00:05Z")
    events = read_measurement_events(tmp_path)
    call = next(event for event in events if event["kind"] == "model_call")
    assert call["skill"] == "subq-snap"
    assert call["integration"] == "subq"
    assert call["parent_event_id"] == parent.event_id
