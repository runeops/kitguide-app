"""Adopt existing files, switch source, and recover without another manager."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from addon_files import StewardError, write_json
from addon_workflow import Workflow, identity
from portable_steward.library import Game, Library, ordinary_tree
from portable_steward.discovery import inspect_existing
from portable_steward.publishers import check_updates

GH = "https://github.com/example/addon"
CF = "https://www.curseforge.com/wow/addons/example"


class NativeAdoptionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.game = Game(self.root / "game/_forever_", "1.60.1.70938")
        self.library = Library(self.root / "private", self.game)
        write_json(self.library.file.with_suffix(".protected.json"), ["Wayfarer"])
        self.flow = Workflow(self.library)
        for name in ("Example", "ExampleOptions"):
            folder = self.game.addons / name
            folder.mkdir(parents=True)
            (folder / (name + ".toc")).write_text("## Interface: 16001\n## Version: 1.0\n## X-Curse-Project-ID: 123\n## X-Website: " + GH + "\n")
        self.settings = self.game.root / "WTF/settings.lua"
        self.settings.parent.mkdir()
        self.settings.write_text("private settings")
        self.find = patch.object(Game, "find", return_value=self.game)
        self.closed = patch.object(Game, "require_closed")
        self.find.start()
        self.guard = self.closed.start()
        self.addCleanup(self.find.stop)
        self.addCleanup(self.closed.stop)

    def adopt(self):
        plan = self.flow.adoption_plan([{"folder": "ExampleOptions", "source": GH}])
        result = self.flow.apply(plan["id"])
        self.assertEqual(result["adopted"], 1)
        return next(iter(self.library.read()["packages"]))

    def archive(self):
        path = self.root / "two.zip"
        with ZipFile(path, "w") as z:
            for name in ("Example", "ExampleOptions"):
                z.writestr(f"{name}/{name}.toc", "## Interface: 16001\n## Version: 2.0\n")
        return path

    def test_adopt_complete_group_without_game_write_even_while_open(self):
        before = ordinary_tree(self.game.root)
        self.guard.side_effect = StewardError("WoW is open")
        key = self.adopt()
        self.assertEqual(ordinary_tree(self.game.root), before)
        self.assertEqual(set(self.library.read()["packages"][key]["folders"]), {"Example", "ExampleOptions"})
        self.assertEqual(inspect_existing(self.library)["groups"], [])
        plan = self.flow.prepare(GH, path=self.archive(), package_id=key)
        with self.assertRaisesRegex(StewardError, "WoW is open"):
            self.flow.apply(plan["id"])
        self.assertEqual(ordinary_tree(self.game.root), before)

    def test_changed_files_and_protected_projects_cannot_be_adopted(self):
        plan = self.flow.adoption_plan([{"folder": "Example", "source": GH}])
        (self.game.addons / "Example/changed.lua").write_text("change")
        with self.assertRaisesRegex(StewardError, "changed after adoption"):
            self.flow.apply(plan["id"])
        (self.game.addons / "Wayfarer").mkdir()
        with self.assertRaises(StewardError):
            self.flow.adoption_plan([{"folder": "Wayfarer", "source": GH}])
        with self.assertRaisesRegex(StewardError, "only once"):
            self.flow.adoption_plan([{"folder": "Example", "source": GH}, {"folder": "ExampleOptions", "source": GH}])

    def test_switch_invalidates_check_and_updates_in_place(self):
        key = self.adopt()
        before = self.library.read()["packages"][key]
        before_tree = ordinary_tree(self.game.root)
        with self.assertRaisesRegex(StewardError, "Save the new publisher"):
            self.flow.prepare(CF, path=self.archive(), package_id=key)
        self.flow.switch_source(key, CF)
        after = self.library.read()["packages"][key]
        self.assertNotEqual(identity(before), identity(after))
        self.assertEqual(before_tree, ordinary_tree(self.game.root))
        self.flow.apply(self.flow.prepare(CF, path=self.archive(), package_id=key)["id"])
        self.assertEqual(self.library.read()["packages"][key]["source"], CF)
        self.assertEqual(self.settings.read_text(), "private settings")
        receipt = self.library.home / "recovery" / self.library.read()["last_recovery"] / "receipt.json"
        self.assertTrue(receipt.is_file())

    def test_adopted_versions_are_checked_without_archive_or_manager(self):
        key = self.adopt()
        asset = {"id": 2, "version": "2.0", "name": "Example-forever.zip"}
        with patch("portable_steward.publishers.releases", return_value=[asset]):
            result = check_updates(self.library.read()["packages"])
        self.assertEqual(result[key]["state"], "Available")

    def test_all_interruption_boundaries_restore_files_and_registry(self):
        key = self.adopt()
        self.flow.switch_source(key, CF)
        before = self.library.read()["packages"]
        before_tree = ordinary_tree(self.game.root)
        for boundary in ("journal_written", "old_folder_saved", "new_folder_placed", "before_commit"):
            with self.subTest(boundary=boundary):
                plan = self.flow.prepare(CF, path=self.archive(), package_id=key)
                def interrupt(point):
                    if point == boundary:
                        raise OSError("simulated interruption")
                with patch.object(self.library, "checkpoint", side_effect=interrupt):
                    with self.assertRaisesRegex(OSError, "interruption"):
                        self.flow.apply(plan["id"])
                Workflow(Library(self.library.home, self.game)).recover()
                self.assertEqual(before, self.library.read()["packages"])
                self.assertEqual(before_tree, ordinary_tree(self.game.root))

    def test_release_families_and_bundle_versions_do_not_create_false_updates(self):
        core = {"id": 3, "version": "spoken/v3.0.0", "name": "Spoken-3.0.0.zip"}
        audio = {"id": 2, "version": "audio/v1.0.0", "name": "SpokenAudio-1.0.0.zip"}
        package = {"source": GH, "version": "1.0.0", "folders": {"SpokenAudio": {}}, "asset": audio}
        with patch("portable_steward.publishers.releases", return_value=[core, audio]):
            self.assertEqual(check_updates({"audio": package})["audio"]["state"], "Current")
        bundle = {"id": 4, "version": "bundle/v12.9.0+v1.1.1", "name": "Questie-v12.9.0+v1.1.1.zip"}
        package = {"source": GH, "version": "12.9.0", "folders": {"Questie": {}},
                   "module_versions": {"Questie": "12.9.0", "QuestieDB": "1.1.1"}}
        with patch("portable_steward.publishers.releases", return_value=[bundle]):
            self.assertEqual(check_updates({"bundle": package})["bundle"]["state"], "Current")
            package["module_versions"]["QuestieDB"] = "1.1.0"
            self.assertEqual(check_updates({"bundle": package})["bundle"]["state"], "Available")

    def test_repository_alone_does_not_merge_independently_released_addons(self):
        for name in ("Example", "ExampleOptions"):
            (self.game.addons / name / (name + ".toc")).write_text("## Interface: 16001\n## X-Website: " + GH + "\n")
        discovery = inspect_existing(self.library, self.root / "absent")
        self.assertEqual(len(discovery["groups"]), 2)
        plan = self.flow.adoption_plan([{"folder": name, "source": GH} for name in ("Example", "ExampleOptions")])
        self.assertEqual(len(plan["packages"]), 2)

    def test_interfaces_cannot_write_the_same_installation_at_once(self):
        from portable_steward.library import installation_guard
        key = self.adopt()
        plan = self.flow.prepare(GH, path=self.archive(), package_id=key)
        before = ordinary_tree(self.game.root)
        with installation_guard(self.game):
            with self.assertRaises(StewardError):
                Workflow(Library(self.root / "second-interface", self.game)).apply(plan["id"])
            with self.assertRaises(StewardError):
                self.flow.apply(plan["id"])
        self.assertEqual(ordinary_tree(self.game.root), before)

    def test_bundled_inactive_flavors_and_large_data_toc_are_preserved(self):
        from portable_steward.library import toc_fields
        key = self.adopt()
        path = self.archive()
        with ZipFile(path, "a") as bundle:
            bundle.writestr("RetailOnly/RetailOnly.toc", "## Interface: 120105\n## Dependencies: RetailDependency\n")
        plan = self.flow.prepare(GH, path=path, package_id=key)
        self.flow.apply(plan["id"])
        self.assertIn("RetailOnly", self.library.read()["packages"][key]["folders"])
        toc = self.game.addons / "Example/Example.toc"
        with toc.open("a") as stream:
            stream.write("\n## X-Data: " + "x" * 1100000)
        fields, compatible = toc_fields(toc.parent, "16001")
        self.assertTrue(compatible)
        self.assertNotIn("x-data", fields)


if __name__ == "__main__":
    unittest.main()
