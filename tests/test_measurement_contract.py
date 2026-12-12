from __future__ import annotations

import copy

import pytest

from agent_workflow_benchmark.measurement import (
    EXPERIMENT_SCHEMA,
    MeasurementContractError,
    UNAVAILABLE,
    canonical_json,
    experiment_identity,
    normalize_usage,
    validate_experiment_contract,
)


def contract() -> dict:
    return {
        "schema": EXPERIMENT_SCHEMA,
        "created_at": "2026-12-12T00:00:00Z",
        "hypothesis_id": "H1",
        "task": {
            "fixture_digest": "sha256:aaa",
            "source": "priority-picker-fast-v1",
            "requirements_digest": "sha256:bbb",
            "expected_artifacts": ["src/"],
            "oracle_ref": "oracle-1",
        },
        "environment": {
            "os": "linux",
            "arch": "x86_64",
            "python": "3.13",
            "container_image_digest": "sha256:ccc",
            "network_policy": "none",
        },
        "configuration": {
            "harness": "agent-workflow-benchmark",
            "harness_version": "0.6.9",
            "model": "model-a",
            "provider": "provider-a",
            "executor": "native",
            "permitted_capabilities": ["filesystem"],
            "skills": [],
            "orchestration_mode": "direct",
            "context_strategy": "native",
            "recovery_mode": "none",
        },
        "evaluation": {
            "rubric_id": "rubric-1",
            "deterministic_checks": ["tests-pass"],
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
            "tool_versions": {"python": "3.13"},
            "prompts_digest": "sha256:ddd",
            "seeds": [1],
            "execution_order": ["NATIVE"],
        },
        "evidence": {
            "raw_path": "raw/",
            "index_path": "index/",
            "retention_class": "standard",
        },
    }


def test_contract_validates_and_returns_copy():
    value = contract()
    result = validate_experiment_contract(value)
    assert result == value
    assert result is not value


def test_identity_is_stable_and_hex():
    first = experiment_identity(contract())
    second = experiment_identity(contract())
    assert first == second
    assert len(first) == 64
    int(first, 16)


def test_identity_is_key_order_independent():
    value = contract()
    reordered = dict(reversed(list(value.items())))
    assert experiment_identity(value) == experiment_identity(reordered)


@pytest.mark.parametrize(
    "path, replacement",
    [
        (("configuration", "model"), "model-b"),
        (("task", "fixture_digest"), "sha256:zzz"),
        (("reproducibility", "seeds"), [2]),
    ],
)
def test_identity_changes_with_content(path, replacement):
    base = contract()
    changed = copy.deepcopy(base)
    section, key = path
    changed[section][key] = replacement
    assert experiment_identity(base) != experiment_identity(changed)


def test_wrong_schema_rejected():
    value = contract()
    value["schema"] = "something/else"
    with pytest.raises(MeasurementContractError):
        validate_experiment_contract(value)


def test_missing_top_level_field_rejected():
    value = contract()
    del value["accounting"]
    with pytest.raises(MeasurementContractError):
        validate_experiment_contract(value)


def test_missing_section_field_rejected():
    value = contract()
    del value["task"]["fixture_digest"]
    with pytest.raises(MeasurementContractError):
        validate_experiment_contract(value)


def test_non_object_rejected():
    with pytest.raises(MeasurementContractError):
        validate_experiment_contract([])


def test_canonical_json_rejects_nan():
    with pytest.raises(MeasurementContractError):
        canonical_json({"value": float("nan")})


def test_normalize_usage_reports_unavailable_not_zero():
    result = normalize_usage({"input_tokens": 10, "output_tokens": 2})
    assert result["input_tokens"] == 10
    assert result["output_tokens"] == 2
    assert result["cached_input_tokens"] == UNAVAILABLE
    assert result["reasoning_tokens"] == UNAVAILABLE
    assert result["provider_total_tokens"] == UNAVAILABLE


def test_normalize_usage_preserves_measured_zero():
    result = normalize_usage({"input_tokens": 0, "output_tokens": 0, "total_tokens": 0})
    assert result["input_tokens"] == 0
    assert result["output_tokens"] == 0
    assert result["provider_total_tokens"] == 0


def test_normalize_usage_reads_nested_details():
    result = normalize_usage(
        {
            "prompt_tokens": 100,
            "completion_tokens": 20,
            "prompt_tokens_details": {"cached_tokens": 80},
            "completion_tokens_details": {"reasoning_tokens": 5},
            "total_tokens": 120,
        }
    )
    assert result == {
        "input_tokens": 100,
        "output_tokens": 20,
        "cached_input_tokens": 80,
        "reasoning_tokens": 5,
        "provider_total_tokens": 120,
    }


def test_normalize_usage_ignores_invalid_numbers():
    result = normalize_usage({"input_tokens": -1, "output_tokens": True})
    assert result["input_tokens"] == UNAVAILABLE
    assert result["output_tokens"] == UNAVAILABLE


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -1, True, 1.5])
def test_normalize_usage_rejects_invalid_token_values(bad):
    result = normalize_usage({"input_tokens": bad})
    assert result["input_tokens"] == UNAVAILABLE


def test_unknown_independence_class_rejected():
    value = contract()
    value["evaluation"]["independence_class"] = "vibes"
    with pytest.raises(MeasurementContractError):
        validate_experiment_contract(value)


def test_mixed_independence_class_accepted():
    value = contract()
    value["evaluation"]["independence_class"] = "mixed"
    assert validate_experiment_contract(value)["evaluation"]["independence_class"] == "mixed"
