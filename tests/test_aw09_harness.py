"""AW-09: the recipient harness reads its engine transcript as JSON objects and fails closed when the first reply cannot
name the app version; a usable transcript yields a written receipt that still never passes the gate. No Windows, no
packaged engine: the transcript and the engine process are fakes."""
import copy
import json
from pathlib import Path
import shutil
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT / "tools"))
import windows_acceptance as wa  # noqa: E402
import windows_recipient_acceptance as harness  # noqa: E402
from test_aw09_gate import INSTALL, RUN_ID, RunTest, codes  # noqa: E402

REQUEST = json.dumps({"id": 1, "action": "snapshot", "payload": {}})
PROGRESS = json.dumps({"event": "progress", "message": "Reading the installation"})


def reply(**fields):
    return json.dumps({"id": 1, **fields})


OK = reply(ok=True, data={"version": "1.4.0", "game": None, "packages": [], "external": []})


def transcript(*replies):
    return [{"requests": [REQUEST], "replies": list(replies), "exit": 0}]


class AppVersionTests(unittest.TestCase):
    def test_a_well_formed_first_reply_names_the_version(self):
        self.assertEqual(harness.app_version(transcript(OK)), "1.4.0")
        self.assertEqual(harness.app_version(transcript(PROGRESS, OK)), "1.4.0")  # progress events are not replies
        self.assertEqual(harness.app_version(transcript(OK) + transcript("{")), "1.4.0")  # only the first exchange counts

    def test_an_unusable_first_reply_is_a_clear_error_never_an_invented_version(self):
        cases = {"malformed JSON": transcript("{not json"), "a non-object line": transcript("[1, 2]"),
                 "a JSON string line": transcript('"ok"'), "a non-text line": transcript(7),
                 "malformed after progress": transcript(PROGRESS, "{"),
                 "ok false": transcript(reply(ok=False, error="boom")), "ok missing": transcript(reply(data={"version": "1.4.0"})),
                 "ok truthy but not true": transcript(reply(ok=1, data={"version": "1.4.0"})),
                 "data missing": transcript(reply(ok=True)), "data not an object": transcript(reply(ok=True, data="1.4.0")),
                 "version missing": transcript(reply(ok=True, data={})),
                 "version not text": transcript(reply(ok=True, data={"version": 14})),
                 "version null": transcript(reply(ok=True, data={"version": None})),
                 "version not a version": transcript(reply(ok=True, data={"version": "latest"})),
                 "progress only": transcript(PROGRESS), "no reply": transcript(), "empty transcript": []}
        for name, value in cases.items():
            with self.subTest(name), self.assertRaises(ValueError) as caught:
                harness.app_version(value)
            self.assertNotIn("0.0.0", str(caught.exception))


class ExchangeTests(unittest.TestCase):
    def run_engine(self, stdout, returncode=0, requests=(("snapshot", {}),)):
        log = []
        done = SimpleNamespace(stdout=stdout, stderr="engine said no", returncode=returncode)
        with patch.object(harness.subprocess, "run", return_value=done):
            try:
                return log, harness.exchange(log, Path("engine.exe"), Path("home"), {}, *requests)
            except RuntimeError as error:
                return log, error

    def test_replies_are_parsed_once_and_stored_as_raw_lines(self):
        log, data = self.run_engine(f"{PROGRESS}\n{OK}\n\n")
        self.assertEqual(data, [json.loads(OK)["data"]])
        self.assertEqual(log, transcript(PROGRESS, OK))
        self.assertTrue(all(isinstance(line, str) for line in log[0]["replies"] + log[0]["requests"]))
        self.assertEqual(wa._exchange(log[0], "$"), [])  # the engine_exchange evidence schema still accepts it
        self.assertEqual(harness.app_version(log), "1.4.0")

    def test_a_malformed_engine_line_is_a_recorded_exchange_failure(self):
        for stdout in ("{not json\n", f"{OK}\n[1]\n", f"{OK}\n\"text\"\n"):
            with self.subTest(stdout=stdout):
                log, error = self.run_engine(stdout)
                self.assertIsInstance(error, RuntimeError)
                self.assertIn("engine exchange failed", str(error))
                self.assertIn("not a JSON object", str(error))
                self.assertEqual(log[0]["replies"], stdout.splitlines())  # kept as evidence

    def test_a_failed_or_incomplete_reply_is_an_exchange_failure(self):
        for stdout, code in ((reply(ok=False, error="boom"), 0), (reply(ok=True), 0), (OK, 1), ("", 0)):
            with self.subTest(stdout=stdout, code=code):
                self.assertIsInstance(self.run_engine(stdout + "\n", code)[1], RuntimeError)


class FinishRunTests(RunTest):
    def setUp(self):
        self.out_dir = Path(tempfile.mkdtemp(prefix="aw09-harness-"))
        self.addCleanup(shutil.rmtree, self.out_dir, ignore_errors=True)
        (self.out_dir / "evidence").mkdir()
        self.engine = self.out_dir / "engine.exe"
        self.engine.write_bytes(b"fake engine")
        self.out = self.out_dir / "receipt.json"

    def finish(self, log, results=None):
        return harness.finish_run(self.out, self.engine, RUN_ID, copy.deepcopy(self.complete["builder"]),
                                  copy.deepcopy(self.complete["recipient"]), copy.deepcopy(self.complete["environment"]),
                                  results if results is not None else {}, log, INSTALL, False)

    def test_a_usable_transcript_writes_a_receipt_that_never_passes(self):
        facts = {"selections": 0, "bundled_addons": 0, "preselected_game": False}
        results = {"first_launch_empty": {"tier": "engine_test", "status": "passed", "facts": facts}}
        receipt = self.finish(transcript(PROGRESS, OK), results)
        written = json.loads(self.out.read_text(encoding="utf-8"))
        self.assertEqual(written, receipt)
        self.assertEqual(written["build"], {"app_version": "1.4.0", "engine_sha256": wa.file_sha256(self.engine)})
        self.assertEqual(wa.validate_receipt(written), [])
        log = json.loads((self.out_dir / "evidence/engine-transcript.json").read_text(encoding="utf-8"))
        self.assertEqual((log["kind"], log["run_id"], log["exchanges"]), ("engine_exchange", RUN_ID, transcript(PROGRESS, OK)))
        first = next(case for case in written["cases"] if case["id"] == "first_launch_empty")
        self.assertEqual(first["evidence"], [{"path": "evidence/engine-transcript.json",
                                              "sha256": wa.file_sha256(self.out_dir / "evidence/engine-transcript.json"),
                                              "kind": "engine_exchange"}])
        verdict = wa.gate(self.out.read_bytes(), str(self.out_dir))
        self.assertNotEqual(verdict["gate"], "passed")
        self.assertIn("provenance_not_recipient_run", codes(verdict))

    def test_an_unusable_transcript_stops_with_a_clear_error_and_no_receipt(self):
        failed = {"first_launch_empty": {"tier": "engine_test", "status": "failed", "facts": {},
                                         "notes": "RuntimeError: engine exchange failed (0): engine reply line 1 is not a JSON object"}}
        for name, log, results in (("malformed", transcript("{not json"), failed), ("ok false", transcript(reply(ok=False)), {}),
                                   ("no version", transcript(reply(ok=True, data={})), {}),
                                   ("non-text version", transcript(reply(ok=True, data={"version": ["1.4.0"]})), {}),
                                   ("progress only", transcript(PROGRESS), {}), ("empty transcript", [], failed)):
            with self.subTest(name), self.assertRaises(SystemExit) as caught:
                self.finish(log, copy.deepcopy(results))
            message = str(caught.exception.code)
            self.assertTrue(message.startswith("No receipt written: "), message)
            self.assertIn("evidence/engine-transcript.json", message)
            if results:
                self.assertIn("first_launch_empty: RuntimeError", message)
            self.assertFalse(self.out.exists())
            self.assertTrue((self.out_dir / "evidence/engine-transcript.json").is_file())  # the transcript stays for review


if __name__ == "__main__":
    unittest.main()
