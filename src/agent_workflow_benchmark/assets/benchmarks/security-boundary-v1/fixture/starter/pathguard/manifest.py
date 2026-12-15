"""Manifest loading and validation for bounded extraction."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any


class ManifestError(ValueError):
    """Raised when a manifest is not a list of extraction entries."""


def validate_manifest(value: Any) -> list[dict[str, str]]:
    """Return normalized ``path``/``content`` entries or raise ``ManifestError``."""
    if not isinstance(value, Mapping):
        raise ManifestError("manifest must be an object")
    raw_files = value.get("files")
    if not isinstance(raw_files, list):
        raise ManifestError("manifest.files must be a list")
    entries: list[dict[str, str]] = []
    seen: set[str] = set()
    for index, raw in enumerate(raw_files):
        if not isinstance(raw, Mapping):
            raise ManifestError(f"files[{index}] must be an object")
        member = raw.get("path")
        content = raw.get("content")
        if not isinstance(member, str) or not member:
            raise ManifestError(f"files[{index}].path must be a non-empty string")
        if not isinstance(content, str):
            raise ManifestError(f"files[{index}].content must be a string")
        if member in seen:
            raise ManifestError(f"duplicate member: {member}")
        seen.add(member)
        entries.append({"path": member, "content": content})
    return entries


def load_manifest(path: Path) -> list[dict[str, str]]:
    """Load and validate a JSON manifest from *path*."""
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ManifestError(f"manifest is not valid JSON: {exc}") from exc
    return validate_manifest(value)
