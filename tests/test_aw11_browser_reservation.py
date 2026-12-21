"""AW-11 redesign: a browser download reserves all of itself before the browser may write a byte.

A browser (Chromium through DevTools, Firefox through the publisher helper) writes first and reports
afterwards, so no window driven by its reports can bound it. `portable_steward.storage.BrowserReservation`
reserves the whole download in the one per-volume ledger before the download page is opened (the policy
cap: CurseForge states no size up front); progress never frees any of it; a smaller announced total may
only shrink it; more bytes than it, or than the announced total, is an overrun that stops the download at
once; the reservation is released after the finished size is verified, or, on any other ending, after the
browser was stopped and the partial removed.

The policy cap is scaled down to CAP for these tests. Free space is stubbed through
`portable_steward.storage.shutil.disk_usage` from the bytes really on disk (one shared count when several
writers run at once), so the tests show that the reserve is never crossed. Nothing here contacts anything
but the 127.0.0.1 receipt server `firefox_batch` itself starts.
"""

from contextlib import nullcontext
import json
import os
from pathlib import Path
import shutil
import sys
import threading
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from addon_files import StewardError, receive_file  # noqa: E402
import size_policy  # noqa: E402
from portable_steward import storage  # noqa: E402
from portable_steward.publisher_browser import (Chromium, PublisherSession, SessionLost, firefox_batch,  # noqa: E402
                                                firefox_receipt, release_held)
from portable_steward.storage import (RESERVE_BYTES, BrowserReservation, Reservation, SpaceGuard,  # noqa: E402
                                      require_space)
from test_aw11_space_guard import KiB, Usage, WINDOW, Workspace  # noqa: E402
from test_aw11_space_ledger import SharedDisk, WindowsLedgerKeyTests  # noqa: E402

CAP = 512 * KiB  # size_policy.MAX_ARCHIVE_BYTES, scaled down for these tests
BLOCK = 16 * KiB
GUID = "01234567-1234-1234-1234-012345678901"
NAME = "Example-2.0.zip"
CDN_URL = "https://mediafilez.forgecdn.net/files/0/22/Example-2.0.zip"
JOB = {"key": "example", "slug": "example", "project_id": 12, "file_id": 22, "name": NAME,
       "file_page": "https://www.curseforge.com/wow/addons/example/files/22"}
SECOND = {"key": "second", "slug": "second", "project_id": 13, "file_id": 23, "name": "Second-1.0.zip",
          "file_page": "https://www.curseforge.com/wow/addons/second/files/23"}
PAGE = {"text": "Project ID\n12\nBack to Files\nFile name\nExample-2.0.zip\nFlavors\n"
                "WoW Forever\nFile ID\n22\nType\nR\nRelease\nSupported game versions\n1.60.1\nNotes"}


def key_of(path):
    return storage.volume_for(Path(path))


def grow(path, size):
    """The browser has written `size` bytes to `path` so far."""
    with path.open("ab") as sink:
        sink.write(b"z" * max(size - (path.stat().st_size if path.exists() else 0), 0))


class Volume:
    """One stubbed volume: `capacity` minus the bytes now in files under `roots`."""

    def __init__(self, capacity, *roots):
        self.capacity, self.roots, self.lowest = capacity, [Path(root) for root in roots], capacity

    def used(self):
        return sum(path.stat().st_size for root in self.roots if root.exists()
                   for path in root.rglob("*") if path.is_file())

    def usage(self, _path):
        free = self.capacity - self.used()
        self.lowest = min(self.lowest, free)
        return Usage(free)

    def __enter__(self):
        self.patch = patch("portable_steward.storage.shutil.disk_usage", side_effect=self.usage)
        self.patch.start()
        return self

    def __exit__(self, *_):
        self.patch.stop()


class BrowserWorkspace(Workspace):
    def setUp(self):
        super().setUp()
        owner = patch("portable_steward.curseforge.SHARED_BUILD", False)  # The owner build: CurseForge browser route on.
        owner.start()
        self.addCleanup(owner.stop)
        cap = patch("size_policy.MAX_ARCHIVE_BYTES", CAP)
        cap.start()
        self.addCleanup(cap.stop)

    def assert_kind(self, kind, call):
        with self.assertRaises(StewardError) as caught:
            call()
        self.assertEqual(caught.exception.issue_kind, kind)
        return caught.exception


class ReservationRuleTests(BrowserWorkspace):
    """(b) The rule itself: known size or the cap; progress frees nothing; announcements only shrink it."""

    def setUp(self):
        super().setUp()
        usage = patch("portable_steward.storage.shutil.disk_usage", return_value=Usage(10**12))
        usage.start()
        self.addCleanup(usage.stop)

    def outstanding(self):
        return storage.outstanding(key_of(self.root))

    def test_the_whole_cap_is_reserved_without_a_known_size_and_progress_frees_nothing(self):
        with BrowserReservation(self.root, "publisher ZIP download") as held:
            self.assertEqual(self.outstanding(), CAP)
            for seen in range(0, CAP + 1, BLOCK):
                held.observe(seen)
                self.assertEqual(self.outstanding(), CAP)  # never `reserved - reported`
        self.assertEqual(self.outstanding(), 0)

    def test_a_known_size_is_reserved_and_must_be_the_finished_size(self):
        with BrowserReservation(self.root, "publisher ZIP download", 100 * KiB) as held:
            self.assertEqual(self.outstanding(), 100 * KiB)
            (self.root / "short.zip").write_bytes(b"z" * (100 * KiB - 1))
            error = self.assert_kind("invalid_archive", lambda: held.complete(self.root / "short.zip"))
            self.assertIn("differs from the size", str(error))
            self.assertEqual(self.outstanding(), 100 * KiB)  # a failed hand-off does not release by itself
        for size in (0, CAP + 1):
            with self.subTest(size=size):
                self.assert_kind("invalid_archive", lambda: BrowserReservation(self.root, "x", size))
                self.assertEqual(self.outstanding(), 0)

    def test_a_smaller_announcement_shrinks_it_and_nothing_grows_it(self):
        with BrowserReservation(self.root, "publisher ZIP download") as held:
            held.announce(0)
            held.announce(None)
            self.assertEqual(self.outstanding(), CAP)  # no size announced yet
            held.announce(256 * KiB)
            self.assertEqual(self.outstanding(), 256 * KiB)
            held.announce(256 * KiB)
            error = self.assert_kind("invalid_archive", lambda: held.announce(256 * KiB + 1))
            self.assertIn("more than the 262,144 bytes reserved", str(error))
            self.assertEqual(self.outstanding(), 256 * KiB)  # never grown back
            held.announce(128 * KiB)
            self.assertEqual(self.outstanding(), 128 * KiB)

    def test_an_announcement_above_the_cap_is_an_immediate_overrun(self):
        with BrowserReservation(self.root, "publisher ZIP download") as held:
            error = self.assert_kind("invalid_archive", lambda: held.announce(CAP + 1))
            self.assertEqual(str(error), size_policy.download_blocker())
            self.assertEqual(self.outstanding(), CAP)

    def test_more_bytes_than_the_reservation_or_the_announced_total_is_an_overrun(self):
        with BrowserReservation(self.root, "publisher ZIP download") as held:
            held.observe(CAP)  # exactly the cap is fine
            error = self.assert_kind("invalid_archive", lambda: held.observe(CAP + 1))
            self.assertIn("larger than 524,288 bytes", str(error))
            self.assertEqual(self.outstanding(), CAP)  # held until the caller has stopped the browser
        with BrowserReservation(self.root, "publisher ZIP download") as held:
            held.announce(64 * KiB)
            held.observe(64 * KiB)
            error = self.assert_kind("invalid_archive", lambda: held.observe(64 * KiB + 1))
            self.assertIn("larger than the 65,536 bytes it announced", str(error))
        with BrowserReservation(self.root, "publisher ZIP download") as held:
            held.observe(100 * KiB)  # bytes already past a total announced only afterwards
            self.assert_kind("invalid_archive", lambda: held.announce(64 * KiB))

    def test_complete_verifies_then_releases_once(self):
        other = Reservation()
        require_space((self.root, BLOCK, "another writer"), hold=other)
        self.addCleanup(other.release)
        archive = self.root / "done.zip"
        with BrowserReservation(self.root, "publisher ZIP download") as held:
            held.announce(64 * KiB)
            archive.write_bytes(b"z" * (64 * KiB + 1))
            self.assert_kind("invalid_archive", lambda: held.complete(archive))  # larger than announced
            self.assertFalse(held.released)  # the route removes the file, then releases in `finally`
        with BrowserReservation(self.root, "publisher ZIP download") as held:
            held.announce(64 * KiB)
            archive.write_bytes(b"z" * (64 * KiB))
            self.assertEqual(held.complete(archive), 64 * KiB)
            self.assertTrue(held.released)
            self.assertEqual(self.outstanding(), BLOCK)
            held.release()  # a second release (the route's finally) changes nothing
        self.assertEqual(self.outstanding(), BLOCK)  # the other writer keeps its bytes

    def test_admission_counts_the_reserve_and_every_other_reservation(self):
        usage = patch("portable_steward.storage.shutil.disk_usage", return_value=Usage(RESERVE_BYTES + CAP))
        usage.start()
        self.addCleanup(usage.stop)
        with BrowserReservation(self.root, "publisher ZIP download"):
            pass  # exactly fits
        with SpaceGuard(self.root, "GitHub download") as github:
            github.observe(0, 0)  # one window held by a transfer running beside it
            error = self.assert_kind("low_space", lambda: BrowserReservation(self.root, "publisher ZIP download"))
            self.assertIn("publisher ZIP download", str(error))
        self.assertEqual(self.outstanding(), 0)


class ChromiumHarness(BrowserWorkspace):
    """A Chromium download driven by scripted CDP events; the browser writes, then reports."""

    def chromium(self, directory, script, hook=None):
        browser = Chromium.__new__(Chromium)
        browser.events, browser.documents, browser.closed, browser.held = [], [], False, []
        browser.socket, browser.process = None, Mock(**{"poll.return_value": None})
        browser.page = Mock(return_value=PAGE)
        self.calls, self.cancelled, self.at_navigate, clock = [], [], None, [0.0]
        partial = directory / GUID

        def call(method, params=None, **kwargs):
            self.calls.append(method)
            if hook:
                hook(method, params)
            if method == "Page.getFrameTree":
                return {"frameTree": {"frame": {"id": "tab"}}}
            if method == "Page.navigate":
                self.at_navigate = storage.outstanding(key_of(directory))
            if method == "Browser.cancelDownload":
                self.cancelled.append(params["guid"])
            if method == "Browser.getVersion":
                batch = next(script, None)
                clock[0] += 1 if batch is not None else 30  # past the script: run into the stall window
                for event in batch or []:
                    if isinstance(event, int):
                        grow(partial, event)  # bytes on disk, reported or not
                    else:
                        browser.events.append(event)
            return {}
        browser.call = Mock(side_effect=call)
        browser.clock = clock
        return browser

    def run_download(self, steps, capacity, hook=None, volume=None):
        """`steps`: (bytes really written, reported bytes, announced total, state) per event, or an int:
        bytes written with no report. Records the ledger after each report is handled (`self.during`)."""
        directory = self.root / "download"
        directory.mkdir(exist_ok=True)
        self.directory = directory
        script = [[{"method": "Browser.downloadWillBegin", "params": {
            "guid": GUID, "frameId": "tab", "suggestedFilename": NAME, "url": CDN_URL}}]]
        for step in steps:
            if isinstance(step, int):
                script.append([step])
                continue
            real, told, total, state = step
            script.append([real, {"method": "Browser.downloadProgress", "params": {
                "guid": GUID, "receivedBytes": told, "totalBytes": total, "state": state}}])
        self.browser = self.chromium(directory, iter(script), hook)
        self.during = []
        progress = Mock(side_effect=lambda *a, **k: self.during.append(storage.outstanding(key_of(directory))))
        volume = volume or Volume(capacity, directory)
        with volume, patch("portable_steward.publisher_browser.time.sleep"), \
                patch("portable_steward.publisher_browser.time.monotonic", side_effect=lambda: self.browser.clock[0]):
            self.volume = volume
            return self.browser.download(JOB, directory, progress)

    def steps(self, size, total=0, parts=4):
        sizes = [size * (index + 1) // parts for index in range(parts)]
        return [(done, done, total, "inProgress") for done in sizes[:-1]] + [(size, size, total, "completed")]


class ChromiumReservationTests(ChromiumHarness):
    def test_refused_admission_is_low_space_and_nothing_is_downloaded(self):  # (a)
        error = self.assert_kind("low_space", lambda: self.run_download(self.steps(CAP), RESERVE_BYTES + CAP - 1))
        self.assertIn("publisher ZIP download", str(error))
        self.assertNotIn("Page.navigate", self.calls)               # the download page was never opened
        self.assertNotIn("Browser.setDownloadBehavior", self.calls)
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_admitted_before_the_page_opens_and_held_whole_for_the_transfer(self):  # (a, b)
        result = self.run_download(self.steps(CAP), RESERVE_BYTES + CAP)
        self.assertEqual(result["file_id"], 22)
        self.assertEqual(self.at_navigate, CAP)        # reserved before the browser could write a byte
        self.assertEqual(self.during, [CAP] * 4)       # progress never shrank it, the last report included
        self.assertEqual(storage.outstanding(key_of(self.directory)), 0)  # released after the hand-off

    def test_a_smaller_announced_total_shrinks_it_and_reports_do_not(self):  # (b)
        self.run_download(self.steps(256 * KiB, total=256 * KiB), RESERVE_BYTES + CAP)
        self.assertEqual(self.during, [256 * KiB] * 4)

    def test_an_exact_fit_completes_and_its_bytes_count_once_afterwards(self):  # (f)
        self.run_download(self.steps(CAP), RESERVE_BYTES + CAP)
        self.assertEqual((self.directory / NAME).stat().st_size, CAP)
        self.assertGreaterEqual(self.volume.lowest, RESERVE_BYTES)
        with self.volume:
            require_space((self.directory, 0, "next"))  # the reservation is gone, the file is in free space
            self.assert_kind("low_space", lambda: require_space((self.directory, 1, "next")))

    def test_bytes_past_the_announced_total_stop_at_once(self):  # (c)
        steps = [(BLOCK, BLOCK, 256 * KiB, "inProgress"), (256 * KiB + BLOCK, 256 * KiB + BLOCK, 256 * KiB, "inProgress"),
                 (CAP, CAP, 256 * KiB, "completed")]
        error = self.assert_kind("invalid_archive", lambda: self.run_download(steps, RESERVE_BYTES + CAP))
        self.assertIn("larger than the 262,144 bytes it announced", str(error))
        self.assertEqual(self.cancelled, [GUID])
        self.assertEqual(list(self.directory.iterdir()), [])
        self.assertLessEqual(CAP - self.volume.lowest + RESERVE_BYTES, 256 * KiB + BLOCK)  # stopped at the first one

    def test_an_understating_report_is_caught_by_the_bytes_on_disk(self):  # (c)
        steps = [(BLOCK, BLOCK, 64 * KiB, "inProgress"), (96 * KiB, BLOCK, 64 * KiB, "inProgress")]
        self.assert_kind("invalid_archive", lambda: self.run_download(steps, RESERVE_BYTES + CAP))
        self.assertEqual(self.cancelled, [GUID])
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_bytes_on_disk_past_the_cap_stop_it_between_reports(self):  # (c)
        steps = [(BLOCK, BLOCK, 0, "inProgress"), CAP + 1]
        error = self.assert_kind("invalid_archive", lambda: self.run_download(steps, RESERVE_BYTES + 2 * CAP))
        self.assertIn("larger than 524,288 bytes", str(error))
        self.assertEqual(self.cancelled, [GUID])
        self.assertIn("Browser.setDownloadBehavior", self.calls[self.calls.index("Page.navigate"):])  # denied
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_an_announcement_above_the_cap_stops_it(self):  # (c)
        steps = [(BLOCK, BLOCK, CAP + 1, "inProgress")]
        error = self.assert_kind("invalid_archive", lambda: self.run_download(steps, RESERVE_BYTES + 2 * CAP))
        self.assertEqual(str(error), size_policy.download_blocker())
        self.assertEqual(self.cancelled, [GUID])

    def test_the_finished_size_is_verified_before_the_reservation_is_released(self):  # (d, f)
        steps = [(BLOCK, BLOCK, 64 * KiB, "inProgress"), (64 * KiB - 1, 64 * KiB, 64 * KiB, "completed")]
        error = self.assert_kind("invalid_archive", lambda: self.run_download(steps, RESERVE_BYTES + CAP))
        self.assertIn("differs from the size the browser announced", str(error))
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_an_interrupted_download_stops_the_browser_then_releases(self):  # (d)
        for error in (KeyboardInterrupt(), OSError("socket"), StewardError("stop")):
            with self.subTest(error=type(error).__name__):
                shutil.rmtree(self.root / "download", ignore_errors=True)

                def hook(method, _params, error=error, seen=[0]):
                    if method == "Browser.getVersion":
                        seen[0] += 1
                        if seen[0] == 3:
                            raise error
                with self.assertRaises(type(error)):
                    self.run_download(self.steps(CAP), RESERVE_BYTES + CAP, hook)
                self.assertEqual(self.cancelled, [GUID])
                self.assertEqual(list(self.directory.iterdir()), [])
                self.assertEqual(storage._LEDGER, {})

    def test_a_browser_that_cannot_confirm_the_stop_keeps_the_reservation_until_it_is_closed(self):  # (d)
        def hook(method, _params):
            if method == "Browser.getVersion" and self.calls.count(method) == 3:
                raise SessionLost("Chrome stopped responding (ConnectionResetError).")
            if method == "Browser.setDownloadBehavior" and self.calls.count(method) == 2:
                raise SessionLost("Chrome stopped responding (ConnectionResetError).")
        with self.assertRaises(SessionLost):
            self.run_download(self.steps(CAP), RESERVE_BYTES + CAP, hook)
        self.assertEqual(storage.outstanding(key_of(self.directory)), CAP)  # it may still be writing
        self.assertEqual(len(self.browser.held), 1)
        with patch("portable_steward.publisher_browser.stop_process", return_value="terminated"):
            self.browser.close()
        self.assertEqual(storage._LEDGER, {})

    def test_low_space_stays_typed_through_the_session_and_curseforge(self):
        session = PublisherSession(self.root / "home")
        session.browser, session.driver = {"family": "chromium", "name": "Chrome"}, Mock()
        session.driver.alive.return_value = True
        session.driver.download.side_effect = StewardError("Free at least 1 MiB for publisher ZIP download, then retry.",
                                                           issue_kind="low_space")
        row = session.run([dict(JOB)], self.root, Mock())["example"]
        self.assertEqual(row["issue_kind"], "low_space")
        from portable_steward.curseforge import BrowserPublisher
        publisher = BrowserPublisher.__new__(BrowserPublisher)
        publisher.run = Mock(return_value={"example": row})
        asset = {"id": 22, "project_id": 12, "name": NAME, "url": "https://www.curseforge.com/wow/addons/example/files/22"}
        self.assert_kind("low_space", lambda: publisher.download({"source": "https://www.curseforge.com/wow/addons/example"},
                                                                  asset, self.root / NAME, Mock()))
        self.assertFalse((self.root / NAME).exists())


class FakeHelper:
    """Stands in for catalogue-extension.js: asks Python to reserve each file (`admitDownload`), downloads
    only on a 204, writes in `steps` and reports each one, and cancels on a 409 (when it `obey`s)."""

    def __init__(self, steps, total=None, obey=True, reserve=True, active=False, understate=False, interrupt=None):
        self.steps, self.total, self.obey, self.reserve, self.active = steps, total, obey, reserve, active
        self.understate, self.interrupt = understate, interrupt
        self.operations, self.session, self.name, self.lost, self.held = 0, "S", "Firefox", None, []
        self.installed, self.stops, self.admissions, self.during = False, [], [], []
        self.opener = build_opener(ProxyHandler({}))

    def command(self, method, path, payload=None, timeout=40):
        if path.endswith("/moz/addon/install"):
            self.installed = True
            self.helper(Path(payload["path"]))
            return "addonwell-publisher@local.invalid"
        return None

    def post(self, row):
        request = Request(self.receipt, data=json.dumps(row).encode(), method="POST")
        try:
            with self.opener.open(request, timeout=10) as response:
                return response.status, {}
        except HTTPError as error:
            return error.code, json.loads(error.read() or b"{}")

    def helper(self, xpi):
        with ZipFile(xpi) as bundle:
            job = json.loads(bundle.read("job.json"))
        self.receipt = job["receipt"]
        staging = Path(job["downloadDir"])
        for item in job["queue"]:
            receipt = None
            if self.reserve:
                status, body = self.post({"progress": True, "key": item["key"], "phase": "reserve"})
                self.admissions.append(status)
                if status != 204:
                    receipt = {"key": item["key"], "reason": body.get("stop") or "could not reserve space"}
            part = staging / (item["name"] + ".part")
            for done in ([] if receipt else self.steps):
                grow(part, done)
                if self.interrupt == done:
                    raise KeyboardInterrupt
                status, body = self.post({"progress": True, "key": item["key"], "phase": "downloading",
                                          "bytes_done": BLOCK if self.understate else done, "bytes_total": self.total})
                self.during.append(storage.outstanding(key_of(staging)))
                if status == 409:
                    self.stops.append(body)
                    if self.obey:
                        receipt = {"key": item["key"], "reason": body["stop"]}
                        break
            if receipt is None:
                part.rename(staging / item["name"])
                receipt = {"key": item["key"], "project_id": item["project_id"], "file_id": item["file_id"],
                           "file_page": item["file_page"], "filename": item["name"],
                           "download_page": f"https://www.curseforge.com/wow/addons/{item['slug']}/download/{item['file_id']}",
                           "source": f"https://mediafilez.forgecdn.net/files/0/{item['file_id']}/{item['name']}"}
            elif self.active:
                receipt["active"] = True  # Firefox could not stop it
            self.post(receipt)
        self.post({"done": True})


class FirefoxHarness(BrowserWorkspace):
    def batch(self, helper, capacity, queue=(JOB,)):
        workspace = self.root / "scratch"
        self.staging, self.directory = workspace / "firefox-downloads", self.root / "incoming"
        self.staging.mkdir(parents=True, exist_ok=True)
        self.directory.mkdir(exist_ok=True)
        with Volume(capacity, self.staging, self.directory) as self.volume:
            try:
                return firefox_batch(helper, [dict(job) for job in queue], self.directory, workspace, Mock())
            finally:
                self.held = [held.held.outstanding for held in helper.held]
                release_held(helper.held)  # what closing the session does

    def assert_refused(self, row, kind, helper=None):
        self.assertEqual(row["issue_kind"], kind, row)
        self.assertEqual([path for path in self.staging.iterdir() if path.name.startswith("Example")], [])
        self.assertFalse((self.directory / NAME).exists())  # nothing handed to review


class FirefoxReservationTests(FirefoxHarness):
    def test_no_room_for_one_whole_download_never_starts_the_helper(self):  # (a)
        helper = FakeHelper([BLOCK])
        self.assert_kind("low_space", lambda: self.batch(helper, RESERVE_BYTES + CAP - 1))
        self.assertFalse(helper.installed)

    def test_each_file_is_admitted_before_it_starts_and_a_refused_one_is_never_downloaded(self):  # (a)
        helper = FakeHelper([CAP // 2 + BLOCK])
        rows = self.batch(helper, RESERVE_BYTES + CAP + CAP // 2, queue=(JOB, SECOND))
        self.assertNotIn("reason", rows["example"])  # the first fitted and is on disk now ...
        self.assertEqual(helper.admissions, [204, 409])  # ... so the second's whole reservation did not
        self.assertEqual(rows["second"]["issue_kind"], "low_space")
        self.assertFalse((self.staging / "Second-1.0.zip.part").exists())  # never started
        self.assertEqual((self.directory / NAME).stat().st_size, CAP // 2 + BLOCK)
        self.assertGreaterEqual(self.volume.lowest, RESERVE_BYTES)

    def test_held_whole_for_the_transfer_and_shrunk_only_by_a_smaller_announcement(self):  # (b)
        helper = FakeHelper(list(range(BLOCK, 4 * BLOCK + 1, BLOCK)))
        self.assertNotIn("reason", self.batch(helper, RESERVE_BYTES + CAP)["example"])
        self.assertEqual(helper.during, [CAP] * 4)
        helper = FakeHelper(list(range(BLOCK, 4 * BLOCK + 1, BLOCK)), total=4 * BLOCK)
        shutil.rmtree(self.root / "incoming")
        self.assertNotIn("reason", self.batch(helper, RESERVE_BYTES + CAP)["example"])
        self.assertEqual(helper.during, [4 * BLOCK] * 4)

    def test_an_exact_fit_completes(self):  # (f)
        helper = FakeHelper([CAP // 4, CAP // 2, CAP])
        rows = self.batch(helper, RESERVE_BYTES + CAP)
        self.assertNotIn("reason", rows["example"])
        self.assertEqual(helper.stops, [])
        self.assertEqual((self.directory / NAME).stat().st_size, CAP)
        self.assertEqual(self.held, [])

    def test_bytes_past_the_announced_total_stop_at_once(self):  # (c)
        helper = FakeHelper([BLOCK, 256 * KiB, 256 * KiB + BLOCK, CAP], total=256 * KiB)
        rows = self.batch(helper, RESERVE_BYTES + CAP)
        self.assert_refused(rows["example"], "invalid_archive")
        self.assertIn("announced", rows["example"]["reason"])
        self.assertEqual(len(helper.stops), 1)  # the first report past the total

    def test_a_helper_that_ignores_the_stop_is_still_refused(self):  # (c)
        helper = FakeHelper([BLOCK, 256 * KiB + BLOCK], total=256 * KiB, obey=False)
        self.assert_refused(self.batch(helper, RESERVE_BYTES + CAP)["example"], "invalid_archive")

    def test_bytes_on_disk_count_when_the_report_understates_them(self):  # (c)
        helper = FakeHelper([BLOCK, 128 * KiB], total=64 * KiB, understate=True)
        self.assert_refused(self.batch(helper, RESERVE_BYTES + CAP)["example"], "invalid_archive")

    def test_the_cap_holds_without_an_announcement(self):  # (c)
        helper = FakeHelper([BLOCK, CAP + 1])
        row = self.batch(helper, RESERVE_BYTES + 2 * CAP)["example"]
        self.assert_refused(row, "invalid_archive")
        self.assertIn("larger than 524,288 bytes", row["reason"])

    def test_an_announcement_above_the_cap_stops_it(self):  # (c)
        helper = FakeHelper([BLOCK], total=CAP + 1)
        self.assert_refused(self.batch(helper, RESERVE_BYTES + CAP)["example"], "invalid_archive")

    def test_a_download_started_without_a_reservation_is_refused(self):  # (a)
        helper = FakeHelper([BLOCK, 2 * BLOCK], reserve=False)
        row = self.batch(helper, RESERVE_BYTES + CAP)["example"]
        self.assertIn("had not reserved space", row["reason"])
        self.assertEqual(len(helper.stops), 1)
        self.assertEqual(list(self.staging.iterdir()), [])

    def test_a_download_firefox_could_not_stop_keeps_its_reservation_until_the_session_ends(self):  # (d)
        helper = FakeHelper([BLOCK, CAP + 1], active=True)
        rows = self.batch(helper, RESERVE_BYTES + 2 * CAP)
        self.assertEqual(rows["example"]["issue_kind"], "invalid_archive")
        self.assertEqual(self.held, [CAP])  # handed to the session, released when it stops geckodriver

    def test_an_interrupted_batch_hands_the_reservation_to_the_session(self):  # (d)
        helper = FakeHelper([BLOCK, 2 * BLOCK], interrupt=2 * BLOCK)
        with self.assertRaises(KeyboardInterrupt):
            self.batch(helper, RESERVE_BYTES + CAP)
        self.assertEqual(self.held, [CAP])

    def test_a_finished_file_is_verified_then_released(self):  # (d, f)
        helper = FakeHelper([BLOCK, 64 * KiB - 1], total=64 * KiB)
        row = self.batch(helper, RESERVE_BYTES + CAP)["example"]
        self.assert_refused(row, "invalid_archive")
        self.assertIn("differs from the size", row["reason"])
        self.assertEqual(self.held, [])


class CrossVolumeMoveTests(BrowserWorkspace):
    """A staged Firefox file moved to a folder on another volume is a copy: it holds its size first."""

    def receipt(self, destination_free):
        staging, directory = self.root / "staging", self.root / "incoming"
        staging.mkdir()
        directory.mkdir()
        (staging / NAME).write_bytes(b"z" * (64 * KiB))
        row = {"key": "example", "project_id": 12, "file_id": 22, "file_page": JOB["file_page"], "filename": NAME,
               "source": CDN_URL}
        volumes = lambda path: "incoming" if Path(path).is_relative_to(directory) else "staging"  # noqa: E731
        with patch("portable_steward.storage.volume_for", side_effect=volumes), \
                patch("portable_steward.storage.shutil.disk_usage",
                      side_effect=lambda path: Usage(destination_free if volumes(path) == "incoming" else 10**12)):
            return firefox_receipt(row, dict(JOB), directory, staging, {}, 64 * KiB), staging, directory

    def test_too_little_room_on_the_destination_is_low_space_and_nothing_is_left(self):
        row, staging, directory = self.receipt(RESERVE_BYTES + 64 * KiB - 1)
        self.assertEqual(row["issue_kind"], "low_space")
        self.assertEqual(list(staging.iterdir()), [])
        self.assertEqual(list(directory.iterdir()), [])

    def test_room_on_the_destination_moves_it(self):
        row, staging, directory = self.receipt(RESERVE_BYTES + 64 * KiB)
        self.assertNotIn("reason", row)
        self.assertEqual((directory / NAME).stat().st_size, 64 * KiB)


class ConcurrentBrowserAndGitHubTests(ChromiumHarness):
    """(e) Three GitHub transfers (receive_file, as fetch_github's pool runs them) and one browser
    download on one volume, free space from one shared count of the bytes really written."""

    def github(self, index, size, gate=None):
        path = self.root / f"github-{index}.zip"
        queue = [b"x" * BLOCK] * (size // BLOCK)

        def read(_n):
            if gate is not None:
                gate.wait(10)
            return queue.pop() if queue else b""
        try:
            return receive_file(read, path, what="GitHub download")[0]
        except StewardError as error:
            return error

    def shared(self, capacity):
        directory = self.root / "download"
        paths = [self.root / f"github-{index}.zip" for index in range(3)] + [directory / GUID, directory / NAME]
        return SharedDisk(capacity, paths)

    def counting(self, activity, count, reached):
        real = storage.require_space
        seen = [0]

        def checked(*needs, **kwargs):
            if needs[0][2] == activity:
                seen[0] += 1
                if seen[0] >= count:
                    reached.set()
            return real(*needs, **kwargs)
        return patch("portable_steward.storage.require_space", side_effect=checked)

    def test_github_windows_in_flight_refuse_the_browser_before_it_writes(self):
        disk = self.shared(RESERVE_BYTES + 3 * WINDOW + CAP - 1)  # the windows fit; windows + the cap do not
        checked, release = threading.Event(), threading.Event()
        results = [None] * 3
        threads = [threading.Thread(target=lambda i=i: results.__setitem__(i, self.github(i, 2 * WINDOW, release)))
                   for i in range(3)]
        with patch("portable_steward.storage.shutil.disk_usage", side_effect=disk.usage), \
                self.counting("the GitHub download", 3, checked):
            for thread in threads:
                thread.start()
            self.assertTrue(checked.wait(10))  # all three hold a window, none has written yet
            try:
                self.assert_kind("low_space", lambda: self.run_download(self.steps(CAP), 0, volume=nullcontext()))
            finally:
                release.set()
                for thread in threads:
                    thread.join(30)
        self.assertNotIn("Page.navigate", self.calls)  # the browser was never asked to download
        self.assertEqual(list(self.directory.iterdir()), [])
        self.assertEqual(results, [2 * WINDOW] * 3)
        self.assertGreaterEqual(disk.lowest, RESERVE_BYTES)

    def test_a_browser_holding_its_whole_reservation_refuses_github_windows_before_they_write(self):
        disk = self.shared(RESERVE_BYTES + CAP + WINDOW + WINDOW // 2)  # one window fits beside the cap
        checked = threading.Event()
        results = [None] * 3

        def hook(method, _params):
            if method == "Page.navigate":  # the browser's reservation is held, it has not written yet
                threads = [threading.Thread(target=lambda i=i: results.__setitem__(i, self.github(i, WINDOW, checked)))
                           for i in range(3)]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join(30)
        with patch("portable_steward.storage.shutil.disk_usage", side_effect=disk.usage), \
                self.counting("the GitHub download", 3, checked):
            result = self.run_download(self.steps(CAP), 0, hook, volume=nullcontext())
        self.assertEqual(result["file_id"], 22)
        refused = [r for r in results if isinstance(r, StewardError)]
        self.assertEqual(len(refused), 2, results)
        self.assertTrue(all(r.issue_kind == "low_space" for r in refused))
        self.assertEqual(sum((self.root / f"github-{i}.zip").exists() for i in range(3)), 1)  # refused wrote nothing
        self.assertGreaterEqual(disk.lowest, RESERVE_BYTES)

    def test_writing_together_never_crosses_the_reserve(self):
        disk = self.shared(RESERVE_BYTES + CAP + 2 * WINDOW)  # less than the GitHub transfers want
        results, threads = [None] * 3, []

        def hook(method, _params):
            if method == "Page.navigate":
                threads.extend(threading.Thread(target=lambda i=i: results.__setitem__(i, self.github(i, 2 * WINDOW)))
                               for i in range(3))
                for thread in threads:
                    thread.start()
            if method == "Browser.getVersion":
                os.sched_yield() if hasattr(os, "sched_yield") else None  # let the GitHub writers run between reports
        with patch("portable_steward.storage.shutil.disk_usage", side_effect=disk.usage):
            try:
                result = self.run_download(self.steps(CAP, parts=8), 0, hook, volume=nullcontext())
            finally:
                for thread in threads:
                    thread.join(30)
        self.assertEqual(result["file_id"], 22)  # admitted first, so its whole download had room
        self.assertGreaterEqual(disk.lowest, RESERVE_BYTES)
        self.assertTrue(any(isinstance(r, StewardError) and r.issue_kind == "low_space" for r in results), results)
        for index, value in enumerate(results):
            self.assertEqual((self.root / f"github-{index}.zip").exists(), isinstance(value, int))


class FirefoxBesideGitHubTests(FirefoxHarness):
    def test_a_github_window_in_flight_refuses_the_firefox_stage_before_it_starts(self):  # (e)
        directory = self.root / "scratch" / "firefox-downloads"
        directory.mkdir(parents=True)
        with patch("portable_steward.storage.shutil.disk_usage", return_value=Usage(RESERVE_BYTES + CAP)), \
                SpaceGuard(directory, "the GitHub download") as github:
            github.observe(0, 0)  # what one fetch_github transfer holds before its first byte
            helper = FakeHelper([BLOCK])
            self.assert_kind("low_space", lambda: firefox_batch(helper, [dict(JOB)], self.root / "incoming",
                                                                 self.root / "scratch", Mock()))
        self.assertFalse(helper.installed)


class WorkflowPrecheckTests(BrowserWorkspace):
    """addon_workflow checks a whole ZIP of the cap fits before it launches a browser (it holds nothing)."""

    def prepare(self, free):
        from addon_workflow import Workflow
        from portable_steward.library import Game, Library
        game = Game(self.root / "game/_forever_", "1.60.1.10000")
        game.addons.mkdir(parents=True, exist_ok=True)
        publisher = Mock()
        flow = Workflow(Library(self.root / "private", game), curseforge=publisher)
        asset = {"id": 22, "project_id": 12, "version": "2.0", "name": NAME, "url": JOB["file_page"], "changelog_url": "",
                 "notes": "", "beta": False, "provider": "curseforge", "flavour": "Forever", "game_version": "1.60.1"}
        with patch.object(Game, "find", return_value=game), patch.object(Game, "require_closed"), \
                patch("portable_steward.storage.shutil.disk_usage", return_value=Usage(free)):
            try:
                flow.prepare("https://www.curseforge.com/wow/addons/example", asset=asset)
            except (StewardError, OSError) as error:  # the Mock publisher saves no ZIP for the review
                return error, publisher
        return None, publisher

    def test_no_room_for_a_whole_zip_never_launches_the_browser(self):
        error, publisher = self.prepare(RESERVE_BYTES + CAP - 1)
        self.assertEqual(error.issue_kind, "low_space")
        self.assertFalse(publisher.download.called)

    def test_room_for_a_whole_zip_hands_over_to_the_browser_route(self):
        _, publisher = self.prepare(RESERVE_BYTES + CAP)
        self.assertTrue(publisher.download.called)  # its own reservation is admitted there


class WindowsBrowserLedgerKeyTests(WindowsLedgerKeyTests):
    """(h) A browser's whole reservation is keyed by `volume_for` on Windows (kernel32 stubbed)."""

    def hold(self, games):
        cap = patch("size_policy.MAX_ARCHIVE_BYTES", WINDOW)
        cap.start()
        self.addCleanup(cap.stop)
        return BrowserReservation(games, "publisher ZIP download")


if __name__ == "__main__":
    unittest.main()
