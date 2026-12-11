"""App ID migration, slice 1: the data-folder copy, against synthetic folders in a scratch dir only."""
import hashlib, json, os
from pathlib import Path
import shutil, sys, tempfile, unittest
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

def snap(root):
    """(sha256 of every file, mtime_ns of every file and folder) by relative path: any write or new entry shows."""
    found = sorted(Path(root).rglob("*"))
    return ({p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in found if p.is_file()},
            {p.relative_to(root).as_posix(): p.stat().st_mtime_ns for p in found})

tree = lambda root: snap(root)[0]

def try_link(target, link):
    try:
        os.symlink(target, link, target_is_directory=Path(target).is_dir())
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
        self.before = snap(self.old)
        self.synced = {k: v for k, v in self.before[0].items() if k.split("/")[0] not in hm.SKIPPED}
    def assertOldWhole(self):
        self.assertEqual(snap(self.old), self.before)
    def copied(self):
        return {k: v for k, v in tree(self.new).items() if k not in (STARTED, DONE)}
    def test_copies_everything_but_locks_and_web_view_once_and_leaves_old_whole(self):
        self.assertEqual(migrate_home(self.old, self.new), MIGRATED)
        self.assertEqual((self.copied(), len(self.synced)), (self.synced, 7))
        self.assertFalse((self.new / "empty-folder").exists() or (self.new / "EBWebView").exists())
        self.assertEqual(json.loads((self.new / DONE).read_text("utf-8")), {"schema": 1, "from": "io.addonwell.desktop", "files": 7})
        after = snap(self.new)
        self.assertEqual(migrate_home(self.old, self.new), Outcome("already_migrated"))  # a second run changes nothing
        self.assertEqual(snap(self.new), after)
        self.assertOldWhole()
    def test_done_but_no_longer_the_old_data_aborts_loudly_and_touches_nothing(self):
        migrate_home(self.old, self.new)
        for data in (b"changed", None):  # changed, then missing (None: the test removes its own scratch copy)
            (self.new / "libraries" / "a.json").write_bytes(data) if data else (self.new / "libraries" / "a.json").unlink()
            after = snap(self.new)
            self.assertRaises(hm.HomeMismatch, migrate_home, self.old, self.new)  # loud, and nothing is touched
            self.assertEqual(snap(self.new), after)
        (self.new / "libraries" / "a.json").write_bytes(b"[1]")
        self.assertEqual(migrate_home(self.old, self.new), Outcome("already_migrated"))
        self.assertOldWhole()
    def test_nothing_to_copy_creates_nothing(self):
        for folder in ("empty/only-folders", "locks/EBWebView"): (self.root / folder).mkdir(parents=True)
        (self.root / "locks" / "writer.lock").write_bytes(b"")
        (self.root / "a-file").write_bytes(b"x")
        for old in ("missing", "empty", "locks", "a-file"):
            self.assertEqual(migrate_home(self.root / old, self.new), Outcome("nothing_to_migrate"))
        self.assertFalse(self.new.exists())
    def test_a_done_marker_over_no_old_files_is_still_nothing_to_migrate(self):  # N1
        (self.root / "empty").mkdir(); self.new.mkdir(); (self.new / DONE).write_bytes(b"{}"); after = snap(self.new)
        for old in ("missing", "empty"):
            self.assertEqual(migrate_home(self.root / old, self.new), Outcome("nothing_to_migrate"))
        self.assertEqual(snap(self.new), after)
    def test_the_caches_and_scratch_folders_are_left_behind_but_a_link_in_one_still_refuses(self):
        for name in hm.CACHES:
            (self.old / name / "deep").mkdir(parents=True)
            (self.old / name / "deep" / "big.zip").write_bytes(b"cache")
        self.assertEqual(migrate_home(self.old, self.new), MIGRATED)
        self.assertEqual([p.name for p in self.new.iterdir() if p.name in hm.CACHES], [])
        (outside := self.root / "outside").write_bytes(b"x")
        try_link(outside, self.old / "workflow" / "linked")
        self.assertEqual(migrate_home(self.old, self.root / "other"), Outcome("refused_link"))
        self.assertFalse((self.root / "other").exists())
    def test_a_link_inside_the_web_view_profile_is_refused_in_old_and_in_new(self):  # N2: EBWebView is walked, never copied
        (outside := self.root / "outside").mkdir()
        for folder in ("old-in", "new-in"):
            (self.root / folder / "EBWebView" / "Default").mkdir(parents=True)
            try_link(outside, self.root / folder / "EBWebView" / "Default" / "linked")
        (self.root / "old-in" / "desktop.json").write_bytes(b"{}")
        for old, new in ((self.root / "old-in", "fresh"), (self.old, "new-in")):
            self.assertEqual(migrate_home(old, self.root / new), Outcome("refused_link"))
        self.assertEqual((list(outside.iterdir()), (self.root / "fresh").exists(), (self.root / "new-in" / STARTED).exists()), ([], False, False))
        self.assertOldWhole()
    def test_a_new_folder_with_data_of_its_own_is_never_merged(self):
        (self.new / "deep").mkdir(parents=True); (self.new / "deep" / "desktop.json").write_bytes(b'{"own": 1}')
        plain, own = self.root / "plain-file", tree(self.new)
        plain.write_bytes(b"own")
        for new in (self.new, plain):
            self.assertEqual(migrate_home(self.old, new), Outcome("conflict"))
        self.assertEqual((tree(self.new), plain.read_bytes()), (own, b"own"))
        self.assertOldWhole()
    def test_a_new_folder_with_only_a_lock_and_web_view_profile_still_migrates(self):
        (self.new / "EBWebView").mkdir(parents=True); (self.new / "EBWebView" / "own").write_bytes(b"own web")
        (self.new / "writer.lock").write_bytes(b"")
        self.assertEqual(migrate_home(self.old, self.new), MIGRATED)
        self.assertEqual((self.new / "EBWebView" / "own").read_bytes(), b"own web")
    def crash_on(self, n, cut=False):  # the copy fails on the n-th file (after a half `.part` when cut); returns it
        calls = []
        def dying(src, dst):
            calls.append(src)
            if len(calls) != n: return shutil.copy2(src, dst)
            cut and Path(dst).write_bytes(b"cut")
            raise OSError("disk gone")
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
    def test_a_folder_that_cannot_be_listed_stops_the_run_before_anything_is_written(self):
        real, bad = os.scandir, str(self.old / "libraries")
        def scan(path="."):
            if os.fspath(path) == bad: raise PermissionError(13, "denied")
            return real(path)
        with patch.object(os, "scandir", scan), self.assertRaises(OSError):
            migrate_home(self.old, self.new)  # os.walk used to leave it out quietly and mark a short copy done
        self.assertFalse(self.new.exists())
        self.assertEqual((migrate_home(self.old, self.new), self.copied()), (MIGRATED, self.synced))
        self.assertOldWhole()
    def test_a_bad_copy_is_caught_by_the_read_back_and_never_marked_done(self):
        corrupt = migrate_home(self.old, self.new, copy=lambda src, dst: Path(dst).write_bytes(b"not the same"))
        self.assertEqual(corrupt.status, "verify_failed")
        self.assertFalse((self.new / DONE).exists())
        self.assertOldWhole()
        self.assertEqual((migrate_home(self.old, self.new), self.copied()), (MIGRATED, self.synced))
    def test_the_same_folder_or_one_inside_the_other_is_refused(self):
        for old, new in ((self.old, self.old), (self.old, str(self.old / "inner" / "..")), (self.old, self.old / "inner"), (self.old, self.root), (self.old / "libraries", self.old)):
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
    def test_a_link_under_a_skipped_name_or_as_the_done_marker_is_still_refused(self):
        (outside := self.root / "outside").mkdir()
        for folder, name in (("old-web", "EBWebView"), ("new-web", "EBWebView"), ("new-done", DONE)):
            (self.root / folder).mkdir()
            try_link(outside if name == "EBWebView" else self.old / "desktop.json", self.root / folder / name)
        (self.root / "old-web" / "desktop.json").write_bytes(b"{}")
        for old, new in (("old-web", "fresh"), (self.old, "new-web"), (self.old, "new-done")):
            self.assertEqual(migrate_home(self.root / old, self.root / new), Outcome("refused_link"))
        self.assertEqual(sorted(p.name for p in self.root.glob("new-*/*")), sorted([DONE, "EBWebView"]))
        self.assertEqual((list(outside.iterdir()), (self.root / "fresh").exists()), ([], False))
        self.assertOldWhole()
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
        self.assertEqual((self.root.resolve().is_relative_to(Path(tempfile.gettempdir()).resolve()), self.root.resolve().is_relative_to(REPO)), (True, False))
        mine = {Path(__file__).resolve(), Path(hm.__file__).resolve(), REPO / "tools" / "desktop_bridge.py", REPO / "tests" / "test_home_migration_wiring.py"}
        self.assertEqual([p.name for p in [*(REPO / "tools").rglob("*.py"), *(REPO / "tests").glob("*.py")] if p.resolve() not in mine
                          and "home_migration" in p.read_text(encoding="utf-8", errors="replace")], [])  # only the engine bridge (slice 2) calls it

if __name__ == "__main__":
    unittest.main()
