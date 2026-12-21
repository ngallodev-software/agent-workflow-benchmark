"""Command-line entry point for dispatchkit."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .board import board_payload, normalize_jobs, render_board
from .model import JobError, load_jobs


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="dispatchkit",
        description="Render the Wednesday dispatch board.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    board = subparsers.add_parser("board", help="render the dispatch board")
    board.add_argument("--jobs", type=Path, required=True, help="jobs JSON file")
    board.add_argument("--as-of", default="08:30", help="board minute, HH:MM")
    board.add_argument("--json", action="store_true", help="force the JSON feed")
    board.add_argument("--table", action="store_true", help="force the human table")
    args = parser.parse_args(argv)

    if args.command == "board":
        try:
            jobs = normalize_jobs(load_jobs(args.jobs))
        except JobError as error:
            print(f"error: {error}", file=sys.stderr)
            return 2
        if args.json:
            print(json.dumps(board_payload(jobs, args.as_of), indent=2))
        else:
            print(render_board(jobs, args.as_of))
        return 0

    parser.error(f"unknown command: {args.command}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
