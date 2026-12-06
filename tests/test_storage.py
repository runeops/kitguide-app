"""Dispose of every test fixture without writing to the real game or manager."""

from collections import namedtuple
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from addon_files import StewardError
from portable_steward.library import Game, Library, ordinary_tree
from portable_steward.storage import RESERVE_BYTES, require_space


Usage = namedtuple("Usage", "free")


class StorageTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.game = Game(self.root / "Forever", "1.60.1.70938")
        self.game.addons.mkdir(parents=True)
        self.library = Library(self.root / "manager", self.game)

    def preview(self, version):
        archive = self.root / f"release-{version}.zip"
        with ZipFile(archive, "w") as bundle:
            bundle.writestr("Example/Example.toc", f"## Interface: 16001\n## Version: {version}\n")
            bundle.writestr("Example/Main.lua", f"-- Version {version}")
        return self.library.inspect(archive, name="Example", source="https://github.com/test/example")

    def test_combines_same_volume_and_keeps_distinct_volumes_independent(self):
        first = self.root / "first"
        second = self.root / "second"
        first.mkdir()
        second.mkdir()
        with patch("portable_steward.storage.shutil.disk_usage", return_value=Usage(RESERVE_BYTES + 11)):
            with patch("portable_steward.storage.volume_for", return_value="same"):
                with self.assertRaises(StewardError) as caught:
                    require_space((first / "new", 6, "review"), (second, 6, "recovery"))
                self.assertEqual(caught.exception.issue_kind, "low_space")
                self.assertIn("review and recovery", str(caught.exception))
                require_space((first, 6, "review"), (second, 5, "recovery"))
            with patch("portable_steward.storage.volume_for", side_effect=lambda path: path):
                require_space((first / "new", 6, "review"), (second, 6, "recovery"))

    def test_review_checks_space_before_unpacking(self):
        preview = self.preview("1")
        self.assertFalse(self.library.home.exists())
        with patch("portable_steward.storage.shutil.disk_usage", return_value=Usage(RESERVE_BYTES)):
            with self.assertRaises(StewardError) as caught:
                self.library.review(preview)
        self.assertEqual(caught.exception.issue_kind, "low_space")
        self.assertFalse(self.library.home.exists())

    def test_update_counts_owned_tree_before_game_writes(self):
        original = self.preview("1")
        with patch.object(Game, "find", return_value=self.game), patch.object(Game, "require_closed"):
            key = self.library.change(original)
            before = self.library.file.read_bytes()
            folder = self.game.addons / "Example"
            previous = ordinary_tree(folder)
            recovery_bytes = sum(item.stat().st_size for item in folder.iterdir())
            replacement = self.preview("2")
            free = RESERVE_BYTES + replacement["audit"]["expanded_bytes"] + recovery_bytes - 1
            with patch("portable_steward.storage.shutil.disk_usage", return_value=Usage(free)):
                with self.assertRaises(StewardError) as caught:
                    self.library.change(replacement, key)
        self.assertEqual(caught.exception.issue_kind, "low_space")
        self.assertEqual(before, self.library.file.read_bytes())
        self.assertEqual(previous, ordinary_tree(folder))
        self.assertEqual([], list(self.game.addons.parent.glob(".steward-*")))
