"""One durable dashboard job, with polling and no automatic mutation replay."""

from copy import deepcopy
from contextlib import ExitStack
from datetime import datetime, timezone
import os
import threading
from uuid import uuid4

from harness_state import file_lock, read_json, write_json_atomic
from portable_steward.issues import issue_for
from portable_steward.library import update_job_guard


def now():
    return datetime.now(timezone.utc).isoformat()


# APP-I2: one lock per job file for this process, shared by every `Jobs` for that file. Each read of
# current.json (`current()`) and each write of it (start, progress, the final result, the interrupted
# mark) holds it. On Windows a reader's handle (`read_text` opens without FILE_SHARE_DELETE) makes
# `os.replace` onto that file fail with PermissionError [WinError 5], so a dashboard poll racing the job
# thread used to lose the job's final record (the job then read as running, later interrupted). The lock
# is held only around one read or one write, never across the runner.
# Cross-process limit: it does not cover another process holding current.json open (a second dashboard
# on the same workspace, a virus scanner, a backup tool). Such a write can still fail; the job then keeps
# its last saved record and is reported "interrupted" once its lease is released, as before.
_FILE_LOCKS = {}
_FILE_LOCKS_GUARD = threading.Lock()


def _file_lock_for(path):
    key = os.path.normcase(os.path.abspath(path))
    with _FILE_LOCKS_GUARD:
        if key not in _FILE_LOCKS:
            _FILE_LOCKS[key] = threading.Lock()
        return _FILE_LOCKS[key]


class Jobs:
    def __init__(self, root, channel="gui-jobs"):
        if channel not in {"gui-jobs", "gui-summary-jobs", "gui-feature-jobs"}:
            raise ValueError("Unknown dashboard job channel")
        self.path = root / "reports" / channel / "current.json"
        self.lock_path = self.path.with_name("operation.lock")
        # Guards this job's record and serializes every same-process read and write of current.json.
        self.mutex = _file_lock_for(self.path)

    def current(self):
        with self.mutex:  # APP-I2: never open current.json while this process replaces it.
            if not self.path.is_file():
                return None
            job = read_json(self.path)
            if job["status"] == "running":
                try:
                    # Non-blocking, so the job file lock is never waited on while the job thread waits for the mutex.
                    with file_lock(self.lock_path, timeout_seconds=0):
                        # Read again under the lock in case another server just finished.
                        job = read_json(self.path)
                        if job["status"] == "running":
                            job.update(status="interrupted", updated_at=now(), message=
                                       "The dashboard stopped before the result was recorded. Refresh records and check recovery before retrying. No update was restarted.")
                            job["result"] = {"message": job["message"]}
                            write_json_atomic(self.path, job)
                except TimeoutError:
                    pass  # Another dashboard still owns the job.
            return job

    def start(self, action, plan, keys, runner, *, update_game=None):
        lease = ExitStack()
        try:
            if update_game is not None:
                lease.enter_context(update_job_guard(update_game))  # Refuse before a job is recorded.
            lease.enter_context(file_lock(self.lock_path, timeout_seconds=0))
        except BaseException:
            lease.close()
            raise
        job = {"schema_version": 1, "id": uuid4().hex, "action": action, "plan": plan,
               "keys": list(keys), "status": "running", "phase": "starting",
               "message": "Starting your request", "started_at": now(), "updated_at": now(),
               "items": {key: {"phase": "queued"} for key in keys}}
        try:
            with self.mutex:
                write_json_atomic(self.path, job)
        except BaseException:
            lease.close()
            raise

        def progress(phase, key=None, message="", **detail):
            with self.mutex:
                job.update(phase=phase, message=message, updated_at=now())
                if phase == "installing":
                    job["install_started"] = True
                if key is not None:
                    job["items"].setdefault(key, {}).update(phase=phase, message=message, **detail)
                try:
                    write_json_atomic(self.path, job)
                except OSError:
                    # Display telemetry must never change transaction/recovery decisions.
                    job["progress_warning"] = "Progress could not be saved. The installer retains its own recovery records."

        def work():
            try:
                code, result = runner(progress)
                with self.mutex:
                    job.update(status="succeeded" if code == 200 else "failed", code=code,
                               result=result, updated_at=now(), finished_at=now())
                    if result.get("message"):
                        job["message"] = result["message"]
                    write_json_atomic(self.path, job)
            except Exception as error:
                with self.mutex:
                    result = {"message": str(error) or "The update job failed. Inspect recovery before retrying."}
                    issue = issue_for(error)
                    if issue["kind"] != "unknown":
                        # AW-07: the shared typed cause, with the original message as its evidence.
                        result["issue"] = issue
                    job.update(status="failed", code=500, updated_at=now(), finished_at=now(), result=result)
                    write_json_atomic(self.path, job)
            finally:
                lease.close()

        initial = deepcopy(job)
        try:
            threading.Thread(target=work, name="Steward update job", daemon=False).start()
        except BaseException:
            lease.close()
            raise
        return initial
