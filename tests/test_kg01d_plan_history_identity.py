"""KG-01d: a reviewed plan and a change-history receipt keep their installation across path spellings.

A plan (add, remove, adopt) or a completed-change receipt records `game` as the root's spelling when it was
written. Game.find now returns the canonical long root, so a record saved under another spelling of the same
installation (8.3, case, or a redundant separator) must still load, apply and show in history; Library.same_game
decides that, with the build compared as before. A different installation, a different build, an unknown or
traversal spelling, a link, and a plan whose id is not identity(plan) still refuse. identity(plan) keeps
hashing the stored spelling, so an existing plan file loads without being rewritten.

Fixtures are synthetic folders under the system TEMP (SyntheticRoot: long names, resolved). The 8.3 and case
classes run only on Windows and skip without a distinct spelling (8.3: no short names on the volume). The
redundant-separator class (a trailing separator, a `.` step, a doubled separator: no link, no `..`) is the
spelling every platform can express, so the pass cases also run on Linux. Links are a directory symlink, or
a junction on unprivileged Windows, and are never used as an 8.3 stand-in. Nothing reads or writes a real
WoW folder, launches Wow.exe, or touches the network.
"""

from hashlib import sha256
import os
from pathlib import Path
import sys
import unittest
import unittest.mock
from unittest.mock import patch
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from addon_files import StewardError, read_json, write_json
from addon_workflow import Workflow, identity
from portable_steward.change_history import ChangeHistory
from portable_steward.library import Game, Library
from test_aw12_completed_undo import make_dir_link, remove_dir_link
from test_kg01c_path_identity import SyntheticRoot

VERSION = "1.60.1.70938"
OTHER_BUILD = "1.60.1.1"
GH = "https://github.com/example/addon"
CHANGED = "plan changed"
KEY = "c" * 32
FOLDERS = {"Example": "d" * 64}


class Installation(SyntheticRoot):
    """One synthetic Forever root (canonical spelling), its library and workflow; WoW is reported closed."""

    def setUp(self):
        self.root = self.long_root("KG01D long folder ") / "World of Warcraft" / "_forever_"
        (self.root / "Interface" / "AddOns").mkdir(parents=True)
        self.home = self.long_root("KG01D home ")
        self.scratch = self.long_root("KG01D zips ")
        self.game = Game(self.root, VERSION)
        self.library = Library(self.home, self.game)
        self.flow = Workflow(self.library)
        for target in (patch.object(Game, "find", return_value=self.game), patch.object(Game, "require_closed")):
            target.start()
            self.addCleanup(target.stop)

    # --- plans -----------------------------------------------------------------------------------------------

    def archive(self, version, folder="Example"):
        path = self.scratch / f"{folder}-{version}.zip"
        with ZipFile(path, "w") as z:
            z.writestr(f"{folder}/{folder}.toc", f"## Interface: 16001\n## Version: {version}\n")
            z.writestr(f"{folder}/code.lua", "-- " + version)
        return path

    def add_plan(self):
        return self.flow.prepare("Local ZIP", path=self.archive("1"))

    def install(self):
        self.flow.apply(self.add_plan()["id"])
        return next(iter(self.library.read()["packages"]))

    def remove_plan(self):
        return self.flow.remove_plan([self.install()])

    def adopt_plan(self):
        folder = self.game.addons / "Adopted"
        folder.mkdir()
        (folder / "Adopted.toc").write_text("## Interface: 16001\n## Version: 1.0\n## X-Website: " + GH + "\n")
        return self.flow.adoption_plan([{"folder": "Adopted", "source": GH}])

    def stored(self, plan, **changes):
        """Store `plan` with `changes` under a valid id (identity of the stored body), as an earlier Kitguide
        wrote it, e.g. before Game.find returned the canonical root. Returns the id and the file."""
        body = {key: value for key, value in plan.items() if key != "id"} | changes
        body["id"] = identity(body)
        path = self.flow.home / f"{body['id']}.json"
        write_json(path, body)
        return body["id"], path

    def assert_refused(self, plan_id):
        with self.assertRaisesRegex(StewardError, CHANGED):
            self.flow.load(plan_id)
        with self.assertRaisesRegex(StewardError, CHANGED):
            self.flow.apply(plan_id)

    # --- change history --------------------------------------------------------------------------------------

    def receipt(self, token, **target):
        """A committed update receipt for `target` (default: this installation's recovery_target) and the
        library's completed proof of its exact bytes, as in test_change_history."""
        row = {"name": "Example", "source": GH, "folders": FOLDERS}
        path = self.home / "recovery" / token / "receipt.json"
        write_json(path, {**self.library.recovery_target(), **target, "action": "update", "before": FOLDERS,
                          "after": FOLDERS, "completed_at": "2026-12-04T00:00:00+00:00",
                          "packages_before": {KEY: {**row, "version": "1"}},
                          "packages_after": {KEY: {**row, "version": "3"}}})
        state = self.library.read()
        state["completed_history"] = [{"id": token, "sha256": sha256(path.read_bytes()).hexdigest()},
                                      *state.get("completed_history", [])]
        write_json(self.library.file, state)
        return path

    def entry(self):
        return {"id": KEY, "name": "Example", "from_version": "1", "to_version": "3",
                "url": GH + "/releases/tag/v3", "notes": "Target notes"}


class SameInstallationOtherSpelling(Installation):
    """The pass cases. A subclass supplies other_spelling(path): a distinct, non-link spelling of `path`."""

    def other_spelling(self, path):
        raise NotImplementedError

    def setUp(self):
        super().setUp()
        self.other = self.other_spelling(self.root)
        self.assertNotEqual(self.other, str(self.root))
        self.assertTrue(self.library.same_game(self.other))  # The fixture is one Library.same_game accepts.

    def load_unchanged(self, plan):
        plan_id, path = self.stored(plan, game=self.other)
        saved = path.read_bytes()
        loaded = self.flow.load(plan_id)
        self.assertEqual(loaded["game"], self.other)  # Loaded as stored, not rewritten first.
        self.assertEqual(path.read_bytes(), saved)
        return plan_id

    def test_add_plan_in_the_other_spelling_loads_and_applies(self):
        plan_id = self.load_unchanged(self.add_plan())
        self.flow.apply(plan_id)
        row, = self.library.read()["packages"].values()
        self.assertEqual(list(row["folders"]), ["Example"])
        self.assertTrue((self.game.addons / "Example" / "Example.toc").is_file())

    def test_remove_plan_in_the_other_spelling_loads_and_applies(self):
        plan_id = self.load_unchanged(self.remove_plan())
        self.assertEqual(self.flow.apply(plan_id)["removed"], 1)
        self.assertEqual(self.library.read()["packages"], {})
        self.assertFalse((self.game.addons / "Example").exists())

    def test_adopt_plan_in_the_other_spelling_loads_and_applies(self):
        plan_id = self.load_unchanged(self.adopt_plan())
        self.assertEqual(self.flow.apply(plan_id)["adopted"], 1)
        row, = self.library.read()["packages"].values()
        self.assertEqual(list(row["folders"]), ["Adopted"])

    def test_other_spelling_with_another_build_still_refuses(self):
        plan_id, _ = self.stored(self.add_plan(), game=self.other, build=OTHER_BUILD)
        self.assert_refused(plan_id)
        self.assertEqual(self.library.read()["packages"], {})

    def test_stored_spelling_stays_inside_the_plan_id(self):
        """identity(plan) hashes the spelling as stored: swapping in an equivalent spelling without a new id is
        a tampered plan in either direction, and a changed body under the other spelling refuses too."""
        plan = self.add_plan()
        canonical = self.flow.home / f"{plan['id']}.json"
        write_json(canonical, {**read_json(canonical), "game": self.other})
        self.assert_refused(plan["id"])
        plan_id, path = self.stored(plan, game=self.other)
        write_json(path, {**read_json(path), "game": str(self.root)})
        self.assert_refused(plan_id)
        plan_id, path = self.stored(plan, game=self.other)
        write_json(path, {**read_json(path), "action": "remove"})
        self.assert_refused(plan_id)
        self.assertEqual(self.library.read()["packages"], {})

    def test_history_records_a_receipt_from_the_other_spelling(self):
        token = "a" * 32
        self.receipt(token, game=self.other)
        history = ChangeHistory(self.library)
        self.assertTrue(history.record(token, self.entry()))
        row, = ChangeHistory(self.library).entries()
        self.assertEqual((row["id"], row["receipt"], row["to_version"]), (KEY, token, "3"))
        self.assertEqual(read_json(history.path)["installation"], self.library.file.stem)

    def test_history_refuses_the_other_spelling_with_another_build(self):
        token = "b" * 32
        self.receipt(token, game=self.other, build=OTHER_BUILD)
        history = ChangeHistory(self.library)
        self.assertFalse(history.record(token, self.entry()))
        self.assertEqual(history.entries(), [])
        self.assertFalse(history.path.exists())


class RedundantSeparatorSpellingTests(SameInstallationOtherSpelling, unittest.TestCase):
    """Every platform: the root with a trailing separator (no link, no `..`)."""

    def other_spelling(self, path):
        return str(path) + os.sep

    def test_each_redundant_separator_spelling_loads(self):
        plan = self.add_plan()
        for label, spelling in (("trailing separator", str(self.root) + os.sep),
                                ("current-folder step", os.path.join(str(self.root.parent), ".", self.root.name)),
                                ("doubled separator", str(self.root.parent) + os.sep * 2 + self.root.name)):
            with self.subTest(label):
                self.assertNotEqual(spelling, str(self.root))
                plan_id, _ = self.stored(plan, game=spelling)
                self.assertEqual(self.flow.load(plan_id)["game"], spelling)


class ShortSpellingTests(SameInstallationOtherSpelling, unittest.TestCase):
    """Windows with 8.3 names only: the GetShortPathNameW spelling of the long-named root."""

    def other_spelling(self, path):
        return self.short(path)


class CaseSpellingTests(SameInstallationOtherSpelling, unittest.TestCase):
    """Windows only: the root in other letter case (NTFS names are case-insensitive)."""

    def other_spelling(self, path):
        if os.name != "nt":
            self.skipTest("letter case names another path off Windows")
        spelling = str(path).swapcase()
        if not os.path.isdir(spelling):
            self.skipTest("this folder is case-sensitive")
        return spelling


class OtherInstallationTests(Installation, unittest.TestCase):
    """Every platform: what is not this installation still refuses, before and after KG-01d."""

    def second_root(self):
        second = self.long_root("KG01D second ") / "World of Warcraft" / "_forever_"
        (second / "Interface" / "AddOns").mkdir(parents=True)
        return second

    def unknown_spellings(self):
        return {"second installation": str(self.second_root()),
                "missing folder": str(self.root.parent / "_missing_"),
                "relative": "_forever_",
                "traversal": str(self.root / ".." / self.root.name),
                "empty": "", "none": None}

    def test_control_plan_loads(self):
        self.assertEqual(self.flow.load(self.add_plan()["id"])["game"], str(self.root))

    def test_other_installation_build_or_unknown_spelling_refuses_every_plan_kind(self):
        for kind, make in (("add", self.add_plan), ("adopt", self.adopt_plan), ("remove", self.remove_plan)):
            plan = make()
            for label, spelling in self.unknown_spellings().items():
                with self.subTest(kind=kind, game=label):
                    self.assert_refused(self.stored(plan, game=spelling)[0])
            with self.subTest(kind=kind, build=OTHER_BUILD):
                self.assert_refused(self.stored(plan, build=OTHER_BUILD)[0])
            with self.subTest(kind=kind, game="absent"):
                body = {key: value for key, value in plan.items() if key not in ("id", "game")}
                body["id"] = identity(body)
                write_json(self.flow.home / f"{body['id']}.json", body)
                self.assert_refused(body["id"])  # Was a KeyError before KG-01d; now the same refusal.
        self.assertEqual(sorted(path.name for path in self.game.addons.iterdir()), ["Adopted", "Example"])
        self.assertEqual([row["folders"] for row in self.library.read()["packages"].values()],
                         [{"Example": unittest.mock.ANY}])  # The refused adopt and remove changed nothing.

    def test_tampered_plan_id_or_body_refuses(self):
        plan = self.add_plan()
        path = self.flow.home / f"{plan['id']}.json"
        write_json(path, {**read_json(path), "action": "remove"})
        self.assert_refused(plan["id"])
        other_id = "e" * 64
        write_json(self.flow.home / f"{other_id}.json", {**plan, "id": other_id})
        self.assert_refused(other_id)
        self.assertEqual(self.library.read()["packages"], {})

    def test_history_refuses_another_installation_or_build(self):
        for token, target in (("a" * 32, {"game": str(self.second_root())}), ("b" * 32, {"build": OTHER_BUILD}),
                              ("d" * 32, {"game": str(self.root.parent / "_missing_")})):
            with self.subTest(target=target):
                self.receipt(token, **target)
                history = ChangeHistory(self.library)
                self.assertFalse(history.record(token, self.entry()))
                self.assertEqual(history.entries(), [])
                self.assertFalse(history.path.exists())


class LinkedSpellingTests(Installation, unittest.TestCase):
    """A recorded game reached through a symlink (Linux) or junction (unprivileged Windows) is not this
    installation: Library.same_game refuses the link on the spelling as given and never resolves it."""

    def linked_spellings(self):
        to_root = self.home / "root link"
        make_dir_link(self, self.root, to_root)
        self.addCleanup(remove_dir_link, to_root)
        to_parent = self.home / "parent link"
        make_dir_link(self, self.root.parent, to_parent)
        self.addCleanup(remove_dir_link, to_parent)
        return {"link to the root": str(to_root), "link to an ancestor": str(to_parent / self.root.name)}

    def test_linked_plan_game_refuses(self):
        spellings = self.linked_spellings()
        for kind, make in (("add", self.add_plan), ("adopt", self.adopt_plan)):
            plan = make()
            for label, spelling in spellings.items():
                with self.subTest(kind=kind, game=label):
                    self.assertFalse(self.library.same_game(spelling))
                    self.assert_refused(self.stored(plan, game=spelling)[0])
        self.assertEqual(self.library.read()["packages"], {})

    def test_linked_receipt_game_is_not_recorded(self):
        for token, (label, spelling) in zip(("a" * 32, "b" * 32), self.linked_spellings().items()):
            with self.subTest(game=label):
                self.receipt(token, game=spelling)
                history = ChangeHistory(self.library)
                self.assertFalse(history.record(token, self.entry()))
                self.assertEqual(history.entries(), [])
                self.assertFalse(history.path.exists())


if __name__ == "__main__":
    unittest.main()
