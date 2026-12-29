# Decisions

Design choices made while building the first working framework, guided by the README.

1. **Language and dependencies: Python 3 standard library only**
   - Python 3 is preinstalled on macOS (`/usr/bin/python3`) and provides `ctypes`, `plistlib`, `urllib.request`, `hashlib`, `json`, `argparse`, `http.server`, and `unittest` with zero third-party dependencies.
   - No packaging or virtual environment setup is required: run directly with `python3 -m rdfc`.

2. **Reading macOS `kMDItemWhereFroms` via `libSystem` (`ctypes`)**
   - `rdfc/origins.py` calls `getxattr` / `setxattr` with `XATTR_NOFOLLOW` directly via `/usr/lib/libSystem.B.dylib` instead of spawning `xattr` or `mdls` per file.
   - `kMDItemWhereFroms` is a plist array where browsers typically store `[download_url, referrer_url]` (and sometimes `["", download_url]`). We pick the first non-empty `http://` or `https://` entry so a referrer webpage is not mistaken for the file URL when the primary link is present.
   - `OriginStore` defines a small abstract interface with `WindowsOriginStore` (`Zone.Identifier` NTFS stream) and `LinuxOriginStore` (`user.xdg.origin.url` xattr) stubs so other platforms can be added in one place.

3. **Reachability check in `find`**
   - `find` sends an HTTP `HEAD` request (falling back to `GET` with `Range: bytes=0-0` if a server returns `405` or `501`).
   - If the server reports `Content-Length` (or `Content-Range` total length), it must match the local file size. This avoids listing links that now return an error page or a different file, while keeping `find` fast without downloading every file.
   - Signed links that expire (for example `X-Amz-Expires` or `Expires=`) are never listed or swapped, because they work today but cannot fetch the file back later.
   - A file that cannot be read is reported and skipped, so one locked file does not stop the search.

4. **Placeholder format: `<filename>.redownload` JSON**
   - Replacing `example.dmg` creates `example.dmg.redownload` in the same folder.
   - Storing JSON (`version`, `url`, `original_name`, `size`, `sha256`, `mtime_ns`, `mode`) keeps placeholders tiny (~250 bytes), human-readable, and self-contained so `restore` can verify the exact SHA-256 and restore the original name, nanosecond modification time and permissions.
   - Placeholders are written atomically via a temporary file + `os.replace`, and the original file is only deleted after the placeholder is safely on disk.

5. **Dry-run by default for `swap`**
   - `swap <file>` verifies the local file against the streamed remote file (without writing a second copy to disk) and prints what would happen without modifying anything.
   - Passing `--apply` is required to actually write the placeholder and remove the original file.
   - Checking the online copy can take minutes, so the file is compared again right before it is removed. If it was saved in the meantime, it is kept and the swap is refused.

6. **Safe, atomic `restore` with origin restoration**
   - `restore` streams the download into a temporary file in the target directory while checking size and SHA-256. Any network interruption, size mismatch, or checksum mismatch deletes the temporary file and leaves the placeholder untouched.
   - Only after an exact match does `restore` restore the original modification date (`mtime_ns`), re-save the download URL on the file (`kMDItemWhereFroms`), atomically move it into place, and remove the placeholder.
