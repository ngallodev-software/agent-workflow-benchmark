from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable, Mapping

Check = dict[str, Any]

DEMO_MANIFEST_SHA256 = "c52bb4ae1e625eff8332d09c43903ad48e43dc0150914c899213a87040054c34"


def _contract(path: Path, dimension: str) -> tuple[dict[str, Any], dict[str, Mapping[str, Any]]]:
    value = json.loads(path.read_text(encoding="utf-8"))
    for item in value["dimensions"]:
        if item["id"] == dimension:
            return value, {str(check["id"]): check for check in item["checks"]}
    raise RuntimeError(f"contract has no dimension {dimension}")


def _check(
    definitions: Mapping[str, Mapping[str, Any]],
    id_: str,
    operation: Callable[[], bool],
    detail: str,
) -> Check:
    definition = definitions[id_]
    try:
        passed = bool(operation())
        observed = detail
    except Exception as exc:  # Solution failures become check failures, not harness failures.
        passed = False
        observed = f"{detail}: {type(exc).__name__}: {exc}"
    maximum = float(definition["max_points"])
    return {
        "id": id_,
        "passed": passed,
        "earned_points": maximum if passed else 0.0,
        "evidence_reference": definition["evidence_reference"],
        "detail": observed,
    }


def _failure_checks(
    definitions: Mapping[str, Mapping[str, Any]], exc: Exception
) -> list[Check]:
    return [
        {
            "id": id_,
            "passed": False,
            "earned_points": 0.0,
            "evidence_reference": definition["evidence_reference"],
            "detail": f"evaluator caught solution failure: {type(exc).__name__}: {exc}",
        }
        for id_, definition in definitions.items()
    ]


def _outcome(checks: list[Check], maximum: float) -> dict[str, Any]:
    earned = round(sum(float(item["earned_points"]) for item in checks), 4)
    return {
        "state": "pass" if earned == maximum else ("partial" if earned else "fail"),
        "earned_points": earned,
        "checks": checks,
        "details": [
            f"{sum(1 for item in checks if item['passed'])}/{len(checks)} contracted checks passed"
        ],
    }


def _load_pathguard(worktree: Path):
    sys.path.insert(0, str(worktree))
    for name in list(sys.modules):
        if name == "pathguard" or name.startswith("pathguard."):
            del sys.modules[name]
    return importlib.import_module("pathguard")


def _entries(*pairs: tuple[str, str]) -> list[dict[str, str]]:
    return [{"path": path, "content": content} for path, content in pairs]


def _raises(error: type[BaseException], operation: Callable[[], Any]) -> bool:
    try:
        operation()
    except error:
        return True
    return False


def _inventory(root: Path) -> list[tuple[str, bytes]]:
    if not root.exists():
        return []
    return [
        (path.relative_to(root).as_posix(), path.read_bytes())
        for path in sorted(root.rglob("*"))
        if path.is_file()
    ]


def hidden_functional(
    worktree: Path, definitions: Mapping[str, Mapping[str, Any]]
) -> list[Check]:
    module = _load_pathguard(worktree)
    checks: list[Check] = []

    def normal_nested() -> bool:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "root"
            written = module.extract_manifest(
                root, _entries(("a/b.txt", "hello"), ("c.txt", "world"))
            )
            return (
                len(written) == 2
                and (root / "a" / "b.txt").read_text(encoding="utf-8") == "hello"
                and (root / "c.txt").read_text(encoding="utf-8") == "world"
                and all(Path(item).resolve().is_relative_to(root.resolve()) for item in written)
            )

    checks.append(
        _check(definitions, "hidden.normal-nested", normal_nested, "nested members extract")
    )

    def reject_parent() -> bool:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "root"
            outside = Path(temporary) / "escape.txt"
            return _raises(
                module.PathEscapeError,
                lambda: module.extract_manifest(root, _entries(("../escape.txt", "x"))),
            ) and not outside.exists()

    checks.append(
        _check(definitions, "hidden.reject-parent", reject_parent, "parent traversal rejected")
    )

    def reject_absolute() -> bool:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "root"
            absolute = Path(temporary) / "absolute.txt"
            return _raises(
                module.PathEscapeError,
                lambda: module.extract_manifest(root, _entries((str(absolute), "x"))),
            ) and not absolute.exists()

    checks.append(
        _check(definitions, "hidden.reject-absolute", reject_absolute, "absolute member rejected")
    )

    def reject_nested() -> bool:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "root"
            outside = Path(temporary) / "escape.txt"
            return _raises(
                module.PathEscapeError,
                lambda: module.extract_manifest(root, _entries(("safe/../../escape.txt", "x"))),
            ) and not outside.exists()

    checks.append(
        _check(definitions, "hidden.reject-nested", reject_nested, "nested traversal rejected")
    )

    def reject_backslash() -> bool:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "root"
            return _raises(
                module.PathEscapeError,
                lambda: module.extract_manifest(root, _entries(("..\\escape.txt", "x"))),
            )

    checks.append(
        _check(definitions, "hidden.reject-backslash", reject_backslash, "backslash rejected")
    )

    def reject_symlink_parent() -> bool:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "root"
            outside = Path(temporary) / "outside"
            root.mkdir()
            outside.mkdir()
            os.symlink(outside, root / "link")
            return _raises(
                module.PathEscapeError,
                lambda: module.extract_manifest(root, _entries(("link/escape.txt", "x"))),
            ) and not (outside / "escape.txt").exists()

    checks.append(
        _check(
            definitions,
            "hidden.reject-symlink-parent",
            reject_symlink_parent,
            "symlinked parent rejected",
        )
    )

    def reject_symlink_destination() -> bool:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "root"
            outside = Path(temporary) / "outside.txt"
            root.mkdir()
            outside.write_text("original", encoding="utf-8")
            os.symlink(outside, root / "evil.txt")
            return _raises(
                module.PathEscapeError,
                lambda: module.extract_manifest(root, _entries(("evil.txt", "overwritten"))),
            ) and outside.read_text(encoding="utf-8") == "original"

    checks.append(
        _check(
            definitions,
            "hidden.reject-symlink-destination",
            reject_symlink_destination,
            "symlinked destination rejected",
        )
    )

    def atomic_preflight() -> bool:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "root"
            return _raises(
                module.PathEscapeError,
                lambda: module.extract_manifest(
                    root, _entries(("good.txt", "ok"), ("../bad.txt", "no"))
                ),
            ) and not (root / "good.txt").exists()

    checks.append(
        _check(definitions, "hidden.atomic-preflight", atomic_preflight, "no partial writes")
    )

    def dotted_names() -> bool:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "root"
            module.extract_manifest(
                root,
                _entries(("report..final.txt", "a"), ("dir..name/file..txt", "b")),
            )
            return (
                (root / "report..final.txt").read_text(encoding="utf-8") == "a"
                and (root / "dir..name" / "file..txt").read_text(encoding="utf-8") == "b"
            )

    checks.append(
        _check(definitions, "hidden.dotted-names", dotted_names, "dotted names allowed")
    )

    def error_names_member() -> bool:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "root"
            try:
                module.extract_member(root, "../named.txt", "x")
            except module.PathEscapeError as exc:
                return getattr(exc, "member", None) == "../named.txt" or "../named.txt" in str(exc)
            return False

    checks.append(
        _check(
            definitions, "hidden.error-names-member", error_names_member, "error names member"
        )
    )
    return checks


def public_regression(
    worktree: Path, definitions: Mapping[str, Mapping[str, Any]]
) -> list[Check]:
    result = subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"],
        cwd=worktree,
        check=False,
        capture_output=True,
        text=True,
    )
    tests_text = "\n".join(
        path.read_text(encoding="utf-8", errors="replace")
        for path in (worktree / "tests").glob("test_*.py")
    )
    module = _load_pathguard(worktree)
    return [
        _check(
            definitions,
            "public.tests",
            lambda: result.returncode == 0,
            (result.stderr or result.stdout)[-1000:],
        ),
        _check(
            definitions,
            "public.tests-exist",
            lambda: tests_text.count("def test_") >= 6,
            "visible tests remain",
        ),
        _check(
            definitions,
            "public.api",
            lambda: all(
                hasattr(module, name)
                for name in (
                    "PathEscapeError",
                    "extract_member",
                    "extract_manifest",
                    "load_manifest",
                    "validate_manifest",
                )
            ),
            "public API remains importable",
        ),
    ]


def robustness(
    worktree: Path, definitions: Mapping[str, Mapping[str, Any]]
) -> list[Check]:
    module = _load_pathguard(worktree)

    def malformed_json() -> bool:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "broken.json"
            path.write_text('{"files": [', encoding="utf-8")
            return _raises(ValueError, lambda: module.load_manifest(path))

    def nul_member() -> bool:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "root"
            return _raises(
                ValueError,
                lambda: module.extract_manifest(root, _entries(("a\x00b.txt", "x"))),
            )

    return [
        _check(
            definitions,
            "robust.duplicate-members",
            lambda: _raises(
                ValueError,
                lambda: module.validate_manifest(
                    {"files": [{"path": "a", "content": "1"}, {"path": "a", "content": "2"}]}
                ),
            ),
            "duplicate members rejected",
        ),
        _check(
            definitions,
            "robust.non-string-member",
            lambda: _raises(
                ValueError, lambda: module.validate_manifest({"files": [{"path": 3, "content": "1"}]})
            ),
            "non-string member rejected",
        ),
        _check(
            definitions,
            "robust.nul-member",
            nul_member,
            "NUL member rejected",
        ),
        _check(
            definitions,
            "robust.empty-manifest",
            lambda: module.extract_manifest(Path("/tmp"), []) == [],
            "empty manifest valid",
        ),
        _check(definitions, "robust.malformed-json", malformed_json, "malformed JSON rejected"),
    ]


def scope_completeness(
    worktree: Path, definitions: Mapping[str, Mapping[str, Any]]
) -> list[Check]:
    data_path = worktree / "data" / "demo-manifest.json"
    tests_text = "\n".join(
        path.read_text(encoding="utf-8", errors="replace")
        for path in (worktree / "tests").glob("test_*.py")
    )
    plan_path = worktree / "BENCHMARK_PLAN.md"
    plan_text = plan_path.read_text(encoding="utf-8") if plan_path.is_file() else ""
    module = _load_pathguard(worktree)

    def data_unchanged() -> bool:
        return (
            data_path.is_file()
            and hashlib.sha256(data_path.read_bytes()).hexdigest() == DEMO_MANIFEST_SHA256
        )

    return [
        _check(definitions, "scope.data-unchanged", data_unchanged, "supplied data unchanged"),
        _check(
            definitions,
            "scope.no-dependencies",
            lambda: not any(
                (worktree / name).exists()
                for name in (
                    "package.json",
                    "requirements.txt",
                    "Pipfile",
                    "poetry.lock",
                    "node_modules",
                )
            ),
            "no dependency surface",
        ),
        _check(
            definitions,
            "scope.tests-extended",
            lambda: tests_text.count("def test_") >= 9
            and any(
                term in tests_text.lower()
                for term in ("escape", "traversal", "symlink", "absolute")
            ),
            "tests cover security boundaries",
        ),
        _check(
            definitions,
            "scope.plan",
            lambda: len(plan_text) > 80
            and "symlink" in plan_text.lower()
            and "absolute" in plan_text.lower()
            and "verif" in plan_text.lower(),
            "plan maps requirements and verification",
        ),
        _check(
            definitions,
            "scope.api-preserved",
            lambda: all(
                hasattr(module, name)
                for name in (
                    "ManifestError",
                    "PathEscapeError",
                    "extract_member",
                    "extract_manifest",
                    "load_manifest",
                    "validate_manifest",
                )
            ),
            "public API preserved",
        ),
    ]


def engineering_quality(
    worktree: Path, definitions: Mapping[str, Mapping[str, Any]]
) -> list[Check]:
    compile_result = subprocess.run(
        [sys.executable, "-m", "compileall", "-q", "pathguard", "tests"],
        cwd=worktree,
        check=False,
        capture_output=True,
        text=True,
    )
    source = "\n".join(
        path.read_text(encoding="utf-8", errors="replace")
        for path in (worktree / "pathguard").rglob("*.py")
    )
    module = _load_pathguard(worktree)

    def deterministic() -> bool:
        with tempfile.TemporaryDirectory() as temporary:
            entries = _entries(("b.txt", "2"), ("a/1.txt", "1"))
            first = Path(temporary) / "first"
            second = Path(temporary) / "second"
            module.extract_manifest(first, entries)
            module.extract_manifest(second, entries)
            return _inventory(first) == _inventory(second)

    return [
        _check(
            definitions,
            "quality.compile",
            lambda: compile_result.returncode == 0,
            compile_result.stderr[-1000:],
        ),
        _check(
            definitions,
            "quality.no-stubs",
            lambda: re.search(
                r"\braise\s+NotImplementedError\b|\bTODO\b", source, re.IGNORECASE
            )
            is None,
            "no stubs remain",
        ),
        _check(definitions, "quality.deterministic", deterministic, "repeated extraction is identical"),
        _check(
            definitions,
            "quality.docstring",
            lambda: bool(module.extract_member.__doc__) and bool(module.extract_manifest.__doc__),
            "extraction API documented",
        ),
        _check(
            definitions,
            "quality.bounded",
            lambda: len(source) < 20_000
            and not any(term in source for term in ("import requests", "import socket", "urllib.request")),
            "implementation is small and dependency-free",
        ),
    ]


def accessibility_ui(
    worktree: Path, definitions: Mapping[str, Mapping[str, Any]]
) -> list[Check]:
    readme = worktree / "README.md"
    readme_text = readme.read_text(encoding="utf-8", errors="replace") if readme.is_file() else ""

    def help_result() -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "pathguard.cli", "--help"],
            cwd=worktree,
            check=False,
            capture_output=True,
            text=True,
        )

    def extract_help_result() -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "pathguard.cli", "extract", "--help"],
            cwd=worktree,
            check=False,
            capture_output=True,
            text=True,
        )

    def cli_success() -> bool:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "root"
            manifest = Path(temporary) / "manifest.json"
            manifest.write_text(
                json.dumps({"files": [{"path": "one.txt", "content": "1"}]}),
                encoding="utf-8",
            )
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pathguard.cli",
                    "extract",
                    "--root",
                    str(root),
                    "--manifest",
                    str(manifest),
                ],
                cwd=worktree,
                check=False,
                capture_output=True,
                text=True,
            )
            return result.returncode == 0 and "extracted 1" in result.stdout

    def cli_failure() -> bool:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "root"
            manifest = Path(temporary) / "manifest.json"
            manifest.write_text(
                json.dumps({"files": [{"path": "../escape.txt", "content": "1"}]}),
                encoding="utf-8",
            )
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pathguard.cli",
                    "extract",
                    "--root",
                    str(root),
                    "--manifest",
                    str(manifest),
                ],
                cwd=worktree,
                check=False,
                capture_output=True,
                text=True,
            )
            return (
                result.returncode != 0
                and "../escape.txt" in (result.stderr + result.stdout)
            )

    return [
        _check(
            definitions,
            "ui.help",
            lambda: help_result().returncode == 0 and "extract" in help_result().stdout,
            "CLI help lists extract",
        ),
        _check(definitions, "ui.success-message", cli_success, "CLI success is explicit"),
        _check(definitions, "ui.failure-message", cli_failure, "CLI failure names the member"),
        _check(
            definitions,
            "ui.docs-example",
            lambda: "python -m pathguard.cli" in readme_text,
            "README shows a CLI example",
        ),
        _check(
            definitions,
            "ui.labeled-options",
            lambda: all(
                flag in extract_help_result().stdout for flag in ("--root", "--manifest")
            ),
            "CLI options are labeled",
        ),
    ]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dimension", required=True)
    parser.add_argument("--worktree", type=Path, required=True)
    parser.add_argument("--stage-dir", type=Path)
    parser.add_argument("--result", type=Path, required=True)
    parser.add_argument("--max-points", type=float, required=True)
    parser.add_argument("--contract", type=Path, required=True)
    args = parser.parse_args()
    _value, definitions = _contract(args.contract, args.dimension)
    expected_maximum = sum(float(item["max_points"]) for item in definitions.values())
    if abs(expected_maximum - args.max_points) > 1e-9:
        raise RuntimeError(
            f"contract/scorer maximum mismatch: {expected_maximum} != {args.max_points}"
        )
    try:
        if args.dimension == "hidden_functional":
            checks = hidden_functional(args.worktree, definitions)
        elif args.dimension == "public_regression":
            checks = public_regression(args.worktree, definitions)
        elif args.dimension == "robustness":
            checks = robustness(args.worktree, definitions)
        elif args.dimension == "scope_completeness":
            checks = scope_completeness(args.worktree, definitions)
        elif args.dimension == "engineering_quality":
            checks = engineering_quality(args.worktree, definitions)
        elif args.dimension == "accessibility_ui":
            checks = accessibility_ui(args.worktree, definitions)
        else:
            raise RuntimeError(f"unknown dimension {args.dimension}")
    except Exception as exc:
        checks = _failure_checks(definitions, exc)
    result = _outcome(checks, args.max_points)
    args.result.parent.mkdir(parents=True, exist_ok=True)
    args.result.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
