"""Command-line entry point for pathguard."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .extract import PathEscapeError, extract_manifest
from .manifest import ManifestError, load_manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="pathguard",
        description="Extract a JSON manifest below a chosen root directory.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    extract = subparsers.add_parser("extract", help="extract a JSON manifest")
    extract.add_argument("--root", type=Path, required=True, help="destination root")
    extract.add_argument("--manifest", type=Path, required=True, help="manifest JSON file")
    args = parser.parse_args(argv)

    if args.command == "extract":
        try:
            entries = load_manifest(args.manifest)
            written = extract_manifest(args.root, entries)
        except (ManifestError, PathEscapeError) as error:
            print(f"error: {error}", file=sys.stderr)
            return 2
        print(f"extracted {len(written)} files")
        return 0

    parser.error(f"unknown command: {args.command}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
