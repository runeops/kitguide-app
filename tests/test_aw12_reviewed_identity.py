"""AW-12 fixup: a folder that changes after review is never moved, and partial moves are put back.

`place_change` checks every owned folder before its journal, then again immediately before and after each
move. A mismatch before any new folder is placed withdraws the change: already-moved folders go back, the
journal is cleared, and the library reads exactly as before. Assertions read the disposable installation and
private library directly.
"""

import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from addon_files import StewardError
from portable_steward.library import Game, Library, ordinary_tree
import test_aw12_completed_undo as aw12

tree_bytes = aw12.tree_bytes
EDIT = b"-- edited by hand after review\n"


class ReviewedIdentityTests(aw12.Fixture):
    def two_folder_install(self):
        """Example 1, then Example 2 with ExampleExtra: Undo and the next update both move two folders."""
        key, receipt = self.update_pair()
        return key, receipt, self.library.read()

    def changes(self, key, receipt):
        """Undo, a normal update and a normal removal, each moving Example and ExampleExtra."""
        return {
            "undo": lambda: self.library.undo_apply(receipt, self.library.undo_preview(receipt)["id"]),
            "update": lambda: self.apply_release("Example", "3", key, extra="ExampleExtra"),
            "remove": lambda: self.library.change(package_id=key),
        }

    def assert_withdrawn(self, run, hook, state, edited):
        """Refused as changed_files; the edited bytes stay in AddOns and nothing else was written."""
        game = tree_bytes(self.game.root)
        library = self.library.file.read_bytes()
        recoveries = sorted((self.library.home / "recovery").iterdir())
        with patch.object(self.library, "checkpoint", side_effect=hook):
            with self.assertRaisesRegex(StewardError, "changed") as refused:
                run()
        self.assertEqual(refused.exception.issue_kind, "changed_files", str(refused.exception))
        self.assertRegex(str(refused.exception), "left where they were")
        # `edited` may be filled by the hook, so the expectation is built once the change has run.
        expected = game | {f"Interface/AddOns/{name}/local.lua": EDIT for name in edited}
        # Every folder is where the user had it, the edited one with the user's bytes; no replacement exists.
        self.assertEqual(tree_bytes(self.game.root), expected)
        self.assertEqual(list(self.game.addons.parent.glob(".steward-*")), [])
        self.assertIsNone(self.library.read()["pending"])
        self.assertFalse(self.library.journal_pending())
        self.assertEqual(self.library.read(), state)
        self.assertEqual(self.library.file.read_bytes(), library)
        self.assertEqual(self.library.read()["completed_history"], state["completed_history"])
        self.assertEqual(sorted((self.library.home / "recovery").iterdir()), recoveries)
        for name in edited:
            (self.game.addons / name / "local.lua").unlink()

    def edit(self, name):
        (self.game.addons / name / "local.lua").write_bytes(EDIT)

    def test_folder_edited_right_after_the_journal_is_never_moved(self):
        key, receipt, state = self.two_folder_install()
        for change, run in self.changes(key, receipt).items():
            for point in ("journal_written", "before_old_folder_saved"):
                with self.subTest(change=change, point=point):
                    edited = []

                    def hook(at):
                        if at == point and not edited:
                            edited.append("Example")
                            self.edit("Example")

                    self.assert_withdrawn(run, hook, state, ["Example"])
        # Nothing was consumed: the original Undo still reviews and applies.
        self.undo(receipt)
        self.assertEqual(self.library.read()["packages"][key]["version"], "1")

    def test_second_folder_edited_after_the_first_was_moved_puts_the_first_back(self):
        key, receipt, state = self.two_folder_install()
        for change, run in self.changes(key, receipt).items():
            with self.subTest(change=change):
                edited = []

                def hook(at):
                    if at == "old_folder_saved" and not edited:
                        # The first folder is in the workspace now; the other is still in AddOns.
                        moved = [name for name in ("Example", "ExampleExtra")
                                 if not (self.game.addons / name).exists()]
                        self.assertEqual(len(moved), 1)
                        remaining = ({"Example", "ExampleExtra"} - set(moved)).pop()
                        edited.append(remaining)
                        self.edit(remaining)

                self.assert_withdrawn(run, hook, state, edited)
                self.assertEqual(len(edited), 1)
        self.undo(receipt)
        self.assertEqual(self.library.read()["packages"][key]["version"], "1")

    def test_prepared_files_that_change_before_placement_withdraw_the_change(self):
        key, receipt, state = self.two_folder_install()
        for change, run in self.changes(key, receipt).items():
            if change == "remove":
                continue  # A removal places no folder.
            with self.subTest(change=change):
                def hook(at):
                    if at == "journal_written":
                        staged, = self.game.addons.parent.glob(".steward-*/new/Example")
                        (staged / "extra.lua").write_bytes(b"-- injected\n")

                self.assert_withdrawn(run, hook, state, [])

    def test_a_folder_that_cannot_go_back_leaves_a_journal_recover_restores(self):
        key, receipt, state = self.two_folder_install()
        folders = {name: ordinary_tree(self.game.addons / name) for name in ("Example", "ExampleExtra")}
        review = self.library.undo_preview(receipt)
        moved, opened = [], []

        def hook(at):
            if at == "old_folder_saved" and not moved:
                moved.extend(name for name in folders if not (self.game.addons / name).exists())
                self.edit(({"Example", "ExampleExtra"} - set(moved)).pop())
                opened.append(0)

        def closed():
            # The loop's own check passes; WoW opens before the first folder could be put back.
            if opened:
                opened[0] += 1
                if opened[0] >= 2:
                    raise StewardError("Exit WoW", issue_kind="game_open")

        with patch.object(self.library, "checkpoint", side_effect=hook), \
             patch.object(Game, "require_closed", side_effect=closed):
            with self.assertRaisesRegex(StewardError, "Recover the interrupted change") as refused:
                self.library.undo_apply(receipt, review["id"])
        self.assertEqual(refused.exception.issue_kind, "changed_files")
        self.assertTrue(self.library.journal_pending())
        # The journal names only the folder Steward moved, so Recover is not held by the user's edit.
        status = self.library.recovery_status()["pending"]
        self.assertEqual(status["folders"], [{"name": moved[0], "state": "awaiting_restore"}])
        self.assertTrue(status["can_recover"])
        self.library.recover(status["id"])
        after = self.library.read()
        self.assertIsNone(after["pending"])
        self.assertEqual(after["packages"], state["packages"])
        self.assertEqual(after["completed_history"], state["completed_history"])
        self.assertEqual(ordinary_tree(self.game.addons / moved[0]), folders[moved[0]])
        other = ({"Example", "ExampleExtra"} - set(moved)).pop()
        self.assertEqual((self.game.addons / other / "local.lua").read_bytes(), EDIT)

    def test_a_folder_that_appeared_in_the_place_is_never_overwritten(self):
        key, receipt, state = self.two_folder_install()
        review = self.library.undo_preview(receipt)
        moved = []

        def hook(at):
            if at == "old_folder_saved" and not moved:
                moved.extend(name for name in ("Example", "ExampleExtra") if not (self.game.addons / name).exists())
                self.edit(({"Example", "ExampleExtra"} - set(moved)).pop())
                (self.game.addons / moved[0]).mkdir()
                (self.game.addons / moved[0] / "new.lua").write_bytes(b"-- someone else\n")

        saved = tree_bytes(self.game.addons / "Example"), tree_bytes(self.game.addons / "ExampleExtra")
        with patch.object(self.library, "checkpoint", side_effect=hook):
            with self.assertRaisesRegex(StewardError, "could not put back") as refused:
                self.library.undo_apply(receipt, review["id"])
        self.assertEqual(refused.exception.issue_kind, "changed_files")
        # The newcomer is untouched and the moved folder's bytes are kept in the workspace for inspection.
        self.assertEqual(tree_bytes(self.game.addons / moved[0]), {"new.lua": b"-- someone else\n"})
        workspace, = self.game.addons.parent.glob(".steward-*")
        original = saved[0] if moved[0] == "Example" else saved[1]
        self.assertEqual(tree_bytes(workspace / "old" / moved[0]), original)
        pending = self.library.read()["pending"]
        self.assertEqual(set(pending["before"]), {moved[0]})
        self.assertEqual(pending["after"], {})
        self.assertEqual(self.library.read()["packages"], state["packages"])
        self.assertEqual(self.library.read()["completed_history"], state["completed_history"])


    # Review 4: a saved folder goes back to AddOns only while it is exactly the recorded folder. A saved copy
    # that changed in the workspace after its move is never put back as if it were the recorded version:
    # putting back stops, the narrowed journal stays, Recover reports that folder `blocked` and holds, and
    # the library and every other file are left as they are.

    def workspace(self):
        workspace, = self.game.addons.parent.glob(".steward-*")
        return workspace

    def assert_held(self, run, hook, state, expect):
        """`expect()` (built after the run, from what the hook recorded) gives AddOns, the saved copies and
        the folder states Recover must report."""
        with patch.object(self.library, "checkpoint", side_effect=hook):
            with self.assertRaisesRegex(StewardError, "could not put back") as refused:
                run()
        self.assertEqual(refused.exception.issue_kind, "changed_files", str(refused.exception))
        addons, saved, folder_states = expect()
        after = self.library.read()
        self.assertIsNotNone(after["pending"])
        self.assertTrue(self.library.journal_pending())
        for field in ("packages", "completed_history", "last_recovery"):
            self.assertEqual(after[field], state[field], field)
        # The journal is narrowed to what Steward moved, and kept: Recover owns this state.
        self.assertEqual(set(after["pending"]["before"]), set(folder_states))
        self.assertEqual(after["pending"]["after"], {})
        status = self.library.recovery_status()["pending"]
        self.assertEqual({row["name"]: row["state"] for row in status["folders"]}, folder_states)
        self.assertFalse(status["can_recover"])
        # AddOns holds what the user had, minus the folder still in the workspace; nothing was overwritten.
        self.assertEqual(tree_bytes(self.game.addons), addons)
        for name, check in saved.items():
            check(self.workspace() / "old" / name)
        # Recover holds on the changed copy instead of restoring it, and writes nothing.
        library = self.library.file.read_bytes()
        with self.assertRaisesRegex(StewardError, "could not be verified"):
            self.library.recover(status["id"])
        self.assertEqual(self.library.file.read_bytes(), library)
        self.assertEqual(tree_bytes(self.game.addons), addons)

    def recover_once_repaired(self, state, folders):
        """With the saved copy back to its recorded bytes, Recover restores it and clears the journal."""
        status = self.library.recovery_status()["pending"]
        self.assertTrue(status["can_recover"], status)
        self.library.recover(status["id"])
        self.assertIsNone(self.library.read()["pending"])
        self.assertEqual(self.library.read()["packages"], state["packages"])
        self.assertEqual({name: ordinary_tree(self.game.addons / name) for name in folders}, folders)
        self.assertEqual(list(self.game.addons.parent.glob(".steward-*")), [])

    def test_saved_folder_changed_before_put_back_is_never_moved_back(self):
        key, receipt, state = self.two_folder_install()
        folders = {name: ordinary_tree(self.game.addons / name) for name in ("Example", "ExampleExtra")}
        originals = {name: tree_bytes(self.game.addons / name) for name in folders}
        game = tree_bytes(self.game.addons)
        parked = self.root / "parked"
        for change, run in self.changes(key, receipt).items():
            for alteration in ("edited", "linked"):
                with self.subTest(change=change, alteration=alteration):
                    moved, remaining = [], []

                    def hook(at):
                        if at == "old_folder_saved" and not moved:
                            # One folder is in the workspace, verified after its move. Alter it there, then
                            # edit the other one in AddOns so the change is withdrawn and put_back runs.
                            moved.extend(name for name in folders if not (self.game.addons / name).exists())
                            remaining.append(({"Example", "ExampleExtra"} - set(moved)).pop())
                            saved = self.workspace() / "old" / moved[0]
                            if alteration == "edited":
                                (saved / "local.lua").write_bytes(EDIT)
                            else:
                                # The same bytes behind a link are still not the recorded ordinary folder.
                                saved.rename(parked)
                                aw12.make_dir_link(self, parked, saved)
                            self.edit(remaining[0])

                    def expect():
                        name, other = moved[0], remaining[0]
                        addons = {path: data for path, data in game.items() if not path.startswith(f"{name}/")}

                        def check(path):
                            if alteration == "edited":
                                self.assertEqual(tree_bytes(path), originals[name] | {"local.lua": EDIT})
                            else:
                                self.assertTrue(aw12.is_dir_link(path))
                                self.assertEqual(tree_bytes(parked), originals[name])
                        return addons | {f"{other}/local.lua": EDIT}, {name: check}, {name: "blocked"}

                    try:
                        self.assert_held(run, hook, state, expect)
                    finally:
                        # Rolled back from any partial state, so the next case starts from the same files.
                        for workspace in self.game.addons.parent.glob(".steward-*"):
                            for name in moved:
                                aw12.put_back(parked, workspace / "old" / name)
                                (workspace / "old" / name / "local.lua").unlink(missing_ok=True)
                        for name in remaining:
                            (self.game.addons / name / "local.lua").unlink(missing_ok=True)
                        self.assertFalse(os.path.lexists(parked), "parked folder left behind")
                        if self.library.journal_pending():
                            self.recover_once_repaired(state, folders)
        self.undo(receipt)
        self.assertEqual(self.library.read()["packages"][key]["version"], "1")

    def test_first_put_back_succeeds_and_a_changed_second_saved_folder_stays_for_recover(self):
        key, receipt, state = self.two_folder_install()
        folders = {name: ordinary_tree(self.game.addons / name) for name in ("Example", "ExampleExtra")}
        originals = {name: tree_bytes(self.game.addons / name) for name in folders}
        for change, run in self.changes(key, receipt).items():
            if change == "remove":
                continue  # Withdrawn after both moves by a prepared-file change; a removal prepares none.
            with self.subTest(change=change):
                saves, put_back, altered = [], [], []

                def hook(at):
                    if at == "old_folder_saved":
                        saves.append(at)
                        if len(saves) == 2:
                            # Both folders are in the workspace; a changed prepared folder withdraws the change.
                            (self.workspace() / "new" / "Example" / "extra.lua").write_bytes(b"-- injected\n")
                    elif at == "old_folder_put_back" and not put_back:
                        # The last-moved folder went back verified; alter the one still saved.
                        put_back.extend(name for name in folders if (self.game.addons / name).exists())
                        altered.append(({"Example", "ExampleExtra"} - set(put_back)).pop())
                        (self.workspace() / "old" / altered[0] / "local.lua").write_bytes(EDIT)

                def expect():
                    self.assertEqual(len(put_back), 1)
                    back, name = put_back[0], altered[0]

                    def check(path):
                        self.assertEqual(tree_bytes(path), originals[name] | {"local.lua": EDIT})
                    return ({f"{back}/{path}": data for path, data in originals[back].items()},
                            {name: check}, {back: "previous", name: "blocked"})

                try:
                    self.assert_held(run, hook, state, expect)
                finally:
                    for workspace in self.game.addons.parent.glob(".steward-*"):
                        for name in altered:
                            (workspace / "old" / name / "local.lua").unlink(missing_ok=True)
                    if self.library.journal_pending():
                        self.recover_once_repaired(state, folders)
        self.undo(receipt)
        self.assertEqual(self.library.read()["packages"][key]["version"], "1")

    def test_a_prepared_folder_changed_during_placement_is_never_placed(self):
        """Sibling of put_back: each placement re-checks its prepared folder immediately before the move."""
        key, receipt, state = self.two_folder_install()
        folders = {name: ordinary_tree(self.game.addons / name) for name in ("Example", "ExampleExtra")}
        # The update places two folders (Undo here places only Example; a removal places none).
        run = self.changes(key, receipt)["update"]
        placed = []

        def hook(at):
            if at == "new_folder_placed" and not placed:
                placed.extend(name for name in folders if (self.game.addons / name).exists())
                other = ({"Example", "ExampleExtra"} - set(placed)).pop()
                (self.workspace() / "new" / other / "extra.lua").write_bytes(b"-- injected\n")

        with patch.object(self.library, "checkpoint", side_effect=hook):
            with self.assertRaisesRegex(StewardError, "changed before they were placed"):
                run()
        self.assertEqual(len(placed), 1)
        self.assertEqual(self.library.read()["packages"], state["packages"])
        self.assertFalse(any((self.game.addons / name / "extra.lua").exists() for name in folders))
        status = self.library.recovery_status()["pending"]
        self.assertEqual({row["name"]: row["state"] for row in status["folders"]},
                         {placed[0]: "replacement",
                          ({"Example", "ExampleExtra"} - set(placed)).pop(): "awaiting_restore"})
        self.recover_once_repaired(state, folders)
        self.undo(receipt)
        self.assertEqual(self.library.read()["packages"][key]["version"], "1")


if __name__ == "__main__":
    unittest.main()
