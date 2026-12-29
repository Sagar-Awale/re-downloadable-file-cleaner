"""End-to-end tests for Re-downloadable file cleaner using a local HTTP server."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Optional

from rdfc.cli import main as cli_main
from rdfc.operations import OperationError, find_files, restore_file, swap_file
from rdfc.origins import LinuxOriginStore, WindowsOriginStore, get_origin_store
from rdfc.placeholder import (
    PlaceholderError,
    placeholder_path_for,
    read_placeholder,
)
from rdfc.transfer import TransferError


class _LocalTestServer:
    """Small in-process HTTP server for test files and failure modes."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.interrupt_after: dict[str, int] = {}
        self.during_get: Optional[Callable[[], None]] = None

        server_ref = self

        class Handler(BaseHTTPRequestHandler):
            def do_HEAD(self) -> None:
                data = server_ref.files.get(self.path)
                if data is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()

            def do_GET(self) -> None:
                data = server_ref.files.get(self.path)
                if data is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()

                cut = server_ref.interrupt_after.get(self.path)
                if cut is not None:
                    self.wfile.write(data[:cut])
                    self.wfile.flush()
                    # Abruptly drop the connection mid-transfer.
                    self.close_connection = True
                    return

                if server_ref.during_get is not None:
                    server_ref.during_get()
                self.wfile.write(data)

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                pass

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        host, port = self._httpd.server_address
        return f"http://{host}:{port}"

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=5)


class TestRedownloadableFileCleaner(unittest.TestCase):
    def setUp(self) -> None:
        self.server = _LocalTestServer()
        self.server.start()
        self.tmpdir = tempfile.TemporaryDirectory(prefix="rdfc-test-")
        self.root = Path(self.tmpdir.name)
        self.origins = get_origin_store()

    def tearDown(self) -> None:
        self.server.stop()
        self.tmpdir.cleanup()

    def _create_sample_file(
        self,
        name: str,
        content: bytes,
        url: str | None = None,
        mtime_ns: int = 1_700_000_000_000_000_000,
    ) -> Path:
        path = self.root / name
        path.write_bytes(content)
        if url is not None:
            self.origins.set_url(path, url)
        os.utime(path, ns=(mtime_ns, mtime_ns))
        return path

    def test_dead_link_is_ignored_by_find_and_refused_by_swap(self) -> None:
        content = b"file whose link is now 404" * 20
        dead_url = f"{self.server.base_url}/missing.bin"
        sample = self._create_sample_file("missing.bin", content, url=dead_url)

        self.assertEqual(find_files(self.root), [])

        with self.assertRaises(TransferError):
            swap_file(sample, apply=True)

        self.assertTrue(sample.exists())
        self.assertEqual(sample.read_bytes(), content)
        self.assertFalse(placeholder_path_for(sample).exists())

    def test_changed_online_file_is_not_swapped_or_restored(self) -> None:
        original = b"A" * 4096
        changed_same_size = b"B" * 4096
        url = f"{self.server.base_url}/archive.bin"

        # 1. File changed online before swap -> swap must refuse and leave file alone.
        self.server.files["/archive.bin"] = changed_same_size
        sample = self._create_sample_file("archive.bin", original, url=url)

        with self.assertRaises(OperationError):
            swap_file(sample, apply=True)

        self.assertTrue(sample.exists())
        self.assertEqual(sample.read_bytes(), original)
        self.assertFalse(placeholder_path_for(sample).exists())

        # 2. File matches during swap, then changes online before restore -> restore must refuse.
        self.server.files["/archive.bin"] = original
        swap_res = swap_file(sample, apply=True)
        self.assertFalse(sample.exists())
        self.assertTrue(swap_res.placeholder_path.exists())

        self.server.files["/archive.bin"] = changed_same_size
        with self.assertRaises(TransferError):
            restore_file(swap_res.placeholder_path)

        self.assertFalse(sample.exists())
        self.assertTrue(swap_res.placeholder_path.exists())
        self.assertEqual(
            [p.name for p in self.root.iterdir()],
            [swap_res.placeholder_path.name],
        )

    def test_interrupted_restore_leaves_placeholder_and_cleans_partial_file(self) -> None:
        content = os.urandom(200_000)
        url = f"{self.server.base_url}/large.bin"
        self.server.files["/large.bin"] = content
        sample = self._create_sample_file("large.bin", content, url=url)

        swap_res = swap_file(sample, apply=True)
        self.assertFalse(sample.exists())
        self.assertTrue(swap_res.placeholder_path.exists())

        # Drop connection after 50 KB of the 200 KB file.
        self.server.interrupt_after["/large.bin"] = 50_000
        with self.assertRaises(TransferError):
            restore_file(swap_res.placeholder_path)

        # Original not created, placeholder still intact, no temp files left behind.
        self.assertFalse(sample.exists())
        self.assertTrue(swap_res.placeholder_path.exists())
        self.assertEqual(
            [p.name for p in self.root.iterdir()],
            [swap_res.placeholder_path.name],
        )

    def test_full_find_swap_and_restore_cycle(self) -> None:
        small_bytes = b"small sample payload" * 10
        big_bytes = os.urandom(150_000)
        local_only_bytes = b"no origin url here" * 500

        small_url = f"{self.server.base_url}/small.bin"
        big_url = f"{self.server.base_url}/big.bin"
        self.server.files["/small.bin"] = small_bytes
        self.server.files["/big.bin"] = big_bytes

        expected_mtime_ns = 1_680_000_000_000_000_000
        small_file = self._create_sample_file("small.bin", small_bytes, url=small_url)
        big_file = self._create_sample_file(
            "big.bin", big_bytes, url=big_url, mtime_ns=expected_mtime_ns
        )
        self._create_sample_file("local_only.bin", local_only_bytes, url=None)

        # 1. Find lists only files with working saved URLs, largest first.
        found = find_files(self.root)
        self.assertEqual([c.path for c in found], [big_file, small_file])
        self.assertEqual(found[0].size, len(big_bytes))
        self.assertEqual(found[0].url, big_url)

        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            rc = cli_main(["find", str(self.root)])
        self.assertEqual(rc, 0)
        lines = stdout.getvalue().strip().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertIn("big.bin", lines[0])
        self.assertIn("small.bin", lines[1])

        # 2. Dry-run swap (default) verifies and reports, but makes no disk changes.
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            rc = cli_main(["swap", str(big_file)])
        self.assertEqual(rc, 0)
        self.assertIn("[dry-run]", stdout.getvalue())
        self.assertTrue(big_file.exists())
        self.assertFalse(placeholder_path_for(big_file).exists())

        # 3. Swap with --apply replaces the file with a tiny placeholder.
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            rc = cli_main(["swap", str(big_file), "--apply"])
        self.assertEqual(rc, 0)
        self.assertFalse(big_file.exists())

        placeholder_path = placeholder_path_for(big_file)
        self.assertTrue(placeholder_path.exists())
        self.assertLess(placeholder_path.stat().st_size, 1024)

        meta = read_placeholder(placeholder_path)
        self.assertEqual(meta.url, big_url)
        self.assertEqual(meta.original_name, "big.bin")
        self.assertEqual(meta.size, len(big_bytes))
        self.assertEqual(meta.sha256, hashlib.sha256(big_bytes).hexdigest())
        self.assertEqual(meta.mtime_ns, expected_mtime_ns)

        # 4. Restore fetches the file back with original name, content, date, and URL.
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            rc = cli_main(["restore", str(placeholder_path)])
        self.assertEqual(rc, 0)
        self.assertFalse(placeholder_path.exists())
        self.assertTrue(big_file.exists())
        self.assertEqual(big_file.read_bytes(), big_bytes)
        self.assertEqual(big_file.stat().st_mtime_ns, expected_mtime_ns)
        self.assertEqual(self.origins.get_url(big_file), big_url)

    def test_file_saved_again_during_the_online_check_is_kept(self) -> None:
        original = os.urandom(50_000)
        edited = b"new work" + original
        self.server.files["/notes.bin"] = original
        sample = self._create_sample_file(
            "notes.bin", original, url=f"{self.server.base_url}/notes.bin"
        )

        self.server.during_get = lambda: sample.write_bytes(edited)
        with self.assertRaises(OperationError) as caught:
            swap_file(sample, apply=True)

        self.assertIn("changed while it was being checked", str(caught.exception))
        self.assertEqual(sample.read_bytes(), edited)
        self.assertFalse(placeholder_path_for(sample).exists())

    def test_restore_brings_back_permissions(self) -> None:
        content = b"#!/bin/sh\necho hello\n"
        self.server.files["/tool.sh"] = content
        sample = self._create_sample_file(
            "tool.sh", content, url=f"{self.server.base_url}/tool.sh"
        )
        sample.chmod(0o755)

        swapped = swap_file(sample, apply=True)
        restore_file(swapped.placeholder_path)
        self.assertEqual(sample.stat().st_mode & 0o777, 0o755)

        # A placeholder written before permissions were saved still restores.
        swapped = swap_file(sample, apply=True)
        data = json.loads(swapped.placeholder_path.read_text())
        del data["mode"]
        swapped.placeholder_path.write_text(json.dumps(data))
        restore_file(swapped.placeholder_path)
        self.assertEqual(sample.stat().st_mode & 0o777, 0o644)

        swapped = swap_file(sample, apply=True)
        data["mode"] = 0o4755
        swapped.placeholder_path.write_text(json.dumps(data))
        with self.assertRaises(PlaceholderError):
            read_placeholder(swapped.placeholder_path)

    def test_links_that_expire_are_not_offered_or_swapped(self) -> None:
        content = b"works today, gone tomorrow" * 50
        for index, query in enumerate(
            (
                "X-Amz-Expires=3600&X-Amz-Signature=abc",
                "Expires=1700000000&Signature=abc&Key-Pair-Id=k",
                "sp=r&se=2026-12-29T00%3A00%3A00Z&sig=abc",
            )
        ):
            address = f"/signed{index}.bin?{query}"
            self.server.files[address] = content
            sample = self._create_sample_file(
                f"signed{index}.bin", content, url=self.server.base_url + address
            )
            with self.assertRaises(OperationError):
                swap_file(sample, apply=True)
            self.assertEqual(sample.read_bytes(), content)
        self.assertEqual(find_files(self.root), [])

        # An ordinary address with other parameters is still offered.
        self.server.files["/plain.bin?version=2"] = content
        plain = self._create_sample_file(
            "plain.bin", content, url=f"{self.server.base_url}/plain.bin?version=2"
        )
        self.assertEqual([c.path for c in find_files(self.root)], [plain])

    @unittest.skipIf(
        hasattr(os, "geteuid") and os.geteuid() == 0, "root can read every file"
    )
    def test_find_skips_a_file_it_cannot_read_and_carries_on(self) -> None:
        content = b"readable file" * 100
        url = f"{self.server.base_url}/ok.bin"
        self.server.files["/ok.bin"] = content
        readable = self._create_sample_file("ok.bin", content, url=url)
        locked = self._create_sample_file("locked.bin", content, url=url)
        locked.chmod(0)

        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            rc = cli_main(["find", str(self.root)])
        self.assertEqual(rc, 0)
        self.assertIn(str(readable), stdout.getvalue())
        self.assertNotIn("locked.bin", stdout.getvalue())
        self.assertIn("Skipped", stderr.getvalue())
        self.assertIn("locked.bin", stderr.getvalue())

    def test_windows_and_linux_origin_placeholders_exist(self) -> None:
        self.assertIsInstance(get_origin_store("win32"), WindowsOriginStore)
        self.assertIsInstance(get_origin_store("linux"), LinuxOriginStore)
        with self.assertRaises(NotImplementedError):
            WindowsOriginStore().get_url(self.root / "any.bin")
        with self.assertRaises(NotImplementedError):
            LinuxOriginStore().get_url(self.root / "any.bin")


if __name__ == "__main__":
    unittest.main()
