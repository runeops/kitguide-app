"""AW-11 fixup 2: one process-wide space ledger shared by every writer.

`portable_steward.storage` keeps ONE thread-safe reservation ledger per volume (`volume_for`). Every
writer reserves what it is about to write; a check passes only when free space covers the reserve plus
every outstanding reservation on that volume, its own new one included. For a writer Kitguide controls
(receive_file) bytes already flushed are in free space, so its reservation only counts
`reserved - written`. Reservations are released in `finally`. (Browser downloads reserve the whole
download instead: tests/test_aw11_browser_reservation.py.)

Free space is stubbed through `portable_steward.storage.shutil.disk_usage` from a shared count of the
bytes really written; nothing here contacts anything but the 127.0.0.1 servers this file starts.
"""

import ctypes
import os
from pathlib import Path
import sys
import tempfile
import threading
import types
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from addon_files import StewardError, receive_file  # noqa: E402
from portable_steward import storage  # noqa: E402
from portable_steward.storage import RESERVE_BYTES, Reservation, SpaceGuard, require_space, reserve  # noqa: E402
from test_aw11_space_guard import KiB, Server, Usage, WINDOW, Workspace  # noqa: E402

BLOCK = 16 * KiB


class SharedDisk:
    """One stubbed volume shared by every thread: `capacity` minus the bytes now in `paths`."""

    def __init__(self, capacity, paths):
        self.capacity, self.paths, self.lowest = capacity, list(paths), capacity
        self.calls = 0

    def used(self):
        total = 0
        for path in self.paths:
            try:
                total += os.path.getsize(path)
            except OSError:
                pass  # not created yet, or already removed
        return total

    def usage(self, _path):
        self.calls += 1
        free = self.capacity - self.used()
        self.lowest = min(self.lowest, free)
        return Usage(free)


def key_of(path):
    return storage.volume_for(Path(path))


class LedgerRuleTests(Workspace):
    """The ledger itself: accounting, shrinking as bytes land, release, the one-off checks."""

    def test_a_one_off_check_counts_every_outstanding_reservation_on_its_volume(self):
        with patch("portable_steward.storage.shutil.disk_usage", return_value=Usage(RESERVE_BYTES + WINDOW + 100)):
            with SpaceGuard(self.root, "test download") as guard:
                guard.observe(0, 0)  # holds one window
                self.assertEqual(storage.outstanding(key_of(self.root)), WINDOW)
                require_space((self.root, 100, "addon review files"))
                error = self.assert_low_space(lambda: require_space((self.root, 101, "addon review files")))
                self.assertIn("addon review files", str(error))
                # Another volume has its own reserve and its own reservations.
                with patch("portable_steward.storage.volume_for", side_effect=lambda path: "other"):
                    require_space((self.root, 101, "addon review files"))
            require_space((self.root, WINDOW + 100, "addon review files"))  # released with the guard

    def test_a_reservation_shrinks_as_its_bytes_land_and_a_transfer_that_just_fits_completes(self):
        written = [0]
        total = 4 * WINDOW
        with patch("portable_steward.storage.shutil.disk_usage",
                   side_effect=lambda _p: Usage(RESERVE_BYTES + total - written[0])), \
                SpaceGuard(self.root, "test download", total) as guard:
            for done in range(0, total, BLOCK):
                guard.observe(done, upcoming=BLOCK)
                written[0] = done + BLOCK  # the block lands on disk
                guard.wrote(written[0])
                self.assertEqual(storage.outstanding(key_of(self.root)), total - written[0])
            guard.observe(total, 0)  # the last byte: free space is exactly the reserve, and that is fine
            # Something else may now use what is left above the reserve: nothing is counted twice.
            self.assertEqual(storage.outstanding(key_of(self.root)), 0)

    def test_held_needs_replace_their_own_earlier_reservation(self):
        with patch("portable_steward.storage.shutil.disk_usage", return_value=Usage(RESERVE_BYTES + 3 * WINDOW)):
            with Reservation() as held:
                require_space((self.root, 3 * WINDOW, "a"), hold=held)
                require_space((self.root, 3 * WINDOW, "a"), hold=held)  # a re-check, not a second claim
                with Reservation() as other:
                    self.assert_low_space(lambda: require_space((self.root, 1, "b"), hold=other))
                    held.wrote(WINDOW)
                    require_space((self.root, WINDOW, "b"), hold=other)
                    self.assertEqual(storage.outstanding(key_of(self.root)), 3 * WINDOW)

    def test_aligned_holds_admit_each_need(self):
        with patch("portable_steward.storage.shutil.disk_usage", return_value=Usage(RESERVE_BYTES + 3 * WINDOW)), \
                Reservation() as first, Reservation() as second:
            require_space((self.root, WINDOW, "a"), (self.root, WINDOW, "b"), (self.root, WINDOW, "c"),
                          hold=[first, None, second])
            self.assertEqual(storage.outstanding(key_of(self.root)), 2 * WINDOW)
            with self.assertRaises(ValueError):
                require_space((self.root, 1, "a"), (self.root, 1, "b"), hold=[first])

    def test_reservations_are_released_on_success_failure_and_interrupt(self):
        def reader(error):
            sent = [False]

            def read(_n):
                if not sent[0]:
                    sent[0] = True
                    return b"x" * BLOCK
                raise error
            return read
        with patch("portable_steward.storage.shutil.disk_usage", return_value=Usage(10**12)):
            for error in (KeyboardInterrupt(), OSError("dropped"), StewardError("stop", issue_kind="low_space")):
                raised = StewardError if isinstance(error, OSError) else type(error)  # a drop is typed
                with self.subTest(error=type(error).__name__), self.assertRaises(raised):
                    receive_file(reader(error), self.root / "out.zip", what="test")
                self.assertEqual(storage._LEDGER, {})
            receive_file(lambda _n, queue=[b"x" * BLOCK]: queue.pop() if queue else b"", self.root / "ok.zip")
            self.assertEqual(storage._LEDGER, {})
            with self.assertRaises(KeyboardInterrupt), reserve(self.root, WINDOW, "replacement fixture staging"):
                raise KeyboardInterrupt
            self.assertEqual(storage._LEDGER, {})

    def test_a_released_reservation_is_never_admitted_again(self):
        with patch("portable_steward.storage.shutil.disk_usage", return_value=Usage(10**12)):
            guard = SpaceGuard(self.root, "test download")
            guard.observe(0, 0)
            guard.close()
            with self.assertRaises(ValueError):  # a late check after the transfer ended
                guard.observe(WINDOW + 1, BLOCK)
            self.assertEqual(storage._LEDGER, {})

    def test_a_holder_dropped_without_release_does_not_keep_its_bytes(self):
        with patch("portable_steward.storage.shutil.disk_usage", return_value=Usage(10**12)):
            guard = SpaceGuard(self.root, "test download")
            guard.observe(0, 0)
            self.assertEqual(storage.outstanding(key_of(self.root)), WINDOW)
            del guard  # a programming error; the weak ledger lets the bytes go with the holder
            self.assertEqual(storage.outstanding(key_of(self.root)), 0)


class ConcurrentTransferTests(Workspace):
    """(d) Three transfers at once whose next window fits alone but not together."""

    def run_three(self, capacity, size, expected=None):
        paths = [self.root / f"t{index}.zip" for index in range(3)]
        disk = SharedDisk(capacity, paths)
        first_checks = threading.Event()
        start = threading.Barrier(3)
        results = [None] * 3

        def usage(path):
            value = disk.usage(path)
            if disk.calls >= 3:
                first_checks.set()  # every transfer has made its check before the first byte
            return value

        def transfer(index):
            queue = [b"x" * BLOCK] * (size // BLOCK)

            def read(_n):
                first_checks.wait(10)  # nobody writes before all three asked for their window
                return queue.pop() if queue else b""
            start.wait(10)
            try:
                results[index] = receive_file(read, paths[index], expected=expected, what="test")[0]
            except StewardError as error:
                results[index] = error
        with patch("portable_steward.storage.shutil.disk_usage", side_effect=usage):
            threads = [threading.Thread(target=transfer, args=(index,)) for index in range(3)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(30)
        return results, paths, disk

    def test_windows_that_fit_alone_but_not_together_refuse_before_writing_into_the_reserve(self):
        results, paths, disk = self.run_three(RESERVE_BYTES + WINDOW + WINDOW // 2, WINDOW)
        refused = [r for r in results if isinstance(r, StewardError)]
        self.assertEqual(len(refused), 2, results)
        self.assertTrue(all(r.issue_kind == "low_space" for r in refused))
        self.assertEqual([r for r in results if isinstance(r, int)], [WINDOW])
        self.assertGreaterEqual(disk.lowest, RESERVE_BYTES)                # the reserve was never crossed
        self.assertEqual(disk.used(), WINDOW)                                # refused ones wrote nothing
        self.assertEqual(sum(path.exists() for path in paths), 1)

    def test_known_sizes_that_fit_alone_but_not_together(self):
        results, _, disk = self.run_three(RESERVE_BYTES + 2 * WINDOW, 2 * WINDOW, expected=2 * WINDOW)
        self.assertEqual(sum(isinstance(r, StewardError) for r in results), 2, results)
        self.assertGreaterEqual(disk.lowest, RESERVE_BYTES)

    def test_three_that_fit_together_all_complete(self):
        # Room for all three windows (plus one block each that may be in flight between a write and
        # its record in the ledger, which only ever counts against the other writers, never itself).
        results, _, disk = self.run_three(RESERVE_BYTES + 6 * WINDOW + 3 * BLOCK, 2 * WINDOW)
        self.assertEqual(results, [2 * WINDOW] * 3)
        self.assertGreaterEqual(disk.lowest, RESERVE_BYTES)

    def test_prepare_updates_pool_shares_the_ledger(self):
        """The real route: three fetch_github calls at once on one volume (no Content-Length)."""
        import hashlib
        from http.server import BaseHTTPRequestHandler
        from urllib.request import ProxyHandler, build_opener
        import prepare_updates
        body = bytes(range(256)) * 256  # exactly one window

        class Once(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"  # no Content-Length

            def log_message(self, *_):
                pass

            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass
        server = Server(("127.0.0.1", 0), Once)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close(), thread.join(timeout=5)))
        paths = [self.root / f"g{index}.zip" for index in range(3)]
        disk = SharedDisk(RESERVE_BYTES + WINDOW + WINDOW // 2, paths)
        checked = threading.Event()
        results = [None] * 3

        def usage(path):
            value = disk.usage(path)
            if disk.calls >= 3:
                checked.set()
            return value
        original = SpaceGuard.observe

        def observe(guard, written, upcoming):
            original(guard, written, upcoming)
            if written == 0 and upcoming == 0:
                checked.wait(10)  # the admitted transfer writes only after all three checked

        def fetch(index):
            job = {"key": f"g{index}", "asset_url": f"http://127.0.0.1:{server.server_port}/a.zip",
                   "publisher_sha256": hashlib.sha256(body).hexdigest()}
            try:
                results[index] = prepare_updates.fetch_github(job, paths[index])
            except StewardError as error:
                results[index] = error
        with patch.object(prepare_updates, "build_opener", lambda *h: build_opener(ProxyHandler({}), *h)), \
                patch("portable_steward.storage.shutil.disk_usage", side_effect=usage), \
                patch.object(SpaceGuard, "observe", observe):
            threads = [threading.Thread(target=fetch, args=(index,)) for index in range(3)]
            for item in threads:
                item.start()
            for item in threads:
                item.join(30)
        refused = [r for r in results if isinstance(r, StewardError)]
        self.assertEqual(len(refused), 2, results)
        self.assertTrue(all(r.issue_kind == "low_space" for r in refused))
        self.assertGreaterEqual(disk.lowest, RESERVE_BYTES)
        self.assertEqual(sum(path.exists() for path in paths), 1)


class WindowsLedgerKeyTests(Workspace):
    """The ledger key on Windows is `volume_for`'s case-folded volume GUID (kernel32 stubbed on Linux)."""

    def windows(self, mounts):
        def path_name(path, buffer, _):
            buffer.value = "C:\\Games\\" if "games" in path else "D:\\"
            return 1

        def volume_name(mount, buffer, _):
            buffer.value = mounts[mount.value]
            return 1
        kernel = types.SimpleNamespace(GetVolumePathNameW=path_name, GetVolumeNameForVolumeMountPointW=volume_name)
        return [patch.object(storage, "os", types.SimpleNamespace(name="nt")),
                patch.object(ctypes, "WinDLL", lambda *a, **k: kernel, create=True),
                patch.object(ctypes, "get_last_error", lambda: 5, create=True),
                patch.object(ctypes, "WinError", lambda code: OSError(code, "stubbed"), create=True)]

    def hold(self, games):
        """One window held on the games volume (a subclass holds a browser's whole download instead)."""
        guard = SpaceGuard(games, "publisher ZIP download")
        try:
            guard.observe(0, 0)
        except BaseException:
            guard.close()
            raise
        return guard

    def check(self, mounts):
        games, manager = self.root / "games", self.root / "manager"
        games.mkdir()
        manager.mkdir()
        patches = self.windows(mounts)
        for item in patches:
            item.start()
        try:
            with patch("portable_steward.storage.shutil.disk_usage", return_value=Usage(RESERVE_BYTES + WINDOW + 10)), \
                    self.hold(games):
                try:
                    require_space((manager, 11, "addon review files"))
                    return True
                except StewardError as error:
                    self.assertEqual(error.issue_kind, "low_space")
                    return False
        finally:
            for item in reversed(patches):
                item.stop()

    def test_two_mount_points_of_one_volume_share_one_ledger_entry(self):
        self.assertFalse(self.check({"C:\\Games\\": "\\\\?\\Volume{AAAA}\\", "D:\\": "\\\\?\\volume{aaaa}\\"}))

    def test_distinct_volumes_keep_separate_ledger_entries(self):
        self.assertTrue(self.check({"C:\\Games\\": "\\\\?\\Volume{AAAA}\\", "D:\\": "\\\\?\\Volume{BBBB}\\"}))


if __name__ == "__main__":
    unittest.main()
