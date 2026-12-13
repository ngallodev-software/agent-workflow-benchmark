"""Derive aggregates and attribution from the emitted event tree.

Only recorded events are aggregated. Unavailable or absent measurements are
counted, never treated as zero, and provider-reported totals stay distinct from
locally derived sums.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from .events import validate_event_tree
from .experiment import UNAVAILABLE
from .recording import measurement_dir, read_measurement_event_tree

AGGREGATE_SCHEMA = "agent-workflow-benchmark/event-aggregates/v1"
ATTRIBUTION_SCHEMA = "agent-workflow-benchmark/attribution-report/v1"
REPORT_VERIFICATION_SCHEMA = "agent-workflow-benchmark/report-verification/v1"
DIMENSIONS = ("stage", "agent", "skill", "integration")
_DIMENSION_FIELDS = {
    "stage": "stage",
    "agent": "agent_id",
    "skill": "skill",
    "integration": "integration",
}
_TOKEN_FIELDS = (
    "input_tokens",
    "output_tokens",
    "cached_input_tokens",
    "cache_write_input_tokens",
    "reasoning_tokens",
)
_COST_FIELDS = ("cost_billed", "cost_estimated")
_CONTAINER_KINDS = frozenset({"run", "task", "agent"})


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _measurement(event: Mapping[str, Any], field: str) -> float | None:
    raw = event.get(field)
    if raw is None or raw == UNAVAILABLE:
        return None
    return _number(raw)


def _empty_measurement() -> dict[str, Any]:
    return {"available_sum": 0.0, "available_events": 0, "unavailable_events": 0}


def _add_value(accumulator: dict[str, Any], raw: object) -> None:
    if raw is None:
        return
    number = _number(raw) if raw != UNAVAILABLE else None
    if number is None:
        accumulator["unavailable_events"] += 1
        return
    accumulator["available_sum"] += number
    accumulator["available_events"] += 1


def _seconds(started: object, ended: object) -> float | None:
    if not isinstance(started, str) or not isinstance(ended, str) or not ended:
        return None
    try:
        start = datetime.fromisoformat(started.replace("Z", "+00:00"))
        end = datetime.fromisoformat(ended.replace("Z", "+00:00"))
    except ValueError:
        return None
    return max(0.0, (end - start).total_seconds())


def _new_bucket() -> dict[str, Any]:
    return {
        "event_count": 0,
        "counts_by_kind": {},
        "tokens": {field: _empty_measurement() for field in _TOKEN_FIELDS},
        "provider_total_tokens": _empty_measurement(),
        "costs": {field: _empty_measurement() for field in _COST_FIELDS},
        "context_transfer_tokens": _empty_measurement(),
        "context_transfer_bytes": _empty_measurement(),
        "coordination_seconds": _empty_measurement(),
        "elapsed_seconds": 0.0,
        "elapsed_events": 0,
    }


def _add_event(bucket: dict[str, Any], event: Mapping[str, Any]) -> None:
    bucket["event_count"] += 1
    kind = str(event.get("kind"))
    bucket["counts_by_kind"][kind] = bucket["counts_by_kind"].get(kind, 0) + 1
    for field in _TOKEN_FIELDS:
        _add_value(bucket["tokens"][field], event.get(field))
    _add_value(bucket["provider_total_tokens"], event.get("provider_total_tokens"))
    for field in _COST_FIELDS:
        _add_value(bucket["costs"][field], event.get(field))
    _add_value(bucket["context_transfer_tokens"], event.get("context_transfer_tokens"))
    _add_value(bucket["context_transfer_bytes"], event.get("context_transfer_bytes"))
    _add_value(bucket["coordination_seconds"], event.get("coordination_seconds"))
    if kind not in _CONTAINER_KINDS:
        duration = _seconds(event.get("started_at"), event.get("ended_at"))
        if duration is not None:
            bucket["elapsed_seconds"] += duration
            bucket["elapsed_events"] += 1


def _finish_bucket(bucket: dict[str, Any]) -> dict[str, Any]:
    bucket["counts_by_kind"] = dict(sorted(bucket["counts_by_kind"].items()))
    bucket["elapsed_seconds"] = round(bucket["elapsed_seconds"], 6)
    return bucket


def _retry_and_failure(events: list[dict[str, Any]]) -> dict[str, Any]:
    by_id = {str(event["event_id"]): event for event in events}

    def attempt_key(event: Mapping[str, Any]) -> tuple[str, int] | None:
        task_id = _resolve(event, "task_id", by_id)
        attempt = event.get("attempt")
        if task_id is None or not isinstance(attempt, int):
            return None
        return task_id, attempt

    retried: set[tuple[str, int]] = set()
    retry_events = 0
    failed_attempts = 0
    for event in events:
        if event.get("kind") == "retry":
            retry_events += 1
            key = attempt_key(event)
            if key is not None:
                retried.add(key)
        if event.get("kind") == "model_call" and event.get("status") != "completed":
            failed_attempts += 1
    retried_tokens = {field: _empty_measurement() for field in _TOKEN_FIELDS}
    retried_costs = {field: _empty_measurement() for field in _COST_FIELDS}
    failed_tokens = {field: _empty_measurement() for field in _TOKEN_FIELDS}
    failed_costs = {field: _empty_measurement() for field in _COST_FIELDS}
    for event in events:
        key = attempt_key(event)
        if key is not None and key in retried:
            for field in _TOKEN_FIELDS:
                _add_value(retried_tokens[field], event.get(field))
            for field in _COST_FIELDS:
                _add_value(retried_costs[field], event.get(field))
        if event.get("kind") == "model_call" and event.get("status") != "completed":
            for field in _TOKEN_FIELDS:
                _add_value(failed_tokens[field], event.get(field))
            for field in _COST_FIELDS:
                _add_value(failed_costs[field], event.get(field))
    return {
        "retry_events": retry_events,
        "retried_attempts": [
            {"task_id": task_id, "attempt": attempt}
            for task_id, attempt in sorted(retried)
        ],
        "retried_attempt_tokens": retried_tokens,
        "retried_attempt_costs": retried_costs,
        "failed_attempt_events": failed_attempts,
        "failed_attempt_tokens": failed_tokens,
        "failed_attempt_costs": failed_costs,
        "basis": (
            "retried attempts come from retry events; failed attempts from non-completed "
            "model calls; both stay inside task totals instead of being discarded"
        ),
    }


def _aggregate_validated(events: list[dict[str, Any]]) -> dict[str, Any]:
    bucket = _new_bucket()
    derived_sum = 0.0
    derived_events = 0
    incomplete_events = 0
    for event in events:
        _add_event(bucket, event)
        input_value = _measurement(event, "input_tokens")
        output_value = _measurement(event, "output_tokens")
        if input_value is not None and output_value is not None:
            derived_sum += input_value + output_value
            derived_events += 1
        elif "input_tokens" in event or "output_tokens" in event:
            incomplete_events += 1
    provider = bucket["provider_total_tokens"]
    return {
        "schema": AGGREGATE_SCHEMA,
        "event_count": bucket["event_count"],
        "counts_by_kind": dict(sorted(bucket["counts_by_kind"].items())),
        "tokens": bucket["tokens"],
        "provider_reported_total_tokens": {
            **provider,
            "basis": "provider-reported total; distinct from locally derived sums and never relabeled as billed",
        },
        "derived_total_tokens": {
            "available_sum": derived_sum,
            "available_events": derived_events,
            "incomplete_events": incomplete_events,
            "complete": incomplete_events == 0 and derived_events > 0,
            "basis": "sum of input+output only for events exposing both; a partial sum is never labeled complete",
        },
        "costs": bucket["costs"],
        "coordination_and_transfer": {
            "context_transfer_tokens": bucket["context_transfer_tokens"],
            "context_transfer_bytes": bucket["context_transfer_bytes"],
            "coordination_seconds": bucket["coordination_seconds"],
            "basis": (
                "only fields recorded by an event are summed; context transfer and "
                "coordination are unavailable when no event records them"
            ),
        },
        "retry_and_failure": _retry_and_failure(events),
        "elapsed_seconds": round(bucket["elapsed_seconds"], 6),
        "elapsed_events": bucket["elapsed_events"],
        "elapsed_basis": "sum over non-container events; run/task/agent spans are excluded to avoid double counting",
    }


def derive_aggregates(events: Iterable[object]) -> dict[str, Any]:
    """Derive aggregate metrics only from a validated event tree."""
    return _aggregate_validated(validate_event_tree(events))


def _resolve(
    event: Mapping[str, Any], field: str, by_id: Mapping[str, Mapping[str, Any]]
) -> str | None:
    seen: set[str] = set()
    cursor: Mapping[str, Any] | None = event
    while cursor is not None:
        identifier = str(cursor.get("event_id"))
        if identifier in seen:
            return None
        seen.add(identifier)
        value = cursor.get(field)
        if isinstance(value, str) and value:
            return value
        parent = cursor.get("parent_event_id")
        cursor = by_id.get(str(parent)) if parent is not None else None
    return None


def _read_report(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def recompute_reports(run_dir: Path, *, scope: str = "run") -> dict[str, Any]:
    """Recompute the measurement reports from the stored event log."""
    events = read_measurement_event_tree(Path(run_dir))
    return {
        "aggregates": _aggregate_validated(events),
        "attribution": attribution_report(events, scope=scope),
    }


def verify_reports(run_dir: Path) -> dict[str, Any]:
    """Check that stored reports equal a fresh derivation from raw events."""
    directory = measurement_dir(Path(run_dir))
    stored_aggregates = _read_report(directory / "aggregates.json")
    stored_attribution = _read_report(directory / "attribution.json")
    scope = (
        str(stored_attribution.get("scope") or "run")
        if stored_attribution is not None
        else "run"
    )
    recomputed = recompute_reports(run_dir, scope=scope)
    aggregates_match = (
        stored_aggregates is not None and stored_aggregates == recomputed["aggregates"]
    )
    attribution_match = (
        stored_attribution is not None and stored_attribution == recomputed["attribution"]
    )
    return {
        "schema": REPORT_VERIFICATION_SCHEMA,
        "valid": aggregates_match and attribution_match,
        "aggregates_match": aggregates_match,
        "attribution_match": attribution_match,
        "event_count": recomputed["aggregates"]["event_count"],
    }


def attribution_report(events: Iterable[object], *, scope: str = "run") -> dict[str, Any]:
    """Group the event tree by stage, agent, skill and integration."""
    validated = validate_event_tree(events)
    by_id = {str(event["event_id"]): event for event in validated}
    dimensions: dict[str, dict[str, Any]] = {dimension: {} for dimension in DIMENSIONS}
    unattributed = {dimension: 0 for dimension in DIMENSIONS}
    for event in validated:
        for dimension in DIMENSIONS:
            value = _resolve(event, _DIMENSION_FIELDS[dimension], by_id)
            if value is None:
                unattributed[dimension] += 1
                continue
            bucket = dimensions[dimension].setdefault(value, _new_bucket())
            _add_event(bucket, event)
    return {
        "schema": ATTRIBUTION_SCHEMA,
        "scope": scope,
        "experiment_ids": sorted(
            {str(event["experiment_id"]) for event in validated if event.get("experiment_id")}
        ),
        "run_ids": sorted({str(event["run_id"]) for event in validated if event.get("run_id")}),
        "event_count": len(validated),
        "dimensions": {
            dimension: {
                name: _finish_bucket(bucket)
                for name, bucket in sorted(dimensions[dimension].items())
            }
            for dimension in DIMENSIONS
        },
        "unattributed_events": unattributed,
        "aggregates": _aggregate_validated(validated),
        "limits": [
            "Attribution groups events by recorded identity; a dimension no event records is reported as unattributed.",
            "Token and cost sums include only events exposing the value; unavailable categories are counted, never zero-imputed.",
            "Derived token totals are labeled incomplete unless every token-bearing event exposed input and output.",
            "Elapsed seconds exclude run/task/agent container spans to avoid double counting.",
        ],
    }
