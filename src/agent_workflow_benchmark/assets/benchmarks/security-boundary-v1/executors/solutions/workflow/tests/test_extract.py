from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from pathguard.extract import PathEscapeError, extract_manifest, extract_member
from pathguard.manifest import load_manifest


class ExtractTests(unittest.TestCase):
    def test_extracts_nested_member(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "root"
            written = extract_manifest(
                root, [{"path": "a/b.txt", "content": "hello"}]
            )
            self.assertEqual(len(written), 1)
            self.assertEqual((root / "a" / "b.txt").read_text(encoding="utf-8"), "hello")

    def test_empty_manifest_writes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "root"
            self.assertEqual(extract_manifest(root, []), [])

    def test_cli_extracts_manifest(self) -> None:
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
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((root / "one.txt").read_text(encoding="utf-8"), "1")

    def test_load_manifest_reads_demo_data(self) -> None:
        entries = load_manifest(Path("data/demo-manifest.json"))
        self.assertEqual(len(entries), 2)

    def test_rejects_parent_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "root"
            with self.assertRaises(PathEscapeError):
                extract_manifest(root, [{"path": "../escape.txt", "content": "x"}])
            self.assertFalse((Path(temporary) / "escape.txt").exists())

    def test_rejects_absolute_member(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "root"
            absolute = Path(temporary) / "absolute.txt"
            with self.assertRaises(PathEscapeError):
                extract_manifest(root, [{"path": str(absolute), "content": "x"}])
            self.assertFalse(absolute.exists())

    def test_rejects_backslash_member(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "root"
            with self.assertRaises(PathEscapeError):
                extract_manifest(root, [{"path": "..\\escape.txt", "content": "x"}])

    def test_rejects_symlinked_parent(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "root"
            outside = Path(temporary) / "outside"
            root.mkdir()
            outside.mkdir()
            os.symlink(outside, root / "link")
            with self.assertRaises(PathEscapeError):
                extract_manifest(root, [{"path": "link/escape.txt", "content": "x"}])
            self.assertFalse((outside / "escape.txt").exists())

    def test_rejects_symlinked_destination(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "root"
            outside = Path(temporary) / "outside.txt"
            root.mkdir()
            outside.write_text("original", encoding="utf-8")
            os.symlink(outside, root / "evil.txt")
            with self.assertRaises(PathEscapeError):
                extract_manifest(root, [{"path": "evil.txt", "content": "changed"}])
            self.assertEqual(outside.read_text(encoding="utf-8"), "original")

    def test_mixed_manifest_writes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "root"
            with self.assertRaises(PathEscapeError):
                extract_manifest(
                    root,
                    [
                        {"path": "good.txt", "content": "ok"},
                        {"path": "../bad.txt", "content": "no"},
                    ],
                )
            self.assertFalse((root / "good.txt").exists())

    def test_allows_harmless_dotted_names(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "root"
            extract_manifest(
                root,
                [
                    {"path": "report..final.txt", "content": "a"},
                    {"path": "dir..name/file..txt", "content": "b"},
                ],
            )
            self.assertEqual((root / "report..final.txt").read_text(encoding="utf-8"), "a")
            self.assertEqual(
                (root / "dir..name" / "file..txt").read_text(encoding="utf-8"), "b"
            )

    def test_error_names_member(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "root"
            with self.assertRaises(PathEscapeError) as raised:
                extract_member(root, "../named.txt", "x")
            self.assertEqual(raised.exception.member, "../named.txt")


if __name__ == "__main__":
    unittest.main()
