"""App ID migration, slices 1 and 2a: the data-folder copy and its closed state table, in a scratch dir only."""
from contextlib import contextmanager
import hashlib, io, json, os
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
    def test_after_done_the_engine_may_edit_remove_or_add_files_and_old_may_change_and_nothing_is_written(self):  # rows D1, D2
        migrate_home(self.old, self.new)
        for row, change in (("D1-edit", lambda: (self.new / "libraries" / "a.json").write_bytes(b"edited")), ("D1-remove", lambda: (self.new / "libraries" / "a.json").unlink()),
                            ("D1-add", lambda: (self.new / "own.json").write_bytes(b"engine")), ("D2", lambda: (self.old / "libraries" / "b.json").write_bytes(b"[22]"))):
            with self.subTest(row=row):
                change()  # the test edits its own scratch copy, as the engine would
                after = (snap(self.new), snap(self.old))
                self.assertEqual((hm.plan(self.old, self.new), migrate_home(self.old, self.new)), (Outcome("already_migrated"),) * 2)
                self.assertEqual((snap(self.new), snap(self.old)), after)  # content is never compared and nothing is written
    def test_nothing_to_copy_creates_nothing(self):
        for folder in ("empty/only-folders", "locks/EBWebView"): (self.root / folder).mkdir(parents=True)
        (self.root / "locks" / "writer.lock").write_bytes(b"")
        (self.root / "a-file").write_bytes(b"x")
        for old in ("missing", "empty", "locks"):
            self.assertEqual(migrate_home(self.root / old, self.new), Outcome("nothing_to_migrate"))
        self.assertEqual(migrate_home(self.root / "a-file", self.new), Outcome("failed"))  # row O2: not a folder, fail closed
        self.assertFalse(self.new.exists())
    def test_a_done_marker_over_no_old_files_is_still_nothing_to_migrate(self):  # N1
        (self.root / "empty").mkdir(); self.new.mkdir(); (self.new / DONE).write_bytes(b"{}"); after = snap(self.new)
        for old in ("missing", "empty"):
            self.assertEqual(migrate_home(self.root / old, self.new), Outcome("nothing_to_migrate"))
        self.assertEqual(snap(self.new), after)
    def test_R_the_caches_and_scratch_folders_are_left_behind_but_a_link_in_one_still_refuses(self):  # row R6
        for name in hm.CACHES:
            (self.old / name / "deep").mkdir(parents=True); (self.old / name / "deep" / "big.zip").write_bytes(b"cache")
        self.assertEqual(migrate_home(self.old, self.new), MIGRATED)
        self.assertEqual([p.name for p in self.new.iterdir() if p.name in hm.CACHES], [])
        try_link(self.old / "desktop.json", self.old / "workflow" / "linked")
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
        mine = {Path(__file__).resolve(), Path(hm.__file__).resolve()}
        self.assertEqual([p.name for p in [*(REPO / "tools").rglob("*.py"), *(REPO / "tests").glob("*.py")] if p.resolve() not in mine
                          and "home_migration" in p.read_text(encoding="utf-8", errors="replace")], [])  # wiring is a later slice


KINDS = ("missing", "file", "dir", "other")
# The done x started matrix (old holds files, nothing else wrong): row -> (done, started, outcome). "other" is a link here.
MATRIX = {"M1": ("missing", "missing", "migrated"), "M2": ("missing", "file", "migrated"), "M3": ("missing", "dir", "conflict"), "M4": ("missing", "other", "refused_link"),
          "M5": ("file", "missing", "conflict"), "M6": ("file", "file", "already_migrated"), "M7": ("file", "dir", "conflict"), "M8": ("file", "other", "refused_link"),
          "M9": ("dir", "missing", "conflict"), "M10": ("dir", "file", "conflict"), "M11": ("dir", "dir", "conflict"), "M12": ("dir", "other", "refused_link"),
          "M13": ("other", "missing", "refused_link"), "M14": ("other", "file", "refused_link"), "M15": ("other", "dir", "refused_link"), "M16": ("other", "other", "refused_link")}


class ClosedTableTests(unittest.TestCase):
    """The closed state table of slice 2a (TABLE.md), one subTest per row id. Symlink rows skip where links cannot be made."""
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.old, self.new, self.outside = self.root / "old-id", self.root / "new-id", self.root / "outside"
        (self.old / "libraries").mkdir(parents=True); self.outside.mkdir()
        (self.old / "desktop.json").write_bytes(b"{}"); (self.old / "libraries" / "a.json").write_bytes(b"[1]")
    def put(self, path, kind):
        path.parent.mkdir(parents=True, exist_ok=True)
        {"missing": lambda: None, "file": lambda: path.write_bytes(b"{}"), "dir": path.mkdir, "other": lambda: try_link(self.outside, path)}[kind]()
    def check(self, row, old, new, want, scope=None):
        """One row: plan() and migrate_home() both give `want`; plan() never writes, and nor does anything but a copy."""
        scope = scope or self.root
        with self.subTest(row=row):
            before = snap(scope)
            self.assertEqual(hm.plan(old, new), None if want == "migrated" else Outcome(want))
            self.assertEqual(snap(scope), before)
            self.assertEqual(migrate_home(old, new).status, want)
            if want != "migrated":
                self.assertEqual(snap(scope), before)
    def test_V_an_empty_blank_relative_or_wrong_typed_path_is_failed_and_touches_nothing(self):  # rows V1-V6
        for row, old, new in (("V1", "", self.new), ("V2", "  ", self.new), ("V3", f"{self.old}\0x", self.new), ("V4", "old-id", self.new),
                              ("V5", None, self.new), ("V5-int", 7, self.new), ("V5-bytes", os.fsencode(self.old), self.new),
                              ("V6", self.old, ""), ("V6-none", self.old, None), ("V6-blank", self.old, "  "), ("V6-nul", self.old, f"{self.new}\0x"),
                              ("V6-relative", self.old, "new-id"), ("V6-int", self.old, 7)):
            self.check(row, old, new, "failed")
        self.assertFalse(self.new.exists())
    def test_L_a_link_at_or_above_old_or_new_is_refused_before_and_after_done(self):  # rows L1, L2 (+done)
        self.new.mkdir()
        try_link(self.old, self.root / "via-old"); try_link(self.new, self.root / "via-new")
        for done in ("", "+done"):
            if done:
                self.assertEqual(migrate_home(self.old, self.new), Outcome("migrated", 2))
            for row, old, new in (("L1", self.root / "via-old", self.new), ("L1-above", self.root / "via-old" / "libraries", self.new),
                                  ("L2", self.old, self.root / "via-new"), ("L2-above", self.old, self.root / "via-new" / "inner")):
                self.check(row + done, old, new, "refused_link")
    def test_L_a_link_anywhere_in_either_folder_is_refused_before_and_after_done(self):  # rows L3-L9 (+done)
        for row, side, folder in (("L3", "old", "libraries"), ("L4", "old", "EBWebView"), ("L5", "old", "staging"), ("L6", "new", "libraries"),
                                  ("L7", "new", "EBWebView"), ("L8", "new", "workflow"), ("L9", "new", ".")):
            for done in ("", "+done"):
                with tempfile.TemporaryDirectory() as tmp:
                    old, new = Path(tmp) / "o", Path(tmp) / "n"
                    shutil.copytree(self.old, old)
                    if done:
                        self.assertEqual(migrate_home(old, new), Outcome("migrated", 2))
                    (old if side == "old" else new).joinpath(folder).mkdir(parents=True, exist_ok=True)
                    try_link(self.outside, (old if side == "old" else new) / folder / "linked")
                    self.check(row + done, old, new, "refused_link", scope=Path(tmp))
        self.assertEqual(list(self.outside.iterdir()), [])
    def test_S_the_same_folder_by_resolved_path_is_same_folder_before_any_marker(self):  # rows S1-S5
        for row, new in (("S1", self.old), ("S2", str(self.old / "libraries" / "..")), ("S3", self.old / "libraries"), ("S4", self.root)):
            self.check(row, self.old, new, "same_folder")
        self.put(self.old / DONE, "dir")  # a done folder without started is conflict (M9) anywhere else
        self.check("S5", self.old, self.old, "same_folder")
    def test_K_real_held_locks_change_nothing_and_the_mover_never_opens_a_lock_file(self):  # rows K1-K3
        for folder in (self.old, self.new):
            folder.mkdir(exist_ok=True); (folder / "writer.lock").write_bytes(b"held")
        before, opened = snap(self.old), []
        spy = lambda real: lambda file, *a, **k: (isinstance(file, int) or opened.append(str(file)), real(file, *a, **k))[1]  # records every path opened
        with hold(self.old / "writer.lock"), hold(self.new / "writer.lock"):  # no snap() in here: msvcrt locks block reads
            with patch("builtins.open", spy(open)), patch("io.open", spy(io.open)), patch("os.open", spy(os.open)):
                with self.subTest(row="K1"):
                    self.assertEqual((hm.plan(self.old, self.new), migrate_home(self.old, self.new)), (None, Outcome("migrated", 2)))
                with self.subTest(row="K3"):  # main()'s own held lock is never taken twice
                    self.assertEqual((hm.plan(self.new, self.new), migrate_home(self.new, self.new)), (Outcome("same_folder"),) * 2)
        with self.subTest(row="K2"):
            self.assertTrue(opened)  # the spy saw the copy
            self.assertEqual(([f for f in opened if f.endswith(".lock")], snap(self.old)), ([], before))
            self.assertEqual((self.new / "writer.lock").read_bytes(), b"held")
    def test_O_no_old_folder_or_only_skipped_names_is_nothing_to_migrate_and_a_non_folder_is_failed(self):  # rows O1-O3
        (self.root / "a-file").write_bytes(b"x")
        for name in ("EBWebView/Default", "staging/deep", "empty-folder"): (self.root / "skipped" / name).mkdir(parents=True)
        (self.root / "skipped" / "writer.lock").write_bytes(b""); (self.root / "skipped" / "staging" / "deep" / "big.zip").write_bytes(b"cache")
        self.new.mkdir(); self.put(self.new / DONE, "dir")  # a done folder: conflict (M9) if the markers were read first
        cases = [("O1", "never", "nothing_to_migrate"), ("O2", "a-file", "failed"), ("O3", "skipped", "nothing_to_migrate")]
        if hasattr(os, "mkfifo"):
            os.mkfifo(self.root / "a-pipe"); cases.append(("O2-pipe", "a-pipe", "failed"))  # worksheet X3
        for row, old, want in cases:
            self.check(row, self.root / old, self.new, want)
        self.assertFalse((self.root / "never").exists())
    def test_M_every_done_and_started_combination_has_exactly_its_outcome(self):  # rows M1-M16
        self.assertEqual({cell[:2] for cell in MATRIX.values()}, {(d, s) for d in KINDS for s in KINDS})  # all 16 cells, once each
        for row, (done, started, want) in MATRIX.items():
            with self.subTest(row=row), tempfile.TemporaryDirectory() as tmp:  # a skipped link skips this row only
                new = Path(tmp) / "new-id"; new.mkdir()
                self.put(new / DONE, done); self.put(new / STARTED, started)
                self.assertEqual((hm._kind(new / DONE), hm._kind(new / STARTED)), (done, started))  # a link is never trusted as a marker
                self.check(row, self.old, new, want, scope=Path(tmp))
    def test_M1_a_fresh_new_folder_migrates_but_its_own_data_or_a_plain_file_at_its_place_conflicts(self):  # rows M1a-M1c
        self.check("M1a-absent", self.old, self.new, "migrated")
        for name in ("EBWebView/Default", "staging/deep"): (self.root / "quiet" / name).mkdir(parents=True)
        (self.root / "quiet" / "writer.lock").write_bytes(b""); (self.root / "quiet" / "staging" / "deep" / "big.zip").write_bytes(b"cache")
        self.check("M1a-quiet", self.old, self.root / "quiet", "migrated")
        (self.root / "own").mkdir(); (self.root / "own" / "x.json").write_bytes(b"own"); (self.root / "plain").write_bytes(b"own")
        self.check("M1b", self.old, self.root / "own", "conflict"); self.check("M1c", self.old, self.root / "plain", "conflict")
    @unittest.skipUnless(hasattr(os, "mkfifo"), "this system has no named pipes")
    def test_M17_a_marker_that_is_a_special_file_and_not_a_link_conflicts(self):  # row M17
        for row, done, started in (("M17-done", "pipe", "file"), ("M17-started", "missing", "pipe")):
            with tempfile.TemporaryDirectory() as tmp:
                new = Path(tmp) / "new-id"; new.mkdir()
                for name, kind in ((DONE, done), (STARTED, started)):
                    os.mkfifo(new / name) if kind == "pipe" else self.put(new / name, kind)
                self.check(row, self.old, new, "conflict", scope=Path(tmp))
    @unittest.skipUnless(hasattr(os, "mkfifo"), "this system has no named pipes")
    def test_P_a_special_file_in_either_folder_is_conflict_before_and_after_done_and_a_link_wins(self):  # rows P1-P5 (+done)
        for row, side, folder in (("P1", "o", "libraries"), ("P1-top", "o", "."), ("P2", "o", "EBWebView"), ("P2-cache", "o", "staging"),
                                  ("P3", "n", "libraries"), ("P3-top", "n", "."), ("P4", "n", "EBWebView"), ("P4-cache", "n", "workflow")):
            for done in ("", "+done"):
                with tempfile.TemporaryDirectory() as tmp:
                    shutil.copytree(self.old, Path(tmp) / "o")
                    if done:
                        self.assertEqual(migrate_home(Path(tmp) / "o", Path(tmp) / "n"), Outcome("migrated", 2))
                    (Path(tmp) / side / folder).mkdir(parents=True, exist_ok=True); os.mkfifo(Path(tmp) / side / folder / "pipe")
                    self.check(row + done, Path(tmp) / "o", Path(tmp) / "n", "conflict", scope=Path(tmp))
        # P5: the pipe is walked before the link (top level first), yet the link wins in one folder; across folders new is walked first
        for row, pipe, link, want in (("P5", "o", "o/staging", "refused_link"), ("P5-new", "n", "n/EBWebView", "refused_link"),
                                      ("P5-across-new-pipe", "n", "o", "conflict"), ("P5-across-new-link", "o", "n", "refused_link")):
            with tempfile.TemporaryDirectory() as tmp, self.subTest(row=row):
                shutil.copytree(self.old, Path(tmp) / "o")
                for rel in (pipe, link): (Path(tmp) / rel).mkdir(parents=True, exist_ok=True)
                os.mkfifo(Path(tmp) / pipe / "pipe"); try_link(self.outside, Path(tmp) / link / "linked")
                self.check(row, Path(tmp) / "o", Path(tmp) / "n", want, scope=Path(tmp))
        self.assertEqual(list(self.outside.iterdir()), [])
    def test_X1_a_plain_file_or_pipe_above_either_folder_is_failed_and_writes_nothing(self):  # worksheet rows X1 (new), X1b (old)
        (self.root / "a-file").write_bytes(b"x"); cases = [("X1", self.old, self.root / "a-file" / "new-id"), ("X1b", self.root / "a-file" / "old-id", self.new),
                                                            ("X1b-deep", self.root / "a-file" / "x" / "old-id", self.new)]
        if hasattr(os, "mkfifo"): os.mkfifo(self.root / "a-pipe"); cases.append(("X1b-pipe", self.root / "a-pipe" / "old-id", self.new))
        for row, old, new in cases: self.check(row, old, new, "failed")


@contextmanager
def hold(path):
    """A real OS lock on the file's first byte, held the way main() holds writer.lock (msvcrt on Windows, flock elsewhere)."""
    with path.open("a+b") as stream:
        stream.seek(0)
        if os.name == "nt":
            import msvcrt; msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl; fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield
        finally:
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1) if os.name == "nt" else fcntl.flock(stream, fcntl.LOCK_UN)


if __name__ == "__main__":
    unittest.main()
