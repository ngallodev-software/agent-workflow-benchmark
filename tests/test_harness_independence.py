from __future__ import annotations

import ast
from pathlib import Path

import agent_workflow_benchmark


def imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
    return modules


def test_measurement_contract_does_not_import_agent_workflow():
    root = Path(agent_workflow_benchmark.__file__).parent / "measurement"
    offenders = {
        path.name: sorted(
            module
            for module in imported_modules(path)
            if module == "agent_workflow" or module.startswith("agent_workflow.")
        )
        for path in root.glob("*.py")
    }
    assert {name: modules for name, modules in offenders.items() if modules} == {}


def test_agent_workflow_lifecycle_imports_are_confined_to_the_phase_adapter():
    root = Path(agent_workflow_benchmark.__file__).parent / "benchmarking"
    lifecycle = {
        "agent_workflow.delegation",
        "agent_workflow.agent_runs",
        "agent_workflow.agent_run_control",
        "agent_workflow.agent_run_paths",
        "agent_workflow.state",
    }
    offenders = {}
    for path in root.glob("*.py"):
        observed = imported_modules(path) & lifecycle
        if observed and path.name != "phase_adapters.py":
            offenders[path.name] = sorted(observed)
    assert offenders == {}
