"""KG-01c (HIGH): an 8.3 spelling of the game root, Wow.exe or a process path cannot hide a running process.

Covers Game.require_closed, live_preflight.blocks_live_writes and platform.running_game. Process lists are
stubbed (windows_query patched); the game folders are synthetic, under TEMP. No real WoW folder, Wow.exe or
PowerShell is touched. Real 8.3 cases skip without a distinct GetShortPathNameW spelling.
"""

from contextlib import nullcontext
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import addon_files
from addon_files import LinkedPath, StewardError
from live_preflight import blocks_live_writes
from portable_steward import platform
from portable_steward.library import Game
from test_aw12_completed_undo import make_dir_link, remove_dir_link
from test_kg01c_path_identity import SyntheticRoot

VERSION = "1.60.1.70938"


def require_closed(game, *rows):
    with patch("portable_steward.library.windows_query", return_value=json.dumps(list(rows))):
        game.require_closed()


class GameFolder(SyntheticRoot):
    def make_game(self):
        self.root = self.long_root() / "_forever_"
        (self.root / "Utils").mkdir(parents=True)
        self.exe = self.root / "Wow.exe"
        self.helper = self.root / "Utils" / "Helper.exe"
        self.exe.write_bytes(b"")
        self.helper.write_bytes(b"")
        self.outside = self.root.parent / "Elsewhere.exe"
        self.outside.write_bytes(b"")


class ShortSpellingGateTests(GameFolder, unittest.TestCase):
    """Windows with 8.3 names only: real short spellings of a synthetic game folder."""

    def setUp(self):
        self.make_game()
        self.short_root = Path(self.short(self.root))
        self.short_exe = self.short(self.exe)
        self.short_helper = self.short(self.helper)

    def directions(self):
        # (selected root, selected exe, reported helper path, reported exe path)
        return ((self.root, self.exe, self.short_helper, self.short_exe),
                (self.short_root, self.short_root / "Wow.exe", str(self.helper), str(self.exe)))

    def test_require_closed_blocks_an_unlisted_process_under_the_root_in_either_spelling(self):
        for selected, _, helper, _ in self.directions():
            with self.subTest(selected=str(selected), reported=helper):
                with self.assertRaises(StewardError) as caught:
                    require_closed(Game(selected, VERSION), {"Name": "Helper.exe", "ExecutablePath": helper})
                self.assertEqual(caught.exception.issue_kind, "game_open")
                self.assertIn("Helper.exe", str(caught.exception))
                require_closed(Game(selected, VERSION), {"Name": "Elsewhere.exe", "ExecutablePath": str(self.outside)})

    def test_blocks_live_writes_catches_root_and_executable_in_either_spelling(self):
        for selected, executable, helper, exe in self.directions():
            with self.subTest(selected=str(selected)):
                self.assertTrue(blocks_live_writes({"Name": "Helper.exe", "ExecutablePath": helper}, selected, executable))
                self.assertTrue(blocks_live_writes({"Name": "Renamed.exe", "ExecutablePath": exe}, selected, executable))
                self.assertFalse(blocks_live_writes({"Name": "Elsewhere.exe", "ExecutablePath": str(self.outside)},
                                                    selected, executable))

    def test_unexpandable_short_helper_still_blocks_both_gates(self):
        """GetLongPathNameW forced to fail; no resolver patching. The short helper is still located inside the
        long root by _final_path (the real walk), and both write gates block for either selected spelling. A
        generated short name contains `~`, which blocks on its own; the first assertion is the part that also
        covers a hand-set tilde-free alias (creating one needs administrator rights)."""
        self.assertEqual(addon_files._final_path(self.short_helper), str(self.helper))
        with patch.object(addon_files, "_long_path_name", return_value=None):
            for selected, executable, _, _ in self.directions():
                with self.subTest(selected=str(selected)):
                    with self.assertRaises(StewardError) as caught:
                        require_closed(Game(selected, VERSION), {"Name": "Helper.exe", "ExecutablePath": self.short_helper})
                    self.assertEqual(caught.exception.issue_kind, "game_open")
                    self.assertTrue(blocks_live_writes({"Name": "Helper.exe", "ExecutablePath": self.short_helper},
                                                       selected, executable))

    def test_missing_exe_in_a_sibling_folder_does_not_block(self):
        sibling = self.long_root(label="KG01C sibling folder ")
        for missing in (sibling / "Missing.exe", self.root.parent / "_forever_ Copy" / "Missing.exe"):
            for forced in (False, True):
                with self.subTest(missing=str(missing), forced_unexpandable=forced):
                    with (patch.object(addon_files, "_long_path_name", return_value=None) if forced else nullcontext()):
                        row = {"Name": "Missing.exe", "ExecutablePath": str(missing)}
                        for selected, executable, _, _ in self.directions():
                            require_closed(Game(selected, VERSION), row)
                            self.assertFalse(blocks_live_writes(row, selected, executable))

    def test_running_game_finds_wow_in_either_spelling(self):
        for selected, _, _, exe in self.directions():
            row = {"ProcessId": 7, "ExecutablePath": exe}
            other = {"ProcessId": 8, "ExecutablePath": str(self.outside)}
            with self.subTest(selected=str(selected)), \
                 patch.object(platform, "windows_query", return_value=json.dumps([row, other])):
                self.assertEqual(platform.running_game(Game(selected, VERSION)), [row])

    def test_launcher_play_receives_the_long_game_executable(self):
        with patch.object(platform, "windows_query", return_value="not_ready") as query:
            platform.launcher_play(Path("C:/Battle.net/Battle.net.exe"), Game(self.short_root, VERSION))
        self.assertEqual(query.call_args.kwargs["ADDONWELL_GAME_EXE"], str(self.exe))


class NamedProcessTests(unittest.TestCase):
    root = Path("/games/World of Warcraft/_forever_")

    def test_named_wow_blocks_without_an_executable_path(self):
        for path in (None, ""):
            with self.subTest(path=path):
                with self.assertRaises(StewardError) as caught:
                    require_closed(Game(self.root, VERSION), {"Name": "Wow.exe", "ExecutablePath": path})
                self.assertEqual(caught.exception.issue_kind, "game_open")
                self.assertTrue(caught.exception.game_running)
                self.assertTrue(blocks_live_writes({"Name": "Wow.exe", "ExecutablePath": path}, self.root,
                                                   self.root / "Wow.exe"))

    def test_expanded_process_path_blocks(self):
        """The long form Windows returns for a short ExecutablePath (simulated; real 8.3 is above) is compared."""
        reported = "/games/WORLDO~1/_FOREV~1/Utils/Helper.exe"
        with patch.object(addon_files, "_long_path_name", return_value=str(self.root / "Utils" / "Helper.exe")):
            with self.assertRaises(StewardError):
                require_closed(Game(self.root, VERSION), {"Name": "Helper.exe", "ExecutablePath": reported})
            self.assertTrue(blocks_live_writes({"Name": "Helper.exe", "ExecutablePath": reported}, self.root,
                                               self.root / "Wow.exe"))

    def test_unexpandable_short_process_path_fails_closed_for_write_gates(self):
        reported = "/games/WORLDO~1/_FOREV~1/Utils/Helper.exe"
        with patch.object(addon_files, "_long_path_name", return_value=None):
            with self.assertRaises(StewardError):
                require_closed(Game(self.root, VERSION), {"Name": "Helper.exe", "ExecutablePath": reported})
            self.assertTrue(blocks_live_writes({"Name": "Helper.exe", "ExecutablePath": reported}, self.root,
                                               self.root / "Wow.exe"))
            # Not a write gate: an unprovable spelling is not reported as the running game.
            with patch.object(platform, "windows_query",
                              return_value=json.dumps([{"ProcessId": 3, "ExecutablePath": "/games/WORLDO~1/Wow.exe"}])):
                self.assertEqual(platform.running_game(Game(self.root, VERSION)), [])

    def test_unlocatable_path_without_tilde_fails_closed_for_write_gates(self):
        """A hand-set 8.3 alias needs no `~`. If Windows cannot expand it and nothing on it opens, it cannot be
        located, so the write gates block; running_game (not a write gate) compares it by spelling as before."""
        game_exe = "C:\\Games\\WOWALIAS\\Wow.exe"
        with patch.object(addon_files, "_long_path_name", return_value=None), \
             patch.object(addon_files, "_final_path", return_value=None):
            for reported in ("/games/WOWALIAS/Utils/Helper.exe", "C:\\Games\\WOWALIAS\\Helper.exe"):
                with self.subTest(reported=reported):
                    with self.assertRaises(StewardError) as caught:
                        require_closed(Game(self.root, VERSION), {"Name": "Helper.exe", "ExecutablePath": reported})
                    self.assertEqual(caught.exception.issue_kind, "game_open")
                    self.assertTrue(blocks_live_writes({"Name": "Helper.exe", "ExecutablePath": reported},
                                                       self.root, self.root / "Wow.exe"))
            with patch.object(platform, "windows_query",
                              return_value=json.dumps([{"ProcessId": 4, "ExecutablePath": game_exe}])):
                self.assertEqual(platform.running_game(Game(self.root, VERSION)), [])
            row = {"ProcessId": 5, "ExecutablePath": str(self.root / "Wow.exe")}
            with patch.object(platform, "windows_query", return_value=json.dumps([row])):
                self.assertEqual(platform.running_game(Game(self.root, VERSION)), [row])

    def test_unexpandable_paths_outside_the_game_do_not_block(self):
        """GetLongPathNameW fails (missing or unreadable exe); the real _final_path locates them outside."""
        with patch.object(addon_files, "_long_path_name", return_value=None):
            for reported in ("/Program Files/WindowsApps/Microsoft.WindowsTerminal_1.0_x64/wt.exe",
                             "/Windows/System32/svchost.exe", "/games/World of Warcraft/_forever_ Copy/Helper.exe",
                             "/elsewhere/Updater/Setup.exe"):
                with self.subTest(reported=reported):
                    name = reported.rsplit("/", 1)[1]
                    require_closed(Game(self.root, VERSION), {"Name": name, "ExecutablePath": reported})
                    self.assertFalse(blocks_live_writes({"Name": name, "ExecutablePath": reported},
                                                        self.root, self.root / "Wow.exe"))

    def test_final_path_under_the_root_blocks_both_gates(self):
        """A tilde-free alias (simulated) whose final path is inside the game blocks; one outside does not."""
        reported = "C:\\Games\\WOWALIAS\\Utils\\Helper.exe"
        row = {"Name": "Helper.exe", "ExecutablePath": reported}
        with patch.object(addon_files, "_long_path_name", return_value=None):
            with patch.object(addon_files, "_final_path", return_value=str(self.root / "Utils" / "Helper.exe")):
                with self.assertRaises(StewardError) as caught:
                    require_closed(Game(self.root, VERSION), row)
                self.assertEqual(caught.exception.issue_kind, "game_open")
                self.assertTrue(blocks_live_writes(row, self.root, self.root / "Wow.exe"))
            with patch.object(addon_files, "_final_path", return_value="/games/Elsewhere/Utils/Helper.exe"):
                require_closed(Game(self.root, VERSION), row)
                self.assertFalse(blocks_live_writes(row, self.root, self.root / "Wow.exe"))

    def test_short_spelled_updater_folder_still_blocks(self):
        reported = "/Apps/CURSEF~1/Other.exe"
        with patch.object(addon_files, "_long_path_name", return_value="/Apps/CurseForge/Other.exe"):
            self.assertTrue(blocks_live_writes({"Name": "Other.exe", "ExecutablePath": reported}, self.root,
                                               self.root / "Wow.exe"))


class LinkedRootTests(GameFolder, unittest.TestCase):
    """A linked game root is refused by the gate rather than resolved (Linux symlink / Windows junction)."""

    def test_linked_root_is_refused_not_followed(self):
        self.make_game()
        link = self.root.parent / "linked"
        make_dir_link(self, self.root, link)
        self.addCleanup(remove_dir_link, link)
        with self.assertRaises(LinkedPath):
            require_closed(Game(link, VERSION), {"Name": "Elsewhere.exe", "ExecutablePath": str(self.outside)})
        with self.assertRaises(LinkedPath):
            blocks_live_writes({"Name": "Elsewhere.exe", "ExecutablePath": str(self.outside)}, link, link / "Wow.exe")
        with patch.object(platform, "windows_query", return_value="[]"), self.assertRaises(LinkedPath):
            platform.running_game(Game(link, VERSION))


class BattleNetPlayScriptTests(unittest.TestCase):
    """The script runs only on Windows with Battle.net; this pins how it compares paths."""

    def test_script_expands_short_names_on_both_sides(self):
        script = (Path(platform.__file__).parent / "battle_net_play.ps1").read_text(encoding="utf-8")
        self.assertIn("GetLongPathName", script)
        self.assertNotIn("$_.ExecutablePath -eq $game", script)
        self.assertEqual(script.count("Test-GameRunning"), 3)  # Defined, checked first, rechecked before Play.
        self.assertIn("Get-Spellings $process.ExecutablePath", script)
        self.assertIn("Get-Spellings $_.Path", script)


if __name__ == "__main__":
    unittest.main()
