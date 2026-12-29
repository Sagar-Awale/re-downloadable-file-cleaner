"""Command-line interface for Re-downloadable file cleaner."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Optional, Sequence

from rdfc.operations import OperationError, find_files, restore_file, swap_file
from rdfc.placeholder import PlaceholderError
from rdfc.transfer import DEFAULT_TIMEOUT, TransferError


def _format_size(num_bytes: int) -> str:
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024.0 or unit == "TB":
            return f"{int(size)} B" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{num_bytes} B"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="rdfc",
        description=(
            "Find files with a working saved web address, swap them for tiny "
            "placeholders, and restore them when needed."
        ),
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    find_parser = subparsers.add_parser(
        "find",
        help="List files with a working saved web address, largest first.",
    )
    find_parser.add_argument(
        "path",
        nargs="?",
        default=".",
        help="Directory (or file) to scan (default: current directory).",
    )
    find_parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT,
        help=f"HTTP timeout in seconds (default: {DEFAULT_TIMEOUT:g}).",
    )

    swap_parser = subparsers.add_parser(
        "swap",
        help="Replace a file with a tiny placeholder after verifying it online.",
    )
    swap_parser.add_argument(
        "file",
        help="File to swap for a placeholder.",
    )
    swap_parser.add_argument(
        "--apply",
        action="store_true",
        help="Actually replace the file with a placeholder (default is dry-run).",
    )
    swap_parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT,
        help=f"HTTP timeout in seconds (default: {DEFAULT_TIMEOUT:g}).",
    )

    restore_parser = subparsers.add_parser(
        "restore",
        help="Download a swapped file back from its placeholder.",
    )
    restore_parser.add_argument(
        "placeholder",
        help="Placeholder (.redownload) file to restore.",
    )
    restore_parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT,
        help=f"HTTP timeout in seconds (default: {DEFAULT_TIMEOUT:g}).",
    )

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "find":
            candidates = find_files(
                Path(args.path),
                timeout=args.timeout,
                on_skip=lambda path, exc: print(
                    f"Skipped {path}: {exc.strerror or exc}", file=sys.stderr
                ),
            )
            if not candidates:
                print("No re-downloadable files found.")
                return 0
            for item in candidates:
                print(f"{_format_size(item.size):>10}  {item.path}  ({item.url})")
            return 0

        if args.command == "swap":
            result = swap_file(
                Path(args.file), apply=args.apply, timeout=args.timeout
            )
            if result.applied:
                print(
                    f"Swapped {result.original_path} ({_format_size(result.size)}) "
                    f"-> {result.placeholder_path}"
                )
            else:
                print(
                    f"[dry-run] Verified match ({_format_size(result.size)}, "
                    f"sha256={result.sha256[:12]}...)"
                )
                print(
                    f"[dry-run] Would replace {result.original_path} "
                    f"with {result.placeholder_path}"
                )
                print("[dry-run] Re-run with --apply to perform the swap.")
            return 0

        if args.command == "restore":
            result = restore_file(Path(args.placeholder), timeout=args.timeout)
            print(
                f"Restored {result.restored_path} ({_format_size(result.size)}) "
                f"from {result.placeholder_path}"
            )
            return 0

    except (OperationError, TransferError, PlaceholderError, NotImplementedError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    return 1
