"""Core operations: find, swap, and restore."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Optional

from rdfc.origins import OriginStore, get_origin_store
from rdfc.placeholder import (
    Placeholder,
    is_placeholder_path,
    placeholder_path_for,
    read_placeholder,
    write_placeholder,
)
from rdfc.transfer import (
    DEFAULT_TIMEOUT,
    check_url_works,
    download_verified,
    hash_file,
    stream_verify_remote,
    url_expires,
)

DEFAULT_RESTORED_MODE = 0o644


class OperationError(Exception):
    """Raised when a swap or restore cannot safely proceed."""


@dataclass(frozen=True)
class Candidate:
    """A local file with a working saved web address."""

    path: Path
    size: int
    url: str


@dataclass(frozen=True)
class SwapResult:
    """Outcome of a swap (or dry-run swap)."""

    original_path: Path
    placeholder_path: Path
    url: str
    size: int
    sha256: str
    applied: bool


@dataclass(frozen=True)
class RestoreResult:
    """Outcome of restoring a file from a placeholder."""

    placeholder_path: Path
    restored_path: Path
    url: str
    size: int
    sha256: str


def _iter_regular_files(root: Path) -> Iterable[Path]:
    if root.is_symlink():
        return
    if root.is_file():
        yield root
        return
    if not root.is_dir():
        return

    for dirpath, _, filenames in os.walk(root, followlinks=False):
        base = Path(dirpath)
        for name in filenames:
            path = base / name
            if path.is_symlink() or not path.is_file():
                continue
            yield path


def _is_unchanged(path: Path, before: os.stat_result) -> bool:
    """Return True if `path` is still the very file described by `before`."""
    try:
        now = path.lstat()
    except OSError:
        return False
    return (now.st_dev, now.st_ino, now.st_size, now.st_mtime_ns) == (
        before.st_dev,
        before.st_ino,
        before.st_size,
        before.st_mtime_ns,
    )


def find_files(
    root: Path,
    origin_store: Optional[OriginStore] = None,
    timeout: float = DEFAULT_TIMEOUT,
    on_skip: Optional[Callable[[Path, OSError], None]] = None,
) -> list[Candidate]:
    """Find files under `root` whose saved web address still works, largest first.

    Links that expire are left out. A file that cannot be read is reported to
    `on_skip` and does not stop the search.
    """
    store = origin_store or get_origin_store()
    candidates: list[Candidate] = []

    for path in _iter_regular_files(root):
        if is_placeholder_path(path):
            continue
        try:
            url = store.get_url(path)
            size = path.stat().st_size
        except OSError as exc:
            if on_skip is not None:
                on_skip(path, exc)
            continue
        if not url or url_expires(url):
            continue
        if check_url_works(url, expected_size=size, timeout=timeout):
            candidates.append(Candidate(path=path, size=size, url=url))

    candidates.sort(key=lambda c: (-c.size, str(c.path)))
    return candidates


def swap_file(
    file_path: Path,
    apply: bool = False,
    origin_store: Optional[OriginStore] = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> SwapResult:
    """Verify `file_path` against its saved URL and replace it with a placeholder.

    By default (`apply=False`), verifies everything without changing disk state.
    """
    if file_path.is_symlink() or not file_path.is_file():
        raise OperationError(f"Not a regular file: {file_path}")
    if is_placeholder_path(file_path):
        raise OperationError(f"File is already a placeholder: {file_path}")

    placeholder_path = placeholder_path_for(file_path)
    if placeholder_path.exists():
        raise OperationError(f"Placeholder already exists: {placeholder_path}")

    store = origin_store or get_origin_store()
    url = store.get_url(file_path)
    if not url:
        raise OperationError(f"No saved web address found on {file_path}")
    if url_expires(url):
        raise OperationError(
            f"The saved web address of {file_path} expires, so the file could not be "
            "fetched back later; leaving file untouched."
        )

    stat_info = file_path.stat()
    local_size, local_sha256 = hash_file(file_path)

    remote_size, remote_sha256 = stream_verify_remote(url, timeout=timeout)
    if remote_size != local_size or remote_sha256 != local_sha256:
        raise OperationError(
            f"Remote file at {url} does not match {file_path} "
            f"(local: {local_size} bytes / {local_sha256[:12]}..., "
            f"remote: {remote_size} bytes / {remote_sha256[:12]}...); leaving file untouched."
        )

    if apply:
        placeholder = Placeholder(
            url=url,
            original_name=file_path.name,
            size=local_size,
            sha256=local_sha256,
            mtime_ns=stat_info.st_mtime_ns,
            mode=stat_info.st_mode & 0o777,
        )
        write_placeholder(placeholder_path, placeholder)
        # Checking the online copy can take minutes. If the file was saved again
        # in the meantime, the online copy no longer matches it, so keep it.
        if not _is_unchanged(file_path, stat_info):
            placeholder_path.unlink()
            raise OperationError(
                f"{file_path} changed while it was being checked; leaving file untouched."
            )
        file_path.unlink()

    return SwapResult(
        original_path=file_path,
        placeholder_path=placeholder_path,
        url=url,
        size=local_size,
        sha256=local_sha256,
        applied=apply,
    )


def restore_file(
    placeholder_path: Path,
    origin_store: Optional[OriginStore] = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> RestoreResult:
    """Download, verify, and restore the original file described by `placeholder_path`."""
    if placeholder_path.is_symlink() or not placeholder_path.is_file():
        raise OperationError(f"Placeholder not found: {placeholder_path}")

    placeholder = read_placeholder(placeholder_path)
    restored_path = placeholder_path.parent / placeholder.original_name
    if restored_path.exists():
        raise OperationError(
            f"Target file already exists: {restored_path}; refusing to overwrite."
        )

    tmp_path = download_verified(
        url=placeholder.url,
        dest_dir=placeholder_path.parent,
        expected_size=placeholder.size,
        expected_sha256=placeholder.sha256,
        timeout=timeout,
    )

    store = origin_store or get_origin_store()
    try:
        try:
            store.set_url(tmp_path, placeholder.url)
        except NotImplementedError:
            pass
        os.chmod(
            tmp_path,
            DEFAULT_RESTORED_MODE if placeholder.mode is None else placeholder.mode,
        )
        os.utime(tmp_path, ns=(placeholder.mtime_ns, placeholder.mtime_ns))
        os.replace(tmp_path, restored_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise

    placeholder_path.unlink()

    return RestoreResult(
        placeholder_path=placeholder_path,
        restored_path=restored_path,
        url=placeholder.url,
        size=placeholder.size,
        sha256=placeholder.sha256,
    )
