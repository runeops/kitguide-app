"""Raid readiness (raid-readiness/v1) read from the Waypoint inbox folder: read-only. Synthetic names only."""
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
import raid_readiness_exchange
from raid_readiness_exchange import (INVALID, JSON_ERROR, LARGE, LINKED, LINKED_FOLDER, NEWER, parse_raid_readiness,
                                     raid_readiness_view)
from cooldowns_exchange import cooldowns_view
from skills_exchange import skills_view
from addon_files import StewardError
from desktop_bridge import READ_ACTIONS, Desktop
from feature_exchange import INBOX_PARTS, MAX_BYTES, scan_inbox
from schema_check import CONTRACT, assert_schema
from test_cooldowns_exchange import passes

EXAMPLE = CONTRACT / "examples" / "raid-readiness.json"  # the vendored raid-readiness/v1 example is the fixture
COOLDOWNS = CONTRACT / "examples" / "profession-cooldowns.json"
SKILLS = CONTRACT / "examples" / "profession-skills.json"
SCHEMA = json.loads((CONTRACT / "raid-readiness.schema.json").read_text(encoding="utf-8"))
example = lambda: json.loads(EXAMPLE.read_text(encoding="utf-8"))  # a fresh copy to mutate
accepted = passes(lambda doc: parse_raid_readiness(json.dumps(doc)), ValueError)
schema_accepts = passes(lambda doc: assert_schema(doc, SCHEMA), AssertionError)
EMPTY = {"found": False, "name": "", "generated_at": "", "characters": [], "error": ""}


def mutate(change):
    doc = example()
    change(doc)
    return doc


c0 = lambda d: d["characters"][0]
dur, bags = (lambda d: c0(d)["durability_min"]), (lambda d: c0(d)["bags"])
att, runs = (lambda d: c0(d)["attune_guide_steps_raw"]), (lambda d: c0(d)["instance_runs"])
entry, run, open_run = (lambda d: att(d)["entries"][0]), (lambda d: runs(d)["runs"][0]), (lambda d: runs(d)["runs"][1])
keys = lambda n: [{"attunement": f"a{i:03d}", "stops": []} for i in range(n)]
many_runs = lambda d, n: runs(d).update(runs=[dict(run(d)) for _ in range(n)])


def stripped(doc):  # the example as the view must return it: source, time_basis, status and the CT texts dropped
    pick = lambda block, names: None if block is None else {k: block[k] for k in names}
    return [{"display_name": c["display_name"], "durability_min": pick(c["durability_min"], ("fraction", "scanned_at")),
             "bags": pick(c["bags"], ("free", "total", "scanned_at")),
             "attune_guide_steps_raw": pick(c["attune_guide_steps_raw"], ("scanned_at", "entries")),
             "instance_runs": None if c["instance_runs"] is None else {"scanned_at": c["instance_runs"]["scanned_at"], "runs":
                              [{k: r[k] for k in ("name", "entered", "left", "level", "xp")} for r in c["instance_runs"]["runs"]]}}
            for c in doc["characters"]]


class RaidReadinessParseTests(unittest.TestCase):
    def test_vendored_example_is_read_exactly_in_file_order_with_every_null_kept(self):
        parsed = parse_raid_readiness(EXAMPLE.read_bytes())
        self.assertEqual(parsed["generated_at"], "2026-12-07T15:00:00Z")
        self.assertEqual(parsed["characters"], stripped(example()))
        first, second = parsed["characters"]
        self.assertEqual((first["durability_min"]["fraction"], first["bags"]["free"], first["bags"]["total"]), (0.83, 29, 68))
        self.assertEqual(first["attune_guide_steps_raw"]["entries"][0]["stops"], ["q4903", "i12344", "q4903"])  # saved order, repeats kept
        self.assertEqual(first["instance_runs"]["runs"][1], {"name": "Blackrock Depths", "entered": 1795410000, "left": None, "level": 58, "xp": 0})
        self.assertEqual(second, {"display_name": "Testo Druid", "durability_min": None, "bags": None, "attune_guide_steps_raw": None,
                                  "instance_runs": None})

    def test_the_view_carries_no_cooldowns_no_progress_and_no_ct_texts(self):
        text = json.dumps(parse_raid_readiness(EXAMPLE.read_bytes()))
        for word in ("cooldown", "entered_ct", "left_ct", "status", "unverified", "source", "time_basis", "progress", "done", "remaining", "count"):
            self.assertNotIn(word, text)
        source = Path(raid_readiness_exchange.__file__).read_text(encoding="utf-8")
        self.assertNotIn("parse_cooldowns", source)
        self.assertNotIn("ready_at", source)

    def test_the_reader_and_the_vendored_schema_agree_on_every_shape_rule(self):
        self.assertTrue(schema_accepts(example()) and accepted(example()))
        cases = {
            "extra envelope key": lambda d: d.update(extra=1), "missing envelope key": lambda d: d.pop("generated_by"),
            "other family": lambda d: d.update(format="profession-skills"), "wrong generated_by": lambda d: d.update(generated_by="x"),
            "schema_version 0": lambda d: d.update(schema_version=0), "schema_version text": lambda d: d.update(schema_version="1"),
            "generated_at with fraction": lambda d: d.update(generated_at="2026-12-07T15:00:00.5Z"),
            "generated_at without Z": lambda d: d.update(generated_at="2026-12-07 15:00:00"),
            "characters not a list": lambda d: d.update(characters={}), "extra character key": lambda d: c0(d).update(gold=1),
            "missing character key": lambda d: c0(d).pop("bags"), "empty display_name": lambda d: c0(d).update(display_name=""),
            "display_name over 60": lambda d: c0(d).update(display_name="x" * 61),
            "C0 in display_name": lambda d: c0(d).update(display_name="a\nb"),
            "C1 in display_name": lambda d: c0(d).update(display_name="Testa\u0085Shaman"),
            "durability a list": lambda d: c0(d).update(durability_min=[]), "extra durability key": lambda d: dur(d).update(slot=1),
            "missing time_basis": lambda d: dur(d).pop("time_basis"), "fraction below 0": lambda d: dur(d).update(fraction=-0.01),
            "fraction above 1": lambda d: dur(d).update(fraction=1.01), "fraction a bool": lambda d: dur(d).update(fraction=True),
            "fraction text": lambda d: dur(d).update(fraction="0.8"), "wrong durability source": lambda d: dur(d).update(source="Polestar"),
            "wrong durability time_basis": lambda d: dur(d).update(time_basis="file_mtime"),
            "scanned_at without CT": lambda d: dur(d).update(scanned_at="2026-11-23 02:53"),
            "scanned_at in UTC form": lambda d: bags(d).update(scanned_at="2026-11-23T08:53:00Z"),
            "control char in scanned_at": lambda d: att(d).update(scanned_at="2026-11-23 03:09 CT\u0085"),
            "bags total 0": lambda d: bags(d).update(free=0, total=0), "bags free negative": lambda d: bags(d).update(free=-1),
            "bags free a bool": lambda d: bags(d).update(free=False), "bags free 1.5": lambda d: bags(d).update(free=1.5),
            "status not unverified": lambda d: att(d).update(status="done"), "wrong attune source": lambda d: att(d).update(source="Mastercraft"),
            "wrong attune time_basis": lambda d: att(d).update(time_basis="character_updated"),
            "empty entries": lambda d: att(d).update(entries=[]), "extra entry key": lambda d: entry(d).update(done=True),
            "bad attunement key": lambda d: entry(d).update(attunement="blackrock spire"),
            "attunement over 80": lambda d: entry(d).update(attunement="a" * 81), "stops not a list": lambda d: entry(d).update(stops="q1"),
            "bad stop key": lambda d: entry(d).update(stops=["q 1"]), "stop key over 40": lambda d: entry(d).update(stops=["q" * 41]),
            "empty runs": lambda d: runs(d).update(runs=[]), "wrong runs source": lambda d: runs(d).update(source="Mastercraft"),
            "extra run key": lambda d: run(d).update(zone=1), "missing left_ct": lambda d: run(d).pop("left_ct"),
            "empty run name": lambda d: run(d).update(name=""), "run name over 80": lambda d: run(d).update(name="x" * 81),
            "DEL in run name": lambda d: run(d).update(name="Spire\x7f"), "C1 in run name": lambda d: run(d).update(name="Spire\u009f"),
            "entered 0": lambda d: run(d).update(entered=0), "entered past 32 bits": lambda d: run(d).update(entered=2 ** 32),
            "left 0": lambda d: run(d).update(left=0), "entered_ct null": lambda d: run(d).update(entered_ct=None),
            "bad left_ct": lambda d: run(d).update(left_ct="x"), "level 0": lambda d: run(d).update(level=0),
            "level 256": lambda d: run(d).update(level=256), "level a bool": lambda d: run(d).update(level=True),
            "xp negative": lambda d: run(d).update(xp=-1),
        }
        self.assertGreaterEqual(len(cases), 40)
        for label, change in cases.items():
            with self.subTest(label):
                doc = mutate(change)
                self.assertFalse(schema_accepts(doc), "the mutation should break the vendored schema")
                self.assertFalse(accepted(doc), "the reader must refuse what the schema refuses")
        for label, change in {"no characters": lambda d: d.update(characters=[]), "fraction int 0": lambda d: dur(d).update(fraction=0),
                              "fraction int 1": lambda d: dur(d).update(fraction=1), "bags full": lambda d: bags(d).update(free=0, total=16),
                              "free equals total": lambda d: bags(d).update(free=68), "scanned_at null": lambda d: att(d).update(scanned_at=None),
                              "leap day": lambda d: dur(d).update(scanned_at="2028-02-29 23:59 CT"),
                              "32 entries, 64 stops, 64 runs": lambda d: att(d).update(entries=keys(31) + [{"attunement": "z", "stops": ["s"] * 64}])
                              or many_runs(d, 64), "level and xp null": lambda d: run(d).update(level=None, xp=None),
                              "unicode names": lambda d: c0(d).update(display_name="Tésta 😀") or run(d).update(name="Tiefen é"),
                              "entered_ct not entered in CT": lambda d: run(d).update(entered_ct="2000-01-01 00:00 CT")}.items():
            with self.subTest(label):
                self.assertTrue(schema_accepts(mutate(change)) and accepted(mutate(change)))

    def test_the_reader_is_stricter_than_the_schema_only_where_the_contract_says_a_reader_enforces(self):
        flip = lambda items: items.reverse()
        cases = {
            "schema_version 1.0": lambda d: d.update(schema_version=1.0), "free written 29.0": lambda d: bags(d).update(free=29.0),
            "entered written as a float": lambda d: run(d).update(entered=1795390000.0), "level 57.0": lambda d: run(d).update(level=57.0),
            "free over 2**53-1": lambda d: bags(d).update(free=2 ** 53, total=2 ** 53), "xp over 2**53-1": lambda d: run(d).update(xp=2 ** 53),
            "free above total": lambda d: bags(d).update(free=69), "duplicate display_name": lambda d: d["characters"][1].update(display_name="Testa Shaman"),
            "unsorted attunements": lambda d: flip(att(d)["entries"]),
            "duplicate attunements": lambda d: att(d)["entries"][1].update(attunement="blackrock-spire:seal-a"),
            "33 entries": lambda d: att(d).update(entries=keys(33)), "65 stops": lambda d: entry(d).update(stops=["s"] * 65),
            "65 runs": lambda d: many_runs(d, 65), "impossible scanned_at": lambda d: dur(d).update(scanned_at="2026-02-30 10:00 CT"),
            "month 13 hour 99": lambda d: bags(d).update(scanned_at="2026-13-45 99:99 CT"),
            "hour 24 in entered_ct": lambda d: run(d).update(entered_ct="2026-11-22 24:00 CT"),
            "minute 60 in left_ct": lambda d: run(d).update(left_ct="2026-11-22 18:60 CT"),
            "non-ASCII digits in scanned_at": lambda d: att(d).update(scanned_at="٢026-11-23 03:09 CT"),
            "left without left_ct": lambda d: run(d).update(left_ct=None), "left_ct without left": lambda d: open_run(d).update(left_ct="2026-11-23 01:00 CT"),
            "generated_at before 1970": lambda d: d.update(generated_at="1969-12-31T23:59:59Z"),
            "generated_at past 2106-02-07T06:28:15Z": lambda d: d.update(generated_at="2106-02-07T06:28:16Z"),
        }
        for label, change in cases.items():
            with self.subTest(label):
                doc = mutate(change)
                self.assertTrue(schema_accepts(doc), "the schema alone accepts this")
                self.assertFalse(accepted(doc), "the reader rule refuses it")
        text = EXAMPLE.read_text(encoding="utf-8")
        for raw in (text.replace('"free": 29', '"free": 2.9e1'), text.replace('"free": 29', '"free": 29.0'),
                    text.replace('"level": 57', '"level": 5.7E1')):
            with self.subTest(raw=raw[raw.index('"free"'):][:14]):
                self.assertTrue(schema_accepts(json.loads(raw)))
                self.assertRaisesRegex(ValueError, "^" + INVALID.replace(".", "\\.") + "$", parse_raid_readiness, raw)
        for stamp in ("1970-01-01T00:00:00Z", "2106-02-07T06:28:15Z", "2026-13-45T99:99:99Z"):  # text bounds only, never parsed
            self.assertTrue(accepted(example() | {"generated_at": stamp}), stamp)

    def test_a_newer_version_and_bad_json_have_their_own_plain_reason(self):
        with self.assertRaisesRegex(ValueError, "newer Kitguide"):
            parse_raid_readiness(json.dumps(example() | {"schema_version": 2}))
        with self.assertRaisesRegex(ValueError, "^This file is not a valid raid readiness file\\.$"):
            parse_raid_readiness(json.dumps(example() | {"schema_version": 2.0}))
        for raw in (b"{not json", b'{"a": 1, "a": 2}', b'{"a": NaN}', b'{"a": Infinity}', b"\xff\xfe", b"[" * 5000):
            with self.subTest(raw=raw[:12]), self.assertRaisesRegex(ValueError, "not valid JSON"):
                parse_raid_readiness(raw)
        self.assertFalse(accepted(mutate(lambda d: dur(d).update(fraction=float("nan")))))  # a dict passed in directly

    def test_error_text_never_contains_a_character_name(self):
        for change in (lambda d: bags(d).update(free=99), lambda d: d["characters"][1].update(display_name="Secretname")):
            doc = mutate(lambda d: c0(d).update(display_name="Secretname") or change(d))
            with self.assertRaisesRegex(ValueError, "^This file is not a valid raid readiness file\\.$"):
                parse_raid_readiness(json.dumps(doc))


class RaidReadinessInboxTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.inbox = self.root.joinpath(*INBOX_PARTS)
        self.inbox.mkdir(parents=True)

    def put(self, name, value):
        (self.inbox / name).write_text(value if isinstance(value, str) else json.dumps(value), encoding="utf-8")

    def test_it_reuses_the_inbox_and_parse_helpers_unchanged(self):
        for name in ("read_capped", "linked", "inbox_directory", "MAX_BYTES"):
            self.assertIs(getattr(raid_readiness_exchange, name), getattr(feature_exchange, name), name)
        for name in ("_loads", "_text", "CT_TIME", "GENERATED_AT", "JSON_ERROR", "NEWER", "LARGE", "UNREADABLE", "LINKED_FOLDER"):
            self.assertIs(getattr(raid_readiness_exchange, name), getattr(cooldowns_exchange, name), name)

    def test_the_banner_reader_refuses_a_raid_readiness_file_and_ignores_it(self):
        self.assertFalse(feature_exchange.INBOX_NAME.match("raid-readiness-2026-12-07.json"))
        self.assertRaises(ValueError, feature_exchange.load_document, EXAMPLE.read_text(encoding="utf-8"))
        self.put("raid-readiness-2026-12-07.json", EXAMPLE.read_text(encoding="utf-8"))
        self.assertEqual(scan_inbox(self.inbox, set())["count"], 0)

    def test_no_folder_or_no_file_is_an_empty_view_and_creates_nothing(self):
        self.assertEqual(raid_readiness_view(self.root / "missing"), EMPTY)
        self.assertFalse((self.root / "missing").exists())
        self.assertEqual(raid_readiness_view(self.inbox), EMPTY)
        self.put("raid-readiness.json", example() | {"characters": []})
        self.assertEqual((raid_readiness_view(self.inbox)["characters"], raid_readiness_view(self.inbox)["found"]), ([], True))

    def test_the_file_name_rule_keeps_the_families_apart(self):
        self.put("RAID-READINESS-2026-12-07.JSON", EXAMPLE.read_text(encoding="utf-8"))
        self.put("profession-cooldowns-2026-12-07.json", COOLDOWNS.read_text(encoding="utf-8"))
        self.put("profession-skills-2026-12-07.json", SKILLS.read_text(encoding="utf-8"))
        self.put("readiness-2026-12-08.json", example() | {"generated_at": "2026-12-08T15:00:00Z"})  # not the exporter's name
        view = raid_readiness_view(self.inbox)
        self.assertEqual((view["name"], view["characters"], view["error"]), ("RAID-READINESS-2026-12-07.JSON", stripped(example()), ""))
        self.assertEqual(cooldowns_view(self.inbox)["name"], "profession-cooldowns-2026-12-07.json")  # never read as raid readiness
        self.assertEqual(skills_view(self.inbox)["name"], "profession-skills-2026-12-07.json")
        (self.inbox / "RAID-READINESS-2026-12-07.JSON").unlink()
        self.assertEqual(raid_readiness_view(self.inbox), EMPTY)  # a cooldowns or skills file is never read as raid readiness
        for other in (COOLDOWNS, SKILLS):  # another family under a raid-readiness name
            self.put("raid-readiness-x.json", other.read_text(encoding="utf-8"))
            self.assertEqual(raid_readiness_view(self.inbox)["error"], INVALID)

    def test_newest_valid_file_wins_and_a_bad_file_never_hides_it(self):
        self.put("raid-readiness-2026-12-06.json", example() | {"generated_at": "2026-12-06T10:00:00Z", "characters": []})
        self.put("raid-readiness-2026-12-07.json", EXAMPLE.read_text(encoding="utf-8"))
        self.put("raid-readiness-b.json", example() | {"characters": []})  # same time: the later name wins
        self.put("raid-readiness-broken.json", "{not json")
        (self.inbox / "raid-readiness-big.json").write_bytes(b" " * (MAX_BYTES + 1))
        self.put("raid-readiness-next.json", example() | {"schema_version": 2, "generated_at": "2026-12-08T15:00:00Z"})
        self.assertEqual(raid_readiness_view(self.inbox)["name"], "raid-readiness-b.json")
        (self.inbox / "raid-readiness-b.json").unlink()
        view = raid_readiness_view(self.inbox)
        self.assertEqual((view["name"], len(view["characters"]), view["error"]), ("raid-readiness-2026-12-07.json", 2, ""))

    def test_only_bad_files_report_a_fixed_reason_with_no_characters(self):
        for value, reason in (("{not json", JSON_ERROR), (example() | {"schema_version": 3}, NEWER),
                              (mutate(lambda d: c0(d).update(display_name="Secretname") or bags(d).update(free=99)), INVALID)):
            self.put("raid-readiness.json", value)
            self.assertEqual(raid_readiness_view(self.inbox), EMPTY | {"error": reason})
        (self.inbox / "raid-readiness.json").write_bytes(b" " * (MAX_BYTES + 1))
        self.assertEqual(raid_readiness_view(self.inbox)["error"], LARGE)

    @unittest.skipUnless(hasattr(os, "symlink"), "needs symlinks")
    def test_a_linked_file_or_folder_is_not_read(self):
        (real := self.root / "real.json").write_text(EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
        try:
            os.symlink(real, self.inbox / "raid-readiness.json")
            os.symlink(self.inbox, other := self.root / "linked-inbox", target_is_directory=True)
        except OSError:
            self.skipTest("symlinks not allowed")
        self.assertEqual(raid_readiness_view(self.inbox), EMPTY | {"error": LINKED})
        self.assertEqual(raid_readiness_view(other), EMPTY | {"error": LINKED_FOLDER})
        self.put("raid-readiness-2026-12-07.json", EXAMPLE.read_text(encoding="utf-8"))  # a link never hides a good file
        self.assertEqual(raid_readiness_view(self.inbox)["name"], "raid-readiness-2026-12-07.json")

    def test_reading_changes_nothing_in_the_folder(self):
        for name, source in (("raid-readiness.json", EXAMPLE), ("profession-cooldowns.json", COOLDOWNS), ("profession-skills.json", SKILLS)):
            self.put(name, source.read_text(encoding="utf-8"))
        self.put("feature-plan-proposals.json", "{}")
        before = {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in self.inbox.iterdir()}
        raid_readiness_view(self.inbox)
        raid_readiness_view(self.inbox)
        self.assertEqual(before, {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in self.inbox.iterdir()})

    def test_bridge_action_is_read_only_and_works_while_a_job_waits_or_runs(self):
        self.assertIn("raid_readiness_view", READ_ACTIONS)
        for name, source in (("raid-readiness.json", EXAMPLE), ("profession-cooldowns.json", COOLDOWNS), ("profession-skills.json", SKILLS)):
            self.put(name, source.read_text(encoding="utf-8"))
        app = Desktop(self.root / "user")
        busy = ({"id": "w", "action": "update", "state": "waiting"}, None), (None, type("Busy", (), {"is_alive": lambda _: True})())
        for (job, worker), reason in zip(busy, ("waiting for WoW", "still running")):
            app.job, app._worker = job, worker
            with self.subTest(reason), patch.dict("os.environ", {"USERPROFILE": str(self.root)}):
                self.assertRaisesRegex(StewardError, reason, app.request, "feature_snapshot", {})  # really blocked
                self.assertEqual((app.request("raid_readiness_view", {})["characters"], app.job), (stripped(example()), job))
                self.assertEqual(len(app.request("cooldowns_view", {})["rows"]), 3)  # cooldowns_view and skills_view as before
                self.assertEqual(len(app.request("skills_view", {})["characters"]), 3)
        app.installation_state = "unavailable"  # like skills_view, it needs no game installation
        with patch.dict("os.environ", {"USERPROFILE": str(self.root)}):
            self.assertTrue(app.request("raid_readiness_view", {})["found"])
        self.assertFalse((self.root / "user" / "waypoint-inbox.json").exists())  # nothing marked seen

    def test_the_module_writes_and_opens_nothing_itself(self):
        source = Path(raid_readiness_exchange.__file__).read_text(encoding="utf-8")
        self.assertEqual([w for w in ("open(", "write_", ".mkdir", "os.remove", "unlink", "subprocess", "socket", "urllib", "import json")
                          if w in source], [])


if __name__ == "__main__":
    unittest.main()
