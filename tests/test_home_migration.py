"""App ID migration, slice 1: the data-folder copy, against synthetic folders in a scratch dir only."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))
import home_migration as hm
from home_migration import DONE, STARTED, Outcome, migrate_home

MIGRATED = Outcome("migrated", 7)  # the seven FIXTURE files outside the top-level SKIPPED names
FIXTURE = {"desktop.json": b"{}", "libraries/a.json": b"[1]", "libraries/b.json": b"[2]", "changes/c.json": b"{}",
           "recovery/t1/receipt.json": b"{}", "recovery/writer.lock": b"nested", "notes/na\u00efve \u00e9t\u00e9.txt": b"",
           "writer.lock": b"", "update-job.lock": b"", "guild-sharing.lock": b"", "EBWebView/Default/x": b"web",
           STARTED: b"stale", DONE: b"stale"}


def tree(root):
    """{relative path: sha256} of every file under root, to compare whole folders byte for byte."""
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(Path(root).rglob("*")) if p.is_file()}


def stamps(root):  # {relative path: mtime_ns} of every file and folder: a write or a new entry changes one
    return {p.relative_to(root).as_posix(): p.stat().st_mtime_ns for p in Path(root).rglob("*")}


def try_link(target, link):
    try:
        os.symlink(target, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        raise unittest.SkipTest("this account cannot make symlinks")


class HomeMigrationTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()  # under the default temp dir (the gate sets TMPDIR), never tests/
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.old, self.new = self.root / "old-id", self.root / "new-id"
        for rel, data in FIXTURE.items():
            (self.old / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.old / rel).write_bytes(data)
        (self.old / "empty-folder").mkdir()
        self.before, self.times = tree(self.old), stamps(self.old)
        self.synced = {k: v for k, v in self.before.items() if k.split("/")[0] not in hm.SKIPPED}

    def assertOldWhole(self):
        self.assertEqual((tree(self.old), stamps(self.old)), (self.before, self.times))

    def copied(self):
        return {k: v for k, v in tree(self.new).items() if k not in (STARTED, DONE)}

    def test_copies_everything_but_locks_and_web_view_once_and_leaves_old_whole(self):
        self.assertEqual(migrate_home(self.old, self.new), MIGRATED)
        self.assertEqual((self.copied(), len(self.synced)), (self.synced, 7))
        self.assertFalse((self.new / "empty-folder").exists() or (self.new / "EBWebView").exists())
        self.assertEqual(json.loads((self.new / DONE).read_text("utf-8")),
                         {"schema": 1, "from": "io.addonwell.desktop", "files": 7})
        after, times = tree(self.new), stamps(self.new)
        self.assertEqual(migrate_home(self.old, self.new), Outcome("already_migrated"))  # a second run changes nothing
        self.assertEqual((tree(self.new), stamps(self.new)), (after, times))
        self.assertOldWhole()

    def test_nothing_to_copy_creates_nothing(self):
        for folder in ("empty/only-folders", "locks/EBWebView"):
            (self.root / folder).mkdir(parents=True)
        (self.root / "locks" / "writer.lock").write_bytes(b"")
        (self.root / "a-file").write_bytes(b"x")
        for old in ("missing", "empty", "locks", "a-file"):
            self.assertEqual(migrate_home(self.root / old, self.new), Outcome("nothing_to_migrate"))
        self.assertFalse(self.new.exists())

    def test_a_new_folder_with_data_of_its_own_is_never_merged(self):
        (self.new / "deep").mkdir(parents=True)
        (self.new / "deep" / "desktop.json").write_bytes(b'{"own": 1}')
        plain, own = self.root / "plain-file", tree(self.new)
        plain.write_bytes(b"own")
        for new in (self.new, plain):
            self.assertEqual(migrate_home(self.old, new), Outcome("conflict"))
        self.assertEqual((tree(self.new), plain.read_bytes()), (own, b"own"))
        self.assertOldWhole()

    def test_a_new_folder_with_only_a_lock_and_web_view_profile_still_migrates(self):
        (self.new / "EBWebView").mkdir(parents=True)
        (self.new / "EBWebView" / "own").write_bytes(b"own web")
        (self.new / "writer.lock").write_bytes(b"")
        self.assertEqual(migrate_home(self.old, self.new), MIGRATED)
        self.assertEqual((self.new / "EBWebView" / "own").read_bytes(), b"own web")

    def crash_on(self, n, cut=False):  # the copy fails on the n-th file (after a half `.part` when cut); returns it
        calls = []
        def dying(src, dst):
            calls.append(src)
            if len(calls) == n:
                if cut:
                    Path(dst).write_bytes(b"cut")
                raise OSError("disk gone")
            shutil.copy2(src, dst)
        with self.assertRaises(OSError):
            migrate_home(self.old, self.new, copy=dying)
        self.assertOldWhole()
        self.assertEqual(((self.new / STARTED).is_file(), (self.new / DONE).exists()), (True, False))
        return Path(calls[-1]).relative_to(self.old)

    def test_a_crash_mid_copy_leaves_old_whole_and_a_rerun_finishes(self):
        self.crash_on(3)
        again = []
        self.assertEqual(migrate_home(self.old, self.new, copy=lambda s, d: (again.append(s), shutil.copy2(s, d))), MIGRATED)
        self.assertEqual((len(again), self.copied()), (7 - 2, self.synced))  # only the files the crash did not finish
        self.assertOldWhole()

    def test_a_bad_copy_is_caught_by_the_read_back_and_never_marked_done(self):
        corrupt = migrate_home(self.old, self.new, copy=lambda src, dst: Path(dst).write_bytes(b"not the same"))
        self.assertEqual(corrupt.status, "verify_failed")
        self.assertFalse((self.new / DONE).exists())
        self.assertOldWhole()
        self.assertEqual((migrate_home(self.old, self.new), self.copied()), (MIGRATED, self.synced))

    def test_the_same_folder_or_one_inside_the_other_is_refused(self):
        for old, new in ((self.old, self.old), (self.old, str(self.old / "inner" / "..")), (self.old, self.old / "inner"),
                         (self.old, self.root), (self.old / "libraries", self.old)):
            self.assertEqual(migrate_home(old, new), Outcome("same_folder"))
        self.assertOldWhole()

    def test_a_link_in_either_folder_refuses_the_copy_even_after_a_crash(self):
        (outside := self.root / "outside").mkdir()
        try_link(outside, self.root / "linked-new")
        for new in (self.root / "linked-new", self.root / "linked-new" / "inner"):
            self.assertEqual(migrate_home(self.old, new), Outcome("refused_link"))
        self.crash_on(1)
        try_link(outside, self.new / "libraries")  # planted after the crash, when STARTED says new is ours
        self.assertEqual(migrate_home(self.old, self.new), Outcome("refused_link"))
        try_link(outside, self.old / "linked")
        self.assertEqual(migrate_home(self.old, self.root / "fresh"), Outcome("refused_link"))
        self.assertFalse((self.root / "fresh").exists())
        self.assertEqual((list(outside.iterdir()), (self.new / DONE).exists()), ([], False))

    def test_a_cut_short_copy_is_overwritten_by_the_rerun_and_nothing_is_ever_deleted(self):
        refuse = Mock(side_effect=AssertionError("the migrator deleted something"))
        with patch.multiple(os, remove=refuse, unlink=refuse, rmdir=refuse), patch.object(shutil, "rmtree", refuse):
            rel = self.crash_on(4, cut=True)
            self.assertEqual((self.new / rel.with_name(rel.name + ".part")).read_bytes(), b"cut")
            self.assertFalse((self.new / rel).exists())  # a final name never holds a half file
            self.assertEqual((migrate_home(self.old, self.new), self.copied()), (MIGRATED, self.synced))
            self.assertEqual(migrate_home(self.old, self.new), Outcome("already_migrated"))
        self.assertOldWhole()

    def test_no_real_path_no_delete_call_and_nothing_else_imports_the_module(self):
        source = Path(hm.__file__).read_text(encoding="utf-8")
        self.assertNotRegex(source, r"(?i)c:\\users|/home/|appdata")  # no real path, and no delete, move or rename call:
        self.assertNotRegex(source, r"os\.remove|os\.unlink|os\.rmdir|rmtree|shutil\.move|\.unlink\(|\.rmdir\(|rename\(")
        self.assertEqual(migrate_home(self.old, self.new), MIGRATED)
        self.assertNotIn(str(self.root), (self.new / DONE).read_text(encoding="utf-8"))
        scratch, temp = self.root.resolve(), Path(tempfile.gettempdir()).resolve()
        self.assertEqual((scratch.is_relative_to(temp), scratch.is_relative_to(REPO)), (True, False))
        mine = {Path(__file__).resolve(), Path(hm.__file__).resolve()}
        wired = [p.name for p in [*(REPO / "tools").rglob("*.py"), *(REPO / "tests").glob("*.py")]
                 if p.resolve() not in mine and "home_migration" in p.read_text(encoding="utf-8", errors="replace")]
        self.assertEqual(wired, [])  # wiring it in is a later slice


if __name__ == "__main__":
    unittest.main()
