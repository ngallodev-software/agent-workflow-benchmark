from __future__ import annotations

import json
import tempfile
from pathlib import Path

from agent_workflow_benchmark.assets import asset_path, copy_asset_tree
from agent_workflow_benchmark.benchmarking.common import tree_sha256
from agent_workflow_benchmark.benchmarking.service import materialize_builtin_suite
from agent_workflow.util import sha256_file

MATRIX = Path(__file__).resolve().parents[1] / "docs" / "corpus" / "pilot-v2-matrix.json"
CLASS_IDS = {
    "small-implementation",
    "multi-file",
    "recovery-interruption",
    "long-context-retrieval",
    "tool-failure",
    "ambiguity-planning",
    "strict-specification",
    "security-boundary",
    "ui-visual",
}
STATUSES = {"existing", "existing-pilot", "historical-source", "gap-author", "materialized"}


def _matrix() -> dict:
    return json.loads(MATRIX.read_text(encoding="utf-8"))


def _materialized(suite: str, destination: Path) -> Path:
    if suite.startswith("bm6/"):
        copy_asset_tree(suite, destination)
    else:
        materialize_builtin_suite(destination, suite)
    return destination


def _verify_suite_digests(suite: str, digests: dict, tmp_path: Path) -> None:
    destination = _materialized(suite, tmp_path / suite.replace("/", "-"))
    spec = json.loads((destination / "benchmark-spec.json").read_text(encoding="utf-8"))
    assert digests["canonical_task_sha256"] == sha256_file(
        destination / spec["canonical_task"]
    ), suite
    assert digests["fixture_tree_sha256"] == tree_sha256(
        destination / spec["fixture"]["template_path"]
    ), suite
    assert digests["materialized_suite_sha256"] == tree_sha256(destination), suite


def test_matrix_covers_all_mechanism_classes() -> None:
    matrix = _matrix()
    assert matrix["schema"] == "agent-workflow/benchmark-corpus-matrix/v1"
    assert matrix["matrix_id"] == "pilot-v2"
    assert matrix["frozen"] is True
    classes = {item["id"]: item for item in matrix["classes"]}
    assert set(classes) == CLASS_IDS
    for class_id, item in classes.items():
        assert item["mechanism"], class_id
        assert 2 <= len(item["tasks"]) <= 3, class_id
        ids = [task["id"] for task in item["tasks"]]
        assert len(ids) == len(set(ids)), class_id
        for task in item["tasks"]:
            assert task["status"] in STATUSES, (class_id, task["id"])
            assert task["source"]["kind"], (class_id, task["id"])


def test_matrix_builtin_digests_match_assets(tmp_path: Path) -> None:
    matrix = _matrix()
    verified = 0
    for item in matrix["classes"]:
        for task in item["tasks"]:
            source = task["source"]
            if source.get("kind") == "builtin-suite":
                _verify_suite_digests(source["suite"], task["digests"], tmp_path)
                verified += 1
            elif source.get("fixture") and task["digests"].get("fixture_tree_sha256"):
                assert task["digests"]["fixture_tree_sha256"] == tree_sha256(
                    Path(str(asset_path(source["fixture"])))
                )
    for item in matrix["inventory"]:
        if item["kind"] == "builtin-suite":
            _verify_suite_digests(item["asset"], item["digests"], tmp_path)
            verified += 1
        elif item["kind"] == "benchmark-target":
            assert item["digests"]["file_sha256"] == sha256_file(
                Path(str(asset_path(item["asset"])))
            )
            verified += 1
    assert verified >= 10
