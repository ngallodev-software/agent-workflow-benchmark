from __future__ import annotations

import runpy
from pathlib import Path


CAPTURE = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "agent_workflow_benchmark"
    / "assets"
    / "benchmarks"
    / "_shared"
    / "priority-picker-v2-fast"
    / "evaluation"
    / "capture_visual.py"
)


def test_solution_check_converts_ui_exception_to_failed_check() -> None:
    namespace = runpy.run_path(str(CAPTURE))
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
    assert '"json_download"' in text
    assert '"empty_ok": empty_ok' in text
    assert '"invalid_ok": invalid_ok' in text


def test_page_error_detail_includes_first_javascript_stack_frame() -> None:
    namespace = runpy.run_path(str(CAPTURE))
    page_error_detail = namespace["page_error_detail"]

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


def test_empty_state_credit_requires_initial_render() -> None:
    namespace = runpy.run_path(str(CAPTURE))
    empty_state_credited = namespace["empty_state_credited"]

    # A crashed script renders nothing and may show an "empty backlog" message.
    assert empty_state_credited(0, 0, "your backlog is empty") is False
    assert empty_state_credited(6, 0, "no matching items") is True
    assert empty_state_credited(6, 1, "no matching items") is False


def test_visual_harness_reports_uncaught_page_errors_as_a_check() -> None:
    text = CAPTURE.read_text(encoding="utf-8")
    assert '"ui.script-errors"' in text
    assert "page_errors" in text
