from __future__ import annotations

from pathlib import Path

import pytest

from agent_workflow_benchmark.measurement.evidence import (
    LAYOUT_DIRECTORIES,
    MANIFEST_NAME,
    create_study,
    verify_manifest,
    write_manifest,
)
from agent_workflow_benchmark.measurement.experiment import MeasurementContractError


def study(tmp_path: Path) -> Path:
    root = tmp_path / "study-1"
    create_study(root, {"schema": "experiment", "hypothesis_id": "H1"})
    return root


def test_create_study_writes_layout_and_experiment(tmp_path):
    root = tmp_path / "study-1"
    layout = create_study(root, {"schema": "experiment", "hypothesis_id": "H1"})
    assert layout["schema"] == "agent-workflow-benchmark/evidence-layout/v1"
    assert layout["directories"] == list(LAYOUT_DIRECTORIES)
    assert (root / "experiment.json").is_file()
    for name in LAYOUT_DIRECTORIES:
        assert (root / name).is_dir()


def test_create_study_refuses_non_empty_directory(tmp_path):
    root = study(tmp_path)
    with pytest.raises(MeasurementContractError):
        create_study(root, {"schema": "experiment"})


def test_manifest_round_trip(tmp_path):
    root = study(tmp_path)
    (root / "raw" / "events.jsonl").write_text('{"event": 1}\n', encoding="utf-8")
    (root / "index" / "aggregates.json").write_text("{}", encoding="utf-8")
    path = write_manifest(root)
    assert path.name == MANIFEST_NAME
    result = verify_manifest(root)
    assert result["valid"] is True
    assert result["files"] == 3
    assert MANIFEST_NAME not in path.read_text(encoding="utf-8")


def test_manifest_detects_change_missing_and_extra(tmp_path):
    root = study(tmp_path)
    (root / "raw" / "a.json").write_text("a", encoding="utf-8")
    (root / "raw" / "b.json").write_text("b", encoding="utf-8")
    write_manifest(root)
    (root / "raw" / "a.json").write_text("changed", encoding="utf-8")
    (root / "raw" / "b.json").unlink()
    (root / "raw" / "c.json").write_text("c", encoding="utf-8")
    result = verify_manifest(root)
    assert result["valid"] is False
    assert result["changed"] == ["raw/a.json"]
    assert result["missing"] == ["raw/b.json"]
    assert result["extra"] == ["raw/c.json"]


def test_manifest_rejects_path_traversal(tmp_path):
    root = study(tmp_path)
    (root / MANIFEST_NAME).write_text("a" * 64 + "  ../escape\n", encoding="utf-8")
    with pytest.raises(MeasurementContractError):
        verify_manifest(root)


def test_inventory_rejects_symlinks(tmp_path):
    root = study(tmp_path)
    (root / "raw" / "target.json").write_text("{}", encoding="utf-8")
    (root / "raw" / "link.json").symlink_to(root / "raw" / "target.json")
    with pytest.raises(MeasurementContractError):
        write_manifest(root)
