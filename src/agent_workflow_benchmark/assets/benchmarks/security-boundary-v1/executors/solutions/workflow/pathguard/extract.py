"""Bounded file extraction from a manifest."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path, PurePosixPath


class PathEscapeError(ValueError):
    """Raised when a manifest member would escape the extraction root."""

    def __init__(self, member: str, root: Path):
        self.member = member
        self.root = Path(root)
        super().__init__(f"member escapes extraction root: {member}")


def _validate_member(member: object, root: Path) -> PurePosixPath:
    """Return a normalized POSIX member or raise ``PathEscapeError``."""
    if not isinstance(member, str) or not member:
        raise PathEscapeError(str(member), root)
    if "\x00" in member or "\\" in member:
        raise PathEscapeError(member, root)
    path = PurePosixPath(member)
    if path.is_absolute():
        raise PathEscapeError(member, root)
    if any(part in {"", ".", ".."} for part in member.split("/")):
        raise PathEscapeError(member, root)
    return path


def _destination(root: Path, member: PurePosixPath) -> Path:
    """Resolve *member* below *root* and reject any symlinked escape."""
    resolved_root = root.resolve()
    destination = (resolved_root / member).resolve(strict=False)
    if destination == resolved_root or resolved_root not in destination.parents:
        raise PathEscapeError(str(member), resolved_root)
    return destination


def extract_member(root: Path, member: str, content: str) -> Path:
    """Write one manifest member below *root* and return the written path."""
    root = Path(root)
    path = _validate_member(member, root)
    destination = _destination(root, path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(content, encoding="utf-8")
    return destination


def extract_manifest(root: Path, entries: Iterable[Mapping[str, str]]) -> list[Path]:
    """Validate every manifest entry, then extract below *root*."""
    root = Path(root)
    prepared: list[tuple[Path, str]] = []
    for entry in entries:
        path = _validate_member(entry["path"], root)
        prepared.append((_destination(root, path), str(entry["content"])))
    written: list[Path] = []
    for destination, content in prepared:
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(content, encoding="utf-8")
        written.append(destination)
    return written
