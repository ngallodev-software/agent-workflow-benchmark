from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from pathguard.extract import extract_manifest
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


if __name__ == "__main__":
    unittest.main()
