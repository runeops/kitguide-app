"""AW-01 cached review and publisher-check timestamps on disposable folders."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
import shutil
import sys
import tempfile
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from addon_files import StewardError, write_json
from addon_workflow import identity
from desktop_bridge import Desktop
from portable_steward import desktop_updates
from portable_steward.library import Game, Library


class CachedStartupTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.home = self.root / "manager"
        self.app = Desktop(self.home)
        self.game = Game(self.root / "game/_forever_", "1.60.1.70938")
        self.game.addons.mkdir(parents=True)
        self.library = self.app.library = Library(self.home, self.game)
        finder = patch.object(Game, "find", return_value=self.game)
        closed = patch.object(Game, "require_closed")
        finder.start()
        closed.start()
        self.addCleanup(finder.stop)
        self.addCleanup(closed.stop)
        self.source = "https://github.com/example/addon"
        archive = self.root / "Example.zip"
        with ZipFile(archive, "w") as output:
            output.writestr("Example/Example.toc", "## Interface: 16001\n## Version: 1.0\n")
        self.library.change(self.library.inspect(archive, name="Example", source=self.source, version="1.0"))
        self.key, = self.library.read()["packages"]
        self.installed = self.library.read()["packages"][self.key]
        self.candidate = {"id": 22, "version": "2.0", "name": "Example-2.0.zip", "size": 123,
                          "notes": "Publisher notes saved offline", "url": self.source + "/releases/download/2.0/Example-2.0.zip",
                          "changelog_url": self.source + "/releases/tag/2.0", "beta": False}
        write_json(self.app.config_path, {"game": str(self.game.root)})
        self.observed = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
        self.save_cache(self.observed)

    def save_cache(self, checked_at):
        write_json(self.app.cache_file(), {"checked_at": checked_at, "items": {
            self.key: {"state": "Available", "candidate": self.candidate, "installed": identity(self.installed),
                       "last_seen_at": checked_at}}})

    def test_populated_offline_snapshot_precedes_any_publisher_request(self):
        with patch("desktop_bridge.browsers", return_value=[]), \
             patch("desktop_bridge.publishers.check_updates", side_effect=AssertionError("Publisher check ran")) as check, \
             patch("portable_steward.publishers.fetch", side_effect=AssertionError("Network request ran")) as fetch:
            reopened = Desktop(self.home)
            snapshot = reopened.request("snapshot", {})
        check.assert_not_called()
        fetch.assert_not_called()
        self.assertEqual(snapshot["packages"][0]["version"], "1.0")
        self.assertEqual(snapshot["packages"][0]["candidate"]["notes"], "Publisher notes saved offline")
        self.assertEqual(snapshot["packages"][0]["status"], "Last seen")
        self.assertEqual(snapshot["packages"][0]["last_seen_at"], self.observed)
        self.assertEqual(snapshot["checked_at"], self.observed)
        self.assertFalse(snapshot["checked_at_confirmed"])
        self.assertIsNone(snapshot["last_attempt_at"])
        self.assertEqual(self.library.read()["packages"][self.key], self.installed)

    def test_no_publisher_cache_still_shows_installed_record_without_network(self):
        self.app.cache_file().unlink()
        with patch("desktop_bridge.browsers", return_value=[]), \
             patch("desktop_bridge.publishers.check_updates", side_effect=AssertionError("Publisher check ran")) as check, \
             patch("portable_steward.publishers.fetch", side_effect=AssertionError("Network request ran")) as fetch:
            snapshot = self.app.request("snapshot", {})
        check.assert_not_called()
        fetch.assert_not_called()
        self.assertEqual(snapshot["installation_state"], "connected")
        self.assertEqual(snapshot["cache_state"], "missing")
        self.assertIsNone(snapshot["checked_at"])
        self.assertEqual(snapshot["packages"][0]["version"], "1.0")
        self.assertEqual(snapshot["packages"][0]["status"], "Not checked")
        self.assertIsNone(snapshot["packages"][0]["candidate"])
        self.assertEqual(snapshot["presence_mismatch_count"], 0)

    def test_disconnected_snapshot_keeps_saved_record_and_refuses_live_actions(self):
        saved_library = self.library.file.read_bytes()
        saved_cache = self.app.cache_file().read_bytes()
        saved_toc = (self.game.addons / "Example/Example.toc").read_bytes()
        with patch.object(Game, "find", side_effect=StewardError("WoW executable is missing")), \
             patch("desktop_bridge.browsers", return_value=[]), \
             patch.object(Library, "folders", side_effect=AssertionError("Live AddOns were inspected")), \
             patch("desktop_bridge.is_link", side_effect=AssertionError("Live folder was inspected")), \
             patch("desktop_bridge.publishers.check_updates", side_effect=AssertionError("Publisher check ran")):
            reopened = Desktop(self.home)
            snapshot = reopened.request("snapshot", {})
            self.assertEqual(snapshot["installation_state"], "unavailable")
            self.assertEqual(snapshot["cache_state"], "saved")
            self.assertEqual(snapshot["game"], {"path": str(self.game.root), "build": None})
            self.assertEqual(snapshot["packages"][0]["version"], "1.0")
            self.assertEqual(snapshot["packages"][0]["candidate"]["notes"], "Publisher notes saved offline")
            self.assertIsNone(snapshot["packages"][0]["presence_mismatches"])
            self.assertIsNone(snapshot["presence_mismatch_count"])
            self.assertEqual(snapshot["external"], [])
            for action, payload in (("check", {}), ("update", {"keys": [], "fingerprint": snapshot["fingerprint"]}),
                                    ("start_job", {"action": "check"}), ("start_job", {"action": "update"}),
                                    ("discover_existing", {}), ("recovery_status", {})):
                with self.subTest(action=action, payload=payload), \
                     self.assertRaisesRegex(StewardError, "WoW installation unavailable"):
                    reopened.request(action, payload)
            with self.assertRaisesRegex(StewardError, "WoW installation unavailable"):
                reopened.update([], snapshot["fingerprint"])
        self.assertFalse(reopened.job_path.exists())
        self.assertEqual(self.library.file.read_bytes(), saved_library)
        self.assertEqual(self.app.cache_file().read_bytes(), saved_cache)
        self.assertEqual((self.game.addons / "Example/Example.toc").read_bytes(), saved_toc)

    def test_connected_presence_mismatch_reports_missing_file_or_link_without_integrity_claim(self):
        with patch("desktop_bridge.browsers", return_value=[]):
            normal = self.app.snapshot()
        self.assertEqual(normal["installation_state"], "connected")
        self.assertEqual(normal["presence_mismatch_count"], 0)
        self.assertEqual(normal["packages"][0]["presence_mismatches"], [])
        self.assertNotIn("files_verified", normal["packages"][0])
        self.assertNotIn("integrity", normal["packages"][0])

        folder = self.game.addons / "Example"
        shutil.rmtree(folder)
        with patch("desktop_bridge.browsers", return_value=[]):
            missing = self.app.snapshot()
        self.assertEqual(missing["presence_mismatch_count"], 1)
        self.assertEqual(missing["packages"][0]["presence_mismatches"],
                         [{"folder": "Example", "state": "missing"}])
        self.assertEqual(missing["packages"][0]["candidate"]["notes"], "Publisher notes saved offline")

        folder.write_text("not a folder", encoding="utf-8")
        with patch("desktop_bridge.browsers", return_value=[]):
            not_directory = self.app.snapshot()
        self.assertEqual(not_directory["packages"][0]["presence_mismatches"],
                         [{"folder": "Example", "state": "not_directory"}])

        folder.unlink()
        folder.mkdir()
        with patch("desktop_bridge.browsers", return_value=[]), \
             patch("desktop_bridge.is_link", side_effect=lambda path: path == folder):
            linked = self.app.snapshot()
        self.assertEqual(linked["packages"][0]["presence_mismatches"],
                         [{"folder": "Example", "state": "linked"}])

    def test_later_snapshot_reuses_toc_header_metadata_but_not_presence_or_integrity(self):
        other = self.game.addons / "Other"
        other.mkdir()
        (other / "Other.toc").write_text("## Interface: 16001\n## Title: Other\n## Version: 3.0\n", encoding="utf-8")
        real_open = Path.open
        reads = []

        def counting(path, *args, **kwargs):
            if path.suffix == ".toc":
                reads.append(path.name)
            return real_open(path, *args, **kwargs)

        import portable_steward.library as library_module
        real_open_toc = library_module.open_toc

        def counting_toc(toc):
            reads.append(toc.name)
            return real_open_toc(toc)

        with patch("desktop_bridge.browsers", return_value=[]), patch.object(Path, "open", counting), \
             patch.object(library_module, "open_toc", counting_toc), \
             patch.object(Library, "folders", autospec=True, side_effect=Library.folders) as folders:
            first = self.app.snapshot()
            second = self.app.snapshot()
        # One AddOns enumeration per snapshot; each TOC header is read once across both.
        self.assertEqual(folders.call_count, 2)
        self.assertEqual(sorted(reads), ["Example.toc", "Other.toc"])
        self.assertEqual(second["packages"], first["packages"])
        self.assertEqual(second["external"], [{"folder": "Other", "name": "Other", "version": "3.0"}])

        toc = self.game.addons / "Example/Example.toc"
        toc.write_text("## Interface: 16001\n## Title: Renamed Example\n## Version: 1.0\n", encoding="utf-8")
        with patch("desktop_bridge.browsers", return_value=[]):
            changed = self.app.snapshot()
        self.assertEqual(changed["packages"][0]["modules"][0]["name"], "Renamed Example")

        shutil.rmtree(toc.parent)
        with patch("desktop_bridge.browsers", return_value=[]):
            missing = self.app.snapshot()
        row = missing["packages"][0]
        self.assertEqual(row["presence_mismatches"], [{"folder": "Example", "state": "missing"}])
        self.assertEqual(row["modules"][0]["name"], "Example")
        self.assertNotIn("files_verified", row)
        self.assertNotIn("integrity", row)

    def test_disconnected_snapshot_reads_no_toc_headers(self):
        with patch("desktop_bridge.browsers", return_value=[]):
            self.app.snapshot()
        with patch.object(Game, "find", side_effect=StewardError("WoW executable is missing")), \
             patch("desktop_bridge.browsers", return_value=[]), \
             patch.object(Library, "toc_fields", side_effect=AssertionError("TOC header was read")):
            snapshot = Desktop(self.home).request("snapshot", {})
        self.assertEqual(snapshot["installation_state"], "unavailable")
        self.assertEqual(snapshot["packages"][0]["modules"], [])
        self.assertIsNone(snapshot["presence_mismatch_count"])

    def test_unavailable_check_preserves_install_and_success_time(self):
        attempt = datetime.now(timezone.utc).isoformat()
        workflow = SimpleNamespace(library=self.library, curseforge=SimpleNamespace(prime=Mock()), resolve=Mock())
        unavailable = {self.key: {"state": "Check unavailable", "candidate": None, "reason": "Publisher offline"}}
        with patch.object(self.app, "workflow", return_value=workflow), \
             patch("desktop_bridge.publishers.check_updates", return_value=unavailable), \
             patch("desktop_bridge.browsers", return_value=[]), \
             patch("desktop_bridge.now", return_value=attempt):
            snapshot = self.app.check()
        cache = self.app.cache()
        self.assertEqual(cache["checked_at"], self.observed)
        self.assertFalse(cache.get("checked_at_confirmed"))
        self.assertEqual(cache["last_attempt_at"], attempt)
        self.assertEqual(cache["items"][self.key]["state"], "Last seen")
        self.assertEqual(cache["items"][self.key]["last_seen_at"], self.observed)
        self.assertEqual(snapshot["packages"][0]["candidate"]["id"], 22)
        self.assertEqual(snapshot["packages"][0]["version"], "1.0")
        self.assertEqual(self.library.read()["packages"][self.key], self.installed)

        observed = (datetime.now(timezone.utc) + timedelta(seconds=1)).isoformat()
        available = {self.key: {"state": "Available", "candidate": self.candidate, "reason": "Publisher release available"}}
        with patch.object(self.app, "workflow", return_value=workflow), \
             patch("desktop_bridge.publishers.check_updates", return_value=available), \
             patch("desktop_bridge.browsers", return_value=[]), \
             patch("desktop_bridge.now", return_value=observed) as clock:
            refreshed = self.app.check()
        clock.assert_called_once()
        self.assertEqual(self.app.cache()["checked_at"], observed)
        self.assertTrue(self.app.cache()["checked_at_confirmed"])
        self.assertEqual(self.app.cache()["last_attempt_at"], observed)
        self.assertEqual(refreshed["packages"][0]["status"], "Available")

    def test_failed_check_still_records_attempt_without_replacing_observation(self):
        attempt = datetime.now(timezone.utc).isoformat()
        workflow = SimpleNamespace(library=self.library, curseforge=SimpleNamespace(prime=Mock()), resolve=Mock())
        with patch.object(self.app, "workflow", return_value=workflow), \
             patch("desktop_bridge.publishers.check_updates", side_effect=OSError("Publisher offline")), \
             patch("desktop_bridge.now", return_value=attempt) as clock:
            with self.assertRaisesRegex(OSError, "Publisher offline"):
                self.app.check()
        clock.assert_called_once()
        cache = self.app.cache()
        self.assertEqual(cache["checked_at"], self.observed)
        self.assertEqual(cache["last_attempt_at"], attempt)
        self.assertEqual(cache["items"][self.key]["candidate"], self.candidate)
        self.assertEqual(self.library.read()["packages"][self.key], self.installed)

    def test_manual_result_advances_complete_check_time(self):
        completed = datetime.now(timezone.utc).isoformat()
        workflow = SimpleNamespace(library=self.library, curseforge=SimpleNamespace(prime=Mock()), resolve=Mock())
        manual = {self.key: {"state": "Choose manually", "candidate": None,
                             "reason": "Select this publisher ZIP once."}}
        with patch.object(self.app, "workflow", return_value=workflow), \
             patch("desktop_bridge.publishers.check_updates", return_value=manual), \
             patch("desktop_bridge.browsers", return_value=[]), \
             patch("desktop_bridge.now", return_value=completed) as clock:
            self.app.check()
        clock.assert_called_once()
        self.assertEqual(self.app.cache()["checked_at"], completed)
        self.assertEqual(self.app.cache()["last_attempt_at"], completed)
        self.assertTrue(self.app.cache()["checked_at_confirmed"])

    def test_running_check_keeps_precheck_fingerprint_until_completion(self):
        with patch("desktop_bridge.browsers", return_value=[]):
            baseline = self.app.snapshot()["fingerprint"]
        entered, release = Event(), Event()
        workflow = SimpleNamespace(library=self.library, curseforge=SimpleNamespace(prime=Mock()), resolve=Mock())

        def blocked(_packages, resolver):
            entered.set()
            if not release.wait(5):
                raise RuntimeError("The publisher fixture timed out")
            return {self.key: {"state": "Available", "candidate": self.candidate,
                               "reason": "Publisher release available"}}

        with patch.object(self.app, "workflow", return_value=workflow), \
             patch("desktop_bridge.publishers.check_updates", side_effect=blocked), \
             patch("desktop_bridge.browsers", return_value=[]):
            try:
                self.app.request("start_job", {"action": "check"})
                self.assertTrue(entered.wait(5), "The background check did not start.")
                self.assertEqual(self.app.request("snapshot", {})["fingerprint"], baseline)
                self.assertEqual(desktop_updates.selection(self.app)[2], baseline)
            finally:
                release.set()
                self.app.join_workers()

    def test_mixed_source_check_keeps_full_success_time_and_dates_new_candidate(self):
        archive = self.root / "Second.zip"
        with ZipFile(archive, "w") as output:
            output.writestr("Second/Second.toc", "## Interface: 16001\n## Version: 1.0\n")
        self.library.change(self.library.inspect(archive, name="Second",
                                                 source="https://github.com/example/second", version="1.0"))
        second = next(key for key in self.library.read()["packages"] if key != self.key)
        attempt = datetime.now(timezone.utc).isoformat()
        results = {
            self.key: {"state": "Available", "candidate": self.candidate, "reason": "New release"},
            second: {"state": "Check unavailable", "candidate": None, "reason": "Publisher offline"},
        }
        workflow = SimpleNamespace(library=self.library, curseforge=SimpleNamespace(prime=Mock()), resolve=Mock())
        with patch.object(self.app, "workflow", return_value=workflow), \
             patch("desktop_bridge.publishers.check_updates", return_value=results), \
             patch("desktop_bridge.browsers", return_value=[]), \
             patch("desktop_bridge.now", return_value=attempt):
            snapshot = self.app.check()
        cache = self.app.cache()
        self.assertEqual(cache["checked_at"], self.observed)
        self.assertEqual(cache["last_attempt_at"], attempt)
        self.assertEqual(cache["items"][self.key]["last_seen_at"], attempt)
        self.assertEqual(next(row for row in snapshot["packages"] if row["id"] == self.key)["status"], "Available")
        self.assertEqual(self.library.read()["packages"][self.key], self.installed)


if __name__ == "__main__":
    unittest.main()
