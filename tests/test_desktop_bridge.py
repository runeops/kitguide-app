"""Desktop contract tests against disposable files, never the live client."""
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
from threading import Event
import time
import unittest
from unittest.mock import patch
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from addon_files import StewardError, read_json, write_json
from addon_workflow import identity
from desktop_bridge import Desktop
from portable_steward import desktop_updates
from portable_steward.library import Game, Library, update_job_guard
from public_changelogs import CACHE_SECONDS, ELLESMERE, select


class DesktopTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.app = Desktop(self.root / "fresh-user")
        self.game = Game(self.root / "Games/_forever_", "1.60.1.70938")
        self.game.addons.mkdir(parents=True)
        self.library = self.app.library = Library(self.app.home, self.game)
        finder = patch.object(Game, "find", return_value=self.game)
        closed = patch.object(Game, "require_closed")
        finder.start(); self.closed = closed.start()
        self.addCleanup(finder.stop); self.addCleanup(closed.stop)
        self.source = "https://github.com/example/addon"

    def zip(self, version):
        file = self.root / f"Example-{version}.zip"
        with ZipFile(file, "w") as archive:
            archive.writestr("Example/Example.toc", f"## Interface: 16001\n## Title: Example\n## Version: {version}\n")
            archive.writestr("Example/main.lua", f"-- version {version}")
        return file

    def install_initial(self):
        preview = self.library.inspect(self.zip("1.0"), name="Example", source=self.source, version="1.0")
        self.library.change(preview)
        key, = self.library.read()["packages"]
        row = self.library.read()["packages"][key]
        return key, row

    def candidate(self, key, row):
        file = self.zip("2.0")
        asset = {"id": 22, "version": "2.0", "name": "Example-2.0.zip", "size": file.stat().st_size,
                 "notes": "Updated features", "url": self.source + "/releases/download/2.0/Example-2.0.zip", "beta": False}
        write_json(self.app.cache_file(), {"checked_at": "now", "items": {key: {"state": "Available", "candidate": asset, "installed": identity(row)}}})
        return file

    def test_snapshot_keeps_release_families_bundled_and_separate_packages_apart(self):
        # AW-10 Spoken fixture: one project, two independently managed packages, three folders.
        spoken = "https://github.com/example/spoken"

        def install(name, tag, folders, title):
            file = self.root / name
            with ZipFile(file, "w") as archive:
                for folder in folders:
                    archive.writestr(f"{folder}/{folder}.toc", f"## Interface: 16001\n## Title: {title[folder]}\n## Version: {tag}\n")
            asset = {"id": len(name), "version": tag, "name": name, "size": file.stat().st_size, "notes": "", "beta": False,
                     "url": f"{spoken}/releases/download/{tag}/{name}", "changelog_url": f"{spoken}/releases/tag/{tag}"}
            self.library.change(self.library.inspect(file, name=title[folders[0]], source=spoken, version=tag, asset=asset))

        titles = {"Spoken": "Spoken", "SpokenContributions": "Spoken Contributions", "SpokenAudioEnglish": "Spoken English Audio"}
        install("Spoken-v3.12.0.zip", "v3.12.0", ["Spoken", "SpokenContributions"], titles)
        install("SpokenAudioEnglish-1.2.0.zip", "english/v1.2.0", ["SpokenAudioEnglish"], titles)
        local = self.library.inspect(self.zip("1.0"), name="Example", source="Local ZIP", version="1.0")
        self.library.change(local)
        snapshot = self.app.snapshot()
        self.assertEqual(snapshot["counts"], {"projects": 1, "packages": 3, "folders": 4})
        rows = {row["name"]: row for row in snapshot["packages"]}
        core, audio = rows["Spoken"], rows["Spoken English Audio"]
        self.assertEqual(core["family"]["project"], audio["family"]["project"])
        self.assertEqual((core["family"]["family"], audio["family"]["family"]),
                         ("spoken-v{version}.zip", "spokenaudioenglish-{version}.zip"))
        self.assertEqual(core["family"]["release"]["tag"], "v3.12.0")
        self.assertEqual((core["family"]["primary_folder"], core["family"]["bundled_folders"]), ("Spoken", ["SpokenContributions"]))
        self.assertEqual([(m["folder"], m["bundled"]) for m in core["modules"]], [("Spoken", False), ("SpokenContributions", True)])
        self.assertEqual(core["family"]["separately_managed"], [{"id": audio["id"], "name": "Spoken English Audio"}])
        self.assertEqual(audio["family"]["separately_managed"], [{"id": core["id"], "name": "Spoken"}])
        self.assertEqual([m["folder"] for m in audio["modules"]], ["SpokenAudioEnglish"])
        self.assertEqual(audio["family"]["bundled_folders"], [])
        # A local ZIP has no provider project and no siblings.
        self.assertEqual((rows["Example"]["family"]["project"], rows["Example"]["family"]["separately_managed"]), (None, []))

    def test_desktop_zip_import_of_another_family_is_not_a_core_update(self):
        # AW-10: Import ZIP sends no asset; a shared project URL must not make English audio core's update.
        spoken = "https://github.com/example/spoken"

        def archive(name, folders, tag):
            file = self.root / name
            with ZipFile(file, "w") as z:
                for folder in folders:
                    z.writestr(f"{folder}/{folder}.toc", f"## Interface: 16001\n## Title: {folder}\n## Version: {tag}\n")
                    z.writestr(f"{folder}/code.lua", f"-- {tag}")
            return file

        core_zip = archive("Spoken-v3.12.0.zip", ["Spoken", "SpokenContributions"], "v3.12.0")
        asset = {"id": 1, "version": "v3.12.0", "name": core_zip.name, "size": core_zip.stat().st_size, "notes": "", "beta": False,
                 "url": f"{spoken}/releases/download/v3.12.0/{core_zip.name}"}
        self.library.change(self.library.inspect(core_zip, name="Spoken", source=spoken, version="v3.12.0", asset=asset))
        key, = self.library.read()["packages"]
        records = self.library.read()["packages"]
        tree = lambda: {p.relative_to(self.game.addons): p.read_bytes() for p in self.game.addons.rglob("*") if p.is_file()}
        files = tree()
        mixed = archive("SpokenAudioEnglish-1.3.0.zip", ["SpokenAudioEnglish", "Spoken"], "english/v1.3.0")
        with self.assertRaisesRegex(StewardError, "different package") as raised:
            self.app.request("import_zip", {"url": spoken, "path": str(mixed), "package_id": key})
        self.assertEqual(raised.exception.issue_kind, "ambiguous_identity")
        with self.assertRaisesRegex(StewardError, "owned by Spoken") as raised:
            self.app.request("import_zip", {"url": spoken, "path": str(mixed)})
        self.assertEqual(raised.exception.issue_kind, "ownership")
        self.assertEqual(self.library.read()["packages"], records)
        self.assertEqual(tree(), files)
        self.assertFalse((self.game.addons / "SpokenAudioEnglish").exists())
        # A manual ZIP of core's own family still updates core, keeping its bundled folder.
        update = archive("Spoken-Forever-v4.zip", ["Spoken", "SpokenContributions"], "v4")
        reviewed = self.app.request("import_zip", {"url": spoken, "path": str(update)})
        self.assertEqual(reviewed["folders"], ["Spoken", "SpokenContributions"])
        self.app.request("apply", {"plan_id": reviewed["id"]})
        packages = self.library.read()["packages"]
        self.assertEqual((list(packages), sorted(packages[key]["folders"])), ([key], ["Spoken", "SpokenContributions"]))
        self.assertEqual((self.game.addons / "SpokenContributions/code.lua").read_text(), "-- v4")

    def test_desktop_generic_zip_refresh_of_a_chosen_package_keeps_its_family(self):
        # AW-10: Import ZIP of `download.zip` for an explicitly chosen package, then apply, keeps its family.
        spoken = "https://github.com/example/spoken"

        def archive(name, folders, tag):
            file = self.root / name
            with ZipFile(file, "w") as z:
                for folder in folders:
                    z.writestr(f"{folder}/{folder}.toc", f"## Interface: 16001\n## Title: {folder}\n## Version: {tag}\n")
                    z.writestr(f"{folder}/code.lua", f"-- {tag}")
            return file

        first = self.app.request("import_zip", {"url": spoken, "path": str(archive(
            "Spoken-v3.12.0.zip", ["LibSpokenShared", "Spoken"], "v3.12.0"))})
        self.app.request("apply", {"plan_id": first["id"]})
        key, = self.library.read()["packages"]
        generic = archive("download.zip", ["LibSpokenShared", "Spoken"], "v4")
        # Without a choice the generic ZIP is never assigned to the package at the shared URL.
        with self.assertRaisesRegex(StewardError, "owned by Spoken"):
            self.app.request("import_zip", {"url": spoken, "path": str(generic)})
        reviewed = self.app.request("import_zip", {"url": spoken, "path": str(generic), "package_id": key})
        self.assertEqual((reviewed["name"], reviewed["folders"]), ("Spoken", ["LibSpokenShared", "Spoken"]))
        self.app.request("apply", {"plan_id": reviewed["id"]})
        package, = self.library.read()["packages"].values()
        self.assertEqual((package["name"], package["family"], package["version"]), ("Spoken", "spoken-v{version}.zip", "v4"))
        row, = self.app.snapshot()["packages"]
        self.assertEqual((row["name"], row["family"]["family"], row["family"]["primary_folder"]),
                         ("Spoken", "spoken-v{version}.zip", "Spoken"))
        recipe = self.app.request("export_collection", {})
        self.assertEqual([entry["family"] for entry in recipe["recipe"]["addons"]], ["spoken-v{version}.zip"])
        self.assertNotIn("download", recipe["text"])
        self.assertEqual(self.app.request("preview_collection", {"recipe": recipe["text"]})["already_installed"], 1)

    def test_new_user_has_no_selection_or_codex_dependency(self):
        with patch("desktop_bridge.shutil.which", return_value=None):
            fresh = Desktop(self.root / "another-user").snapshot()
        self.assertIsNone(fresh["game"])
        self.assertEqual(fresh["packages"], [])
        self.assertFalse(fresh["codex_available"])

    def test_storage_summary_counts_managed_files_without_mutation(self):
        fresh = Desktop(self.root / "another-user")
        self.assertEqual(fresh.request("storage_summary", {}), {
            "archives": {"bytes": 0, "count": 0, "complete": True},
            "recovery": {"bytes": 0, "count": 0, "complete": True},
        })
        self.assertEqual(list(fresh.home.iterdir()), [])
        cache = fresh.home / "workflow" / "downloads"
        copy = fresh.home / "recovery" / ("b" * 32) / "Addon"
        cache.mkdir(parents=True)
        copy.mkdir(parents=True)
        (cache / ("a" * 64 + ".zip")).write_bytes(b"ZIP")
        (cache / "unmanaged.zip").write_bytes(b"ignore me")
        (copy / "Addon.lua").write_bytes(b"Lua!")
        with patch("portable_steward.storage_summary.ENTRY_LIMIT", 1):
            self.assertFalse(fresh.request("storage_summary", {})["archives"]["complete"])
        self.assertEqual(fresh.request("storage_summary", {}), {
            "archives": {"bytes": 3, "count": 1, "complete": True},
            "recovery": {"bytes": 4, "count": 1, "complete": True},
        })
        self.assertFalse(fresh.job_path.exists())
        self.assertTrue((cache / "unmanaged.zip").is_file())

    def test_feature_editor_uses_shared_plan_without_touching_game_or_manager(self):
        key, _ = self.install_initial()
        before = self.library.file.read_bytes()
        game_files = {str(p): p.read_bytes() for p in self.game.addons.rglob("*") if p.is_file()}
        plan = self.app.request("feature_snapshot", {})
        self.assertEqual(plan["features"], [])
        plan = self.app.request("feature_save", {"revision": plan["revision"], "action": "save", "feature": "",
                  "name": "Maps", "scope": "Draw the world map", "owner": key, "supports": [], "notes": "Private", "protected": True})
        self.assertEqual(plan["features"][0]["owner"], key)
        self.assertEqual(self.library.file.read_bytes(), before)
        self.assertEqual({str(p): p.read_bytes() for p in self.game.addons.rglob("*") if p.is_file()}, game_files)

    def test_discovery_dispatch_does_not_change_collection_or_start_job(self):
        folder = self.game.addons / "Existing"
        folder.mkdir()
        (folder / "Existing.toc").write_text("## Interface: 16001\n## Title: Existing\n## X-Website: https://github.com/example/existing\n", encoding="utf-8")
        before = self.library.read()
        result = self.app.request("discover_existing", {})
        self.assertEqual(result["rows"][0]["preferred"], "https://github.com/example/existing")
        self.assertFalse(result["ownership_changed"])
        self.assertEqual(self.library.read(), before)
        self.assertIsNone(self.app.job)

    def test_update_and_play_runs_only_after_success(self):
        key, row = self.install_initial()
        archive = self.candidate(key, row)
        def download(asset, destination, progress):
            destination.write_bytes(archive.read_bytes())
        with patch("desktop_bridge.publishers.download", side_effect=download), patch("desktop_bridge.launch", return_value={"message": "Launch requested"}) as launch:
            result = self.app.request("update", {"keys": [key], "fingerprint": self.app.snapshot()["fingerprint"], "play": True})
        launch.assert_called_once_with(self.game, self.app.progress)
        self.assertEqual(self.library.read()["packages"][key]["version"], "2.0")
        self.assertEqual(result["message"], "Launch requested")
        self.assertTrue(self.app.job["launch_requested"])
        # The headline follows Play; the install result stays separately readable.
        installed = "Updated 1 addon. Your settings were kept."
        self.assertEqual(result["install_message"], installed)
        self.assertEqual(self.app.job["result"]["install_message"], installed)
        self.assertEqual(self.app.job["result"]["launch"]["message"], "Launch requested")
        for view in (result["continuation"], self.app.job_status()["continuation"]):
            self.assertEqual(view["install"], {"state": "complete", "message": installed, "installed": 1, "total": 1})
            self.assertEqual((view["launch"]["state"], view["launch"]["message"]), ("complete", "Launch requested"))
            self.assertEqual(view["brief"]["state"], "none")

    def test_empty_collection_can_launch_without_installing_addons(self):
        with patch("desktop_bridge.launch", return_value={"message": "Launch requested"}) as launch:
            result = self.app.request("update", {"keys": [], "fingerprint": self.app.snapshot()["fingerprint"], "play": True})
        launch.assert_called_once_with(self.game, self.app.progress)
        self.assertEqual(result["entries"], [])
        self.assertEqual(self.library.read()["packages"], {})

    def test_failed_update_never_launches_and_keeps_old_files(self):
        key, row = self.install_initial(); self.candidate(key, row)
        with patch("desktop_bridge.publishers.download", side_effect=StewardError("Publisher unavailable")), patch("desktop_bridge.launch") as launch:
            with self.assertRaisesRegex(StewardError, "Publisher unavailable"):
                self.app.request("update", {"keys": [key], "fingerprint": self.app.snapshot()["fingerprint"], "play": True})
        launch.assert_not_called()
        self.assertEqual(self.library.read()["packages"][key], row)
        self.assertEqual(self.app.job["state"], "failed")
        self.assertIn('Example (2.0)', self.app.job['message'])
        self.assertIn('No addons from this batch were installed.', self.app.job['message'])
        self.assertEqual(self.app.request("change_history", {}), {"entries": []})
        view = self.app.job_status()["continuation"]
        self.assertEqual(view["install"]["state"], "failed")
        self.assertIn("Publisher unavailable", view["install"]["message"])
        # Play was never attempted, so this is not reported as a launch failure.
        self.assertEqual(view["launch"]["state"], "not_attempted")
        self.assertNotIn("launch", self.app.job)

    def test_open_game_prevents_preparation_and_writes(self):
        key, row = self.install_initial(); self.candidate(key, row)
        self.closed.side_effect = StewardError("WoW is open")
        with patch("desktop_bridge.publishers.download") as download, patch("desktop_bridge.launch") as launch:
            with self.assertRaisesRegex(StewardError, "WoW is open"):
                self.app.request("update", {"keys": [key], "fingerprint": self.app.snapshot()["fingerprint"], "play": True})
        download.assert_not_called(); launch.assert_not_called()
        self.assertEqual(self.library.read()["packages"][key], row)

    def test_changed_collection_rejects_old_update_selection(self):
        key, row = self.install_initial(); self.candidate(key, row)
        with self.assertRaisesRegex(StewardError, "collection or publisher results changed"):
            self.app.request("update", {"keys": [key], "fingerprint": "old", "play": False})

    def test_restart_marks_interrupted_and_never_replays_launch(self):
        write_json(self.app.job_path, {"id": "example", "state": "running", "launch_requested": True})
        with patch("desktop_bridge.launch") as launch:
            reopened = Desktop(self.app.home)
        self.assertEqual(reopened.job["state"], "interrupted")
        launch.assert_not_called()

    def test_restart_while_waiting_for_battle_net_keeps_install_and_never_replays_play(self):
        key, row = self.install_initial()
        installed = "Updated 1 addon. Your settings were kept."
        write_json(self.app.job_path, {
            "id": "waiting", "action": "update", "state": "running", "phase": "launch_requested",
            "target": identity(str(self.game.root)), "play_requested": True, "launch_requested": True,
            "launch": {"state": "requested"}, "installed": 1, "install_message": installed,
            "message": "Starting WoW Forever through Battle.net",
            "items": [{"id": key, "name": "Example", "from_version": "0.9", "to_version": "1.0",
                       "state": "installed", "receipt": "a" * 32}]})
        with patch("desktop_bridge.launch") as launch:
            reopened = Desktop(self.app.home)
            reopened.library = self.library
            status = reopened.request("job_status", {})
            with self.assertRaises(StewardError):
                reopened.request("retry_update", {"job_id": "waiting", "keys": [key]})
        launch.assert_not_called()
        self.assertEqual(status["state"], "interrupted")
        self.assertEqual(status["continuation"]["install"], {"state": "complete", "message": installed,
                                                             "installed": 1, "total": 1})
        self.assertEqual(status["continuation"]["launch"]["state"], "needs_attention")
        self.assertFalse(status["continuation"]["launch"]["observed"])
        self.assertEqual(self.library.read()["packages"][key], row)

    def test_retry_after_failed_play_update_never_replays_play(self):
        key, row = self.install_initial(); archive = self.candidate(key, row)
        with patch("desktop_bridge.publishers.download", side_effect=StewardError("Publisher unavailable")), \
             patch("desktop_bridge.launch") as launch:
            failed = self.app.request("start_job", {"action": "update", "payload": {
                "keys": [key], "fingerprint": self.app.snapshot()["fingerprint"], "play": True}})
            self.app.join_workers()
        self.assertEqual(self.app.job_status()["state"], "failed")
        self.assertTrue(self.app.job["play_requested"])
        launch.assert_not_called()
        with patch("desktop_bridge.publishers.download",
                   side_effect=lambda asset, path, progress: path.write_bytes(archive.read_bytes())), \
             patch("desktop_bridge.launch") as launch:
            retry = self.app.request("retry_update", {"job_id": failed["id"], "keys": [key]})
            self.app.join_workers()
        launch.assert_not_called()
        status = self.app.job_status()
        self.assertNotEqual(retry["id"], failed["id"])
        self.assertEqual(status["state"], "complete")
        self.assertFalse(status["play_requested"])
        self.assertNotIn("launch", status)
        self.assertEqual(status["continuation"]["install"]["state"], "complete")
        self.assertEqual(status["continuation"]["launch"], {"state": "none", "requested": False})
        self.assertEqual(self.library.read()["packages"][key]["version"], "2.0")

    def test_battle_net_attention_keeps_job_complete_install_message_and_packages(self):
        key, row = self.install_initial(); archive = self.candidate(key, row)
        timeout = {"message": "Your addons are ready. Battle.net needs attention—check sign-in or its Play button.",
                   "requested": True, "observed": False, "needs_attention": True, "play_invoked": True}
        with patch("desktop_bridge.publishers.download",
                   side_effect=lambda asset, path, progress: path.write_bytes(archive.read_bytes())), \
             patch("desktop_bridge.launch", return_value=timeout) as launch:
            self.app.request("start_job", {"action": "update", "payload": {
                "keys": [key], "fingerprint": self.app.snapshot()["fingerprint"], "play": True}})
            self.app.join_workers()
        launch.assert_called_once()
        status = self.app.job_status()
        installed = "Updated 1 addon. Your settings were kept."
        self.assertEqual(status["state"], "complete")
        self.assertNotIn("issue", status)
        self.assertEqual(status["message"], "Updated; game launch needs attention.")
        self.assertEqual(status["result"]["message"], "Updated; game launch needs attention.")
        self.assertEqual((status["install_message"], status["result"]["install_message"]), (installed, installed))
        self.assertEqual(status["items"][0]["state"], "installed")
        self.assertEqual(self.library.read()["packages"][key]["version"], "2.0")
        view = status["continuation"]
        self.assertEqual(view["install"], {"state": "complete", "message": installed, "installed": 1, "total": 1})
        self.assertEqual((view["launch"]["state"], view["launch"]["message"], view["launch"]["observed"]),
                         ("needs_attention", timeout["message"], False))
        self.assertEqual(status["retry"]["blocked_by"], "not_unfinished")

    def test_update_lease_refuses_before_job_record_or_install_replay(self):
        with patch.object(self.app, "update") as update, update_job_guard(self.game):
            with self.assertRaisesRegex(StewardError, "^Another update is running for this installation$"):
                self.app.request("start_job", {"action": "update", "payload": {"keys": ["example"],
                                                  "fingerprint": "reviewed"}})
            self.assertIsNone(self.app.job)
            self.assertFalse(self.app.job_path.exists())
        update.assert_not_called()

    def test_update_lease_releases_after_terminal_result(self):
        with patch.object(self.app, "update", return_value={"message": "Finished"}) as update:
            self.app.request("start_job", {"action": "update", "payload": {"keys": [],
                                                  "fingerprint": "reviewed"}})
            self.app.join_workers()
        update.assert_called_once()
        self.assertEqual(self.app.job_status()["state"], "complete")
        with update_job_guard(self.game):
            pass

        with patch.object(self.app, "update", side_effect=StewardError("Publisher needs attention")):
            self.app.request("start_job", {"action": "update", "payload": {"keys": [],
                                                  "fingerprint": "reviewed"}})
            self.app.join_workers()
        self.assertEqual(self.app.job_status()["state"], "failed")
        with update_job_guard(self.game):
            pass

    def test_optional_brief_failure_does_not_fail_update_or_launch(self):
        key, row = self.install_initial(); archive = self.candidate(key, row)
        with patch("desktop_bridge.publishers.download", side_effect=lambda asset, destination, progress: destination.write_bytes(archive.read_bytes())), \
             patch("desktop_bridge.launch", return_value={"message": "Launch requested"}) as launch, \
             patch("portable_steward.brief.summarize", side_effect=StewardError("Codex is not installed")):
            result = self.app.request("update", {"keys": [key], "fingerprint": self.app.snapshot()["fingerprint"], "play": True, "brief": True})
        launch.assert_called_once()
        self.assertIn("Codex is not installed", result["brief_error"])
        self.assertEqual(self.app.job["state"], "complete")
        self.assertEqual(result["install_message"], "Updated 1 addon. Your settings were kept.")
        view = result["continuation"]
        self.assertEqual((view["install"]["state"], view["install"]["message"]),
                         ("complete", "Updated 1 addon. Your settings were kept."))
        self.assertEqual((view["launch"]["state"], view["launch"]["message"]), ("complete", "Launch requested"))
        self.assertEqual(view["brief"]["state"], "failed")
        self.assertIn("Codex is not installed", view["brief"]["message"])

    def test_background_brief_failure_does_not_change_install_launch_or_job(self):
        key, row = self.install_initial(); archive = self.candidate(key, row)
        launched = {"message": "WoW Forever is running. Enjoy your adventure.", "requested": True, "observed": True}
        with patch("desktop_bridge.publishers.download",
                   side_effect=lambda asset, path, progress: path.write_bytes(archive.read_bytes())), \
             patch("desktop_bridge.launch", return_value=launched) as launch, \
             patch("portable_steward.brief.summarize_with_sources", side_effect=StewardError("Codex is not installed")):
            self.app.request("start_job", {"action": "update", "payload": {
                "keys": [key], "fingerprint": self.app.snapshot()["fingerprint"], "play": True, "brief": True}})
            self.app.join_workers()
        launch.assert_called_once()
        status = self.app.job_status()
        self.assertEqual(status["state"], "complete")
        self.assertEqual(status["brief"]["state"], "failed")
        installed = "Updated 1 addon. Your settings were kept."
        self.assertEqual((status["message"], status["result"]["message"], status["result"]["install_message"]),
                         (installed, installed, installed))
        self.assertEqual(status["result"]["launch"]["state"], "complete")
        view = status["continuation"]
        self.assertEqual(view["install"], {"state": "complete", "message": installed, "installed": 1, "total": 1})
        self.assertEqual((view["launch"]["state"], view["launch"]["message"]), ("complete", launched["message"]))
        self.assertEqual(view["brief"], {"state": "failed", "requested": True, "message": "Codex is not installed"})
        self.assertEqual(self.library.read()["packages"][key]["version"], "2.0")

    def test_unknown_action_does_not_run(self):
        with self.assertRaisesRegex(StewardError, "not supported"):
            self.app.request("shell", {"command": "ignored"})

    def test_background_check_can_be_observed_without_waiting_for_publisher(self):
        key, row = self.install_initial(); self.candidate(key, row)
        entered, release = Event(), Event()

        def check():
            entered.set()
            if not release.wait(10):
                raise RuntimeError("The check fixture timed out")

        with patch.object(self.app, "check", side_effect=check), patch.object(self.app, "emit") as emit:
            try:
                job = self.app.request("start_job", {"action": "check"})
                self.assertTrue(entered.wait(5))
                self.assertEqual(self.app.request("job_status", {})["id"], job["id"])
                snapshot = self.app.request("snapshot", {})
                self.assertEqual(snapshot["packages"][0]["candidate"]["id"], 22)
                self.assertEqual(snapshot["job"]["state"], "running")
                with self.assertRaisesRegex(StewardError, "still running"):
                    self.app.request("start_job", {"action": "check"})
            finally:
                release.set()
                self.app.join_workers()
            emit.assert_not_called()
        self.assertEqual(self.app.request("job_status", {})["state"], "complete")

    def test_async_update_finishes_before_brief_and_keeps_results_after_check(self):
        key, row = self.install_initial(); archive = self.candidate(key, row)
        entered, release = Event(), Event()

        source = {"name": "Example", "from_version": "1.0", "to_version": "2.0", "coverage": "exact_release",
                  "url": self.source + "/releases/tag/2.0", "release_url": self.source + "/releases/tag/2.0"}

        def summarize(*_args):
            entered.set()
            if not release.wait(10):
                raise RuntimeError("The brief fixture timed out")
            return {"text": "Improved the example addon.", "sources": [source]}

        with patch("desktop_bridge.publishers.download", side_effect=lambda asset, path, progress: path.write_bytes(archive.read_bytes())), \
             patch("desktop_bridge.launch", side_effect=StewardError("Battle.net needs attention")) as launch, \
             patch("portable_steward.brief.summarize_with_sources", side_effect=summarize), patch.object(self.app, "check"):
            try:
                job = self.app.request("start_job", {"action": "update", "payload": {"keys": [key],
                    "fingerprint": self.app.snapshot()["fingerprint"], "play": True, "brief": True}})
                self.assertTrue(entered.wait(5))
                self.app._worker.join(timeout=5)
                result = self.app.request("job_status", {})
                self.assertEqual(result["state"], "complete")
                self.assertEqual(result["brief"]["state"], "running")
                self.assertEqual(result["items"][0]["state"], "installed")
                self.assertEqual(result["result"]["launch"]["state"], "needs_attention")
                self.assertEqual(self.app.snapshot()["packages"][0]["version"], "2.0")
                self.app.request("start_job", {"action": "check"})
                self.assertEqual(self.app.request("job_notes", {"job_id": job["id"]})["entries"][0]["to_version"], "2.0")
            finally:
                release.set()
                self.app.join_workers()
            launch.assert_called_once()
        reopened = Desktop(self.app.home)
        reopened.library = self.library
        retained = reopened.snapshot()["last_update"]
        self.assertEqual(retained["id"], job["id"])
        self.assertEqual(retained["brief"]["text"], "Improved the example addon.")
        self.assertEqual(retained["brief"]["sources"], [source])  # The brief keeps pointing at what it summarized.
        history, = reopened.request("change_history", {})["entries"]
        self.assertEqual((history["from_version"], history["to_version"]), ("1.0", "2.0"))
        self.assertEqual(history["coverage"], "exact_release")
        self.assertEqual(history["receipt"], retained["items"][0]["receipt"])

    def test_unsaved_history_row_after_verified_commit_is_reported_not_hidden(self):
        key, row = self.install_initial(); archive = self.candidate(key, row)
        from portable_steward.change_history import ChangeHistory
        with patch("desktop_bridge.publishers.download", side_effect=lambda asset, path, progress: path.write_bytes(archive.read_bytes())), \
             patch.object(ChangeHistory, "record", return_value=False) as record:
            result = self.app.request("update", {"keys": [key], "fingerprint": self.app.snapshot()["fingerprint"]})
        self.assertEqual(record.call_count, 2)  # One safe retry, then reported.
        # The verified commit stands: the release is installed and keeps its receipt.
        self.assertEqual(self.library.read()["packages"][key]["version"], "2.0")
        item, = result["items"]
        self.assertEqual(item["state"], "installed")
        self.assertRegex(item["receipt"], r"^[a-f0-9]{32}$")
        self.assertEqual(result["outcome"]["completed"][0]["receipt"], item["receipt"])
        self.assertEqual(self.app.request("change_history", {}), {"entries": []})
        # Nothing claims the history row was saved.
        self.assertNotEqual(item["message"], "Installed successfully")
        self.assertIn("change history", item["message"])
        self.assertIs(item["history_saved"], False)
        for message in (result["message"], result["install_message"], self.app.job["message"]):
            self.assertIn("change history", message)
        self.assertEqual(result["history_unsaved"], [key])

    def interrupt_after_commit(self):
        """One release commits and verifies, then the engine stops before its history row is saved."""
        key, row = self.install_initial(); archive = self.candidate(key, row)

        def checkpoint(point):
            if point == "committed":
                raise KeyboardInterrupt()

        with patch("desktop_bridge.publishers.download", side_effect=lambda asset, path, progress: path.write_bytes(archive.read_bytes())), \
             patch.object(self.library, "checkpoint", side_effect=checkpoint):
            with self.assertRaises(KeyboardInterrupt):
                self.app.request("update", {"keys": [key], "fingerprint": self.app.snapshot()["fingerprint"]})
        reopened = Desktop(self.app.home)
        reopened.library = self.library
        prior = reopened.last_update()
        token = self.library.read()["last_recovery"]
        self.assertEqual(prior["items"][0]["state"], "interrupted")
        self.assertEqual(prior["retry"]["verified"], {key: token})
        self.assertRegex(token, r"^[a-f0-9]{32}$")
        self.assertTrue((self.app.home / "recovery" / token / "receipt.json").is_file())
        self.assertEqual(reopened.request("change_history", {}), {"entries": []})
        self.assertEqual(self.library.read()["packages"][key]["version"], "2.0")
        return reopened, prior, key, token

    def test_single_release_retry_records_history_for_commit_verified_after_interruption(self):
        reopened, prior, key, token = self.interrupt_after_commit()
        with patch("desktop_bridge.publishers.download", side_effect=AssertionError("Not installed again")), \
             patch.object(self.library, "change", side_effect=AssertionError("Not installed again")):
            retry = reopened.request("retry_update", {"job_id": prior["id"]})
            reopened.join_workers()
        status = reopened.job_status()
        self.assertNotEqual(retry["id"], prior["id"])
        self.assertEqual(status["state"], "complete")
        item, = status["items"]
        self.assertEqual((item["state"], item["receipt"], item["history_saved"]), ("installed", token, True))
        self.assertEqual(self.library.read()["last_recovery"], token)
        history, = reopened.request("change_history", {})["entries"]
        self.assertEqual(history["receipt"], token)
        self.assertEqual((history["from_version"], history["to_version"]), ("1.0", "2.0"))
        self.assertEqual(history["coverage"], "exact_release")
        self.assertIn("Updated features", history["notes"])
        notes, = reopened.request("job_notes", {"job_id": retry["id"]})["entries"]
        self.assertEqual((notes["from_version"], notes["to_version"]), ("1.0", "2.0"))

    def test_unsaved_history_for_commit_verified_after_interruption_is_reported(self):
        reopened, prior, key, token = self.interrupt_after_commit()
        from portable_steward.change_history import ChangeHistory
        with patch.object(ChangeHistory, "record", return_value=False) as record:
            reopened.request("retry_update", {"job_id": prior["id"]})
            reopened.join_workers()
        self.assertEqual(record.call_count, 2)
        status = reopened.job_status()
        item, = status["items"]
        # The verified commit stays installed with its receipt; nothing claims the row was saved.
        self.assertEqual((item["state"], item["receipt"], item["history_saved"]), ("installed", token, False))
        self.assertEqual(item["message"], desktop_updates.HISTORY_UNSAVED_ITEM)
        self.assertEqual(status["result"]["history_unsaved"], [key])
        self.assertIn("change history", status["message"])
        self.assertEqual(self.library.read()["packages"][key]["version"], "2.0")
        self.assertEqual(reopened.request("change_history", {}), {"entries": []})

    def test_selected_release_with_no_notes_does_not_display_old_release_notes(self):
        key, _ = self.install_initial()
        state = self.library.read()
        row = state["packages"][key]
        row["asset"] = {"notes": "For version one only", "changelog_url": self.source + "/releases/tag/1.0"}
        write_json(self.library.file, state)
        self.candidate(key, row)
        cache = self.app.cache()
        cache["items"][key]["candidate"].update(notes="", changelog_url=self.source + "/releases/tag/2.0")
        write_json(self.app.cache_file(), cache)
        report = self.app.request("read_changes", {"key": key})
        self.assertEqual((report["to_version"], report["coverage"], report["notes"]), ("2.0", "external_link", ""))
        self.assertEqual(report["url"], self.source + "/releases/tag/2.0")

    def test_linked_notes_are_saved_before_install_and_reviewable_offline(self):
        self.source = "https://github.com/EllesmereGaming/EllesmereUI"
        key, row = self.install_initial(); archive = self.candidate(key, row)
        cache = self.app.cache()
        cache["items"][key]["candidate"]["notes"] = f"Read the patch notes: {ELLESMERE}"
        write_json(self.app.cache_file(), cache)
        page = [{"version": v, "notes": "Page notes for " + v} for v in ("2.1", "2.0", "1.5", "1.0")]
        with patch("public_changelogs.read_ellesmere", side_effect=lambda home, start, end: select(page, start, end)):
            report = self.app.request("read_changes", {"key": key})
        self.assertEqual((report["coverage"], report["versions"]), ("published_interval", ["1.5", "2.0"]))
        # Updating hours after reading still freezes the capture the user reviewed.
        expired = time.time() - CACHE_SECONDS - 60
        for path in (self.app.home / "publisher-notes").glob("*.json"):
            os.utime(path, (expired, expired))
        saved = []

        def download(asset, destination, progress):
            saved.extend(read_json(path)["entries"] for path in (self.app.home / "changes").glob("*.json"))
            destination.write_bytes(archive.read_bytes())
        with patch("desktop_bridge.publishers.download", side_effect=download), \
             patch("public_changelogs.read_ellesmere", side_effect=AssertionError("No live page")):
            self.app.request("update", {"keys": [key], "fingerprint": self.app.snapshot()["fingerprint"]})
        (entry,), = saved  # Written before the install loop downloads anything.
        self.assertEqual(entry["linked_notes"]["coverage"], "published_interval")
        self.assertIn("Page notes for 1.5", entry["notes"])
        shutil.rmtree(self.app.home / "publisher-notes")
        reopened = Desktop(self.app.home)
        reopened.library = self.library
        notes, = reopened.request("job_notes", {"job_id": reopened.last_update()["id"]})["entries"]
        history, = reopened.request("change_history", {})["entries"]
        for view in (notes, history):
            self.assertEqual((view["coverage"], view["url"]), ("published_interval", ELLESMERE))
            self.assertEqual(view["release_url"], self.source + "/releases/tag/2.0")
            self.assertIn("Page notes for 2.0", view["notes"])
            self.assertNotIn("Page notes for 2.1", view["notes"])

    def test_retry_keeps_reviewed_linked_notes_after_cache_is_gone(self):
        self.source = "https://github.com/EllesmereGaming/EllesmereUI"
        key, row = self.install_initial(); archive = self.candidate(key, row)
        cache = self.app.cache()
        cache["items"][key]["candidate"]["notes"] = f"Read the patch notes: {ELLESMERE}"
        write_json(self.app.cache_file(), cache)
        page = [{"version": v, "notes": "Page notes for " + v} for v in ("2.1", "2.0", "1.5", "1.0")]
        with patch("public_changelogs.read_ellesmere", side_effect=lambda home, start, end: select(page, start, end)):
            report = self.app.request("read_changes", {"key": key})
        self.assertEqual((report["coverage"], report["versions"]), ("published_interval", ["1.5", "2.0"]))
        with patch("desktop_bridge.publishers.download", side_effect=StewardError("Publisher unavailable")), \
             patch("public_changelogs.read_ellesmere", side_effect=AssertionError("No live page")):
            failed = self.app.request("start_job", {"action": "update", "payload": {
                "keys": [key], "fingerprint": self.app.snapshot()["fingerprint"]}})
            self.app.join_workers()
        self.assertEqual(self.app.job_status()["state"], "failed")
        first, = self.app.request("job_notes", {"job_id": failed["id"]})["entries"]
        self.assertEqual((first["coverage"], first["url"]), ("published_interval", ELLESMERE))
        self.assertIn("Page notes for 2.0", first["notes"])
        self.assertNotIn("Page notes for 2.1", first["notes"])
        # The cache is gone before the retry; the capture the user reviewed must still carry over.
        shutil.rmtree(self.app.home / "publisher-notes")
        with patch("desktop_bridge.publishers.download",
                   side_effect=lambda asset, path, progress: path.write_bytes(archive.read_bytes())), \
             patch("public_changelogs.read_ellesmere", side_effect=AssertionError("No live page")):
            retry = self.app.request("retry_update", {"job_id": failed["id"], "keys": [key]})
            self.app.join_workers()
        self.assertNotEqual(retry["id"], failed["id"])
        self.assertEqual(self.app.job_status()["state"], "complete")
        self.assertEqual(self.library.read()["packages"][key]["version"], "2.0")
        notes, = self.app.request("job_notes", {"job_id": retry["id"]})["entries"]
        history, = self.app.request("change_history", {})["entries"]
        for view in (notes, history):
            self.assertEqual((view["coverage"], view["url"]), ("published_interval", ELLESMERE))
            self.assertIn("Page notes for 2.0", view["notes"])
            self.assertNotIn("Page notes for 2.1", view["notes"])

    def test_retry_records_newly_selected_notes_after_source_change(self):
        key, row = self.install_initial(); archive = self.candidate(key, row)
        cache = self.app.cache()
        cache["items"][key]["candidate"].update(
            notes="Old publisher text describing the first release build", changelog_url=self.source + "/releases/tag/old")
        write_json(self.app.cache_file(), cache)
        with patch("desktop_bridge.publishers.download", side_effect=StewardError("Publisher unavailable")):
            failed = self.app.request("start_job", {"action": "update", "payload": {
                "keys": [key], "fingerprint": self.app.snapshot()["fingerprint"]}})
            self.app.join_workers()
        self.assertEqual(self.app.job_status()["state"], "failed")
        first, = self.app.request("job_notes", {"job_id": failed["id"]})["entries"]
        self.assertEqual(first["release_url"], self.source + "/releases/tag/old")
        # Same addon, versions and ZIP, but the publisher now points at a different changelog source.
        cache = self.app.cache()
        cache["items"][key]["candidate"].update(
            notes="New publisher text describing the corrected release", changelog_url=self.source + "/releases/tag/2.0")
        write_json(self.app.cache_file(), cache)
        with patch("desktop_bridge.publishers.download",
                   side_effect=lambda asset, path, progress: path.write_bytes(archive.read_bytes())):
            retry = self.app.request("retry_update", {"job_id": failed["id"], "keys": [key]})
            self.app.join_workers()
        self.assertEqual(self.app.job_status()["state"], "complete")
        notes, = self.app.request("job_notes", {"job_id": retry["id"]})["entries"]
        history, = self.app.request("change_history", {})["entries"]
        for view in (notes, history):
            self.assertEqual(view["release_url"], self.source + "/releases/tag/2.0")
            self.assertIn("New publisher text", view["notes"])
            self.assertNotIn("Old publisher text", view["notes"])


if __name__ == "__main__":
    unittest.main()
