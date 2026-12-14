from __future__ import annotations

import json
import subprocess
from pathlib import Path

from agent_workflow_benchmark.measurement import provenance


def _git(repo: Path, *arguments: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *arguments],
        text=True,
        capture_output=True,
        check=True,
    )
    return result.stdout.strip()


def _init_repo(repo: Path) -> None:
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    _git(repo, "config", "user.name", "Benchmark")
    _git(repo, "config", "user.email", "benchmark@example.invalid")


def test_module_source_root_uses_the_imported_module() -> None:
    assert provenance.module_source_root("json") == Path(json.__file__).resolve().parent


def test_module_source_root_returns_none_for_unknown_module() -> None:
    assert provenance.module_source_root("agent_workflow_benchmark_missing_module") is None


def test_source_tree_sha256_tracks_content_and_ignores_bytecode(tmp_path: Path) -> None:
    root = tmp_path / "pkg"
    root.mkdir()
    source = root / "__init__.py"
    source.write_text("VALUE = 1\n", encoding="utf-8")
    first = provenance.source_tree_sha256(root)

    cache = root / "__pycache__"
    cache.mkdir()
    (cache / "module.cpython-313.pyc").write_bytes(b"cache")
    assert provenance.source_tree_sha256(root) == first

    source.write_text("VALUE = 2\n", encoding="utf-8")
    assert provenance.source_tree_sha256(root) != first


def test_git_source_state_counts_untracked_files(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    (repo / "tracked.py").write_text("x = 1\n", encoding="utf-8")
    _git(repo, "add", "tracked.py")
    _git(repo, "commit", "-qm", "base")
    revision = _git(repo, "rev-parse", "HEAD")

    assert provenance.git_source_state(repo) == {"revision": revision, "dirty": False}

    (repo / "untracked.py").write_text("y = 2\n", encoding="utf-8")
    assert provenance.git_source_state(repo) == {"revision": revision, "dirty": True}


def test_executed_source_identity_records_path_digest_and_git_state(
    tmp_path: Path, monkeypatch
) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    package = repo / "fake_package"
    package.mkdir()
    (package / "__init__.py").write_text("VALUE = 1\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "base")
    revision = _git(repo, "rev-parse", "HEAD")
    monkeypatch.setattr(provenance, "module_source_root", lambda _name: package)

    value = provenance.executed_source_identity("fake-package")

    assert value["module"] == "fake-package"
    assert value["path"] == str(package)
    assert value["revision"] == revision
    assert value["dirty"] is False
    assert len(value["content_sha256"]) == 64
    assert value["provenance"] == "imported-module"


def test_executed_sources_includes_the_benchmark_package() -> None:
    values = provenance.executed_sources()

    assert "agent-workflow-benchmark" in values
    assert values["agent-workflow-benchmark"]["path"]
    assert values["agent-workflow-benchmark"]["content_sha256"]
