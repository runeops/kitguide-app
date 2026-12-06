"""AW-11 C3: bounded streaming transfers against a local 127.0.0.1 server.

Every route accepts exactly its declared size, removes the partial file on any failure (more bytes,
fewer bytes, a dropped connection, a stall, the ceiling), and is never cut off by a fixed wall-clock
deadline while it keeps progressing. Nothing here contacts anything but the server this file starts.
"""

from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
from urllib.request import ProxyHandler, build_opener

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from addon_files import DownloadStalled, StewardError, receive_file  # noqa: E402
from portable_steward import publishers  # noqa: E402
from portable_steward.publisher_browser import Chromium, firefox_budget, wait_for_helper  # noqa: E402
import size_policy  # noqa: E402

BODY = bytes(range(256)) * 64  # 16 KiB


class Server(ThreadingHTTPServer):
    daemon_threads = True


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"  # Without Content-Length the body ends when the connection closes.

    def log_message(self, *_):
        pass

    def do_GET(self):
        try:
            self.serve(self.path.strip("/"))
        except (BrokenPipeError, ConnectionResetError):
            pass  # The client under test stopped reading, as the case intends.

    def serve(self, mode):
        size = len(BODY)
        self.send_response(200)
        if mode in ("exact", "short", "stall", "slow", "drop"):
            self.send_header("Content-Length", str(size))
        if mode == "claims-more":
            self.send_header("Content-Length", str(size + 10))
        self.end_headers()
        if mode in ("exact", "nolength", "claims-more"):
            self.wfile.write(BODY)
        elif mode == "nolength-more":
            self.wfile.write(BODY + b"extra")
        elif mode in ("short", "nolength-less"):
            self.wfile.write(BODY[:-100])
        elif mode == "drop":
            self.wfile.write(BODY[:1000])
            self.wfile.flush()
            self.connection.shutdown(socket.SHUT_RDWR)
        elif mode == "stall":
            self.wfile.write(BODY[:1000])
            self.wfile.flush()
            time.sleep(3)
        elif mode == "slow":
            for start in range(0, size, 2048):  # 8 pieces, 0.25 s apart: ~2 s in total
                self.wfile.write(BODY[start:start + 2048])
                self.wfile.flush()
                time.sleep(0.25)


class LocalServer(unittest.TestCase):
    def setUp(self):
        self.server = Server(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (self.server.shutdown(), self.server.server_close(), thread.join(timeout=5)))
        temporary = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.opener = build_opener(ProxyHandler({}))

    def url(self, mode):
        return f"http://127.0.0.1:{self.server.server_port}/{mode}"


class PublisherDownloadTests(LocalServer):
    """publishers.download: the GitHub route, with an exact release-record size."""

    def download(self, mode, size=len(BODY)):
        asset = {"url": self.url(mode), "size": size}
        self.calls = getattr(self, "calls", 0) + 1
        target = self.root / f"{mode}-{self.calls}.zip"
        seen = {}

        def fetch(url, hosts, timeout=25, **headers):
            seen["timeout"] = timeout
            return self.opener.open(url, timeout=timeout)
        with patch.object(publishers, "fetch", side_effect=fetch):
            try:
                publishers.download(asset, target)
            finally:
                self.assertEqual(seen.get("timeout", size_policy.STALL_SECONDS), size_policy.STALL_SECONDS)
        return target

    def refused(self, mode, pattern, kind="invalid_archive", **kwargs):
        with self.assertRaisesRegex(StewardError, pattern) as caught:
            self.download(mode, **kwargs)
        self.assertEqual(caught.exception.issue_kind, kind)
        self.assertFalse((self.root / f"{mode}-{self.calls}.zip").exists(), "a partial file was left behind")
        return caught.exception

    def test_exact_size_is_accepted(self):
        self.assertEqual(self.download("exact").read_bytes(), BODY)
        self.assertEqual(self.download("nolength").read_bytes(), BODY)

    def test_more_bytes_than_the_release_size(self):
        self.refused("nolength-more", "larger than its declared")
        self.refused("claims-more", "not the 16,384 bytes")  # Before the first byte is written.

    def test_fewer_bytes_or_a_dropped_connection(self):
        self.refused("short", "stopped after 16,284 of 16,384 bytes")
        self.refused("nolength-less", "stopped after 16,284 of 16,384 bytes")
        self.refused("drop", "stopped after 1,000 of 16,384")

    def test_policy_boundaries_on_the_download(self):
        with patch("size_policy.MAX_ARCHIVE_BYTES", len(BODY)):
            self.assertEqual(self.download("exact").read_bytes(), BODY)
        with patch("size_policy.MAX_ARCHIVE_BYTES", len(BODY) - 1):
            self.refused("exact", "no larger than")
        self.refused("exact", "empty", size=0)

    def test_a_silent_server_is_a_typed_stall(self):
        with patch("size_policy.STALL_SECONDS", 1):
            error = self.refused("stall", "received nothing for 1 seconds", kind="publisher_interaction")
        self.assertIsInstance(error, DownloadStalled)

    def test_slow_but_progressing_download_outlives_the_stall_window(self):
        started = time.monotonic()
        with patch("size_policy.STALL_SECONDS", 1), patch("size_policy.STALL_MIN_BYTES", 1024):
            self.assertEqual(self.download("slow").read_bytes(), BODY)
        self.assertGreater(time.monotonic() - started, 1.5)  # Longer than one stall window.

    def test_the_overall_ceiling_still_ends_a_slow_download(self):
        with patch("size_policy.CEILING_BASE_SECONDS", 0.5), patch("size_policy.CEILING_MIN_RATE", 10**12):
            self.refused("slow", "did not finish within", kind="publisher_interaction")


class PrepareUpdatesTests(LocalServer):
    """prepare_updates.fetch_github: the developer route, sized by Content-Length (no 50 s deadline)."""

    def fetch(self, mode):
        import hashlib
        import prepare_updates
        self.calls = getattr(self, "calls", 0) + 1
        path = self.root / f"{mode}-{self.calls}.zip"
        job = {"key": "example", "asset_url": self.url(mode), "publisher_sha256": hashlib.sha256(BODY).hexdigest()}
        with patch.object(prepare_updates, "build_opener", lambda *handlers: build_opener(ProxyHandler({}), *handlers)):
            prepare_updates.fetch_github(job, path)
        return path

    def refused(self, mode, pattern):
        with self.assertRaisesRegex((ValueError, StewardError), pattern):
            self.fetch(mode)
        self.assertFalse((self.root / f"{mode}-{self.calls}.zip").exists(), "a partial file was left behind")

    def test_exact_and_streamed(self):
        self.assertEqual(self.fetch("exact").read_bytes(), BODY)
        self.assertEqual(self.fetch("nolength").read_bytes(), BODY)

    def test_more_fewer_and_dropped(self):
        self.refused("nolength-more", "SHA-256 does not match")
        self.refused("short", "stopped after 16,284 of 16,384")
        self.refused("drop", "stopped after|interrupted")
        self.refused("claims-more", "stopped after 16,384 of 16,394")

    def test_policy_boundaries(self):
        with patch("size_policy.MAX_ARCHIVE_BYTES", len(BODY)):
            self.assertEqual(self.fetch("exact").read_bytes(), BODY)
            self.assertEqual(self.fetch("nolength").read_bytes(), BODY)
        with patch("size_policy.MAX_ARCHIVE_BYTES", len(BODY) - 1):
            self.refused("exact", "no larger than")   # Content-Length, before the first byte
            self.refused("nolength", "larger than")    # counted while streaming

    def test_stall_and_slow_progress(self):
        with patch("size_policy.STALL_SECONDS", 1):
            self.refused("stall", "received nothing")
        with patch("size_policy.STALL_SECONDS", 1), patch("size_policy.STALL_MIN_BYTES", 1024):
            self.assertEqual(self.fetch("slow").read_bytes(), BODY)

    def test_low_space_before_the_first_byte(self):
        from collections import namedtuple
        with patch("portable_steward.storage.shutil.disk_usage", return_value=namedtuple("U", "free")(1024)):
            with self.assertRaises(StewardError) as caught:
                self.fetch("exact")
        self.assertEqual(caught.exception.issue_kind, "low_space")
        self.assertEqual(list(self.root.iterdir()), [])  # Nothing was opened for writing.


class ReceiverRuleTests(unittest.TestCase):
    """The shared receiver's stall window and ceiling, with an injected clock (no sleeping)."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "out.zip"

    def run_reader(self, pieces, expected=None, **kwargs):
        now = [0.0]
        queue = list(pieces)

        def read(_):
            if not queue:
                return b""
            delay, data = queue.pop(0)
            now[0] += delay
            return data
        return receive_file(read, self.path, expected=expected, clock=lambda: now[0], **kwargs)

    def test_trickle_below_the_window_minimum_is_a_stall(self):
        pieces = [(10, b"x")] * 20  # one byte every 10 s: never silent, never progressing
        with self.assertRaisesRegex(DownloadStalled, "almost no progress for 60 seconds"):
            self.run_reader(pieces, expected=1000)
        self.assertFalse(self.path.exists())

    def test_hours_at_a_steady_rate_inside_the_ceiling_are_kept(self):
        # 640 MiB-equivalent pacing scaled down: 2 KiB/s for 2 h, never a stall window short of 64 KiB.
        chunk = b"y" * (128 * 1024)
        pieces = [(64, chunk)] * 120
        expected = len(chunk) * 120
        with patch("size_policy.STALL_MIN_BYTES", 64 * 1024):
            count, _ = self.run_reader(pieces, expected=expected, ceiling_seconds=10**6)
        self.assertEqual(count, expected)

    def test_chunks_are_bounded(self):
        sizes = []
        receive_file(lambda n: sizes.append(n) or (b"z" * n if sum(sizes[:-1]) < 5 * 1024**2 else b""),
                     self.path, what="test")
        self.assertLessEqual(max(sizes), size_policy.CHUNK_BYTES)


class DashboardUploadTests(unittest.TestCase):
    """steward_gui api/import-addon: streamed, exact Content-Length, partial removed, space first."""

    def setUp(self):
        import steward_gui
        temporary = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.server, url = steward_gui.make_server(root=self.root)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (self.server.shutdown(), self.server.server_close(), thread.join(timeout=5)))
        self.port = self.server.server_port
        self.path = url.split(str(self.port), 1)[1] + "api/import-addon"
        self.started = []
        start = patch.object(steward_gui.Jobs, "start", lambda _, *a, **k: self.started.append(a) or {"id": "t"})
        start.start()
        self.addCleanup(start.stop)
        self.incoming = self.root / "staging-during-play/library-downloads"

    def headers(self, length):
        return {"Host": f"127.0.0.1:{self.port}", "Origin": f"http://127.0.0.1:{self.port}",
                "Content-Type": "application/zip", "Content-Length": str(length),
                "X-Addonwell-Source": "https://github.com/example/addon"}

    def post(self, body, length=None, close_early=False):
        connection = HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            connection.putrequest("POST", self.path, skip_host=True, skip_accept_encoding=True)
            for name, value in self.headers(len(body) if length is None else length).items():
                connection.putheader(name, value)
            connection.endheaders()
            connection.send(body)
            if close_early:
                connection.sock.shutdown(socket.SHUT_WR)
            response = connection.getresponse()
            import json
            return response.status, json.loads(response.read() or b"{}")
        finally:
            connection.close()

    def leftovers(self):
        return sorted(p.name for p in self.incoming.iterdir()) if self.incoming.exists() else []

    def test_streams_exact_body(self):
        status, _ = self.post(BODY)
        self.assertEqual(status, 202)
        self.assertEqual(len(self.started), 1)
        self.assertEqual(len(self.leftovers()), 1)

    def test_short_body_removes_the_partial(self):
        status, reply = self.post(BODY[:-100], length=len(BODY), close_early=True)
        self.assertEqual(status, 400)
        self.assertEqual(reply["issue_kind"], "invalid_archive")
        self.assertEqual(self.leftovers(), [])
        self.assertEqual(self.started, [])

    def test_silent_client_times_out_after_the_stall_window(self):
        with patch("size_policy.STALL_SECONDS", 1):
            status, reply = self.post(BODY[:1000], length=len(BODY))
        self.assertEqual(status, 400)
        self.assertIn("received nothing", reply["message"])
        self.assertEqual(self.leftovers(), [])

    def test_low_space_is_refused_before_the_first_byte(self):
        from collections import namedtuple
        with patch("portable_steward.storage.shutil.disk_usage", return_value=namedtuple("U", "free")(1024)):
            status, reply = self.post(BODY)
        self.assertEqual((status, reply["issue_kind"]), (400, "low_space"))
        self.assertEqual(self.leftovers(), [])


class BrowserRouteTests(unittest.TestCase):
    """Chromium (Python) and the Firefox watchdog: stall-based, no fixed 90 s / 280 s deadline."""

    GUID = "01234567-1234-1234-1234-012345678901"

    def chromium(self, directory, events, clock):
        browser = Chromium.__new__(Chromium)
        browser.events, browser.documents, browser.closed = [], [], False
        browser.process = Mock(**{"poll.return_value": None})
        browser.page = Mock(return_value={"text": "Project ID\n12\nBack to Files\nFile name\nExample-2.0.zip\nFlavors\n"
                                                  "WoW Forever\nFile ID\n22\nType\nR\nRelease\nSupported game versions\n1.60.1\nNotes"})
        script = iter(events)

        def call(method, params=None, **kwargs):
            if method == "Page.getFrameTree":
                return {"frameTree": {"frame": {"id": "tab"}}}
            if method == "Browser.getVersion":
                delay, batch = next(script, (1, []))
                clock[0] += delay
                browser.events.extend(batch)
            return {}
        browser.call = Mock(side_effect=call)
        return browser

    def begin(self):
        return {"method": "Browser.downloadWillBegin", "params": {
            "guid": self.GUID, "frameId": "tab", "suggestedFilename": "Example-2.0.zip",
            "url": "https://mediafilez.forgecdn.net/files/0/22/Example-2.0.zip"}}

    def progress(self, received, total, state="inProgress"):
        return {"method": "Browser.downloadProgress",
                "params": {"guid": self.GUID, "receivedBytes": received, "totalBytes": total, "state": state}}

    def run_chromium(self, events, payload=b"archive"):
        clock = [0.0]
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as temporary:
            directory = Path(temporary)
            (directory / self.GUID).write_bytes(payload)
            browser = self.chromium(directory, events, clock)
            job = {"key": "example", "slug": "example", "project_id": 12, "file_id": 22, "name": "Example-2.0.zip",
                   "file_page": "https://www.curseforge.com/wow/addons/example/files/22"}
            with patch("portable_steward.publisher_browser.time.monotonic", side_effect=lambda: clock[0]), \
                    patch("portable_steward.publisher_browser.time.sleep"):
                result = browser.download(job, directory, Mock())
            return result, clock[0]

    def test_slow_progress_beyond_the_old_90_second_deadline_completes(self):
        size = 7
        events = [(1, [self.begin()])] + [(30, [self.progress(1 + i, size)]) for i in range(5)] + \
            [(30, [self.progress(size, size, "completed")])]
        with patch("size_policy.STALL_MIN_BYTES", 1):
            result, elapsed = self.run_chromium(events)
        self.assertEqual(result["file_id"], 22)
        self.assertGreater(elapsed, 90)

    def test_no_progress_for_the_window_is_a_typed_stall(self):
        events = [(1, [self.begin(), self.progress(3, 7)])] + [(10, [self.progress(3, 7)])] * 10
        with self.assertRaisesRegex(DownloadStalled, "almost no progress for 60 seconds"):
            self.run_chromium(events)

    def test_announced_size_needs_space_and_must_match(self):
        from collections import namedtuple
        with patch("portable_steward.storage.shutil.disk_usage", return_value=namedtuple("U", "free")(1024)):
            with self.assertRaises(StewardError) as caught:
                self.run_chromium([(1, [self.begin(), self.progress(0, 7)])])
        self.assertEqual(caught.exception.issue_kind, "low_space")
        with self.assertRaisesRegex(StewardError, "differs from the size the browser announced"):
            self.run_chromium([(1, [self.begin(), self.progress(8, 8, "completed")])])
        with patch("size_policy.MAX_ARCHIVE_BYTES", 6):
            with self.assertRaisesRegex(StewardError, "exceeds the supported"):
                self.run_chromium([(1, [self.begin(), self.progress(7, 7, "completed")])])

    def test_firefox_budget_and_watchdog_come_from_the_policy(self):
        budget = firefox_budget(3)
        self.assertEqual(budget["downloadStallMs"], size_policy.STALL_SECONDS * 1000)
        self.assertEqual(budget["downloadTimeoutMs"], int(size_policy.download_ceiling_seconds() * 1000))
        self.assertEqual(budget["downloadBatchBudgetMs"], 3 * budget["downloadTimeoutMs"])
        self.assertGreater(budget["downloadTimeoutMs"], 280_000)  # Beyond the former fixed waits.
        complete, now = threading.Event(), [0.0]
        activity = {"at": 0.0}

        def tick(*_):
            now[0] += 60
            if now[0] < 600:
                activity["at"] = now[0]  # The helper keeps reporting new bytes for ten minutes.
            return False
        complete.wait = tick
        self.assertFalse(wait_for_helper(complete, activity, 1, clock=lambda: now[0]))
        self.assertGreater(now[0], 600)            # kept waiting while active
        self.assertLess(now[0], 600 + 2 * size_policy.STALL_SECONDS + 30 + 61)  # gave up once it went quiet


if __name__ == "__main__":
    unittest.main()
