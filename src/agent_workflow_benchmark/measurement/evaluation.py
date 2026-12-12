"""Evaluator identity and independence for benchmark scores.

Every score records what kind of evaluator produced it and who that evaluator
is. A mechanism under test may contribute evidence, but it may never be the
only evaluator of its own contribution.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from .experiment import MeasurementContractError

SCORE_PROVENANCE_SCHEMA = "agent-workflow-benchmark/score-provenance/v1"
EVALUATION_CLASSES = ("deterministic", "rubric", "model_judge", "human")
EXPERIMENT_INDEPENDENCE_CLASSES = (*EVALUATION_CLASSES, "mixed")
_MECHANISM_KEYS = ("skills", "integrations", "mechanisms")


@dataclass(frozen=True)
class EvaluatorIdentity:
    """Who produced a score and how it was configured."""

    evaluator_id: str
    evaluator_class: str
    model: str | None = None
    prompt_sha256: str | None = None
    calibration_ref: str | None = None
    configuration: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.evaluator_id, str) or not self.evaluator_id.strip():
            raise MeasurementContractError("evaluator_id must be a non-empty string")
        if self.evaluator_class not in EVALUATION_CLASSES:
            raise MeasurementContractError(
                f"evaluator_class must be one of {', '.join(EVALUATION_CLASSES)}"
            )
        if self.evaluator_class == "model_judge" and not (
            isinstance(self.model, str) and self.model.strip()
        ):
            raise MeasurementContractError("a model judge requires a model identity")
        object.__setattr__(self, "configuration", dict(self.configuration or {}))

    def as_dict(self) -> dict[str, Any]:
        return {
            "evaluator_id": self.evaluator_id,
            "evaluator_class": self.evaluator_class,
            "model": self.model,
            "prompt_sha256": self.prompt_sha256,
            "calibration_ref": self.calibration_ref,
            "configuration": dict(self.configuration),
        }


@dataclass(frozen=True)
class ScoreProvenance:
    """One score with its subject and evaluator identity."""

    score_id: str
    subject: str
    evaluator: EvaluatorIdentity
    value: Any
    rubric_id: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.score_id, str) or not self.score_id.strip():
            raise MeasurementContractError("score_id must be a non-empty string")
        if not isinstance(self.subject, str) or not self.subject.strip():
            raise MeasurementContractError("score subject must be a non-empty string")
        if not isinstance(self.evaluator, EvaluatorIdentity):
            raise MeasurementContractError("score evaluator must be an EvaluatorIdentity")

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema": SCORE_PROVENANCE_SCHEMA,
            "score_id": self.score_id,
            "subject": self.subject,
            "rubric_id": self.rubric_id,
            "value": self.value,
            "evaluator": self.evaluator.as_dict(),
        }


def mechanism_evaluators(configuration: Mapping[str, Any]) -> set[str]:
    """Return identities supplied by the mechanism under test."""
    names: set[str] = set()
    harness = configuration.get("harness")
    if isinstance(harness, str) and harness:
        names.add(harness)
    for key in _MECHANISM_KEYS:
        values = configuration.get(key)
        if isinstance(values, str) and values:
            names.add(values)
        elif isinstance(values, Iterable) and not isinstance(values, (str, bytes, Mapping)):
            names.update(
                str(value) for value in values if isinstance(value, str) and value
            )
    return names


def validate_evaluator_independence(
    scores: Iterable[ScoreProvenance], configuration: Mapping[str, Any]
) -> list[ScoreProvenance]:
    """Reject any subject whose only scores come from the mechanism under test."""
    values = list(scores)
    mechanisms = mechanism_evaluators(configuration)
    grouped: dict[str, list[ScoreProvenance]] = {}
    for score in values:
        if not isinstance(score, ScoreProvenance):
            raise MeasurementContractError("scores must be ScoreProvenance values")
        grouped.setdefault(score.subject, []).append(score)
    for subject, subject_scores in grouped.items():
        evaluators = {score.evaluator.evaluator_id for score in subject_scores}
        if evaluators and evaluators <= mechanisms:
            raise MeasurementContractError(
                f"subject {subject!r} is scored only by the mechanism under test: "
                + ", ".join(sorted(evaluators))
            )
    return values
