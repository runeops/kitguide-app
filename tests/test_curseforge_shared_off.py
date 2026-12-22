"""APP-curseforge-shared-off-v1 (Ring 0 #14): a shared build keeps CurseForge browser automation off.

`portable_steward.curseforge.SHARED_BUILD` is a committed True. Under it every browser entry point of
`BrowserPublisher` stops first and the existing manual routes apply: the publisher link with Import ZIP
guidance, a waiting "Import downloaded ZIP" update step, and the Downloads pickup. Every browser launch
point is poisoned, so any attempt fails the test. The owner build (patched False) keeps its browser route.
Fixtures are reused from the AW-13 lifecycle and CF-S1 Downloads pickup tests; synthetic data only.
"""
from contextlib import nullcontext
import importlib
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from addon_files import StewardError, digest
from addon_workflow import PublisherDownloadRequired, link
from portable_steward import curseforge
from portable_steward.curseforge import BrowserPublisher

import test_aw13_provider_identity as aw13
import test_cf_s1_downloads_pickup as s1

OFF = "CurseForge browser automation is off in this build."
LAUNCH_POINTS = ("portable_steward.curseforge.run", "portable_steward.publisher_browser.run",
                 "portable_steward.publisher_browser.PublisherSession.run", "portable_steward.publisher_browser.subprocess.Popen")


def shared_build(case, value=True):
    patcher = patch("portable_steward.curseforge.SHARED_BUILD", value)
    patcher.start()
    case.addCleanup(patcher.stop)


def poison(case, targets=LAUNCH_POINTS):
    """Any browser launch fails the test, even one a caller swallows: every poisoned call is checked at the end."""
    mocks = []
    for target in targets:
        patcher = patch(target, side_effect=AssertionError(f"browser launched through {target}"))
        mocks.append((target, patcher.start()))
        case.addCleanup(patcher.stop)
    case.addCleanup(lambda: case.assertEqual([target for target, mock in mocks if mock.called], [], "a browser was launched"))


def tree(path):
    return sorted(str(item.relative_to(path)) for item in Path(path).rglob("*"))


class SwitchTests(unittest.TestCase):
    def test_shared_build_is_a_committed_true_that_no_environment_or_file_changes(self):
        self.assertIs(curseforge.SHARED_BUILD, True)
        text = Path(curseforge.__file__).read_text(encoding="utf-8")
        self.assertEqual(text.count("\nSHARED_BUILD = True"), 1)
        for reader in ("environ", "getenv", "argv", "SHARED_BUILD ="):
            self.assertEqual(text.count(reader), 1 if reader == "SHARED_BUILD =" else 0, reader)
        hostile = {"SHARED_BUILD": "0", "KITGUIDE_SHARED_BUILD": "false", "OWNER_BUILD": "1"}
        with patch.dict(os.environ, hostile):
            self.assertIs(importlib.reload(curseforge).SHARED_BUILD, True)


class GateTests(unittest.TestCase):
    """Each BrowserPublisher entry point stops first, before reading any argument or the filesystem."""

    def setUp(self):
        scratch = tempfile.TemporaryDirectory(dir=ROOT / "tests")
        self.addCleanup(scratch.cleanup)
        self.home = Path(scratch.name)
        (self.home / "browser-preference.json").write_text('{"browser": "Firefox"}', encoding="utf-8")
        shared_build(self)
        self.publisher = BrowserPublisher(self.home)
        poison(self)
        self.before = tree(self.home)
        self.addCleanup(lambda: self.assertEqual(tree(self.home), self.before, "the browser home was touched"))

    def test_prime_records_nothing_and_reads_no_package(self):
        packages = {"a": {"source": aw13.CF_OLD, "name": "Spoken", aw13.IDENTITY: {"url": aw13.CF_OLD}}}
        for value in (packages, packages, {}, None, "not packages"):
            self.assertIsNone(self.publisher.prime(value))
            self.assertEqual((self.publisher.rows, self.publisher.recorded), ({}, set()))

    def test_run_lookup_and_resolve_refuse_before_reading_arguments(self):
        calls = (lambda: self.publisher.run([{"key": "spoken", "slug": "spoken", "project_id": None}]),
                 lambda: self.publisher.run(None, self.home, print), lambda: self.publisher.lookup("spoken"),
                 lambda: self.publisher.lookup(None, 100), lambda: self.publisher.resolve({"source": aw13.CF_OLD}),
                 lambda: self.publisher.resolve({}, beta=True), lambda: self.publisher.resolve(None))
        for number, call in enumerate(calls):
            # lookup and resolve stop by themselves, without reaching run.
            method = patch.object(BrowserPublisher, "run", side_effect=AssertionError("run")) if number > 1 else nullcontext()
            with self.assertRaises(StewardError) as caught, method:
                call()
            self.assertEqual(str(caught.exception), OFF)
            self.assertNotIsInstance(caught.exception, PublisherDownloadRequired)

    def test_download_is_the_manual_step_and_writes_nothing(self):
        destination = self.home / "addon.zip"
        asset = {"id": 100, "project_id": aw13.CF_ID, "name": "Spoken-1.0.zip", "url": aw13.CF_OLD + "/files/100"}
        with patch("portable_steward.curseforge.tempfile.TemporaryDirectory", side_effect=AssertionError("temp dir")):
            for arguments in (({"source": aw13.CF_OLD}, asset, destination, print), (None, None, None, None)):
                with self.assertRaises(PublisherDownloadRequired) as caught:
                    self.publisher.download(*arguments)
                self.assertIs(caught.exception.manual_download, True)
                self.assertTrue(str(caught.exception))
        self.assertFalse(destination.exists())

    def test_construction_reads_no_browser_preference_even_a_corrupt_one(self):
        self.assertIsNone(self.publisher.preferred)
        (self.home / "browser-preference.json").write_text("{not json", encoding="utf-8")
        publisher = BrowserPublisher(self.home)
        with patch("portable_steward.curseforge.read_json", side_effect=AssertionError("preference read")):
            publisher = BrowserPublisher(self.home)
        self.assertEqual((publisher.preferred, publisher.session.preferred), (None, None))
        with self.assertRaises(StewardError):
            publisher.resolve({"source": aw13.CF_OLD})
        shared_build(self, False)  # The owner build still reads it, so a corrupt file fails as at base.
        with self.assertRaises(ValueError):
            BrowserPublisher(self.home)

    def test_close_of_a_session_that_never_ran_launches_nothing(self):
        self.publisher.close()
        self.assertTrue(self.publisher.session.closed)


class ManualRouteTests(aw13.LifecycleFixture):
    """Workflow, check and collection flows land in the existing manual route; GitHub is unchanged."""

    def setUp(self):
        super().setUp()
        shared_build(self)
        poison(self)

    def test_resolve_of_a_curseforge_link_returns_the_publisher_link_and_import_zip_guidance(self):
        url = aw13.CF_OLD + "/files/100"
        self.assertEqual(self.flow.resolve(url), {
            "intent": link(url), "releases": [], "manual": True, "url": url,
            "message": OFF + " Open the publisher and import the exact Forever ZIP."})

    def test_a_check_offers_no_candidate_and_an_update_waits_for_the_downloaded_zip(self):
        key, _ = self.install_curseforge()
        self.release_curseforge("spoken", aw13.CF_ID, "2.0", 200)
        before = self.snapshot()
        result = self.check()[key]
        self.assertIsNone(result["candidate"])
        self.assertIn(OFF, result["reason"])
        asset = self.cf_asset(aw13.CF_OLD, 200, self.curseforge.archives[200])
        with self.assertRaises(PublisherDownloadRequired):
            self.flow.prepare(aw13.CF_OLD, asset=asset, package_id=key)
        self.assertEqual((self.curseforge.jobs, self.browser.rows), ([], {}))
        self.assert_unchanged(before)

    def test_collection_prepare_of_a_curseforge_link_adds_nothing_and_asks_for_attention(self):
        recipe = {"format": "addonwell-collection", "schema_version": 1, "name": "Shared", "game": "wow-forever",
                  "addons": [{"name": "Other", "channel": "stable", "url": aw13.CF_ORIGIN + "other"}]}
        self.install_github()
        before = self.snapshot()
        prepared = self.flow.prepare_collection(recipe, [0])
        self.assertEqual(prepared["plans"], [])
        self.assertEqual([item["url"] for item in prepared["attention"]], [aw13.CF_ORIGIN + "other"])
        self.assertIn(OFF, prepared["attention"][0]["reason"])
        self.assert_unchanged(before)

    def test_github_sources_check_and_update_as_before(self):
        key, _ = self.install_github()
        self.release_github("2.0", 20)
        result = self.check()[key]
        self.assertEqual((result["state"], result["candidate"]["id"]), ("Available", 20))
        self.assertFalse(self.flow.resolve(aw13.GH_OLD)["manual"])
        _, after = self.update(key, result)
        self.assertEqual(after["version"], "v2.0")


class UpdateRouteTests(s1.PickupFixture):
    """The desktop update job of a CurseForge candidate waits for "Import downloaded ZIP"; Downloads pickup resumes it."""

    def setUp(self):
        # Poisoned below the fixture's own `curseforge.run` stand-in, so no BrowserPublisher method may run a browser.
        poison(self, ("portable_steward.curseforge.BrowserPublisher.run",) + LAUNCH_POINTS[1:])
        super().setUp()  # Its waiting update runs through `update` below, in the shared build.
        shared_build(self)
        poison(self, LAUNCH_POINTS[:1])
        patcher = patch("desktop_bridge.launch", return_value={"message": "Launch requested"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def update(self, keys, **options):
        with patch("portable_steward.curseforge.SHARED_BUILD", True):  # The base fixture turns the owner build on.
            return super().update(keys, **options)

    def test_the_update_waits_for_import_downloaded_zip_and_downloads_pickup_resumes_it(self):
        self.assertEqual((self.item["state"], self.item["issue"]["action"]), ("manual_required", "open_publisher"))
        self.assertTrue(self.item["manual_import_available"])
        self.assertTrue(self.item["message"].startswith("Publisher browser support is unavailable."), self.item["message"])
        self.assertIn('"Import downloaded ZIP', self.item["message"])
        self.assertEqual(self.library.read()["packages"][self.key], self.before_package)
        self.desktop.downloads_dir = self.downloads
        self.desktop.job = {"id": "latest", "action": "update", "state": "manual_required", "items": self.waiting["items"],
                            "target": s1.base.identity(str(self.library.game.root))}
        self.desktop._save_job()
        with patch.object(s1.dp, "read_zone_identifier", side_effect=lambda path: s1.zone()):
            self.desktop.request("resume_from_downloads", {"job_id": "latest", "package_id": self.key})
            self.desktop.join_workers()
        item = next(item for item in self.desktop.last_update()["items"] if item["id"] == self.key)
        self.assertEqual((item["state"], item["manual_zip"]["verification"]), ("installed", "user_selected_zip"))
        row = self.library.read()["packages"][self.key]
        self.assertEqual((row["version"], row["archive_sha256"]), ("2.0", digest(self.archive)))

    def test_a_retry_of_the_waiting_item_still_waits_without_a_browser(self):
        again = self.update([self.key], prior_items=self.waiting["items"])
        self.assertEqual(again["items"][0]["state"], "manual_required")


class OwnerBuildTests(aw13.LifecycleFixture):
    """SHARED_BUILD False: the owner build still primes, resolves and downloads through the (faked) browser."""

    def setUp(self):
        super().setUp()
        shared_build(self, False)

    def test_prime_resolve_and_download_call_the_browser_run_as_before(self):
        key, _ = self.install_curseforge()
        self.release_curseforge("spoken", aw13.CF_ID, "2.0", 200)
        result = self.check()[key]
        self.assertEqual((result["state"], result["candidate"]["id"]), ("Available", 200))
        self.assertEqual(self.curseforge.jobs, [{"key": "spoken", "slug": "spoken", "project_id": None}])
        self.assertIn("spoken", self.browser.rows)
        self.assertEqual(self.browser.recorded, {"spoken"})
        _, after = self.update(key, result)
        self.assertEqual((after["version"], self.curseforge.jobs[-1]["file_page"]), ("2.0", aw13.CF_OLD + "/files/200"))


if __name__ == "__main__":
    unittest.main()
