from __future__ import annotations

import pytest

from agent_workflow_benchmark.measurement import MeasurementContractError, UNAVAILABLE
from agent_workflow_benchmark.measurement.events import (
    EVENT_SCHEMA,
    aggregate_events,
    normalize_cost,
    validate_event,
    validate_event_tree,
)


def event(event_id: str, parent: str | None = None, **extra) -> dict:
    value = {
        "schema": EVENT_SCHEMA,
        "event_id": event_id,
        "parent_event_id": parent,
        "experiment_id": "exp-1",
        "run_id": "run-1",
        "kind": "model_call",
        "started_at": "2026-12-12T00:00:00Z",
        "ended_at": "2026-12-12T00:00:02Z",
        "status": "completed",
    }
    value.update(extra)
    return value


def test_valid_event():
    assert validate_event(event("e1"))["event_id"] == "e1"


def test_wrong_schema_rejected():
    value = event("e1")
    value["schema"] = "other"
    with pytest.raises(MeasurementContractError):
        validate_event(value)


def test_unknown_kind_rejected():
    with pytest.raises(MeasurementContractError):
        validate_event(event("e1", kind="mystery"))


def test_self_parent_rejected():
    with pytest.raises(MeasurementContractError):
        validate_event(event("e1", parent="e1"))


def test_duplicate_id_rejected():
    with pytest.raises(MeasurementContractError):
        validate_event_tree([event("e1"), event("e1")])


def test_missing_parent_rejected():
    with pytest.raises(MeasurementContractError):
        validate_event_tree([event("e1", parent="absent")])


def test_cycle_rejected():
    with pytest.raises(MeasurementContractError):
        validate_event_tree([event("a", parent="b"), event("b", parent="a")])


def test_aggregate_skips_and_counts_unavailable():
    events = [
        event("root", kind="run"),
        event("m1", parent="root", input_tokens=10, output_tokens=2, cost_billed=0.5),
        event("m2", parent="root", input_tokens=UNAVAILABLE, output_tokens=3, cost_estimated=0.25),
    ]
    result = aggregate_events(events)
    assert result["event_count"] == 3
    assert result["counts_by_kind"] == {"model_call": 2, "run": 1}
    assert result["tokens"]["input_tokens"] == 10
    assert result["tokens"]["output_tokens"] == 5
    assert result["tokens_unavailable_events"]["input_tokens"] == 2
    assert result["tokens_unavailable_events"]["reasoning_tokens"] == 3
    assert result["cost_billed"] == 0.5
    assert result["cost_estimated"] == 0.25
    assert result["cost_unavailable_events"]["cost_billed"] == 2
    assert result["elapsed_seconds_sum"] == 6.0


def test_cost_missing_is_unavailable_not_zero():
    result = normalize_cost()
    assert result["cost_billed"] == UNAVAILABLE
    assert result["cost_estimated"] == UNAVAILABLE


def test_cost_zero_preserved():
    result = normalize_cost(billed=0, estimated=0, pricing_snapshot={"source": "p", "date": "d"})
    assert result["cost_billed"] == 0
    assert result["cost_estimated"] == 0


def test_estimated_cost_requires_pricing_snapshot():
    with pytest.raises(MeasurementContractError):
        normalize_cost(estimated=0.1)


def test_estimated_cost_with_snapshot():
    result = normalize_cost(estimated=0.1, pricing_snapshot={"source": "p", "date": "d"})
    assert result["cost_estimated"] == 0.1
    assert result["pricing_snapshot"] == {"source": "p", "date": "d"}
