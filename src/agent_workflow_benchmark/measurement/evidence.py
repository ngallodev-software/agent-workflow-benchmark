"""Evidence layout and manifest writer for benchmark studies.

Layout (design D9)::

    <study-root>/
      experiment.json
      raw/
      index/
      report/
      MANIFEST.sha256

A study directory is immutable once it contains evidence: new measurements get
a new study identity instead of rewriting an existing one.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from collections.abc import Iterable, Mapping
from pathlib import Path, PurePosixPath
from typing import Any

from .experiment import MeasurementContractError

EVIDENCE_LAYOUT_SCHEMA = "agent-workflow-benchmark/evidence-layout/v1"
EVIDENCE_MANIFEST_SCHEMA = "agent-workflow-benchmark/evidence-manifest/v1"
MANIFEST_NAME = "MANIFEST.sha256"
EXPERIMENT_NAME = "experiment.json"
LAYOUT_DIRECTORIES = ("raw", "index", "report")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _atomic_write_bytes(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def _atomic_write_json(path: Path, value: Mapping[str, Any]) -> None:
    payload = (json.dumps(dict(value), indent=2, sort_keys=True) + "\n").encode("utf-8")
    _atomic_write_bytes(path, payload)


def _safe_relative(value: str) -> str:
    path = PurePosixPath(value)
    if (
        not value
        or path.is_absolute()
        or "\\" in value
        or any(part in {"", ".", ".."} for part in path.parts)
    ):
        raise MeasurementContractError(f"manifest path must be a normalized relative path: {value!r}")
    return value


def file_inventory(root: Path, *, exclude: Iterable[str] = ()) -> list[dict[str, Any]]:
    """Return a deterministic inventory of regular files under ``root``."""
    root = Path(root).resolve()
    excluded = tuple(PurePosixPath(item) for item in exclude)
    records: list[dict[str, Any]] = []
    if not root.exists():
        return records
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise MeasurementContractError(f"symlink is not permitted in benchmark evidence: {path}")
        if not path.is_file():
            continue
        relative = PurePosixPath(path.relative_to(root).as_posix())
        if "__pycache__" in relative.parts or relative.suffix == ".pyc":
            continue
        if any(relative == item or item in relative.parents for item in excluded):
            continue
        records.append(
            {
                "path": relative.as_posix(),
                "sha256": _sha256_file(path),
                "bytes": path.stat().st_size,
            }
        )
    return records


def create_study(root: Path, experiment: Mapping[str, Any]) -> dict[str, Any]:
    """Create an empty study layout and write its experiment contract.

    Refuses a non-empty directory so an existing study can never be rewritten
    in place.
    """
    root = Path(root)
    if root.exists() and any(root.iterdir()):
        raise MeasurementContractError(
            f"study directory already contains evidence and is immutable: {root}"
        )
    root.mkdir(parents=True, exist_ok=True)
    for name in LAYOUT_DIRECTORIES:
        (root / name).mkdir(exist_ok=True)
    _atomic_write_json(root / EXPERIMENT_NAME, experiment)
    return {
        "schema": EVIDENCE_LAYOUT_SCHEMA,
        "root": str(root),
        "directories": list(LAYOUT_DIRECTORIES),
        "experiment_sha256": _sha256_file(root / EXPERIMENT_NAME),
    }


def write_manifest(root: Path, *, filename: str = MANIFEST_NAME) -> Path:
    """Write a SHA-256 manifest of every evidence file in the study."""
    root = Path(root).resolve()
    inventory = file_inventory(root, exclude=(filename,))
    lines = [f"{item['sha256']}  {item['path']}" for item in inventory]
    path = root / filename
    _atomic_write_bytes(path, (("\n".join(lines) + "\n") if lines else "").encode("utf-8"))
    return path


def verify_manifest(root: Path, *, filename: str = MANIFEST_NAME) -> dict[str, Any]:
    """Verify a study manifest and report missing, extra and changed files."""
    root = Path(root).resolve()
    path = root / filename
    if not path.is_file():
        raise MeasurementContractError(f"evidence manifest is missing: {path}")
    expected: dict[str, str] = {}
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line:
            continue
        digest, separator, relative = line.partition("  ")
        if not separator or len(digest) != 64:
            raise MeasurementContractError(f"invalid evidence manifest line {number}")
        expected[_safe_relative(relative)] = digest
    actual = {
        item["path"]: item["sha256"] for item in file_inventory(root, exclude=(filename,))
    }
    missing = sorted(set(expected) - set(actual))
    extra = sorted(set(actual) - set(expected))
    changed = sorted(
        relative
        for relative in set(expected) & set(actual)
        if expected[relative] != actual[relative]
    )
    return {
        "schema": EVIDENCE_MANIFEST_SCHEMA,
        "valid": not (missing or extra or changed),
        "missing": missing,
        "extra": extra,
        "changed": changed,
        "files": len(expected),
    }
