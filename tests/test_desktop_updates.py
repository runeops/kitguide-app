"""Desktop update outcomes using the shared writer and disposable addon folders."""
from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from addon_files import StewardError, digest, write_json
from addon_workflow import Workflow, identity
from desktop_bridge import Desktop
from portable_steward import desktop_updates
from portable_steward.library import Game, Library


class UpdateFixture(unittest.TestCase):
    def setUp(self):
        owner = patch("portable_steward.curseforge.SHARED_BUILD", False)  # The owner build: CurseForge browser route on.
        owner.start()
        self.addCleanup(owner.stop)
        directory = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.desktop = Desktop(self.root / "manager")
        game = Game(self.root / "game", "1.60.1.70938")
        game.addons.mkdir(parents=True)
        self.library = self.desktop.library = Library(self.desktop.home, game)
        finder = patch.object(Game, "find", return_value=game)
        closed = patch.object(Game, "require_closed")
        finder.start()
        self.closed = closed.start()
        self.addCleanup(finder.stop)
        self.addCleanup(closed.stop)
        self.archives = {}

    def create_zip(self, name, version, requires=""):
        archive = self.root / f"{name}-{version}.zip"
        dependencies = f"## Dependencies: {requires}\n" if requires else ""
        with ZipFile(archive, "w") as output:
            output.writestr(f"{name}/{name}.toc", f"## Interface: 16001\n## Version: {version}\n{dependencies}")
        return archive

    def candidate(self, name, requires=""):
        source = f"https://github.com/example/{name}"
        before = self.create_zip(name, "1.0", requires)
        self.library.change(self.library.inspect(before, name=name, source=source, version="1.0"))
        packages = self.library.read()["packages"]
        key = next(key for key, row in packages.items() if row["name"] == name)
        archive = self.create_zip(name, "2.0", requires)
        asset = {"id": len(packages), "name": archive.name, "size": archive.stat().st_size,
                 "sha256": digest(archive), "version": "2.0", "notes": "",
                 "url": f"{source}/releases/download/2.0/{archive.name}"}
        cache = self.desktop.cache()
        cache["items"][key] = {"state": "Available", "candidate": asset, "installed": identity(packages[key])}
        write_json(self.desktop.cache_file(), cache)
        self.archives[asset["id"]] = archive
        return key, archive

    def download(self, asset, destination, progress):
        data = self.archives[asset["id"]].read_bytes()
        destination.write_bytes(data)
        progress("downloading", message="Downloading", bytes_done=len(data), bytes_total=len(data))

    def update(self, keys, job_id="test", desktop=None, **options):
        desktop = desktop or self.desktop
        desktop.job = {"id": job_id, "action": "update", "state": "running"}
        _, _, fingerprint = desktop_updates.selection(desktop)
        result = desktop_updates.update(desktop, keys, fingerprint, **options)
        desktop.job["state"] = ("manual_required" if result.get("manual_required")
                                else desktop_updates.finished_state(result))
        return result



class DesktopUpdateTests(UpdateFixture):
    def test_partial_commit_retains_receipt_and_only_unfinished_keys(self):
        first, _ = self.candidate("First")
        second, _ = self.candidate("Second")
        third, _ = self.candidate("Third")
        real_change = self.library.change

        def change(preview, key):
            if key == second:
                raise StewardError("Dependency changed")
            return real_change(preview, key)

        with patch("portable_steward.publishers.download", side_effect=self.download), \
             patch.object(self.library, "change", side_effect=change), \
             patch("portable_steward.desktop_updates.launch") as launch:
            result = self.update([first, second, third], play=True, brief=True, launch_game=launch)
        self.assertEqual([item["state"] for item in result["items"]], ["installed", "blocked", "untouched"])
        self.assertEqual(result["issue"]["action"], "review_details")
        self.assertEqual(result["items"][1]["issue"], result["issue"])
        self.assertEqual(result["installed"], 1)
        self.assertTrue(result["items"][0]["receipt"])
        self.assertTrue(result["items"][0]["bytes_total"])
        self.assertFalse(result.get("brief_pending"))
        launch.assert_not_called()
        retry = desktop_updates.retry_selection(self.desktop, self.desktop.job)
        self.assertEqual(retry["keys"], [second, third])
        cache = self.desktop.cache()
        cache["items"][second]["candidate"]["id"] = 99
        write_json(self.desktop.cache_file(), cache)
        with self.assertRaisesRegex(StewardError, "Second changed"):
            desktop_updates.retry_selection(self.desktop, self.desktop.job)

    def test_launch_exception_keeps_installation_and_queues_optional_brief(self):
        key, _ = self.candidate("Example")
        with patch("portable_steward.publishers.download", side_effect=self.download), \
             patch("portable_steward.desktop_updates.launch", side_effect=OSError("Missing launcher")) as launch:
            result = self.update([key], play=True, brief=True, launch_game=launch)
        self.assertEqual(result["message"], "Updated; game launch needs attention.")
        self.assertEqual(result["items"][0]["state"], "installed")
        self.assertEqual(result["launch"]["state"], "needs_attention")
        self.assertTrue(result["brief_pending"])
        self.assertTrue(self.desktop.job["launch_requested"])
        self.assertEqual(self.library.read()["packages"][key]["version"], "2.0")

    def test_interruption_after_commit_excludes_verified_release_from_retry(self):
        first, _ = self.candidate("First")
        second, _ = self.candidate("Second")

        def checkpoint(point):
            if point == "committed":
                raise KeyboardInterrupt()

        with patch("portable_steward.publishers.download", side_effect=self.download), \
             patch.object(self.library, "checkpoint", side_effect=checkpoint):
            with self.assertRaises(KeyboardInterrupt):
                self.update([first, second], play=True)
        self.desktop.job["state"] = "interrupted"
        self.assertEqual(self.desktop.job["items"][0]["state"], "installing")
        retry = desktop_updates.retry_selection(self.desktop, self.desktop.job)
        self.assertEqual(retry["keys"], [second])
        self.assertEqual(retry["completed"], [first])
        self.assertFalse(self.desktop.job.get("launch_requested"))

    def test_sibling_retry_records_history_for_commit_verified_after_interruption(self):
        from portable_steward.change_history import ChangeHistory
        first, _ = self.candidate("First")
        second, _ = self.candidate("Second")
        cache = self.desktop.cache()
        cache["items"][first]["candidate"]["notes"] = "Reviewed notes describing the first release build"
        write_json(self.desktop.cache_file(), cache)

        def checkpoint(point):
            if point == "committed":
                raise KeyboardInterrupt()

        with patch("portable_steward.publishers.download", side_effect=self.download), \
             patch.object(self.library, "checkpoint", side_effect=checkpoint):
            with self.assertRaises(KeyboardInterrupt):
                self.update([first, second], job_id="interrupted")
        self.desktop.job["state"] = "interrupted"
        token = self.library.read()["last_recovery"]
        self.assertIsNotNone(desktop_updates.load_receipt(self.desktop, token))
        self.assertEqual(ChangeHistory(self.library).entries(), [])
        prior = deepcopy(self.desktop.job)
        retry = desktop_updates.retry_selection(self.desktop, prior)
        self.assertEqual((retry["keys"], retry["completed"]), ([second], [first]))
        real_change = self.library.change
        changed = []

        def change(preview, key=None):
            changed.append(key)
            return real_change(preview, key)

        with patch("portable_steward.publishers.download", side_effect=self.download), \
             patch.object(self.library, "change", side_effect=change):
            result = self.update(retry["keys"], job_id="retry", prior_items=prior["items"],
                                 prior_job_id=prior["id"], already_committed=retry["completed"])
        self.assertNotIn(first, changed)  # The verified commit is never installed again.
        rows = {row["id"]: row for row in ChangeHistory(self.library).entries()}
        self.assertIn(first, rows, "The release verified after the interruption has no history row.")
        self.assertEqual(rows[first]["receipt"], token)
        by_id = {item["id"]: item for item in result["items"]}
        self.assertEqual(by_id[first]["receipt"], token)
        self.assertIs(by_id[first]["history_saved"], True)
        self.assertNotIn("history_unsaved", result)
        self.assertEqual((rows[first]["from_version"], rows[first]["to_version"]), ("1.0", "2.0"))
        self.assertIn("Reviewed notes describing the first release", rows[first]["notes"])
        self.assertEqual(rows[first]["coverage"], "exact_release")
        self.assertNotEqual(rows[second]["receipt"], token)

    def test_pending_transaction_receipt_does_not_promote_an_install(self):
        key, archive = self.candidate("Example")
        before = self.library.read()["packages"][key]
        asset = self.desktop.cache()["items"][key]["candidate"]
        flow = Workflow(self.library)
        plan = flow.prepare(before["source"], asset=asset, path=archive, package_id=key)

        def checkpoint(point):
            if point == "before_commit":
                raise OSError("Interrupted before commit")

        with patch.object(self.library, "checkpoint", side_effect=checkpoint):
            with self.assertRaisesRegex(OSError, "Interrupted"):
                flow.apply(plan["id"])
        pending = self.library.read()["pending"]["token"]
        self.assertIsNotNone(desktop_updates.load_receipt(self.desktop, pending))
        self.assertIsNone(desktop_updates.committed(self.desktop, plan, before, pending))
        self.assertIsNone(desktop_updates.committed(self.desktop, plan, before))

    def test_manual_resume_preserves_prepared_exact_selection_and_checks_bytes(self):
        first, archive = self.candidate("First")
        second, wrong = self.candidate("Second")
        renamed = self.root / "Downloaded copy.zip"
        renamed.write_bytes(archive.read_bytes())

        def download(asset, destination, progress):
            if asset["id"] == 1:
                raise OSError("Publisher needs interaction")
            return self.download(asset, destination, progress)

        with patch("portable_steward.publishers.download", side_effect=download) as publisher:
            waiting = self.update([first, second])
            # Hotfix 2: the independent Second release installs while First waits for its ZIP.
            self.assertEqual([item["state"] for item in waiting["items"]], ["manual_required", "installed"])
            self.assertTrue(waiting["items"][1]["receipt"])
            self.assertTrue(waiting["failed"])
            self.assertTrue(waiting["manual_required"])
            self.assertEqual(waiting["issue"]["kind"], "publisher_interaction")
            self.assertEqual(waiting["issue"]["action"], "open_publisher")
            self.assertTrue(waiting["items"][0]["manual_import_available"])
            selection = desktop_updates.retry_selection(self.desktop, self.desktop.job)
            self.assertEqual(selection["keys"], [first])
            rejected = self.update(selection["keys"], manual_files={first: str(wrong)}, prior_items=waiting["items"])
            self.assertIn("does not match", rejected["message"])
            self.assertEqual(rejected["installed"], 0)
            resumed = self.update(selection["keys"], manual_files={first: str(renamed)}, prior_items=rejected["items"])
        self.assertEqual([item["state"] for item in resumed["items"]], ["installed", "installed"])
        self.assertEqual(publisher.call_count, 2)

    def test_unsigned_manual_resume_fails_closed(self):
        key, archive = self.candidate("Example")
        cache = self.desktop.cache()
        del cache["items"][key]["candidate"]["sha256"]
        write_json(self.desktop.cache_file(), cache)
        with patch("portable_steward.publishers.download", side_effect=OSError("Publisher needs interaction")):
            waiting = self.update([key])
        self.assertFalse(waiting["items"][0]["manual_import_available"])
        with self.assertRaisesRegex(StewardError, "exact waiting release"):
            self.update([key], manual_files={key: str(archive)}, prior_items=waiting["items"])
        self.assertEqual(self.library.read()["packages"][key]["version"], "1.0")


class ManualPublisherStepTests(UpdateFixture):
    """AW-06: a manual publisher download is one resumable step of the original exact selection.

    Runs through the bridge's start_job / resume_update requests, so the job record, refresh,
    reopen and Play handling are the real ones. Publisher HTTP and the browser helper are mocked.
    """

    def setUp(self):
        super().setUp()
        launch = patch("desktop_bridge.launch", return_value={"message": "Launch requested"})
        self.launched = launch.start()
        self.addCleanup(launch.stop)

    def start(self, keys, play=False, desktop=None):
        desktop = desktop or self.desktop
        _, _, fingerprint = desktop_updates.selection(desktop)
        job = desktop.request("start_job", {"action": "update", "payload": {
            "keys": keys, "fingerprint": fingerprint, "play": play}})
        desktop.join_workers()
        return job["id"], desktop.job_status()

    def resume(self, job_id, key, path, desktop=None):
        desktop = desktop or self.desktop
        job = desktop.request("resume_update", {"job_id": job_id, "package_id": key, "path": str(path)})
        desktop.join_workers()
        return job["id"], desktop.job_status()

    def refresh(self, results):
        """A real background publisher check whose publisher answer is `results`."""
        with patch("desktop_bridge.publishers.check_updates", return_value=results):
            self.desktop.request("start_job", {"action": "check", "payload": {}})
            self.desktop.join_workers()
        return self.desktop.last_update()

    def http_error(self, code):
        opener = MagicMock()
        opener.open.side_effect = HTTPError("https://github.com/", code, "refused", {}, None)
        return patch("portable_steward.publishers.build_opener", return_value=opener), opener

    def asset(self, key):
        return deepcopy(self.desktop.cache()["items"][key]["candidate"])

    def assert_pending(self, item, archive, version="2.0", publisher_issue=True):
        self.assertEqual(item["state"], "manual_required")
        if publisher_issue:
            self.assertEqual((item["issue"]["kind"], item["issue"]["action"]), ("publisher_interaction", "open_publisher"))
        self.assertEqual(item["to_version"], version)
        self.assertEqual(item["release_file"], archive.name)
        self.assertEqual(item["release_sha256"], digest(archive))
        self.assertEqual(item["release_size"], archive.stat().st_size)
        self.assertTrue(item["release_url"].endswith(f"/releases/tag/{version}"))
        self.assertTrue(item["manual_import_available"])

    def test_expired_link_keeps_identity_through_refresh_and_reopen_then_a_renamed_zip_resumes(self):
        key, archive = self.candidate("Alpha")
        asset = self.asset(key)
        renamed = self.root / "Alpha (1).zip"
        renamed.write_bytes(archive.read_bytes())
        expired, opener = self.http_error(404)
        with expired:
            job_id, status = self.start([key])
        item, = status["items"]
        self.assert_pending(item, archive)
        self.assertIn("HTTP 404", item["message"])
        self.assertEqual(opener.open.call_count, 1)
        # A refresh that sees the same release keeps the same pending step and its identity.
        pending = self.refresh({key: {"state": "Available", "candidate": asset, "reason": ""}})
        self.assertEqual(pending["id"], job_id)
        self.assert_pending(pending["items"][0], archive)
        self.assertEqual(pending["retry"]["retryable"], [key])
        # Reopening the engine reconnects to the same pending step (AW-02 job state).
        reopened = Desktop(self.desktop.home)
        reopened.library = self.library
        self.assertEqual(reopened.last_update()["id"], job_id)
        self.assert_pending(reopened.last_update()["items"][0], archive)
        with patch("portable_steward.publishers.download") as download:
            resumed_id, status = self.resume(job_id, key, renamed, desktop=reopened)
        download.assert_not_called()
        self.assertNotEqual(resumed_id, job_id)
        self.assertEqual((status["state"], status["items"][0]["state"]), ("complete", "installed"))
        row = self.library.read()["packages"][key]
        self.assertEqual((row["version"], row["archive_sha256"]), ("2.0", digest(archive)))
        self.launched.assert_not_called()

    def test_denied_access_offers_the_exact_page_without_another_route_and_rejects_a_wrong_zip(self):
        key, archive = self.candidate("Bravo")
        wrong = self.create_zip("Bravo", "2.0-repacked")
        denied, opener = self.http_error(403)
        with denied, patch("portable_steward.curseforge.run") as helper:
            job_id, status = self.start([key])
        # A refused publisher download is not retried through a browser or any other route.
        helper.assert_not_called()
        self.assertEqual(opener.open.call_count, 1)
        self.assert_pending(status["items"][0], archive)
        self.assertIn("could not serve this request", status["items"][0]["message"])
        refused_id, refused = self.resume(job_id, key, wrong)
        self.assert_pending(refused["items"][0], archive, publisher_issue=False)
        self.assertIn("does not match", refused["items"][0]["message"])
        self.assertEqual(self.library.read()["packages"][key]["version"], "1.0")
        _, status = self.resume(refused_id, key, archive)
        self.assertEqual(status["items"][0]["state"], "installed")
        self.assertEqual(self.library.read()["packages"][key]["version"], "2.0")

    def curseforge_candidate(self, name):
        source = f"https://www.curseforge.com/wow/addons/{name.lower()}"
        self.library.change(self.library.inspect(self.create_zip(name, "1.0"), name=name, source=source, version="1.0"))
        packages = self.library.read()["packages"]
        key = next(key for key, row in packages.items() if row["name"] == name)
        archive = self.create_zip(name, "2.0")
        asset = {"id": 22, "project_id": 12, "version": "2.0", "name": archive.name, "url": source + "/files/22",
                 "changelog_url": source + "/files/22", "notes": "", "beta": False, "provider": "curseforge",
                 "flavour": "WoW Forever", "game_version": "1.60.1"}
        cache = self.desktop.cache()
        cache["items"][key] = {"state": "Available", "candidate": asset, "installed": identity(packages[key])}
        write_json(self.desktop.cache_file(), cache)
        return key, archive, source

    def test_curseforge_challenge_or_no_browser_helper_names_the_exact_file_page_and_never_guesses(self):
        challenge = ("CurseForge requires browser verification. Open the exact release page and import its "
                     "downloaded ZIP; your selection is kept.")
        key, archive, source = self.curseforge_candidate("Charlie")
        before = self.library.read()["packages"][key]
        from portable_steward import publisher_browser
        cases = [({"return_value": {"charlie": {"key": "charlie", "reason": challenge}}}, [], "browser verification"),
                 ({"wraps": publisher_browser.run}, [], "Import ZIP")]  # No browser helper is installed.
        job_id = None
        for helper, browsers, reason in cases:
            with self.subTest(reason=reason), patch("portable_steward.curseforge.run", **helper) as mocked, \
                    patch("portable_steward.publisher_browser.detect", return_value=browsers):
                job_id, status = self.start([key])
                item, = status["items"]
                self.assertEqual(mocked.call_count, 1)  # One chosen route; nothing switched silently.
                self.assertEqual(item["state"], "manual_required")
                self.assertEqual(item["issue"]["action"], "open_publisher")
                self.assertEqual((item["release_url"], item["release_file"]), (source + "/files/22", archive.name))
                self.assertIn(reason, item["message"])
                # CurseForge publishes no SHA-256. AW-CF-S0 behavior change: the waiting item is now resumable
                # with the user's own ZIP of the exact released name, labelled as exactly that, never as a
                # publisher-verified file, and no checksum is invented for it.
                self.assertTrue(item["manual_import_available"])
                self.assertEqual(item["manual_verification"], "user_selected_zip")
                self.assertIsNone(item["release_sha256"])
                self.assertIn("no publisher SHA-256", item["message"])
                self.assertIn("not verified against a publisher checksum", item["message"])
        # A copy under another name is refused before anything is read into the library.
        renamed = self.root / "Charlie (1).zip"
        renamed.write_bytes(archive.read_bytes())
        refused_id, status = self.resume(job_id, key, renamed)
        item, = status["items"]
        self.assertEqual((item["state"], item["issue"]["kind"]), ("manual_required", "invalid_archive"))
        self.assertIn(f"Choose the ZIP named {archive.name}", item["message"])
        self.assertEqual(self.library.read()["packages"][key], before)
        # The exact released file name resumes that one waiting release with every content check.
        _, status = self.resume(refused_id, key, archive)
        item, = status["items"]
        self.assertEqual((status["state"], item["state"]), ("complete", "installed"))
        self.assertEqual(item["manual_zip"], {"verification": "user_selected_zip", "file_name": archive.name,
                                              "local_sha256": digest(archive)})
        self.assertIsNone(item["release_sha256"])
        self.assertIn("not verified against a publisher checksum", item["message"])
        row = self.library.read()["packages"][key]
        self.assertEqual((row["version"], row["archive_sha256"]), ("2.0", digest(archive)))
        self.assertNotIn("sha256", row.get("asset") or {})
        self.launched.assert_not_called()

    def test_resume_after_update_all_and_play_installs_only_that_release_and_never_starts_wow(self):
        first, archive = self.candidate("First")
        second, _ = self.candidate("Second")
        waiting_id = self.asset(first)["id"]

        def download(asset, destination, progress):
            if asset["id"] == waiting_id:
                raise OSError("Publisher needs interaction")
            return self.download(asset, destination, progress)

        with patch("portable_steward.publishers.download", side_effect=download):
            job_id, status = self.start([first, second], play=True)
        self.assertTrue(status["play_requested"])
        self.assertEqual([item["state"] for item in status["items"]], ["manual_required", "installed"])
        self.assertEqual(status["continuation"]["launch"]["state"], "not_attempted")
        self.launched.assert_not_called()
        _, status = self.resume(job_id, first, archive)
        self.launched.assert_not_called()
        self.assertFalse(status["play_requested"])
        self.assertEqual(status["continuation"]["launch"], {"state": "none", "requested": False})
        self.assertEqual(status["state"], "complete")
        self.assertEqual([item["state"] for item in status["items"]], ["installed", "installed"])

    def test_changed_release_while_the_manual_step_waits_needs_review_for_old_or_new_zip(self):
        key, archive = self.candidate("Delta")
        with patch("portable_steward.publishers.download", side_effect=OSError("Publisher needs interaction")):
            job_id, status = self.start([key])
        newer = self.create_zip("Delta", "3.0")
        changed = {**self.asset(key), "id": 99, "version": "3.0", "name": newer.name, "size": newer.stat().st_size,
                   "sha256": digest(newer), "url": f"https://github.com/example/Delta/releases/download/3.0/{newer.name}"}
        pending = self.refresh({key: {"state": "Available", "candidate": changed, "reason": ""}})
        # The waiting step still names the release the user authorized, never the new one.
        self.assertEqual(pending["id"], job_id)
        self.assert_pending(pending["items"][0], archive)
        self.assertEqual(pending["retry"]["needs_review"], [key])
        self.assertEqual(pending["items"][0]["next_action"], "refresh_updates")
        for path in (archive, newer):
            with self.subTest(path=path.name), self.assertRaisesRegex(StewardError, "Review its current release") as raised:
                self.resume(job_id, key, path)
            self.assertEqual(raised.exception.issue_kind, "stale_selection")
        self.assertEqual(self.desktop.last_update()["id"], job_id)
        self.assertEqual(self.library.read()["packages"][key]["version"], "1.0")
        # The engine also refuses to satisfy the old waiting item with the new candidate's ZIP.
        with self.assertRaisesRegex(StewardError, "exact waiting release"):
            self.update([key], manual_files={key: str(newer)}, prior_items=pending["items"])
        self.assertEqual(self.library.read()["packages"][key]["version"], "1.0")

    def test_a_changed_sibling_neither_blocks_nor_joins_the_manual_resume(self):
        first, archive = self.candidate("First")
        second, _ = self.candidate("Second")
        waiting_id = self.asset(first)["id"]

        def download(asset, destination, progress):
            if asset["id"] == waiting_id:
                raise OSError("Publisher needs interaction")
            destination.write_bytes(b"not a zip")

        with patch("portable_steward.publishers.download", side_effect=download):
            job_id, status = self.start([first, second])
        self.assertEqual({item["id"]: item["state"] for item in status["items"]},
                         {first: "manual_required", second: "blocked"})
        cache = self.desktop.cache()
        cache["items"][second]["candidate"]["id"] = 99
        write_json(self.desktop.cache_file(), cache)
        with patch("portable_steward.publishers.download") as download:
            _, status = self.resume(job_id, first, archive)
        download.assert_not_called()
        self.assertEqual({item["id"]: item["state"] for item in status["items"]}, {first: "installed", second: "blocked"})
        self.assertEqual(status["retry"]["needs_review"], [second])
        packages = self.library.read()["packages"]
        self.assertEqual((packages[first]["version"], packages[second]["version"]), ("2.0", "1.0"))

    def test_an_exact_imported_zip_meets_the_same_dependency_review_as_a_download(self):
        key, _ = self.candidate("Needy")
        needy = self.create_zip("Needy", "2.0", "MissingLib")
        cache = self.desktop.cache()
        cache["items"][key]["candidate"].update(size=needy.stat().st_size, sha256=digest(needy))
        write_json(self.desktop.cache_file(), cache)
        self.archives[cache["items"][key]["candidate"]["id"]] = needy
        with patch("portable_steward.publishers.download", side_effect=self.download):
            automatic = self.update([key])["items"][0]
        with patch("portable_steward.publishers.download", side_effect=OSError("Publisher needs interaction")):
            waiting = self.update([key])
        imported = self.update([key], manual_files={key: str(needy)}, prior_items=waiting["items"])["items"][0]
        self.assertEqual(automatic["issue"]["kind"], "dependency")
        self.assertEqual((imported["issue"]["kind"], imported["message"]), ("dependency", automatic["message"]))
        self.assertEqual(imported["state"], "manual_required")  # No verified copy was kept; import it again later.
        self.assertEqual(self.library.read()["packages"][key]["version"], "1.0")


class MixedOutcomeFixtureTests(UpdateFixture):
    """AW-03 mixed-outcome fixture: one retained result holds all four outcomes.

    A single update() call cannot leave an apply-time blocker and interrupted work together:
    the install loop returns at its first apply failure. (Since Hotfix 2, a preparation failure
    no longer stops independent prepared releases; see PreparationFailureBatchTests.) The
    fixture therefore uses two real calls. The second retries a chosen subset of the first
    result and carries the first call's receipt and blocker forward unchanged.
    """

    def candidates(self, *names):
        return [self.candidate(name)[0] for name in names]

    def assert_exact_release(self, item):
        for field in ("from_version", "to_version", "source", "release_id", "release_url", "release_file",
                      "before_identity", "candidate_identity", "state", "next_action"):
            self.assertIn(field, item, f"{item['name']} lacks {field}")
        self.assertEqual((item["from_version"], item["to_version"]), ("1.0", "2.0"))

    def test_mixed_result_separates_commits_blockers_interruptions_and_untouched(self):
        alpha, bravo, charlie, delta, echo = self.candidates("Alpha", "Bravo", "Charlie", "Delta", "Echo")
        bravo_asset = self.desktop.cache()["items"][bravo]["candidate"]["id"]
        real_change = self.library.change

        def blocked(preview, key):
            if key == bravo:
                raise StewardError("Dependency changed")
            return real_change(preview, key)

        def download(asset, destination, progress):
            data = self.archives[asset["id"]].read_bytes()
            destination.write_bytes(data)
            # Bravo's publisher reports no total size. It must stay unknown.
            progress("downloading", message="Downloading", bytes_done=len(data),
                     bytes_total=None if asset["id"] == bravo_asset else len(data))

        with patch("portable_steward.publishers.download", side_effect=download), \
             patch.object(self.library, "change", side_effect=blocked):
            first = self.update([alpha, bravo, charlie, delta, echo], job_id="job-1")
        self.assertEqual([item["state"] for item in first["items"]],
                         ["installed", "blocked", "untouched", "untouched", "untouched"])
        alpha_receipt = first["items"][0]["receipt"]
        alpha_hash = self.library.read()["packages"][alpha]["archive_sha256"]

        subset = desktop_updates.retry_selection(self.desktop, self.desktop.job, [charlie, delta, echo])
        self.assertEqual(subset, {**subset, "keys": [charlie, delta, echo], "completed": []})
        commits = []

        def power_loss(point):
            if point == "before_commit":
                commits.append(point)
                if len(commits) == 2:
                    raise OSError("Power lost before commit")

        with patch("portable_steward.publishers.download", side_effect=download), \
             patch.object(self.library, "checkpoint", side_effect=power_loss):
            second = self.update(subset["keys"], job_id="job-2", prior_items=first["items"],
                                 prior_job_id="job-1", already_committed=subset["completed"])
        items = {item["id"]: item for item in second["items"]}
        self.assertEqual([items[key]["state"] for key in (alpha, bravo, charlie, delta, echo)],
                         ["installed", "blocked", "installed", "interrupted", "untouched"])
        # The batch message stays per batch and honest; the summary keeps the earlier commit visible.
        self.assertTrue(second["message"].startswith("Updated 1 of 3 addons. Delta (2.0): Power lost"))
        self.assertNotIn("all", second["message"].casefold().split())
        outcome = second["outcome"]
        self.assertEqual(outcome["total"], 5)
        self.assertEqual(outcome["counts"], {"installed": 2, "blocked": 1, "untouched": 1,
                                             "interrupted": 1, "manual_required": 0})
        self.assertEqual([(row["id"], row["receipt"]) for row in outcome["completed"]],
                         [(alpha, alpha_receipt), (charlie, items[charlie]["receipt"])])
        self.assertEqual([(row["id"], row["state"], row["next_action"]) for row in outcome["unfinished"]],
                         [(bravo, "blocked", "review_details"), (delta, "interrupted", "recover"),
                          (echo, "untouched", "retry")])

        for item in items.values():
            self.assert_exact_release(item)
            self.assertEqual(item["archive_bytes"], self.archives[item["release_id"]].stat().st_size)
        for key in (alpha, charlie):
            self.assertEqual(items[key]["next_action"], "none")
            self.assertIsInstance(items[key]["elapsed_seconds"], int)
            self.assertIsNotNone(desktop_updates.load_receipt(self.desktop, items[key]["receipt"]))
        self.assertEqual(items[alpha]["bytes_total"], items[alpha]["archive_bytes"])
        # Unknown sizes stay unknown: Bravo's publisher gave no total, and Charlie reused its
        # saved preparation without downloading in this batch. Only the reviewed ZIP is measured.
        self.assertIsNone(items[bravo]["bytes_total"])
        self.assertEqual(items[bravo]["bytes_done"], items[bravo]["archive_bytes"])
        self.assertEqual((items[charlie]["bytes_done"], items[charlie]["bytes_total"]), (None, None))
        self.assertEqual(items[bravo]["issue"]["action"], "review_details")
        self.assertEqual(items[delta]["issue"]["kind"], "recovery_required")
        self.assertIsInstance(items[delta]["elapsed_seconds"], int)
        self.assertNotIn("receipt", items[delta])
        self.assertNotIn("receipt", items[echo])

        # Before recovery nothing is retryable; completed receipts are still listed.
        view = self.desktop.last_update()
        self.assertEqual(view["retry"]["blocked_by"], "recovery_required")
        self.assertEqual((view["retry"]["completed"], view["retry"]["retryable"]), ([alpha, charlie], []))
        # AW-07: while recovery is pending it is every unfinished release's first prerequisite;
        # each release's own recorded cause stays listed after it.
        self.assertEqual((view["outcome"]["counts"], view["outcome"]["completed"]), (outcome["counts"], outcome["completed"]))
        self.assertEqual([(row["id"], row["next_action"]) for row in view["outcome"]["unfinished"]],
                         [(bravo, "recover"), (delta, "recover"), (echo, "recover")])
        causes = {item["id"]: [cause["kind"] for cause in item["causes"]] for item in view["items"]}
        self.assertEqual((causes[bravo], causes[delta], causes[echo]),
                         (["recovery_required", "unknown"], ["recovery_required"], ["recovery_required"]))
        self.assertEqual(view["prerequisites"][0]["kind"], "recovery_required")
        with self.assertRaisesRegex(StewardError, "Recover the interrupted change"):
            desktop_updates.retry_selection(self.desktop, view)

        Workflow(self.library).recover()
        packages = self.library.read()["packages"]
        self.assertEqual([packages[key]["version"] for key in (alpha, bravo, charlie, delta, echo)],
                         ["2.0", "1.0", "2.0", "1.0", "1.0"])
        self.assertEqual(packages[alpha]["archive_sha256"], alpha_hash)
        self.assertEqual(packages[charlie]["archive_sha256"], items[charlie]["archive_sha256"])
        view = self.desktop.last_update()
        self.assertEqual(view["retry"], {"completed": [alpha, charlie], "verified": {},
                                         "retryable": [bravo, delta, echo], "needs_review": [], "resolve_first": [],
                                         "blocked_by": None})
        actions = {item["id"]: item["next_action"] for item in view["items"]}
        self.assertEqual(actions, {alpha: "none", bravo: "review_details", charlie: "none",
                                   delta: "retry", echo: "retry"})

        # A changed candidate needs a refreshed review; it is never silently substituted.
        cache = self.desktop.cache()
        cache["items"][echo]["candidate"]["id"] = 99
        write_json(self.desktop.cache_file(), cache)
        view = self.desktop.last_update()
        self.assertEqual((view["retry"]["retryable"], view["retry"]["needs_review"]), ([bravo, delta], [echo]))
        self.assertEqual(next(item for item in view["items"] if item["id"] == echo)["next_action"], "refresh_updates")
        with self.assertRaisesRegex(StewardError, "Echo changed") as raised:
            desktop_updates.retry_selection(self.desktop, view)
        self.assertEqual(raised.exception.issue_kind, "stale_selection")
        retry = desktop_updates.retry_selection(self.desktop, view, view["retry"]["retryable"])
        self.assertEqual((retry["keys"], retry["completed"]), ([bravo, delta], []))
        self.assertEqual([row["receipt"] for row in view["outcome"]["completed"]],
                         [alpha_receipt, items[charlie]["receipt"]])

    def test_restart_after_commit_is_completed_even_when_retrying_a_subset(self):
        first, second, third = self.candidates("First", "Second", "Third")

        def checkpoint(point):
            if point == "committed":
                raise KeyboardInterrupt()

        with patch("portable_steward.publishers.download", side_effect=self.download), \
             patch.object(self.library, "checkpoint", side_effect=checkpoint):
            with self.assertRaises(KeyboardInterrupt):
                self.update([first, second, third])
        restarted = Desktop(self.desktop.home)
        restarted.library = self.library
        job = restarted.last_update()
        self.assertEqual([item["state"] for item in job["items"]], ["interrupted", "untouched", "untouched"])
        token = self.library.read()["last_recovery"]
        self.assertEqual(job["retry"]["verified"], {first: token})
        self.assertEqual((job["retry"]["completed"], job["retry"]["retryable"]), ([first], [second, third]))
        self.assertEqual([item["next_action"] for item in job["items"]], ["none", "retry", "retry"])
        self.assertEqual(job["outcome"]["counts"]["installed"], 1)
        self.assertEqual(job["outcome"]["completed"],
                         [{"id": first, "name": "First", "from_version": "1.0", "to_version": "2.0",
                           "receipt": token, "verified_after_interruption": True}])

        retry = desktop_updates.retry_selection(restarted, job, [third])
        self.assertEqual((retry["keys"], retry["completed"]), ([third], [first]))
        with patch("portable_steward.publishers.download", side_effect=self.download):
            result = self.update(retry["keys"], job_id="retry", desktop=restarted, prior_items=job["items"],
                                 prior_job_id=job["id"], already_committed=retry["completed"])
        states = {item["id"]: (item["state"], item.get("receipt")) for item in result["items"]}
        self.assertEqual(states[first], ("installed", token))
        self.assertEqual(states[second], ("untouched", None))
        self.assertEqual(states[third][0], "installed")
        self.assertEqual([row["id"] for row in result["outcome"]["completed"]], [first, third])
        self.assertEqual([row["id"] for row in result["outcome"]["unfinished"]], [second])

        # The subset batch succeeded, but Second is still unfinished, so the result is not complete.
        self.assertNotIn("failed", result)
        self.assertTrue(result["message"].endswith("1 other selected release still needs attention."))
        self.assertEqual(restarted.job["state"], "failed")
        third_receipt = states[third][1]
        packages = self.library.read()["packages"]
        hashes = {key: packages[key]["archive_sha256"] for key in (first, third)}
        second_release = next(item for item in job["items"] if item["id"] == second)

        # A further retry from this result offers only the same exact Second release.
        view = restarted.last_update()
        self.assertEqual(view["retry"], {"completed": [first, third], "verified": {},
                                         "retryable": [second], "needs_review": [], "resolve_first": [],
                                         "blocked_by": None})
        self.assertEqual({item["id"]: item["next_action"] for item in view["items"]},
                         {first: "none", second: "retry", third: "none"})
        self.assertEqual([row["id"] for row in view["outcome"]["unfinished"]], [second])
        retry = desktop_updates.retry_selection(restarted, view)
        self.assertEqual((retry["keys"], retry["completed"]), ([second], []))
        with self.assertRaisesRegex(StewardError, "only unfinished"):
            desktop_updates.retry_selection(restarted, view, [first])
        remaining = next(item for item in view["items"] if item["id"] == second)
        for field in ("from_version", "to_version", "release_id", "release_file",
                      "before_identity", "candidate_identity"):
            self.assertEqual(remaining[field], second_release[field])

        # A result already saved as `complete` with unfinished items stays retry-eligible.
        legacy = {**view, "state": "complete"}
        self.assertEqual(desktop_updates.retry_eligibility(restarted, legacy)["retryable"], [second])
        self.assertEqual(desktop_updates.retry_selection(restarted, legacy)["keys"], [second])

        # A changed Second candidate still needs a refreshed review, never a substitute.
        cache = restarted.cache()
        original = deepcopy(cache["items"][second]["candidate"])
        cache["items"][second]["candidate"]["id"] = 99
        write_json(restarted.cache_file(), cache)
        changed = restarted.last_update()
        self.assertEqual((changed["retry"]["retryable"], changed["retry"]["needs_review"]), ([], [second]))
        self.assertIsNone(changed["retry"]["blocked_by"])
        self.assertEqual(next(item for item in changed["items"] if item["id"] == second)["next_action"],
                         "refresh_updates")
        with self.assertRaisesRegex(StewardError, "Second changed") as raised:
            desktop_updates.retry_selection(restarted, changed)
        self.assertEqual(raised.exception.issue_kind, "stale_selection")
        cache["items"][second]["candidate"] = original
        write_json(restarted.cache_file(), cache)

        # Retrying Second installs it alone and leaves First and Third receipts and hashes intact.
        view = restarted.last_update()
        retry = desktop_updates.retry_selection(restarted, view)
        with patch("portable_steward.publishers.download", side_effect=self.download):
            final = self.update(retry["keys"], job_id="retry-2", desktop=restarted, prior_items=view["items"],
                                prior_job_id=view["id"], already_committed=retry["completed"])
        states = {item["id"]: (item["state"], item.get("receipt")) for item in final["items"]}
        self.assertEqual(states[first], ("installed", token))
        self.assertEqual(states[third], ("installed", third_receipt))
        self.assertEqual(states[second][0], "installed")
        self.assertNotIn(states[second][1], (token, third_receipt))
        packages = self.library.read()["packages"]
        self.assertEqual({key: packages[key]["archive_sha256"] for key in (first, third)}, hashes)
        self.assertEqual(final["installed"], 1)
        self.assertEqual(restarted.job["state"], "complete")
        done = restarted.last_update()
        self.assertEqual(done["retry"]["blocked_by"], "not_unfinished")
        with self.assertRaisesRegex(StewardError, "unfinished update"):
            desktop_updates.retry_selection(restarted, done)


class PreparationFailureBatchTests(UpdateFixture):
    """Hotfix 2: a release that fails preparation no longer holds back independent releases.

    Each prepared release commits on its own with its real receipt. A release that requires an
    addon this batch could not finish is withheld before any write. Play never starts unless
    every selected release in the call installed.
    """

    def downloads(self, *failing):
        """Publisher download that serves the wrong bytes for the failing assets."""
        cache = self.desktop.cache()["items"]
        broken = {cache[key]["candidate"]["id"] for key in failing}

        def download(asset, destination, progress):
            if asset["id"] in broken:
                destination.write_bytes(b"not the publisher ZIP")
                return
            return self.download(asset, destination, progress)
        return download

    def changes(self):
        """Spy on the shared writer: the package ids it was asked to commit, in order."""
        calls, real = [], self.library.change

        def change(preview=None, package_id=None):
            calls.append(package_id)
            return real(preview, package_id)
        return calls, patch.object(self.library, "change", side_effect=change)

    def test_blocked_preparation_leaves_independent_releases_installed_and_skips_play(self):
        alpha, _ = self.candidate("Alpha")
        bravo, _ = self.candidate("Bravo")
        # A built-in Blizzard_* dependency never counts as an unfinished sibling.
        charlie, _ = self.candidate("Charlie", requires="Blizzard_MacroUI")
        launch = MagicMock(return_value={"message": "Launch requested"})
        calls, spy = self.changes()
        with patch("portable_steward.publishers.download", side_effect=self.downloads(bravo)), spy:
            result = self.update([alpha, bravo, charlie], play=True, brief=True, launch_game=launch)

        launch.assert_not_called()
        self.assertNotIn("launch", result)
        self.assertFalse(result.get("brief_pending"))
        self.assertTrue(result["failed"])
        self.assertFalse(result["manual_required"])
        self.assertEqual(result["installed"], 2)
        self.assertEqual(calls, [alpha, charlie])
        items = {item["id"]: item for item in result["items"]}
        self.assertEqual([items[key]["state"] for key in (alpha, bravo, charlie)], ["installed", "blocked", "installed"])
        for key in (alpha, charlie):
            self.assertIsNotNone(desktop_updates.load_receipt(self.desktop, items[key]["receipt"]))
            self.assertEqual(items[key]["next_action"], "none")
        self.assertNotEqual(items[alpha]["receipt"], items[charlie]["receipt"])
        self.assertNotIn("receipt", items[bravo])
        self.assertEqual(items[bravo]["issue"]["kind"], "invalid_archive")
        self.assertEqual(result["issue"], items[bravo]["issue"])
        packages = self.library.read()["packages"]
        self.assertEqual([packages[key]["version"] for key in (alpha, bravo, charlie)], ["2.0", "1.0", "2.0"])

        self.assertTrue(result["message"].startswith("Updated 2 of 3 addons. Bravo (2.0): "))
        self.assertTrue(result["message"].endswith("1 selected release still needs attention."))
        self.assertNotIn("No addons from this batch were installed", result["message"])
        self.assertEqual(result["install_message"], result["message"])
        self.assertEqual(result["outcome"]["counts"], {"installed": 2, "blocked": 1, "untouched": 0,
                                                       "interrupted": 0, "manual_required": 0})
        self.assertEqual(self.desktop.job["state"], "failed")

        view = self.desktop.last_update()
        self.assertEqual(view["retry"], {"completed": [alpha, charlie], "verified": {}, "retryable": [bravo],
                                         "needs_review": [], "resolve_first": [], "blocked_by": None})
        self.assertEqual(view["continuation"]["install"]["state"], "failed")
        self.assertEqual(view["continuation"]["install"]["installed"], 2)
        self.assertEqual(view["continuation"]["launch"]["state"], "not_attempted")
        retry = desktop_updates.retry_selection(self.desktop, view)
        self.assertEqual((retry["keys"], retry["completed"]), ([bravo], []))
        with self.assertRaisesRegex(StewardError, "only unfinished"):
            desktop_updates.retry_selection(self.desktop, view, [alpha])

        # Retrying Bravo alone installs it and keeps the earlier receipts.
        with patch("portable_steward.publishers.download", side_effect=self.download):
            final = self.update(retry["keys"], job_id="retry", prior_items=view["items"], prior_job_id=view["id"],
                                already_committed=retry["completed"], play=True, launch_game=launch)
        states = {item["id"]: (item["state"], item.get("receipt")) for item in final["items"]}
        self.assertEqual(states[alpha], ("installed", items[alpha]["receipt"]))
        self.assertEqual(states[charlie], ("installed", items[charlie]["receipt"]))
        self.assertEqual(states[bravo][0], "installed")
        self.assertNotIn("failed", final)
        self.assertEqual(self.desktop.job["state"], "complete")
        launch.assert_called_once()

    def test_dependent_of_failed_sibling_is_withheld_and_unrelated_release_installs(self):
        itemrack, _ = self.candidate("ItemRack")
        options, _ = self.candidate("ItemRackOptions", requires="ItemRack, Blizzard_MacroUI")
        charlie, _ = self.candidate("Charlie")
        launch = MagicMock(return_value={"message": "Launch requested"})
        calls, spy = self.changes()
        with patch("portable_steward.publishers.download", side_effect=self.downloads(itemrack)), spy:
            result = self.update([options, itemrack, charlie], play=True, launch_game=launch)

        launch.assert_not_called()
        # ItemRackOptions was prepared, but it was never handed to the writer.
        self.assertEqual(calls, [charlie])
        self.assertTrue(result["failed"])
        self.assertEqual(result["installed"], 1)
        items = {item["id"]: item for item in result["items"]}
        self.assertEqual([items[key]["state"] for key in (options, itemrack, charlie)],
                         ["blocked", "blocked", "installed"])
        withheld = items[options]
        self.assertEqual(withheld["issue"]["kind"], "dependency")
        self.assertEqual(withheld["next_action"], "review_dependencies")
        self.assertIn("requires ItemRack", withheld["message"])
        self.assertNotIn("receipt", withheld)
        self.assertNotIn(withheld["state"], ("installed", "interrupted", "installing"))
        self.assertIsNotNone(desktop_updates.load_receipt(self.desktop, items[charlie]["receipt"]))
        # The provider's own failure leads the message, not the withheld dependent.
        self.assertEqual(result["issue"], items[itemrack]["issue"])
        self.assertTrue(result["message"].startswith("Updated 1 of 3 addons. ItemRack (2.0): "))
        self.assertTrue(result["message"].endswith("2 selected releases still need attention."))
        packages = self.library.read()["packages"]
        self.assertEqual([packages[key]["version"] for key in (options, itemrack, charlie)], ["1.0", "1.0", "2.0"])

        view = self.desktop.last_update()
        self.assertEqual(view["retry"]["retryable"], [options, itemrack])
        self.assertEqual(view["retry"]["completed"], [charlie])
        retry = desktop_updates.retry_selection(self.desktop, view)
        self.assertEqual(retry["keys"], [options, itemrack])

        # On retry both prepare; the provider commits before its dependent.
        calls, spy = self.changes()
        with patch("portable_steward.publishers.download", side_effect=self.download), spy:
            final = self.update(retry["keys"], job_id="retry", prior_items=view["items"], prior_job_id=view["id"],
                                already_committed=retry["completed"])
        self.assertEqual(calls, [itemrack, options])
        self.assertEqual({item["id"]: item["state"] for item in final["items"]},
                         {options: "installed", itemrack: "installed", charlie: "installed"})
        self.assertEqual(self.desktop.job["state"], "complete")

    def test_every_release_failing_preparation_installs_nothing(self):
        alpha, _ = self.candidate("Alpha")
        dependent, _ = self.candidate("Dependent", requires="Alpha")
        launch = MagicMock()
        calls, spy = self.changes()
        with patch("portable_steward.publishers.download", side_effect=self.downloads(alpha)), spy:
            result = self.update([alpha, dependent], play=True, launch_game=launch)
        launch.assert_not_called()
        self.assertEqual(calls, [])
        self.assertEqual((result["installed"], result["failed"]), (0, True))
        self.assertTrue(result["message"].startswith("Alpha (2.0): "))
        self.assertTrue(result["message"].endswith("No addons from this batch were installed."))
        self.assertEqual([item["state"] for item in result["items"]], ["blocked", "blocked"])
        self.assertEqual(desktop_updates.retry_selection(self.desktop, self.desktop.job)["keys"], [alpha, dependent])

    def test_game_opening_mid_batch_stops_later_writes_and_keeps_receipts(self):
        alpha, _ = self.candidate("Alpha")
        bravo, _ = self.candidate("Bravo")
        launch = MagicMock()
        calls, writing, refused = [], [], []
        real = self.library.change

        def change(preview=None, package_id=None):
            calls.append(package_id)
            writing.append(package_id)
            try:
                return real(preview, package_id)
            finally:
                writing.pop()

        def closed():
            # WoW opens after Alpha committed, before the engine starts Bravo's write.
            if calls and not writing:
                refused.append(True)
                raise StewardError("Exit WoW and other addon managers first. Open: wow.exe", issue_kind="game_open")

        self.closed.side_effect = closed
        with patch("portable_steward.publishers.download", side_effect=self.download), \
             patch.object(self.library, "change", side_effect=change):
            result = self.update([alpha, bravo], play=True, launch_game=launch)
        launch.assert_not_called()
        self.assertEqual(calls, [alpha])
        self.assertEqual(refused, [True])
        self.assertEqual((result["installed"], result["failed"]), (1, True))
        items = {item["id"]: item for item in result["items"]}
        self.assertEqual((items[alpha]["state"], items[bravo]["state"]), ("installed", "untouched"))
        self.assertIsNotNone(desktop_updates.load_receipt(self.desktop, items[alpha]["receipt"]))
        self.assertEqual(items[bravo]["next_action"], "close_game")
        self.assertEqual(result["issue"]["kind"], "game_open")
        self.assertTrue(result["message"].startswith("Updated 1 of 2 addons. Exit WoW"))
        self.assertEqual(self.library.read()["packages"][bravo]["version"], "1.0")
        self.closed.side_effect = None
        retry = desktop_updates.retry_selection(self.desktop, self.desktop.job)
        self.assertEqual((retry["keys"], retry["completed"]), ([bravo], []))
