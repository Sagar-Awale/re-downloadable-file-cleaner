"""HTTP checks, streaming verification (no disk copy), and safe downloads."""

from __future__ import annotations

import hashlib
import os
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qsl, urlparse

CHUNK_SIZE = 64 * 1024
DEFAULT_TIMEOUT = 15.0
USER_AGENT = "rdfc/0.1"

# Query parameters that mark an address as valid only for a limited time
# (Amazon S3, CloudFront, Google Cloud, Azure and similar signed links).
_EXPIRY_PARAMS = {"x-amz-expires", "x-goog-expires", "expires", "expiry", "exp"}
_AZURE_EXPIRY_PARAMS = {"se", "sig"}


class TransferError(Exception):
    """Raised when a remote check, verification, or download fails."""


def hash_file(path: Path) -> tuple[int, str]:
    """Return `(size_bytes, sha256_hex)` for a local file."""
    hasher = hashlib.sha256()
    total = 0
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(CHUNK_SIZE)
            if not chunk:
                break
            total += len(chunk)
            hasher.update(chunk)
    return total, hasher.hexdigest()


def _parse_int_header(value: Optional[str]) -> Optional[int]:
    if value is None:
        return None
    try:
        parsed = int(value.strip())
    except ValueError:
        return None
    return parsed if parsed >= 0 else None


def _parse_content_range_total(value: Optional[str]) -> Optional[int]:
    if not value or "/" not in value:
        return None
    total_part = value.rsplit("/", 1)[1].strip()
    if total_part == "*":
        return None
    return _parse_int_header(total_part)


def _validate_http_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise TransferError(f"Unsupported URL scheme: {url}")


def url_expires(url: str) -> bool:
    """Return True if `url` is a signed link that stops working after a while."""
    query = parse_qsl(urlparse(url).query, keep_blank_values=True)
    names = {name.lower() for name, _ in query}
    return bool(names & _EXPIRY_PARAMS) or _AZURE_EXPIRY_PARAMS <= names


def check_url_works(
    url: str,
    expected_size: Optional[int] = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> bool:
    """Return True if `url` responds as available (and matches size when reported)."""
    try:
        _validate_http_url(url)
    except TransferError:
        return False

    head_req = urllib.request.Request(
        url, method="HEAD", headers={"User-Agent": USER_AGENT}
    )
    try:
        with urllib.request.urlopen(head_req, timeout=timeout) as resp:
            if resp.status != 200:
                return False
            content_len = _parse_int_header(resp.headers.get("Content-Length"))
            if expected_size is not None and content_len is not None:
                return content_len == expected_size
            return True
    except urllib.error.HTTPError as exc:
        if exc.code not in (405, 501):
            return False
    except Exception:
        return False

    # Fallback when server disallows HEAD: request the first byte only.
    range_req = urllib.request.Request(
        url,
        method="GET",
        headers={"User-Agent": USER_AGENT, "Range": "bytes=0-0"},
    )
    try:
        with urllib.request.urlopen(range_req, timeout=timeout) as resp:
            if resp.status == 206:
                total = _parse_content_range_total(resp.headers.get("Content-Range"))
                if expected_size is not None and total is not None:
                    return total == expected_size
                return True
            if resp.status == 200:
                content_len = _parse_int_header(resp.headers.get("Content-Length"))
                if expected_size is not None and content_len is not None:
                    return content_len == expected_size
                return True
            return False
    except Exception:
        return False


def stream_verify_remote(
    url: str,
    timeout: float = DEFAULT_TIMEOUT,
) -> tuple[int, str]:
    """Stream `url` and return `(size_bytes, sha256_hex)` without writing to disk."""
    _validate_http_url(url)
    req = urllib.request.Request(
        url, method="GET", headers={"User-Agent": USER_AGENT}
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                raise TransferError(f"Unexpected HTTP status {resp.status} for {url}")
            declared_length = _parse_int_header(resp.headers.get("Content-Length"))
            hasher = hashlib.sha256()
            total = 0
            while True:
                chunk = resp.read(CHUNK_SIZE)
                if not chunk:
                    break
                total += len(chunk)
                hasher.update(chunk)
            if declared_length is not None and total != declared_length:
                raise TransferError(
                    f"Incomplete transfer from {url}: got {total} of {declared_length} bytes"
                )
            return total, hasher.hexdigest()
    except TransferError:
        raise
    except Exception as exc:
        raise TransferError(f"Failed to stream {url}: {exc}") from exc


def download_verified(
    url: str,
    dest_dir: Path,
    expected_size: int,
    expected_sha256: str,
    timeout: float = DEFAULT_TIMEOUT,
) -> Path:
    """Download `url` to a temp file in `dest_dir` and verify size and SHA-256.

    On any error or mismatch, the partial temporary file is removed and
    `TransferError` is raised.
    """
    _validate_http_url(url)
    req = urllib.request.Request(
        url, method="GET", headers={"User-Agent": USER_AGENT}
    )
    fd, tmp_name = tempfile.mkstemp(
        dir=dest_dir, prefix=".rdfc-restore-", suffix=".tmp"
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as out_file:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if resp.status != 200:
                    raise TransferError(
                        f"Unexpected HTTP status {resp.status} for {url}"
                    )
                declared_length = _parse_int_header(resp.headers.get("Content-Length"))
                if declared_length is not None and declared_length != expected_size:
                    raise TransferError(
                        f"Remote file size changed: expected {expected_size} bytes, "
                        f"server reported {declared_length} bytes"
                    )

                hasher = hashlib.sha256()
                total = 0
                while True:
                    chunk = resp.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > expected_size:
                        raise TransferError(
                            f"Remote file is larger than expected ({expected_size} bytes)"
                        )
                    out_file.write(chunk)
                    hasher.update(chunk)

                if total != expected_size:
                    raise TransferError(
                        f"Download incomplete: expected {expected_size} bytes, got {total}"
                    )

                actual_sha256 = hasher.hexdigest()
                if actual_sha256 != expected_sha256:
                    raise TransferError(
                        f"Checksum mismatch: expected {expected_sha256}, got {actual_sha256}"
                    )

            out_file.flush()
            os.fsync(out_file.fileno())
        return tmp_path
    except TransferError:
        tmp_path.unlink(missing_ok=True)
        raise
    except Exception as exc:
        tmp_path.unlink(missing_ok=True)
        raise TransferError(f"Download failed for {url}: {exc}") from exc
