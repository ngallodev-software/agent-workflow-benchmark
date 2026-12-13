"""Observed-event envelope, tree integrity, and cost accounting.

Independent of ``agent_workflow``; this is part of the stable experimental
contract.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Any

from .experiment import MeasurementContractError, UNAVAILABLE, _number

EVENT_SCHEMA = "agent-workflow-benchmark/event-envelope/v1"
EVENT_KINDS = frozenset(
    {
        "run",
        "task",
        "agent",
        "model_call",
        "tool_call",
        "state_transition",
        "retry",
        "checkpoint",
        "artifact",
        "evaluation",
    }
)
REQUIRED_EVENT_FIELDS = (
    "schema",
    "event_id",
    "experiment_id",
    "run_id",
    "kind",
    "started_at",
    "status",
)


def validate_event(value: object) -> dict[str, Any]:
    """Validate one event envelope without interpreting the tree."""
    if not isinstance(value, Mapping):
        raise MeasurementContractError("event must be an object")
    event = dict(value)
    if event.get("schema") != EVENT_SCHEMA:
        raise MeasurementContractError(f"event schema must be {EVENT_SCHEMA!r}")
    missing = [key for key in REQUIRED_EVENT_FIELDS if key not in event]
    if missing:
        raise MeasurementContractError(f"event is missing fields: {', '.join(missing)}")
    if event.get("kind") not in EVENT_KINDS:
        raise MeasurementContractError(f"event kind is not recognized: {event.get('kind')!r}")
    parent = event.get("parent_event_id")
    if parent is not None and not isinstance(parent, str):
        raise MeasurementContractError("event parent_event_id must be a string or null")
    if parent == event.get("event_id"):
        raise MeasurementContractError("event cannot be its own parent")
    for field in (
        "input_tokens",
        "output_tokens",
        "cached_input_tokens",
        "cache_write_input_tokens",
        "reasoning_tokens",
        "provider_total_tokens",
        "cost_billed",
        "cost_estimated",
        "context_transfer_tokens",
        "context_transfer_bytes",
        "coordination_seconds",
    ):
        if field in event:
            raw = event[field]
            if raw != UNAVAILABLE and _number(raw) is None:
                raise MeasurementContractError(f"event {field} must be a non-negative number or unavailable")
    return event


def validate_event_tree(events: Iterable[object]) -> list[dict[str, Any]]:
    """Validate uniqueness, parent references, and acyclicity. Returns events."""
    validated = [validate_event(event) for event in events]
    by_id: dict[str, dict[str, Any]] = {}
    for event in validated:
        event_id = event["event_id"]
        if event_id in by_id:
            raise MeasurementContractError(f"duplicate event id: {event_id}")
        by_id[event_id] = event
    for event in validated:
        parent = event.get("parent_event_id")
        if parent is not None and parent not in by_id:
            raise MeasurementContractError(f"event parent does not exist: {parent}")
        seen = set()
        cursor = parent
        while cursor is not None:
            if cursor in seen:
                raise MeasurementContractError("event tree contains a cycle")
            seen.add(cursor)
            cursor = by_id[cursor].get("parent_event_id")
    return validated


def normalize_cost(
    *,
    billed: object = None,
    estimated: object = None,
    currency: str = "USD",
    pricing_snapshot: object = None,
) -> dict[str, Any]:
    """Return cost fields without turning absent cost into zero."""
    billed_value = _number(billed)
    estimated_value = _number(estimated)
    if billed_value is None and estimated_value is not None and not isinstance(pricing_snapshot, Mapping):
        raise MeasurementContractError("estimated cost requires a pricing snapshot")
    return {
        "cost_billed": UNAVAILABLE if billed_value is None else billed_value,
        "cost_estimated": UNAVAILABLE if estimated_value is None else estimated_value,
        "currency": currency,
        "pricing_snapshot": dict(pricing_snapshot) if isinstance(pricing_snapshot, Mapping) else None,
    }


def _seconds(started: object, ended: object) -> float | None:
    if not isinstance(started, str) or not isinstance(ended, str) or not ended:
        return None
    try:
        start = datetime.fromisoformat(started.replace("Z", "+00:00"))
        end = datetime.fromisoformat(ended.replace("Z", "+00:00"))
    except ValueError:
        return None
    return max(0.0, (end - start).total_seconds())


def aggregate_events(events: Iterable[object]) -> dict[str, Any]:
    """Derive totals from the validated event tree.

    Unavailable token/cost categories are counted, never summed as zero.
    """
    validated = validate_event_tree(events)
    tokens = {field: 0.0 for field in ("input_tokens", "output_tokens", "cached_input_tokens", "reasoning_tokens")}
    unavailable = {field: 0 for field in tokens}
    cost_billed = cost_estimated = 0.0
    cost_unavailable = {"cost_billed": 0, "cost_estimated": 0}
    elapsed = 0.0
    counts: dict[str, int] = {}
    for event in validated:
        counts[event["kind"]] = counts.get(event["kind"], 0) + 1
        for field in tokens:
            raw = event.get(field, UNAVAILABLE)
            if raw == UNAVAILABLE:
                unavailable[field] += 1
            else:
                tokens[field] += float(raw)
        for field in ("cost_billed", "cost_estimated"):
            raw = event.get(field, UNAVAILABLE)
            if raw == UNAVAILABLE:
                cost_unavailable[field] += 1
            elif field == "cost_billed":
                cost_billed += float(raw)
            else:
                cost_estimated += float(raw)
        duration = _seconds(event.get("started_at"), event.get("ended_at"))
        if duration is not None:
            elapsed += duration
    return {
        "event_count": len(validated),
        "counts_by_kind": dict(sorted(counts.items())),
        "tokens": {field: int(value) if value.is_integer() else value for field, value in tokens.items()},
        "tokens_unavailable_events": unavailable,
        "cost_billed": cost_billed,
        "cost_estimated": cost_estimated,
        "cost_unavailable_events": cost_unavailable,
        "elapsed_seconds_sum": round(elapsed, 6),
    }
