from __future__ import annotations

import unittest

from pathguard.manifest import ManifestError, validate_manifest


class ManifestTests(unittest.TestCase):
    def test_rejects_duplicate_members(self) -> None:
        with self.assertRaises(ManifestError):
            validate_manifest(
                {
                    "files": [
                        {"path": "a.txt", "content": "1"},
                        {"path": "a.txt", "content": "2"},
                    ]
                }
            )

    def test_rejects_non_string_path(self) -> None:
        with self.assertRaises(ManifestError):
            validate_manifest({"files": [{"path": 3, "content": "1"}]})

    def test_rejects_non_object_manifest(self) -> None:
        with self.assertRaises(ManifestError):
            validate_manifest(["not", "an", "object"])


if __name__ == "__main__":
    unittest.main()
