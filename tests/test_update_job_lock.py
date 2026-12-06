"""Exercise the update lease with independent Windows processes."""

from pathlib import Path
import json
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
from portable_steward.library import UpdateJobBusy, installation_guard, installation_lock_home, update_job_guard
from gui.jobs import Jobs
import steward_gui


CHILD = """
from pathlib import Path
import sys
from types import SimpleNamespace

sys.path.insert(0, sys.argv[1])
from portable_steward.library import update_job_guard
import tempfile
tempfile.tempdir = sys.argv[2]

with update_job_guard(SimpleNamespace(root=Path(sys.argv[3]))):
    Path(sys.argv[4]).touch()
    sys.stdin.read()
"""


@unittest.skipUnless(sys.platform == "win32", "requires Windows byte range locks")
class UpdateJobLockTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.game = SimpleNamespace(root=self.root / "_forever_")
        tempdir = patch("tempfile.tempdir", str(self.root))
        tempdir.start()
        self.addCleanup(tempdir.stop)

    def test_second_process_owner_blocks_alias_until_normal_completion_or_process_death(self):
        alias = SimpleNamespace(root=self.game.root.parent / "_FOREVER_")
        for death in (False, True):
            with self.subTest(death=death):
                ready = self.root / f"ready-{death}"
                with subprocess.Popen(
                    [sys.executable, "-B", "-c", CHILD, str(TOOLS), str(self.root), str(self.game.root), str(ready)],
                    stdin=subprocess.PIPE,
                ) as process:
                    try:
                        deadline = time.monotonic() + 5
                        while not ready.exists() and process.poll() is None and time.monotonic() < deadline:
                            time.sleep(0.02)
                        self.assertTrue(ready.exists(), "The child did not acquire the OS lease.")
                        with self.assertRaisesRegex(UpdateJobBusy, "^Another update is running for this installation$"):
                            with update_job_guard(alias):
                                self.fail("The alias acquired a second lease.")
                        with installation_guard(alias):
                            self.assertTrue((installation_lock_home(alias) / "writer.lock").is_file())
                        if death:
                            process.kill()
                        else:
                            process.stdin.close()
                        self.assertEqual(process.wait(timeout=5) == 0, not death)
                    finally:
                        if process.poll() is None:
                            process.kill()
                            process.wait(timeout=5)

                lock = installation_lock_home(alias) / "update-job.lock"
                self.assertTrue(lock.is_file(), "A leftover file must remain available for reacquisition.")
                with update_job_guard(alias):
                    self.assertTrue(lock.is_file())

    def test_dashboard_refuses_busy_installation_before_saving_or_replaying(self):
        jobs = Jobs(self.root)
        runner = Mock(return_value=(200, {"message": "Unexpected update"}))
        with update_job_guard(self.game):
            with self.assertRaisesRegex(UpdateJobBusy, "^Another update is running for this installation$"):
                jobs.start("update-addons", "reviewed", ["example"], runner, update_game=self.game)
        self.assertFalse(jobs.path.exists())
        runner.assert_not_called()

    def test_dashboard_http_returns_immediate_conflict_without_queued_job(self):
        server, url = steward_gui.make_server(root=self.root)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            location = urlsplit(url)
            request = Request(url + "api/update-addons", data=b"", method="POST", headers={
                "X-Steward-Plan": "a" * 64, "X-Steward-Addons": "example", "X-Steward-Async": "1",
                "Origin": f"{location.scheme}://{location.netloc}",
            })
            opener = build_opener(ProxyHandler({}))
            with update_job_guard(self.game), \
                 patch.object(steward_gui, "ProjectLibrary", return_value=SimpleNamespace(game=self.game)):
                with self.assertRaises(HTTPError) as response:
                    opener.open(request, timeout=5)
            with response.exception as error:
                body = error.read().decode("utf-8")
                self.assertEqual(error.code, 409, body)
                self.assertEqual(json.loads(body)["message"],
                                 "Another update is running for this installation")
            self.assertFalse((self.root / "reports/gui-jobs/current.json").exists())
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_dashboard_releases_lease_after_success_attention_or_failure(self):
        for label, outcome in (("success", (200, {"message": "Updated"})),
                               ("attention", (409, {"message": "Needs attention"})),
                               ("failure", RuntimeError("Publisher failed"))):
            with self.subTest(label=label):
                jobs = Jobs(self.root / label)

                def runner(_progress):
                    if isinstance(outcome, Exception):
                        raise outcome
                    return outcome

                jobs.start("update-addons", "reviewed", ["example"], runner, update_game=self.game)
                deadline = time.monotonic() + 5
                while (current := jobs.current())["status"] == "running" and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertNotEqual(current["status"], "running")
                with update_job_guard(self.game):
                    pass
