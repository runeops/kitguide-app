"""AW-11 redesign: a failed replacement stage leaves no candidate; leftovers go only when proven ours.

`replacement_transaction._work` writes an ownership marker (this run, this folder) into every work
folder before any content. A failed `_stage` (lying size, low space, an interrupted copy, any error)
removes its partial candidate before the error propagates and releases its ledger reservation. Under the
run lock, `begin`, `_stage` and `recover` sweep leftovers: a marker-proven folder holding only a candidate
is never needed by a journal and goes at once; one holding a transaction's folders (`prior`,
`restored`, `quarantined`) goes only after `recover` verified the rollback. Anything unproven (no or
another marker, a link or reparse point at it or inside it, an unexpected name) is kept and reported as
`workspace_kept`. The fixture AddOns, the rollback snapshot and anything outside the work folder are
never touched. Free space is stubbed through `portable_steward.storage.shutil.disk_usage`.
"""

from collections import namedtuple
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch
from uuid import uuid4
from zipfile import ZIP_STORED, ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import addon_files  # noqa: E402
from addon_files import StewardError, invalid_archive  # noqa: E402
import harness_state  # noqa: E402
from portable_steward import storage  # noqa: E402
from portable_steward.storage import RESERVE_BYTES  # noqa: E402
import replacement_transaction as rt  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))
from aw11_portability import is_dir_link, make_dir_link, remove_dir_link  # noqa: E402

Usage = namedtuple("Usage", "free")
KiB = 1024


class ReplacementFixture(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        fixtures = self.root / "staging-during-play" / "replacement-fixtures"
        for target, name, value in ((harness_state, "ROOT", self.root), (rt, "ROOT", self.root), (rt, "FIXTURES", fixtures)):
            stub = patch.object(target, name, value)
            stub.start()
            self.addCleanup(stub.stop)
        self.run_dir = fixtures / f"run-{uuid4().hex}"
        self.addons = self.run_dir / "AddOns"
        (self.addons / "Pack").mkdir(parents=True)
        (self.addons / "Pack" / "Pack.toc").write_text("## Interface: 16001\n## Version: 1\n")
        (self.addons / "Other").mkdir()
        (self.addons / "Other" / "Other.toc").write_text("## Interface: 16001\n")  # never in scope
        (self.root / "staging").mkdir()
        self.archive = self.root / "staging" / "Pack-2.zip"
        with ZipFile(self.archive, "w", ZIP_STORED) as bundle:
            bundle.writestr("Pack/Pack.toc", "## Interface: 16001\n## Version: 2\n")
            bundle.writestr("Pack/voice.ogg", b"v" * (64 * KiB))
        self.sha = hashlib.sha256(self.archive.read_bytes()).hexdigest()
        self.outside = self.root / "outside"
        self.outside.mkdir()
        (self.outside / "keep.txt").write_text("not Kitguide's")
        usage = patch("portable_steward.storage.shutil.disk_usage", return_value=Usage(10**12))
        usage.start()
        self.addCleanup(usage.stop)
        self.addCleanup(lambda: self.assertEqual(storage._LEDGER, {}, "a reservation outlived staging"))
        self.addCleanup(lambda: self.assertEqual((self.outside / "keep.txt").read_text(), "not Kitguide's"))

    @property
    def work_root(self):
        return self.run_dir / rt.WORK

    def works(self):
        return sorted(path.name for path in self.work_root.iterdir()) if self.work_root.exists() else []

    def tree(self, root):
        return {path.relative_to(root).as_posix(): path.read_bytes() for path in sorted(root.rglob("*")) if path.is_file()}

    def stage(self):
        return rt._stage(self.run_dir, self.archive, ("Pack",), (), self.sha, ())

    def leftover(self, *, content=("candidate/Pack/voice.ogg",), marker=True, name=None):
        """A work folder an earlier run left; by default one this harness made (marker first)."""
        if marker and name is None:
            work = rt._work(self.run_dir)
        else:
            work = self.work_root / (name or uuid4().hex)
            work.mkdir(parents=True)
            if marker:
                (work / rt.WORK_MARKER).write_text(json.dumps(rt._work_owner(self.run_dir, work.name)))
        for relative in content:
            (work / relative).parent.mkdir(parents=True, exist_ok=True)
            (work / relative).write_bytes(b"partial")
        return work


class FailedStageTests(ReplacementFixture):
    """(g) Whatever stops a stage, its candidate is gone before the error reaches the caller."""

    def assert_clean(self):
        self.assertEqual(self.works(), [])
        self.assertEqual(storage._LEDGER, {})

    def test_the_marker_is_written_before_any_content(self):
        real = rt._member_tree
        seen = []

        def watched(bundle, wrapper, folders, destination=None, reserved=None):
            work = destination.parent
            seen.append((sorted(item.name for item in work.iterdir()), rt._owned(work, self.run_dir)))
            return real(bundle, wrapper, folders, destination, reserved)
        with patch.object(rt, "_member_tree", side_effect=watched):
            work, _, _ = self.stage()
        self.assertEqual(seen, [([rt.WORK_MARKER], True)])
        self.assertTrue(rt._owned(work, self.run_dir))

    def test_a_lying_size_an_interrupted_copy_or_any_error_removes_the_partial_candidate(self):
        for error in (invalid_archive("Archive entry Pack/voice.ogg yields more bytes than declared."),
                      KeyboardInterrupt(), OSError(28, "No space left on device"), RuntimeError("bug")):
            with self.subTest(error=type(error).__name__):
                written = []

                def copy(bundle, info, write=None, error=error):
                    write(b"x" * KiB)  # some bytes of the entry land in the candidate first
                    written.append(next(self.work_root.rglob(Path(info.filename).name)).stat().st_size)
                    raise error
                expected = ValueError if isinstance(error, StewardError) else type(error)
                with patch.object(rt, "copy_entry", side_effect=copy), self.assertRaises(expected):
                    self.stage()
                self.assertTrue(written)  # a partial candidate really existed
                self.assert_clean()

    def test_a_candidate_that_differs_after_staging_is_removed(self):
        with patch.object(rt, "_compare", side_effect=ValueError("differs")), self.assertRaises(ValueError):
            self.stage()
        self.assert_clean()

    def test_low_space_writes_nothing(self):
        with patch("portable_steward.storage.shutil.disk_usage", return_value=Usage(RESERVE_BYTES)), \
                self.assertRaises(StewardError) as caught:
            self.stage()
        self.assertEqual(caught.exception.issue_kind, "low_space")
        self.assert_clean()

    def test_seeding_leaves_no_work_folder(self):
        (self.addons / "Pack").rename(self.root / "moved-away")
        rt.seed_manual(self.run_dir, self.archive, ("Pack",), archive_sha256=self.sha)
        self.assertEqual((self.addons / "Pack" / "voice.ogg").stat().st_size, 64 * KiB)
        self.assertEqual(self.works(), [])


class SweepTests(ReplacementFixture):
    """(g) Marker-proven leftovers go under the run lock; anything unproven is kept and reported."""

    def test_begin_removes_a_proven_candidate_left_by_a_cut_short_stage(self):
        self.leftover()
        journal = rt.begin(self.run_dir, ["Pack"])
        self.assertNotIn("work_kept", journal)
        self.assertEqual(self.works(), [])

    def test_the_next_stage_removes_it_before_its_own_preflight(self):
        self.leftover(content=("candidate/Pack/voice.ogg",))
        work, _, _ = self.stage()
        self.assertEqual(self.works(), [work.name])

    def test_a_folder_holding_a_transactions_folders_waits_for_a_verified_recover(self):
        rt.begin(self.run_dir, ["Pack"])
        baseline = self.tree(self.addons)
        moments = []

        def interrupt(moment):
            moments.append(moment)
            raise KeyboardInterrupt  # the process stops after moving the old folder into `prior`
        with self.assertRaises(KeyboardInterrupt):
            rt.manual_replace(self.run_dir, self.archive, ("Pack",), archive_sha256=self.sha, checkpoint=interrupt)
        self.assertEqual(moments, ["after_first_removal"])
        work, = self.works()
        self.assertTrue((self.work_root / work / "prior" / "Pack").is_dir())
        rt._sweep_work(self.run_dir)  # what a begin or stage would run: a journal may still need it
        self.assertEqual(self.works(), [work])
        rollback = self.tree(self.run_dir / "rollback")
        journal = rt.recover(self.run_dir)
        self.assertEqual(journal["state"], "rolled_back")
        self.assertNotIn("work_kept", journal)
        self.assertEqual(self.tree(self.addons), baseline)              # the fixture AddOns as before
        self.assertEqual(self.tree(self.run_dir / "rollback"), rollback)  # the snapshot untouched
        self.assertEqual(self.works(), [])                               # verified: proven leftovers gone

    def test_a_completed_replacement_and_its_recovery_leave_no_work_folder(self):
        rt.begin(self.run_dir, ["Pack"])
        rt.manual_replace(self.run_dir, self.archive, ("Pack",), archive_sha256=self.sha)
        self.assertEqual((self.addons / "Pack" / "voice.ogg").stat().st_size, 64 * KiB)
        rt.commit(self.run_dir)
        self.assertEqual(rt.recover(self.run_dir)["state"], "rolled_back")
        self.assertEqual(self.works(), [])
        self.assertEqual((self.addons / "Pack" / "Pack.toc").read_text(), "## Interface: 16001\n## Version: 1\n")

    def kept(self, work, call=None):
        before = self.tree(work) if work.is_dir() and not is_dir_link(work) else None
        result = (call or (lambda: rt.begin(self.run_dir, ["Pack"])))()
        notices = result["work_kept"] if isinstance(result, dict) else result
        self.assertTrue(any(notice["workspace"].endswith(work.name) and notice["issue_kind"] == "workspace_kept"
                            for notice in notices), notices)
        self.assertTrue(os.path.lexists(work))
        if before is not None:
            self.assertEqual(self.tree(work), before)
        return notices

    def test_a_missing_or_foreign_marker_keeps_it(self):
        self.kept(self.leftover(marker=False))
        foreign = self.leftover(name=uuid4().hex, marker=False)
        (foreign / rt.WORK_MARKER).write_text(json.dumps(rt._work_owner(self.run_dir.parent / f"run-{uuid4().hex}", foreign.name)))
        other_name = self.leftover(name=uuid4().hex, marker=False)
        (other_name / rt.WORK_MARKER).write_text(json.dumps(rt._work_owner(self.run_dir, uuid4().hex)))
        extra = self.leftover(name=uuid4().hex, marker=False)
        (extra / rt.WORK_MARKER).write_text(json.dumps(rt._work_owner(self.run_dir, extra.name) | {"more": 1}))
        for work in (foreign, other_name, extra):
            with self.subTest(work=work.name):
                self.kept(work, lambda: rt._sweep_work(self.run_dir, settled=True))

    def test_an_oversized_unreadable_or_folder_marker_keeps_it(self):
        big = self.leftover(marker=False)
        (big / rt.WORK_MARKER).write_text(json.dumps(rt._work_owner(self.run_dir, big.name)) + " " * 4096)
        garbled = self.leftover(name=uuid4().hex, marker=False)
        (garbled / rt.WORK_MARKER).write_text("{not json")
        folder = self.leftover(name=uuid4().hex, marker=False)
        (folder / rt.WORK_MARKER).mkdir()
        for work in (big, garbled, folder):
            with self.subTest(work=work.name):
                self.kept(work, lambda: rt._sweep_work(self.run_dir, settled=True))

    def test_names_that_are_not_exactly_a_work_folder_are_kept(self):
        for name in ("notes", uuid4().hex[:31], uuid4().hex.upper(), uuid4().hex + "0"):
            with self.subTest(name=name):
                work = self.leftover(name=name, marker=False)
                (work / rt.WORK_MARKER).write_text(json.dumps(rt._work_owner(self.run_dir, name)))
                self.kept(work, lambda: rt._sweep_work(self.run_dir, settled=True))
        loose = self.work_root / "loose.txt"
        loose.write_text("x")
        self.kept(loose, lambda: rt._sweep_work(self.run_dir, settled=True))

    def test_a_link_inside_keeps_it_and_its_target(self):
        work = self.leftover()
        escape = work / "candidate" / "escape"
        make_dir_link(self, self.outside, escape)  # a junction on unprivileged Windows
        try:
            self.kept(work, lambda: rt._sweep_work(self.run_dir, settled=True))
            self.assertTrue(is_dir_link(escape))
        finally:
            remove_dir_link(escape)  # the link itself, never through it

    def test_a_work_folder_or_work_root_that_is_a_link_keeps_it(self):
        target = self.outside / "elsewhere"
        target.mkdir()
        (target / rt.WORK_MARKER).write_text("{}")
        self.work_root.mkdir(parents=True)
        link = self.work_root / uuid4().hex
        make_dir_link(self, target, link)
        try:
            (target / rt.WORK_MARKER).write_text(json.dumps(rt._work_owner(self.run_dir, link.name)))
            self.kept(link, lambda: rt._sweep_work(self.run_dir, settled=True))
            self.assertTrue((target / rt.WORK_MARKER).exists())
        finally:
            remove_dir_link(link)
        self.work_root.rmdir()
        make_dir_link(self, target, self.work_root)
        try:
            notices = rt._sweep_work(self.run_dir, settled=True)
            self.assertEqual([notice["workspace"] for notice in notices], [rt.WORK])
            self.assertTrue((target / rt.WORK_MARKER).exists())
        finally:
            remove_dir_link(self.work_root)

    def reparse(self, flagged):
        """The `st_file_attributes & FILE_ATTRIBUTE_REPARSE_POINT` branch of is_link, stubbed on Linux."""
        real_lstat = Path.lstat

        class Info:
            def __init__(self, info):
                self.st_mode, self.st_file_attributes = info.st_mode, 0x400
        return patch.object(addon_files.Path, "lstat",
                            lambda path: Info(real_lstat(path)) if path == flagged else real_lstat(path))

    def test_a_windows_reparse_point_at_or_inside_the_work_folder_keeps_it(self):
        for inside in (False, True):
            with self.subTest(inside=inside):
                work = self.leftover()
                with self.reparse(work / "candidate" / "Pack" if inside else work):
                    self.kept(work, lambda: rt._sweep_work(self.run_dir, settled=True))
                rt._discard_work(self.run_dir, work)  # without the stub it is ours to remove

    def test_kept_leftovers_are_reported_by_recover_and_do_not_stop_the_others(self):
        rt.begin(self.run_dir, ["Pack"])
        unproven = self.leftover(marker=False)
        proven = self.leftover()
        journal = rt.recover(self.run_dir)
        self.assertEqual([notice["workspace"] for notice in journal["work_kept"]], [f"{rt.WORK}/{unproven.name}"])
        self.assertFalse(proven.exists())
        self.assertTrue(unproven.exists())
        self.assertNotIn("work_kept", json.loads((self.run_dir / rt.JOURNAL).read_text()))  # a report, not state

    def test_an_interrupted_deletion_keeps_its_marker_and_finishes_next_time(self):
        work = self.leftover(content=("candidate/a.bin", "candidate/b.bin"))

        def cut_short(path):
            (Path(path) / "a.bin").unlink()  # part of the candidate is gone ...
            raise OSError("scanner lock")    # ... when a Windows scanner holds the rest
        with patch.object(rt.shutil, "rmtree", side_effect=cut_short):
            notices = rt._sweep_work(self.run_dir)
        self.assertIn("scanner lock", notices[0]["reason"])
        self.assertTrue(rt._owned(work, self.run_dir))  # the marker is deleted last, so it still proves it
        self.assertEqual(rt._sweep_work(self.run_dir), [])
        self.assertEqual(self.works(), [])


class WindowsMarkerPathTests(ReplacementFixture):
    """(h) On Windows the recorded run path names the same folder in any letter case (ntpath)."""

    def platform(self, name):
        return patch.object(rt, "os", types.SimpleNamespace(name=name, scandir=os.scandir, fsync=os.fsync))

    def windows(self):
        return self.platform("nt")

    def marked(self, recorded_run):
        work = self.leftover(marker=False)
        (work / rt.WORK_MARKER).write_text(json.dumps(rt._work_owner(recorded_run, work.name)))
        return work

    def test_a_run_path_recorded_in_another_letter_case_is_the_same_run_on_windows(self):
        work = self.marked(str(self.run_dir).upper())
        with self.windows():
            self.assertTrue(rt._owned(work, self.run_dir))
            self.assertEqual(rt._sweep_work(self.run_dir), [])
        self.assertEqual(self.works(), [])

    def test_elsewhere_letter_case_matters_and_the_folder_is_kept(self):
        work = self.marked(str(self.run_dir).upper())
        with self.platform("posix"):  # the non-Windows branch, also when the suite runs on Windows
            self.assertFalse(rt._owned(work, self.run_dir))
            self.assertEqual(len(rt._sweep_work(self.run_dir, settled=True)), 1)
        self.assertTrue(work.exists())

    def test_another_run_is_another_run_in_any_case(self):
        work = self.marked(str(self.run_dir.parent / f"RUN-{uuid4().hex.upper()}"))
        with self.windows():
            self.assertFalse(rt._owned(work, self.run_dir))
        self.assertTrue(work.exists())


if __name__ == "__main__":
    unittest.main()
