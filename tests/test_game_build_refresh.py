"""game-build-refresh-v1: an idle desktop engine adopts a new WoW Forever build of the saved installation
(Option 6a stat stamp), while the in-operation same_installation() guards stay strict."""

from pathlib import Path
import sys
import tempfile
from threading import Event, Thread, current_thread
import unittest
from unittest.mock import patch
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from hashlib import sha256
import json

from addon_files import StewardError, canonical_path, read_json, write_json
from addon_workflow import Workflow, identity
from desktop_bridge import Desktop
from portable_steward.library import Game, Library

OLD, NEW, NEWER = "1.60.1.70938", "1.60.2.71001", "1.60.3.71002"


class GameBuildRefreshTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.home = self.root / "manager"
        self.wow = self.root / "Wörld of Warcraft"
        self.forever = self.wow / "_forever_"
        (self.forever / "Interface" / "AddOns").mkdir(parents=True)
        (self.forever / "Wow.exe").write_bytes(b"exe-1")
        (self.wow / ".build.info").write_text("info-1", encoding="utf-8")
        self.version, self.error, self.found_root = OLD, None, None
        self.find = patch.object(Game, "find", side_effect=self.fake_find).start()
        patch.object(Game, "require_closed").start()
        patch("desktop_bridge.browsers", return_value=[]).start()
        self.addCleanup(patch.stopall)

    def fake_find(self, location):
        if self.error or not isinstance(location, (str, Path)):
            raise StewardError(self.error or "Choose the World of Warcraft folder or its _forever_ folder.")
        if not (self.forever / "Wow.exe").is_file() or not (self.wow / ".build.info").is_file():
            raise StewardError("Choose the World of Warcraft folder or its _forever_ folder.")
        return Game(self.found_root or canonical_path(self.forever), self.version, str(self.forever))

    def open(self, game=None, **options):
        write_json(self.home / "desktop.json", {"game": str(self.forever) if game is None else game})
        return Desktop(self.home, **options)

    def stamp(self):
        exe, info = (self.forever / "Wow.exe").stat(), (self.wow / ".build.info").stat()
        return ((exe.st_mtime_ns, exe.st_size), (info.st_mtime_ns, info.st_size))

    def patch_client(self, version=NEW):
        """A WoW Forever patch: both files rewritten (a new size, so the stamp changes on any clock)."""
        self.version = version
        (self.forever / "Wow.exe").write_bytes(b"exe-" + version.encode())
        (self.wow / ".build.info").write_text("info-" + version, encoding="utf-8")

    def test_unchanged_stamp_never_calls_find_again(self):
        app = self.open()
        self.assertEqual((self.find.call_count, app.installation_state), (1, "connected"))
        app.request("snapshot", {})
        app.request("recovery_status", {})
        app.request("undo_history", {})
        self.assertEqual(app.request("snapshot", {})["game"]["build"], OLD)
        self.assertEqual(self.find.call_count, 1)

    def test_build_change_while_running_is_adopted_without_writes(self):
        app = self.open()
        library, saved = app.library, (self.home / "desktop.json").read_bytes()
        self.patch_client()
        snapshot = app.request("snapshot", {})
        self.assertEqual((snapshot["game"]["build"], snapshot["installation_state"]), (NEW, "connected"))
        self.assertEqual((snapshot["startup_error"], self.find.call_count), ("", 2))
        self.assertIs(app.library, library)
        self.assertEqual(app.library.game.version, NEW)
        self.assertEqual((self.home / "desktop.json").read_bytes(), saved)
        self.assertEqual(app._game_stamp, self.stamp())
        checked = app.request("check", {})  # the real Desktop.check; an empty collection asks no publisher
        self.assertEqual((checked["game"]["build"], checked["installation_state"]), (NEW, "connected"))
        # The guard inside install/update compares a fresh Game.find with library.game: it now agrees.
        self.assertTrue(Game.find(str(self.forever)).same_installation(app.library.game))

    def zip(self, version, interface):
        file = self.root / f"Example-{version}.zip"
        with ZipFile(file, "w") as archive:
            archive.writestr("Example/Example.toc", f"## Interface: {interface}\n## Title: Example\n## Version: {version}\n")
            archive.writestr("Example/main.lua", f"-- version {version}")
        return file

    def test_check_and_update_still_work_after_a_build_is_adopted(self):
        app, source = self.open(), "https://github.com/example/addon"
        app.library.change(app.library.inspect(self.zip("1.0", "16001"), name="Example", source=source, version="1.0"))
        key, = app.library.read()["packages"]
        self.patch_client()  # 1.60.2.71001: interface 16002, so a 16001 TOC would be refused now
        archive = self.zip("2.0", "16002")
        asset = {"id": 22, "version": "2.0", "name": archive.name, "size": archive.stat().st_size, "notes": "",
                 "url": source + "/releases/download/2.0/" + archive.name, "beta": False}
        with patch("desktop_bridge.publishers.check_updates",
                   side_effect=lambda rows, resolver=None: {k: {"state": "Available", "candidate": asset, "reason": ""} for k in rows}):
            checked = app.request("check", {})
        self.assertEqual((checked["game"]["build"], app.library.game.interface), (NEW, "16002"))
        self.assertEqual(read_json(app.cache_file())["items"][key]["state"], "Available")
        with patch("desktop_bridge.publishers.download", side_effect=lambda asset, path, progress: path.write_bytes(archive.read_bytes())):
            done = app.request("update", {"keys": [key], "fingerprint": app.snapshot()["fingerprint"]})
        self.assertEqual((done["install_message"], app.library.read()["packages"][key]["version"]),
                         ("Updated 1 addon. Your settings were kept.", "2.0"))
        toc = (self.forever / "Interface" / "AddOns" / "Example" / "Example.toc").read_text(encoding="utf-8")
        self.assertIn("## Interface: 16002", toc)

    def test_started_mid_patch_reconnects_when_the_patch_finishes(self):
        self.error = "The installed executable and Battle.net metadata must agree on an active WoW Forever build."
        app = self.open()
        self.assertEqual(app.installation_state, "unavailable")
        placeholder = app.library
        self.assertEqual(app.request("snapshot", {})["installation_state"], "unavailable")
        self.assertEqual(self.find.call_count, 2)  # unavailable: every refresh asks again
        with self.assertRaisesRegex(StewardError, "installation unavailable"):
            app.request("recovery_status", {})
        self.error = None
        self.patch_client()
        snapshot = app.request("snapshot", {})
        self.assertEqual((snapshot["installation_state"], snapshot["startup_error"]), ("connected", ""))
        self.assertEqual(snapshot["game"]["build"], NEW)
        self.assertIs(app.library, placeholder)
        self.assertEqual(app.config["game"], str(self.forever))

    def test_saved_wow_folder_placeholder_reconnects_to_its_forever_child(self):
        self.error = "The installed executable and Battle.net metadata must agree on an active WoW Forever build."
        app = self.open(game=str(self.wow))  # saved as the WoW folder: the placeholder's root is that folder
        placeholder = app.library
        self.assertEqual((app.installation_state, placeholder.game.root), ("unavailable", self.wow))
        self.error = None
        self.patch_client()
        snapshot = app.request("snapshot", {})
        self.assertEqual((snapshot["installation_state"], snapshot["startup_error"]), ("connected", ""))
        self.assertEqual((snapshot["game"]["build"], app.config["game"]), (NEW, str(self.wow)))
        self.assertIs(app.library, placeholder)
        self.assertEqual(app.library.game.root, canonical_path(self.forever))
        # After its read(), the placeholder uses the same collection file a normal startup would use.
        self.assertEqual(app.library.file, Library(self.home, Game.find(str(self.wow))).file)
        other = self.root / "Other" / "_forever_"  # a different folder is still refused for the placeholder
        other.mkdir(parents=True)
        self.found_root = canonical_path(other)
        app.library.game, app.installation_state = Game(self.wow, ""), "unavailable"
        self.assertEqual(app.request("snapshot", {})["installation_state"], "unavailable")
        self.assertEqual(app.library.game.root, self.wow)

    def test_no_library_at_startup_gets_one_and_wrong_types_never_raise(self):
        app = self.open(game=5)
        self.assertIsNone(app._game_stamp)
        self.assertEqual(app.request("snapshot", {})["installation_state"], "unavailable")
        self.assertIsNone(app.library)
        app.config["game"] = "relative/_forever_"
        self.assertIsNone(app._stamp())
        self.assertEqual(app.request("snapshot", {})["installation_state"], "connected")
        self.assertEqual(app.library.game.version, OLD)

    def test_missing_file_mid_patch_goes_unavailable_then_recovers(self):
        app = self.open()
        (self.forever / "Wow.exe").unlink()
        self.assertIsNone(app._stamp())
        snapshot = app.request("snapshot", {})
        self.assertEqual(snapshot["installation_state"], "unavailable")
        self.assertIn("Choose the World of Warcraft folder", snapshot["startup_error"])
        self.assertEqual((app.config["game"], app.library.game.version), (str(self.forever), OLD))
        self.assertIsNone(app._game_stamp)
        self.patch_client()
        snapshot = app.request("snapshot", {})
        self.assertEqual((snapshot["installation_state"], snapshot["game"]["build"]), ("connected", NEW))
        self.assertEqual(self.find.call_count, 3)

    def test_skipped_while_a_job_runs_or_waits(self):
        app = self.open()
        self.patch_client()
        release = Event()
        app._worker = Thread(target=release.wait)
        app._worker.start()
        try:
            app.request("recovery_status", {})
        finally:
            release.set()
            app._worker.join()
        app._worker = None
        app.job = {"id": "batch", "action": "update", "state": "waiting"}
        app.request("recovery_status", {})
        self.assertEqual((self.find.call_count, app.library.game.version), (1, OLD))
        app.job = None
        app.request("recovery_status", {})
        self.assertEqual((self.find.call_count, app.library.game.version), (2, NEW))

    def test_skipped_on_the_worker_thread_for_choose_game_and_exempt_reads(self):
        app = self.open()
        self.patch_client()
        def on_worker():
            app._worker = current_thread()
            app._refresh_game("snapshot")
        worker = Thread(target=on_worker)
        worker.start()
        worker.join()
        app._worker = None
        for action in ("job_status", "change_history", "storage_summary", "guild_sharing_status", "cancel_update"):
            app._refresh_game(action)
        self.assertEqual(self.find.call_count, 1)
        app.request("choose_game", {"path": str(self.wow)})
        self.assertEqual(self.find.call_count, 2)  # choose_game's own find only

    def test_skipped_on_the_dashboard_and_without_a_saved_game(self):
        dashboard = self.open(channel="dashboard")
        self.assertIsNone(dashboard._game_stamp)
        self.patch_client()
        dashboard.request("recovery_status", {})
        self.assertEqual(dashboard.library.game.version, OLD)
        (self.home / "desktop.json").unlink()
        empty = Desktop(self.home)
        empty.request("snapshot", {})
        self.assertEqual((empty.installation_state, empty.library, self.find.call_count), ("not_selected", None, 1))

    def test_a_different_found_root_is_not_adopted(self):
        app = self.open()
        other = self.root / "Other" / "_forever_"
        other.mkdir(parents=True)
        self.found_root = canonical_path(other)
        self.patch_client()
        snapshot = app.request("snapshot", {})
        self.assertEqual((snapshot["installation_state"], app.library.game.version), ("connected", OLD))
        self.assertEqual(app.library.game.root, canonical_path(self.forever))
        self.assertEqual(self.find.call_count, 2)

    def test_startup_and_choose_game_record_the_exact_files_stamp(self):
        self.assertEqual(self.open()._game_stamp, self.stamp())
        self.assertEqual(self.open(game=str(self.wow))._game_stamp, self.stamp())  # saved as the WoW folder
        (self.home / "desktop.json").unlink()
        app = Desktop(self.home)
        self.assertIsNone(app._game_stamp)
        app.choose_game(str(self.wow))
        self.assertEqual(app._game_stamp, self.stamp())

    def test_toc_compatibility_follows_the_new_interface(self):
        app = self.open()
        folder = self.forever / "Interface" / "AddOns" / "Example"
        folder.mkdir()
        (folder / "Example.toc").write_text("## Interface: 16002\n## Title: Example\n", encoding="utf-8")
        cache = app.library.toc_headers
        self.assertFalse(app.library.toc_fields(folder)[1])
        self.patch_client()
        app.request("snapshot", {})
        self.assertEqual(app.library.game.interface, "16002")
        self.assertIs(app.library.toc_headers, cache)
        self.assertTrue(app.library.toc_fields(folder)[1])

    def test_old_build_records_and_in_operation_guards_still_refuse(self):
        app = self.open()
        old_record = app.library.recovery_target()
        plan = {"action": "remove", "before": {}, "bytes": 0, "folders": [], **old_record}
        plan["id"] = identity(plan)
        workflow = Workflow(app.library)
        write_json(workflow.home / f"{plan['id']}.json", plan)
        self.assertEqual(workflow.load(plan["id"])["build"], OLD)
        token = "a" * 32
        receipt = {**old_record, "action": "remove", "before": {}, "after": {}, "packages_before": {}, "packages_after": {}}
        (self.home / "recovery" / token).mkdir(parents=True)
        raw = json.dumps(receipt).encode()
        (self.home / "recovery" / token / "receipt.json").write_bytes(raw)
        proof = {"id": token, "sha256": sha256(raw).hexdigest()}
        self.assertIsNotNone(app.library.completed_record(token, proof["sha256"]))
        self.patch_client()
        app.request("snapshot", {})
        with self.assertRaisesRegex(StewardError, "This plan changed. Review the action again."):
            workflow.load(plan["id"])
        with self.assertRaisesRegex(StewardError, "its receipt could not be verified"):
            app.library.validate_undo({"pending": [], "completed_history": [proof]}, token)
        self.assertFalse(app.library.recorded_target(old_record))
        self.assertTrue(app.library.recorded_target(app.library.recovery_target()))
        self.version = NEWER  # a patch lands mid-operation; the idle refresh never runs inside one
        with self.assertRaisesRegex(StewardError, "The game was updated"):
            app.library._place_change(None, None, None, None, None, "install", None, None, None)
        self.assertEqual(app.library.game.version, NEW)


if __name__ == "__main__":
    unittest.main()
