"""The "What Kitguide shared" log (SHARED LOG TABLE v1, E and V rows): append-only, engine home only. Synthetic names only."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import coach_shared_log as log
from addon_files import StewardError
from desktop_bridge import Desktop

ENTRY = {"character": "Testa Shämän", "groups": ["skills", "cooldowns", "guild"], "trimmed": False, "bytes": 812, "guild_included": True,
         "sources": [{"group": "skills", "line": "Source: your profession skills file, saved 3 hours ago."}]}
EMPTY = {"entries": [], "skipped": 0, "older": False}
line = lambda name="Testo Druid": json.dumps({"v": 1, "at": "2026-12-07T18:00:00Z", "route": "copy_prompt", **ENTRY, "character": name}, separators=(",", ":"))


class SharedLogTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup((tmp := tempfile.TemporaryDirectory()).cleanup)
        self.root = Path(tmp.name)
        self.home, self.file = self.root / "home", self.root / "home" / log.NAME
        self.home.mkdir()
        self.put = lambda data: self.file.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))
    def refused(self, text, call, *args):
        with self.assertRaises(StewardError) as caught:
            call(*args)
        self.assertEqual(str(caught.exception), text)  # E5: the fixed text only, never a path or exception text
    def test_E1_appends_one_engine_stamped_record_and_never_changes_earlier_bytes(self):
        self.put(b'{"old":1}\n')
        self.assertEqual(log.append(self.home, ENTRY), {"logged": True})
        data = self.file.read_bytes()
        self.assertTrue(data.startswith(b'{"old":1}\n{"v":1,"at":"') and data.endswith(b"\n") and data.count(b"\n") == 2)
        self.assertIn('"character":"Testa Shämän"', written := data.split(b"\n")[1].decode("utf-8"))  # UTF-8, ensure_ascii off, compact
        record = json.loads(written)
        self.assertEqual(list(record), ["v", "at", "route", "character", "groups", "sources", "guild_included", "trimmed", "bytes"])
        self.assertEqual((record["v"], record["route"], {k: record[k] for k in ENTRY}, log.view(self.home)["entries"]), (1, "copy_prompt", ENTRY, [record]))
        self.assertRegex(record["at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
    def test_E2_each_invalid_payload_is_refused_and_nothing_is_written(self):
        src = lambda **change: [{"group": "skills", "line": "Source: x", **change}]
        changes = [("v", 2), ("at", "2026-12-07T18:00:00Z"), ("character", 7), ("character", ""), ("character", "x" * 201), ("character", "Test\ud800"),  # no surrogate in UTF-8
                   ("groups", "skills"), ("groups", ["skills", "notes"]), ("groups", ["skills", "skills"]), ("groups", ["guild", "skills"]), ("groups", [["skills"]]),
                   ("sources", {}), ("sources", src() * 9), ("sources", ["Source: x"]), ("sources", src(extra=1)), ("sources", src(group="notes")), ("sources", src(line=3)),
                   ("sources", src(line="")), ("sources", src(line="x" * 501)), ("guild_included", 1), ("trimmed", None), ("bytes", True), ("bytes", 1.0), ("bytes", 0), ("bytes", 16385)]
        for payload in [[], "x", None, {k: v for k, v in ENTRY.items() if k != "bytes"}] + [{**ENTRY, key: value} for key, value in changes]:
            with self.subTest(payload=payload):
                self.refused(log.INVALID, log.append, self.home, payload)
                self.assertFalse(self.file.exists())
        edges = {**ENTRY, "character": "x" * 200, "sources": src(line="x" * 500) * 8, "bytes": 16384, "groups": []}
        for payload in ({**edges, "character": "Test\x07\u2028Name"}, {**edges, "bytes": 1}):  # control characters are allowed
            self.assertEqual(log.append(self.home, payload), {"logged": True})
    def test_R1_an_omitted_route_records_copy_prompt_and_each_given_route_is_recorded_and_viewed(self):
        self.assertEqual(log.ROUTES, ("copy_prompt", "in_app"))
        for payload, route in [(ENTRY, "copy_prompt"), ({**ENTRY, "route": "copy_prompt"}, "copy_prompt"), ({**ENTRY, "route": "in_app"}, "in_app")]:
            with self.subTest(route=payload.get("route")):
                self.assertEqual(log.append(self.home, payload), {"logged": True})
                record = json.loads(self.file.read_bytes().splitlines()[-1])
                self.assertEqual(list(record), ["v", "at", "route", *log.FIELDS])  # never the prompt or any other payload key
                self.assertEqual((record["route"], {k: record[k] for k in ENTRY}, log.view(self.home)["entries"][0]), (route, ENTRY, record))
        self.assertEqual([e["route"] for e in log.view(self.home)["entries"]], ["in_app", "copy_prompt", "copy_prompt"])
    def test_R2_an_invalid_route_or_an_unknown_key_is_refused_and_nothing_is_written(self):
        class Text(str):
            pass
        routes = ["other", "chat", "", " in_app", "in_app ", "IN_APP", "Copy_Prompt", "ｉｎ_app", None, 0, 1, True, False, 1.0, ["in_app"], {"in_app": 1}, Text("in_app")]
        extras = [{"route": "in_app", "prompt": "x"}, {"Route": "in_app"}, {"routes": "in_app"}, {"v": 1}, {"at": "2026-12-07T18:00:00Z"}]
        for payload in [{**ENTRY, "route": route} for route in routes] + [{**ENTRY, **extra} for extra in extras]:
            with self.subTest(payload=payload):
                self.refused(log.INVALID, log.append, self.home, payload)
                self.assertFalse(self.file.exists())
        self.assertFalse(log.valid({**{k: v for k, v in ENTRY.items() if k != "bytes"}, "route": "in_app"}))  # route never stands in for a field
    def test_R3_view_mixes_both_routes_newest_first_and_skips_and_counts_bad_routes(self):
        record = json.loads(line())
        routed = lambda name, route: json.dumps({**record, "character": name, "route": route}, separators=(",", ":"))
        bad = [json.dumps({**record, "route": value}) for value in ["", None, 1, True, "IN_APP", "in_app ", ["in_app"], "other"]]
        bad.append(json.dumps({k: v for k, v in record.items() if k != "route"}))  # no route at all
        good = [routed("Test A", "copy_prompt"), routed("Test B", "in_app"), routed("Test B", "in_app"), routed("Test C", "copy_prompt")]
        self.put("\n".join([good[0], *bad[:4], good[1], good[2], *bad[4:], good[3]]) + "\n")
        reply = log.view(self.home)
        self.assertEqual([(e["character"], e["route"]) for e in reply["entries"]], [("Test C", "copy_prompt"), ("Test B", "in_app"), ("Test B", "in_app"), ("Test A", "copy_prompt")])
        self.assertEqual((reply["skipped"], reply["older"], reply["entries"][1]), (len(bad), False, json.loads(good[1])))
    def test_E3_a_partial_last_line_gets_one_newline_first_and_a_clean_end_gets_none(self):
        for before, prefix, skipped in [(b"", b"", 0), (b"x\n", b"x\n", 1), (b'{"v":1,"cut', b'{"v":1,"cut\n', 1)]:
            with self.subTest(before=before):
                self.put(before)
                log.append(self.home, ENTRY)
                self.assertEqual(self.file.read_bytes()[:len(prefix) + 7], prefix + b'{"v":1,')
                self.assertEqual((len(log.view(self.home)["entries"]), log.view(self.home)["skipped"]), (1, skipped))
    def test_E4_V10_a_linked_log_file_or_home_is_refused_and_followed_nowhere(self):
        (target := self.root / "elsewhere.jsonl").write_bytes(b"keep\n")
        try:
            os.symlink(target, self.file)
            os.symlink(self.home, self.root / "linked-home")
        except (OSError, NotImplementedError):
            self.skipTest("this OS refuses to create symlinks")
        for call, args in [(log.append, (self.home, ENTRY)), (log.view, (self.home,))]:
            self.refused(log.LINKED, call, *args)
        self.assertEqual(target.read_bytes(), b"keep\n")
        self.file.unlink()
        self.refused(log.LINKED_FOLDER, log.append, self.root / "linked-home", ENTRY)
        self.refused(log.LINKED_FOLDER, log.view, self.root / "linked-home" / "inner")
        self.assertFalse(self.file.exists())
    def test_E5_other_os_errors_are_fixed_texts_without_a_path(self):
        self.file.mkdir()  # a folder with the log's name
        self.refused(log.WRITE_FAILED, log.append, self.home, ENTRY)
        self.refused(log.READ_FAILED, log.view, self.home)
        self.refused(log.WRITE_FAILED, log.append, self.root / "missing", ENTRY)  # nothing creates a home
        self.assertFalse((self.root / "missing").exists())
        for text in (log.INVALID, log.LINKED, log.LINKED_FOLDER, log.WRITE_FAILED, log.READ_FAILED):
            self.assertNotRegex(text, r"[/\\]|home|Errno")
    def test_E6_E8_the_bridge_handles_both_first_without_a_game_a_free_worker_or_a_job_record(self):
        app = Desktop(self.home)
        app.installation_state = "unavailable"
        busy = [({"id": "w", "action": "update", "state": "waiting"}, None), (None, type("Busy", (), {"is_alive": lambda _: True})())]
        for count, (job, worker) in enumerate(busy, 1):
            app.job, app._worker = job, worker
            jobs = sorted(p.name for p in self.home.glob("*job*"))
            self.assertRaises(StewardError, app.request, "feature_snapshot", {})  # really blocked
            self.assertEqual(app.request("coach_shared_log_append", ENTRY), {"logged": True})
            self.assertEqual(len(app.request("coach_shared_log_view", {"ignored": [1]})["entries"]), count)  # E8: the payload is ignored
            self.assertEqual((app.job, sorted(p.name for p in self.home.glob("*job*"))), (job, jobs))
        self.refused(log.INVALID, app.request, "coach_shared_log_append", {})
    def test_V1_V2_a_missing_empty_or_blank_file_is_the_empty_view_and_nothing_is_created(self):
        self.assertEqual((log.view(self.home), self.file.exists()), (EMPTY, False))
        for data in (b"", b"\n\n  \t\r\n\r\n"):
            self.put(data)
            self.assertEqual(log.view(self.home), EMPTY)
    def test_V3_V7_valid_records_newest_first_at_most_50_with_older(self):
        self.put("".join(line(f"Test {i}") + "\n" for i in range(3)))
        self.assertEqual(([e["character"] for e in log.view(self.home)["entries"]], log.view(self.home)["skipped"]), (["Test 2", "Test 1", "Test 0"], 0))
        self.put("".join(line(f"Test {i}") + "\r\n" for i in range(51)))  # CRLF lines still parse
        reply = log.view(self.home)
        self.assertEqual((len(reply["entries"]), reply["entries"][0]["character"], reply["entries"][-1]["character"], reply["older"]), (50, "Test 50", "Test 1", True))
    def test_V4_V5_corrupt_lines_are_skipped_and_counted(self):
        record = json.loads(line())
        bad = [b"{not json", b"\xff\xfe" + line().encode(), b"[" * 3000 + b"]" * 1000] + [json.dumps(value).encode() for value in [[record], {**record, "v": True},
               {**record, "at": "2026-13-07T18:00:00Z"}, {**record, "route": "chat"}, {**record, "extra": 1}, {**record, "bytes": float("nan")},
               {**record, "sources": [{"group": "skills", "line": "x" * 500}] * 8}]]  # the last is valid but over 4096 bytes
        self.put(b"\n".join(bad) + b"\n")
        self.assertEqual(log.view(self.home), {"entries": [], "skipped": len(bad), "older": False})  # V5: not the empty view
        self.put(b"\n".join([line("Test A").encode(), *bad, line("Test B").encode()]) + b"\n")
        self.assertEqual([e["character"] for e in log.view(self.home)["entries"]] + [log.view(self.home)["skipped"]], ["Test B", "Test A", len(bad)])
    def test_V6_a_partial_trailing_line_is_counted_even_when_it_parses(self):
        self.put(line("Test A") + "\n" + line("Test B"))
        self.assertEqual(log.view(self.home), {"entries": [json.loads(line("Test A"))], "skipped": 1, "older": False})
    def test_V8_V9_over_1_MiB_only_the_last_window_is_read(self):
        keep = (line("Test K") + "\n").encode()
        window = lambda start: start + b" " * (1048576 - len(start) - len(keep) * 3 - 1) + b"\n" + keep * 3  # exactly 1 MiB
        for before, start, shown in [(b'{"v":1,"cut', b'off"}\n', 3), (b"not json\n", keep, 4)]:  # V8: mid-line, dropped uncounted; V9: on a boundary, kept
            with self.subTest(before=before):
                self.put(before + window(start))
                self.assertEqual({k: len(v) if k == "entries" else v for k, v in log.view(self.home).items()}, {"entries": shown, "skipped": 0, "older": True})
        self.put(b"z" * (1048576 + 10))  # a cut window with no newline is dropped whole
        self.assertEqual(log.view(self.home), {"entries": [], "skipped": 0, "older": True})


if __name__ == "__main__":
    unittest.main()
