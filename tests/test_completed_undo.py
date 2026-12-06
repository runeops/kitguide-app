"""Completed Undo on a disposable Forever client and private library."""

from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from addon_files import StewardError, read_json, write_json
from portable_steward.library import COMPLETED_LIMIT, Game, Library, ordinary_tree


class CompletedUndoTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.game = Game(self.root / "game/_forever_", "1.60.1.70938")
        self.library = Library(self.root / "private", self.game)
        for name, result in (("find", self.game), ("require_closed", None)):
            mocked = patch.object(Game, name, return_value=result)
            mocked.start()
            self.addCleanup(mocked.stop)

    def apply_release(self, name, version, old=None, *, extra=None, dependency=None):
        archive = self.root / "release.zip"
        with ZipFile(archive, "w") as bundle:
            for folder in (name, extra) if extra else (name,):
                toc = f"## Interface: 16001\n## Version: {version}\n"
                if dependency:
                    toc += f"## Dependencies: {dependency}\n"
                bundle.writestr(f"{folder}/{folder}.toc", toc)
        preview = self.library.inspect(archive, name=name, source=f"https://github.com/test/{name}", version=version)
        return self.library.change(preview, old)

    def backup(self, receipt):
        return self.library.home / "recovery" / receipt

    def undo(self, receipt):
        return self.library.undo_apply(receipt, self.library.undo_preview(receipt)["id"])

    def test_update_restores_only_exact_affected_rows_and_folders(self):
        key = self.apply_release("Example", "1")
        self.library.save_source(key, "https://github.com/other/Example")
        before = self.library.read()["packages"][key]
        source = self.apply_release("Example", "2", key, extra="ExampleExtra")
        review = self.library.undo_preview(source)
        self.assertEqual(review["addons"], [{"name": "Example", "from_version": "2", "to_version": "1"}])
        self.assertEqual(review["folders"], [{"name": "Example", "action": "replace"},
                                              {"name": "ExampleExtra", "action": "remove"}])
        unaffected_key = self.apply_release("Unrelated", "4")
        unaffected = self.library.read()["packages"][unaffected_key]
        # AW-12: another install after the review changes the rows and folders it saw, so the review is stale.
        with self.assertRaisesRegex(StewardError, "review changed") as stale:
            self.library.undo_apply(source, review["id"])
        self.assertEqual(stale.exception.issue_kind, "stale_review")
        self.assertIsNotNone(ordinary_tree(self.game.addons / "ExampleExtra"))
        review = self.library.undo_preview(source)
        result = self.library.undo_apply(source, review["id"])
        self.assertEqual(self.library.read()["packages"], {key: before, unaffected_key: unaffected})
        self.assertEqual(ordinary_tree(self.game.addons / "Example"), before["folders"]["Example"])
        self.assertFalse((self.game.addons / "ExampleExtra").exists())
        self.assertEqual(read_json(self.backup(result["receipt"]) / "receipt.json")["undo_of"], source)
        self.assertEqual(self.library.undo_history(), {"entries": []})

    def test_grouped_and_single_removal(self):
        first = self.apply_release("First", "1")
        second = self.apply_release("Second", "5", dependency="First")
        originals = self.library.read()["packages"]
        self.library.remove_many([first, second])
        receipt = self.library.read()["last_recovery"]
        review = self.library.undo_preview(receipt)
        self.assertEqual(review["action"], "remove")
        self.assertEqual({(row["name"], row["from_version"], row["to_version"]) for row in review["addons"]},
                         {("First", None, "1"), ("Second", None, "5")})
        self.assertEqual(review["folders"], [{"name": "First", "action": "restore"},
                                              {"name": "Second", "action": "restore"}])
        self.library.undo_apply(receipt, review["id"])
        self.assertEqual(self.library.read()["packages"], originals)
        single = self.library.change(package_id=second)
        self.undo(single)
        self.assertEqual(self.library.read()["packages"], originals)

    def test_legacy_pointer_and_unproven_receipt(self):
        """AW-12: a library from an older Addonwell stored no fingerprint, so none of its changes is undoable."""
        key = self.apply_release("Example", "1")
        receipt = self.apply_release("Example", "2", key)
        orphan = "a" * 32
        shutil.copytree(self.backup(receipt), self.backup(orphan))
        state = self.library.read()
        del state["completed_history"]
        write_json(self.library.file, state)
        self.assertEqual(state["last_recovery"], receipt)
        self.assertEqual(self.library.undo_history(), {"entries": []})
        library, folder = self.library.file.read_bytes(), ordinary_tree(self.game.addons / "Example")
        for token in (receipt, orphan):
            for attempt in (lambda: self.library.undo_preview(token), lambda: self.library.undo_apply(token, "0" * 64)):
                with self.assertRaisesRegex(StewardError, "older Addonwell without a fingerprint") as refused:
                    attempt()
                self.assertEqual(refused.exception.issue_kind, "receipt_unverified")
                self.assertEqual(self.library.file.read_bytes(), library)
                self.assertEqual(ordinary_tree(self.game.addons / "Example"), folder)
        # The next commit starts the history with only its own entry; the legacy receipt is not seeded.
        third = self.apply_release("Example", "3", key)
        self.assertEqual([proof["id"] for proof in self.library.read()["completed_history"]], [third])
        self.assertEqual(self.library.read()["last_recovery"], third)
        with self.assertRaises(StewardError) as refused:
            self.library.undo_preview(receipt)
        self.assertEqual(refused.exception.issue_kind, "receipt_unverified")
        self.undo(third)
        self.assertEqual(self.library.read()["packages"][key]["version"], "2")

    def test_later_dependency_blocks_update_undo(self):
        key = self.apply_release("Example", "1")
        receipt = self.apply_release("Example", "2", key, extra="Extra")
        review = self.library.undo_preview(receipt)
        self.apply_release("Consumer", "1", dependency="Extra")
        with self.assertRaisesRegex(StewardError, "Consumer still depends"):
            self.library.undo_apply(receipt, review["id"])

    def test_missing_dependency_blocks_removal_undo(self):
        first = self.apply_release("First", "1")
        second = self.apply_release("Second", "1", dependency="First")
        receipt = self.library.change(package_id=second)
        self.library.change(package_id=first)
        with self.assertRaisesRegex(StewardError, "Second needs first"):
            self.library.undo_preview(receipt)

    def test_stale_review_preference_drift_and_tampering(self):
        key = self.apply_release("Example", "1")
        receipt = self.apply_release("Example", "2", key)
        review = self.library.undo_preview(receipt)
        with self.assertRaisesRegex(StewardError, "review changed"):
            self.library.undo_apply(receipt, "other-review")
        toc = self.backup(receipt) / "Example/Example.toc"
        original = toc.read_bytes()
        toc.write_text("changed")
        with self.assertRaisesRegex(StewardError, "differs"):
            self.library.undo_apply(receipt, review["id"])
        toc.write_bytes(original)
        self.library.save_source(key, "https://github.com/other/Example")
        with self.assertRaisesRegex(StewardError, "changed after"):
            self.library.undo_apply(receipt, review["id"])
        with (self.backup(receipt) / "receipt.json").open("a") as record:
            record.write(" ")
        self.assertEqual(self.library.undo_history(), {"entries": []})

    def test_collision_protection_game_open_build_and_space(self):
        key = self.apply_release("Example", "1")
        receipt = self.library.change(package_id=key)
        path = self.game.addons / "Example"
        path.mkdir()
        with self.assertRaisesRegex(StewardError, "already installed"):
            self.library.undo_preview(receipt)
        path.rmdir()
        protect = self.library.file.with_suffix(".protected.json")
        write_json(protect, ["example"])
        with self.assertRaisesRegex(StewardError, "protected"):
            self.library.undo_preview(receipt)
        protect.unlink()
        # AW-12: the review itself needs a closed game, and apply still checks again on its own.
        review = self.library.undo_preview(receipt)
        with patch.object(Game, "require_closed", side_effect=StewardError("game open")):
            with self.assertRaisesRegex(StewardError, "game open"):
                self.library.undo_preview(receipt)
            with self.assertRaisesRegex(StewardError, "game open"):
                self.library.undo_apply(receipt, review["id"])
        with patch.object(Game, "find", return_value=Game(self.game.root, "1.60.2.1")):
            with self.assertRaisesRegex(StewardError, "current Forever client"):
                self.library.undo_preview(receipt)
        with patch("portable_steward.library.require_space", side_effect=StewardError("low space")):
            with self.assertRaisesRegex(StewardError, "low space"):
                self.library.undo_preview(receipt)

    def test_interrupted_undo_recovery_preserves_original_commit_proof(self):
        key = self.apply_release("Example", "1")
        receipt = self.apply_release("Example", "2", key, extra="Extra")
        review = self.library.undo_preview(receipt)
        for boundary in ("journal_written", "old_folder_saved", "new_folder_placed", "before_commit"):
            with self.subTest(boundary=boundary):
                def interrupt(point):
                    if point == boundary:
                        raise OSError("interrupted undo")

                with patch.object(self.library, "checkpoint", side_effect=interrupt):
                    with self.assertRaisesRegex(OSError, "interrupted undo"):
                        self.library.undo_apply(receipt, review["id"])
                reopened = Library(self.library.home, self.game)
                pending = reopened.recovery_status()["pending"]
                self.assertTrue(pending["can_recover"])
                self.assertEqual([row["receipt"] for row in reopened.undo_history()["entries"]], [receipt])
                with self.assertRaisesRegex(StewardError, "interrupted change"):
                    reopened.undo_preview(receipt)
                reopened.recover(pending["id"])
                self.assertEqual(reopened.read()["packages"][key]["version"], "2")
        self.library.undo_apply(receipt, review["id"])
        self.assertEqual(self.library.read()["packages"][key]["version"], "1")

    def test_completed_index_is_bounded(self):
        key = self.apply_release("Example", "1")
        first_update = self.apply_release("Example", "2", key)
        for version in range(3, COMPLETED_LIMIT + 4):
            self.apply_release("Example", str(version), key)
        self.assertEqual(len(self.library.read()["completed_history"]), COMPLETED_LIMIT)
        entries = self.library.undo_history()["entries"]
        self.assertEqual(len(entries), COMPLETED_LIMIT)
        self.assertNotIn(first_update, {row["receipt"] for row in entries})
        self.apply_release("Unrelated", "1")
        self.assertEqual(self.library.undo_history()["entries"], entries)


if __name__ == "__main__":
    unittest.main()
