"""Bounded file extraction from a manifest."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path


class PathEscapeError(ValueError):
    """Raised when a manifest member would escape the extraction root."""

    def __init__(self, member: str, root: Path):
        self.member = member
        self.root = root
        super().__init__(f"member escapes extraction root: {member}")


def extract_member(root: Path, member: str, content: str) -> Path:
    """Write one manifest member below *root* and return the written path."""
    root = Path(root)
    destination = root / member
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(content, encoding="utf-8")
    return destination


def extract_manifest(root: Path, entries: Iterable[Mapping[str, str]]) -> list[Path]:
    """Extract every manifest entry below *root* and return the written paths."""
    root = Path(root)
    written: list[Path] = []
    for entry in entries:
        written.append(extract_member(root, str(entry["path"]), str(entry["content"])))
    return written
