"""Model-judge blinding and calibration evidence.

A judge sees anonymized arm labels and its agreement is measured against
labeled cases before it can be used. The blinding commitment can be verified
without revealing the arm mapping.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .experiment import MeasurementContractError, canonical_json

CALIBRATION_SCHEMA = "agent-workflow-benchmark/judge-calibration/v1"
BLINDING_SCHEMA = "agent-workflow-benchmark/judge-blinding/v1"


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class BlindingMap:
    """Deterministic arm-to-label assignment with a verifiable commitment."""

    assignments: Mapping[str, str]
    seed_sha256: str

    def __post_init__(self) -> None:
        mapping = dict(self.assignments)
        if len(set(mapping.values())) != len(mapping):
            raise MeasurementContractError("blinding labels must be unique")
        object.__setattr__(self, "assignments", mapping)

    @property
    def commitment_sha256(self) -> str:
        return _sha256_text(canonical_json(dict(sorted(self.assignments.items()))))

    def label(self, arm: str) -> str:
        try:
            return self.assignments[arm]
        except KeyError as exc:
            raise MeasurementContractError(f"arm is not blinded: {arm!r}") from exc

    def unblind(self, label: str) -> str:
        for arm, assigned in self.assignments.items():
            if assigned == label:
                return arm
        raise MeasurementContractError(f"unknown blinding label: {label!r}")

    def as_dict(self, *, reveal: bool = False) -> dict[str, Any]:
        value: dict[str, Any] = {
            "schema": BLINDING_SCHEMA,
            "commitment_sha256": self.commitment_sha256,
            "seed_sha256": self.seed_sha256,
            "labels": sorted(self.assignments.values()),
        }
        if reveal:
            value["assignments"] = dict(sorted(self.assignments.items()))
        return value


def blind_arms(arm_ids: Iterable[str], *, seed: str) -> BlindingMap:
    """Assign stable anonymous labels to arms in a seed-dependent order."""
    arms = sorted(str(arm) for arm in arm_ids)
    if not arms or any(not arm for arm in arms):
        raise MeasurementContractError("blinding requires at least one non-empty arm id")
    if len(set(arms)) != len(arms):
        raise MeasurementContractError("arm ids must be unique for blinding")
    ordered = sorted(arms, key=lambda arm: _sha256_text(f"{seed}:{arm}"))
    width = max(2, len(str(len(ordered))))
    assignments = {
        arm: f"arm-{index:0{width}d}" for index, arm in enumerate(ordered, start=1)
    }
    return BlindingMap(assignments=assignments, seed_sha256=_sha256_text(seed))


@dataclass(frozen=True)
class CalibrationCase:
    """One labeled case and the judge's observed answer."""

    case_id: str
    expected: str
    predicted: str | None = None
    score: float | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.case_id, str) or not self.case_id.strip():
            raise MeasurementContractError("calibration case_id must be non-empty")
        if not isinstance(self.expected, str) or not self.expected.strip():
            raise MeasurementContractError("calibration expected label must be non-empty")
        if self.predicted is not None and (
            not isinstance(self.predicted, str) or not self.predicted.strip()
        ):
            raise MeasurementContractError("calibration predicted label must be text or null")

    @property
    def correct(self) -> bool:
        return self.predicted == self.expected

    def as_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "expected": self.expected,
            "predicted": self.predicted,
            "correct": self.correct,
            "score": self.score,
        }


@dataclass(frozen=True)
class JudgeCalibration:
    """Identity and measured agreement of one judge configuration."""

    judge_id: str
    model: str
    prompt_sha256: str
    threshold: float
    cases: tuple[CalibrationCase, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.judge_id, str) or not self.judge_id.strip():
            raise MeasurementContractError("judge_id must be non-empty")
        if not isinstance(self.model, str) or not self.model.strip():
            raise MeasurementContractError("a calibrated judge requires a model identity")
        if not isinstance(self.prompt_sha256, str) or len(self.prompt_sha256) != 64:
            raise MeasurementContractError("judge prompt_sha256 must be a 64-character digest")
        if not 0 <= float(self.threshold) <= 1:
            raise MeasurementContractError("calibration threshold must be between 0 and 1")
        if not self.cases:
            raise MeasurementContractError("calibration requires labeled cases")

    @property
    def agreement(self) -> float:
        return sum(1 for case in self.cases if case.correct) / len(self.cases)

    @property
    def meets_threshold(self) -> bool:
        return self.agreement >= float(self.threshold)

    def expected_labels(self) -> set[str]:
        return {case.expected for case in self.cases}

    def per_label(self) -> dict[str, dict[str, int]]:
        value: dict[str, dict[str, int]] = {}
        for case in self.cases:
            item = value.setdefault(case.expected, {"expected": 0, "correct": 0})
            item["expected"] += 1
            if case.correct:
                item["correct"] += 1
        return dict(sorted(value.items()))

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema": CALIBRATION_SCHEMA,
            "judge_id": self.judge_id,
            "model": self.model,
            "prompt_sha256": self.prompt_sha256,
            "threshold": self.threshold,
            "cases": [case.as_dict() for case in self.cases],
            "agreement": round(self.agreement, 6),
            "meets_threshold": self.meets_threshold,
            "per_label": self.per_label(),
        }


def evaluate_judge(
    cases: Iterable[tuple[str, str]],
    judge: Callable[[str], str | None],
    *,
    judge_id: str,
    model: str,
    prompt_sha256: str,
    threshold: float,
) -> JudgeCalibration:
    """Score a judge against ``(case_id, expected)`` pairs."""
    observed = [
        CalibrationCase(case_id=str(case_id), expected=str(expected), predicted=judge(case_id))
        for case_id, expected in cases
    ]
    return JudgeCalibration(
        judge_id=judge_id,
        model=model,
        prompt_sha256=prompt_sha256,
        threshold=threshold,
        cases=tuple(observed),
    )


def validate_calibration(
    calibration: JudgeCalibration, *, minimum_cases: int = 2
) -> JudgeCalibration:
    """Reject a judge that is too thinly calibrated or below its declared bar."""
    if len(calibration.cases) < minimum_cases:
        raise MeasurementContractError(
            f"calibration needs at least {minimum_cases} cases, got {len(calibration.cases)}"
        )
    if len(calibration.expected_labels()) < 2:
        raise MeasurementContractError("calibration needs at least two expected labels")
    if not calibration.meets_threshold:
        raise MeasurementContractError(
            f"judge agreement {calibration.agreement:.3f} is below the declared "
            f"threshold {calibration.threshold:.3f}"
        )
    return calibration


def write_calibration_evidence(path: Path, calibration: JudgeCalibration) -> Path:
    """Store calibration evidence as canonical JSON."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(calibration.as_dict(), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return path
