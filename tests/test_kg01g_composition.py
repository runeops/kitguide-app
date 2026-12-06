"""KG-01g composition: the KG-01f sibling lock callers never mask a linked TEMP lock home as busy.

sibling_guard (siblings.lock, in installation_lock_home) and Library._sibling_locks (the mover) turn a refused
lock into SiblingBusy / "another window is saving this collection". A LinkedPath from _lock_home (TEMP, or a part
of the lock home, is a link) must reach the caller unchanged: it is not busy, retrying will not help, and nothing
may be written through the link (KITGUIDE section 3 hard rule 2). A real busy sibling lock on a clean TEMP stays
busy, never a link refusal.

Every TEMP is a scratch folder (tempfile.tempdir patched) and every link target is a synthetic WoW-shaped folder in
the test's own scratch folder. Links are symlinks off Windows, junctions on unprivileged Windows (make_dir_link).
Off Windows, lock contention uses FakeMsvcrt (Windows' per-handle semantics), as the KG-01f tests do.
"""

from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from addon_files import LinkedPath, StewardError
from portable_steward.library import SIBLING_BUSY, SIBLING_LOCK, SiblingBusy, installation_lock_home, sibling_guard
from test_aw12_completed_undo import make_dir_link, remove_dir_link
from test_kg01e_library_rekey import tree
from test_kg01f_sibling_lock import SiblingLayout, real_locks
from test_kg01g_lock_home_links import LOCKS, LockHomeFixture, build_wow_shaped, names_under, tree_state

ANOTHER_WINDOW = "another window is saving this collection"


class SiblingGuardLinkTests(LockHomeFixture, unittest.TestCase):
    """sibling_guard: a linked lock home is LinkedPath, never SiblingBusy."""

    def refuse_as_link(self, link):
        with self.assertRaises(StewardError) as raised:
            with sibling_guard(self.game):
                self.fail("The sibling lock was taken through a link.")
        error = raised.exception
        self.assertIsInstance(error, LinkedPath, f"masked as {type(error).__name__}: {error}")
        self.assertNotIsInstance(error, SiblingBusy)
        self.assertNotIn(SIBLING_BUSY, str(error))
        self.assert_link_refused(sibling_guard, self.game, link, filename=SIBLING_LOCK)
        self.assertNotIn(LOCKS, names_under(self.wow_base))

    def test_temp_linked_into_wow_folder_is_a_link_not_busy_and_writes_nothing(self):
        linked_temp = self.scratch / "LinkedTemp"
        self.link(self.wow, linked_temp)
        self.use_temp(linked_temp)
        self.refuse_as_link(linked_temp)

    def test_lock_folder_linked_into_wow_folder_is_a_link_not_busy_and_writes_nothing(self):
        link = self.temp / LOCKS
        self.link(self.wow / "Interface", link)
        self.refuse_as_link(link)
        self.assertEqual(sorted(p.name for p in (self.wow / "Interface").iterdir()), ["AddOns"])

    def test_clean_temp_with_a_held_sibling_lock_is_still_busy_not_a_link(self):
        with real_locks():
            with sibling_guard(self.game):  # Another window holds the sibling lock.
                with self.assertRaises(SiblingBusy) as raised:
                    with sibling_guard(self.game):
                        self.fail("A held sibling lock was taken twice.")
        self.assertNotIsInstance(raised.exception, LinkedPath)
        self.assertEqual(str(raised.exception), SIBLING_BUSY)
        self.assertEqual(sorted(p.name for p in installation_lock_home(self.game).iterdir()), [SIBLING_LOCK])
        self.assertEqual(tree_state(self.wow_base), self.pristine)


class LinkedMoveTests(SiblingLayout, unittest.TestCase):
    """Library._sibling_locks (the mover): a linked lock home is LinkedPath, never "another window"."""

    def setUp(self):
        super().setUp()
        directory = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(directory.cleanup)
        self.scratch = Path(directory.name)
        self.wow_base = self.scratch / "World of Warcraft"
        self.wow = build_wow_shaped(self.wow_base)
        self.pristine = tree_state(self.wow_base)

    def ready_move(self):
        """A stamped collection at the old key with every sibling: _migrate takes _sibling_locks next."""
        self.stamped_alias()
        library = self.stale()
        located = library._locate()
        self.assertEqual((located.target, library._movable(self.old, located.target)), (self.new, True))
        return library, located

    def test_move_with_temp_linked_into_wow_folder_is_a_link_and_writes_nothing(self):
        library, located = self.ready_move()
        before = tree(self.home)
        linked_temp = self.scratch / "LinkedTemp"
        make_dir_link(self, self.wow, linked_temp)
        self.addCleanup(remove_dir_link, linked_temp)
        with patch("tempfile.tempdir", str(linked_temp)):
            with self.assertRaises(StewardError) as raised:
                library._migrate(located, self.old)
        error = raised.exception
        self.assertIsInstance(error, LinkedPath, f"masked as {type(error).__name__}: {error}")
        self.assertNotIn(ANOTHER_WINDOW, str(error))
        self.assertNotIn(SIBLING_BUSY, str(error))
        self.assertIn(str(linked_temp), str(error))
        self.assertIn("Nothing was changed", str(error))
        self.assertEqual(tree(self.home), before)  # No marker, copy, tombstone or lock beside the collection.
        self.assertFalse(self.new.with_suffix(".migration.json").exists())
        self.assertEqual(tree_state(self.wow_base), self.pristine)
        self.assertNotIn(SIBLING_LOCK, names_under(self.wow_base))
        self.assertNotIn(LOCKS, names_under(self.wow_base))

    def test_move_on_clean_temp_with_a_held_sibling_lock_is_still_another_window(self):
        library, located = self.ready_move()
        before = tree(self.home)
        with sibling_guard(library.game):  # Another window is saving a sibling.
            with self.assertRaises(StewardError) as raised:
                library._migrate(located, self.old)
        error = raised.exception
        self.assertNotIsInstance(error, LinkedPath)
        self.assertIn(ANOTHER_WINDOW, str(error))
        self.assertIn(SIBLING_BUSY, str(error))
        self.assertIsInstance(error.__cause__, SiblingBusy)
        self.assertEqual(tree(self.home), before)
        self.assertEqual(tree_state(self.wow_base), self.pristine)


if __name__ == "__main__":
    unittest.main()
