"""AW-11: the running free-space guard for a transfer Kitguide itself writes (receive_file).

`portable_steward.storage.SpaceGuard` is the window rule for a writer that asks before each block and
flushes it before recording it: `receive_file` (prepare_updates without Content-Length, a known-size
download whose volume fills up meanwhile). Browser downloads do not use it: they reserve the whole
download up front (`BrowserReservation`, tests/test_aw11_browser_reservation.py). Free space is stubbed
through `portable_steward.storage.shutil.disk_usage`, as the other AW-11 storage tests do; it shrinks as
the transfer writes, so the tests show where the guard stops and that the reserve is never crossed.
Nothing here contacts anything but the 127.0.0.1 servers this file starts.
"""

from collections import namedtuple
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.request import ProxyHandler, build_opener

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from addon_files import StewardError, receive_file  # noqa: E402
from portable_steward import storage  # noqa: E402
from portable_steward.storage import RESERVE_BYTES, SpaceGuard  # noqa: E402

KiB, MiB = 1024, 1024**2
WINDOW = 64 * KiB  # size_policy.SPACE_CHECK_BYTES, scaled down for these tests
Usage = namedtuple("Usage", "free")


class Disk:
    """Free space on one stubbed volume: `start` minus the bytes now written under `root`."""

    def __init__(self, root, start):
        self.root, self.start, self.seen = Path(root), start, []

    def used(self):
        return sum(path.stat().st_size for path in self.root.rglob("*") if path.is_file())

    def usage(self, _path):
        used = self.used()
        self.seen.append(used)
        return Usage(self.start - used)

    def __enter__(self):
        self.patch = patch("portable_steward.storage.shutil.disk_usage", side_effect=self.usage)
        self.patch.start()
        return self

    def __exit__(self, *_):
        self.patch.stop()


class Workspace(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        window = patch("size_policy.SPACE_CHECK_BYTES", WINDOW)
        window.start()
        self.addCleanup(window.stop)
        self.addCleanup(self.assert_ledger_empty)  # runs last: every route released its reservation

    def assert_ledger_empty(self):
        self.assertEqual(storage._LEDGER, {}, "a reservation outlived its transfer")

    def assert_low_space(self, call):
        with self.assertRaises(StewardError) as caught:
            call()
        self.assertEqual(caught.exception.issue_kind, "low_space")
        return caught.exception


class GuardRuleTests(Workspace):
    """The rule itself: window boundaries, the reserve, a declared size."""

    def guard(self, total=None):
        self.needs = []
        real = storage.require_space
        recorder = patch("portable_steward.storage.require_space",
                         side_effect=lambda *needs, **kw: (self.needs.append(needs[0][1]), real(*needs, **kw)))
        recorder.start()
        self.addCleanup(recorder.stop)
        guard = SpaceGuard(self.root, "test download", total)
        self.addCleanup(guard.close)
        return guard

    def test_unknown_size_checks_one_window_at_each_boundary(self):
        guard = self.guard()
        with patch("portable_steward.storage.shutil.disk_usage", return_value=Usage(10**12)):
            guard.observe(0, upcoming=0)                        # before the first byte
            guard.observe(WINDOW - 1, upcoming=1)               # ends exactly on the window: no check
            self.assertEqual(self.needs, [WINDOW])
            guard.observe(WINDOW, upcoming=1)                   # one byte past it: the next window
            self.assertEqual(self.needs, [WINDOW, WINDOW])
            guard.observe(2 * WINDOW - 10, upcoming=10)
            self.assertEqual(len(self.needs), 2)
            guard.observe(2 * WINDOW, upcoming=WINDOW + 5)      # a block larger than a window needs all of it
            self.assertEqual(self.needs[-1], WINDOW + 5)

    def test_the_reserve_is_respected(self):
        with patch("portable_steward.storage.shutil.disk_usage", return_value=Usage(RESERVE_BYTES + WINDOW)), \
                SpaceGuard(self.root, "test download") as guard:
            guard.observe(0, upcoming=0)
        with patch("portable_steward.storage.shutil.disk_usage", return_value=Usage(RESERVE_BYTES + WINDOW - 1)), \
                SpaceGuard(self.root, "test download") as guard:
            error = self.assert_low_space(lambda: guard.observe(0, upcoming=0))
        self.assertIn("for test download", str(error))

    def test_unknown_size_never_reserves_more_than_the_policy_cap_leaves(self):
        guard = self.guard()
        with patch("size_policy.MAX_ARCHIVE_BYTES", WINDOW + 100), \
                patch("portable_steward.storage.shutil.disk_usage", return_value=Usage(10**12)):
            guard.observe(0, upcoming=0)
            guard.observe(WINDOW, upcoming=1)
        self.assertEqual(self.needs, [WINDOW, 100])  # never a blind cap-sized reserve

    def test_a_known_size_is_rechecked_each_window_and_not_after_the_last_byte(self):
        guard = self.guard(total=3 * WINDOW)
        with patch("portable_steward.storage.shutil.disk_usage", return_value=Usage(10**12)):
            guard.observe(0, upcoming=0)
            guard.observe(WINDOW, upcoming=1)
            guard.observe(2 * WINDOW, upcoming=1)
        self.assertEqual(self.needs, [3 * WINDOW, 2 * WINDOW, WINDOW])
        with patch("portable_steward.storage.shutil.disk_usage", return_value=Usage(0)):
            guard.observe(3 * WINDOW, 0)  # every declared byte is written: nothing left to check
        self.assertEqual(len(self.needs), 3)


class ReceiveFileTests(Workspace):
    """receive_file stops before the reserve is crossed, removes the partial, and keeps the type."""

    def pieces(self, total, size=16 * KiB):
        queue = [b"x" * size] * (total // size)
        return lambda _n: queue.pop(0) if queue else b""

    def test_unknown_size_stops_when_free_space_runs_out_mid_stream(self):
        path = self.root / "out.zip"
        with Disk(self.root, RESERVE_BYTES + 150 * KiB) as disk:
            self.assert_low_space(lambda: receive_file(self.pieces(512 * KiB), path, what="test"))
        self.assertEqual(disk.seen, [0, WINDOW, 2 * WINDOW])  # before the file, then at each window
        self.assertGreaterEqual(disk.start - max(disk.seen), RESERVE_BYTES)  # never into the reserve
        self.assertFalse(path.exists())

    def test_unknown_size_completes_with_room(self):
        path = self.root / "out.zip"
        with Disk(self.root, RESERVE_BYTES + 600 * KiB):
            count, _ = receive_file(self.pieces(512 * KiB), path, what="test")
        self.assertEqual(count, 512 * KiB)

    def test_known_size_notices_the_volume_filling_up_meanwhile(self):
        path, other = self.root / "out.zip", self.root / "someone-else"
        queue = [b"x" * (16 * KiB)] * 16

        def read(_n):
            if len(queue) == 10:
                other.write_bytes(b"y" * (200 * KiB))  # another program takes space mid-transfer
            return queue.pop(0) if queue else b""
        with Disk(self.root, RESERVE_BYTES + 300 * KiB):
            self.assert_low_space(lambda: receive_file(read, path, expected=256 * KiB, what="test"))
        self.assertFalse(path.exists())


class Server(ThreadingHTTPServer):
    daemon_threads = True


class NoLength(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"  # no Content-Length: the body ends when the connection closes
    BODY = bytes(range(256)) * 2048  # 512 KiB

    def log_message(self, *_):
        pass

    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        try:
            for start in range(0, len(self.BODY), 16 * KiB):
                self.wfile.write(self.BODY[start:start + 16 * KiB])
        except (BrokenPipeError, ConnectionResetError):
            pass  # the client stopped reading, as the low-space case intends


class PrepareUpdatesTests(Workspace):
    """F2: prepare_updates.fetch_github without Content-Length (the reviewed job records no size)."""

    def setUp(self):
        super().setUp()
        self.server = Server(("127.0.0.1", 0), NoLength)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (self.server.shutdown(), self.server.server_close(), thread.join(timeout=5)))

    def fetch(self):
        import prepare_updates
        job = {"key": "example", "asset_url": f"http://127.0.0.1:{self.server.server_port}/asset.zip",
               "publisher_sha256": hashlib.sha256(NoLength.BODY).hexdigest()}
        path = self.root / "incoming" / "example.zip"
        path.parent.mkdir(exist_ok=True)
        with patch.object(prepare_updates, "build_opener", lambda *handlers: build_opener(ProxyHandler({}), *handlers)):
            prepare_updates.fetch_github(job, path)
        return path

    def test_free_space_running_out_mid_stream_is_low_space_and_stages_nothing(self):
        with Disk(self.root, RESERVE_BYTES + 150 * KiB) as disk:
            self.assert_low_space(self.fetch)
        self.assertEqual(list((self.root / "incoming").iterdir()), [])
        self.assertGreater(len(disk.seen), 1)  # checked again while streaming, not only before it
        self.assertGreaterEqual(disk.start - max(disk.seen), RESERVE_BYTES)

    def test_completes_with_enough_space(self):
        with Disk(self.root, RESERVE_BYTES + 600 * KiB):
            self.assertEqual(self.fetch().read_bytes(), NoLength.BODY)


if __name__ == "__main__":
    unittest.main()
