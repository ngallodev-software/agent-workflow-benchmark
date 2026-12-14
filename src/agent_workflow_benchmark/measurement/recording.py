"""Runner-side event emission and reproducibility metadata.

This module stays independent of ``agent_workflow``: it uses only the standard
library and the local measurement contract.

Identity levels are explicit:

* ``experiment_id`` identifies one experiment configuration. It is stable for
  repeated runs of the same configuration and excludes run-specific data
  (run id, timestamps, storage paths, nonces).
* ``run_id`` identifies one execution of that configuration.
* ``attempt`` identifies a repetition or infrastructure retry inside the run.

Events are append-only JSONL. A resumed run keeps earlier events and continues
the event-id sequence, so each session adds a valid subtree instead of
rewriting evidence.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import platform
import tempfile
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .events import EVENT_SCHEMA, validate_event
from .experiment import UNAVAILABLE, MeasurementContractError, canonical_json
from .provenance import executed_sources

MEASUREMENT_DIRECTORY = "measurement"
EVENT_LOG_NAME = "events.jsonl"
REPRODUCIBILITY_NAME = "reproducibility.json"
REPRODUCIBILITY_SCHEMA = "agent-workflow-benchmark/reproducibility/v1"
EXPERIMENT_CONFIGURATION_SCHEMA = "agent-workflow-benchmark/experiment-configuration/v1"
INSTRUMENTATION_SCHEMA = "agent-workflow-benchmark/instrumentation/v1"

_TOOL_ITEM_TYPES = frozenset(
    {"command_execution", "tool_call", "function_call", "mcp_tool_call", "web_search"}
)
_TOOL_EVENT_TYPES = frozenset({"item.completed", "tool.completed", "command.completed"})


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def measurement_dir(run_dir: Path) -> Path:
    return Path(run_dir) / MEASUREMENT_DIRECTORY


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _atomic_write_json(path: Path, value: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = (json.dumps(dict(value), indent=2, sort_keys=True) + "\n").encode("utf-8")
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise MeasurementContractError(f"cannot read measurement metadata {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise MeasurementContractError(f"measurement metadata must be an object: {path}")
    return value


def artifact_ref(path: Path, *, digest: str | None = None) -> str:
    """Return a stable artifact reference string for an event."""
    resolved = Path(path)
    observed = digest
    if observed is None and resolved.is_file():
        observed = _sha256_file(resolved)
    return f"{resolved.as_posix()}#sha256={observed}" if observed else resolved.as_posix()


def usage_fields(usage: Mapping[str, Any]) -> dict[str, Any]:
    """Map benchmark usage to event token fields without zero imputation."""

    def measured(name: str) -> int | float | str:
        raw = usage.get(name)
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            return UNAVAILABLE
        if not math.isfinite(raw) or raw < 0:
            return UNAVAILABLE
        return raw

    return {
        "input_tokens": measured("input_tokens"),
        "output_tokens": measured("output_tokens"),
        "cached_input_tokens": measured("cached_input_tokens"),
        "cache_write_input_tokens": measured("cache_write_input_tokens"),
        "reasoning_tokens": measured("reasoning_output_tokens"),
        "provider_total_tokens": measured("provider_total_tokens"),
    }


def cost_fields(usage: Mapping[str, Any]) -> dict[str, Any]:
    """Map benchmark usage to separate billed and estimated cost fields."""

    def measured(name: str) -> int | float | str:
        raw = usage.get(name)
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            return UNAVAILABLE
        if not math.isfinite(raw) or raw < 0:
            return UNAVAILABLE
        return raw

    value: dict[str, Any] = {
        "cost_billed": measured("provider_billed_cost"),
        "cost_estimated": measured("local_estimated_cost"),
    }
    currency = usage.get("currency")
    if isinstance(currency, str) and currency:
        value["currency"] = currency
    return value


def observed_tool_items(text: str) -> list[dict[str, Any]]:
    """Return provider-exposed completed tool items from a JSONL stream.

    Only items the provider actually reported are returned; anonymous items are
    kept with ``tool_id`` set to ``None`` rather than invented identities.
    """
    items: list[dict[str, Any]] = []
    for raw in text.splitlines():
        if not raw.strip():
            continue
        try:
            event = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict) or str(event.get("type", "")) not in _TOOL_EVENT_TYPES:
            continue
        item = event.get("item")
        if not isinstance(item, dict):
            continue
        tool_name = str(item.get("type", ""))
        if tool_name not in _TOOL_ITEM_TYPES:
            continue
        identity = item.get("id", event.get("item_id", event.get("id")))
        tool_id = (
            str(identity)
            if isinstance(identity, (str, int)) and not isinstance(identity, bool)
            else None
        )
        items.append({"tool_name": tool_name, "tool_id": tool_id})
    return items


def experiment_configuration(plan: Mapping[str, Any]) -> dict[str, Any]:
    """Return the run-independent part of a benchmark plan.

    Run id, timestamps, storage paths and pair nonces are deliberately absent so
    repeated runs of one configuration share an ``experiment_id``.
    """
    source = plan.get("source") if isinstance(plan.get("source"), Mapping) else {}
    executor = plan.get("executor") if isinstance(plan.get("executor"), Mapping) else {}
    environment = plan.get("environment") if isinstance(plan.get("environment"), Mapping) else {}
    phases = []
    for phase in plan.get("phases") or []:
        if isinstance(phase, Mapping):
            phases.append(
                {
                    "id": phase.get("id"),
                    "prompt_sha256": phase.get("prompt_sha256"),
                    "timeout_seconds": phase.get("timeout_seconds"),
                }
            )
    return {
        "schema": EXPERIMENT_CONFIGURATION_SCHEMA,
        "benchmark_id": plan.get("benchmark_id"),
        "benchmark_version": plan.get("benchmark_version"),
        "subject": {
            "base_ref": source.get("base_ref"),
            "base_revision": source.get("base_revision"),
        },
        "identities": dict(plan.get("identities") or {}),
        "environment_sha256": environment.get("sha256"),
        "executor": {
            key: executor.get(key)
            for key in ("provider", "executor", "executor_version", "model", "effort")
        },
        "phases": phases,
        "treatments": dict(plan.get("treatments") or {}),
        "policies": dict(plan.get("policies") or {}),
        "codebase_memory_mode": plan.get("codebase_memory_mode"),
    }


def experiment_id_for_plan(plan: Mapping[str, Any]) -> str:
    """Return the stable configuration identity used by emitted events."""
    digest = _sha256_text(canonical_json(experiment_configuration(plan)))
    return f"xp-{digest[:32]}"


def collect_reproducibility(
    plan: Mapping[str, Any], *, plan_sha256: str | None = None
) -> dict[str, Any]:
    """Collect reproducibility metadata from an executed benchmark plan."""
    source = plan.get("source") if isinstance(plan.get("source"), Mapping) else {}
    environment = plan.get("environment") if isinstance(plan.get("environment"), Mapping) else {}
    executor = plan.get("executor") if isinstance(plan.get("executor"), Mapping) else {}
    identities = plan.get("identities") if isinstance(plan.get("identities"), Mapping) else {}
    toolchain = environment.get("toolchain") if isinstance(environment.get("toolchain"), Mapping) else {}

    source_commits: dict[str, Any] = {
        "subject": {
            "repository": source.get("repository"),
            "base_ref": source.get("base_ref"),
            "base_revision": source.get("base_revision"),
        }
    }
    tool_versions: dict[str, Any] = {
        "python": environment.get("python") or platform.python_version(),
        "platform": environment.get("platform"),
        "git": environment.get("git"),
    }
    for name, identity in sorted(toolchain.items()):
        if not isinstance(identity, Mapping):
            continue
        tool_versions[str(name)] = identity.get("version")
        revision = identity.get("source_revision")
        if isinstance(revision, str) and revision:
            source_commits[str(name)] = revision

    # Distribution metadata can disagree with the code Python actually
    # imported (editable installs, PYTHONPATH overrides, checkout swaps). Keep
    # the package-level entries above for compatibility and add the executed
    # identity explicitly rather than overwriting them.
    executed = executed_sources()
    for name, identity in sorted(executed.items()):
        revision = identity.get("revision")
        if isinstance(revision, str) and revision:
            source_commits[f"{name}:executed"] = revision

    seeds: list[dict[str, Any]] = []
    execution_order: list[dict[str, Any]] = []
    arm_prompts: dict[str, Any] = {}
    for pair in plan.get("pairs") or []:
        if not isinstance(pair, Mapping):
            continue
        pair_id = str(pair.get("pair_id"))
        attempts = []
        for attempt in pair.get("attempts") or []:
            if not isinstance(attempt, Mapping):
                continue
            nonce = attempt.get("pair_nonce")
            nonce_digest = _sha256_text(str(nonce)) if nonce is not None else None
            attempts.append(
                {
                    "attempt": attempt.get("attempt"),
                    "attempt_id": attempt.get("attempt_id"),
                    "pair_nonce_sha256": nonce_digest,
                    "slot_order": list(attempt.get("slot_order") or []),
                }
            )
            if nonce_digest is not None:
                seeds.append(
                    {
                        "pair_id": pair_id,
                        "attempt": attempt.get("attempt"),
                        "pair_nonce_sha256": nonce_digest,
                    }
                )
        execution_order.append(
            {
                "pair_id": pair_id,
                "case_id": pair.get("case_id"),
                "repetition": pair.get("repetition"),
                "attempts": attempts,
            }
        )
        arms = pair.get("arms") if isinstance(pair.get("arms"), Mapping) else {}
        arm_prompts[pair_id] = {
            str(arm): [
                item.get("effective_prompt_sha256")
                for item in (value.get("prompts") or [])
                if isinstance(item, Mapping)
            ]
            for arm, value in arms.items()
            if isinstance(value, Mapping)
        }

    authentication = executor.get("authentication")
    billing = executor.get("billing")
    model_provider = {
        "provider": executor.get("provider"),
        "executor": executor.get("executor"),
        "executor_version": executor.get("executor_version"),
        "model": executor.get("model"),
        "effort": executor.get("effort"),
        "authentication_mode": (
            authentication.get("mode") if isinstance(authentication, Mapping) else None
        ),
        "billing_mode": billing.get("mode") if isinstance(billing, Mapping) else None,
    }
    for key in ("executor_version_configured", "executor_version_source"):
        if executor.get(key) is not None:
            model_provider[key] = executor.get(key)
    return {
        "schema": REPRODUCIBILITY_SCHEMA,
        "run_id": plan.get("run_id"),
        "benchmark_id": plan.get("benchmark_id"),
        "benchmark_version": plan.get("benchmark_version"),
        "experiment_id": experiment_id_for_plan(plan),
        "recorded_at": utc_now(),
        "plan_sha256": plan_sha256,
        "source_commits": source_commits,
        "tool_versions": tool_versions,
        "executed_sources": executed,
        "model_provider": model_provider,
        "prompts_digest": _sha256_text(
            canonical_json(
                {
                    "task_prompt_sha256": identities.get("task_prompt_sha256"),
                    "arm_effective_prompts": arm_prompts,
                }
            )
        ),
        "seeds": seeds,
        "execution_order": execution_order,
    }


def ensure_reproducibility(
    run_dir: Path, plan: Mapping[str, Any], *, plan_sha256: str | None = None
) -> dict[str, Any]:
    """Write reproducibility metadata once per run and return it."""
    path = measurement_dir(run_dir) / REPRODUCIBILITY_NAME
    if path.is_file():
        existing = _read_json(path)
        recorded = existing.get("plan_sha256")
        if plan_sha256 is not None and recorded not in (None, plan_sha256):
            raise MeasurementContractError(
                "existing reproducibility metadata belongs to a different run plan: "
                f"{recorded!r} != {plan_sha256!r}"
            )
        return existing
    value = collect_reproducibility(plan, plan_sha256=plan_sha256)
    _atomic_write_json(path, value)
    return value


@dataclass(frozen=True)
class EventSpan:
    """A reserved event identity used to link children before the parent lands."""

    event_id: str
    kind: str
    parent_event_id: str | None = None
    task_id: str | None = None
    agent_id: str | None = None
    attempt: int | None = None
    stage: str | None = None
    skill: str | None = None
    integration: str | None = None


class EventRecorder:
    """Append-only, thread-safe measurement event writer."""

    def __init__(
        self,
        run_dir: Path,
        *,
        experiment_id: str,
        run_id: str,
        clock=utc_now,
    ) -> None:
        if not experiment_id or not run_id:
            raise MeasurementContractError("event recorder requires experiment_id and run_id")
        self._directory = measurement_dir(run_dir)
        self._path = self._directory / EVENT_LOG_NAME
        self._experiment_id = str(experiment_id)
        self._run_id = str(run_id)
        self._clock = clock
        self._lock = threading.Lock()
        self._counter = self._existing_counter()
        self._session_events: list[dict[str, Any]] = []
        self._instrumentation: dict[str, Any] = {
            "event_count": 0,
            "event_bytes": 0,
            "write_seconds": 0.0,
            "by_kind": {},
        }

    @property
    def path(self) -> Path:
        return self._path

    def _existing_counter(self) -> int:
        if not self._path.is_file():
            return 0
        maximum = 0
        for line in self._path.read_text(encoding="utf-8").splitlines():
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            event_id = event.get("event_id") if isinstance(event, dict) else None
            if isinstance(event_id, str) and event_id.startswith("e-"):
                try:
                    maximum = max(maximum, int(event_id[2:]))
                except ValueError:
                    continue
        return maximum

    def session_events(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._session_events)

    def validate_session(self) -> list[dict[str, Any]]:
        """Validate that this session's events form a complete tree."""
        from .events import validate_event_tree

        return validate_event_tree(self.session_events())

    def instrumentation(self) -> dict[str, Any]:
        """Report the recorder's own time and storage cost for this session."""
        with self._lock:
            value = json.loads(json.dumps(self._instrumentation))
        value["schema"] = INSTRUMENTATION_SCHEMA
        value["write_seconds"] = round(value["write_seconds"], 9)
        for item in value["by_kind"].values():
            item["write_seconds"] = round(item["write_seconds"], 9)
        value["by_kind"] = dict(sorted(value["by_kind"].items()))
        value["observation_mode"] = "full"
        value["model_token_overhead"] = 0
        value["basis"] = (
            "the recorder makes no model calls; overhead is host time and storage for event capture"
        )
        value["limits"] = [
            "Write time includes serialization, file append, fsync on run/task/checkpoint events, and lock wait.",
            "Storage is the encoded JSONL bytes written by this session, excluding filesystem block overhead.",
        ]
        return value

    def span(
        self,
        kind: str,
        *,
        parent: EventSpan | str | None = None,
        task_id: str | None = None,
        agent_id: str | None = None,
        attempt: int | None = None,
        stage: str | None = None,
        skill: str | None = None,
        integration: str | None = None,
    ) -> EventSpan:
        from .events import EVENT_KINDS

        if kind not in EVENT_KINDS:
            raise MeasurementContractError(f"event kind is not recognized: {kind!r}")
        parent_id = parent.event_id if isinstance(parent, EventSpan) else parent
        with self._lock:
            self._counter += 1
            event_id = f"e-{self._counter:06d}"
        return EventSpan(
            event_id=event_id,
            kind=kind,
            parent_event_id=parent_id,
            task_id=task_id,
            agent_id=agent_id,
            attempt=attempt,
            stage=stage,
            skill=skill,
            integration=integration,
        )

    def record(
        self,
        span: EventSpan,
        *,
        started_at: str | None = None,
        ended_at: str | None = None,
        status: str = "completed",
        usage: Mapping[str, Any] | None = None,
        model: str | None = None,
        provider: str | None = None,
        tool_name: str | None = None,
        error_class: str | None = None,
        artifact_refs: list[str] | tuple[str, ...] = (),
    ) -> dict[str, Any]:
        event: dict[str, Any] = {
            "schema": EVENT_SCHEMA,
            "event_id": span.event_id,
            "parent_event_id": span.parent_event_id,
            "experiment_id": self._experiment_id,
            "run_id": self._run_id,
            "kind": span.kind,
            "started_at": started_at or self._clock(),
            "status": status,
        }
        if ended_at is not None:
            event["ended_at"] = ended_at
        if span.task_id is not None:
            event["task_id"] = span.task_id
        if span.agent_id is not None:
            event["agent_id"] = span.agent_id
        if span.attempt is not None:
            event["attempt"] = span.attempt
        if span.stage is not None:
            event["stage"] = span.stage
        if span.skill is not None:
            event["skill"] = span.skill
        if span.integration is not None:
            event["integration"] = span.integration
        if model:
            event["model"] = model
        if provider:
            event["provider"] = provider
        if tool_name:
            event["tool_name"] = tool_name
        if error_class:
            event["error_class"] = error_class
        if usage is not None:
            event.update(usage_fields(usage))
            event.update(cost_fields(usage))
        references = [str(item) for item in artifact_refs]
        if references:
            event["artifact_refs"] = references
        event = validate_event(event)
        line = json.dumps(event, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        encoded = (line + "\n").encode("utf-8")
        write_started = time.monotonic()
        with self._lock:
            self._directory.mkdir(parents=True, exist_ok=True)
            with self._path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
                handle.flush()
                if span.kind in {"run", "task", "checkpoint"}:
                    os.fsync(handle.fileno())
            self._session_events.append(event)
            elapsed = time.monotonic() - write_started
            self._instrumentation["event_count"] += 1
            self._instrumentation["event_bytes"] += len(encoded)
            self._instrumentation["write_seconds"] += elapsed
            by_kind = self._instrumentation["by_kind"].setdefault(
                span.kind, {"event_count": 0, "event_bytes": 0, "write_seconds": 0.0}
            )
            by_kind["event_count"] += 1
            by_kind["event_bytes"] += len(encoded)
            by_kind["write_seconds"] += elapsed
        return event

    def emit(self, kind: str, **fields: Any) -> dict[str, Any]:
        span_fields = {
            key: fields.pop(key)
            for key in ("parent", "task_id", "agent_id", "attempt", "stage", "skill", "integration")
            if key in fields
        }
        span = self.span(kind, **span_fields)
        return self.record(span, **fields)


def read_measurement_event_tree(run_dir: Path) -> list[dict[str, Any]]:
    """Read the event log and validate parent links, uniqueness and acyclicity."""
    from .events import validate_event_tree

    return validate_event_tree(read_measurement_events(run_dir))


def read_measurement_events(run_dir: Path) -> list[dict[str, Any]]:
    """Read and validate the append-only measurement event log."""
    path = measurement_dir(run_dir) / EVENT_LOG_NAME
    if not path.is_file():
        return []
    events = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError as exc:
            raise MeasurementContractError(
                f"measurement event line {number} is not JSON: {exc}"
            ) from exc
        events.append(validate_event(value))
    return events
