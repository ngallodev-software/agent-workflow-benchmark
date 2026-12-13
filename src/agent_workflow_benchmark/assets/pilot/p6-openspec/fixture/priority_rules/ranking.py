"""Small dependency-free ranking helpers."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

STATUSES = ("planned", "ready", "in_progress", "blocked")


def validate_items(items: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Return normalized items or raise ``ValueError`` for malformed input."""
    validated: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, Mapping):
            raise ValueError("item must be an object")
        item_id = item.get("id")
        score = item.get("score")
        status = item.get("status", "planned")
        if not isinstance(item_id, str) or not item_id:
            raise ValueError("item id must be a non-empty string")
        if isinstance(score, bool) or not isinstance(score, (int, float)):
            raise ValueError(f"item {item_id} score must be numeric")
        if status not in STATUSES:
            raise ValueError(f"item {item_id} has unknown status {status!r}")
        validated.append({"id": item_id, "score": float(score), "status": status})
    identifiers = [item["id"] for item in validated]
    if len(identifiers) != len(set(identifiers)):
        raise ValueError("item ids must be unique")
    return validated


def rank(
    items: Iterable[Mapping[str, Any]],
    *,
    status: str | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    """Rank items by descending score with optional status filtering and limit."""
    ranked = sorted(validate_items(items), key=lambda item: item["score"], reverse=True)
    if status is not None:
        ranked = [item for item in ranked if item["status"] == status]
    if limit is not None:
        ranked = ranked[:limit]
    return ranked
