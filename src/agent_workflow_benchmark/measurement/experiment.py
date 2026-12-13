"""Experiment identity and usage normalization for the measurement foundation.

This module deliberately imports nothing from ``agent_workflow``. The harness
must keep working if the runtime under test is rewritten; the stable contract is
the data shape defined here and in ``schemas/experiment-v1.schema.json``.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping
from typing import Any

EXPERIMENT_SCHEMA = "agent-workflow-benchmark/experiment/v1"
UNAVAILABLE = "unavailable"

REQUIRED_TOP_LEVEL = (
    "schema",
    "created_at",
    "hypothesis_id",
    "task",
    "environment",
    "configuration",
    "evaluation",
    "accounting",
    "reproducibility",
    "evidence",
)

REQUIRED_SECTIONS: dict[str, tuple[str, ...]] = {
    "task": ("fixture_digest", "source", "requirements_digest", "expected_artifacts"),
    "environment": ("os", "arch", "python", "network_policy"),
    "configuration": (
        "harness",
        "harness_version",
        "model",
        "provider",
        "executor",
        "permitted_capabilities",
        "skills",
        "orchestration_mode",
        "context_strategy",
        "recovery_mode",
    ),
    "evaluation": ("rubric_id", "deterministic_checks", "independence_class"),
    "accounting": ("method", "pricing_snapshot", "unavailable_fields"),
    "reproducibility": (
        "source_commits",
        "tool_versions",
        "prompts_digest",
        "seeds",
        "execution_order",
    ),
    "evidence": ("raw_path", "index_path", "retention_class"),
}

_TOKEN_FIELDS = (
    "input_tokens",
    "output_tokens",
    "cached_input_tokens",
    "reasoning_tokens",
)


class MeasurementContractError(ValueError):
    """Raised when a measurement contract is missing or malformed."""


def _number(value: object) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or value < 0:
        return None
    return value


def _token_number(value: object) -> int | None:
    number = _number(value)
    if number is None or not float(number).is_integer():
        return None
    return int(number)


def canonical_json(value: object) -> str:
    """Canonical JSON used for identity hashing."""
    try:
        return json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise MeasurementContractError(f"value is not canonical JSON: {exc}") from exc


def validate_experiment_contract(value: object) -> dict[str, Any]:
    """Validate the stable experiment contract shape."""
    if not isinstance(value, Mapping):
        raise MeasurementContractError("experiment contract must be an object")
    contract = dict(value)
    if contract.get("schema") != EXPERIMENT_SCHEMA:
        raise MeasurementContractError(
            f"experiment contract schema must be {EXPERIMENT_SCHEMA!r}"
        )
    missing = [key for key in REQUIRED_TOP_LEVEL if key not in contract]
    if missing:
        raise MeasurementContractError(
            f"experiment contract is missing fields: {', '.join(missing)}"
        )
    for section, required in REQUIRED_SECTIONS.items():
        value_section = contract.get(section)
        if not isinstance(value_section, Mapping):
            raise MeasurementContractError(f"experiment contract {section} must be an object")
        absent = [key for key in required if key not in value_section]
        if absent:
            raise MeasurementContractError(
                f"experiment contract {section} is missing fields: {', '.join(absent)}"
            )
    from .evaluation import EXPERIMENT_INDEPENDENCE_CLASSES

    independence = contract["evaluation"].get("independence_class")
    if independence not in EXPERIMENT_INDEPENDENCE_CLASSES:
        raise MeasurementContractError(
            "experiment evaluation independence_class must be one of "
            + ", ".join(EXPERIMENT_INDEPENDENCE_CLASSES)
        )
    return contract


def experiment_identity(value: object) -> str:
    """Return the canonical SHA-256 identity of an experiment contract."""
    contract = validate_experiment_contract(value)
    return hashlib.sha256(canonical_json(contract).encode("utf-8")).hexdigest()


def normalize_usage(usage: object) -> dict[str, int | float | str]:
    """Normalize provider usage without converting absent facts to zero.

    Missing token categories are reported as ``"unavailable"``. A measured zero
    stays zero.
    """
    source = usage if isinstance(usage, Mapping) else {}
    prompt_details = source.get("prompt_tokens_details")
    completion_details = source.get("completion_tokens_details")
    cached = _token_number(
        source.get(
            "cached_input_tokens",
            source.get(
                "cache_read_input_tokens",
                source.get(
                    "cached_tokens",
                    prompt_details.get("cached_tokens")
                    if isinstance(prompt_details, Mapping)
                    else None,
                ),
            ),
        )
    )
    reasoning = _token_number(
        source.get(
            "reasoning_tokens",
            completion_details.get("reasoning_tokens")
            if isinstance(completion_details, Mapping)
            else None,
        )
    )
    values = {
        "input_tokens": _token_number(source.get("input_tokens", source.get("prompt_tokens"))),
        "output_tokens": _token_number(source.get("output_tokens", source.get("completion_tokens"))),
        "cached_input_tokens": cached,
        "reasoning_tokens": reasoning,
    }
    normalized: dict[str, int | float | str] = {}
    for field in _TOKEN_FIELDS:
        value = values[field]
        normalized[field] = UNAVAILABLE if value is None else value
    provider_total = _token_number(source.get("provider_total_tokens", source.get("total_tokens")))
    normalized["provider_total_tokens"] = (
        UNAVAILABLE if provider_total is None else provider_total
    )
    return normalized
