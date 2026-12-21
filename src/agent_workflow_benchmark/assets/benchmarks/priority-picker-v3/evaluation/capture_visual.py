from __future__ import annotations

import argparse
import importlib.metadata
import json
import shutil
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

FAVICON_PATHS = {"/favicon.ico"}


def browser_path(lock: dict[str, Any]) -> str:
    for candidate in lock["browser_executable_candidates"]:
        if Path(candidate).is_file():
            return candidate
    for name in ("chromium", "chromium-browser", "google-chrome"):
        found = shutil.which(name)
        if found:
            return found
    raise RuntimeError("no Chromium executable matches the visual runtime lock")


def check(id_: str, passed: bool, detail: str) -> dict[str, Any]:
    return {"id": id_, "passed": bool(passed), "detail": detail}


def classify_console_error(
    entry: dict[str, Any],
    response_statuses: dict[str, int] | None = None,
) -> str:
    """Classify one captured console error for the live-app check.

    ``benign-resource-404`` is the browser's automatic favicon request when the
    application serves no icon: it is browser noise, not page behavior.  Every
    other failed resource request is a blocking ``resource-404`` because it may
    be a missing script, stylesheet, or data file.  ``console-error`` covers
    everything else, and JavaScript exceptions are captured separately as page
    errors and are always blocking.
    """
    text = str(entry.get("text", ""))
    url = str(entry.get("url", ""))
    status = (response_statuses or {}).get(url)
    missing_resource = "Failed to load resource" in text and (
        status == 404 or "status of 404" in text
    )
    if not missing_resource:
        return "console-error"
    if urlparse(url).path in FAVICON_PATHS:
        return "benign-resource-404"
    return "resource-404"


def summarize_live_errors(
    *,
    console_errors: list[dict[str, Any]],
    page_errors: list[str],
    navigation_errors: list[str],
    response_statuses: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Return distinguishable live-page error categories.

    Only ``blocking_error_count`` gates ``ui.live-app``.  Benign browser noise
    remains visible in the observations instead of being silently dropped.
    """
    classified = [
        {**entry, "classification": classify_console_error(entry, response_statuses)}
        for entry in console_errors
    ]
    benign = [
        entry for entry in classified
        if entry["classification"] == "benign-resource-404"
    ]
    blocking_console = [
        entry for entry in classified
        if entry["classification"] != "benign-resource-404"
    ]
    return {
        "console_errors": [str(entry.get("text", "")) for entry in console_errors],
        "page_errors": list(page_errors),
        "navigation_errors": list(navigation_errors),
        "benign_errors": [str(entry.get("text", "")) for entry in benign],
        "blocking_console_errors": [
            str(entry.get("text", "")) for entry in blocking_console
        ],
        "classified_console_errors": classified,
        "blocking_error_count": (
            len(blocking_console) + len(page_errors) + len(navigation_errors)
        ),
    }


def page_error_detail(error: object) -> str:
    """Describe an uncaught page error with its first JavaScript stack frame."""
    message = str(error)
    stack = getattr(error, "stack", "") or ""
    for line in str(stack).splitlines():
        frame = line.strip()
        if frame.startswith("at "):
            return f"pageerror:{message} at {frame[3:]}"
    return f"pageerror:{message}"


def empty_state_credited(
    initial_item_count: int,
    visible_item_count: int,
    text: str,
) -> bool:
    """Credit a no-match empty state only when the app rendered data first.

    A page whose script crashed before rendering can display an "empty backlog"
    message that is indistinguishable from a legitimate empty result. Requiring
    an initial render keeps a crash from earning empty-state credit.
    """
    return (
        initial_item_count > 0
        and visible_item_count == 0
        and any(term in text for term in ("no ", "empty", "match"))
    )


def solution_check(
    id_: str,
    operation: Callable[[], tuple[bool, str]],
) -> dict[str, Any]:
    """Convert solution/UI failures into scored check failures.

    Only benchmark infrastructure/runtime failures should become harness failures.
    Missing controls, unsupported UI choices, JavaScript errors, and application
    behavior are solution outcomes and must remain scoreable evidence.
    """
    try:
        passed, detail = operation()
        return check(id_, passed, detail)
    except Exception as exc:
        return check(id_, False, f"solution check failed: {type(exc).__name__}: {exc}")


DETAIL_DIALOG = '[data-testid="item-detail"]'
DETAIL_CLOSE_SELECTORS = (
    '[data-testid="item-detail"] [data-testid="close-detail"]',
    '[data-testid="item-detail"] [aria-label*="close" i]',
    '[data-testid="item-detail"] button.close',
    '[data-testid="item-detail"] button:has-text("×")',
)


def detail_dialog_open(page: Any) -> bool:
    """Return whether the item-detail element is an open dialog.

    Some applications render item detail as a permanently visible panel; only
    a dialog-like element (native ``<dialog open>``, ``aria-modal``, or
    ``role="dialog"``) can intercept the export click.
    """
    try:
        detail = page.locator(DETAIL_DIALOG)
        if detail.count() == 0 or not detail.first.is_visible():
            return False
        first = detail.first
        return bool(
            first.get_attribute("open") is not None
            or first.get_attribute("aria-modal") == "true"
            or first.get_attribute("role") == "dialog"
        )
    except Exception:
        return False


def dismiss_detail_dialog(page: Any, *, timeout: int = 1500) -> str:
    """Close an item-detail dialog left open by an earlier probe.

    The dialog is solution-owned, so no single dismissal mechanism is
    guaranteed: try Escape first, then a close control, and finally reload the
    page to restore a usable state.  Returns a short description for the check
    detail.
    """
    if not detail_dialog_open(page):
        return "no open item-detail dialog"
    detail = page.locator(DETAIL_DIALOG).first
    page.keyboard.press("Escape")
    try:
        detail.wait_for(state="hidden", timeout=timeout)
    except Exception:
        pass
    if not detail_dialog_open(page):
        return "closed item-detail dialog with Escape"
    for selector in DETAIL_CLOSE_SELECTORS:
        control = page.locator(selector)
        if control.count() and control.first.is_visible():
            control.first.click()
            try:
                detail.wait_for(state="hidden", timeout=timeout)
            except Exception:
                pass
            if not detail_dialog_open(page):
                return f"closed item-detail dialog via {selector}"
    page.reload(wait_until="domcontentloaded")
    return "reloaded page to restore from an unclosable item-detail dialog"


def download_rank_detail(payload: Any) -> str:
    """Describe the exported rank sequence, or exactly why it is unavailable.

    A row count alone cannot distinguish six rows ranked 1..6 from six rows
    with no ``rank`` field; the ui.download detail includes this description so
    the assessment itself shows which case happened.
    """
    if not isinstance(payload, list):
        return f"ranks=missing (payload is {type(payload).__name__}, not a list)"
    if not payload:
        return "ranks=[] (empty export)"
    ranks: list[Any] = []
    missing: dict[str, list[int]] = {}
    for position, item in enumerate(payload, 1):
        if not isinstance(item, dict):
            ranks.append(None)
            missing.setdefault(f"row is {type(item).__name__}", []).append(position)
            continue
        rank = item.get("rank")
        ranks.append(rank)
        if "rank" not in item:
            missing.setdefault("no rank field", []).append(position)
        elif rank is None:
            missing.setdefault("rank is null", []).append(position)
    detail = f"ranks={ranks!r}"
    if missing:
        detail += " (" + "; ".join(
            f"{reason} for row(s) {positions}" for reason, positions in missing.items()
        ) + ")"
    return detail


def write_failure(
    output: Path,
    lock: dict[str, Any],
    error: Exception,
    url: str,
    *,
    runtime: dict[str, Any] | None = None,
) -> None:
    output.mkdir(parents=True, exist_ok=True)
    (output / "assessment.json").write_text(
        json.dumps(
            {
                "schema": "agent-workflow/priority-picker-visual-assessment/v2",
                "capture_state": "harness_failure",
                "url": url,
                "runtime_lock": lock,
                "runtime": runtime or {},
                "checks": [check("capture-harness", False, f"{type(error).__name__}: {error}")],
                "screenshots": [],
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", required=True)
    parser.add_argument("--worktree", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--runtime-lock", type=Path, required=True)
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    lock = json.loads(args.runtime_lock.read_text(encoding="utf-8"))

    runtime: dict[str, Any] = {}
    try:
        from playwright.sync_api import sync_playwright

        executable = browser_path(lock)
        screenshots: list[dict[str, Any]] = []
        checks: list[dict[str, Any]] = []
        console_errors: list[dict[str, Any]] = []
        page_errors: list[str] = []
        navigation_errors: list[str] = []
        response_failures: dict[str, int] = {}
        observations: dict[str, Any] = {
            "live": {},
            "download": {"rows": None, "json_download": False, "filename": None},
            "empty_invalid": {"empty_ok": False, "invalid_ok": False},
            "factor_descriptions": {},
            "visual_hierarchy": {},
            "status_styling": {},
            "export_feedback": {},
            "debug": {},
        }

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                headless=True,
                executable_path=executable,
                args=["--no-sandbox"],
            )
            actual_playwright = importlib.metadata.version("playwright")
            actual_browser = browser.version
            runtime_match = (
                actual_playwright == lock["playwright_version"]
                and actual_browser == lock["browser_version"]
            )
            runtime = {
                "playwright_version": actual_playwright,
                "browser_version": actual_browser,
                "browser_executable": executable,
                "runtime_match": runtime_match,
            }

            desktop_page = None
            overflow_results: list[bool] = []

            def record_page_error(error: object) -> None:
                page_errors.append(page_error_detail(error))

            for viewport in lock["viewports"]:
                context = browser.new_context(
                    viewport={"width": viewport["width"], "height": viewport["height"]},
                    device_scale_factor=lock["device_scale_factor"],
                    locale=lock["locale"],
                    timezone_id=lock["timezone"],
                    color_scheme=lock["color_scheme"],
                    reduced_motion=lock["reduced_motion"],
                    accept_downloads=True,
                )
                page = context.new_page()
                page.on(
                    "response",
                    lambda response: response_failures.setdefault(
                        response.url, response.status
                    )
                    if response.status >= 400
                    else None,
                )
                page.on(
                    "console",
                    lambda message: console_errors.append(
                        {
                            "text": f"console:{message.type}:{message.text}",
                            "url": str((message.location or {}).get("url", "")),
                        }
                    )
                    if message.type == "error"
                    else None,
                )
                page.on(
                    "pageerror",
                    record_page_error,
                )
                try:
                    page.goto(args.url, wait_until="domcontentloaded", timeout=15000)
                    page.wait_for_timeout(250)
                except Exception as exc:
                    navigation_errors.append(
                        f"{viewport['id']}:{type(exc).__name__}:{exc}"
                    )

                try:
                    overflow = bool(
                        page.evaluate(
                            "document.documentElement.scrollWidth > "
                            "document.documentElement.clientWidth"
                        )
                    )
                    overflow_results.append(not overflow)
                except Exception:
                    overflow_results.append(False)

                path = output / f"{viewport['id']}.png"
                try:
                    page.screenshot(path=str(path), full_page=True)
                    dom = output / f"{viewport['id']}.html"
                    dom.write_text(page.content(), encoding="utf-8")
                    screenshots.append(
                        {
                            "id": viewport["id"],
                            "path": str(path),
                            "width": viewport["width"],
                            "height": viewport["height"],
                        }
                    )
                except Exception as exc:
                    navigation_errors.append(
                        f"{viewport['id']}-evidence:{type(exc).__name__}:{exc}"
                    )

                if viewport["id"] == "desktop":
                    desktop_page = page
                else:
                    context.close()

            if desktop_page is None:
                raise RuntimeError("visual runtime lock has no desktop viewport")
            page = desktop_page

            def live_app() -> tuple[bool, str]:
                app_count = page.locator('[data-testid="priority-app"]').count()
                item_count = page.locator('[data-testid="priority-item"]').count()
                live_errors = summarize_live_errors(
                    console_errors=console_errors,
                    page_errors=page_errors,
                    navigation_errors=navigation_errors,
                    response_statuses=response_failures,
                )
                observations["live"] = {
                    "app_count": app_count,
                    "item_count": item_count,
                    "runtime_match": runtime_match,
                    "console_error_count": len(console_errors),
                    "page_error_count": len(page_errors),
                    "navigation_error_count": len(navigation_errors),
                    "benign_error_count": len(live_errors["benign_errors"]),
                    "blocking_error_count": live_errors["blocking_error_count"],
                    "console_errors": live_errors["console_errors"],
                    "page_errors": live_errors["page_errors"],
                    "navigation_errors": live_errors["navigation_errors"],
                    "benign_errors": live_errors["benign_errors"],
                    "resource_errors": [
                        {"url": url, "status": status}
                        for url, status in sorted(response_failures.items())
                    ],
                }
                # Runtime-lock verification is a harness guardrail on the
                # capture, not application behavior; ui.live-app reports it but
                # does not fold it into the solution check.
                passed = (
                    app_count == 1
                    and item_count > 0
                    and live_errors["blocking_error_count"] == 0
                )
                return (
                    passed,
                    "live URL loaded; "
                    f"playwright={actual_playwright}; browser={actual_browser}; "
                    f"app_count={app_count}; item_count={item_count}; "
                    f"blocking_errors={live_errors['blocking_error_count']}; "
                    f"benign_errors={live_errors['benign_errors']}; "
                    f"page_errors={live_errors['page_errors']}; "
                    f"console_errors={live_errors['console_errors']}; "
                    f"resource_errors={observations['live']['resource_errors']}; "
                    f"navigation_errors={navigation_errors}",
                )

            checks.append(solution_check("ui.live-app", live_app))

            # Dedicated pre-interaction render count: the empty-state gate must
            # not depend on a later probe that can fail before recording a count.
            initial_render_count = page.locator('[data-testid="priority-item"]').count()
            observations["live"]["initial_render_count"] = initial_render_count

            def labels_landmark() -> tuple[bool, str]:
                labels = {
                    testid: page.locator(
                        f'label:has([data-testid="{testid}"])'
                    ).count()
                    for testid in (
                        "search-input",
                        "status-filter",
                        "risk-filter",
                        "sort-control",
                    )
                }
                main_count = page.locator("main").count()
                return (
                    all(value == 1 for value in labels.values()) and main_count == 1,
                    f"labels={labels}; main_count={main_count}",
                )

            checks.append(solution_check("ui.labels-landmark", labels_landmark))

            def search_filter_sort() -> tuple[bool, str]:
                items = page.locator('[data-testid="priority-item"]')
                initial_count = items.count()
                page.locator('[data-testid="search-input"]').fill("checkout")
                page.wait_for_timeout(50)
                search_ids = items.evaluate_all(
                    "nodes => nodes.map(node => node.dataset.id)"
                )
                page.locator('[data-testid="search-input"]').fill("")
                page.locator('[data-testid="status-filter"]').select_option("blocked")
                page.wait_for_timeout(50)
                status_count = items.count()
                page.locator('[data-testid="status-filter"]').select_option("all")

                before_ids = items.evaluate_all(
                    "nodes => nodes.map(node => node.dataset.id)"
                )
                sort_control = page.locator('[data-testid="sort-control"]')
                current_sort = sort_control.input_value()
                sort_values = sort_control.locator("option").evaluate_all(
                    "nodes => nodes.map(node => node.value)"
                )
                alternate = next(
                    (value for value in sort_values if value and value != current_sort),
                    None,
                )
                if alternate is None:
                    sort_changed = False
                    after_ids = before_ids
                else:
                    sort_control.select_option(alternate)
                    page.wait_for_timeout(50)
                    after_ids = items.evaluate_all(
                        "nodes => nodes.map(node => node.dataset.id)"
                    )
                    sort_changed = before_ids != after_ids

                passed = (
                    initial_count == 6
                    and search_ids == ["BKL-101"]
                    and status_count == 1
                    and alternate is not None
                    and sort_changed
                )
                return (
                    passed,
                    f"initial={initial_count}; search={search_ids}; blocked={status_count}; "
                    f"sort_options={sort_values}; selected={alternate}; "
                    f"before={before_ids}; after={after_ids}",
                )

            checks.append(solution_check("ui.search-filter-sort", search_filter_sort))

            def keyboard_detail() -> tuple[bool, str]:
                first = page.locator('[data-testid="priority-item"]').first
                first.focus()
                page.keyboard.press("Enter")
                detail_text = page.locator('[data-testid="item-detail"]').inner_text()
                passed = len(detail_text) > 60 and all(
                    term in detail_text.lower()
                    for term in ("impact", "urgency", "effort", "confidence", "risk")
                )
                return (
                    passed,
                    "keyboard activation detail="
                    + repr(detail_text[:300]),
                )

            checks.append(solution_check("ui.keyboard-detail", keyboard_detail))

            def visible_focus() -> tuple[bool, str]:
                search = page.locator('[data-testid="search-input"]')
                search.focus()
                focus_style = page.evaluate(
                    """() => {
                        const s = getComputedStyle(document.activeElement);
                        return {outlineStyle:s.outlineStyle, outlineWidth:s.outlineWidth,
                                boxShadow:s.boxShadow, borderColor:s.borderColor};
                    }"""
                )
                passed = (
                    focus_style["outlineStyle"] != "none"
                    and focus_style["outlineWidth"] not in {"0px", "0"}
                ) or focus_style["boxShadow"] != "none"
                return passed, f"computed active-control style={focus_style}"

            checks.append(solution_check("ui.visible-focus", visible_focus))

            checks.append(
                check(
                    "ui.responsive",
                    len(overflow_results) == len(lock["viewports"])
                    and all(overflow_results),
                    f"no-overflow results={overflow_results}; "
                    f"captured={len(screenshots)}/{len(lock['viewports'])}",
                )
            )

            def download_check() -> tuple[bool, str]:
                dialog = dismiss_detail_dialog(page)
                page.locator('[data-testid="search-input"]').fill("")
                page.locator('[data-testid="status-filter"]').select_option("all")
                with page.expect_download(timeout=5000) as download_info:
                    page.locator('[data-testid="export-button"]').click()
                download = download_info.value
                download_path = output / "priority-ordering.json"
                download.save_as(str(download_path))
                payload = json.loads(download_path.read_text(encoding="utf-8"))
                observations["download"] = {
                    "rows": len(payload) if isinstance(payload, list) else None,
                    "json_download": download.suggested_filename.endswith(".json") and isinstance(payload, list),
                    "filename": download.suggested_filename,
                    "ranks_complete": isinstance(payload, list) and [item.get("rank") for item in payload] == list(range(1, len(payload) + 1)),
                }
                passed = (
                    download.suggested_filename.endswith(".json")
                    and isinstance(payload, list)
                    and len(payload) == 6
                    and [item.get("rank") for item in payload] == list(range(1, 7))
                )
                return (
                    passed,
                    f"dialog={dialog}; filename={download.suggested_filename}; "
                    f"rows={len(payload) if isinstance(payload, list) else 'invalid'}; "
                    f"{download_rank_detail(payload)}",
                )

            checks.append(solution_check("ui.download", download_check))

            def empty_invalid() -> tuple[bool, str]:
                page.locator('[data-testid="search-input"]').fill(
                    "no-such-backlog-item"
                )
                page.wait_for_timeout(50)
                empty_text = (
                    page.locator('[data-testid="priority-list"]').inner_text().lower()
                )
                initial_render_count = int(
                    observations["live"].get("initial_render_count", 0) or 0
                )
                empty_ok = empty_state_credited(
                    initial_render_count,
                    page.locator('[data-testid="priority-item"]').count(),
                    empty_text,
                )

                invalid_context = browser.new_context(
                    viewport={"width": 800, "height": 700},
                    accept_downloads=True,
                )
                try:
                    invalid_page = invalid_context.new_page()
                    invalid_page.route(
                        "**/api/items",
                        lambda route: route.fulfill(
                            status=422,
                            content_type="application/json",
                            body=json.dumps(
                                {"error": "synthetic invalid backlog"}
                            ),
                        ),
                    )
                    invalid_page.goto(
                        args.url,
                        wait_until="domcontentloaded",
                        timeout=15000,
                    )
                    invalid_page.wait_for_timeout(250)
                    invalid_text = invalid_page.locator("body").inner_text().lower()
                    invalid_ok = any(
                        term in invalid_text
                        for term in ("unable", "error", "invalid", "try again")
                    )
                finally:
                    invalid_context.close()
                observations["empty_invalid"] = {
                    "empty_ok": empty_ok,
                    "invalid_ok": invalid_ok,
                }
                return (
                    empty_ok and invalid_ok,
                    f"initial_render_items={initial_render_count}; "
                    f"empty_text={empty_text[:200]!r}; invalid_state={invalid_ok}",
                )

            checks.append(solution_check("ui.empty-invalid", empty_invalid))
            checks.append(
                check(
                    "ui.script-errors",
                    not page_errors,
                    "page_errors=" + repr(list(dict.fromkeys(page_errors))),
                )
            )

            # Restore the populated default state before BM5 product/styling checks.
            page.locator('[data-testid="search-input"]').fill("")
            if page.locator('[data-testid="status-filter"]').count():
                page.locator('[data-testid="status-filter"]').select_option("all")
            if page.locator('[data-testid="risk-filter"]').count():
                page.locator('[data-testid="risk-filter"]').select_option("all")
            page.wait_for_timeout(75)

            def factor_descriptions() -> tuple[bool, str]:
                helpers = page.locator('[data-testid="factor-help"]')
                count = helpers.count()
                factors = helpers.evaluate_all(
                    "nodes => nodes.map(node => node.dataset.factor)"
                ) if count else []
                required = {"impact", "urgency", "effort", "confidence", "risk"}
                focus_ok: dict[str, bool] = {}
                hover_ok: dict[str, bool] = {}
                texts: dict[str, str] = {}
                for factor in sorted(required):
                    trigger = page.locator(
                        f'[data-testid="factor-help"][data-factor="{factor}"]'
                    ).first
                    if trigger.count() != 1:
                        focus_ok[factor] = False
                        hover_ok[factor] = False
                        continue
                    trigger.focus()
                    page.wait_for_timeout(40)
                    tooltip = page.locator(
                        '[data-testid="factor-tooltip"][role="tooltip"]:visible'
                    )
                    focus_text = tooltip.last.inner_text().strip() if tooltip.count() else ""
                    focus_ok[factor] = len(focus_text) >= 8
                    trigger.hover()
                    page.wait_for_timeout(40)
                    tooltip = page.locator(
                        '[data-testid="factor-tooltip"][role="tooltip"]:visible'
                    )
                    hover_text = tooltip.last.inner_text().strip() if tooltip.count() else ""
                    hover_ok[factor] = len(hover_text) >= 8
                    texts[factor] = hover_text or focus_text
                passed = (
                    required.issubset(set(factors))
                    and all(focus_ok.get(name, False) for name in required)
                    and all(hover_ok.get(name, False) for name in required)
                )
                observations["factor_descriptions"] = {
                    "count": count,
                    "factors": factors,
                    "focus_ok": focus_ok,
                    "hover_ok": hover_ok,
                    "texts": texts,
                }
                return passed, (
                    f"factor_count={count}; factors={factors}; "
                    f"focus_ok={focus_ok}; hover_ok={hover_ok}"
                )

            checks.append(
                solution_check("ui.factor-descriptions", factor_descriptions)
            )

            def visual_hierarchy() -> tuple[bool, str]:
                items = page.locator('[data-testid="priority-item"]')
                item_count = items.count()
                summary_count = page.locator('[data-testid="summary-strip"]').count()
                control_count = page.locator('[data-testid="control-panel"]').count()
                score_count = page.locator('[data-testid="priority-score"]').count()
                top_flags = (
                    items.evaluate_all(
                        "nodes => nodes.map(node => node.dataset.priorityTier || '')"
                    )
                    if item_count
                    else []
                )
                style_signatures = (
                    items.evaluate_all(
                        """nodes => nodes.map(node => {
                            const s = getComputedStyle(node);
                            return [s.backgroundColor, s.borderColor, s.borderLeftColor,
                                    s.borderLeftWidth, s.boxShadow, s.fontWeight].join('|');
                        })"""
                    )
                    if item_count
                    else []
                )
                top_style_distinct = (
                    item_count >= 4
                    and len(set(style_signatures[:3])) >= 1
                    and any(sig != style_signatures[3] for sig in style_signatures[:3])
                )
                selected_visible = False
                if item_count:
                    first = items.first
                    first.click()
                    page.wait_for_timeout(40)
                    selected_attr = first.get_attribute("aria-selected")
                    first_style = first.evaluate(
                        """node => {
                            const s = getComputedStyle(node);
                            return [s.backgroundColor, s.borderColor, s.boxShadow].join('|');
                        }"""
                    )
                    comparison = (
                        items.nth(3).evaluate(
                            """node => {
                                const s = getComputedStyle(node);
                                return [s.backgroundColor, s.borderColor, s.boxShadow].join('|');
                            }"""
                        )
                        if item_count >= 4
                        else ""
                    )
                    selected_visible = selected_attr == "true" and first_style != comparison
                passed = (
                    summary_count == 1
                    and control_count == 1
                    and item_count >= 4
                    and score_count >= item_count
                    and top_flags[:3] == ["top", "top", "top"]
                    and top_style_distinct
                    and selected_visible
                )
                observations["visual_hierarchy"] = {
                    "summary_count": summary_count,
                    "control_count": control_count,
                    "item_count": item_count,
                    "score_count": score_count,
                    "top_flags": top_flags,
                    "top_style_distinct": top_style_distinct,
                    "selected_visible": selected_visible,
                }
                return passed, (
                    f"summary={summary_count}; controls={control_count}; "
                    f"items={item_count}; scores={score_count}; top_flags={top_flags[:4]}; "
                    f"top_style_distinct={top_style_distinct}; "
                    f"selected_visible={selected_visible}"
                )

            checks.append(solution_check("ui.visual-hierarchy", visual_hierarchy))

            def status_styling() -> tuple[bool, str]:
                badges = page.locator('[data-testid="status-badge"]')
                count = badges.count()
                rows = (
                    badges.evaluate_all(
                        """nodes => nodes.map(node => {
                            const s = getComputedStyle(node);
                            return {
                                status: node.dataset.status || node.textContent.trim().toLowerCase(),
                                style: [s.backgroundColor, s.color, s.borderColor].join('|')
                            };
                        })"""
                    )
                    if count
                    else []
                )
                by_status: dict[str, set[str]] = {}
                for row in rows:
                    by_status.setdefault(str(row["status"]), set()).add(str(row["style"]))
                statuses = sorted(by_status)
                styles = {next(iter(values)) for values in by_status.values() if values}
                passed = len(statuses) >= 3 and len(styles) >= 3
                observations["status_styling"] = {
                    "badge_count": count,
                    "statuses": statuses,
                    "distinct_style_count": len(styles),
                }
                return passed, (
                    f"badge_count={count}; statuses={statuses}; "
                    f"distinct_styles={len(styles)}"
                )

            checks.append(solution_check("ui.status-styling", status_styling))

            def export_feedback() -> tuple[bool, str]:
                status = page.locator('[data-testid="export-status"]')
                visible = status.count() == 1 and status.is_visible()
                text = status.inner_text().strip() if visible else ""
                passed = visible and "json" in text.lower() and any(
                    term in text.lower() for term in ("export", "download", "saved")
                )
                observations["export_feedback"] = {
                    "visible": visible,
                    "text": text,
                }
                return passed, f"visible={visible}; text={text!r}"

            checks.append(solution_check("ui.export-feedback", export_feedback))

            def debug_observability() -> tuple[bool, str]:
                toggle = page.locator('[data-testid="debug-toggle"]')
                panel = page.locator('[data-testid="debug-panel"]')
                if toggle.count() != 1 or panel.count() != 1:
                    observations["debug"] = {
                        "toggle_count": toggle.count(),
                        "panel_count": panel.count(),
                    }
                    return False, (
                        f"toggle_count={toggle.count()}; panel_count={panel.count()}"
                    )
                hidden_default = not panel.is_visible()
                before_ids = page.locator('[data-testid="priority-item"]').evaluate_all(
                    "nodes => nodes.map(node => node.dataset.id)"
                )
                toggle.click()
                page.wait_for_timeout(75)
                visible = panel.is_visible()

                bound = page.locator('[data-testid="debug-bound-controls"]')
                bound_text = bound.inner_text().lower() if bound.count() == 1 else ""
                required_controls = {
                    "search-input", "status-filter", "risk-filter", "sort-control",
                    "export-button", "priority-item", "debug-toggle",
                }
                bound_ok = all(name in bound_text for name in required_controls)

                request = page.locator('[data-testid="debug-data-request"]')
                request_data = request.evaluate(
                    """node => ({
                        source: node.dataset.source || '',
                        status: node.dataset.status || '',
                        requestCount: node.dataset.requestCount || '',
                        itemCount: node.dataset.itemCount || ''
                    })"""
                ) if request.count() == 1 else {}
                try:
                    request_count = int(request_data.get("requestCount", "0"))
                    debug_item_count = int(request_data.get("itemCount", "-1"))
                except (TypeError, ValueError):
                    request_count = 0
                    debug_item_count = -1
                request_ok = (
                    bool(request_data.get("source"))
                    and str(request_data.get("status", "")).lower()
                    in {"200", "ok", "loaded", "success"}
                    and request_count >= 1
                    and debug_item_count == len(before_ids)
                )

                state = page.locator('[data-testid="debug-state"]')
                state_before = state.evaluate(
                    """node => ({
                        search: node.dataset.search ?? null,
                        statusFilter: node.dataset.statusFilter ?? null,
                        riskFilter: node.dataset.riskFilter ?? null,
                        sort: node.dataset.sort ?? null,
                        selectedId: node.dataset.selectedId ?? null
                    })"""
                ) if state.count() == 1 else {}
                page.locator('[data-testid="search-input"]').fill("checkout")
                page.wait_for_timeout(75)
                state_after = state.evaluate(
                    """node => ({
                        search: node.dataset.search ?? null,
                        statusFilter: node.dataset.statusFilter ?? null,
                        riskFilter: node.dataset.riskFilter ?? null,
                        sort: node.dataset.sort ?? null,
                        selectedId: node.dataset.selectedId ?? null
                    })"""
                ) if state.count() == 1 else {}
                state_updates = (
                    state_before.get("search") == ""
                    and state_after.get("search") == "checkout"
                    and state_after.get("statusFilter") is not None
                    and state_after.get("riskFilter") is not None
                    and bool(state_after.get("sort"))
                )
                page.locator('[data-testid="search-input"]').fill("")
                page.wait_for_timeout(40)

                errors = page.locator('[data-testid="debug-errors"]')
                errors_data = errors.evaluate(
                    """node => ({
                        count: node.dataset.count ?? null,
                        text: node.textContent.trim()
                    })"""
                ) if errors.count() == 1 else {}
                try:
                    error_count = int(errors_data.get("count"))
                    errors_ok = error_count >= 0 and bool(errors_data.get("text"))
                except (TypeError, ValueError):
                    error_count = -1
                    errors_ok = False

                after_ids = page.locator('[data-testid="priority-item"]').evaluate_all(
                    "nodes => nodes.map(node => node.dataset.id)"
                )
                non_destructive = before_ids == after_ids
                passed = (
                    hidden_default and visible and bound_ok and request_ok
                    and state_updates and errors_ok and non_destructive
                )
                observations["debug"] = {
                    "hidden_by_default": hidden_default,
                    "visible_when_enabled": visible,
                    "bound_controls_ok": bound_ok,
                    "request": request_data,
                    "request_ok": request_ok,
                    "state_before": state_before,
                    "state_after": state_after,
                    "state_updates": state_updates,
                    "error_count": error_count,
                    "errors_ok": errors_ok,
                    "non_destructive": non_destructive,
                }
                return passed, (
                    f"hidden_default={hidden_default}; visible={visible}; "
                    f"bound_ok={bound_ok}; request_ok={request_ok}; "
                    f"state_updates={state_updates}; errors_ok={errors_ok}; "
                    f"non_destructive={non_destructive}"
                )

            checks.append(
                solution_check("ui.debug-observability", debug_observability)
            )
            browser.close()

        assessment = {
            "schema": "agent-workflow/priority-picker-visual-assessment/v2",
            "capture_state": "complete",
            "url": args.url,
            "runtime_lock": lock,
            "runtime": runtime,
            "checks": checks,
            "observations": observations,
            "screenshots": screenshots,
        }
        (output / "assessment.json").write_text(
            json.dumps(assessment, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        return 0
    except Exception as exc:
        write_failure(output, lock, exc, args.url, runtime=runtime)
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
