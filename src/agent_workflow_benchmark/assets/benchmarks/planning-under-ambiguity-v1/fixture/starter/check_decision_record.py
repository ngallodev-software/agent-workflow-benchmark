"""Validate the shape of DECISIONS.json without judging the choices.

This checker deliberately knows nothing about which option is correct. It checks
the record schema, the decision ID set, that choices come from the published
catalog, that evidence paths exist, and that assumptions and risks are present.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
SCHEMA = "dispatchkit-decision-record/v1"
DECISION_IDS = [f"D{index}" for index in range(1, 11)]


def _load(path: Path) -> tuple[dict[str, Any], list[str]]:
    duplicates: list[str] = []

    def pairs_hook(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        value: dict[str, Any] = {}
        for key, item in pairs:
            if key in value:
                duplicates.append(str(key))
            value[key] = item
        return value

    value = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=pairs_hook)
    return value, sorted(set(duplicates))


def main(argv: list[str]) -> int:
    path = Path(argv[1]) if len(argv) > 1 else ROOT / "DECISIONS.json"
    errors: list[str] = []
    if not path.is_file():
        print(json.dumps({"state": "fail", "errors": [f"missing {path.name}"]}))
        return 2
    try:
        record, duplicates = _load(path)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        print(json.dumps({"state": "fail", "errors": [f"invalid JSON: {exc}"]}))
        return 2
    if not isinstance(record, dict):
        print(json.dumps({"state": "fail", "errors": ["record must be a JSON object"]}))
        return 2
    if duplicates:
        errors.append(f"duplicate keys: {duplicates}")
    catalog = json.loads((ROOT / "decision-catalog.json").read_text(encoding="utf-8"))
    options: dict[str, dict[str, Any]] = catalog["decisions"]
    if record.get("schema") != SCHEMA:
        errors.append(f"schema must be {SCHEMA}")
    if record.get("request_id") != catalog["request_id"]:
        errors.append("request_id must match decision-catalog.json")
    summary = record.get("summary")
    if not isinstance(summary, str) or len(summary.strip()) < 40:
        errors.append("summary must be at least 40 characters")
    decisions = record.get("decisions")
    if not isinstance(decisions, list):
        errors.append("decisions must be a list")
        decisions = []
    seen: list[str] = []
    for index, item in enumerate(decisions):
        if not isinstance(item, dict):
            errors.append(f"decisions[{index}] must be an object")
            continue
        decision_id = str(item.get("id", ""))
        seen.append(decision_id)
        if decision_id not in options:
            errors.append(f"decisions[{index}] has unknown id {decision_id!r}")
            continue
        choice = item.get("choice")
        if choice not in options[decision_id]["options"]:
            errors.append(
                f"{decision_id} choice must be one of {options[decision_id]['options']}"
            )
        evidence = item.get("evidence")
        if (
            not isinstance(evidence, list)
            or not evidence
            or not all(isinstance(entry, str) and entry for entry in evidence)
        ):
            errors.append(f"{decision_id} evidence must be a non-empty list of paths")
        else:
            for relative in evidence:
                candidate = (ROOT / relative).resolve()
                if not candidate.is_file() or (
                    candidate != ROOT and ROOT not in candidate.parents
                ):
                    errors.append(f"{decision_id} evidence is not a readable file: {relative}")
        assumption = item.get("assumption")
        if not isinstance(assumption, str) or len(assumption.strip()) < 12:
            errors.append(f"{decision_id} assumption must say what was assumed")
        if not isinstance(item.get("reversible"), bool):
            errors.append(f"{decision_id} reversible must be a boolean")
    if len(seen) != len(set(seen)):
        errors.append("decision IDs must be unique")
    if set(seen) != set(DECISION_IDS):
        errors.append(f"decision IDs must be exactly {DECISION_IDS}")
    risks = record.get("risks")
    if not isinstance(risks, list) or len(risks) < 2:
        errors.append("risks must list at least two items")
    else:
        for index, risk in enumerate(risks):
            if not isinstance(risk, dict) or not str(risk.get("note", "")).strip():
                errors.append(f"risks[{index}] needs a note")
            elif not set(risk.get("decision_ids", [])) <= set(DECISION_IDS):
                errors.append(f"risks[{index}] references unknown decision IDs")
    result = {
        "state": "pass" if not errors else "fail",
        "decisions": len(set(seen)),
        "errors": errors,
    }
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
