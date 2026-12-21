"""Downstream consumer of the dispatch board feed.

Reads the JSON board on stdin and prints one line per job. The feed must stay
JSON: this script looks up ``state`` and ``eta_minutes`` on each record.
"""

from __future__ import annotations

import json
import sys


def main() -> int:
    payload = json.load(sys.stdin)
    for entry in payload["jobs"]:
        print(f"{entry['id']} {entry['state']} eta={entry['eta_minutes']}m")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
