"""Profession cooldowns (cooldowns/v1) read from the Waypoint inbox folder: read-only. Synthetic names only."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import cooldowns_exchange
import feature_exchange
from cooldowns_exchange import INVALID, JSON_ERROR, LARGE, LINKED, LINKED_FOLDER, NEWER, cooldowns_view, parse_cooldowns
from addon_files import StewardError
from desktop_bridge import READ_ACTIONS, Desktop
from feature_exchange import INBOX_PARTS, MAX_BYTES, scan_inbox
from schema_check import CONTRACT, assert_schema

EXAMPLE = CONTRACT / "examples" / "profession-cooldowns.json"  # the vendored cooldowns/v1 example is the fixture
SCHEMA = json.loads((CONTRACT / "profession-cooldowns.schema.json").read_text(encoding="utf-8"))
GENERATED = "2026-12-07T15:00:00Z"  # epoch 1796655600
example = lambda: json.loads(EXAMPLE.read_text(encoding="utf-8"))  # a fresh copy to mutate


def entry(name, ready, **extra):
    row = {"spell_id": 100, "item_id": None, "name": name, "shared_group": None, "ready_at": ready,
           "ready_at_ct": None if ready == 0 else "2026-12-08 14:00 CT", "dur": 3600, "source": "Mastercraft",
           "scanned_at": "2026-12-06 20:00 CT", "time_basis": "character_updated"}
    return row | extra


def document(characters, stamp=GENERATED):
    return {"format": "profession-cooldowns", "schema_version": 1, "generated_by": "waypoint", "generated_at": stamp,
            "characters": characters}


one = lambda ready, stamp=GENERATED, who="Amy": document([{"display_name": who, "cooldowns": [entry("x", ready)]}], stamp)


def passes(check, error):
    def run(doc):
        try:
            return check(doc) is not False
        except error:
            return False
    return run


accepted = passes(lambda doc: parse_cooldowns(json.dumps(doc)), ValueError)
schema_accepts = passes(lambda doc: assert_schema(doc, SCHEMA), AssertionError)


class CooldownsParseTests(unittest.TestCase):
    def test_vendored_example_is_read_sorted_soonest_first_and_null_characters_are_skipped(self):
        parsed = parse_cooldowns(EXAMPLE.read_bytes())
        self.assertEqual(parsed["generated_at"], GENERATED)
        self.assertEqual([(row["character"], row["name"], row["ready_at"]) for row in parsed["rows"]], [
            ("Alchemia", "Transmute: Iron to Gold", 0),
            ("Saltwright", "Salt Shaker", 1796700000),
            ("Alchemia", "Transmute: Arcanite", 1796760000)])
        self.assertEqual(parsed["rows"][1]["item_id"], 15846)
        self.assertEqual(parsed["rows"][2]["shared_group"], "310")

    def test_rows_are_sorted_by_ready_at_name_then_character_whatever_the_file_order_or_ids(self):
        rows = parse_cooldowns(document([
            {"display_name": "Zed", "cooldowns": [entry("B", 1796700000, spell_id=3)]},
            {"display_name": "Amy", "cooldowns": [entry("B", 1796700000, spell_id=107), entry("B", 1796700000, spell_id=100),
                                                  entry("A", 1796700000), entry("Early", 1796660000)]}]))["rows"]
        self.assertEqual([(row["name"], row["character"], row["spell_id"]) for row in rows],
                         [("Early", "Amy", 100), ("A", "Amy", 100), ("B", "Amy", 100), ("B", "Amy", 107), ("B", "Zed", 3)])

    def test_each_row_keeps_its_own_save_time_and_null_stays_null(self):  # the coach prompt shows each fact's own age
        rows = parse_cooldowns(document([{"display_name": "Amy", "cooldowns": [
            entry("Old", 1796700000, scanned_at="2026-11-30 09:15 CT"), entry("Unsaved", 0, scanned_at=None)]}]))["rows"]
        self.assertEqual(rows, [
            {"character": "Amy", "name": "Unsaved", "spell_id": 100, "item_id": None, "shared_group": None, "ready_at": 0,
             "dur": 3600, "scanned_at": None},
            {"character": "Amy", "name": "Old", "spell_id": 100, "item_id": None, "shared_group": None, "ready_at": 1796700000,
             "dur": 3600, "scanned_at": "2026-11-30 09:15 CT"}])  # no source or time_basis: the Source line names Mastercraft
        self.assertEqual([row["scanned_at"] for row in parse_cooldowns(EXAMPLE.read_bytes())["rows"]],
                         [entry["scanned_at"] for entry in sorted((e for c in example()["characters"] if c["cooldowns"]
                          for e in c["cooldowns"]), key=lambda e: e["ready_at"])])

    def test_the_reader_and_the_vendored_schema_agree_on_every_shape_rule(self):
        self.assertTrue(schema_accepts(example()) and accepted(example()))

        def mutate(change):
            doc = example()
            change(doc)
            return doc
        first = lambda doc: doc["characters"][0]["cooldowns"][1]       # a timed spell entry
        salt = lambda doc: doc["characters"][1]["cooldowns"][0]        # the item entry
        cases = {
            "extra envelope key": lambda d: d.update(extra=1),
            "missing envelope key": lambda d: d.pop("generated_by"),
            "wrong format": lambda d: d.update(format="other"),
            "wrong generated_by": lambda d: d.update(generated_by="someone"),
            "generated_at with fraction": lambda d: d.update(generated_at="2026-12-07T15:00:00.5Z"),
            "generated_at with offset": lambda d: d.update(generated_at="2026-12-07T15:00:00+00:00"),
            "characters not a list": lambda d: d.update(characters={}),
            "extra character key": lambda d: d["characters"][0].update(name="x"),
            "name instead of display_name": lambda d: d["characters"][0].update(name=d["characters"][0].pop("display_name")),
            "empty display_name": lambda d: d["characters"][0].update(display_name=""),
            "long display_name": lambda d: d["characters"][0].update(display_name="x" * 61),
            "control char in display_name": lambda d: d["characters"][0].update(display_name="a\nb"),
            "empty cooldowns list": lambda d: d["characters"][0].update(cooldowns=[]),
            "cooldowns a string": lambda d: d["characters"][0].update(cooldowns="x"),
            "extra entry key": lambda d: first(d).update(told=1),
            "missing entry key": lambda d: first(d).pop("dur"),
            "both ids": lambda d: first(d).update(item_id=5),
            "neither id": lambda d: first(d).update(spell_id=None),
            "id zero": lambda d: first(d).update(spell_id=0),
            "bool id": lambda d: first(d).update(spell_id=True),
            "empty name": lambda d: first(d).update(name=""),
            "group not digits": lambda d: first(d).update(shared_group="31x"),
            "group unicode digits": lambda d: first(d).update(shared_group="\u0663"),
            "ready_at negative": lambda d: first(d).update(ready_at=-1),
            "ready_at past 32 bits": lambda d: first(d).update(ready_at=2 ** 32),
            "ready_at bool": lambda d: first(d).update(ready_at=True),
            "zero with a ct time": lambda d: salt(d).update(ready_at=0),
            "time without ct": lambda d: first(d).update(ready_at_ct=None),
            "bad ct text": lambda d: first(d).update(ready_at_ct="2026-12-08 14:00"),
            "dur zero": lambda d: first(d).update(dur=0),
            "wrong source": lambda d: first(d).update(source="Other"),
            "wrong time_basis": lambda d: first(d).update(time_basis="scan"),
            "bad scanned_at": lambda d: first(d).update(scanned_at="yesterday"),
        }
        for label, change in cases.items():
            with self.subTest(label):
                doc = mutate(change)
                self.assertFalse(schema_accepts(doc), "the mutation should break the vendored schema")
                self.assertFalse(accepted(doc), "the reader must refuse what the schema refuses")
        for label, change in {"null scanned_at": lambda d: first(d).update(scanned_at=None),
                              "null dur": lambda d: first(d).update(dur=None),
                              "no characters": lambda d: d.update(characters=[])}.items():
            with self.subTest(label):
                doc = mutate(change)
                self.assertTrue(schema_accepts(doc) and accepted(doc))

    def test_a_whole_number_written_as_a_float_is_accepted_like_the_schema_does(self):
        doc = example() | {"schema_version": 1.0}
        (zero, timed), item = doc["characters"][0]["cooldowns"], doc["characters"][1]["cooldowns"][0]
        zero["ready_at"], item["item_id"], timed["ready_at"], timed["spell_id"], timed["dur"] = 0.0, 15846.0, 1796760000.0, 17187.0, 169200.0
        self.assertTrue(schema_accepts(doc))
        rows = parse_cooldowns(json.dumps(doc))["rows"]
        self.assertEqual([(row["ready_at"], row["spell_id"], row["item_id"], row["dur"]) for row in rows],
                         [(0, 11479, None, 169200), (1796700000, None, 15846, 259200), (1796760000, 17187, None, 169200)])
        self.assertFalse(any(type(row[key]) is float for row in rows for key in row))  # handed on as plain integers
        for change in ({"ready_at": 1796760000.5}, {"spell_id": 1.5}, {"ready_at": 4294967296.0}):
            bad = example()
            bad["characters"][0]["cooldowns"][1].update(change)
            self.assertFalse(schema_accepts(bad) or accepted(bad), change)
        self.assertFalse(schema_accepts(example() | {"schema_version": 1.5}) or accepted(example() | {"schema_version": 1.5}))
        with self.assertRaisesRegex(ValueError, "newer Kitguide"):
            parse_cooldowns(json.dumps(document([]) | {"schema_version": 2.0}))

    def test_a_time_at_or_before_generated_at_must_be_zero(self):  # the rule a schema cannot say
        epoch = 1796655600
        for ready in (epoch, epoch - 1, 1):
            self.assertTrue(schema_accepts(one(ready)) and not accepted(one(ready)), ready)
        self.assertTrue(accepted(one(epoch + 1)))

    def test_generated_at_is_bounded_only_by_its_pattern_like_the_schema(self):  # no date range, no calendar check
        for stamp in ("2107-01-01T00:00:00Z", "9999-12-31T23:59:59Z", "1960-01-01T00:00:00Z", "0000-00-00T00:00:00Z", "2026-13-45T99:99:99Z"):
            with self.subTest(stamp):
                self.assertTrue(schema_accepts(one(0, stamp)) and accepted(one(0, stamp)) and schema_accepts(one(2 ** 32 - 1, stamp)))
                self.assertEqual(accepted(one(2 ** 32 - 1, stamp)), stamp < "2106")  # a ready_at must still come after it

    def test_a_newer_version_and_bad_json_have_their_own_plain_reason(self):
        with self.assertRaisesRegex(ValueError, "newer Kitguide"):
            parse_cooldowns(json.dumps(document([]) | {"schema_version": 2}))
        for raw in (b"{not json", b'{"a": 1, "a": 2}', b'{"a": NaN}', b"\xff\xfe", b"[" * 5000, b'{"a": ' + b"9" * 5000 + b"}"):
            with self.subTest(raw=raw[:12]), self.assertRaisesRegex(ValueError, "not valid JSON|not a valid"):
                parse_cooldowns(raw)
        self.assertEqual(parse_cooldowns(document([]))["rows"], [])

    def test_error_text_never_contains_a_character_name(self):  # ready_at 5 is before generated_at; the text is fixed
        with self.assertRaisesRegex(ValueError, "^This file is not a valid profession cooldowns file\\.$"):
            parse_cooldowns(json.dumps(one(5, who="Secretname")))


class CooldownsInboxTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.inbox = self.root.joinpath(*INBOX_PARTS)
        self.inbox.mkdir(parents=True)

    def put(self, name, value):
        (self.inbox / name).write_text(value if isinstance(value, str) else json.dumps(value), encoding="utf-8")

    def test_it_reuses_the_inbox_helpers_unchanged(self):
        for name in ("read_capped", "linked", "inbox_directory", "MAX_BYTES"):
            with self.subTest(name):
                self.assertIs(getattr(cooldowns_exchange, name), getattr(feature_exchange, name))
        self.assertEqual(MAX_BYTES, 256 * 1024)

    def test_the_existing_reader_still_refuses_to_take_a_cooldowns_file(self):
        self.assertFalse(feature_exchange.INBOX_NAME.match("profession-cooldowns-2026-12-07.json"))
        with self.assertRaises(ValueError):
            feature_exchange.load_document(EXAMPLE.read_text(encoding="utf-8"))

    def test_no_folder_or_no_file_is_an_empty_view_and_creates_nothing(self):
        self.assertEqual(cooldowns_view(self.root / "missing")["rows"], [])
        self.assertFalse((self.root / "missing").exists())
        self.assertEqual(cooldowns_view(self.inbox), {"found": False, "name": "", "generated_at": "", "rows": [], "error": ""})
        self.assertEqual(list(self.inbox.iterdir()), [])

    def test_the_exporters_file_name_is_read(self):
        self.put("profession-cooldowns-2026-12-07.json", EXAMPLE.read_text(encoding="utf-8"))
        view = cooldowns_view(self.inbox)
        self.assertEqual((view["found"], view["name"], len(view["rows"])), (True, "profession-cooldowns-2026-12-07.json", 3))

    def test_the_view_rows_carry_scanned_at(self):
        self.put("profession-cooldowns.json", document([{"display_name": "Amy", "cooldowns": [
            entry("Saved", 1796700000), entry("Unsaved", 1796700001, scanned_at=None)]}]))
        self.assertEqual([(row["name"], row["scanned_at"]) for row in cooldowns_view(self.inbox)["rows"]],
                         [("Saved", "2026-12-06 20:00 CT"), ("Unsaved", None)])

    def test_newest_valid_file_wins_and_a_bad_file_never_hides_it(self):
        self.put("profession-cooldowns-2026-12-06.json", document([{"display_name": "Amy", "cooldowns": [entry("Old", 1796700000)]}], "2026-12-06T10:00:00Z"))
        self.put("profession-cooldowns-2026-12-07.json", document([{"display_name": "Amy", "cooldowns": [entry("New", 1796700000)]}]))
        self.put("profession-cooldowns-broken.json", "{not json")
        (self.inbox / "profession-cooldowns-big.json").write_bytes(b" " * (MAX_BYTES + 1))  # a too large and a newer (later) file too
        self.put("profession-cooldowns-next.json", document([]) | {"schema_version": 2, "generated_at": "2026-12-08T15:00:00Z"})
        view = cooldowns_view(self.inbox)
        self.assertEqual(([row["name"] for row in view["rows"]], view["name"]), (["New"], "profession-cooldowns-2026-12-07.json"))

    def test_only_bad_files_report_a_fixed_reason_with_no_rows(self):
        self.put("profession-cooldowns.json", "{not json")
        view = cooldowns_view(self.inbox)
        self.assertEqual((view["found"], view["rows"], view["error"]), (False, [], JSON_ERROR))
        self.put("profession-cooldowns.json", document([]) | {"schema_version": 3})
        self.assertEqual(cooldowns_view(self.inbox)["error"], NEWER)
        self.put("profession-cooldowns.json", document([{"display_name": "Secretname", "cooldowns": [entry("x", 5)]}]))
        self.assertEqual(cooldowns_view(self.inbox)["error"], INVALID)
        (self.inbox / "profession-cooldowns.json").write_bytes(b" " * (MAX_BYTES + 1))
        self.assertEqual(cooldowns_view(self.inbox)["error"], LARGE)

    @unittest.skipUnless(hasattr(os, "symlink"), "needs symlinks")
    def test_a_linked_file_or_folder_is_not_read(self):
        real = self.root / "real.json"
        real.write_text(EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
        try:
            os.symlink(real, self.inbox / "profession-cooldowns.json")
            other = self.root / "linked-inbox"
            os.symlink(self.inbox, other, target_is_directory=True)
        except OSError:
            self.skipTest("symlinks not allowed")
        self.assertEqual((cooldowns_view(self.inbox)["rows"], cooldowns_view(self.inbox)["error"]), ([], LINKED))
        self.assertEqual((cooldowns_view(other)["rows"], cooldowns_view(other)["error"]), ([], LINKED_FOLDER))
        self.put("profession-cooldowns-2026-12-07.json", EXAMPLE.read_text(encoding="utf-8"))  # a link never hides a good file
        view = cooldowns_view(self.inbox)
        self.assertEqual((view["name"], len(view["rows"]), view["error"]), ("profession-cooldowns-2026-12-07.json", 3, ""))

    def test_reading_changes_nothing_in_the_folder(self):
        self.put("profession-cooldowns.json", EXAMPLE.read_text(encoding="utf-8"))
        self.put("feature-plan-proposals.json", "{}")
        before = {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in self.inbox.iterdir()}
        cooldowns_view(self.inbox)
        self.assertEqual(before, {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in self.inbox.iterdir()})

    def test_the_proposals_banner_ignores_a_cooldowns_file(self):
        self.put("profession-cooldowns-2026-12-07.json", EXAMPLE.read_text(encoding="utf-8"))
        self.assertEqual(scan_inbox(self.inbox, set())["count"], 0)

    def test_bridge_action_is_read_only(self):
        self.assertIn("cooldowns_view", READ_ACTIONS)
        self.put("profession-cooldowns.json", EXAMPLE.read_text(encoding="utf-8"))
        app = Desktop(self.root / "user")
        with patch.dict("os.environ", {"USERPROFILE": str(self.root)}):
            view = app.request("cooldowns_view", {})
        self.assertEqual(len(view["rows"]), 3)
        self.assertFalse((self.root / "user" / "waypoint-inbox.json").exists())  # nothing marked seen

    def test_bridge_action_works_while_a_job_waits_or_runs(self):
        self.put("profession-cooldowns.json", EXAMPLE.read_text(encoding="utf-8"))
        app = Desktop(self.root / "user")
        busy = ({"id": "w", "action": "update", "state": "waiting"}, None), (None, type("Busy", (), {"is_alive": lambda _: True})())
        for (job, worker), reason in zip(busy, ("waiting for WoW", "still running")):
            app.job, app._worker = job, worker
            with self.subTest(reason), patch.dict("os.environ", {"USERPROFILE": str(self.root)}):
                self.assertRaisesRegex(StewardError, reason, app.request, "feature_snapshot", {})  # really blocked
                self.assertEqual((len(app.request("cooldowns_view", {})["rows"]), app.job), (3, job))  # never recorded as the job

    def test_the_module_writes_and_opens_nothing_itself(self):
        source = Path(cooldowns_exchange.__file__).read_text(encoding="utf-8")
        for word in ("open(", "write_", ".mkdir", "os.remove", "unlink", "subprocess", "socket", "urllib"):
            self.assertNotIn(word, source)


if __name__ == "__main__":
    unittest.main()
