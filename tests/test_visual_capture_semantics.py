from __future__ import annotations

import runpy
from pathlib import Path

import pytest


BENCHMARKS = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "agent_workflow_benchmark"
    / "assets"
    / "benchmarks"
)
CAPTURES = (
    BENCHMARKS
    / "_shared"
    / "priority-picker-v2-fast"
    / "evaluation"
    / "capture_visual.py",
    BENCHMARKS / "priority-picker-v3" / "evaluation" / "capture_visual.py",
)
CAPTURE = CAPTURES[0]


def _namespace(path: Path) -> dict:
    return runpy.run_path(str(path))


def test_solution_check_converts_ui_exception_to_failed_check() -> None:
    namespace = _namespace(CAPTURE)
    solution_check = namespace["solution_check"]

    def fail():
        raise TimeoutError("missing control")

    value = solution_check("ui.example", fail)
    assert value["id"] == "ui.example"
    assert value["passed"] is False
    assert "TimeoutError: missing control" in value["detail"]


def test_visual_harness_does_not_hard_code_title_sort_option() -> None:
    text = CAPTURE.read_text(encoding="utf-8")
    assert 'select_option("title")' not in text
    assert "sort_values" in text
    assert "alternate" in text
    assert "solution_check" in text


def test_visual_harness_does_not_require_priority_items_before_evidence_capture() -> None:
    text = CAPTURE.read_text(encoding="utf-8")
    assert "first.wait_for" not in text
    assert 'capture_state": "complete"' in text


def test_visual_harness_records_structured_product_scoring_observations() -> None:
    text = CAPTURE.read_text(encoding="utf-8")
    assert '"observations": observations' in text
    assert '"item_count": item_count' in text
    assert '"console_error_count": len(console_errors)' in text
    assert '"blocking_error_count": live_errors["blocking_error_count"]' in text
    assert '"benign_errors": live_errors["benign_errors"]' in text
    assert '"json_download"' in text
    assert '"empty_ok": empty_ok' in text
    assert '"invalid_ok": invalid_ok' in text


@pytest.mark.parametrize("capture", CAPTURES, ids=lambda path: path.parents[1].name)
def test_page_error_detail_includes_first_javascript_stack_frame(capture: Path) -> None:
    page_error_detail = _namespace(capture)["page_error_detail"]

    class FakePageError(Exception):
        stack = (
            "TypeError: Cannot read properties of null (reading 'addEventListener')\n"
            "    at http://127.0.0.1:8000/app.js:34:20"
        )

    detail = page_error_detail(
        FakePageError("Cannot read properties of null (reading 'addEventListener')")
    )
    assert detail.startswith("pageerror:Cannot read properties of null")
    assert "app.js:34:20" in detail


@pytest.mark.parametrize("capture", CAPTURES, ids=lambda path: path.parents[1].name)
def test_empty_state_credit_requires_initial_render(capture: Path) -> None:
    empty_state_credited = _namespace(capture)["empty_state_credited"]

    # A crashed script renders nothing and may show an "empty backlog" message.
    assert empty_state_credited(0, 0, "your backlog is empty") is False
    assert empty_state_credited(6, 0, "no matching items") is True
    assert empty_state_credited(6, 1, "no matching items") is False


@pytest.mark.parametrize("capture", CAPTURES, ids=lambda path: path.parents[1].name)
def test_visual_harness_reports_uncaught_page_errors_as_a_check(capture: Path) -> None:
    text = capture.read_text(encoding="utf-8")
    assert '"ui.script-errors"' in text
    assert "page_errors" in text
    assert "initial_render_count" in text


@pytest.mark.parametrize("capture", CAPTURES, ids=lambda path: path.parents[1].name)
def test_empty_state_gate_uses_a_dedicated_pre_interaction_render_count(
    capture: Path,
) -> None:
    text = capture.read_text(encoding="utf-8")
    recorded = 'observations["live"]["initial_render_count"] = initial_render_count'
    assert recorded in text
    assert 'observations["live"].get("initial_render_count", 0)' in text
    # The search/sort probe must not be the empty-state gate's source.
    assert 'observations["live"]["initial_item_count"]' not in text
    assert 'observations["live"].get("initial_item_count", 0)' not in text
    # The dedicated count is taken before the first interacting probe.
    assert text.index(recorded) < text.index("def search_filter_sort")


@pytest.mark.parametrize("capture", CAPTURES, ids=lambda path: path.parents[1].name)
def test_visual_harness_separates_runtime_verification_from_the_app_check(
    capture: Path,
) -> None:
    text = capture.read_text(encoding="utf-8")
    assert '"runtime_match": runtime_match' in text
    assert "Runtime-lock verification is a harness guardrail" in text
    assert "runtime_match\n                    and app_count" not in text
    assert "and runtime_match" not in text


@pytest.mark.parametrize("capture", CAPTURES, ids=lambda path: path.parents[1].name)
def test_favicon_404_is_classified_as_benign(capture: Path) -> None:
    classify = _namespace(capture)["classify_console_error"]
    entry = {
        "text": "console:error:Failed to load resource: the server responded with a status of 404 (Not Found)",
        "url": "http://127.0.0.1:8000/favicon.ico",
    }
    assert classify(entry, {entry["url"]: 404}) == "benign-resource-404"
    # The status may also arrive only inside the console text.
    assert classify(entry, {}) == "benign-resource-404"


@pytest.mark.parametrize("capture", CAPTURES, ids=lambda path: path.parents[1].name)
def test_missing_application_resource_is_not_benign(capture: Path) -> None:
    classify = _namespace(capture)["classify_console_error"]
    entry = {
        "text": "console:error:Failed to load resource: the server responded with a status of 404 (Not Found)",
        "url": "http://127.0.0.1:8000/app.js",
    }
    assert classify(entry, {entry["url"]: 404}) == "resource-404"


@pytest.mark.parametrize("capture", CAPTURES, ids=lambda path: path.parents[1].name)
def test_non_resource_console_error_stays_blocking(capture: Path) -> None:
    classify = _namespace(capture)["classify_console_error"]
    entry = {
        "text": "console:error:Uncaught TypeError: boom",
        "url": "http://127.0.0.1:8000/app.js",
    }
    assert classify(entry, {}) == "console-error"


@pytest.mark.parametrize("capture", CAPTURES, ids=lambda path: path.parents[1].name)
def test_live_error_summary_keeps_benign_noise_out_of_the_gate(capture: Path) -> None:
    summarize = _namespace(capture)["summarize_live_errors"]
    favicon = {
        "text": "console:error:Failed to load resource: the server responded with a status of 404 (Not Found)",
        "url": "http://127.0.0.1:8000/favicon.ico",
    }
    summary = summarize(
        console_errors=[favicon],
        page_errors=[],
        navigation_errors=[],
        response_statuses={favicon["url"]: 404},
    )
    assert summary["blocking_error_count"] == 0
    assert summary["benign_errors"] == [favicon["text"]]
    assert summary["console_errors"] == [favicon["text"]]

    real = summarize(
        console_errors=[favicon],
        page_errors=["pageerror:Cannot read properties of null"],
        navigation_errors=[],
        response_statuses={favicon["url"]: 404},
    )
    assert real["blocking_error_count"] == 1
    assert real["page_errors"] == ["pageerror:Cannot read properties of null"]
