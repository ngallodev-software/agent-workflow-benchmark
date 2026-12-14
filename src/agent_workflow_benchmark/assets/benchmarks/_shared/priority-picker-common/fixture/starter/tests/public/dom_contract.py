"""Static DOM-contract checks shared by the priority-picker public tests.

The web UI is plain HTML and JavaScript: ``app.js`` binds controls by CSS id
while ``index.html`` declares them.  When the two drift apart -- for example
``app.js`` looks up ``#export-button`` but the markup only exposes
``data-testid="export-button"`` -- a top-level ``addEventListener`` throws
before the app renders anything.  The visual stage used to be the first place
that noticed; these checks let the public tests notice instead.
"""
from __future__ import annotations

import re
from pathlib import Path

# Direct id lookups: $("#id"), document.querySelector("#id"), getElementById,
# and the common byId helper.
_LOOKUP_PATTERNS = (
    re.compile(r"""\$\s*\(\s*["']#([A-Za-z][\w-]*)["']"""),
    re.compile(r"""querySelector(?:All)?\s*\(\s*["']#([A-Za-z][\w-]*)["']"""),
    re.compile(r"""getElementById\s*\(\s*["']([^"']+)["']"""),
    re.compile(r"""\bbyId\s*\(\s*["']([^"']+)["']"""),
)
# Ids can also be collected in arrays and looked up later, for example
# ["#search-input", "#status-filter"].forEach((selector) => $(selector)).
_SELECTOR_LITERAL = re.compile(r"""["']#([A-Za-z][\w-]*)["']""")
# CSS hex colors are the common non-selector use of a "#..." string literal.
_HEX_COLOR = re.compile(r"^(?:[0-9a-fA-F]{3,4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")
# Ids created from JavaScript are not in the served markup but are valid
# lookup targets, so accept literal assignments and markup built in strings.
_DYNAMIC_ID_PATTERNS = (
    re.compile(r"""(?<!dataset)\.id\s*=\s*["']([^"']+)["']"""),
    re.compile(r"""setAttribute\s*\(\s*["']id["']\s*,\s*["']([^"']+)["']"""),
    re.compile(r"""(?<!dataset\.)(?<![-\w])id\s*=\s*["']([^"']+)["']"""),
)
_HTML_ID = re.compile(r"""(?<![-\w])id\s*=\s*["']([^"']+)["']""")
_TESTID = re.compile(r"""data-testid\s*=\s*["']([^"']+)["']""")


def id_contract_violations(app_js: str, index_html: str) -> list[str]:
    """Return looked-up ids that the DOM never provides.

    Both static markup ids and ids assigned at runtime by ``app.js`` count as
    provided.  The result is sorted and human readable so a failing test can
    print it directly.
    """
    provided = set(_HTML_ID.findall(index_html))
    for pattern in _DYNAMIC_ID_PATTERNS:
        provided.update(pattern.findall(app_js))

    looked_up: set[str] = set()
    for pattern in _LOOKUP_PATTERNS:
        looked_up.update(pattern.findall(app_js))
    for token in _SELECTOR_LITERAL.findall(app_js):
        if not _HEX_COLOR.match(token):
            looked_up.add(token)

    testids = set(_TESTID.findall(index_html))
    violations: list[str] = []
    for id_ in sorted(looked_up - provided):
        if id_ in testids:
            violations.append(
                f"#{id_} (only data-testid={id_!r} exists in index.html)"
            )
        else:
            violations.append(f"#{id_} (no matching id in index.html)")
    return violations


def web_id_contract_violations(web_dir: Path) -> list[str]:
    """Check one produced web directory; absent starter files are skipped."""
    app_js = web_dir / "app.js"
    index_html = web_dir / "index.html"
    if not app_js.is_file() or not index_html.is_file():
        return []
    return id_contract_violations(
        app_js.read_text(encoding="utf-8", errors="replace"),
        index_html.read_text(encoding="utf-8", errors="replace"),
    )
