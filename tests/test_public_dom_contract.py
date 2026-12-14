from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType


HELPER = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "agent_workflow_benchmark"
    / "assets"
    / "benchmarks"
    / "_shared"
    / "priority-picker-common"
    / "fixture"
    / "starter"
    / "tests"
    / "public"
    / "dom_contract.py"
)


def _helper() -> ModuleType:
    spec = importlib.util.spec_from_file_location("dom_contract", HELPER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_matching_ids_pass() -> None:
    violations = _helper().id_contract_violations(
        'const list = $("#priority-list");',
        '<div id="priority-list"></div>',
    )
    assert violations == []


def test_id_lookup_exposed_only_as_data_testid_is_reported() -> None:
    violations = _helper().id_contract_violations(
        '$("#export-button").addEventListener("click", exportOrdering);',
        '<button data-testid="export-button" type="button">Export</button>',
    )
    assert len(violations) == 1
    assert "#export-button" in violations[0]
    assert "data-testid" in violations[0]


def test_missing_id_without_any_hook_is_reported() -> None:
    violations = _helper().id_contract_violations(
        'document.getElementById("export-button");',
        '<button data-testid="download" type="button">Export</button>',
    )
    assert violations == ["#export-button (no matching id in index.html)"]


def test_all_common_lookup_forms_are_detected() -> None:
    helper = _helper()
    markup = ""
    app_js = "\n".join(
        (
            'const $ = (selector) => document.querySelector(selector);',
            '$("#search-input");',
            "document.querySelector('#status-filter');",
            'document.querySelectorAll("#priority-item");',
            'document.getElementById("sort-control");',
            'byId("export-button");',
        )
    )
    violations = helper.id_contract_violations(app_js, markup)
    assert set(item.split(" ")[0] for item in violations) == {
        "#search-input",
        "#status-filter",
        "#priority-item",
        "#sort-control",
        "#export-button",
    }


def test_selector_arrays_and_dynamic_ids_count_as_provided() -> None:
    helper = _helper()
    app_js = "\n".join(
        (
            '["#total-count", "#ready-count"].forEach((selector) => $(selector));',
            'const badge = document.createElement("span");',
            'badge.id = "detail-score";',
            'panel.setAttribute("id", "detail-factors");',
            'list.innerHTML = \'<li id="dynamic-row"></li>\';',
        )
    )
    # The array selectors are lookups; the dynamically created ids are not.
    assert helper.id_contract_violations(app_js, "") == [
        "#ready-count (no matching id in index.html)",
        "#total-count (no matching id in index.html)",
    ]
    markup = '<span id="total-count"></span><span id="ready-count"></span>'
    assert helper.id_contract_violations(app_js, markup) == []


def test_hex_colors_and_data_attributes_are_not_ids() -> None:
    helper = _helper()
    app_js = 'element.style.color = "#fff"; element.dataset.id = "row-1";'
    markup = '<li data-id="row-1" data-testid="priority-item"></li>'
    assert helper.id_contract_violations(app_js, markup) == []
    # A data-id value is not a DOM id, so looking it up is still a violation.
    assert helper.id_contract_violations('$("#row-1");', markup) == [
        "#row-1 (no matching id in index.html)"
    ]


def test_absent_web_files_are_skipped(tmp_path: Path) -> None:
    assert _helper().web_id_contract_violations(tmp_path) == []
