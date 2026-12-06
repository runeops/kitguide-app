"""APP-I2: a dashboard poll of `Jobs.current()` can never make the job's own state write fail.

On Windows, `os.replace` onto a file that another handle has open without FILE_SHARE_DELETE fails with
PermissionError ([WinError 5] Access is denied); `Path.read_text` holds current.json open that way. These
tests emulate exactly that sharing rule on any platform and force the interleaving with events: the reader
is inside its read of current.json when the job thread finishes its runner and records the result.
"""
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from harness_state import read_json, write_json_atomic

SAFETY = 20  # Seconds; only bounds a broken run, never orders the threads.


class WindowsSharing:
    """Emulated Windows sharing for one path: replacing it while a reader has it open is Access denied."""

    def __init__(self, path):
        self.path = Path(path)
        self.readers = 0
        self.guard = threading.Lock()
        self.denied = []
        self.writer_progress = threading.Event()  # The job thread tried to replace, or waits for a lock.
        self.reader_inside = threading.Event()
        self.hold_next_read = threading.Event()
        self.real_replace, self.real_read_text = os.replace, Path.read_text

    def read_text(self, path, *args, **kwargs):
        if Path(path) != self.path:
            return self.real_read_text(path, *args, **kwargs)
        with self.guard:
            self.readers += 1
            hold = self.hold_next_read.is_set()
            self.hold_next_read.clear()
        try:
            if hold:
                # Every earlier write (the start record, the runner's progress) is complete by now.
                self.writer_progress.clear()
                self.reader_inside.set()
                # Stay open until the job thread has reached its write (or is held off from it).
                if not self.writer_progress.wait(SAFETY):
                    raise AssertionError("the job thread never reached its final write")
            return self.real_read_text(path, *args, **kwargs)
        finally:
            with self.guard:
                self.readers -= 1

    def replace(self, source, target):
        if Path(target) == self.path:
            with self.guard:
                busy = self.readers > 0
            self.writer_progress.set()
            if busy:
                self.denied.append(str(target))
                raise PermissionError(13, "Access is denied", str(target))
        return self.real_replace(source, target)

    def lock_type(self, factory):
        """A lock that reports when the job thread has to wait for it (the reader holds it)."""
        sharing = self

        class Observed:
            def __init__(self):
                self.inner = factory()

            def acquire(self, blocking=True, timeout=-1):
                if self.inner.acquire(False):
                    return True
                if not blocking:
                    return False
                if threading.current_thread().name == "Steward update job":
                    sharing.writer_progress.set()
                return self.inner.acquire(True, timeout)

            def release(self):
                self.inner.release()

            def locked(self):
                return self.inner.locked()

            __enter__ = acquire

            def __exit__(self, *exc):
                self.release()
        return Observed


class JobFileRaceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=ROOT / "tests")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def jobs(self, root, sharing):
        from gui.jobs import Jobs
        with patch("threading.Lock", sharing.lock_type(threading.Lock)), \
                patch("threading.RLock", sharing.lock_type(threading.RLock)):
            return Jobs(root)

    def run_race(self, outcome, label):
        root = self.root / label
        sharing = WindowsSharing(root / "reports" / "gui-jobs" / "current.json")
        jobs = self.jobs(root, sharing)
        uncaught = []
        go = threading.Event()

        def runner(progress):
            progress("working", message="Working")
            go.set()  # The poll starts only after this progress record is written.
            # Return only once the dashboard's poll is inside its read of current.json.
            if not sharing.reader_inside.wait(SAFETY):
                raise AssertionError("the reader never opened current.json")
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        polled = []

        def reader():
            go.wait(SAFETY)
            polled.append(jobs.current())

        with patch("os.replace", sharing.replace), \
                patch.object(Path, "read_text", lambda path, *args, **kwargs: sharing.read_text(path, *args, **kwargs)), \
                patch.object(threading, "excepthook", lambda args: uncaught.append(args.exc_value)):
            before = set(threading.enumerate())
            jobs.start("library-apply", None, ["example"], runner)
            job_thread, = [thread for thread in threading.enumerate()
                           if thread not in before and thread.name == "Steward update job"]
            poller = threading.Thread(target=reader, name="dashboard poll")
            sharing.hold_next_read.set()
            poller.start()
            poller.join(SAFETY)
            job_thread.join(SAFETY)
            self.assertFalse(poller.is_alive() or job_thread.is_alive(), "a thread did not finish")
        return jobs, sharing, polled, uncaught

    def test_a_poll_inside_its_read_never_fails_the_final_write(self):
        for label, outcome, status in (("success", (200, {"message": "Done"}), "succeeded"),
                                       ("attention", (409, {"message": "Needs attention"}), "failed"),
                                       ("failure", RuntimeError("Publisher failed"), "failed")):
            with self.subTest(label):
                jobs, sharing, polled, uncaught = self.run_race(outcome, label)
                self.assertEqual(uncaught, [])
                self.assertEqual(sharing.denied, [], "the job replaced current.json while a poll had it open")
                # The poll saw the job still running (its lease is held), not an interrupted job.
                self.assertEqual(polled[0]["status"], "running")
                job = jobs.current()
                self.assertEqual(job["status"], status, job)
                self.assertIn("finished_at", job)
                self.assertNotIn("progress_warning", job)
                self.assertEqual(read_json(jobs.path)["status"], status)

    def test_an_unfinished_record_without_its_owner_is_still_interrupted(self):
        from gui.jobs import Jobs
        jobs = Jobs(self.root)
        write_json_atomic(jobs.path, {"schema_version": 1, "id": "x", "status": "running", "phase": "installing",
                                      "message": "Installing", "items": {}})
        job = jobs.current()
        self.assertEqual(job["status"], "interrupted")
        self.assertEqual(read_json(jobs.path)["status"], "interrupted")
        # A second instance for the same file reads the same record.
        self.assertEqual(Jobs(self.root).current()["status"], "interrupted")


if __name__ == "__main__":
    unittest.main()
