from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent_workflow_benchmark.measurement.judging import (
    CALIBRATION_SCHEMA,
    blind_arms,
    evaluate_judge,
    validate_calibration,
    write_calibration_evidence,
)
from agent_workflow_benchmark.measurement.experiment import MeasurementContractError

PROMPT = "a" * 64


def calibration(judge, *, threshold: float = 0.5):
    return evaluate_judge(
        [("case-a", "yes"), ("case-b", "no"), ("case-c", "yes")],
        judge,
        judge_id="judge-1",
        model="judge-model",
        prompt_sha256=PROMPT,
        threshold=threshold,
    )


def test_blinding_is_deterministic_and_reversible():
    first = blind_arms(["workflow_full", "control_raw"], seed="seed-1")
    second = blind_arms(["control_raw", "workflow_full"], seed="seed-1")
    assert first.assignments == second.assignments
    assert sorted(first.assignments.values()) == ["arm-01", "arm-02"]
    for arm, label in first.assignments.items():
        assert first.unblind(label) == arm


def test_blinding_commitment_hides_assignment_until_revealed():
    value = blind_arms(["a", "b"], seed="seed-1")
    hidden = value.as_dict()
    assert hidden["schema"] == "agent-workflow-benchmark/judge-blinding/v1"
    assert "assignments" not in hidden
    assert hidden["commitment_sha256"] == value.commitment_sha256
    assert value.as_dict(reveal=True)["assignments"] == dict(value.assignments)


def test_blinding_changes_with_seed():
    first = blind_arms(["a", "b", "c"], seed="seed-1")
    second = blind_arms(["a", "b", "c"], seed="seed-2")
    assert first.assignments != second.assignments


def test_blinding_rejects_duplicates():
    with pytest.raises(MeasurementContractError):
        blind_arms(["a", "a"], seed="seed-1")


def test_blinding_rejects_unknown_label():
    value = blind_arms(["a"], seed="seed-1")
    with pytest.raises(MeasurementContractError):
        value.unblind("arm-99")


def test_evaluate_judge_measures_agreement_and_per_label():
    answers = {"case-a": "yes", "case-b": None, "case-c": "yes"}
    value = calibration(lambda case_id: answers[case_id])
    assert value.agreement == pytest.approx(2 / 3)
    assert value.meets_threshold is True
    assert value.per_label() == {
        "no": {"expected": 1, "correct": 0},
        "yes": {"expected": 2, "correct": 2},
    }
    assert value.as_dict()["schema"] == CALIBRATION_SCHEMA


def test_abstention_counts_as_incorrect():
    value = calibration(lambda case_id: None, threshold=0.1)
    assert value.agreement == 0.0
    assert value.meets_threshold is False


def test_validate_calibration_rejects_below_threshold():
    value = calibration(lambda case_id: "yes", threshold=0.9)
    with pytest.raises(MeasurementContractError):
        validate_calibration(value)


def test_validate_calibration_rejects_single_label():
    value = calibration(lambda case_id: "yes", threshold=0.5)
    single = evaluate_judge(
        [("case-a", "yes")],
        lambda case_id: "yes",
        judge_id="judge-1",
        model="judge-model",
        prompt_sha256=PROMPT,
        threshold=0.5,
    )
    with pytest.raises(MeasurementContractError):
        validate_calibration(single)
    assert validate_calibration(value) is value


def test_validate_calibration_rejects_too_few_cases():
    value = calibration(lambda case_id: "yes", threshold=0.5)
    with pytest.raises(MeasurementContractError):
        validate_calibration(value, minimum_cases=10)


def test_calibration_requires_model_and_prompt_digest():
    with pytest.raises(MeasurementContractError):
        evaluate_judge(
            [("case-a", "yes")],
            lambda case_id: "yes",
            judge_id="judge-1",
            model="",
            prompt_sha256=PROMPT,
            threshold=0.5,
        )
    with pytest.raises(MeasurementContractError):
        evaluate_judge(
            [("case-a", "yes")],
            lambda case_id: "yes",
            judge_id="judge-1",
            model="judge-model",
            prompt_sha256="short",
            threshold=0.5,
        )


def test_calibration_evidence_is_stored(tmp_path: Path):
    value = calibration(lambda case_id: "yes")
    path = write_calibration_evidence(tmp_path / "calibration.json", value)
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert stored["schema"] == CALIBRATION_SCHEMA
    assert stored["judge_id"] == "judge-1"
    assert stored["agreement"] == pytest.approx(2 / 3)
