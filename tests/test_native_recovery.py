"""Read-only recovery evidence and retryable rollback on a temporary installation."""

from datetime import datetime
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from addon_files import StewardError, write_json
from portable_steward.library import Game, Library, ordinary_tree


class NativeRecoveryTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(scratch.cleanup)
        root = Path(scratch.name)
        self.game = Game(root / "game/_forever_", "1.60.1.70938")
        self.library = Library(root / "private", self.game)
        self.key = "1" * 32
        source = "https://github.com/example/addon"
        before = {}
        archive = root / "release.zip"
        with ZipFile(archive, "w") as bundle:
            for name in ("Example", "ExampleOptions"):
                folder = self.game.addons / name
                folder.mkdir(parents=True)
                (folder / f"{name}.toc").write_text("## Interface: 16001\n## Version: 1\n", encoding="utf-8")
                before[name] = ordinary_tree(folder)
                bundle.writestr(f"{name}/{name}.toc", "## Interface: 16001\n## Version: 2\n")
        self.packages = {self.key: {"name": "Example", "source": source, "version": "1", "folders": before}}
        write_json(self.library.file, {"schema": 1, "packages": self.packages, "pending": None})
        self.preview = self.library.inspect(archive, name="Example", source=source, version="2")
        for method, value in (("find", self.game), ("require_closed", None)):
            mocked = patch.object(Game, method, return_value=value)
            mocked.start()
            self.addCleanup(mocked.stop)

    def interrupt_update(self, boundary):
        with patch.object(self.library, "checkpoint", side_effect=self.interrupt_at(boundary)):
            with self.assertRaisesRegex(OSError, "simulated interruption"):
                self.library.change(self.preview, self.key)
        return self.library.read()["pending"]["token"]

    @staticmethod
    def interrupt_at(boundary):
        def interrupt(point):
            if point == boundary:
                raise OSError("simulated interruption")
        return interrupt

    def test_report_uses_current_evidence_at_all_four_interruption_boundaries(self):
        cases = {
            "journal_written": ("previous", "previous"),
            "old_folder_saved": ("awaiting_restore", "previous"),
            "new_folder_placed": ("replacement", "awaiting_restore"),
            "before_commit": ("replacement", "replacement"),
        }
        for boundary, expected in cases.items():
            with self.subTest(boundary=boundary):
                token = self.interrupt_update(boundary)
                reopened = Library(self.library.home, self.game)
                before_status = ordinary_tree(self.game.root)
                status = reopened.recovery_status()["pending"]
                self.assertEqual(status["id"], token)
                self.assertIsNotNone(datetime.fromisoformat(status["started_at"]).tzinfo)
                self.assertEqual(tuple(row["state"] for row in status["folders"]), expected)
                self.assertTrue(status["can_recover"])
                self.assertEqual(before_status, ordinary_tree(self.game.root))
                result = reopened.recover(expected=token)
                self.assertEqual(result["receipt"], token)
                self.assertEqual(reopened.read()["packages"], self.packages)
                after = Library(self.library.home, self.game).recovery_status()
                self.assertIsNone(after["pending"])
                self.assertEqual(after["last_recovered"]["id"], token)
                self.assertEqual(after["last_recovered"]["folders"], ["Example", "ExampleOptions"])
                self.assertIsNotNone(datetime.fromisoformat(after["last_recovered"]["recovered_at"]).tzinfo)

    def test_changed_later_folder_blocks_all_renames_even_with_a_candidate_receipt(self):
        token = self.interrupt_update("before_commit")
        (self.game.addons / "ExampleOptions" / "external.lua").write_text("external", encoding="utf-8")
        before = ordinary_tree(self.game.root)
        status = self.library.recovery_status()
        self.assertFalse(status["pending"]["can_recover"])
        self.assertEqual(status["pending"]["folders"][1]["state"], "blocked")
        self.assertIsNone(status["last_recovered"])
        with self.assertRaisesRegex(StewardError, "ExampleOptions"):
            self.library.recover(expected=token)
        self.assertEqual(ordinary_tree(self.game.root), before)

    def test_stale_token_and_invalid_previous_ownership_block_all_renames(self):
        token = self.interrupt_update("before_commit")
        before = ordinary_tree(self.game.root)
        with self.assertRaisesRegex(StewardError, "Review recovery again"):
            self.library.recover(expected="2" * 32)
        state = self.library.read()
        state["pending"]["packages_before"][self.key]["folders"] = {"Example": "not a hash"}
        write_json(self.library.file, state)
        self.assertFalse(self.library.recovery_status()["pending"]["can_recover"])
        with self.assertRaises(StewardError):
            self.library.recover(expected=token)
        self.assertEqual(ordinary_tree(self.game.root), before)

    def test_retry_after_replacement_displacement_and_accept_legacy_journal(self):
        token = self.interrupt_update("before_commit")
        state = self.library.read()
        for field in ("game", "build", "started_at", "packages_before"):
            del state["pending"][field]
        write_json(self.library.file, state)
        self.assertIsNone(self.library.recovery_status()["pending"]["started_at"])
        with patch.object(self.library, "checkpoint", side_effect=self.interrupt_at("recovery_replacement_saved")):
            with self.assertRaisesRegex(OSError, "simulated interruption"):
                self.library.recover(expected=token)
        status = self.library.recovery_status()["pending"]
        self.assertEqual(status["folders"][0]["state"], "awaiting_restore")
        self.assertTrue(status["can_recover"])
        self.assertEqual(self.library.recover(expected=token)["receipt"], token)

    def test_game_reopening_between_renames_leaves_recovery_retryable(self):
        token = self.interrupt_update("before_commit")
        with patch.object(Game, "require_closed", side_effect=(None, None, StewardError("WoW reopened"))):
            with self.assertRaisesRegex(StewardError, "WoW reopened"):
                self.library.recover(expected=token)
        status = self.library.recovery_status()
        self.assertIsNone(status["last_recovered"])
        self.assertEqual(status["pending"]["folders"][0]["state"], "awaiting_restore")
        self.assertEqual(status["pending"]["folders"][1]["state"], "replacement")
        self.assertEqual(self.library.recover(expected=token)["receipt"], token)

    def test_fresh_journal_is_bound_to_the_installation_build(self):
        token = self.interrupt_update("before_commit")
        updated_game = Game(self.game.root, "1.60.1.70939")
        reopened = Library(self.library.home, updated_game)
        before = ordinary_tree(self.game.root)
        self.assertFalse(reopened.recovery_status()["pending"]["can_recover"])
        with patch.object(Game, "find", return_value=updated_game):
            with self.assertRaises(StewardError):
                reopened.recover(expected=token)
        self.assertEqual(ordinary_tree(self.game.root), before)


if __name__ == "__main__":
    unittest.main()
