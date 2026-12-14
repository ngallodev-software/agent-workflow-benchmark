"""Executed-source provenance for reproducibility metadata.

Distribution metadata describes what was installed, not what Python actually
imported. An editable install, a ``PYTHONPATH`` override, or a checkout swap can
change the executed code without changing the recorded package revision. This
module inspects the live import system instead and records the executed tree's
Git revision and dirty state (when it lives in a repository) plus a content
digest that is independent of Git.

The module uses only the standard library so the measurement contract stays
independent of Agent-Workflow internals.
"""

from __future__ import annotations

import hashlib
import importlib.util
import subprocess
from pathlib import Path
from typing import Any

# Distribution name -> importable module that implements it.
EXECUTED_SOURCE_MODULES: dict[str, str] = {
    "agent-workflow": "agent_workflow",
    "agent-workflow-benchmark": "agent_workflow_benchmark",
    "agent-workflow-comparative-eval": "agent_workflow_comparative_eval",
    "typesafe-sdk": "typesafe_sdk",
}

_GIT_TIMEOUT_SECONDS = 10


def module_source_root(module_name: str) -> Path | None:
    """Return the filesystem root of the module Python would import."""
    try:
        spec = importlib.util.find_spec(module_name)
    except (ImportError, ValueError):
        return None
    origin = getattr(spec, "origin", None) if spec is not None else None
    if not isinstance(origin, str) or not origin or origin in {"built-in", "frozen"}:
        return None
    path = Path(origin).resolve()
    root = path.parent if path.name == "__init__.py" else path
    return root if root.is_dir() else None


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def source_tree_sha256(root: Path) -> str:
    """Return a content digest over an executed package tree.

    Bytecode caches are excluded because they are regenerated artifacts. Every
    other file participates, so data assets are covered as well as code.
    """
    root = Path(root).resolve()
    digest = hashlib.sha256()
    for path in sorted(item for item in root.rglob("*") if item.is_file()):
        relative = path.relative_to(root)
        if path.is_symlink() or "__pycache__" in relative.parts or path.suffix == ".pyc":
            continue
        digest.update(relative.as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(_file_sha256(path).encode("ascii"))
        digest.update(b"\n")
    return digest.hexdigest()


def git_source_state(root: Path) -> dict[str, Any]:
    """Return HEAD revision and dirty state for an executed tree.

    Untracked files count as dirty here: an untracked module can be imported
    just as easily as a tracked one.
    """
    root = Path(root)

    def git(*arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", "-C", str(root), *arguments],
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT_SECONDS,
            check=False,
        )

    try:
        revision = git("rev-parse", "--verify", "HEAD")
        if revision.returncode != 0:
            return {"revision": None, "dirty": None}
        status = git("status", "--porcelain=v1", "--untracked-files=normal")
        return {
            "revision": revision.stdout.strip() or None,
            "dirty": bool(status.stdout.strip()) if status.returncode == 0 else None,
        }
    except (OSError, subprocess.SubprocessError):
        return {"revision": None, "dirty": None}


def executed_source_identity(module_name: str) -> dict[str, Any]:
    """Return provenance for the code actually imported for one module."""
    root = module_source_root(module_name)
    if root is None:
        return {
            "module": module_name,
            "path": None,
            "revision": None,
            "dirty": None,
            "content_sha256": None,
            "provenance": "unavailable",
        }
    git = git_source_state(root)
    try:
        digest = source_tree_sha256(root)
    except OSError:
        digest = None
    return {
        "module": module_name,
        "path": str(root),
        "revision": git["revision"],
        "dirty": git["dirty"],
        "content_sha256": digest,
        "provenance": "imported-module",
    }


def executed_sources() -> dict[str, dict[str, Any]]:
    """Return executed provenance for every tracked toolchain component."""
    return {
        name: executed_source_identity(module)
        for name, module in EXECUTED_SOURCE_MODULES.items()
    }
