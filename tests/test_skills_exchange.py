"""Profession skills (skills/v1) read from the Waypoint inbox folder: read-only. Synthetic names only."""
import json
import os
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import cooldowns_exchange
import feature_exchange
import skills_exchange
from skills_exchange import INVALID, JSON_ERROR, LARGE, LINKED, LINKED_FOLDER, NEWER, parse_skills, skills_view
from cooldowns_exchange import cooldowns_view
from addon_files import StewardError
from desktop_bridge import READ_ACTIONS, Desktop
from feature_exchange import INBOX_PARTS, MAX_BYTES, scan_inbox
from schema_check import CONTRACT, assert_schema
from test_cooldowns_exchange import passes

EXAMPLE = CONTRACT / "examples" / "profession-skills.json"  # the vendored skills/v1 example is the fixture
COOLDOWNS = CONTRACT / "examples" / "profession-cooldowns.json"
SCHEMA = json.loads((CONTRACT / "profession-skills.schema.json").read_text(encoding="utf-8"))
example = lambda: json.loads(EXAMPLE.read_text(encoding="utf-8"))  # a fresh copy to mutate


accepted = passes(lambda doc: parse_skills(json.dumps(doc)), ValueError)
schema_accepts = passes(lambda doc: assert_schema(doc, SCHEMA), AssertionError)


def mutate(change):
    doc = example()
    change(doc)
    return doc


hide = lambda d: d["characters"][1]                      # two professions and three days
prof = lambda d: hide(d)["professions"][0]
day = lambda d: hide(d)["history"][1]                     # a day with two skills and gold
skill = lambda d: day(d)["skills"][0]
calendar = lambda n: [{"date": (date(2025, 1, 1) + timedelta(i)).isoformat(), "gold_copper": 1, "skills": None} for i in range(n)]


def stripped(doc):  # the example as the view must return it: icon and updated_ct dropped, gold_copper kept as saved
    return [{"display_name": c["display_name"], "updated": c["updated"],
             "professions": None if c["professions"] is None else [{k: p[k] for k in ("name", "skill", "max")} for p in c["professions"]],
             "history": None if c["history"] is None else
             [{"date": h["date"], "gold_copper": h["gold_copper"], "skills": h["skills"]} for h in c["history"]]}
            for c in doc["characters"]]


class SkillsParseTests(unittest.TestCase):
    def test_vendored_example_is_read_exactly_in_file_order_with_every_null_kept(self):
        parsed = parse_skills(EXAMPLE.read_bytes())
        self.assertEqual(parsed["generated_at"], "2026-12-07T15:00:00Z")
        self.assertEqual(parsed["characters"], stripped(example()))
        weave, hide_, ghost = parsed["characters"]
        self.assertEqual((weave["professions"][0]["max"], weave["history"]), (None, None))
        self.assertEqual(hide_["history"][0], {"date": "2026-12-03", "gold_copper": 1500000, "skills": None})
        self.assertEqual(ghost, {"display_name": "Skilla Ghost", "updated": None, "professions": None, "history": None})

    def test_first_and_last_come_back_as_saved_and_no_history_row_has_a_max(self):
        parsed = parse_skills(EXAMPLE.read_bytes())["characters"][1]
        self.assertEqual(parsed["professions"][0], {"name": "Leatherworking", "skill": 300, "max": 300})
        self.assertEqual(parsed["history"][1]["skills"], [{"name": "Leatherworking", "skill_first": 240, "skill_last": 255},
                                                          {"name": "Skinning", "skill_first": 280, "skill_last": 280}])
        doc = mutate(lambda d: day(d)["skills"][0].update(skill_first=270, skill_last=260))  # last below first: kept
        rows = [row for d in parse_skills(json.dumps(doc))["characters"][1]["history"] for row in d["skills"] or []]
        self.assertEqual((rows[0]["skill_first"], rows[0]["skill_last"]), (270, 260))
        self.assertTrue(all(set(row) == {"name", "skill_first", "skill_last"} for row in rows))

    def test_the_reader_and_the_vendored_schema_agree_on_every_shape_rule(self):
        self.assertTrue(schema_accepts(example()) and accepted(example()))
        c0 = lambda d: d["characters"][0]
        cases = {
            "extra envelope key": lambda d: d.update(extra=1),
            "missing envelope key": lambda d: d.pop("generated_by"),
            "other family": lambda d: d.update(format="profession-cooldowns"),
            "wrong generated_by": lambda d: d.update(generated_by="someone"),
            "schema_version 0": lambda d: d.update(schema_version=0),
            "generated_at with fraction": lambda d: d.update(generated_at="2026-12-07T15:00:00.5Z"),
            "characters not a list": lambda d: d.update(characters={}),
            "extra character key": lambda d: c0(d).update(gold=1),
            "missing character key": lambda d: c0(d).pop("history"),
            "empty display_name": lambda d: c0(d).update(display_name=""),
            "long display_name": lambda d: c0(d).update(display_name="x" * 61),
            "control char in display_name": lambda d: c0(d).update(display_name="a\nb"),
            "updated zero": lambda d: c0(d).update(updated=0),
            "updated past 32 bits": lambda d: c0(d).update(updated=2 ** 32),
            "updated without updated_ct": lambda d: c0(d).update(updated_ct=None),
            "updated_ct without updated": lambda d: c0(d).update(updated=None),
            "bad updated_ct": lambda d: c0(d).update(updated_ct="2026-12-05 13:46"),
            "empty professions": lambda d: c0(d).update(professions=[]),
            "extra profession key": lambda d: prof(d).update(level=1),
            "missing icon": lambda d: prof(d).pop("icon"),
            "empty profession name": lambda d: prof(d).update(name=""),
            "control char in profession name": lambda d: prof(d).update(name="A\x7f"),
            "skill 65536": lambda d: prof(d).update(skill=65536),
            "skill -1": lambda d: prof(d).update(skill=-1),
            "skill bool": lambda d: prof(d).update(skill=True),
            "skill null": lambda d: prof(d).update(skill=None),
            "skill fraction": lambda d: prof(d).update(skill=150.5),
            "max 65536": lambda d: prof(d).update(max=65536),
            "icon negative": lambda d: prof(d).update(icon=-1),
            "icon past 2**53": lambda d: prof(d).update(icon=2 ** 53),
            "icon long text": lambda d: prof(d).update(icon="I" * 201),
            "control char in icon": lambda d: prof(d).update(icon="Interface\tX"),
            "empty history": lambda d: hide(d).update(history=[]),
            "extra day key": lambda d: day(d).update(note="x"),
            "bad date": lambda d: day(d).update(date="2026-12-4"),
            "gold negative": lambda d: day(d).update(gold_copper=-1),
            "gold null with skills null": lambda d: hide(d)["history"][0].update(gold_copper=None),
            "empty day skills": lambda d: day(d).update(skills=[]),
            "a max in a history row": lambda d: skill(d).update(max=300),
            "missing skill_last": lambda d: skill(d).pop("skill_last"),
            "skill_last -1": lambda d: skill(d).update(skill_last=-1),
            "control char in day skill name": lambda d: skill(d).update(name="L\u0000"),
        }
        self.assertGreaterEqual(len(cases), 40)
        for label, change in cases.items():
            with self.subTest(label):
                doc = mutate(change)
                self.assertFalse(schema_accepts(doc), "the mutation should break the vendored schema")
                self.assertFalse(accepted(doc), "the reader must refuse what the schema refuses")
        for label, change in {"no characters": lambda d: d.update(characters=[]),
                              "gold null with skills": lambda d: day(d).update(gold_copper=None),
                              "icon null": lambda d: prof(d).update(icon=None),
                              "unicode name": lambda d: prof(d).update(name="Lederverarbeitung é"),
                              "400 days": lambda d: hide(d).update(history=calendar(400)),
                              "leap day": lambda d: day(d).update(date="2028-02-29") or hide(d)["history"].pop()}.items():
            with self.subTest(label):
                doc = mutate(change)
                self.assertTrue(schema_accepts(doc) and accepted(doc))

    def test_the_reader_is_stricter_than_the_schema_only_where_the_contract_says_a_reader_enforces(self):
        flip = lambda items: items.reverse()
        cases = {
            "skill written 150.0": lambda d: prof(d).update(skill=300.0),
            "schema_version 1.0": lambda d: d.update(schema_version=1.0),
            "impossible date": lambda d: day(d).update(date="2026-02-30") or hide(d).update(history=hide(d)["history"][1:2]),
            "month 13": lambda d: hide(d).update(history=[day(d) | {"date": "2026-13-01"}]),
            "unsorted professions": lambda d: flip(hide(d)["professions"]),
            "duplicate professions": lambda d: hide(d)["professions"][1].update(name="Leatherworking"),
            "unsorted day skills": lambda d: flip(day(d)["skills"]),
            "duplicate day skills": lambda d: day(d)["skills"][1].update(name="Leatherworking"),
            "UTF-16 order is not code-point order": lambda d: hide(d)["professions"][0].update(name="\U0001F600")
            or hide(d)["professions"][1].update(name=""),
            "descending dates": lambda d: flip(hide(d)["history"]),
            "duplicate dates": lambda d: hide(d)["history"][2].update(date="2026-12-04"),
            "401 days": lambda d: hide(d).update(history=calendar(401)),
            "generated_at before 1970": lambda d: d.update(generated_at="1969-12-31T23:59:59Z"),
            "generated_at past 2106-02-07T06:28:15Z": lambda d: d.update(generated_at="2106-02-07T06:28:16Z"),
            "C1 in display_name": lambda d: hide(d).update(display_name="Skilla\u0085Hide"), "C1 in day skill name": lambda d: skill(d).update(name="L\u0090"),
            "C1 in profession name": lambda d: prof(d).update(name="Leather\u0080"), "C1 in icon": lambda d: prof(d).update(icon="I\u009fX"),
        }
        for label, change in cases.items():
            with self.subTest(label):
                doc = mutate(change)
                self.assertTrue(schema_accepts(doc), "the schema alone accepts this")
                self.assertFalse(accepted(doc), "the reader rule refuses it")
        text = EXAMPLE.read_text(encoding="utf-8")
        for raw in (text.replace('"skill": 300', '"skill": 3e2'), text.replace('"skill": 300', '"skill": 300.0')):
            with self.subTest(raw=raw[raw.index('"skill"'):][:14]):
                self.assertTrue(schema_accepts(json.loads(raw)))
                self.assertRaisesRegex(ValueError, "^" + INVALID.replace(".", "\\.") + "$", parse_skills, raw)
        for stamp in ("1970-01-01T00:00:00Z", "2106-02-07T06:28:15Z", "2026-13-45T99:99:99Z"):  # text bounds only, never parsed
            self.assertTrue(accepted(example() | {"generated_at": stamp}), stamp)
        ok = mutate(lambda d: hide(d)["professions"][0].update(name="") or hide(d)["professions"][1].update(name="\U0001F600"))
        self.assertTrue(accepted(ok))  # code-point order, Python's default sort
        self.assertTrue(accepted(mutate(lambda d: hide(d).update(updated_ct="2000-01-01 00:00 CT"))))  # not checked against updated
        self.assertTrue(accepted(mutate(lambda d: prof(d).update(name="Leather\u00a0\u00ff"))))  # past C1 is text, not control

    def test_each_day_returns_gold_copper_exactly_as_saved_and_its_rules_are_unchanged(self):
        days = parse_skills(EXAMPLE.read_bytes())["characters"][1]["history"]
        self.assertEqual([d["gold_copper"] for d in days], [1500000, 1650000, None])  # null stays null, never 0
        gold_of = lambda value: json.dumps(mutate(lambda d: day(d).update(gold_copper=value)))
        refused = "^" + INVALID.replace(".", "\\.") + "$"
        for gold in (0, 2 ** 53 - 1):
            kept = parse_skills(gold_of(gold))["characters"][1]["history"][1]["gold_copper"]
            self.assertEqual((type(kept), kept), (int, gold))
        for bad in (1.0, 1500000.0, True, False, -1, 2 ** 53, "1"):  # refused exactly as before this view change
            with self.subTest(gold=bad):
                self.assertRaisesRegex(ValueError, refused, parse_skills, gold_of(bad))
        raw = EXAMPLE.read_text(encoding="utf-8").replace('"gold_copper": 1650000', '"gold_copper": 1.65e6')
        self.assertRaisesRegex(ValueError, refused, parse_skills, raw)  # an exponent, as before

    def test_a_newer_version_and_bad_json_have_their_own_plain_reason(self):
        with self.assertRaisesRegex(ValueError, "newer Kitguide"):
            parse_skills(json.dumps(example() | {"schema_version": 2}))
        with self.assertRaisesRegex(ValueError, "^This file is not a valid profession skills file\\.$"):
            parse_skills(json.dumps(example() | {"schema_version": 2.0}))  # not an integer as written
        for raw in (b"{not json", b'{"a": 1, "a": 2}', b'{"a": NaN}', b"\xff\xfe", b"[" * 5000):
            with self.subTest(raw=raw[:12]), self.assertRaisesRegex(ValueError, "not valid JSON|not a valid"):
                parse_skills(raw)

    def test_error_text_never_contains_a_character_name(self):
        doc = mutate(lambda d: hide(d).update(display_name="Secretname") or prof(d).update(skill=-1))
        with self.assertRaisesRegex(ValueError, "^This file is not a valid profession skills file\\.$"):
            parse_skills(json.dumps(doc))


class SkillsInboxTests(unittest.TestCase):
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
            self.assertIs(getattr(skills_exchange, name), getattr(feature_exchange, name), name)
        for name in ("_loads", "_text", "CT_TIME", "GENERATED_AT", "JSON_ERROR", "NEWER", "LARGE", "UNREADABLE", "LINKED_FOLDER"):
            self.assertIs(getattr(skills_exchange, name), getattr(cooldowns_exchange, name), name)

    def test_the_banner_reader_refuses_a_skills_file_and_ignores_it(self):
        self.assertFalse(feature_exchange.INBOX_NAME.match("profession-skills-2026-12-07.json"))
        self.assertRaises(ValueError, feature_exchange.load_document, EXAMPLE.read_text(encoding="utf-8"))
        self.put("profession-skills-2026-12-07.json", EXAMPLE.read_text(encoding="utf-8"))
        self.assertEqual(scan_inbox(self.inbox, set())["count"], 0)

    def test_no_folder_or_no_file_is_an_empty_view_and_creates_nothing(self):
        self.assertEqual(skills_view(self.root / "missing")["characters"], [])
        self.assertFalse((self.root / "missing").exists())
        self.assertEqual(skills_view(self.inbox), {"found": False, "name": "", "generated_at": "", "characters": [], "error": ""})
        self.put("profession-skills.json", example() | {"characters": []})
        self.assertEqual((skills_view(self.inbox)["characters"], skills_view(self.inbox)["found"]), ([], True))

    def test_the_file_name_rule_keeps_skills_and_cooldowns_apart(self):
        self.put("PROFESSION-SKILLS-2026-12-07.JSON", EXAMPLE.read_text(encoding="utf-8"))
        self.put("profession-cooldowns-2026-12-07.json", COOLDOWNS.read_text(encoding="utf-8"))
        self.put("skills-2026-12-08.json", example() | {"generated_at": "2026-12-08T15:00:00Z"})  # not the exporter's name
        view = skills_view(self.inbox)
        self.assertEqual((view["name"], view["characters"], view["error"]), ("PROFESSION-SKILLS-2026-12-07.JSON", stripped(example()), ""))
        self.assertEqual(cooldowns_view(self.inbox)["name"], "profession-cooldowns-2026-12-07.json")
        (self.inbox / "PROFESSION-SKILLS-2026-12-07.JSON").unlink()
        self.assertEqual(skills_view(self.inbox)["found"], False)  # a cooldowns file is never read as skills
        self.put("profession-skills-x.json", COOLDOWNS.read_text(encoding="utf-8"))  # another family under a skills name
        self.assertEqual(skills_view(self.inbox)["error"], INVALID)

    def test_newest_valid_file_wins_and_a_bad_file_never_hides_it(self):
        self.put("profession-skills-2026-12-06.json", example() | {"generated_at": "2026-12-06T10:00:00Z", "characters": []})
        self.put("profession-skills-2026-12-07.json", EXAMPLE.read_text(encoding="utf-8"))
        self.put("profession-skills-b.json", example() | {"characters": []})  # same time: the later name wins
        self.put("profession-skills-broken.json", "{not json")
        (self.inbox / "profession-skills-big.json").write_bytes(b" " * (MAX_BYTES + 1))
        self.put("profession-skills-next.json", example() | {"schema_version": 2, "generated_at": "2026-12-08T15:00:00Z"})
        self.assertEqual(skills_view(self.inbox)["name"], "profession-skills-b.json")
        (self.inbox / "profession-skills-b.json").unlink()
        view = skills_view(self.inbox)
        self.assertEqual((view["name"], len(view["characters"]), view["error"]), ("profession-skills-2026-12-07.json", 3, ""))

    def test_only_bad_files_report_a_fixed_reason_with_no_characters(self):
        for value, reason in (("{not json", JSON_ERROR), (example() | {"schema_version": 3}, NEWER),
                              (mutate(lambda d: hide(d).update(display_name="Secretname", updated=0)), INVALID)):
            self.put("profession-skills.json", value)
            self.assertEqual(skills_view(self.inbox), {"found": False, "name": "", "generated_at": "", "characters": [], "error": reason})
        (self.inbox / "profession-skills.json").write_bytes(b" " * (MAX_BYTES + 1))
        self.assertEqual(skills_view(self.inbox)["error"], LARGE)

    @unittest.skipUnless(hasattr(os, "symlink"), "needs symlinks")
    def test_a_linked_file_or_folder_is_not_read(self):
        (real := self.root / "real.json").write_text(EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
        try:
            os.symlink(real, self.inbox / "profession-skills.json")
            os.symlink(self.inbox, other := self.root / "linked-inbox", target_is_directory=True)
        except OSError:
            self.skipTest("symlinks not allowed")
        self.assertEqual((skills_view(self.inbox)["characters"], skills_view(self.inbox)["error"]), ([], LINKED))
        self.assertEqual((skills_view(other)["characters"], skills_view(other)["error"]), ([], LINKED_FOLDER))
        self.put("profession-skills-2026-12-07.json", EXAMPLE.read_text(encoding="utf-8"))  # a link never hides a good file
        self.assertEqual(skills_view(self.inbox)["name"], "profession-skills-2026-12-07.json")

    def test_reading_changes_nothing_in_the_folder(self):
        self.put("profession-skills.json", EXAMPLE.read_text(encoding="utf-8"))
        self.put("profession-cooldowns.json", COOLDOWNS.read_text(encoding="utf-8"))
        self.put("feature-plan-proposals.json", "{}")
        before = {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in self.inbox.iterdir()}
        skills_view(self.inbox)
        self.assertEqual(before, {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in self.inbox.iterdir()})

    def test_bridge_action_is_read_only_and_works_while_a_job_waits_or_runs(self):
        self.assertIn("skills_view", READ_ACTIONS)
        self.put("profession-skills.json", EXAMPLE.read_text(encoding="utf-8"))
        self.put("profession-cooldowns.json", COOLDOWNS.read_text(encoding="utf-8"))
        app = Desktop(self.root / "user")
        busy = ({"id": "w", "action": "update", "state": "waiting"}, None), (None, type("Busy", (), {"is_alive": lambda _: True})())
        for (job, worker), reason in zip(busy, ("waiting for WoW", "still running")):
            app.job, app._worker = job, worker
            with self.subTest(reason), patch.dict("os.environ", {"USERPROFILE": str(self.root)}):
                self.assertRaisesRegex(StewardError, reason, app.request, "feature_snapshot", {})  # really blocked
                self.assertEqual((len(app.request("skills_view", {})["characters"]), app.job), (3, job))
                self.assertEqual(len(app.request("cooldowns_view", {})["rows"]), 3)  # cooldowns_view as before
        self.assertFalse((self.root / "user" / "waypoint-inbox.json").exists())  # nothing marked seen

    def test_the_module_writes_and_opens_nothing_itself(self):
        source = Path(skills_exchange.__file__).read_text(encoding="utf-8")
        self.assertEqual([w for w in ("open(", "write_", ".mkdir", "os.remove", "unlink", "subprocess", "socket", "urllib") if w in source], [])


if __name__ == "__main__":
    unittest.main()
