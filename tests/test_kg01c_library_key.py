"""KG-01c (re-plan R1): the library key is frozen at the pre-KG-01c formula.

Game.find returns the canonical root, but the library file is still keyed by the folder as it was selected
(Game.selected = safe_path of the selection, plus `_forever_`), and desktop.json saves that same spelling, so a
restart opens the same collection. Moving collections to a canonical key is KG-01e
(test_kg01e_library_rekey): a collection that exists under the as-selected key is still the one opened until a
locked read moves it, so the restart cases here (a pending recovery, which never moves) are unchanged.

Real 8.3 cases use the synthetic long-named Forever layout under TEMP and skip without a distinct
GetShortPathNameW spelling. The restart regression also runs everywhere with a stand-in spelling: canonical_path
is patched to map a nonexistent alias folder onto the synthetic one. Nothing here touches a real WoW folder.
"""

from hashlib import sha256
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from addon_files import canonical_path, safe_path
from desktop_bridge import Desktop
from portable_steward import library as library_module
from portable_steward.library import Game, Library
from test_kg01c_installation_identity import VERSION, ForeverLayout

TOKEN = "c" * 32


def trunk_key(location):
    """The library file name an Addonwell before KG-01c used (179f9d6 Game.find + Library.__init__), verbatim."""
    root = safe_path(location)
    if root.name.casefold() != "_forever_":
        root = safe_path(root / "_forever_")
    return sha256(str(root).casefold().encode()).hexdigest() + ".json"


class KeyLayout(ForeverLayout):
    def setUp(self):
        self.make_layout()
        closed = patch.object(Game, "require_closed")
        closed.start()
        self.addCleanup(closed.stop)
        query = patch.object(library_module, "windows_query", return_value=VERSION + "\r\n")
        query.start()
        self.addCleanup(query.stop)

    def pending_library(self, home, location):
        """The collection an Addonwell before KG-01c left for a game chosen as `location`, with an interrupted
        change recorded (a crash between folder writes)."""
        file = home / "libraries" / trunk_key(location)
        file.parent.mkdir(parents=True, exist_ok=True)
        selected = location if location.name.casefold() == "_forever_" else location / "_forever_"
        file.write_text(json.dumps({"schema": 1, "packages": {}, "pending": {
            "token": TOKEN, "before": {}, "after": {}, "game": str(selected), "build": VERSION}}), encoding="utf-8")
        return file

    def restart_after_choosing(self, location):
        home = self.home / "desktop-home"
        before = self.pending_library(home, location)
        chosen = Desktop(home)
        chosen.choose_game(str(location))
        self.assertEqual(chosen.library.file, before)
        self.assertTrue(chosen.library.journal_pending())
        reopened = Desktop(home)
        self.assertEqual(reopened.installation_state, "connected")
        self.assertEqual(reopened.library.file, chosen.library.file)
        self.assertEqual(reopened.library.file.name, trunk_key(location))
        self.assertTrue(reopened.library.journal_pending())
        self.assertEqual(reopened.library.recovery_status()["pending"]["id"], TOKEN)
        self.assertTrue(reopened.snapshot()["pending"])
        return json.loads((home / "desktop.json").read_text(encoding="utf-8"))["game"]


class LibraryKeyTests(KeyLayout, unittest.TestCase):
    """Every platform."""

    def test_key_is_the_trunk_formula_for_either_folder(self):
        for location in (self.base, self.root):  # Without and with `_forever_`.
            with self.subTest(location=str(location)):
                game = self.find(location)
                self.assertEqual(game.root, canonical_path(self.root))
                self.assertEqual(Library(self.home, game).file.name, trunk_key(location))
        # A Game built from a root alone (the dashboard, an unavailable game) keys by that root, as before.
        self.assertEqual(Library(self.home, Game(self.root, VERSION)).file.name, trunk_key(self.root))

    def test_restart_after_choosing_opens_the_same_collection(self):
        self.assertEqual(self.restart_after_choosing(self.base), str(self.root))

    def test_restart_after_choosing_another_spelling_opens_the_same_collection(self):
        # Review 6 with a stand-in spelling: the folder chosen as `alias` canonicalizes to the synthetic root.
        alias = self.base.parent / "WORLDO~1"  # Never created.
        real = canonical_path

        def standin(path, **options):
            text = str(path)
            if text == str(alias) or text.startswith(str(alias) + "/") or text.startswith(str(alias) + "\\"):
                path = self.base / text[len(str(alias)) + 1:] if len(text) > len(str(alias)) else self.base
            return real(path, **options)

        with patch.object(library_module, "canonical_path", side_effect=standin):
            self.assertEqual(self.find(alias).root, canonical_path(self.root))
            saved = self.restart_after_choosing(alias)
        self.assertEqual(saved, str(alias / "_forever_"))  # desktop.json keeps the selected spelling.
        self.assertNotEqual(trunk_key(alias), trunk_key(self.base))

    def test_workspace_marker_naming_another_library_is_kept(self):
        library = Library(self.home, self.find(self.base))
        interface = library.game.addons.parent
        kept, other = interface / f".steward-{TOKEN}", self.home / "libraries" / ("e" * 64 + ".json")
        kept.mkdir()
        (kept / library_module.WORKSPACE_MARKER).write_text(
            json.dumps(library.workspace_owner(TOKEN) | {"library": str(other)}), encoding="utf-8")
        owned = interface / f".steward-{'d' * 32}"
        owned.mkdir()
        (owned / library_module.WORKSPACE_MARKER).write_text(json.dumps(library.workspace_owner("d" * 32)),
                                                             encoding="utf-8")
        notices = library.sweep_workspaces({"pending": None})
        self.assertTrue(kept.is_dir())
        self.assertFalse(owned.exists())
        self.assertEqual([(row["issue_kind"], row["workspace"]) for row in notices], [("workspace_kept", kept.name)])
        self.assertFalse(library.owns_workspace(library.workspace_owner(TOKEN) | {"library": str(other)}, TOKEN))


class ShortSpellingKeyTests(KeyLayout, unittest.TestCase):
    """Windows with 8.3 names only."""

    def test_key_is_the_trunk_formula_for_short_and_case_spellings(self):
        short_base, short_root = Path(self.short(self.base)), Path(self.short(self.root))
        spellings = [short_base, short_root, self.base.with_name(self.base.name.swapcase())]
        for location in spellings:
            if not location.exists():
                continue  # A case-sensitive folder: no case alias.
            with self.subTest(location=str(location)):
                game = self.find(location)
                self.assertEqual(game.root, canonical_path(self.root))
                # An 8.3 name for the _forever_ folder itself was never accepted before KG-01c (review 7): it
                # keys the canonical root. Every other spelling keeps the trunk formula as its as-selected key.
                expected = self.root if location == short_root else location
                self.assertEqual(Library(self.home, game)._selected_file().name, trunk_key(expected))
                # KG-01e: with no collection under that key, the collection opened is the canonical key's.
                self.assertEqual(Library(self.home, game).file.name, trunk_key(self.root))
        self.assertNotEqual(trunk_key(short_base), trunk_key(self.base))  # Still one as-selected key per spelling.

    def test_restart_after_choosing_the_short_spelling_opens_the_same_collection(self):
        # Review 6: choose the 8.3 spelling, record a pending recovery, restart: same file, still pending.
        short_base = Path(self.short(self.base))
        self.assertEqual(self.restart_after_choosing(short_base), str(short_base / "_forever_"))


class AliasLeafKeyTests(KeyLayout, unittest.TestCase):
    """Review 7 (Medium): a leaf that only canonicalizes to _forever_ (an 8.3 name) must not become
    "<alias>/_forever_" as the selected spelling. Simulated here with a canonicalizer that expands one alias."""

    def alias_find(self):
        alias = self.base / "_FORE~1"
        real = library_module.canonical_path

        def expand(location, **options):
            return real(self.root if Path(location) == alias else location, **options)

        with patch.object(library_module, "canonical_path", expand):
            return alias, self.find(alias)

    def test_alias_leaf_selects_the_canonical_root_not_a_nested_folder(self):
        alias, game = self.alias_find()
        self.assertEqual(game.root, canonical_path(self.root))
        self.assertEqual(game.selected, str(game.root))
        self.assertNotIn("_FORE~1", Library(self.home, game).file.name)
        self.assertEqual(Library(self.home, game).file.name, trunk_key(self.root))

    def test_alias_leaf_selection_survives_a_restart(self):
        alias = self.base / "_FORE~1"
        real = library_module.canonical_path

        def expand(location, **options):
            return real(self.root if Path(location) == alias else location, **options)

        home = self.home / "desktop-home"
        with patch.object(library_module, "canonical_path", expand):
            Desktop(home).choose_game(str(alias))
        saved = json.loads((home / "desktop.json").read_text(encoding="utf-8"))["game"]
        self.assertEqual(saved, str(canonical_path(self.root)))
        self.assertEqual(Desktop(home).installation_state, "connected")  # Game.find on the saved spelling works.


if __name__ == "__main__":
    unittest.main()
