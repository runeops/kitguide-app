from pathlib import Path
import json
from contextlib import closing
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from portable_steward.discovery import inspect_existing, link_existing
from addon_files import StewardError
from addon_labels import display_name, group_modules
from portable_steward.library import Game, Library


class SourceDiscoveryTests(unittest.TestCase):
    def test_names_modules_and_dependency_presence(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as temporary:
            root = Path(temporary)
            game = Game(root / "_forever_", "1.60.1.70938")
            for folder, title, project, extra in [
                ("DBM-Core", "|cffffee00<|r|cffff7d0aDBM Core|r|cffffee00> |r|cff69ccf0Main Core|r", "3358", ""),
                ("DBM-GUI", "|cffffee00<|r|cffff7d0aDBM Core|r|cffffee00> |rOptions GUI", "3358", "## RequiredDeps: DBM-Core, MissingLibrary\n## OptionalDeps: OptionalHelper\n## LoadOnDemand: 1\n"),
                ("DBM-Unrelated", "DBM Other project", "9999", "")]:
                path = game.addons / folder
                path.mkdir(parents=True)
                (path / (folder + ".toc")).write_text(f"## Interface: 16001\n## Title: {title}\n## X-Curse-Project-ID: {project}\n{extra}")
            result = inspect_existing(Library(root / "state", game), root / "absent")
            self.assertEqual(len(result["groups"]), 2)
            group = next(g for g in result["groups"] if len(g["modules"]) == 2)
            self.assertEqual(group["name"], "DBM Core")
            module = next(m for m in group["modules"] if m["folder"] == "DBM-GUI")
            self.assertEqual(module["required"], [{"folder": "DBM-Core", "present": True}, {"folder": "missinglibrary", "present": False}])
            self.assertEqual(module["optional"], [{"folder": "optionalhelper", "present": False}])
            self.assertNotIn("|c", json.dumps(result))
        self.assertEqual(display_name("|TInterface/icon:16|t Example |Hurl:x|hLink|h"), "Example Link")
        self.assertEqual(len(group_modules([{"folder":"A-Core","name":"A"},{"folder":"A-Other","name":"A"}])), 2)

    def test_manual_link_persists_without_adopting_or_modifying_addon(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as temporary:
            root = Path(temporary)
            game = Game(root / "_forever_", "1.60.1.70938")
            addon = game.addons / "Example"
            addon.mkdir(parents=True)
            toc = addon / "Example.toc"
            toc.write_text("## Interface: 16001\n## Title: |cffEEA4AEExample|r\n")
            library = Library(root / "state", game)
            before = toc.read_bytes()
            result = link_existing(library, "Example", "https://github.com/owner/example")
            self.assertEqual(result["rows"][0]["name"], "Example")
            self.assertEqual(inspect_existing(library)["rows"][0]["linked_source"], "https://github.com/owner/example")
            self.assertFalse(library.file.exists())
            self.assertEqual(toc.read_bytes(), before)
            with self.assertRaises(StewardError):
                link_existing(library, "../Example", "https://github.com/owner/example")
            with self.assertRaises(StewardError):
                link_existing(library, "Example", "https://untrusted.example/addon")

    def test_declared_identity_prefers_github_without_claiming_ownership(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as temporary:
            root = Path(temporary)
            game = Game(root / "_forever_", "1.60.1.70938")
            addon = game.addons / "Example"
            addon.mkdir(parents=True)
            toc = addon / "Example.toc"
            content = "## Interface: 16001\n## Title: Example\n## X-Website: https://github.com/owner/example https://www.curseforge.com/wow/addons/example\n## X-Curse-Project-ID: 1234\n"
            toc.write_text(content)
            library = Library(root / "state", game)
            result = inspect_existing(library, root / "absent")
            self.assertEqual(result["rows"][0]["preferred"], "https://github.com/owner/example")
            self.assertEqual(result["rows"][0]["curseforge_id"], 1234)
            self.assertFalse(result["ownership_changed"])
            self.assertFalse(library.file.exists())
            self.assertEqual(toc.read_text(), content)

    def test_names_are_never_used_as_identity(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as temporary:
            root = Path(temporary)
            game = Game(root / "_forever_", "1.60.1.70938")
            addon = game.addons / "FamousAddon"
            addon.mkdir(parents=True)
            (addon / "FamousAddon.toc").write_text("## Interface: 16001\n## Title: FamousAddon\n")
            result = inspect_existing(Library(root / "state", game), root / "absent")
            self.assertIsNone(result["rows"][0]["preferred"])
            self.assertEqual(result["rows"][0]["status"], "source_needed")

    def test_manager_profile_must_target_the_same_installation(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as temporary:
            root = Path(temporary)
            game = Game(root / "_forever_", "1.60.1.70938")
            addon = game.addons / "Example"
            addon.mkdir(parents=True)
            (addon / "Example.toc").write_text("## Interface: 16001\n")
            profile = root / "profiles/another-game"
            profile.mkdir(parents=True)
            config = profile / "config.json"
            config.write_text(json.dumps({"addon_dir": str(root / "wrong")}), encoding="utf-8")
            with closing(sqlite3.connect(profile / "db.sqlite")) as db:
                db.executescript("CREATE TABLE pkg(source TEXT,id TEXT,url TEXT,version TEXT); CREATE TABLE pkg_folder(name TEXT,pkg_source TEXT,pkg_id TEXT);")
                db.execute("INSERT INTO pkg VALUES ('github','1','https://github.com/owner/example','1.0')")
                db.execute("INSERT INTO pkg_folder VALUES ('Example','github','1')")
                db.commit()
            library = Library(root / "state", game)
            self.assertIsNone(inspect_existing(library, profile.parent)["rows"][0]["preferred"])
            config.write_text(json.dumps({"addon_dir": str(game.addons)}), encoding="utf-8")
            matched = inspect_existing(library, profile.parent)["rows"][0]
            self.assertEqual(matched["preferred"], "https://github.com/owner/example")
            self.assertEqual(matched["manager"], "instawow")
            self.assertFalse(library.file.exists())


if __name__ == '__main__':
    unittest.main()
