"""Harness adapter interface and event drafts.

An adapter implements one side of the experiment contract: it prepares an
invocation, executes it, and collects observed events. The measurement
contract does not import the harness under test; adapters are the only
integration point.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from .experiment import canonical_json

ADAPTER_SCHEMA = "agent-workflow-benchmark/adapter-invocation/v1"
EVENT_DRAFT_SCHEMA = "agent-workflow-benchmark/event-draft/v1"


def request_sha256(value: object) -> str:
    """Return the canonical SHA-256 of an adapter request payload."""
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class PreparedInvocation:
    """A validated, hashable request ready for one adapter execution."""

    adapter: str
    harness: str
    model: str | None
    state: Any
    questions: dict[str, Any]
    request_sha256: str
    prepared_at: str
    mechanism: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema": ADAPTER_SCHEMA,
            "adapter": self.adapter,
            "harness": self.harness,
            "model": self.model,
            "state_sha256": request_sha256(self.state),
            "questions_sha256": request_sha256(self.questions),
            "request_sha256": self.request_sha256,
            "prepared_at": self.prepared_at,
            "mechanism": dict(self.mechanism),
        }


@dataclass(frozen=True)
class AdapterOutcome:
    """Observed result of one adapter execution."""

    status: str
    started_at: str | None = None
    ended_at: str | None = None
    answers: Mapping[str, Any] | None = None
    usage: Mapping[str, Any] | None = None
    error_class: str | None = None
    request_id: str | None = None
    model: str | None = None
    mechanism: Mapping[str, Any] = field(default_factory=dict)
    artifact_refs: tuple[str, ...] = ()


@dataclass(frozen=True)
class EventDraft:
    """One event an adapter observed, before the recorder assigns ids."""

    kind: str
    status: str
    started_at: str | None = None
    ended_at: str | None = None
    usage: Mapping[str, Any] | None = None
    model: str | None = None
    provider: str | None = None
    tool_name: str | None = None
    error_class: str | None = None
    stage: str | None = None
    skill: str | None = None
    integration: str | None = None
    artifact_refs: tuple[str, ...] = ()


@runtime_checkable
class Adapter(Protocol):
    """One integration side of the experiment contract."""

    name: str
    harness: str

    def prepare(
        self,
        *,
        state: Any,
        questions: Mapping[str, Any],
        model: str | None = None,
        mechanism: Mapping[str, Any] | None = None,
    ) -> PreparedInvocation: ...

    def execute(self, prepared: PreparedInvocation) -> AdapterOutcome: ...

    def collect_events(
        self, prepared: PreparedInvocation, outcome: AdapterOutcome
    ) -> list[EventDraft]: ...


def record_events(
    recorder: Any, parent: Any, drafts: Iterable[EventDraft]
) -> list[dict[str, Any]]:
    """Write adapter event drafts through an ``EventRecorder``."""
    recorded = []
    for draft in drafts:
        span = recorder.span(
            draft.kind,
            parent=parent,
            stage=draft.stage,
            skill=draft.skill,
            integration=draft.integration,
        )
        recorded.append(
            recorder.record(
                span,
                started_at=draft.started_at,
                ended_at=draft.ended_at,
                status=draft.status,
                usage=draft.usage,
                model=draft.model,
                provider=draft.provider,
                tool_name=draft.tool_name,
                error_class=draft.error_class,
                artifact_refs=draft.artifact_refs,
            )
        )
    return recorded
