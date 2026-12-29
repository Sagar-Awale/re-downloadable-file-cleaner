"""Placeholder file format for swapped files."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

PLACEHOLDER_SUFFIX = ".redownload"
PLACEHOLDER_VERSION = 1


class PlaceholderError(Exception):
    """Raised when a placeholder file is invalid or cannot be read."""


@dataclass(frozen=True)
class Placeholder:
    """Metadata stored in a tiny placeholder file."""

    url: str
    original_name: str
    size: int
    sha256: str
    mtime_ns: int
    mode: Optional[int] = None
    version: int = PLACEHOLDER_VERSION


def placeholder_path_for(file_path: Path) -> Path:
    """Return the placeholder path corresponding to `file_path`."""
    return file_path.with_name(file_path.name + PLACEHOLDER_SUFFIX)


def is_placeholder_path(path: Path) -> bool:
    """Return True if `path` uses the placeholder filename suffix."""
    return path.name.endswith(PLACEHOLDER_SUFFIX)


def write_placeholder(path: Path, placeholder: Placeholder) -> None:
    """Write a placeholder file atomically in its target directory."""
    payload = {
        "version": placeholder.version,
        "url": placeholder.url,
        "original_name": placeholder.original_name,
        "size": placeholder.size,
        "sha256": placeholder.sha256,
        "mtime_ns": placeholder.mtime_ns,
        "mode": placeholder.mode,
    }
    encoded = (json.dumps(payload, indent=2) + "\n").encode("utf-8")

    fd, tmp_name = tempfile.mkstemp(
        dir=path.parent, prefix=".rdfc-placeholder-", suffix=".tmp"
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def read_placeholder(path: Path) -> Placeholder:
    """Read and validate a placeholder file from disk."""
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except Exception as exc:
        raise PlaceholderError(f"Could not read placeholder {path}: {exc}") from exc

    if not isinstance(data, dict):
        raise PlaceholderError(f"Invalid placeholder format in {path}")

    version = data.get("version")
    if version != PLACEHOLDER_VERSION:
        raise PlaceholderError(f"Unsupported placeholder version in {path}: {version}")

    url = data.get("url")
    if not isinstance(url, str):
        raise PlaceholderError(f"Missing or invalid url in {path}")
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise PlaceholderError(f"Invalid HTTP(S) url in {path}: {url}")

    original_name = data.get("original_name")
    if (
        not isinstance(original_name, str)
        or not original_name
        or "/" in original_name
        or "\\" in original_name
        or original_name in (".", "..")
    ):
        raise PlaceholderError(f"Invalid original_name in {path}: {original_name}")

    size = data.get("size")
    if not isinstance(size, int) or isinstance(size, bool) or size < 0:
        raise PlaceholderError(f"Invalid size in {path}: {size}")

    sha256 = data.get("sha256")
    if (
        not isinstance(sha256, str)
        or len(sha256) != 64
        or any(ch not in "0123456789abcdef" for ch in sha256.lower())
    ):
        raise PlaceholderError(f"Invalid sha256 in {path}: {sha256}")

    mtime_ns = data.get("mtime_ns")
    if not isinstance(mtime_ns, int) or isinstance(mtime_ns, bool):
        raise PlaceholderError(f"Invalid mtime_ns in {path}: {mtime_ns}")

    # Optional: placeholders written before permissions were saved have no mode.
    mode = data.get("mode")
    if mode is not None and (
        not isinstance(mode, int) or isinstance(mode, bool) or not 0 <= mode <= 0o777
    ):
        raise PlaceholderError(f"Invalid mode in {path}: {mode}")

    return Placeholder(
        url=url,
        original_name=original_name,
        size=size,
        sha256=sha256.lower(),
        mtime_ns=mtime_ns,
        mode=mode,
        version=version,
    )
