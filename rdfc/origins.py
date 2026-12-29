"""Platform-specific lookup and storage of a file's saved download URL."""

from __future__ import annotations

import ctypes
import errno
import plistlib
import sys
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse


def _first_http_url(urls: list[object]) -> Optional[str]:
    """Return the first valid http(s) URL from a list of metadata entries."""
    for item in urls:
        if not isinstance(item, str):
            continue
        candidate = item.strip()
        if not candidate:
            continue
        parsed = urlparse(candidate)
        if parsed.scheme in ("http", "https") and parsed.netloc:
            return candidate
    return None


class OriginStore(ABC):
    """Interface for reading and writing a file's saved download address."""

    @abstractmethod
    def get_url(self, path: Path) -> Optional[str]:
        """Return the saved HTTP(S) download URL for `path`, or None."""

    @abstractmethod
    def set_url(self, path: Path, url: str) -> None:
        """Save the HTTP(S) download URL on `path`."""


class MacOSOriginStore(OriginStore):
    """Reads and writes macOS `com.apple.metadata:kMDItemWhereFroms` xattrs."""

    ATTR_NAME = b"com.apple.metadata:kMDItemWhereFroms"
    XATTR_NOFOLLOW = 0x0001

    def __init__(self) -> None:
        libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)

        libc.getxattr.argtypes = [
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.c_uint32,
            ctypes.c_int,
        ]
        libc.getxattr.restype = ctypes.c_ssize_t

        libc.setxattr.argtypes = [
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.c_uint32,
            ctypes.c_int,
        ]
        libc.setxattr.restype = ctypes.c_int

        self._libc = libc

    def get_url(self, path: Path) -> Optional[str]:
        raw_path = bytes(path)
        size = self._libc.getxattr(
            raw_path, self.ATTR_NAME, None, 0, 0, self.XATTR_NOFOLLOW
        )
        if size < 0:
            err = ctypes.get_errno()
            if err in (errno.ENOATTR, errno.ENODATA, errno.ENOTSUP, errno.EOPNOTSUPP):
                return None
            raise OSError(err, f"Failed to read kMDItemWhereFroms on {path}")
        if size == 0:
            return None

        buf = ctypes.create_string_buffer(size)
        read_size = self._libc.getxattr(
            raw_path, self.ATTR_NAME, buf, size, 0, self.XATTR_NOFOLLOW
        )
        if read_size < 0:
            err = ctypes.get_errno()
            if err in (errno.ENOATTR, errno.ENODATA):
                return None
            raise OSError(err, f"Failed to read kMDItemWhereFroms on {path}")

        try:
            parsed = plistlib.loads(buf.raw[:read_size])
        except Exception:
            return None

        if not isinstance(parsed, list):
            return None
        return _first_http_url(parsed)

    def set_url(self, path: Path, url: str) -> None:
        data = plistlib.dumps([url], fmt=plistlib.FMT_BINARY)
        rc = self._libc.setxattr(
            bytes(path),
            self.ATTR_NAME,
            data,
            len(data),
            0,
            self.XATTR_NOFOLLOW,
        )
        if rc != 0:
            err = ctypes.get_errno()
            raise OSError(err, f"Failed to write kMDItemWhereFroms on {path}")


class WindowsOriginStore(OriginStore):
    """Placeholder for Windows support via the `Zone.Identifier` NTFS stream.

    On Windows, browsers save the download URL in `<file>:Zone.Identifier`
    under the `[ZoneTransfer]` section as `HostUrl=<url>`.
    """

    def get_url(self, path: Path) -> Optional[str]:
        raise NotImplementedError(
            "Windows origin lookup (Zone.Identifier alternate data stream) is not implemented yet."
        )

    def set_url(self, path: Path, url: str) -> None:
        raise NotImplementedError(
            "Windows origin storage (Zone.Identifier alternate data stream) is not implemented yet."
        )


class LinuxOriginStore(OriginStore):
    """Placeholder for Linux support via the `user.xdg.origin.url` xattr.

    On Linux, browsers and downloaders following the XDG specification store
    the download URL in the `user.xdg.origin.url` extended attribute.
    """

    def get_url(self, path: Path) -> Optional[str]:
        raise NotImplementedError(
            "Linux origin lookup (user.xdg.origin.url extended attribute) is not implemented yet."
        )

    def set_url(self, path: Path, url: str) -> None:
        raise NotImplementedError(
            "Linux origin storage (user.xdg.origin.url extended attribute) is not implemented yet."
        )


def get_origin_store(platform_name: Optional[str] = None) -> OriginStore:
    """Return the OriginStore for the current (or specified) platform."""
    plat = platform_name or sys.platform
    if plat == "darwin":
        return MacOSOriginStore()
    if plat.startswith("win"):
        return WindowsOriginStore()
    if plat.startswith("linux"):
        return LinuxOriginStore()
    raise NotImplementedError(f"Unsupported platform: {plat}")
