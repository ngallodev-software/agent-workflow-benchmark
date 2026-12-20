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


class _FakeKeyboard:
    def __init__(self, page: "_FakePage") -> None:
        self.page = page

    def press(self, key: str) -> None:
        self.page.keys.append(key)
        if key == "Escape" and self.page.closes_on_escape:
            self.page.detail_open = False


class _FakeLocator:
    def __init__(self, page: "_FakePage", selector: str) -> None:
        self.page = page
        self.selector = selector

    @property
    def first(self) -> "_FakeLocator":
        return self

    def count(self) -> int:
        if self.selector == self.page.dialog_selector:
            return 1
        return 1 if self.selector == self.page.close_selector else 0

    def is_visible(self) -> bool:
        if self.selector == self.page.dialog_selector:
            return self.page.detail_open
        return self.page.detail_open and self.selector == self.page.close_selector

    def get_attribute(self, name: str) -> str | None:
        if self.selector == self.page.dialog_selector:
            return self.page.dialog_attributes.get(name)
        return None

    def wait_for(self, *, state: str, timeout: int) -> None:
        assert state == "hidden"
        if self.page.detail_open:
            raise TimeoutError("item-detail dialog is still visible")

    def click(self) -> None:
        self.page.clicks.append(self.selector)
        if self.selector == self.page.close_selector:
            self.page.detail_open = False


class _FakePage:
    def __init__(
        self,
        dialog_selector: str,
        *,
        detail_open: bool = False,
        dialog_attributes: dict[str, str] | None = None,
        closes_on_escape: bool = False,
        close_selector: str | None = None,
    ) -> None:
        self.dialog_selector = dialog_selector
        self.detail_open = detail_open
        self.dialog_attributes = dialog_attributes or {}
        self.closes_on_escape = closes_on_escape
        self.close_selector = close_selector
        self.keys: list[str] = []
        self.clicks: list[str] = []
        self.reloads = 0
        self.keyboard = _FakeKeyboard(self)

    def locator(self, selector: str) -> _FakeLocator:
        return _FakeLocator(self, selector)

    def reload(self, *, wait_until: str) -> None:
        self.reloads += 1
        self.detail_open = False


@pytest.mark.parametrize("capture", CAPTURES, ids=lambda path: path.parents[1].name)
def test_dismiss_detail_dialog_does_nothing_without_an_open_dialog(capture: Path) -> None:
    namespace = _namespace(capture)
    page = _FakePage(namespace["DETAIL_DIALOG"])
    assert namespace["dismiss_detail_dialog"](page) == "no open item-detail dialog"
    assert page.keys == []
    assert page.clicks == []
    assert page.reloads == 0


@pytest.mark.parametrize("capture", CAPTURES, ids=lambda path: path.parents[1].name)
def test_dismiss_detail_dialog_ignores_a_non_dialog_detail_panel(capture: Path) -> None:
    namespace = _namespace(capture)
    page = _FakePage(namespace["DETAIL_DIALOG"], detail_open=True)
    assert namespace["dismiss_detail_dialog"](page) == "no open item-detail dialog"
    assert page.keys == []
    assert page.reloads == 0


@pytest.mark.parametrize("capture", CAPTURES, ids=lambda path: path.parents[1].name)
def test_dismiss_detail_dialog_closes_with_escape(capture: Path) -> None:
    namespace = _namespace(capture)
    page = _FakePage(
        namespace["DETAIL_DIALOG"],
        detail_open=True,
        dialog_attributes={"open": ""},
        closes_on_escape=True,
    )
    assert (
        namespace["dismiss_detail_dialog"](page)
        == "closed item-detail dialog with Escape"
    )
    assert page.keys == ["Escape"]
    assert page.reloads == 0


@pytest.mark.parametrize("capture", CAPTURES, ids=lambda path: path.parents[1].name)
def test_dismiss_detail_dialog_uses_a_close_control_when_escape_is_ignored(
    capture: Path,
) -> None:
    namespace = _namespace(capture)
    close_selector = namespace["DETAIL_CLOSE_SELECTORS"][1]
    page = _FakePage(
        namespace["DETAIL_DIALOG"],
        detail_open=True,
        dialog_attributes={"open": ""},
        close_selector=close_selector,
    )
    detail = namespace["dismiss_detail_dialog"](page)
    assert close_selector in detail
    assert page.clicks == [close_selector]
    assert page.reloads == 0


@pytest.mark.parametrize("capture", CAPTURES, ids=lambda path: path.parents[1].name)
def test_dismiss_detail_dialog_reloads_when_the_dialog_cannot_be_closed(
    capture: Path,
) -> None:
    namespace = _namespace(capture)
    page = _FakePage(
        namespace["DETAIL_DIALOG"], detail_open=True, dialog_attributes={"open": ""}
    )
    detail = namespace["dismiss_detail_dialog"](page)
    assert detail.startswith("reloaded page")
    assert page.reloads == 1


@pytest.mark.parametrize("capture", CAPTURES, ids=lambda path: path.parents[1].name)
def test_download_rank_detail_lists_the_observed_ranks(capture: Path) -> None:
    rank_detail = _namespace(capture)["download_rank_detail"]
    assert rank_detail([{"rank": 1}, {"rank": 2}, {"rank": 3}]) == "ranks=[1, 2, 3]"


@pytest.mark.parametrize("capture", CAPTURES, ids=lambda path: path.parents[1].name)
def test_download_rank_detail_explains_rows_without_a_rank(capture: Path) -> None:
    rank_detail = _namespace(capture)["download_rank_detail"]
    detail = rank_detail([{"id": "a"}, {"id": "b"}])
    assert detail.startswith("ranks=[None, None]")
    assert "no rank field for row(s) [1, 2]" in detail


@pytest.mark.parametrize("capture", CAPTURES, ids=lambda path: path.parents[1].name)
def test_download_rank_detail_distinguishes_a_null_rank(capture: Path) -> None:
    rank_detail = _namespace(capture)["download_rank_detail"]
    assert "rank is null for row(s) [1]" in rank_detail([{"rank": None}])


@pytest.mark.parametrize("capture", CAPTURES, ids=lambda path: path.parents[1].name)
def test_download_rank_detail_explains_a_non_list_payload(capture: Path) -> None:
    rank_detail = _namespace(capture)["download_rank_detail"]
    assert rank_detail({"items": []}) == "ranks=missing (payload is dict, not a list)"


@pytest.mark.parametrize("capture", CAPTURES, ids=lambda path: path.parents[1].name)
def test_download_check_dismisses_the_detail_dialog_before_export(capture: Path) -> None:
    text = capture.read_text(encoding="utf-8")
    assert text.index("dialog = dismiss_detail_dialog(page)") < text.index(
        "expect_download"
    )
    assert "download_rank_detail(payload)" in text
