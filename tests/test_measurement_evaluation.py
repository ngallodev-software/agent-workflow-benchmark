from __future__ import annotations

import pytest

from agent_workflow_benchmark.measurement import (
    EvaluatorIdentity,
    ScoreProvenance,
    mechanism_evaluators,
    validate_evaluator_independence,
)
from agent_workflow_benchmark.measurement.experiment import MeasurementContractError


def evaluator(evaluator_id: str = "tests", evaluator_class: str = "deterministic", **extra):
    return EvaluatorIdentity(
        evaluator_id=evaluator_id, evaluator_class=evaluator_class, **extra
    )


def score(
    *,
    subject: str = "arm-a",
    evaluator_id: str = "tests",
    evaluator_class: str = "deterministic",
    score_id: str = "s1",
    **extra,
) -> ScoreProvenance:
    return ScoreProvenance(
        score_id=score_id,
        subject=subject,
        evaluator=evaluator(evaluator_id, evaluator_class, **extra),
        value=1,
    )


def configuration() -> dict:
    return {
        "harness": "agent-workflow",
        "skills": ["jev-decision-support"],
        "integrations": ["typesafe"],
    }


def test_score_provenance_round_trip():
    value = score().as_dict()
    assert value["schema"] == "agent-workflow-benchmark/score-provenance/v1"
    assert value["subject"] == "arm-a"
    assert value["evaluator"]["evaluator_class"] == "deterministic"


def test_unknown_evaluator_class_rejected():
    with pytest.raises(MeasurementContractError):
        EvaluatorIdentity(evaluator_id="x", evaluator_class="vibes")


def test_model_judge_requires_model_identity():
    with pytest.raises(MeasurementContractError):
        EvaluatorIdentity(evaluator_id="judge", evaluator_class="model_judge")


def test_model_judge_records_configuration():
    value = EvaluatorIdentity(
        evaluator_id="judge",
        evaluator_class="model_judge",
        model="judge-model",
        prompt_sha256="a" * 64,
        configuration={"temperature": 0},
    ).as_dict()
    assert value["model"] == "judge-model"
    assert value["configuration"] == {"temperature": 0}


def test_mechanism_evaluators_collects_harness_skills_and_integrations():
    assert mechanism_evaluators(configuration()) == {
        "agent-workflow",
        "jev-decision-support",
        "typesafe",
    }


def test_self_evaluation_as_only_score_rejected():
    with pytest.raises(MeasurementContractError):
        validate_evaluator_independence(
            [score(evaluator_id="jev-decision-support")], configuration()
        )


def test_self_evaluation_with_independent_score_accepted():
    scores = [
        score(score_id="s1", evaluator_id="jev-decision-support"),
        score(score_id="s2", evaluator_id="tests"),
    ]
    assert validate_evaluator_independence(scores, configuration()) == scores


def test_each_subject_needs_an_independent_evaluator():
    scores = [
        score(subject="jev-arm", score_id="s1", evaluator_id="jev-decision-support"),
        score(subject="snap-arm", score_id="s2", evaluator_id="tests"),
    ]
    with pytest.raises(MeasurementContractError):
        validate_evaluator_independence(scores, configuration())


def test_no_scores_is_accepted():
    assert validate_evaluator_independence([], configuration()) == []
