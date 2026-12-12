"""Semantic-decision adapters for JEV and SNAP.

Both adapters implement the measurement adapter contract (``prepare``,
``execute``, ``collect_events``) without making live calls in tests. JEV reuses
the benchmark's validated request executor; SNAP uses a small standard-library
client for the SubQ Decisions API.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from collections.abc import Mapping
from datetime import datetime, timezone
from math import isclose
from pathlib import Path
from typing import Any

from ..measurement.adapters import AdapterOutcome, EventDraft, PreparedInvocation, request_sha256
from ..measurement.experiment import MeasurementContractError
from ..measurement.recording import artifact_ref

SNAP_API = "https://api.subq.ai/v1"
SNAP_DEFAULT_MODEL = "subq-snap-latest"
SNAP_MAX_QUESTIONS = 256
SNAP_MAX_QUESTION_NAME = 100
SNAP_MAX_RETRIES = 2


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _probability(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 1


def _distribution(values: object, keys: object) -> bool:
    return (
        isinstance(values, Mapping)
        and values.keys() == keys
        and all(_probability(value) for value in values.values())
        and isclose(sum(values.values()), 1, abs_tol=0.001)
    )


def validate_snap_state(state: object) -> None:
    if not isinstance(state, (str, Mapping, list)):
        raise MeasurementContractError("SNAP state must be text, an object, or an array")


def validate_snap_questions(questions: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(questions, Mapping) or not 1 <= len(questions) <= SNAP_MAX_QUESTIONS:
        raise MeasurementContractError(
            f"SNAP questions must contain 1–{SNAP_MAX_QUESTIONS} named questions"
        )
    normalized: dict[str, Any] = {}
    for raw_name, raw_spec in questions.items():
        name = str(raw_name)
        if not name or len(name) > SNAP_MAX_QUESTION_NAME:
            raise MeasurementContractError(
                f"SNAP question names must be 1–{SNAP_MAX_QUESTION_NAME} characters"
            )
        if not isinstance(raw_spec, Mapping):
            raise MeasurementContractError(f"SNAP question {name!r} must be an object")
        instructions = raw_spec.get("instructions")
        if not isinstance(instructions, str) or not instructions.strip():
            raise MeasurementContractError(f"SNAP question {name!r} needs instructions")
        kind = raw_spec.get("type")
        criteria = raw_spec.get("criteria")
        if kind == "noul":
            if criteria is not None and (
                not isinstance(criteria, Mapping)
                or not set(criteria) <= {"true", "false"}
                or not all(isinstance(value, str) for value in criteria.values())
            ):
                raise MeasurementContractError(
                    f"SNAP question {name!r}: noul criteria may contain true/false descriptions"
                )
        elif kind == "choice":
            if (
                not isinstance(criteria, Mapping)
                or not 2 <= len(criteria) <= 10_000
                or not all(
                    isinstance(key, str) and key and (value is None or isinstance(value, str))
                    for key, value in criteria.items()
                )
            ):
                raise MeasurementContractError(
                    f"SNAP question {name!r}: choice criteria needs 2–10,000 named options"
                )
        elif kind == "score":
            if (
                not isinstance(criteria, list)
                or not 2 <= len(criteria) <= 10
                or not all(isinstance(level, str) and level.strip() for level in criteria)
            ):
                raise MeasurementContractError(
                    f"SNAP question {name!r}: score criteria needs 2–10 ordered levels"
                )
        else:
            raise MeasurementContractError(
                f"SNAP question {name!r}: type must be noul, choice, or score"
            )
        normalized[name] = dict(raw_spec)
    return normalized


def validate_snap_response(result: object, questions: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(result, Mapping):
        raise MeasurementContractError("SNAP response must be an object")
    answers = result.get("answers")
    if not isinstance(answers, Mapping):
        raise MeasurementContractError("SNAP response is missing the answers object")
    if answers.keys() != questions.keys():
        raise MeasurementContractError("SNAP answer names do not match the request")
    for name, question in questions.items():
        answer = answers[name]
        kind = question["type"]
        if not isinstance(answer, Mapping) or answer.get("type") != kind:
            raise MeasurementContractError(f"SNAP response is missing a valid {name} answer")
        value = answer.get(kind)
        if kind == "noul":
            valid = _probability(value)
        elif kind == "choice":
            options = question["criteria"]
            valid = (
                isinstance(value, str)
                and value in options
                and _distribution(answer.get("probabilities"), options.keys())
                and _probability(answer.get("confidence"))
            )
        else:
            levels = question["criteria"]
            legend = {str(index): label for index, label in enumerate(levels)}
            valid = (
                isinstance(value, (int, float))
                and not isinstance(value, bool)
                and 0 <= value <= len(levels) - 1
                and answer.get("legend") == legend
                and _distribution(answer.get("probabilities"), legend.keys())
                and _probability(answer.get("confidence"))
            )
        if not valid:
            raise MeasurementContractError(f"SNAP returned an invalid {kind} answer for {name}")
    return dict(result)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


def _retry_delay(retry_after: object, attempt: int) -> int:
    if retry_after:
        try:
            return min(max(int(str(retry_after)), 0), 30)
        except ValueError:
            return 2**attempt
    return 2**attempt


def _post_json(
    url: str,
    payload: Mapping[str, Any],
    *,
    api_key: str,
    timeout: float = 60,
    opener: urllib.request.OpenerDirector | None = None,
) -> Any:
    try:
        data = json.dumps(payload, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, RecursionError) as error:
        raise MeasurementContractError(
            "SNAP state and questions must contain JSON-compatible values"
        ) from error
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    selected = opener or urllib.request.build_opener(_NoRedirect())
    for attempt in range(SNAP_MAX_RETRIES + 1):
        request = urllib.request.Request(url, data=data, headers=headers, method="POST")
        try:
            with selected.open(request, timeout=timeout) as response:
                return json.loads(response.read())
        except urllib.error.HTTPError as error:
            with error:
                retry_after = error.headers.get("Retry-After") if error.headers else None
            if (error.code == 429 or 500 <= error.code <= 599) and attempt < SNAP_MAX_RETRIES:
                time.sleep(_retry_delay(retry_after, attempt))
                continue
            raise RuntimeError(f"SubQ HTTP {error.code}") from None
        except urllib.error.URLError as error:
            raise RuntimeError(
                f"SubQ connection failed ({type(error.reason).__name__})"
            ) from None
        except (ValueError, RecursionError):
            raise RuntimeError("SubQ returned invalid JSON") from None
    raise RuntimeError("SubQ request failed after retries")


def snap_decide(
    state: Any,
    questions: Mapping[str, Any],
    *,
    model: str = SNAP_DEFAULT_MODEL,
    api_key: str | None = None,
    timeout: float = 60,
    transport: Any | None = None,
    opener: urllib.request.OpenerDirector | None = None,
) -> dict[str, Any]:
    """Run one SNAP decision, validating both the request and the response."""
    validate_snap_state(state)
    normalized = validate_snap_questions(questions)
    if not isinstance(model, str) or not model.strip():
        raise MeasurementContractError("SNAP model must be a non-empty model ID")
    payload = {"model": model, "state": state, "questions": normalized}
    if transport is not None:
        result = transport(payload)
    else:
        key = api_key or os.environ.get("SUBQ_API_KEY")
        if not key:
            raise RuntimeError("Set SUBQ_API_KEY in the environment")
        result = _post_json(
            f"{SNAP_API}/systemone", payload, api_key=key, timeout=timeout, opener=opener
        )
    return validate_snap_response(result, normalized)


def _decision_event(
    prepared: PreparedInvocation,
    outcome: AdapterOutcome,
    *,
    skill: str,
    integration: str,
    provider: str | None,
) -> EventDraft:
    return EventDraft(
        kind="model_call",
        status=outcome.status,
        started_at=outcome.started_at,
        ended_at=outcome.ended_at,
        usage=outcome.usage,
        model=outcome.model or prepared.model,
        provider=provider,
        error_class=outcome.error_class,
        skill=skill,
        integration=integration,
        artifact_refs=outcome.artifact_refs,
    )


class JevDecisionAdapter:
    """JEV adapter over the benchmark's validated request executor."""

    name = "jev"
    harness = "skill-assisted"

    def __init__(self, *, executor: Any | None = None, clock: Any | None = None, receipt_path: Path | None = None):
        self._executor = executor
        self._clock = clock or _utc_now
        self._receipt_path = receipt_path

    def _execute(self, **kwargs: Any) -> Mapping[str, Any]:
        if self._executor is not None:
            return self._executor(**kwargs)
        from .agentic_jev import execute_jev_request

        return execute_jev_request(**kwargs)

    def prepare(
        self,
        *,
        state: Any,
        questions: Mapping[str, Any],
        model: str | None = None,
        mechanism: Mapping[str, Any] | None = None,
    ) -> PreparedInvocation:
        if not isinstance(state, Mapping):
            raise MeasurementContractError("JEV state must be an object")
        if not isinstance(questions, Mapping) or not questions:
            raise MeasurementContractError("JEV requires at least one question")
        normalized = {str(name): dict(spec) if isinstance(spec, Mapping) else spec for name, spec in questions.items()}
        payload = {"state": dict(state), "questions": normalized, "model": model}
        return PreparedInvocation(
            adapter=self.name,
            harness=self.harness,
            model=model,
            state=dict(state),
            questions=normalized,
            request_sha256=request_sha256(payload),
            prepared_at=self._clock(),
            mechanism=dict(mechanism or {}),
        )

    def _receipt_refs(self) -> tuple[str, ...]:
        if self._receipt_path is not None and Path(self._receipt_path).is_file():
            return (artifact_ref(Path(self._receipt_path)),)
        return ()

    def execute(self, prepared: PreparedInvocation) -> AdapterOutcome:
        started_at = self._clock()
        try:
            result = self._execute(
                state=prepared.state,
                questions=prepared.questions,
                model=prepared.model,
                receipt_path=self._receipt_path,
            )
        except Exception as error:  # adapter boundary: record, do not leak credentials
            return AdapterOutcome(
                status="failed",
                started_at=started_at,
                ended_at=self._clock(),
                error_class=type(error).__name__,
                model=prepared.model,
                artifact_refs=self._receipt_refs(),
            )
        answers = result.get("answers") if isinstance(result, Mapping) else None
        usage = result.get("usage") if isinstance(result, Mapping) else None
        return AdapterOutcome(
            status="completed",
            started_at=started_at,
            ended_at=self._clock(),
            answers=dict(answers) if isinstance(answers, Mapping) else None,
            usage=dict(usage) if isinstance(usage, Mapping) else None,
            request_id=(
                str(result.get("request_id"))
                if isinstance(result, Mapping) and result.get("request_id")
                else None
            ),
            model=(
                str(result.get("model"))
                if isinstance(result, Mapping) and result.get("model")
                else prepared.model
            ),
            mechanism={
                "request_sha256": result.get("request_sha256") if isinstance(result, Mapping) else None,
                "duration_ms": result.get("duration_ms") if isinstance(result, Mapping) else None,
                **dict(prepared.mechanism),
            },
            artifact_refs=self._receipt_refs(),
        )

    def collect_events(
        self, prepared: PreparedInvocation, outcome: AdapterOutcome
    ) -> list[EventDraft]:
        return [
            _decision_event(
                prepared,
                outcome,
                skill="jev-decision-support",
                integration="typesafe",
                provider=None,
            )
        ]


class SnapDecisionAdapter:
    """SNAP adapter over the standard-library Decisions API client."""

    name = "snap"
    harness = "skill-assisted"

    def __init__(self, *, decide: Any | None = None, clock: Any | None = None):
        self._decide = decide
        self._clock = clock or _utc_now

    def prepare(
        self,
        *,
        state: Any,
        questions: Mapping[str, Any],
        model: str | None = None,
        mechanism: Mapping[str, Any] | None = None,
    ) -> PreparedInvocation:
        validate_snap_state(state)
        normalized = validate_snap_questions(questions)
        selected_model = model or SNAP_DEFAULT_MODEL
        payload = {"state": state, "questions": normalized, "model": selected_model}
        return PreparedInvocation(
            adapter=self.name,
            harness=self.harness,
            model=selected_model,
            state=state,
            questions=normalized,
            request_sha256=request_sha256(payload),
            prepared_at=self._clock(),
            mechanism=dict(mechanism or {}),
        )

    def execute(self, prepared: PreparedInvocation) -> AdapterOutcome:
        started_at = self._clock()
        try:
            if self._decide is not None:
                result = self._decide(
                    state=prepared.state,
                    questions=prepared.questions,
                    model=prepared.model,
                )
            else:
                result = snap_decide(
                    prepared.state, prepared.questions, model=str(prepared.model)
                )
        except Exception as error:  # adapter boundary: record, do not leak credentials
            return AdapterOutcome(
                status="failed",
                started_at=started_at,
                ended_at=self._clock(),
                error_class=type(error).__name__,
                model=prepared.model,
            )
        answers = result.get("answers") if isinstance(result, Mapping) else None
        usage = result.get("usage") if isinstance(result, Mapping) else None
        return AdapterOutcome(
            status="completed",
            started_at=started_at,
            ended_at=self._clock(),
            answers=dict(answers) if isinstance(answers, Mapping) else None,
            usage=dict(usage) if isinstance(usage, Mapping) else None,
            request_id=(
                str(result.get("id") or result.get("request_id"))
                if isinstance(result, Mapping) and (result.get("id") or result.get("request_id"))
                else None
            ),
            model=(
                str(result.get("model"))
                if isinstance(result, Mapping) and result.get("model")
                else prepared.model
            ),
            mechanism={
                "response_model": result.get("model") if isinstance(result, Mapping) else None,
                **dict(prepared.mechanism),
            },
        )

    def collect_events(
        self, prepared: PreparedInvocation, outcome: AdapterOutcome
    ) -> list[EventDraft]:
        return [
            _decision_event(
                prepared,
                outcome,
                skill="subq-snap",
                integration="subq",
                provider="subq",
            )
        ]
