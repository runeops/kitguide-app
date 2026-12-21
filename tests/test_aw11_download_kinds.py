"""AW-11: a background download that fails for a typed reason keeps that reason.

The streaming download can stop with `low_space` (the volume filled after the preflight),
`storage_unavailable`, or `invalid_archive` (more or fewer bytes than the release declares). Showing
them as "download it by hand from the publisher" would point the user at the wrong next action, so
only a fetch, HTTP or stall failure becomes the manual route (PublisherDownloadRequired). Each
rewrapping site is tested: the GitHub route through the desktop bridge (against a 127.0.0.1 server),
the CurseForge browser route, and the developer preparation route.
"""

from collections import namedtuple
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.request import ProxyHandler, build_opener
from zipfile import ZIP_STORED, ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from addon_files import StewardError, manual_route_fixes  # noqa: E402
from addon_workflow import PublisherDownloadRequired  # noqa: E402
from portable_steward import publishers  # noqa: E402
from portable_steward.issues import issue_for  # noqa: E402

import test_desktop_updates as base  # noqa: E402

Usage = namedtuple("Usage", "free")
PLENTY, FULL = 10**12, 1024


class Server(ThreadingHTTPServer):
    daemon_threads = True
    body = b""
    full = False  # Set once the first part of the body is on the wire: the volume "fills" mid-download.


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def log_message(self, *_):
        pass

    def do_GET(self):
        mode, body = self.path.strip("/"), self.server.body
        try:
            if mode == "missing":
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if mode == "stall":
                self.wfile.write(body[:100])
                self.wfile.flush()
                time.sleep(3)
                return
            if mode == "short":  # The connection ends 100 bytes before the declared size.
                self.wfile.write(body[:-100])
                return
            half = len(body) // 2
            self.wfile.write(body[:half])
            self.wfile.flush()
            if mode == "fills":
                self.server.full = True
                time.sleep(0.2)
            self.wfile.write(body[half:])
        except (BrokenPipeError, ConnectionResetError):
            pass


class LocalPublisher:
    """A 127.0.0.1 stand-in for the GitHub asset host, and a volume whose free space it controls."""

    def __init__(self, case):
        self.server = Server(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        case.addCleanup(lambda: (self.server.shutdown(), self.server.server_close(), thread.join(timeout=5)))
        self.opener = build_opener(ProxyHandler({}))
        self.mode = "exact"

    def fetch(self, url, hosts, timeout=25, **headers):
        return self.opener.open(f"http://127.0.0.1:{self.server.server_port}/{self.mode}", timeout=timeout)

    def disk_usage(self, path):
        return Usage(FULL if self.server.full else PLENTY)

    def patches(self, mode):
        self.mode, self.server.full = mode, False
        return (patch.object(publishers, "fetch", side_effect=self.fetch),
                patch("portable_steward.storage.shutil.disk_usage", side_effect=self.disk_usage),
                patch("size_policy.SPACE_CHECK_BYTES", 4096))


class GitHubRouteThroughTheBridge(base.UpdateFixture):
    """publishers.download -> Workflow.prepare -> desktop_updates -> the bridge's job status."""

    def setUp(self):
        super().setUp()
        launch = patch("desktop_bridge.launch", return_value={"message": "Launch requested"})
        launch.start()
        self.addCleanup(launch.stop)
        self.publisher = LocalPublisher(self)

    def create_zip(self, name, version, requires=""):
        archive = super().create_zip(name, version, requires)
        if version == "2.0":  # Big enough to cross several free-space windows while streaming.
            with ZipFile(archive, "a", ZIP_STORED) as output:
                output.writestr(f"{name}/Media/voice.ogg", os.urandom(64 * 1024))
        return archive

    def run_update(self, mode):
        key, archive = self.candidate("Voices")
        self.publisher.server.body = archive.read_bytes()
        first, second, third = self.publisher.patches(mode)
        with first, second, third, patch("size_policy.STALL_SECONDS", 1):
            _, _, fingerprint = base.desktop_updates.selection(self.desktop)
            self.desktop.request("start_job", {"action": "update", "payload": {"keys": [key], "fingerprint": fingerprint}})
            self.desktop.join_workers()
        status = self.desktop.job_status()
        item, = status["items"]
        return key, status, item

    def test_a_mid_download_low_space_keeps_its_kind_and_free_space_action(self):
        key, status, item = self.run_update("fills")
        self.assertTrue(self.publisher.server.full, "the volume never filled during the transfer")
        self.assertEqual(item["state"], "blocked")
        self.assertEqual((item["issue"]["kind"], item["issue"]["action"]), ("low_space", "free_space"))
        self.assertNotEqual(status["state"], "manual_required")
        self.assertEqual(self.library.read()["packages"][key]["version"], "1.0")
        self.assertEqual(list(self.root.glob("**/*.zip.part")) + list(self.root.glob("manager/**/download-*")), [])

    def test_a_genuine_http_failure_still_offers_the_manual_route(self):
        _, status, item = self.run_update("missing")
        self.assertEqual(item["state"], "manual_required")
        self.assertEqual((item["issue"]["kind"], item["issue"]["action"]), ("publisher_interaction", "open_publisher"))

    def test_a_stall_still_offers_the_manual_route(self):
        _, _, item = self.run_update("stall")
        self.assertEqual(item["state"], "manual_required")
        self.assertEqual(item["issue"]["kind"], "publisher_interaction")

    def test_an_honest_download_still_installs(self):
        key, _, item = self.run_update("exact")
        self.assertEqual(item["state"], "installed")
        self.assertEqual(self.library.read()["packages"][key]["version"], "2.0")


class TheManualRouteRule(unittest.TestCase):
    def test_which_failures_the_publisher_page_can_fix(self):
        for error in (StewardError("GitHub returned HTTP 503."), OSError("reset"),
                      StewardError("stalled", issue_kind="publisher_interaction")):
            self.assertTrue(manual_route_fixes(error))
            replaced = PublisherDownloadRequired.unless_typed(error)
            self.assertIsInstance(replaced, PublisherDownloadRequired)
            self.assertEqual(issue_for(replaced)["action"], "open_publisher")
        for kind, action in (("low_space", "free_space"), ("storage_unavailable", "check_storage"),
                             ("invalid_archive", "review_archive")):
            error = StewardError("typed", issue_kind=kind)
            self.assertFalse(manual_route_fixes(error))
            self.assertIs(PublisherDownloadRequired.unless_typed(error), error)
            self.assertEqual(issue_for(error)["action"], action)


class CurseForgeBrowserRoute(unittest.TestCase):
    """curseforge.BrowserPublisher.download: a browser row's typed cause is not rewrapped."""

    def setUp(self):
        owner = patch("portable_steward.curseforge.SHARED_BUILD", False)  # The owner build: CurseForge browser route on.
        owner.start()
        self.addCleanup(owner.stop)
        temporary = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def download(self, row):
        from portable_steward.curseforge import BrowserPublisher
        publisher = BrowserPublisher.__new__(BrowserPublisher)
        publisher.run = lambda jobs, directory, progress: {"example": row}
        source = "https://www.curseforge.com/wow/addons/example"
        asset = {"id": 22, "project_id": 12, "name": "Example-2.0.zip", "url": source + "/files/22"}
        return publisher.download({"source": source}, asset, self.root / "Example-2.0.zip", None)

    def test_typed_rows_keep_their_kind(self):
        for kind in ("low_space", "storage_unavailable", "invalid_archive"):
            with self.subTest(kind=kind), self.assertRaises(StewardError) as caught:
                self.download({"reason": f"browser said {kind}", "issue_kind": kind})
            self.assertNotIsInstance(caught.exception, PublisherDownloadRequired)
            self.assertEqual(caught.exception.issue_kind, kind)

    def test_publisher_failures_stay_manual(self):
        for row in ({"reason": "Publisher needs interaction.", "issue_kind": "publisher_interaction"},
                    {"reason": "The publisher download did not start."}):
            with self.subTest(row=row), self.assertRaises(PublisherDownloadRequired):
                self.download(row)


class PreparationRoute(unittest.TestCase):
    """prepare_updates: fetch_github and the receipt rows keep the typed cause."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.publisher = LocalPublisher(self)
        self.publisher.server.body = os.urandom(32 * 1024)

    def fetch_github(self, mode):
        import hashlib
        import prepare_updates
        self.publisher.mode, self.publisher.server.full = mode, False
        job = {"key": "example", "asset_url": f"http://127.0.0.1:{self.publisher.server.server_port}/{mode}",
               "publisher_sha256": hashlib.sha256(self.publisher.server.body).hexdigest()}
        with patch.object(prepare_updates, "build_opener", lambda *handlers: build_opener(ProxyHandler({}), *handlers)), \
                patch("portable_steward.storage.shutil.disk_usage", side_effect=self.publisher.disk_usage), \
                patch("size_policy.SPACE_CHECK_BYTES", 4096), patch("size_policy.STALL_SECONDS", 1):
            return prepare_updates.fetch_github(job, self.root / f"{mode}.zip")

    def test_fetch_github_keeps_typed_kinds_and_rewraps_a_stall(self):
        with self.assertRaises(StewardError) as caught:
            self.fetch_github("fills")
        self.assertEqual(caught.exception.issue_kind, "low_space")
        with self.assertRaisesRegex(StewardError, "stopped after 32,668 of 32,768") as caught:
            self.fetch_github("short")
        self.assertEqual(caught.exception.issue_kind, "invalid_archive")  # Previously a kindless ValueError.
        with self.assertRaisesRegex(ValueError, "received nothing"):
            self.fetch_github("stall")
        self.assertEqual(list(self.root.glob("*.zip")), [])

    def test_held_receipt_rows_record_the_typed_cause(self):
        import prepare_updates
        batch, staging = self.root / "batch", self.root / "staging"
        batch.mkdir()
        keys = ("gh-space", "gh-http", "cf-space", "cf-challenge")
        plan = {"proposed": list(keys), "target_build": "1.60.1",
                "rows": [{"key": key, "candidate_file_id": index, "candidate_version": "2.0",
                          "provider": "GitHub" if key.startswith("gh") else "CurseForge"} for index, key in enumerate(keys)]}
        lock = {"packages": [{"key": key, "package_status": "installed", "outcome": "installed", "folders": []} for key in keys]}

        def fetch_github(job, path, progress=None):
            if job["key"] == "gh-space":
                raise StewardError("Not enough free space for the publisher ZIP download.", issue_kind="low_space")
            raise ValueError("GitHub returned HTTP 503.")

        browser = {"cf-space": {"reason": "No room to reserve the browser download.", "issue_kind": "low_space"},
                   "cf-challenge": {"reason": "Publisher needs interaction."}}
        with patch.object(prepare_updates, "BATCH_DIR", batch), patch.object(prepare_updates, "STAGING", staging), \
                patch.object(prepare_updates, "assert_local_path"), \
                patch.object(prepare_updates, "reviewed", return_value=(plan, lock, {}, {key: {} for key in keys})), \
                patch.object(prepare_updates, "exact_job", side_effect=lambda row, check, record: {
                    "key": row["key"], "file_id": row["candidate_file_id"], "provider": row["provider"]}), \
                patch.object(prepare_updates, "retained", return_value=(None, {})), \
                patch.object(prepare_updates, "fetch_github", side_effect=fetch_github), \
                patch.object(prepare_updates, "firefox_stage", side_effect=lambda jobs, directory, **_: browser):
            result = prepare_updates.prepare("a" * 64)
        rows = {row["key"]: row for row in result["rows"]}
        self.assertEqual({key: (row["status"], row.get("issue_kind")) for key, row in rows.items()},
                         {"gh-space": ("held", "low_space"), "gh-http": ("held", None),
                          "cf-space": ("held", "low_space"), "cf-challenge": ("held", None)})
        self.assertEqual(rows["cf-space"]["holds"], ["No room to reserve the browser download."])
        saved = json.loads((batch / f"{'a' * 64}.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["rows"], result["rows"])


if __name__ == "__main__":
    unittest.main()
