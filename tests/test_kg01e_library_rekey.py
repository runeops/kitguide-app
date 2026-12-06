"""KG-01e: the library re-key migration (stamp, write-ahead marker, copy, switch, tombstone, retire).

One collection per installation under the key of its canonical root. Library.read(), only while this thread holds
the installation writer lock, stamps the collection with its canonical root, then moves a stamped collection kept
under another key (the folder as selected) to the canonical key. Nothing is deleted and nothing is merged.

Invariants (one family each): M1 pending or unreadable on either side moves nothing; M2 the old key is the truth
until `switched` (a crash injected at every step); M3 every step resumes and re-runs; M4 both exist: identical
retires the old, different holds; M5 lock busy moves nothing; M6 a KG-01c-era read() refuses the tombstone; M7
nothing outside `libraries/` is written; R2 tombstones do not hold, unstamped+pending still holds; M8 (re-plan,
review 3) after `switched` every old-identity file is spent or it holds, a canonical pending recovery defers.

Synthetic folders under TEMP only; never a real WoW folder. The other spelling is a stand-in (a nonexistent
folder name kept as Game.selected, as test_kg01c_collection_hold does), never a symlink. The real 8.3 case skips
without a distinct GetShortPathNameW spelling.
"""

from hashlib import sha256
import json
from pathlib import Path
import re
import sys
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from addon_files import StewardError, canonical_path, write_json
from addon_workflow import recovery_status
from desktop_bridge import Desktop
from feature_plan import locked
from portable_steward import library as library_module
from portable_steward.change_history import ChangeHistory
from portable_steward.library import (EPHEMERAL_SIBLINGS, LIBRARY_SIBLINGS, MIGRATED_SUFFIXES, Game, Library,
                                      Located, installation_guard, library_key)
from test_kg01c_installation_identity import VERSION
from test_kg01c_library_key import KeyLayout

TOOLS = Path(__file__).resolve().parents[1] / "tools"
KEY = "a" * 32
PACKAGES = {KEY: {"name": "Fixture", "source": "Local ZIP", "version": "1.0", "folders": {"Fixture": "b" * 64}}}
TOKEN = "c" * 32
HELD = "installation_changed"
DIFFER = "^Two Kitguide collection files are recorded for this game folder and they differ"


class Crash(Exception):
    """An injected interruption (not a StewardError or OSError, so nothing inside the migration absorbs it)."""


def tree(folder, *, skip=()):
    return {path.relative_to(folder).as_posix(): path.read_bytes() if path.is_file() else None
            for path in sorted(folder.rglob("*")) if path.relative_to(folder).parts[0] not in skip} \
        if folder.exists() else {}


def digest_tree(folder, *, skip=()):
    return sha256(repr(sorted(tree(folder, skip=skip).items())).encode()).hexdigest()


class RekeyLayout(KeyLayout):
    def setUp(self):
        super().setUp()
        self.libraries = self.home / "libraries"
        self.alias = self.base.parent / "WORLDO~1" / "_forever_"  # Never created: a stand-in spelling.

    # --- fixtures --------------------------------------------------------------------------------------------

    def game(self, selected=None):
        return Game(canonical_path(self.root), VERSION, str(selected) if selected is not None else None)

    @property
    def old(self):
        return self.libraries / f"{library_key(self.alias)}.json"

    @property
    def new(self):
        return self.libraries / f"{library_key(canonical_path(self.root))}.json"

    def write(self, path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(value if isinstance(value, bytes) else (json.dumps(value, indent=2) + "\n").encode())
        return path

    def collection(self, path, packages=PACKAGES, pending=None, **extra):
        return self.write(path, {"schema": 1, "packages": packages, "pending": pending, **extra})

    def siblings(self, path):
        """Every sibling the code keeps beside a collection, each with its own content."""
        contents = {
            ".protected.json": ["MyProject"],
            ".sources.json": {"Other": {"source": "https://github.com/example/other", "chosen_by": "user",
                                        "name": "Other"}},
            ".features.json": {"schema_version": 2, "features": {"Maps": {"owner": KEY}}},
            ".updates.json": {"items": {KEY: {"state": "Current"}}},
            ".last-update.json": {"action": "update", "state": "finished"},
            ".change-history.json": {"schema": 1, "installation": path.stem, "entries": []},
        }
        self.assertEqual(set(contents), set(LIBRARY_SIBLINGS))
        return {suffix: self.write(path.with_suffix(suffix), value).read_bytes() for suffix, value in contents.items()}

    def pending(self, game=None):
        return {"token": TOKEN, "before": {}, "after": {}, "game": str(game or self.root), "build": VERSION}

    # --- driving ---------------------------------------------------------------------------------------------

    def locked_read(self, library):
        with installation_guard(library.game):
            return library.read()

    def kg01c_read(self, path, game=None):
        """read() as a KG-01c-era build runs it on `path`: no locating, no migration, schema 1 required."""
        legacy = Library(self.home, game or self.game(self.alias))
        with patch.object(Library, "_locate", lambda library: Located(path, path, path, None)):
            return legacy.read()

    def assert_held(self, library, pattern=""):
        with self.assertRaisesRegex(StewardError, pattern) as caught:
            library.read()
        self.assertEqual(caught.exception.issue_kind, HELD)
        return str(caught.exception)

    def retired(self):
        folders = list((self.libraries / "retired").iterdir()) if (self.libraries / "retired").exists() else []
        return folders

    def assert_migrated(self, stamped, siblings):
        """The finished state of moving `self.old` (with `stamped` bytes and `siblings`) to `self.new`."""
        tombstone = json.loads(self.old.read_text(encoding="utf-8"))
        self.assertEqual({key: tombstone[key] for key in ("schema", "moved_to", "installation")},
                         {"schema": 2, "moved_to": self.new.name, "installation": str(canonical_path(self.root))})
        self.assertNotIn("packages", tombstone)
        self.assertNotIn("pending", tombstone)
        self.assertEqual(json.loads(self.new.read_bytes()), json.loads(stamped))
        for suffix, data in siblings.items():
            written = self.new.with_suffix(suffix).read_bytes()
            if suffix == ".change-history.json":
                self.assertEqual(json.loads(written), {**json.loads(data), "installation": self.new.stem})
            else:
                self.assertEqual(written, data, suffix)
            self.assertFalse(self.old.with_suffix(suffix).exists(), suffix)
        folder, = self.retired()
        self.assertRegex(folder.name, rf"^{self.old.stem}-[0-9a-f]{{32}}$")
        kept = {path.name: path.read_bytes() for path in folder.iterdir()}
        self.assertEqual(kept.pop(self.old.name), stamped)
        marker = json.loads(kept.pop(self.new.stem + ".migration.json"))
        self.assertEqual((marker["from"], marker["to"], marker["state"]), (self.old.name, self.new.name, "done"))
        self.assertEqual(kept, {self.old.with_suffix(suffix).name: data for suffix, data in siblings.items()})
        self.assertFalse(self.new.with_suffix(".migration.json").exists())
        self.assertEqual([path.name for path in self.libraries.rglob("*.tmp")], [])
        # Lock files carry no state: never migrated, never moved, never removed.
        for suffix in EPHEMERAL_SIBLINGS:
            self.assertFalse(self.new.with_suffix(suffix).exists(), suffix)

    def legacy_alias(self):
        """A collection Kitguide opened through the stand-in spelling left, with every sibling."""
        self.collection(self.old)
        return self.siblings(self.old)



class SiblingListTests(unittest.TestCase):
    def test_sibling_list_is_the_one_the_code_uses(self):
        found = set()
        for source in TOOLS.rglob("*.py"):
            found |= set(re.findall(r"\.file\.with_suffix\(\s*[\"'](\.[^\"']+)[\"']\s*\)", source.read_text(encoding="utf-8")))
        self.assertEqual(found, set(LIBRARY_SIBLINGS))
        # The two lock files beside them, derived the way their owners derive them.
        history = (TOOLS / "portable_steward" / "change_history.py").read_text(encoding="utf-8")
        self.assertIn('library.file.with_suffix(".change-history.json")', history)
        self.assertIn('self.path.with_suffix(".lock")', history)
        self.assertIn('path.with_suffix(".lock")', (TOOLS / "feature_plan.py").read_text(encoding="utf-8"))
        file = Path("x" * 64 + ".json")
        self.assertEqual({file.with_suffix(".change-history.json").with_suffix(".lock").name,
                          file.with_suffix(".features.json").with_suffix(".lock").name},
                         {file.with_suffix(suffix).name for suffix in EPHEMERAL_SIBLINGS})

    def test_every_sibling_write_is_bound(self):
        """KG-01f (S5): a write of any of these siblings outside Library.sibling() (or FeaturePlan.saving()) fails;
        the scan and its own checks are in test_kg01f_sibling_lock."""
        from test_kg01f_sibling_lock import sibling_write_violations
        self.assertEqual(sibling_write_violations(), [])


class StampTests(RekeyLayout, unittest.TestCase):
    def test_stamp_is_a_no_op_move_when_the_key_is_already_canonical(self):
        library = Library(self.home, self.find(self.base))
        self.assertEqual(library.file, self.new)
        self.collection(self.new)
        siblings = self.siblings(self.new)
        state = self.locked_read(library)
        self.assertEqual(state["installation"], str(canonical_path(self.root)))
        self.assertEqual(state["packages"], PACKAGES)
        self.assertEqual(sorted(path.name for path in self.libraries.iterdir()),
                         sorted([self.new.name, *(self.new.with_suffix(suffix).name for suffix in siblings)]))
        self.assertEqual({suffix: self.new.with_suffix(suffix).read_bytes() for suffix in siblings}, siblings)
        before = tree(self.libraries)
        self.assertEqual(self.locked_read(library), state)  # Idempotent.
        self.assertEqual(tree(self.libraries), before)

    def test_a_collection_this_build_writes_is_stamped_from_its_first_write(self):
        library = Library(self.home, self.find(self.base))
        with installation_guard(library.game):
            library._write({"schema": 1, "packages": {}, "pending": None})
        self.assertEqual(json.loads(self.new.read_bytes())["installation"], str(canonical_path(self.root)))
        library._write({"schema": 1, "packages": {}, "pending": self.pending()})
        self.assertNotIn("installation", json.loads(self.new.read_bytes()))  # M1: never stamped with pending.

    def test_unlocked_read_writes_nothing(self):
        self.legacy_alias()
        before = tree(self.libraries)
        library = Library(self.home, self.game(self.alias))
        self.assertEqual(library.file, self.old)
        self.assertEqual(library.read()["packages"], PACKAGES)
        self.assertEqual(tree(self.libraries), before)

    def test_unstamped_alias_is_never_touched(self):
        other = self.collection(self.old, packages={})
        before = other.read_bytes()
        library = Library(self.home, self.find(self.base))
        self.assertEqual(self.locked_read(library), {"schema": 1, "packages": {}, "pending": None})
        self.assertEqual(other.read_bytes(), before)
        self.assertEqual(library.file, self.new)
        self.assertFalse(self.retired())

    def test_a_stamp_for_another_game_folder_holds(self):
        elsewhere = self.long_root("KG01E other game ")
        self.collection(self.old, installation=str(elsewhere))
        before = tree(self.libraries)
        message = self.assert_held(Library(self.home, self.game(self.alias)), "is stamped for another game folder")
        self.assertIn(str(elsewhere), message)
        with self.assertRaises(StewardError):
            self.locked_read(Library(self.home, self.game(self.alias)))
        self.assertEqual(tree(self.libraries), before)


class MigrationTests(RekeyLayout, unittest.TestCase):
    def test_moves_the_collection_and_every_sibling_to_the_canonical_key(self):
        siblings = self.legacy_alias()
        library = Library(self.home, self.game(self.alias))
        state = self.locked_read(library)
        self.assertEqual(state["packages"], PACKAGES)
        self.assertEqual(library.file, self.new)
        stamped = (json.dumps({"schema": 1, "packages": PACKAGES, "pending": None,
                               "installation": str(canonical_path(self.root))}, indent=2) + "\n").encode()
        self.assert_migrated(stamped, siblings)
        self.assertIsNone(library.migration_notice)
        history = ChangeHistory(library)
        self.assertEqual(history.path, self.new.with_suffix(".change-history.json"))
        self.assertEqual(json.loads(history.path.read_bytes())["installation"], library.file.stem)
        # Both spellings open the same collection now, locked or not, and re-running changes nothing (M3).
        settled = tree(self.libraries)
        for game in (self.game(self.alias), self.find(self.base), self.game()):
            with self.subTest(selected=game.selected):
                reopened = Library(self.home, game)
                self.assertEqual(reopened.file, self.new)
                self.assertEqual(reopened.read(), state)
                self.assertEqual(self.locked_read(reopened), state)
        self.assertEqual(tree(self.libraries), settled)

    def test_writes_after_the_switch_go_to_the_canonical_file(self):
        self.legacy_alias()
        library = Library(self.home, self.game(self.alias))
        self.locked_read(library)
        tombstone = self.old.read_bytes()
        with installation_guard(library.game):
            library.save_source(KEY, {"url": "https://github.com/example/fixture"})
        self.assertEqual(json.loads(self.new.read_bytes())["packages"][KEY]["update_source"],
                         {"url": "https://github.com/example/fixture"})
        self.assertEqual(self.old.read_bytes(), tombstone)

    def test_restart_after_choosing_the_other_spelling_sees_the_same_packages(self):
        home = self.home
        real = canonical_path
        alias_base = self.alias.parent

        def standin(path, **options):
            text = str(path)
            if text == str(alias_base) or text.startswith(str(alias_base) + "/") or text.startswith(str(alias_base) + "\\"):
                path = self.base / text[len(str(alias_base)) + 1:] if len(text) > len(str(alias_base)) else self.base
            return real(path, **options)

        self.legacy_alias()
        with patch.object(library_module, "canonical_path", side_effect=standin):
            chosen = Desktop(home)
            chosen.choose_game(str(alias_base))
            self.assertEqual(chosen.library.file, self.old)  # Before any locked read: the old key is the truth.
            recovery_status(chosen.library)                  # The first locked read moves it.
            self.assertEqual(chosen.library.file, self.new)
            self.assertEqual(json.loads((home / "desktop.json").read_text(encoding="utf-8"))["game"],
                             str(self.alias))            # desktop.json keeps the selected spelling.
            reopened = Desktop(home)
            self.assertEqual(reopened.installation_state, "connected")
            self.assertEqual(reopened.library.file, self.new)
            self.assertEqual(reopened.library.read()["packages"], PACKAGES)
            self.assertEqual(recovery_status(reopened.library)["pending"], None)

    def test_kg01c_era_read_refuses_the_tombstone_instead_of_opening_empty(self):
        self.legacy_alias()
        self.assertEqual(self.kg01c_read(self.old)["packages"], PACKAGES)  # Before: the old build reads it.
        self.locked_read(Library(self.home, self.game(self.alias)))
        with self.assertRaisesRegex(StewardError, "^The local addon library is unreadable"):
            self.kg01c_read(self.old)
        # A KG-01c-era R2 scan does not hold on it either: a tombstone records no pending recovery.
        self.assertFalse(Library._records_pending(self.old))

    def test_nothing_outside_libraries_is_written(self):
        self.legacy_alias()
        before = digest_tree(self.home, skip=("libraries",)), digest_tree(self.base)
        self.locked_read(Library(self.home, self.game(self.alias)))
        self.assertTrue(self.retired())
        self.assertEqual((digest_tree(self.home, skip=("libraries",)), digest_tree(self.base)), before)

    def test_a_stamped_collection_under_a_third_key_is_retired_when_identical(self):
        self.collection(self.new, installation=str(canonical_path(self.root)))
        third = self.collection(self.libraries / ("e" * 64 + ".json"), installation=str(self.root))
        stamped = third.read_bytes()
        library = Library(self.home, self.find(self.base))
        self.assertEqual(self.locked_read(library)["packages"], PACKAGES)
        self.assertEqual(json.loads(third.read_bytes())["moved_to"], self.new.name)
        folder, = self.retired()
        self.assertEqual((folder / third.name).read_bytes(), stamped)


class HoldTests(RekeyLayout, unittest.TestCase):
    """M1, M4 and R2."""

    def test_pending_or_unreadable_on_either_side_moves_nothing(self):
        cases = {
            "old pending": lambda: self.collection(self.old, pending=self.pending()),
            "old pending, stamped": lambda: self.collection(self.old, pending=self.pending(),
                                                            installation=str(canonical_path(self.root))),
            "old unreadable": lambda: self.write(self.old, b"{not json"),
            "canonical pending": lambda: (self.collection(self.old, installation=str(canonical_path(self.root))),
                                          self.collection(self.new, pending=self.pending())),
            "canonical unreadable": lambda: (self.collection(self.old, installation=str(canonical_path(self.root))),
                                             self.write(self.new, b"\xff{")),
        }
        for label, make in cases.items():
            with self.subTest(label):
                self.make_layout()
                self.libraries, self.alias = self.home / "libraries", self.base.parent / "WORLDO~1" / "_forever_"
                make()
                before = tree(self.libraries)
                library = Library(self.home, self.game(self.alias))
                try:
                    state = self.locked_read(library)
                except (StewardError, ValueError):
                    pass  # R2, or an unreadable file refused as before KG-01e.
                else:
                    self.assertEqual(state["pending"]["token"], TOKEN)
                self.assertEqual(tree(self.libraries), before)
                self.assertFalse(self.retired())

    def test_both_exist_identical_retires_the_old(self):
        self.collection(self.old)
        self.collection(self.new)
        library = Library(self.home, self.game(self.alias))
        self.assertEqual(library.file, self.old)
        self.assertEqual(self.locked_read(library)["packages"], PACKAGES)
        self.assertEqual(library.file, self.new)
        self.assertEqual(json.loads(self.old.read_bytes())["moved_to"], self.new.name)
        folder, = self.retired()
        self.assertEqual(json.loads((folder / self.old.name).read_bytes())["packages"], PACKAGES)

    def test_both_exist_different_holds_and_never_merges(self):
        self.collection(self.old)
        self.collection(self.new, packages={})
        before = tree(self.libraries)
        library = Library(self.home, self.game(self.alias))
        self.assertIn(self.old.name, self.assert_held(library, DIFFER))
        with self.assertRaisesRegex(StewardError, DIFFER):
            self.locked_read(library)
        self.assertTrue(library.journal_pending())
        # The old file is unstamped (the hold came before any stamp), so the canonical spelling leaves it alone.
        self.assertEqual(self.locked_read(Library(self.home, self.find(self.base)))["packages"], {})
        self.assertEqual({name: data for name, data in tree(self.libraries).items() if name != self.new.name},
                         {name: data for name, data in before.items() if name != self.new.name})
        # Once the old file is stamped as this installation's, both spellings hold.
        self.collection(self.old, installation=str(canonical_path(self.root)))
        before = tree(self.libraries)
        for game in (self.game(self.alias), self.find(self.base)):
            with self.subTest(selected=game.selected):
                library = Library(self.home, game)
                self.assertIn(self.old.name, self.assert_held(library, DIFFER))
                with self.assertRaisesRegex(StewardError, DIFFER):
                    self.locked_read(library)
        self.assertEqual(tree(self.libraries), before)

    def test_a_differing_sibling_holds_and_nothing_is_overwritten(self):
        self.collection(self.old, installation=str(canonical_path(self.root)))
        self.collection(self.new, installation=str(canonical_path(self.root)))
        self.write(self.old.with_suffix(".protected.json"), ["Mine"])
        theirs = self.write(self.new.with_suffix(".protected.json"), ["Theirs"]).read_bytes()
        library = Library(self.home, self.game(self.alias))
        with self.assertRaisesRegex(StewardError, DIFFER) as caught:
            self.locked_read(library)
        self.assertEqual(caught.exception.issue_kind, HELD)
        self.assertEqual(self.new.with_suffix(".protected.json").read_bytes(), theirs)
        self.assertEqual(json.loads(self.old.read_bytes())["schema"], 1)
        self.assertFalse(self.new.with_suffix(".migration.json").exists())
        self.assertFalse(self.retired())

    def test_tombstones_do_not_hold_and_unstamped_pending_still_holds(self):
        self.legacy_alias()
        library = Library(self.home, self.game(self.alias))
        self.locked_read(library)
        self.assertEqual(Library(self.home, self.find(self.base)).read()["packages"], PACKAGES)
        other = self.collection(self.libraries / ("e" * 64 + ".json"), packages={}, pending=self.pending())
        self.assertIn(other.name, self.assert_held(Library(self.home, self.find(self.base)),
                                                   "^An interrupted change is recorded in another Kitguide"))

    def test_a_moved_collection_that_is_missing_holds_instead_of_opening_empty(self):
        self.legacy_alias()
        self.locked_read(Library(self.home, self.game(self.alias)))
        moved = self.new.rename(self.home / "moved-away.json")
        before = tree(self.libraries)
        for game in (self.game(self.alias), self.find(self.base)):
            with self.subTest(selected=game.selected):
                library = Library(self.home, game)
                self.assertIn(self.new.name, self.assert_held(library, "was moved from"))
                with self.assertRaises(StewardError):
                    self.locked_read(library)
        self.assertEqual(tree(self.libraries), before)
        self.assertTrue(moved.exists())


    def test_a_collection_read_refuses_is_never_stamped_or_moved(self):
        """M1: what read() refuses (invalid addon or recovery records) counts as unreadable, so nothing is written."""
        stamp = str(canonical_path(self.root))
        bad_package = {"bad": {"name": "Fixture"}}
        bad_pending = {"token": "not a token", "before": {}, "after": {}}
        cases = {
            "invalid packages, no pending": ({"packages": bad_package}, "invalid addon record"),
            "invalid packages, no pending, stamped": ({"packages": bad_package, "installation": stamp},
                                                      "invalid addon record"),
            "invalid recovery record": ({"pending": bad_pending}, "invalid recovery record"),
        }
        for label, (fields, message) in cases.items():
            with self.subTest(label):
                self.make_layout()
                self.libraries, self.alias = self.home / "libraries", self.base.parent / "WORLDO~1" / "_forever_"
                self.siblings(self.old)
                self.collection(self.old, **fields)
                original = self.old.read_bytes()
                before = tree(self.libraries)
                for library in (Library(self.home, self.game(self.alias)), Library(self.home, self.game(self.alias))):
                    with self.assertRaisesRegex(StewardError, message):
                        self.locked_read(library)
                    self.assertEqual(library.file, self.old)
                self.assertEqual(self.old.read_bytes(), original)  # Byte-identical: not stamped, not tombstoned.
                self.assertEqual(tree(self.libraries), before)
                self.assertFalse(self.new.exists())
                self.assertFalse(self.new.with_suffix(".migration.json").exists())
                self.assertFalse(self.retired())

    def test_an_invalid_canonical_file_stops_the_stamp_on_the_other_side_too(self):
        self.collection(self.old)
        self.collection(self.new, packages={"bad": {}})  # No pending: R2 does not hold on it.
        before = tree(self.libraries)
        library = Library(self.home, self.game(self.alias))
        self.assertEqual(self.locked_read(library)["packages"], PACKAGES)
        self.assertEqual(library.file, self.old)
        self.assertEqual(tree(self.libraries), before)  # The old file is not even stamped.
        self.assertFalse(self.retired())

    def test_an_invalid_collection_stamped_for_this_game_under_another_key_holds_instead_of_opening_empty(self):
        third = self.collection(self.libraries / ("e" * 64 + ".json"), packages={"bad": {}},
                                installation=str(canonical_path(self.root)))
        before = tree(self.libraries)
        library = Library(self.home, self.find(self.base))
        self.assertIn(third.name, self.assert_held(library, "cannot be read"))
        with self.assertRaises(StewardError):
            self.locked_read(library)
        self.assertEqual(tree(self.libraries), before)

class LockTests(RekeyLayout, unittest.TestCase):
    """M5."""

    def test_lock_busy_nothing_moves(self):
        self.legacy_alias()
        before = tree(self.libraries)
        real = library_module.exclusive

        def busy(home, *, filename="writer.lock"):
            if filename == "writer.lock":
                raise StewardError("Steward is already open for this Windows account.")
            return real(home, filename=filename)

        library = Library(self.home, self.game(self.alias))
        with patch.object(library_module, "exclusive", busy):
            with self.assertRaisesRegex(StewardError, "already open"):
                recovery_status(library)
            with self.assertRaisesRegex(StewardError, "already open"):
                self.locked_read(library)
        self.assertEqual(library.read()["packages"], PACKAGES)  # A reader without the lock moves nothing.
        self.assertEqual(tree(self.libraries), before)

    def test_another_thread_holding_the_lock_does_not_let_this_one_move(self):
        self.legacy_alias()
        before = tree(self.libraries)
        library = Library(self.home, self.game(self.alias))
        entered, release = threading.Event(), threading.Event()

        def holder():
            with installation_guard(library.game):
                entered.set()
                release.wait(10)

        thread = threading.Thread(target=holder)
        thread.start()
        try:
            self.assertTrue(entered.wait(10))
            self.assertEqual(library.read()["packages"], PACKAGES)
        finally:
            release.set()
            thread.join(10)
        self.assertEqual(tree(self.libraries), before)

    def test_a_sibling_writer_saving_moves_nothing_until_it_is_done(self):
        self.legacy_alias()
        library = Library(self.home, self.game(self.alias))
        with locked(self.old.with_suffix(".features.json")):
            self.assertEqual(self.locked_read(library)["packages"], PACKAGES)
            self.assertIn("another window is saving", library.migration_notice)
        self.assertEqual(library.file, self.old)
        self.assertFalse(self.new.exists())
        self.assertFalse(self.new.with_suffix(".migration.json").exists())
        self.assertEqual(json.loads(self.old.read_bytes())["schema"], 1)
        self.locked_read(library)
        self.assertEqual(library.file, self.new)


class CrashTests(RekeyLayout, unittest.TestCase):
    """M2 and M3: an interruption at every step, then a restart, then a resume, then a re-run."""

    def crashing(self, at):
        library = Library(self.home, self.game(self.alias))
        seen = []

        def checkpoint(point):
            seen.append(point)
            if (point, seen.count(point)) == at:
                raise Crash(point)

        library.checkpoint = checkpoint
        return library, seen

    def steps(self):
        self.legacy_alias()
        library, seen = self.crashing(None)
        self.locked_read(library)
        return [(point, seen[:index + 1].count(point)) for index, point in enumerate(seen)]

    def test_every_step_is_interruptible_resumable_and_idempotent(self):
        steps = self.steps()
        self.assertEqual([point for point, _ in steps],
                         ["migration_stamped", "migration_planned", *["migration_copied"] * 7, "migration_switched",
                          "migration_tombstoned", *["migration_retired"] * 6, "migration_done"])
        for at in steps:
            with self.subTest(at=at):
                self.make_layout()
                self.libraries, self.alias = self.home / "libraries", self.base.parent / "WORLDO~1" / "_forever_"
                siblings = self.legacy_alias()
                library, _ = self.crashing(at)
                with self.assertRaises(Crash):
                    self.locked_read(library)
                # No half-written file after the interruption.
                self.assertEqual([path.name for path in self.libraries.rglob("*.tmp")], [])
                switched = at[0] not in ("migration_stamped", "migration_planned", "migration_copied")
                # Restart: the old key is the truth until `switched` (M2), the canonical one after.
                restarted = Library(self.home, self.game(self.alias))
                self.assertEqual(restarted.file, self.new if switched else self.old)
                self.assertEqual(restarted.read()["packages"], PACKAGES)
                self.assertEqual(Library(self.home, self.find(self.base)).read()["packages"], PACKAGES)
                tombstoned = switched and at[0] != "migration_switched"
                if tombstoned:
                    with self.assertRaisesRegex(StewardError, "unreadable"):
                        self.kg01c_read(self.old)
                else:
                    self.assertEqual(self.kg01c_read(self.old)["packages"], PACKAGES)
                stamped_bytes = (json.dumps(
                    {"schema": 1, "packages": PACKAGES, "pending": None,
                     "installation": str(canonical_path(self.root))}, indent=2) + "\n").encode()
                # Resume (M3), from the restarted session.
                self.assertEqual(self.locked_read(restarted)["packages"], PACKAGES)
                self.assertEqual(restarted.file, self.new)
                self.assert_migrated(stamped_bytes, siblings)
                settled = tree(self.libraries)
                self.assertEqual(self.locked_read(Library(self.home, self.game(self.alias)))["packages"], PACKAGES)
                self.assertEqual(tree(self.libraries), settled)

    def test_a_crash_while_planned_then_an_older_build_writing_the_old_file_is_planned_again(self):
        siblings = self.legacy_alias()
        library, _ = self.crashing(("migration_copied", 7))  # The collection JSON was copied; not switched.
        with self.assertRaises(Crash):
            self.locked_read(library)
        self.assertTrue(self.new.exists())
        # The old key is still the truth: an older build changes it there.
        changed = {KEY: {**PACKAGES[KEY], "version": "2.0"}}
        self.collection(self.old, packages=changed, installation=str(canonical_path(self.root)))
        stamped = self.old.read_bytes()
        restarted = Library(self.home, self.game(self.alias))
        self.assertEqual(restarted.read()["packages"], changed)
        self.assertEqual(self.locked_read(restarted)["packages"], changed)
        self.assert_migrated(stamped, siblings)

    def test_a_crash_while_planned_then_a_recovery_recorded_moves_nothing(self):
        self.legacy_alias()
        library, _ = self.crashing(("migration_copied", 3))
        with self.assertRaises(Crash):
            self.locked_read(library)
        self.collection(self.old, pending=self.pending(), installation=str(canonical_path(self.root)))
        before = tree(self.libraries)
        restarted = Library(self.home, self.game(self.alias))
        self.assertEqual(self.locked_read(restarted)["pending"]["token"], TOKEN)
        self.assertEqual(restarted.file, self.old)
        self.assertIn("records an interrupted change", restarted.migration_notice)
        self.assertEqual({name: data for name, data in tree(self.libraries).items() if not name.endswith(".lock")
                          and ".lock/" not in name}, {name: data for name, data in before.items()
                                                      if not name.endswith(".lock") and ".lock/" not in name})

    def test_a_copy_that_fails_verification_never_switches(self):
        self.legacy_alias()
        real = library_module.durable_write_bytes
        damaged = self.new.with_suffix(".protected.json")

        def damaging(path, data):
            real(path, b'["Damaged"]\n' if Path(path) == damaged else data)

        library = Library(self.home, self.game(self.alias))
        with patch.object(library_module, "durable_write_bytes", damaging):
            self.assertEqual(self.locked_read(library)["packages"], PACKAGES)
        self.assertIn("could not be verified", library.migration_notice)
        self.assertEqual(library.file, self.old)
        self.assertEqual(json.loads(self.new.with_suffix(".migration.json").read_bytes())["state"], "planned")
        self.assertEqual(json.loads(self.old.read_bytes())["schema"], 1)
        self.assertEqual(Library(self.home, self.game(self.alias)).file, self.old)
        # The damaged file is not provably this move's copy, so it is never overwritten: the next locked read holds.
        with self.assertRaisesRegex(StewardError, DIFFER):
            self.locked_read(Library(self.home, self.game(self.alias)))
        self.assertEqual(json.loads(self.old.read_bytes())["schema"], 1)

    def switched_then(self, damage):
        """Interrupted right after the switch; then `damage` is done to the canonical file before the resume."""
        self.legacy_alias()
        library, _ = self.crashing(("migration_switched", 1))
        with self.assertRaises(Crash):
            self.locked_read(library)
        original = self.old.read_bytes()
        self.assertEqual(json.loads(original)["schema"], 1)  # Not tombstoned yet.
        damage()
        return original

    def assert_switched_target_holds(self, original):
        before = tree(self.libraries)
        for game in (self.game(self.alias), self.find(self.base)):
            with self.subTest(selected=game.selected):
                restarted = Library(self.home, game)
                self.assertIn(self.new.name, self.assert_held(restarted, "was being moved from"))
                with self.assertRaisesRegex(StewardError, "was being moved from") as caught:
                    self.locked_read(restarted)
                self.assertEqual(caught.exception.issue_kind, HELD)
        # The step itself refuses too, whoever reaches it: no tombstone, no retired copy, nothing written.
        marker = json.loads(self.new.with_suffix(".migration.json").read_bytes())
        self.assertEqual(marker["state"], "switched")
        library = Library(self.home, self.game(self.alias))
        with installation_guard(library.game), self.assertRaisesRegex(StewardError, "was being moved from") as caught:
            library._run(marker, self.old, self.new)
        self.assertEqual(caught.exception.issue_kind, HELD)
        self.assertEqual(tree(self.libraries), before)
        self.assertEqual(self.old.read_bytes(), original)
        self.assertEqual(json.loads(original)["packages"], PACKAGES)  # The intact old collection, untouched.
        self.assertFalse(self.retired())

    def test_a_switched_move_whose_canonical_file_is_missing_holds_and_tombstones_nothing(self):
        moved = self.home / "moved-away.json"
        original = self.switched_then(lambda: self.new.rename(moved))
        self.assert_switched_target_holds(original)
        self.assertFalse(self.new.exists())
        self.assertEqual(self.kg01c_read(self.old)["packages"], PACKAGES)  # An older build still reads it.
        # Put back, the move finishes.
        moved.rename(self.new)
        self.assertEqual(self.locked_read(Library(self.home, self.game(self.alias)))["packages"], PACKAGES)
        self.assertEqual(json.loads(self.old.read_bytes())["moved_to"], self.new.name)

    def test_a_switched_move_whose_canonical_file_is_unreadable_holds_and_tombstones_nothing(self):
        cases = {
            "not JSON": b"{not json",
            "invalid packages": {"schema": 1, "packages": {"bad": {}}, "pending": None},
            "stamped for another game folder": {"schema": 1, "packages": PACKAGES, "pending": None,
                                                "installation": str(self.root.parent / "elsewhere")},
        }
        for label, content in cases.items():
            with self.subTest(label):
                self.make_layout()
                self.libraries, self.alias = self.home / "libraries", self.base.parent / "WORLDO~1" / "_forever_"
                original = self.switched_then(lambda: self.write(self.new, content))
                self.assert_switched_target_holds(original)

    # --- Fixup 2 (review 2) ---------------------------------------------------------------------------------

    def planned_then(self, damage):
        """Interrupted while `planned`, after the collection JSON was copied (the canonical file holds a readable
        copy); then `damage` is done to the old (source) file before the restart."""
        self.legacy_alias()
        library, _ = self.crashing(("migration_copied", 7))
        with self.assertRaises(Crash):
            self.locked_read(library)
        self.assertEqual(json.loads(self.new.with_suffix(".migration.json").read_bytes())["state"], "planned")
        copy = self.new.read_bytes()
        self.assertEqual(json.loads(copy)["packages"], PACKAGES)
        original = self.old.read_bytes()
        damage()
        return original, copy

    def assert_planned_source_holds(self, copy):
        before = tree(self.libraries)
        for game in (self.game(self.alias), self.find(self.base)):
            with self.subTest(selected=game.selected):
                restarted = Library(self.home, game)
                self.assertIn(self.old.name, self.assert_held(restarted, "was being moved from"))  # Lockless.
                with self.assertRaisesRegex(StewardError, "was being moved from") as caught:
                    self.locked_read(restarted)
                self.assertEqual(caught.exception.issue_kind, HELD)
        # The resume step refuses too, whoever reaches it: the earlier plan's copy is never replaced.
        library = Library(self.home, self.game(self.alias))
        located = Located(self.old, self.old, self.new, str(canonical_path(self.root)),
                          marker=json.loads(self.new.with_suffix(".migration.json").read_bytes()))
        with installation_guard(library.game), self.assertRaisesRegex(StewardError, "was being moved from") as caught:
            library._resume(located)
        self.assertEqual(caught.exception.issue_kind, HELD)
        self.assertEqual(tree(self.libraries), before)
        self.assertEqual(self.new.read_bytes(), copy)  # The canonical copy, byte-identical.
        self.assertEqual(json.loads(self.new.with_suffix(".migration.json").read_bytes())["state"], "planned")
        self.assertFalse(self.retired())

    def test_a_planned_move_whose_source_is_missing_holds_and_never_opens_empty(self):
        moved = self.home / "moved-away.json"
        original, copy = self.planned_then(lambda: self.old.rename(moved))
        self.assert_planned_source_holds(copy)
        self.assertFalse(self.old.exists())  # Not recreated, not tombstoned.
        # Put back, the move finishes.
        moved.rename(self.old)
        restarted = Library(self.home, self.game(self.alias))
        self.assertEqual(restarted.read()["packages"], PACKAGES)
        self.assertEqual(self.locked_read(restarted)["packages"], PACKAGES)
        self.assertEqual(restarted.file, self.new)
        self.assertEqual(json.loads(self.old.read_bytes())["moved_to"], self.new.name)
        folder, = self.retired()
        self.assertEqual((folder / self.old.name).read_bytes(), original)

    def test_a_planned_move_whose_source_is_unreadable_holds_and_never_opens_empty(self):
        cases = {
            "not JSON": b"{not json",
            "invalid packages": {"schema": 1, "packages": {"bad": {}}, "pending": None,
                                 "installation": str(self.root)},
            "stamped for another game folder": {"schema": 1, "packages": PACKAGES, "pending": None,
                                                "installation": str(self.root.parent / "elsewhere")},
        }
        for label, content in cases.items():
            with self.subTest(label):
                self.make_layout()
                self.libraries, self.alias = self.home / "libraries", self.base.parent / "WORLDO~1" / "_forever_"
                original, copy = self.planned_then(lambda: self.write(self.old, content))
                damaged = self.old.read_bytes()
                self.assert_planned_source_holds(copy)
                self.assertEqual(self.old.read_bytes(), damaged)  # Byte-identical: never stamped or tombstoned.
                # Restored, the move finishes.
                self.write(self.old, original)
                self.assertEqual(self.locked_read(Library(self.home, self.game(self.alias)))["packages"], PACKAGES)
                self.assertEqual(json.loads(self.old.read_bytes())["moved_to"], self.new.name)
                self.assertEqual(json.loads(self.new.read_bytes())["packages"], PACKAGES)

    def assert_switched_source_holds(self, pattern, old_bytes, new_bytes):
        before = tree(self.libraries)
        for game in (self.game(self.alias), self.find(self.base)):
            with self.subTest(selected=game.selected):
                restarted = Library(self.home, game)
                self.assertIn(self.old.name, self.assert_held(restarted, pattern))  # Lockless.
                with self.assertRaisesRegex(StewardError, pattern) as caught:
                    self.locked_read(restarted)
                self.assertEqual(caught.exception.issue_kind, HELD)
        marker = json.loads(self.new.with_suffix(".migration.json").read_bytes())
        self.assertEqual(marker["state"], "switched")
        library = Library(self.home, self.game(self.alias))
        with installation_guard(library.game), self.assertRaisesRegex(StewardError, pattern) as caught:
            library._run(marker, self.old, self.new)
        self.assertEqual(caught.exception.issue_kind, HELD)
        self.assertEqual(tree(self.libraries), before)
        self.assertEqual(self.old.read_bytes(), old_bytes)
        self.assertEqual(self.new.read_bytes(), new_bytes)
        self.assertFalse(self.retired())

    def test_a_change_written_to_the_old_file_after_the_switch_holds_and_is_never_tombstoned(self):
        changed = {KEY: {**PACKAGES[KEY], "version": "2.0"}}
        self.switched_then(lambda: self.collection(self.old, packages=changed,
                                                   installation=str(canonical_path(self.root))))
        written, canonical = self.old.read_bytes(), self.new.read_bytes()
        self.assertEqual(self.kg01c_read(self.old)["packages"], changed)  # An older build wrote and reads it.
        self.assert_switched_source_holds(DIFFER, written, canonical)
        self.assertEqual(json.loads(self.new.read_bytes())["packages"], PACKAGES)

    def test_an_old_file_unreadable_after_the_switch_holds_and_is_never_overwritten(self):
        cases = {
            "not JSON": b"{not json",
            "invalid packages": {"schema": 1, "packages": {"bad": {}}, "pending": None},
            "a tombstone for another file": {"schema": 2, "moved_to": "e" * 64 + ".json"},
        }
        for label, content in cases.items():
            with self.subTest(label):
                self.make_layout()
                self.libraries, self.alias = self.home / "libraries", self.base.parent / "WORLDO~1" / "_forever_"
                self.switched_then(lambda: self.write(self.old, content))
                self.assert_switched_source_holds("cannot be read", self.old.read_bytes(), self.new.read_bytes())

    def test_an_old_file_matching_the_canonical_one_after_the_switch_still_tombstones(self):
        cases = {
            "unstamped": lambda: self.collection(self.old),
            "stamped, written differently": lambda: self.write(self.old, json.dumps(
                {"installation": str(canonical_path(self.root)), "pending": None, "packages": PACKAGES,
                 "schema": 1}).encode()),
        }
        for label, rewrite in cases.items():
            with self.subTest(label):
                self.make_layout()
                self.libraries, self.alias = self.home / "libraries", self.base.parent / "WORLDO~1" / "_forever_"
                siblings = self.legacy_alias()
                library, _ = self.crashing(("migration_switched", 1))
                with self.assertRaises(Crash):
                    self.locked_read(library)
                canonical = self.new.read_bytes()
                rewrite()
                rewritten = self.old.read_bytes()
                restarted = Library(self.home, self.game(self.alias))
                self.assertEqual(restarted.read()["packages"], PACKAGES)
                self.assertEqual(self.locked_read(restarted)["packages"], PACKAGES)
                self.assertEqual(self.new.read_bytes(), canonical)
                for suffix in siblings:
                    self.assertFalse(self.old.with_suffix(suffix).exists(), suffix)  # Retired, as in every move.
                folder, = self.retired()
                self.assertEqual((folder / self.old.name).read_bytes(), rewritten)  # Kept, not merged.
                self.assertEqual(json.loads(self.old.read_bytes())["moved_to"], self.new.name)
                self.assertEqual(json.loads((folder / (self.new.stem + ".migration.json")).read_bytes())["state"],
                                 "done")

    def test_a_canonical_file_changed_after_the_switch_still_tombstones_an_unchanged_old_file(self):
        """After `switched` the canonical file is the truth and may be written before the tombstone (a resume that
        found a sibling writer busy). The old file is still the move's own copied bytes: it is tombstoned."""
        changed = {KEY: {**PACKAGES[KEY], "version": "2.0"}}
        original = self.switched_then(lambda: self.collection(self.new, packages=changed,
                                                              installation=str(canonical_path(self.root))))
        restarted = Library(self.home, self.game(self.alias))
        self.assertEqual(restarted.read()["packages"], changed)
        self.assertEqual(self.locked_read(restarted)["packages"], changed)
        self.assertEqual(json.loads(self.old.read_bytes())["moved_to"], self.new.name)
        folder, = self.retired()
        self.assertEqual((folder / self.old.name).read_bytes(), original)

    def test_an_unreadable_marker_holds(self):
        self.legacy_alias()
        library, _ = self.crashing(("migration_planned", 1))
        with self.assertRaises(Crash):
            self.locked_read(library)
        self.write(self.new.with_suffix(".migration.json"), b"{not json")
        self.assert_held(Library(self.home, self.game(self.alias)), "An unfinished move")

    # --- Re-plan (review 3): the finish gate ------------------------------------------------------------------
    # After `switched`, a file at the old name or in this move's retired folder is spent only if it is the bytes
    # the marker recorded or has the canonical content; every canonical file the marker names must be readable.
    # Anything unspent holds (M8: one family per row of the state table). A pending recovery in the canonical file
    # defers: no transition, read() returns it, never a hold.

    POST_SWITCH = (("migration_switched", 1), ("migration_tombstoned", 1),
                   *(("migration_retired", count) for count in range(1, 7)), ("migration_done", 1))

    def fresh(self):
        self.make_layout()
        self.libraries, self.alias = self.home / "libraries", self.base.parent / "WORLDO~1" / "_forever_"

    def crashed_at(self, at, *, drop=()):
        """A move of the legacy alias (without the `drop` siblings) interrupted at `at`; returns its siblings."""
        siblings = self.legacy_alias()
        for suffix in drop:
            self.old.with_suffix(suffix).unlink()
            siblings.pop(suffix)
        library, _ = self.crashing(at)
        with self.assertRaises(Crash):
            self.locked_read(library)
        return siblings

    def marker(self):
        return json.loads(self.new.with_suffix(".migration.json").read_bytes())

    def assert_gate_holds(self, pattern, *names):
        """Lockless reads (both spellings) and locked reads hold, naming `names`; _run refuses; nothing is written."""
        before, marker = tree(self.libraries), self.marker()
        for game in (self.game(self.alias), self.find(self.base)):
            with self.subTest(selected=game.selected):
                library = Library(self.home, game)
                message = self.assert_held(library, pattern)
                for name in names:
                    self.assertIn(name, message)
                with self.assertRaisesRegex(StewardError, pattern) as caught:
                    self.locked_read(library)
                self.assertEqual(caught.exception.issue_kind, HELD)
        library = Library(self.home, self.game(self.alias))
        with installation_guard(library.game), self.assertRaisesRegex(StewardError, pattern) as caught:
            library._run(marker, self.old, self.new)
        self.assertEqual(caught.exception.issue_kind, HELD)
        self.assertEqual(tree(self.libraries), before)
        self.assertEqual(self.marker(), marker)

    def assert_finished(self, *, tombstone=True):
        library = Library(self.home, self.game(self.alias))
        self.assertEqual(self.locked_read(library)["packages"], PACKAGES)
        self.assertEqual(library.file, self.new)
        self.assertFalse(self.new.with_suffix(".migration.json").exists())
        folder, = self.retired()
        self.assertEqual(json.loads((folder / (self.new.stem + ".migration.json")).read_bytes())["state"], "done")
        if tombstone:
            self.assertEqual(json.loads(self.old.read_bytes())["moved_to"], self.new.name)
        return folder

    def test_an_old_sibling_changed_after_the_switch_holds_at_every_step_until_moved_away_or_copied_over(self):
        """Review 3 High: a save at the old name after the switch (a plan bound to the old path) is never retired."""
        for suffix in LIBRARY_SIBLINGS:
            for at in self.POST_SWITCH:
                for resolve in ("moved away", "copied over the canonical sibling"):
                    with self.subTest(suffix=suffix, at=at, resolve=resolve):
                        self.fresh()
                        self.crashed_at(at)
                        old, canonical = self.old.with_suffix(suffix), self.new.with_suffix(suffix)
                        changed = self.write(old, {"saved after the switch": suffix}).read_bytes()
                        self.assert_gate_holds(DIFFER, old.name, canonical.name)
                        self.assertEqual(old.read_bytes(), changed)
                        if resolve == "moved away":
                            old.rename(self.home / "kept.json")
                            self.assert_finished()
                            self.assertEqual((self.home / "kept.json").read_bytes(), changed)
                        else:
                            self.write(canonical, changed)
                            self.assert_finished()
                            self.assertEqual(canonical.read_bytes(), changed)

    def test_a_retired_sibling_changed_after_the_switch_holds_until_moved_away(self):
        for suffix in LIBRARY_SIBLINGS:
            with self.subTest(suffix=suffix):
                self.fresh()
                self.crashed_at(("migration_done", 1))
                folder, = self.retired()
                kept = folder / self.old.with_suffix(suffix).name
                changed = self.write(kept, {"changed in retired": suffix}).read_bytes()
                self.assert_gate_holds(DIFFER, f"retired/{folder.name}/{kept.name}", self.new.with_suffix(suffix).name)
                self.assertEqual(kept.read_bytes(), changed)
                kept.rename(self.home / "kept.json")
                self.assert_finished()

    def test_a_sibling_new_at_the_old_name_with_no_marker_row_holds_unless_it_equals_the_canonical_one(self):
        for at in self.POST_SWITCH[:-2] + (("migration_done", 1),):  # Five siblings: five retirements.
            with self.subTest(at=at):
                self.fresh()
                self.crashed_at(at, drop=(".sources.json",))
                self.assertNotIn(".sources.json", {row["suffix"] for row in self.marker()["files"]})
                self.assertFalse(self.new.with_suffix(".sources.json").exists())
                stray = self.write(self.old.with_suffix(".sources.json"), {"stray": True}).read_bytes()
                self.assert_gate_holds(DIFFER, self.old.with_suffix(".sources.json").name,
                                       self.new.with_suffix(".sources.json").name)
                self.write(self.new.with_suffix(".sources.json"), stray)  # Equal to the canonical one: spent.
                self.assert_finished()
                self.assertEqual(self.new.with_suffix(".sources.json").read_bytes(), stray)

    def test_a_canonical_sibling_deleted_or_unreadable_after_the_switch_holds_until_put_back(self):
        for suffix in LIBRARY_SIBLINGS:
            for damage in ("deleted", "not JSON"):
                for at in (("migration_switched", 1), ("migration_retired", 3), ("migration_done", 1)):
                    with self.subTest(suffix=suffix, damage=damage, at=at):
                        self.fresh()
                        self.crashed_at(at)
                        canonical = self.new.with_suffix(suffix)
                        good = canonical.read_bytes()
                        if damage == "deleted":
                            canonical.unlink()
                        else:
                            self.write(canonical, b"{not json")
                        self.assert_gate_holds("is missing or cannot be read", canonical.name)
                        self.write(canonical, good)
                        self.assert_finished()
                        self.assertEqual(canonical.read_bytes(), good)

    def test_a_canonical_pending_recovery_after_the_switch_defers_and_never_holds(self):
        """Review 3 Medium (M1): no transition while the canonical file records a recovery; read() returns it."""
        def settled(files):
            return {name: data for name, data in files.items() if not name.endswith(".lock") and ".lock/" not in name}

        for at in self.POST_SWITCH:
            with self.subTest(at=at):
                self.fresh()
                stamp = str(canonical_path(self.root))
                self.crashed_at(at)
                self.collection(self.new, pending=self.pending(), installation=stamp)
                before, marker = tree(self.libraries), self.marker()
                for game in (self.game(self.alias), self.find(self.base)):
                    library = Library(self.home, game)
                    self.assertEqual(library.file, self.new)
                    self.assertEqual(library.read()["pending"]["token"], TOKEN)  # Lockless: no hold.
                    self.assertEqual(self.locked_read(library)["pending"]["token"], TOKEN)  # Locked: no hold.
                    self.assertIn("interrupted change", library.migration_notice)
                    self.assertEqual(library.file, self.new)
                    self.assertTrue(library.journal_pending())
                    with installation_guard(library.game):
                        self.assertTrue(library.journal_pending())
                library = Library(self.home, self.game(self.alias))
                with installation_guard(library.game):
                    self.assertFalse(library._run(marker, self.old, self.new))
                self.assertEqual(settled(tree(self.libraries)), settled(before))
                self.assertEqual(self.marker(), marker)
                # Recovery cleared: the move finishes.
                self.collection(self.new, installation=stamp)
                self.assert_finished()

    def test_an_old_file_recording_a_recovery_after_the_switch_holds(self):
        for label, stamped in (("stamped", True), ("unstamped", False)):
            with self.subTest(label):
                self.fresh()
                extra = {"installation": str(canonical_path(self.root))} if stamped else {}
                self.switched_then(lambda: self.collection(self.old, pending=self.pending(), **extra))
                pending = self.old.read_bytes()
                self.assert_gate_holds(DIFFER, self.old.name, self.new.name)
                self.assertEqual(self.old.read_bytes(), pending)

    def test_a_swap_during_the_tombstone_or_retirement_holds_and_keeps_the_changed_bytes(self):
        changed = b'{"swapped": true}\n'
        real_rename, real_keep = library_module.os.rename, Library._keep

        def swap_during(name, into):
            def rename(src, dst):
                if Path(src).name == name:
                    into.write_bytes(changed)
                return real_rename(src, dst)
            return patch.object(library_module.os, "rename", rename)

        # During the tombstone step (after the old JSON is kept, before the tombstone is written).
        self.fresh()
        original = self.switched_then(lambda: None)
        swapped = self.old.with_suffix(".features.json")

        def keep(retired, name, data):
            real_keep(retired, name, data)
            swapped.write_bytes(changed)

        with patch.object(Library, "_keep", staticmethod(keep)), self.assertRaisesRegex(StewardError, DIFFER):
            self.locked_read(Library(self.home, self.game(self.alias)))
        self.assertEqual(self.old.read_bytes(), original)  # Never tombstoned.
        self.assertEqual(self.marker()["state"], "switched")
        self.assertEqual(swapped.read_bytes(), changed)
        self.assert_held(Library(self.home, self.game(self.alias)), DIFFER)

        # The old JSON changed after the gate, before it is kept: the bytes kept are the bytes checked, so the
        # unchecked ones never reach retired/ and the old file is never tombstoned.
        self.fresh()
        self.switched_then(lambda: None)
        rewritten = (json.dumps({"schema": 1, "packages": {}, "pending": None}, indent=2) + "\n").encode()
        real_folder, calls = Library._retired_folder, []

        def folder_then_swap(retired):
            calls.append(retired)
            made = real_folder(retired)
            if len(calls) == 1:
                self.old.write_bytes(rewritten)
            return made

        with patch.object(Library, "_retired_folder", staticmethod(folder_then_swap)), \
                self.assertRaisesRegex(StewardError, DIFFER):
            self.locked_read(Library(self.home, self.game(self.alias)))
        self.assertEqual(self.old.read_bytes(), rewritten)
        self.assertEqual(self.marker()["state"], "switched")
        folder, = self.retired()
        self.assertEqual(list(folder.iterdir()), [])

        # During retirement: the file being renamed (the last one, so only the `done` check is left), or a later one.
        for label in ("the file being renamed", "a later sibling"):
            with self.subTest(label):
                self.fresh()
                last, later = self.old.with_suffix(".change-history.json"), self.old.with_suffix(".updates.json")
                name, into = ((last.name, last) if label == "the file being renamed"
                              else (self.old.with_suffix(".protected.json").name, later))
                self.legacy_alias()
                with swap_during(name, into), self.assertRaisesRegex(StewardError, DIFFER) as caught:
                    self.locked_read(Library(self.home, self.game(self.alias)))
                self.assertEqual(caught.exception.issue_kind, HELD)
                self.assertEqual(self.marker()["state"], "tombstoned")
                folder, = self.retired()
                if into == last:
                    self.assertEqual((folder / last.name).read_bytes(), changed)  # Kept in retired/, not lost.
                    self.assertIn(f"retired/{folder.name}/{last.name}",
                                  self.assert_held(Library(self.home, self.game(self.alias)), DIFFER))
                else:
                    self.assertEqual(later.read_bytes(), changed)  # What fails the gate is never moved.
                    self.assertFalse((folder / later.name).exists())
                    self.assertIn(later.name, self.assert_held(Library(self.home, self.game(self.alias)), DIFFER))

    def test_an_old_file_written_again_after_the_tombstone_holds(self):
        for at in (("migration_tombstoned", 1), ("migration_retired", 3), ("migration_done", 1)):
            with self.subTest(at=at):
                self.fresh()
                self.crashed_at(at)
                self.collection(self.old, installation=str(canonical_path(self.root)))  # Same content, even.
                written = self.old.read_bytes()
                self.assert_gate_holds("was written again after that", self.old.name, self.new.name)
                self.assertEqual(self.old.read_bytes(), written)
                self.old.rename(self.home / "kept.json")
                self.assert_finished(tombstone=False)
                self.assertFalse(self.old.exists())

    def test_canonical_siblings_changed_after_the_switch_still_finish(self):
        """No false hold: the old siblings are still the bytes the move recorded."""
        for at in self.POST_SWITCH:
            with self.subTest(at=at):
                self.fresh()
                siblings = self.crashed_at(at)
                later = {suffix: self.write(self.new.with_suffix(suffix), {"saved later": suffix}).read_bytes()
                         for suffix in LIBRARY_SIBLINGS}
                folder = self.assert_finished()
                for suffix in LIBRARY_SIBLINGS:
                    self.assertEqual(self.new.with_suffix(suffix).read_bytes(), later[suffix])
                    self.assertEqual((folder / self.old.with_suffix(suffix).name).read_bytes(), siblings[suffix])

    def test_a_marker_missing_a_field_the_move_reads_holds_instead_of_raising(self):
        def row(field, value=None, *, drop=False):
            def damage(marker):
                if drop:
                    marker["files"][0].pop(field)
                else:
                    marker["files"][0][field] = value
            return damage

        cases = {
            "no retired": lambda marker: marker.pop("retired"),
            "retired elsewhere": lambda marker: marker.update(retired="retired/elsewhere"),
            "retired outside libraries": lambda marker: marker.update(retired=f"../{marker['retired']}"),
            "no installation": lambda marker: marker.pop("installation"),
            "installation of another folder": lambda marker: marker.update(installation=str(self.root.parent / "x")),
            "row without source digest": row("source_sha256", drop=True),
            "row without write digest": row("write_sha256", drop=True),
            "row with a bad write digest": row("write_sha256", "x"),
            "row without replace digest": row("replace_sha256", drop=True),
            "row with a bad replace digest": row("replace_sha256", 7),
            "row without copy": row("copy", drop=True),
            "row with copy not a flag": row("copy", "yes"),
            "row twice": lambda marker: marker["files"].append(dict(marker["files"][0])),
            "no collection row": lambda marker: marker.update(
                files=[row for row in marker["files"] if row["suffix"] != ".json"]),
            "no rows at all": lambda marker: marker.update(files=[]),
        }
        for label, damage in cases.items():
            for at in (("migration_planned", 1), ("migration_switched", 1), ("migration_tombstoned", 1)):
                with self.subTest(label, at=at):
                    self.fresh()
                    self.crashed_at(at)
                    marker = self.marker()
                    damage(marker)
                    self.write(self.new.with_suffix(".migration.json"), marker)
                    before = tree(self.libraries)
                    library = Library(self.home, self.game(self.alias))  # Never a KeyError out of __init__.
                    self.assert_held(library, "^An unfinished move")
                    with self.assertRaisesRegex(StewardError, "^An unfinished move") as caught:
                        self.locked_read(library)
                    self.assertEqual(caught.exception.issue_kind, HELD)
                    self.assertTrue(library.journal_pending())
                    self.assertEqual(tree(self.libraries), before)

    # --- Fixup 3 (review 4) ---------------------------------------------------------------------------------
    # The canonical collection is trusted after the switch only when it is stamped for this installation (re-plan 2
    # removed the exact-bytes exception); the old JSON's retired copies are gate inputs like the retired siblings; and
    # (audit) a planned move's source is trusted only when stamped or the exact bytes the marker recorded.

    def replacements(self):
        stamp = str(canonical_path(self.root))
        changed = {KEY: {**PACKAGES[KEY], "version": "9.9"}}
        return {
            "an empty unstamped collection": {"schema": 1, "packages": {}, "pending": None},
            "an unstamped collection with other content": {"schema": 1, "packages": changed, "pending": None},
            "a collection stamped for another game folder": {"schema": 1, "packages": PACKAGES, "pending": None,
                                                             "installation": str(self.root.parent / "elsewhere")},
            "this collection's content, unstamped": {"schema": 1, "packages": PACKAGES, "pending": None},
            "an empty collection stamped for another game folder": {
                "schema": 1, "packages": {}, "pending": None, "installation": stamp + "-other"},
        }

    def old_identity(self):
        """Every file of the old identity: the old JSON, its siblings, and the retired folder's contents."""
        names = [self.old.with_suffix(suffix) for suffix in MIGRATED_SUFFIXES]
        files = {path.name: path.read_bytes() for path in names if path.exists()}
        for folder in self.retired():
            files.update({f"retired/{folder.name}/{path.name}": path.read_bytes() for path in folder.iterdir()})
        return files

    def test_a_canonical_collection_replaced_after_the_switch_holds_at_every_step_until_restored(self):
        """Review 4 High: an unstamped (or foreign) canonical collection is never trusted, never opened, and the old
        collection is never tombstoned or retired beside it."""
        for at in self.POST_SWITCH:
            for label in self.replacements():
                with self.subTest(at=at, replacement=label):
                    self.fresh()
                    self.crashed_at(at)
                    good, old_files = self.new.read_bytes(), self.old_identity()
                    self.assertTrue(json.loads(good)["installation"])
                    replaced = self.write(self.new, self.replacements()[label]).read_bytes()
                    self.assert_gate_holds("^This game folder's Kitguide collection was being moved from",
                                           self.new.name, self.old.name)
                    self.assertEqual(self.new.read_bytes(), replaced)
                    self.assertEqual(self.old_identity(), old_files)  # Old files untouched.
                    # Restored, the move finishes.
                    self.write(self.new, good)
                    self.assert_finished()
                    self.assertEqual(self.new.read_bytes(), good)

    def test_a_canonical_collection_that_is_the_bytes_the_move_copied_but_unstamped_holds_at_switched(self):
        """Re-plan 2 (deliberate inversion of the fixup-3 test that trusted these bytes): the recorded-bytes branch
        is gone. An unstamped canonical collection holds at `switched` even when a (hand-made) marker records its
        bytes, so nothing is tombstoned and the move never finishes into a file Rule T would then hold on."""
        self.fresh()
        self.crashed_at(("migration_switched", 1))
        original = self.old.read_bytes()
        unstamped_bytes = self.write(self.new, {"schema": 1, "packages": PACKAGES, "pending": None}).read_bytes()
        marker = self.marker()
        row, = [row for row in marker["files"] if row["suffix"] == ".json"]
        row["write_sha256"] = sha256(unstamped_bytes).hexdigest()
        self.write(self.new.with_suffix(".migration.json"), marker)
        self.assert_gate_holds("^This game folder's Kitguide collection was being moved from",
                               self.new.name, self.old.name)
        self.assertEqual(self.marker()["state"], "switched")
        self.assertEqual(self.old.read_bytes(), original)  # Not tombstoned.
        self.assertEqual(self.new.read_bytes(), unstamped_bytes)  # Not stamped.
        self.assertFalse(self.retired())

    def test_a_canonical_collection_saved_normally_after_the_switch_still_finishes(self):
        """No false hold: a save to the canonical file after the switch keeps the stamp, and the move finishes."""
        changed = {KEY: {**PACKAGES[KEY], "version": "2.0"}}
        for at in self.POST_SWITCH:
            with self.subTest(at=at):
                self.fresh()
                self.crashed_at(at)
                library = Library(self.home, self.game(self.alias))
                state = library.read()  # Lockless: moves nothing, opens the canonical file.
                self.assertEqual(library.file, self.new)
                state["packages"] = changed
                library._write(state)
                saved = self.new.read_bytes()
                self.assertEqual(json.loads(saved)["installation"], str(canonical_path(self.root)))
                reopened = Library(self.home, self.game(self.alias))
                self.assertEqual(self.locked_read(reopened)["packages"], changed)
                self.assertEqual(reopened.file, self.new)
                self.assertEqual(self.new.read_bytes(), saved)
                self.assertFalse(self.new.with_suffix(".migration.json").exists())
                self.assertEqual(json.loads(self.old.read_bytes())["moved_to"], self.new.name)

    def test_a_retired_old_collection_changed_after_the_tombstone_holds_until_restored(self):
        """Review 4 Medium: the retired copy of the old JSON is spent only as the bytes the move copied, or the
        canonical content; anything else holds, and nothing moves."""
        stamp = str(canonical_path(self.root))
        changes = {
            "other content, stamped": {"schema": 1, "packages": {}, "pending": None, "installation": stamp},
            "other content, unstamped": {"schema": 1, "packages": {}, "pending": None},
            "not JSON": b"{not json",
        }
        for at in self.POST_SWITCH[1:]:
            for label, change in changes.items():
                with self.subTest(at=at, change=label):
                    self.fresh()
                    self.crashed_at(at)
                    folder, = self.retired()
                    kept = folder / self.old.name
                    original = kept.read_bytes()
                    changed = self.write(kept, change).read_bytes()
                    self.assert_gate_holds(DIFFER, f"retired/{folder.name}/{self.old.name}", self.new.name)
                    self.assertEqual(kept.read_bytes(), changed)
                    self.write(kept, original)  # Restored, the move finishes.
                    self.assertEqual(self.assert_finished(), folder)
                    self.assertEqual(kept.read_bytes(), original)

    def test_a_retired_old_collection_matching_the_canonical_content_is_spent(self):
        """No false hold: a retired old JSON with the canonical content apart from the stamp is spent; so is one
        that is gone."""
        for label in ("same content, unstamped", "moved away"):
            with self.subTest(label):
                self.fresh()
                self.crashed_at(("migration_retired", 2))
                folder, = self.retired()
                kept = folder / self.old.name
                if label == "moved away":
                    kept.rename(self.home / "kept.json")
                else:
                    self.collection(kept)
                self.assert_finished()

    def test_a_digest_named_retired_old_collection_is_checked_too(self):
        for at in (("migration_tombstoned", 1), ("migration_done", 1)):
            with self.subTest(at=at):
                self.fresh()
                self.crashed_at(at)
                folder, = self.retired()
                extra = self.collection(folder / f"{self.old.stem}.{'d' * 16}.json", packages={},
                                        installation=str(canonical_path(self.root)))
                self.assert_gate_holds(DIFFER, f"retired/{folder.name}/{extra.name}", self.new.name)
                extra.rename(self.home / "kept.json")
                self.assert_finished()

    def test_a_retired_folder_that_is_not_a_folder_holds_until_put_back(self):
        for at in (("migration_tombstoned", 1), ("migration_retired", 3), ("migration_done", 1)):
            with self.subTest(at=at):
                self.fresh()
                self.crashed_at(at)
                folder, = self.retired()
                aside = self.home / "retired-aside"
                folder.rename(aside)
                self.write(folder, b"not a folder")
                self.assert_gate_holds("is not an ordinary folder or cannot be read", self.marker()["retired"])
                folder.unlink()
                aside.rename(folder)
                self.assertEqual(self.assert_finished(), folder)

    PLANNED = (("migration_planned", 1), *(("migration_copied", count) for count in range(1, 8)))

    def test_a_planned_source_replaced_by_an_unstamped_or_foreign_collection_holds_until_restored(self):
        """Fixup 3 audit: before the switch the old file is the truth only while it is provably this collection
        (stamped, or the bytes the marker recorded); a replacement never opens, and the canonical copy is kept."""
        for at in self.PLANNED:
            for label in self.replacements():
                with self.subTest(at=at, replacement=label):
                    self.fresh()
                    self.crashed_at(at)
                    original = self.old.read_bytes()
                    replaced = self.write(self.old, self.replacements()[label]).read_bytes()
                    before, marker = tree(self.libraries), self.marker()
                    self.assertEqual(marker["state"], "planned")
                    for game in (self.game(self.alias), self.find(self.base)):
                        library = Library(self.home, game)
                        self.assertIn(self.old.name, self.assert_held(library, "was being moved from"))  # Lockless.
                        with self.assertRaisesRegex(StewardError, "was being moved from") as caught:
                            self.locked_read(library)
                        self.assertEqual(caught.exception.issue_kind, HELD)
                    library = Library(self.home, self.game(self.alias))
                    located = Located(self.old, self.old, self.new, str(canonical_path(self.root)), marker=marker)
                    with installation_guard(library.game), \
                            self.assertRaisesRegex(StewardError, "was being moved from") as caught:
                        library._resume(located)
                    self.assertEqual(caught.exception.issue_kind, HELD)
                    self.assertEqual(tree(self.libraries), before)
                    self.assertEqual(self.old.read_bytes(), replaced)
                    self.write(self.old, original)  # Restored, the move finishes.
                    self.assert_finished()


class RuleTTests(RekeyLayout, unittest.TestCase):
    """Re-plan 2 (review 6), Rule T: with no marker, a tombstone that is the as-selected file, or that names the
    canonical-key file, claims the file it names. That file must be a collection read() accepts and stamped for
    this installation, under every spelling, or read() holds and nothing is written (not even a stamp)."""

    CLAIM = "^This game folder's Kitguide collection was moved from"
    FOREIGN = "^The Kitguide collection file .* is stamped for another game folder"
    CHANGED = {KEY: {**PACKAGES[KEY], "version": "2.0"}}

    def setUp(self):
        super().setUp()
        self.third = self.base.parent / "WORLDO~2" / "_forever_"  # Never created, never used: a third spelling.

    def fresh(self):
        self.make_layout()
        self.libraries, self.alias = self.home / "libraries", self.base.parent / "WORLDO~1" / "_forever_"
        self.third = self.base.parent / "WORLDO~2" / "_forever_"

    def selections(self):
        return {"as selected": self.game(self.alias), "canonical": self.find(self.base), "third": self.game(self.third)}

    def moved(self):
        """A finished move of the legacy alias (marker retired, old JSON tombstoned); the canonical bytes."""
        self.legacy_alias()
        self.locked_read(Library(self.home, self.game(self.alias)))
        self.assertFalse(self.new.with_suffix(".migration.json").exists())
        self.assertEqual(json.loads(self.old.read_bytes())["moved_to"], self.new.name)
        self.assertNotEqual(library_key(self.third), library_key(self.alias))
        self.assertFalse(self.libraries.joinpath(f"{library_key(self.third)}.json").exists())
        return self.new.read_bytes()

    def assert_claim_holds(self, pattern=CLAIM):
        """Under every selection: lockless and locked reads hold, journal_pending() is true, and libraries/ is
        byte-identical (nothing stamped, tombstoned, moved or retired)."""
        before = tree(self.libraries)
        for label, game in self.selections().items():
            with self.subTest(selected=label):
                library = Library(self.home, game)
                message = self.assert_held(library, pattern)
                if pattern == self.CLAIM:
                    for name in (self.old.name, self.new.name, str(library.file.parent)):
                        self.assertIn(name, message)
                with self.assertRaisesRegex(StewardError, pattern) as caught:
                    self.locked_read(library)
                self.assertEqual(caught.exception.issue_kind, HELD)
                self.assertTrue(library.journal_pending())
                with installation_guard(library.game):
                    self.assertTrue(library.journal_pending())
        self.assertEqual(tree(self.libraries), before)

    def assert_opens(self, packages=PACKAGES):
        for label, game in self.selections().items():
            with self.subTest(selected=label):
                library = Library(self.home, game)
                self.assertEqual(library.read()["packages"], packages)
                self.assertEqual(self.locked_read(library)["packages"], packages)
                self.assertEqual(library.file, self.new)

    def test_a_canonical_collection_replaced_after_the_move_finished_holds_under_every_spelling(self):
        """Review 6 High and N1: an unstamped (or foreign) file at the canonical key, which the tombstone names,
        never opens and is never stamped, whichever spelling was selected; restored, it opens."""
        for label in CrashTests.replacements(self):
            with self.subTest(replacement=label):
                self.fresh()
                good = self.moved()
                replaced = self.write(self.new, CrashTests.replacements(self)[label]).read_bytes()
                foreign = "installation" in json.loads(replaced)
                self.assert_claim_holds(self.FOREIGN if foreign else self.CLAIM)
                self.assertEqual(self.new.read_bytes(), replaced)  # Never stamped.
                self.write(self.new, good)
                self.assert_opens()
                self.assertEqual(self.new.read_bytes(), good)

    def test_both_exits_clear_the_hold_and_delete_nothing(self):
        # 1. The retired pre-move copy put back at the canonical name: it is stamped, so it passes.
        self.fresh()
        self.moved()
        self.write(self.new, {"schema": 1, "packages": {}, "pending": None})
        self.assert_claim_holds()
        folder, = self.retired()
        kept = (folder / self.old.name).read_bytes()
        self.write(self.new, kept)
        self.assert_opens()
        self.assertEqual((folder / self.old.name).read_bytes(), kept)
        # 2. The replacement was put there on purpose: it opens only once the tombstone is moved out of libraries/.
        self.fresh()
        self.moved()
        self.write(self.new, {"schema": 1, "packages": self.CHANGED, "pending": None})
        self.assert_claim_holds()
        retired, tombstone = tree(self.libraries / "retired"), self.old.read_bytes()
        aside = self.old.rename(self.home / "tombstone-aside.json")
        self.assert_opens(self.CHANGED)
        self.assertEqual(json.loads(self.new.read_bytes())["installation"], str(canonical_path(self.root)))
        self.assertEqual(aside.read_bytes(), tombstone)
        self.assertEqual(tree(self.libraries / "retired"), retired)

    def test_a_claimed_canonical_file_gone_holds_beside_a_stamped_file_under_a_third_key(self):
        """N2: the canonical file the tombstone names is missing; a stamped collection under some third key never
        stands in for it, under any spelling."""
        self.fresh()
        self.moved()
        aside = self.new.rename(self.home / "moved-away.json")
        third = self.collection(self.libraries / ("e" * 64 + ".json"), installation=str(canonical_path(self.root)))
        stamped = third.read_bytes()
        self.assert_claim_holds()
        self.assertEqual(third.read_bytes(), stamped)
        self.assertFalse(self.new.exists())
        aside.rename(self.new)
        self.assert_opens()

    def test_no_false_hold_after_the_move(self):
        """A save, a recovery journal written and cleared, and a direct write of a locked read's dict
        (project_store.connect) all keep the stamp, so every spelling still opens."""
        for label in self.selections():
            with self.subTest("save_source", selected=label):
                self.fresh()
                self.moved()
                library = Library(self.home, self.selections()[label])
                with installation_guard(library.game):
                    library.save_source(KEY, {"url": "https://github.com/example/fixture"})
                self.assertEqual(json.loads(self.new.read_bytes())["installation"], str(canonical_path(self.root)))
                self.assert_opens({KEY: {**PACKAGES[KEY], "update_source": {"url": "https://github.com/example/fixture"}}})
        with self.subTest("a pending journal"):
            self.fresh()
            self.moved()
            library = Library(self.home, self.game(self.alias))
            with installation_guard(library.game):
                state = library.read()
                state["pending"] = self.pending()
                library._write(state)
            self.assertEqual(json.loads(self.new.read_bytes())["installation"], str(canonical_path(self.root)))
            for game in self.selections().values():
                reopened = Library(self.home, game)
                self.assertEqual(reopened.read()["pending"]["token"], TOKEN)
                self.assertEqual(self.locked_read(reopened)["pending"]["token"], TOKEN)
                self.assertEqual(reopened.file, self.new)
                self.assertTrue(reopened.journal_pending())  # Pending, and not a hold: read() returned it.
            with installation_guard(library.game):
                state = library.read()
                state["pending"] = None
                library._write(state)
            self.assert_opens()
        with self.subTest("write_json of a locked read's dict"):
            self.fresh()
            self.moved()
            library = Library(self.home, self.find(self.base))
            with installation_guard(library.game):
                current = library.read()
                current["packages"] = self.CHANGED
                write_json(library.file, current)
            self.assert_opens(self.CHANGED)

    def test_a_kg01c_era_save_to_the_canonical_file_keeps_the_stamp(self):
        """A KG-01c-era build (chosen in the canonical spelling) reads the whole dict and writes it back, so the
        stamp survives its saves and the new build still opens the file; it still refuses the tombstone."""
        self.fresh()
        self.moved()
        state = self.kg01c_read(self.new, self.find(self.base))
        state["packages"] = self.CHANGED
        write_json(self.new, state)  # As a5a60f4's save_source/save_adoption/recover write it.
        self.assertEqual(json.loads(self.new.read_bytes())["installation"], str(canonical_path(self.root)))
        self.assert_opens(self.CHANGED)
        with self.assertRaisesRegex(StewardError, "^The local addon library is unreadable"):
            self.kg01c_read(self.old)

    def test_library_still_constructs_during_the_hold(self):
        self.fresh()
        self.moved()
        self.write(self.new, {"schema": 1, "packages": {}, "pending": None})
        for label, game in self.selections().items():
            with self.subTest(selected=label):
                library = Library(self.home, game)  # Never raises: read() reports the hold.
                self.assertEqual(library.file, library._selected_file())
                self.assert_held(library, self.CLAIM)
        self.assertEqual(Library(self.home, self.game(self.alias)).file, self.old)  # The tombstone path (KG-01f).

    def test_a_root_that_cannot_be_canonicalized_follows_a_claim_only_to_a_stamped_file(self):
        """With no canonical root the claimed file must carry the root string exactly (same_game)."""
        self.fresh()
        good = self.moved()
        with patch.object(Library, "_canonical_root", lambda library: None):
            for game in (self.game(self.alias), self.find(self.base)):
                self.assertEqual(Library(self.home, game).read()["packages"], PACKAGES)
            self.write(self.new, {"schema": 1, "packages": {}, "pending": None})
            before = tree(self.libraries)
            for game in (self.game(self.alias), self.find(self.base)):
                with self.subTest(selected=game.selected):
                    library = Library(self.home, game)
                    self.assert_held(library, self.CLAIM)
                    with self.assertRaisesRegex(StewardError, self.CLAIM):
                        self.locked_read(library)
            self.assertEqual(tree(self.libraries), before)
            self.write(self.new, good)
            self.assertEqual(Library(self.home, self.game(self.alias)).read()["packages"], PACKAGES)


class ShortSpellingRekeyTests(RekeyLayout, unittest.TestCase):
    """Windows with 8.3 names only."""

    def test_a_replaced_canonical_collection_holds_under_the_short_spelling(self):
        """Rule T with the real 8.3 spelling: after the move, an unstamped canonical file never opens."""
        short_base = Path(self.short(self.base))
        old = self.collection(self.libraries / f"{library_key(short_base / '_forever_')}.json")
        self.locked_read(Library(self.home, self.find(short_base)))
        self.assertEqual(json.loads(old.read_bytes())["moved_to"], self.new.name)
        good = self.new.read_bytes()
        replaced = self.write(self.new, {"schema": 1, "packages": {}, "pending": None}).read_bytes()
        before = tree(self.libraries)
        for location in (short_base, self.base):
            with self.subTest(location=str(location)):
                library = Library(self.home, self.find(location))
                self.assert_held(library, RuleTTests.CLAIM)
                with self.assertRaisesRegex(StewardError, RuleTTests.CLAIM):
                    self.locked_read(library)
        self.assertEqual(tree(self.libraries), before)
        self.assertEqual(self.new.read_bytes(), replaced)
        self.write(self.new, good)
        self.assertEqual(Library(self.home, self.find(short_base)).read()["packages"], PACKAGES)

    def test_the_short_spellings_collection_moves_to_the_canonical_key(self):
        short_base = Path(self.short(self.base))
        game = self.find(short_base)
        old = self.collection(self.libraries / f"{library_key(short_base / '_forever_')}.json")
        self.assertNotEqual(old, self.new)
        library = Library(self.home, game)
        self.assertEqual(library.file, old)
        self.assertEqual(self.locked_read(library)["packages"], PACKAGES)
        self.assertEqual(library.file, self.new)
        self.assertEqual(json.loads(old.read_bytes())["moved_to"], self.new.name)
        restarted = Library(self.home, self.find(short_base))
        self.assertEqual(restarted.file, self.new)
        self.assertEqual(restarted.read()["packages"], PACKAGES)


class DesktopFeaturePlanTests(RekeyLayout, unittest.TestCase):
    """The feature plan's path is taken after the library is read, so a save never lands at a retired name."""

    def standin(self):
        real, alias_base = canonical_path, self.alias.parent

        def standin(path, **options):
            text = str(path)
            if text == str(alias_base) or text.startswith(str(alias_base) + "/") or text.startswith(str(alias_base) + "\\"):
                path = self.base / text[len(str(alias_base)) + 1:] if len(text) > len(str(alias_base)) else self.base
            return real(path, **options)

        return patch.object(library_module, "canonical_path", side_effect=standin)

    def test_a_feature_save_after_a_move_this_process_completed_writes_the_canonical_plan(self):
        for how in ("the save's own read moves it", "another library of this process moved it"):
            with self.subTest(how):
                self.make_layout()
                self.libraries, self.alias = self.home / "libraries", self.base.parent / "WORLDO~1" / "_forever_"
                self.collection(self.old)  # No feature plan yet: the plan is empty.
                with self.standin():
                    desktop = Desktop(self.home)
                    desktop.choose_game(str(self.alias.parent))
                    revision = desktop.dispatch("feature_snapshot", {})["revision"]  # Unlocked: moves nothing.
                    self.assertEqual(desktop.library.file, self.old)
                    self.assertFalse(self.new.exists())
                    if how == "another library of this process moved it":
                        self.locked_read(Library(self.home, self.game(self.alias)))
                        self.assertEqual(desktop.library.file, self.old)  # Stale until it reads.
                    request = {"revision": revision, "action": "save", "feature": "", "name": "Maps",
                               "scope": "Draw the world map", "owner": KEY, "supports": [], "notes": "",
                               "protected": True}
                    with installation_guard(desktop.library.game):
                        saved = desktop.dispatch("feature_save", request)
                    self.assertEqual([row["name"] for row in saved["features"]], ["Maps"])
                    self.assertEqual(desktop.library.file, self.new)
                    self.assertEqual(json.loads(self.old.read_bytes())["moved_to"], self.new.name)
                    plan = json.loads(self.new.with_suffix(".features.json").read_bytes())
                    self.assertEqual([row["name"] for row in plan["features"].values()], ["Maps"])
                    # Nothing stranded at the old name, and a later read (a restart) shows the saved choice.
                    self.assertFalse(self.old.with_suffix(".features.json").exists())
                    reopened = Desktop(self.home)
                    self.assertEqual([row["name"] for row in reopened.dispatch("feature_snapshot", {})["features"]],
                                     ["Maps"])


if __name__ == "__main__":
    unittest.main()
