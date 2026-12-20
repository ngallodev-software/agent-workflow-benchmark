from __future__ import annotations

import runpy
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BENCHMARKS = (
    ROOT
    / "src"
    / "agent_workflow_benchmark"
    / "assets"
    / "benchmarks"
)
COMMON = BENCHMARKS / "_shared" / "priority-picker-common"
V2_FAST = BENCHMARKS / "_shared" / "priority-picker-v2-fast"
CONTROL = COMMON / "executors" / "solutions" / "control"
EVALUATE = V2_FAST / "evaluation" / "evaluate.py"
PUBLIC_CHECKS = (
    "public.formula",
    "public.ranking",
    "public.validation",
    "public.filter-sort",
    "public.export-server",
)


def _app(tmp_path: Path) -> Path:
    """Assemble the public-test app from the starter and control solution."""
    app = tmp_path / "app"
    files = {
        COMMON / "fixture" / "starter" / "priority_picker" / "server.py": "priority_picker/server.py",
        COMMON / "fixture" / "starter" / "data" / "backlog.json": "data/backlog.json",
        COMMON / "fixture" / "starter" / "tests" / "public" / "dom_contract.py": "tests/public/dom_contract.py",
        V2_FAST / "fixture" / "starter" / "tests" / "public" / "test_priority.py": "tests/public/test_priority.py",
        CONTROL / "priority_picker" / "priority.py": "priority_picker/priority.py",
    }
    for source, relative in files.items():
        destination = app / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
    (app / "priority_picker" / "__init__.py").write_text("", encoding="utf-8")
    return app


def _public_regression(app: Path) -> dict[str, dict]:
    namespace = runpy.run_path(str(EVALUATE))
    definitions = {
        id_: {"evidence_reference": f"public:{id_}", "max_points": 3}
        for id_ in PUBLIC_CHECKS
    }
    checks = namespace["public_regression"](app, definitions)
    return {item["id"]: item for item in checks}


def _keep_decimal_backlog_values(app: Path) -> None:
    source_path = app / "priority_picker" / "priority.py"
    source = source_path.read_text(encoding="utf-8")
    source = source.replace(
        "import json\n", "import json\nfrom decimal import Decimal\n", 1
    )
    source = source.replace(
        'value = json.loads(Path(path).read_text(encoding="utf-8"))',
        'value = json.loads(Path(path).read_text(encoding="utf-8"), '
        "parse_float=Decimal, parse_int=Decimal)",
    )
    # Accept Decimal factors so the failure surfaces at JSON encoding, which is
    # where the produced apps crashed, instead of at validation.
    source = source.replace(
        "isinstance(value, (int, float))",
        "isinstance(value, (int, float, Decimal))",
    )
    source_path.write_text(source, encoding="utf-8")


def test_public_regression_passes_for_a_plain_json_loader(tmp_path: Path) -> None:
    checks = _public_regression(_app(tmp_path))
    assert all(item["passed"] for item in checks.values()), checks


def test_public_regression_catches_decimal_backlog_values(tmp_path: Path) -> None:
    app = _app(tmp_path)
    _keep_decimal_backlog_values(app)
    checks = _public_regression(app)
    assert checks["public.export-server"]["passed"] is False
    assert "Object of type Decimal is not JSON serializable" in (
        checks["public.export-server"]["detail"]
    )
