from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path

from dispatchkit.board import board_payload, normalize_jobs
from dispatchkit.model import load_jobs

ROOT = Path(__file__).resolve().parents[1]


class BoardTests(unittest.TestCase):
    def test_loads_supplied_jobs(self) -> None:
        self.assertEqual(len(load_jobs(ROOT / "data" / "wednesday-jobs.json")), 6)

    def test_duplicate_ids_collapse_to_one_job(self) -> None:
        jobs = normalize_jobs(load_jobs(ROOT / "data" / "wednesday-jobs.json"))
        self.assertEqual(len(jobs), 5)
        self.assertEqual(len({job.id for job in jobs}), 5)

    def test_payload_has_one_entry_per_job(self) -> None:
        payload = board_payload(
            normalize_jobs(load_jobs(ROOT / "data" / "wednesday-jobs.json")), "08:30"
        )
        self.assertEqual(payload["as_of"], "08:30")
        self.assertEqual(len(payload["jobs"]), 5)
        for entry in payload["jobs"]:
            self.assertEqual(
                set(entry),
                {"id", "priority", "deadline", "status", "state", "eta_minutes"},
            )

    def test_cli_json_flag(self) -> None:
        completed = subprocess.run(
            [
                sys.executable,
                "-m",
                "dispatchkit.cli",
                "board",
                "--jobs",
                "data/wednesday-jobs.json",
                "--as-of",
                "08:30",
                "--json",
            ],
            cwd=ROOT,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["as_of"], "08:30")
        self.assertEqual(len(payload["jobs"]), 5)


if __name__ == "__main__":
    unittest.main()
