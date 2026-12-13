from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any, Mapping

from agent_workflow.errors import WorkflowError


def pair_fs_id(pair: Mapping[str, Any]) -> str:
    """Compact filesystem identity for one pair's durable state."""
    identity = f"{pair['case_id']}|{pair['repetition']}"
    return "p-" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:8]


def pair_state_dir(run_dir: Path, pair: Mapping[str, Any]) -> Path:
    """The single durable pair-state directory shared by all stages."""
    return Path(run_dir) / "ps" / pair_fs_id(pair)


def pair_state_path(run_dir: Path, pair: Mapping[str, Any]) -> Path:
    return pair_state_dir(run_dir, pair) / "pair.json"


def attempt_state_dir(run_dir: Path, pair: Mapping[str, Any], attempt: int) -> Path:
    return pair_state_dir(run_dir, pair) / f"a{int(attempt):02d}"


def attempts_for(pair: Mapping[str, Any]) -> list[dict[str, Any]]:
    attempts = pair.get("attempts")
    if isinstance(attempts, list) and attempts:
        return [dict(item) for item in attempts]
    return [
        {
            "attempt": 1,
            "attempt_id": f"{pair['pair_id']}-a01",
            "pair_nonce": pair["pair_nonce"],
            "slot_order": pair["slot_order"],
            "arms": pair["arms"],
        }
    ]


def attempt_for(pair: Mapping[str, Any], number: int) -> dict[str, Any]:
    for attempt in attempts_for(pair):
        if int(attempt["attempt"]) == int(number):
            return attempt
    raise WorkflowError(f"pair {pair['pair_id']} has no attempt {number}")


def selected_attempt(pair: Mapping[str, Any], pair_state: Mapping[str, Any]) -> dict[str, Any]:
    number = int(pair_state.get("selected_attempt", 1))
    return attempt_for(pair, number)


def selected_arms(pair: Mapping[str, Any], pair_state: Mapping[str, Any]) -> dict[str, Any]:
    return dict(selected_attempt(pair, pair_state)["arms"])
