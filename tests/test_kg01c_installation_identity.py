"""KG-01c: one installation has one identity: Game.find, lock homes, library keys and recorded targets.

The 8.3 cases use a synthetic Forever layout (fake Wow.exe and .build.info) in a long-named folder under TEMP
and skip without a distinct GetShortPathNameW spelling. PowerShell's version query is stubbed. The lock-home
rules also run everywhere with a stand-in spelling: installation_identity is patched to map a second
(nonexistent) spelling to the synthetic root, which exercises those rules, not 8.3 itself. The library key was
the folder as selected through KG-01c (test_kg01c_library_key); since KG-01e a collection opens under the
canonical installation key (test_kg01e_library_rekey).
"""

import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from addon_files import LinkedPath, StewardError, canonical_path
from portable_steward import library as library_module
from portable_steward.library import Game, Library, installation_lock_home, library_key
from test_aw12_completed_undo import make_dir_link, remove_dir_link
from test_kg01c_path_identity import SyntheticRoot

VERSION = "1.60.1.70938"
TOKEN = "c" * 32


class ForeverLayout(SyntheticRoot):
    def make_layout(self):
        self.base = self.long_root() / "World of Warcraft"
        self.root = self.base / "_forever_"
        (self.root / "Interface" / "AddOns").mkdir(parents=True)
        (self.root / "Wow.exe").write_bytes(b"MZ")
        (self.base / ".build.info").write_text(
            "Branch!STRING:0|Active!DEC:1|Version!STRING:0|Product!STRING:0\nus|1|%s|wowf\n" % VERSION,
            encoding="utf-8")
        self.home = self.long_root("KG01C home ")

    def find(self, location):
        with patch.object(library_module, "windows_query", return_value=VERSION + "\r\n"):
            return Game.find(location)

    def legacy_library(self, spelling, packages=None, pending=None):
        legacy = self.home / "libraries" / f"{library_key(spelling)}.json"
        legacy.parent.mkdir(parents=True, exist_ok=True)
        legacy.write_text(json.dumps({"schema": 1, "packages": packages or {}, "pending": pending}), encoding="utf-8")
        return legacy


class ShortSpellingInstallationTests(ForeverLayout, unittest.TestCase):
    """Windows with 8.3 names only."""

    def setUp(self):
        self.make_layout()
        self.short_base = Path(self.short(self.base))
        self.short_root = Path(self.short(self.root))

    def test_game_find_returns_the_canonical_root_for_either_folder_in_either_spelling(self):
        for location in (self.base, self.root, self.short_base, self.short_root):
            with self.subTest(location=str(location)):
                game = self.find(location)
                self.assertEqual(str(game.root), str(self.root))
                self.assertEqual(game.addons, self.root / "Interface" / "AddOns")
                self.assertTrue(game.same_installation(Game(self.short_root, VERSION)))
                self.assertFalse(game.same_installation(Game(self.short_root, "1.60.1.1")))
        self.assertEqual(self.find(self.short_base).selected, str(self.short_base / "_forever_"))

    def test_lock_home_is_one_for_every_spelling_and_older_homes_are_also_held(self):
        short, long = Game(self.short_root, VERSION), Game(self.root, VERSION)
        self.assertEqual(installation_lock_home(short), installation_lock_home(long))
        self.assertEqual(installation_lock_home(self.find(self.short_base)), installation_lock_home(long))
        homes = library_module._lock_homes(short)
        self.assertEqual(homes[0], installation_lock_home(long))
        self.assertIn(library_module._lock_home(self.short_root), homes)

    def test_recorded_short_game_is_this_installation(self):
        library = Library(self.home, self.find(self.base))
        self.assertTrue(library.same_game(str(self.short_root)))
        self.assertTrue(library.recorded_target({"game": str(self.short_root), "build": VERSION}))
        self.assertFalse(library.recorded_target({"game": str(self.short_root), "build": "1.60.1.1"}))
        owner = library.workspace_owner(TOKEN) | {"game": str(self.short_root)}
        self.assertTrue(library.owns_workspace(owner, TOKEN))

    def test_junction_ancestor_is_refused_in_both_spellings(self):
        link = self.long_root() / "linked install"
        make_dir_link(self, self.base, link)
        self.addCleanup(remove_dir_link, link)
        for location in (link, Path(self.short(link))):
            with self.subTest(location=str(location)), self.assertRaises(LinkedPath):
                self.find(location)


class InstallationIdentityTests(ForeverLayout, unittest.TestCase):
    """Every platform."""

    def setUp(self):
        self.make_layout()

    def test_game_find_is_canonical_and_refuses_links_and_relative_folders(self):
        game = self.find(self.base)
        self.assertEqual(game.root, self.root.resolve(strict=True))
        self.assertEqual(game, Game(self.root.resolve(strict=True), VERSION))  # `selected` is not compared.
        link = self.long_root() / "linked install"
        make_dir_link(self, self.base, link)
        self.addCleanup(remove_dir_link, link)
        with self.assertRaises(LinkedPath):
            self.find(link)
        with self.assertRaisesRegex(StewardError, "absolute path without traversal"):
            self.find("World of Warcraft")
        with self.assertRaisesRegex(StewardError, "Choose the World of Warcraft folder"):
            self.find(self.home)
        with patch("addon_files._resolve_existing", side_effect=FileNotFoundError(2, "drive not ready")), \
             self.assertRaisesRegex(StewardError, "^Choose the World of Warcraft folder"):
            self.find(self.base)

    def test_same_installation(self):
        game = Game(self.root, VERSION)
        self.assertTrue(game.same_installation(game))
        self.assertTrue(game.same_installation(Game(self.root, VERSION, "elsewhere")))
        self.assertFalse(game.same_installation(Game(self.root, "1.60.1.1")))
        self.assertFalse(game.same_installation(Game(self.home, VERSION)))
        self.assertFalse(Game(Path("/games/a"), VERSION).same_installation(Game(Path("/games/b"), VERSION)))

    def test_recorded_game_compares(self):
        library = Library(self.home, Game(self.root, VERSION))
        self.assertTrue(library.same_game(str(self.root)))
        self.assertFalse(library.same_game(str(self.home)))
        self.assertFalse(library.same_game(None))
        self.assertFalse(library.recorded_target({"game": str(self.root), "build": "1.60.1.1"}))
        self.assertTrue(library.owns_workspace(library.workspace_owner(TOKEN), TOKEN))
        self.assertFalse(library.owns_workspace(library.workspace_owner("d" * 32), TOKEN))
        self.assertFalse(library.owns_workspace(library.workspace_owner(TOKEN) | {"library": "other.json"}, TOKEN))
        self.assertFalse(library.owns_workspace(library.workspace_owner(TOKEN) | {"extra": 1}, TOKEN))


class StandInSpellingTests(ForeverLayout, unittest.TestCase):
    """Lock homes with a stand-in second spelling (installation_identity patched)."""

    def setUp(self):
        self.make_layout()
        self.alias = self.base.parent / "WORLDO~1" / "_forever_"  # Never created; only a key.
        real, alias = self.root, str(self.alias)
        identity = patch.object(library_module, "installation_identity",
                                side_effect=lambda root: real if str(root) == alias else Path(root))
        identity.start()
        self.addCleanup(identity.stop)

    def canonical_standin(self):
        """canonical_path, with the stand-in alias (and anything below it) mapped onto the synthetic root."""
        real, alias = canonical_path, str(self.alias)

        def standin(path, **options):
            text = str(path)
            if text == alias or text.startswith(alias + "/") or text.startswith(alias + "\\"):
                path = self.root / text[len(alias) + 1:] if len(text) > len(alias) else self.root
            return real(path, **options)

        return standin

    def test_lock_guards_and_library_accept_a_game_with_only_a_root(self):
        # PC gate at ea00560: test doubles and older callers pass an object with a root and no `selected`.
        for game in (SimpleNamespace(root=self.root), SimpleNamespace(root=self.alias), Game(self.root, VERSION)):
            with self.subTest(game=repr(game)):
                homes = library_module._lock_homes(game)
                self.assertEqual(homes[0], installation_lock_home(Game(self.root, VERSION)))
                self.assertEqual(len(homes), len(set(homes)))
                with library_module.installation_guard(game), library_module.update_job_guard(game):
                    pass
                # KG-01e re-key (deliberate change): the library opens under the canonical installation key, not the
                # key of the root as given. On Windows the alias is the real 8.3 name of "World of Warcraft" and
                # canonicalizes on its own; the stand-in makes it canonicalize the same way everywhere.
                with patch.object(library_module, "canonical_path", side_effect=self.canonical_standin()):
                    file = Library(self.home, game).file
                self.assertEqual(file, self.home / "libraries" / f"{library_key(canonical_path(self.root))}.json")
                self.assertEqual(file, Library(self.home, Game(self.root, VERSION)).file)
        self.assertEqual(library_module._lock_homes(SimpleNamespace(root=self.alias)),
                         [installation_lock_home(Game(self.root, VERSION)), library_module._lock_home(self.alias)])

    def test_lock_homes_include_the_older_spelling(self):
        game = Game(self.alias, VERSION)
        self.assertEqual(installation_lock_home(game), installation_lock_home(Game(self.root, VERSION)))
        self.assertEqual(library_module._lock_homes(game),
                         [installation_lock_home(game), library_module._lock_home(self.alias)])
        self.assertEqual(library_module._lock_homes(Game(self.root, VERSION)), [installation_lock_home(game)])


if __name__ == "__main__":
    unittest.main()
