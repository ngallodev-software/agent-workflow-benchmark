from __future__ import annotations

from typing import Any

from agent_workflow_benchmark.benchmarking.scoring import (
    _core_guardrails,
    contract_consumes_visual_evidence,
    publication_eligible,
    visual_capture_required,
)


def _contract(*evidence_references: str) -> dict[str, Any]:
    return {
        "dimensions": [
            {
                "id": "dimension",
                "checks": [
                    {
                        "id": f"check-{index}",
                        "evidence_reference": reference,
                    }
                    for index, reference in enumerate(evidence_references)
                ],
            }
        ]
    }


def _spec(*required: str) -> dict[str, Any]:
    return {"eligibility": {"required_guardrails": list(required)}}


def _plan() -> dict[str, Any]:
    return {
        "claim_level": "development",
        "policies": {
            "max_start_skew_seconds": 0.25,
            "human_assistance": "unassisted",
        },
        "executor": {
            "sandbox": {"adapter": "test", "verified_isolation": True},
        },
    }


def _pair() -> dict[str, Any]:
    return {
        "pair_id": "pair-1",
        "task_prompt_sha256": "task-digest",
        "arms": {
            "control_raw": {"arm_wrapper_sha256": "control-wrapper"},
            "workflow_full": {"arm_wrapper_sha256": "workflow-wrapper"},
        },
    }


def _pair_state() -> dict[str, Any]:
    return {"pair_start_skew_seconds": 0.01}


def _arm() -> dict[str, Any]:
    return {
        "arm": "workflow_full",
        "task_prompt_sha256": "task-digest",
        "arm_wrapper_sha256": "workflow-wrapper",
        "scope_violations": [],
        "assistance": "none",
        "usage": {"complete": True},
        "state": "completed",
    }


def _guardrail(guardrails: list[dict[str, Any]], id_: str) -> dict[str, Any]:
    return next(item for item in guardrails if item["id"] == id_)


def test_contract_without_visual_evidence_does_not_consume_capture() -> None:
    assert contract_consumes_visual_evidence(_contract("source:app", "filesystem:readme")) is False
    assert contract_consumes_visual_evidence(_contract()) is False


def test_contract_with_visual_evidence_consumes_capture() -> None:
    assert contract_consumes_visual_evidence(
        _contract("source:app", "visual:assessment.json#ui.live-app")
    ) is True


def test_legacy_spec_without_contract_keeps_the_declared_policy() -> None:
    assert contract_consumes_visual_evidence(None) is True
    assert visual_capture_required(True, None) is True
    assert visual_capture_required(False, None) is False


def test_visual_capture_requires_both_declaration_and_visual_scoring() -> None:
    visual = _contract("visual:assessment.json#ui.live-app")
    non_visual = _contract("source:app")
    assert visual_capture_required(True, visual) is True
    assert visual_capture_required(False, visual) is False
    assert visual_capture_required(True, non_visual) is False
    assert visual_capture_required(False, non_visual) is False


def test_missing_capture_without_visual_scoring_is_recorded_but_not_required() -> None:
    guardrails = _core_guardrails(
        _plan(),
        _pair(),
        _pair_state(),
        _arm(),
        None,
        _spec("visual_capture", "harness_integrity"),
        _contract("source:app"),
    )
    visual = _guardrail(guardrails, "visual_capture")
    assert visual["state"] == "fail"
    assert visual["required"] is False
    assert "not required" in visual["detail"]


def test_missing_capture_with_visual_scoring_stays_required() -> None:
    guardrails = _core_guardrails(
        _plan(),
        _pair(),
        _pair_state(),
        _arm(),
        None,
        _spec("visual_capture"),
        _contract("visual:assessment.json#ui.live-app"),
    )
    visual = _guardrail(guardrails, "visual_capture")
    assert visual["state"] == "fail"
    assert visual["required"] is True
    assert "not required" not in visual["detail"]


def test_complete_capture_without_visual_scoring_still_observes_pass() -> None:
    capture = {
        "state": "complete",
        "runtime_state": "development-verified",
    }
    guardrails = _core_guardrails(
        _plan(),
        _pair(),
        _pair_state(),
        _arm(),
        capture,
        _spec("visual_capture"),
        _contract("source:app"),
    )
    visual = _guardrail(guardrails, "visual_capture")
    assert visual["state"] == "pass"
    assert visual["required"] is False


def test_publication_eligibility_preserves_sandbox_requirement() -> None:
    assert publication_eligible(
        eligible=True,
        sandbox_verified=False,
        visual_required=False,
        capture=None,
    ) is False


def test_publication_eligibility_requires_publication_runtime_when_visual() -> None:
    development_capture = {"state": "complete", "runtime_state": "development-verified"}
    publication_capture = {"state": "complete", "runtime_state": "publication-verified"}
    kwargs = {"eligible": True, "sandbox_verified": True, "visual_required": True}
    assert publication_eligible(capture=None, **kwargs) is False
    assert publication_eligible(capture=development_capture, **kwargs) is False
    assert publication_eligible(capture=publication_capture, **kwargs) is True


def test_publication_eligibility_does_not_require_visuals_when_not_scored() -> None:
    assert publication_eligible(
        eligible=True,
        sandbox_verified=True,
        visual_required=False,
        capture=None,
    ) is True
