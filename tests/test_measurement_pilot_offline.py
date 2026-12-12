from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent_workflow_benchmark.benchmarking.semantic_adapters import SnapDecisionAdapter
from agent_workflow_benchmark.measurement import (
    EXPERIMENT_SCHEMA,
    EvaluatorIdentity,
    EventRecorder,
    ScoreProvenance,
    attribution_report,
    create_study,
    derive_aggregates,
    experiment_identity,
    read_measurement_event_tree,
    record_events,
    validate_evaluator_independence,
    validate_experiment_contract,
    verify_manifest,
    verify_reports,
    write_manifest,
)
from agent_workflow_benchmark.measurement.experiment import MeasurementContractError
from agent_workflow_benchmark.measurement.recording import measurement_dir

QUESTIONS = {
    "needs_review": {
        "type": "noul",
        "instructions": "Does this change need human review?",
        "criteria": {"true": "risky change", "false": "routine change"},
    }
}


def experiment_contract() -> dict:
    return {
        "schema": EXPERIMENT_SCHEMA,
        "created_at": "2026-12-12T00:00:00Z",
        "hypothesis_id": "PILOT-OFFLINE",
        "task": {
            "fixture_digest": "sha256:fixture",
            "source": "pilot-fixture",
            "requirements_digest": "sha256:requirements",
            "expected_artifacts": ["src/"],
        },
        "environment": {
            "os": "linux",
            "arch": "x86_64",
            "python": "3.12",
            "network_policy": "none",
        },
        "configuration": {
            "harness": "agent-workflow-benchmark",
            "harness_version": "0.6.9",
            "model": "subq-snap-1.3",
            "provider": "subq",
            "executor": "snap",
            "permitted_capabilities": ["filesystem"],
            "skills": ["subq-snap"],
            "orchestration_mode": "direct",
            "context_strategy": "neutral-state",
            "recovery_mode": "none",
        },
        "evaluation": {
            "rubric_id": "pilot-rubric",
            "deterministic_checks": ["answer-shape"],
            "judge_config": {},
            "independence_class": "deterministic",
        },
        "accounting": {
            "method": "provider-usage",
            "pricing_snapshot": {"source": "provider", "date": "2026-12-12"},
            "unavailable_fields": ["reasoning_tokens"],
        },
        "reproducibility": {
            "source_commits": {"agent-workflow": "068ca99"},
            "tool_versions": {"python": "3.12"},
            "prompts_digest": "sha256:prompts",
            "seeds": ["pilot-seed"],
            "execution_order": ["control_raw", "workflow_full"],
        },
        "evidence": {
            "raw_path": "raw/",
            "index_path": "index/",
            "retention_class": "standard",
        },
    }


def fake_snap(*, state, questions, model):
    arm = state["arm"]
    name = next(iter(questions))
    treatment = arm == "workflow_full"
    return {
        "id": f"resp-{arm}",
        "model": model,
        "answers": {name: {"type": "noul", "noul": 0.75 if treatment else 0.5}},
        "usage": {
            "input_tokens": 10 if treatment else 6,
            "output_tokens": 2,
            "provider_total_tokens": 12 if treatment else 8,
        },
    }


def test_offline_pilot_contract_end_to_end(tmp_path: Path):
    contract = validate_experiment_contract(experiment_contract())
    experiment_id = experiment_identity(contract)
    study = tmp_path / "pilot-study"
    create_study(study, contract)
    run_dir = study / "raw"
    recorder = EventRecorder(study / "raw", experiment_id=experiment_id, run_id="pilot-run-1")
    run_span = recorder.span("run")

    for arm in ("control_raw", "workflow_full"):
        task_span = recorder.span("task", parent=run_span, task_id=arm)
        agent_span = recorder.span("agent", parent=task_span, agent_id=arm)
        adapter = SnapDecisionAdapter(decide=fake_snap)
        prepared = adapter.prepare(
            state={"arm": arm}, questions=QUESTIONS, model="subq-snap-1.3"
        )
        outcome = adapter.execute(prepared)
        assert outcome.status == "completed"
        record_events(recorder, agent_span, adapter.collect_events(prepared, outcome))
        recorder.record(
            agent_span,
            started_at="2026-12-12T00:00:00Z",
            ended_at="2026-12-12T00:00:02Z",
        )
        recorder.record(
            task_span,
            started_at="2026-12-12T00:00:00Z",
            ended_at="2026-12-12T00:00:02Z",
        )
    recorder.record(
        run_span, started_at="2026-12-12T00:00:00Z", ended_at="2026-12-12T00:00:05Z"
    )
    recorder.validate_session()

    events = read_measurement_event_tree(run_dir)
    aggregates = derive_aggregates(events)
    assert aggregates["tokens"]["input_tokens"]["available_sum"] == 16
    assert aggregates["tokens"]["output_tokens"]["available_sum"] == 4
    report = attribution_report(events)
    assert set(report["dimensions"]["agent"]) == {"control_raw", "workflow_full"}
    assert report["experiment_ids"] == [experiment_id]

    scores = [
        ScoreProvenance(
            score_id="score-treatment-answer",
            subject="workflow_full",
            evaluator=EvaluatorIdentity(
                evaluator_id="subq-snap", evaluator_class="deterministic"
            ),
            value=0.75,
        ),
        ScoreProvenance(
            score_id="score-treatment-tests",
            subject="workflow_full",
            evaluator=EvaluatorIdentity(evaluator_id="pytest", evaluator_class="deterministic"),
            value=True,
        ),
    ]
    configuration = {"harness": "agent-workflow-benchmark", "skills": ["subq-snap"]}
    validate_evaluator_independence(scores, configuration)
    with pytest.raises(MeasurementContractError):
        validate_evaluator_independence([scores[0]], configuration)

    directory = measurement_dir(run_dir)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "aggregates.json").write_text(json.dumps(aggregates), encoding="utf-8")
    (directory / "attribution.json").write_text(json.dumps(report), encoding="utf-8")
    assert verify_reports(run_dir)["valid"] is True

    write_manifest(study)
    assert verify_manifest(study)["valid"] is True
    with pytest.raises(MeasurementContractError):
        create_study(study, contract)
