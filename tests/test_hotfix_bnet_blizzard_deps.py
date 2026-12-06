"""Hotfix 1: Battle.net no longer blocks writes; built-in Blizzard_* TOC dependencies are satisfied.

Everything is mocked or disposable: no PowerShell, Battle.net, WoW process or live game folder is touched.
"""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from addon_files import StewardError
from live_preflight import blocks_live_writes
from portable_steward.library import Game, Library, built_in


ROOT = Path("/games/World of Warcraft/_forever_")


class WriteBlockerTests(unittest.TestCase):
    def setUp(self):
        self.game = Game(ROOT, "1.60.1.70938")

    def check(self, *processes):
        rows = [{"Name": name, "ExecutablePath": path} for name, path in processes]
        with patch("portable_steward.library.windows_query", return_value=json.dumps(rows)):
            self.game.require_closed()

    def assert_blocked(self, *processes):
        with self.assertRaises(StewardError) as caught:
            self.check(*processes)
        self.assertEqual(caught.exception.issue_kind, "game_open")
        self.assertNotIn("Battle.net", str(caught.exception))
        return str(caught.exception)

    def test_battle_net_agent_and_helper_do_not_block(self):
        for name, path in (
            ("Agent.exe", "/ProgramData/Battle.net/Agent/Agent.9100/Agent.exe"),
            ("Battle.net.exe", "/Program Files (x86)/Battle.net/Battle.net.exe"),
            ("Battle.net Helper.exe", "/Program Files (x86)/Battle.net/Battle.net Helper.exe"),
            ("AGENT.EXE", None),
            ("battle.net helper.exe", "/Blizzard/Battle.net Helper.exe"),
        ):
            with self.subTest(name=name):
                self.check((name, path))
        self.check(("Agent.exe", "/ProgramData/Battle.net/Agent/Agent.exe"),
                   ("Battle.net.exe", "/Program Files (x86)/Battle.net/Battle.net.exe"),
                   ("Battle.net Helper.exe", "/Program Files (x86)/Battle.net/Battle.net Helper.exe"))

    def test_wow_and_competing_managers_still_block(self):
        for name in ("Wow.exe", "WowClassic.exe", "Wow-64.exe", "WowClassic-64.exe",
                     "CurseForge.exe", "WowUp.exe", "WowUp-CF.exe", "instawow.exe"):
            with self.subTest(name=name):
                message = self.assert_blocked((name, f"/elsewhere/{name}"),
                                              ("Agent.exe", "/ProgramData/Battle.net/Agent/Agent.exe"))
                self.assertIn(name, message)
                self.assertNotIn("Agent.exe", message)

    def test_unlisted_process_under_game_root_still_blocks(self):
        message = self.assert_blocked(("Helper.exe", str(ROOT / "Utils" / "Helper.exe")))
        self.assertIn("Helper.exe", message)

    def test_message_no_longer_asks_to_close_battle_net(self):
        message = self.assert_blocked(("Wow.exe", str(ROOT / "Wow.exe")))
        self.assertTrue(message.startswith("Exit WoW and other addon managers first. Open: "), message)


class LivePreflightProcessTests(unittest.TestCase):
    executable = ROOT / "Wow.exe"

    def blocks(self, name, path):
        return blocks_live_writes({"Name": name, "ExecutablePath": path}, ROOT, self.executable)

    def test_battle_net_processes_and_folders_do_not_block(self):
        for name, path in (("Agent.exe", "/ProgramData/Battle.net/Agent/Agent.exe"),
                           ("Agent.exe", "/ProgramData/Blizzard/Agent/Agent.exe"),
                           ("Battle.net.exe", "/Program Files (x86)/Battle.net/Battle.net.exe"),
                           ("Battle.net Helper.exe", "/Program Files (x86)/Battle.net/Battle.net Helper.exe")):
            with self.subTest(name=name, path=path):
                self.assertFalse(self.blocks(name, path))

    def test_game_and_updaters_still_block(self):
        for name, path in (("Wow.exe", "/elsewhere/Wow.exe"), ("Other.exe", str(self.executable)),
                           ("Other.exe", str(ROOT / "Utils" / "Other.exe")),
                           ("Other.exe", "/Apps/CurseForge/Other.exe"), ("Other.exe", "/Apps/WowUp/Other.exe"),
                           ("Other.exe", "/Apps/instawow/Other.exe"), ("WowUp-CF.exe", None)):
            with self.subTest(name=name, path=path):
                self.assertTrue(self.blocks(name, path))


class BuiltInDependencyTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.game = Game(self.root / "game/_forever_", "1.60.1.70938")
        self.game.addons.mkdir(parents=True)
        self.library = Library(self.root / "private", self.game)
        for name, result in (("find", self.game), ("require_closed", None)):
            mocked = patch.object(Game, name, return_value=result)
            mocked.start()
            self.addCleanup(mocked.stop)

    def toc(self, version, dependencies=None):
        text = f"## Interface: 16001\n## Version: {version}\n"
        return text + (f"## Dependencies: {dependencies}\n" if dependencies else "")

    def install(self, name, dependencies=None):
        archive = self.root / f"{name}.zip"
        with ZipFile(archive, "w") as bundle:
            bundle.writestr(f"{name}/{name}.toc", self.toc("1", dependencies))
        preview = self.library.inspect(archive, name=name, source=f"https://github.com/test/{name}", version="1")
        self.library.change(preview)
        return next(key for key, row in self.library.read()["packages"].items() if name in row["folders"])

    def unmanaged(self, name, dependencies=None):
        folder = self.game.addons / name
        folder.mkdir()
        (folder / f"{name}.toc").write_text(self.toc("1", dependencies), encoding="utf-8")

    def test_built_in_names(self):
        for name in ("Blizzard_MacroUI", "blizzard_macroui", "BLIZZARD_MACROUI", "blizzard_x"):
            self.assertTrue(built_in(name), name)
        for name in ("blizzard", "BlizzardInterface", "MacroUI", "Blizzard", "ItemRack", "xblizzard_ui"):
            self.assertFalse(built_in(name), name)

    def test_blizzard_dependencies_are_satisfied_without_a_folder(self):
        self.install("ItemRackOptions", "Blizzard_MacroUI, BLIZZARD_Calendar")
        self.assertTrue((self.game.addons / "ItemRackOptions").is_dir())
        self.assertFalse((self.game.addons / "Blizzard_MacroUI").exists())

    def test_missing_third_party_dependency_still_fails(self):
        with self.assertRaises(StewardError) as caught:
            self.install("ItemRackOptions", "Blizzard_MacroUI, ItemRack")
        self.assertEqual(caught.exception.issue_kind, "dependency")
        self.assertIn("itemrack", str(caught.exception))
        self.assertNotIn("blizzard", str(caught.exception).casefold())
        self.assertFalse((self.game.addons / "ItemRackOptions").exists())

    def test_names_that_only_look_like_blizzard_are_not_built_in(self):
        for dependency in ("Blizzard", "BlizzardInterface", "MacroUI"):
            with self.subTest(dependency=dependency), self.assertRaises(StewardError) as caught:
                self.install("ItemRackOptions", dependency)
            self.assertEqual(caught.exception.issue_kind, "dependency")

    def test_removing_a_folder_another_addon_depends_on_still_fails(self):
        key = self.install("ItemRack")
        self.install("ItemRackOptions", "Blizzard_MacroUI, ItemRack")
        with self.assertRaisesRegex(StewardError, "ItemRackOptions still depends on a folder being removed"):
            self.library.change(package_id=key)
        self.assertTrue((self.game.addons / "ItemRack").is_dir())

    def test_removing_an_unrelated_folder_is_not_blocked_by_a_built_in_dependency(self):
        key = self.install("Unrelated")
        self.unmanaged("ItemRackOptions", "Blizzard_MacroUI")
        self.library.change(package_id=key)
        self.assertFalse((self.game.addons / "Unrelated").exists())
        self.assertTrue((self.game.addons / "ItemRackOptions").is_dir())

    def test_a_real_blizzard_named_folder_being_removed_still_protects_its_dependents(self):
        key = self.install("Blizzard_Something")
        self.unmanaged("Dependent", "Blizzard_Something")
        with self.assertRaisesRegex(StewardError, "Dependent still depends on a folder being removed"):
            self.library.change(package_id=key)
        self.assertTrue((self.game.addons / "Blizzard_Something").is_dir())


if __name__ == "__main__":
    unittest.main()
