"""KG-01c (re-plan R2): a recovery recorded in another collection file holds this installation.

The library key is the folder as selected, so one installation chosen in two spellings has two collection files.
Library.read() scans every other `libraries/<64 hex>.json` (read only) and refuses, with issue_kind
"installation_changed", while one records a pending recovery that is this game's or may be (no game, unreadable,
a recorded folder that does not canonicalize). It is skipped only without a pending recovery or when its game is a
different existing folder. Every write entry point starts from read() and so is held too.

Synthetic folders under TEMP only; the 8.3 case skips without a distinct GetShortPathNameW spelling.
"""

from hashlib import sha256
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from addon_files import StewardError
from addon_workflow import identity
import project_store
from portable_steward import library as library_module
from portable_steward.library import Game, Library
from test_kg01c_installation_identity import VERSION, ForeverLayout

TOKEN = "c" * 32
HELD = "^An interrupted change is recorded in another Kitguide collection file"
# WAY-51: the hold names the app as Kitguide throughout; ErrorNotice.test.tsx renders this text in the UI notice.
HELD_END = ("Game files are held. Open Kitguide the way that collection was opened and finish its recovery, "
            "or move that file away, then reopen Kitguide.")


def key(spelling):
    return sha256(str(spelling).casefold().encode()).hexdigest()


def tree(folder):
    return {path.relative_to(folder).as_posix(): path.read_bytes() if path.is_file() else None
            for path in sorted(folder.rglob("*"))} if folder.exists() else {}


class HoldLayout(ForeverLayout):
    def setUp(self):
        self.make_layout()
        query = patch.object(library_module, "windows_query", return_value=VERSION + "\r\n")
        query.start()
        self.addCleanup(query.stop)
        closed = patch.object(Game, "require_closed")
        closed.start()
        self.addCleanup(closed.stop)
        self.libraries = self.home / "libraries"
        self.library = Library(self.home, self.find(self.base))

    def other(self, content, name=None):
        """Another collection file, as Kitguide opened in another spelling (or another game) left it."""
        path = self.libraries / f"{name or key(self.base.parent / 'WORLDO~1' / '_forever_')}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content if isinstance(content, bytes) else json.dumps(content).encode())
        return path

    def pending(self, **recorded):
        return {"schema": 1, "packages": {}, "pending": {"token": TOKEN, "before": {}, "after": {}, **recorded}}

    def assert_held(self, library=None):
        library = library or self.library
        with self.assertRaisesRegex(StewardError, HELD) as caught:
            library.read()
        self.assertEqual(caught.exception.issue_kind, "installation_changed")
        self.assertTrue(str(caught.exception).endswith(HELD_END), str(caught.exception))
        self.assertNotIn("Addonwell", str(caught.exception))
        self.assertTrue(library.journal_pending())  # Routed to Recover, which reports the same hold.
        return str(caught.exception)


class CollectionHoldTests(HoldLayout, unittest.TestCase):
    """Every platform."""

    def test_opening_and_reading_leave_libraries_byte_identical(self):
        self.other(self.pending(game=str(self.root), build=VERSION))
        self.other(b"{not json", name="e" * 64)
        self.other({"schema": 1, "packages": {}, "pending": None}, name="f" * 64)
        self.library.file.write_text(json.dumps({"schema": 1, "packages": {}, "pending": None}), encoding="utf-8")
        before = tree(self.libraries)
        library = Library(self.home, self.find(self.base))
        self.assert_held(library)
        with self.assertRaises(StewardError):
            library.recovery_status()
        self.assertEqual(tree(self.libraries), before)

    def test_held_when_another_file_records_this_games_recovery(self):
        other = self.other(self.pending(game=str(self.root), build=VERSION))
        message = self.assert_held()
        self.assertIn(other.name, message)
        self.assertIn(str(self.libraries), message)
        self.assertIn(f"recorded folder: {self.root}", message)
        # The other spelling's own session opens that collection and can see the recovery it records.
        self.assertEqual(Library(self.home, Game(self.root, VERSION, str(self.base.parent / "WORLDO~1" / "_forever_")))
                         .file, other)

    def test_held_in_doubt(self):
        cases = {
            "no game": self.pending(build=VERSION),
            "missing folder": self.pending(game=str(self.home / "unplugged" / "_forever_"), build=VERSION),
            "relative folder": self.pending(game="World of Warcraft/_forever_", build=VERSION),
            "pending is not an object": {"schema": 1, "packages": {}, "pending": "yes"},
            "not an object": [1, 2],
            "unreadable": b"\xff\xfe{",
        }
        for label, content in cases.items():
            with self.subTest(label):
                other = self.other(content)
                try:
                    message = self.assert_held()
                    self.assertIn(other.name, message)
                    if label in ("no game", "unreadable", "not an object"):
                        self.assertIn("recorded folder: not recorded", message)
                finally:
                    other.unlink()
        self.assertEqual(self.library.read()["pending"], None)

    def test_not_held_for_another_existing_installation_or_without_a_pending_recovery(self):
        elsewhere = self.long_root("KG01C other game ") / "_forever_"
        elsewhere.mkdir()
        self.other(self.pending(game=str(elsewhere), build=VERSION), name=key(elsewhere))
        self.other({"schema": 1, "packages": {}, "pending": None}, name="e" * 64)  # This game, nothing pending.
        self.other({"schema": 1, "packages": {}}, name="f" * 64)
        # Not collection files: siblings and other names are never read for the hold.
        (self.libraries / f"{'d' * 64}.protected.json").write_bytes(b"{not json")
        (self.libraries / "notes.json").write_bytes(b"{not json")
        (self.libraries / f"{'D' * 64}.json").write_bytes(b"{not json")
        self.assertEqual(self.library.read(), {"schema": 1, "packages": {}, "pending": None})
        self.assertFalse(self.library.journal_pending())

    def test_this_games_own_pending_recovery_is_not_a_hold(self):
        self.library.file.parent.mkdir(parents=True)
        self.library.file.write_text(json.dumps(self.pending(game=str(self.root), build=VERSION)), encoding="utf-8")
        self.assertEqual(self.library.read()["pending"]["token"], TOKEN)


class HeldWritesTests(HoldLayout, unittest.TestCase):
    """Under the hold every write entry point raises before it writes anything."""

    def zip(self, version, name="Fixture"):
        file = self.home / f"{name}-{version}.zip"
        with ZipFile(file, "w") as archive:
            archive.writestr(f"{name}/{name}.toc", f"## Interface: {self.library.game.interface}\n"
                             f"## Title: {name}\n## Version: {version}\n")
            archive.writestr(f"{name}/main.lua", f"-- {name} {version}")
        return file

    def test_every_write_entry_point_is_held_and_nothing_changes(self):
        library = self.library
        receipt = library.change(library.inspect(self.zip("1.0"), name="Fixture", source="Local ZIP", version="1.0"))
        packages = library.read()["packages"]
        package, = packages
        update = library.inspect(self.zip("2.0"), name="Fixture", source="Local ZIP", version="2.0")
        other = library.inspect(self.zip("1.0", "Other"), name="Other", source="Local ZIP", version="1.0")
        self.other(self.pending(game=str(self.root), build=VERSION))
        session = self.home / "dashboard"
        (session / "reports").mkdir(parents=True)
        (session / "reports" / "session-state.json").write_text(
            json.dumps({"target": {"game_root": str(self.root), "build": VERSION}}), encoding="utf-8")
        addons, libraries = tree(library.game.addons), tree(self.libraries)
        writes = {
            "install": lambda: library.change(other),
            "update": lambda: library.change(update, package),
            "remove": lambda: library.change(package_id=package),
            "remove_many": lambda: library.remove_many([package]),
            "undo": lambda: library.undo_apply(receipt, "0" * 64),
            "recover": lambda: library.recover(),
            "save_adoption": lambda: library.save_adoption([], identity(packages)),
            "save_source": lambda: library.save_source(package, {"url": "https://github.com/example/fixture"}),
            "project_store.connect": lambda: project_store.connect(session, self.home),
        }
        for label, write in writes.items():
            with self.subTest(label):
                with self.assertRaisesRegex(StewardError, HELD) as caught:
                    write()
                self.assertEqual(caught.exception.issue_kind, "installation_changed")
        self.assertEqual(tree(library.game.addons), addons)
        self.assertEqual(tree(self.libraries), libraries)
        self.assertFalse((session / "reports" / "shared-store.json").exists())


class ShortSpellingHoldTests(HoldLayout, unittest.TestCase):
    """Windows with 8.3 names only."""

    def test_held_when_the_short_spellings_collection_records_a_recovery(self):
        short_base = Path(self.short(self.base))
        # Kitguide, opened through the 8.3 spelling, recorded this recovery under that spelling's key.
        other = self.other(self.pending(game=str(short_base / "_forever_"), build=VERSION),
                           name=key(short_base / "_forever_"))
        self.assertIn(other.name, self.assert_held())
        self.assertEqual(Library(self.home, self.find(short_base)).file, other)


if __name__ == "__main__":
    unittest.main()
