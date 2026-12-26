"""The versioned coach prompt home (tools/coach): the 'today' template and the kitguide-coach-pack v1 schema.

Stdlib only. The pack is checked with tests/schema_check.py, the small 2020-12 checker the contract tests use.
"""
import copy
import json
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from schema_check import assert_schema, walk_schema

COACH = Path(__file__).resolve().parents[1] / "tools" / "coach"
TEMPLATE, SCHEMA = COACH / "templates" / "today.json", COACH / "pack.schema.json"
RULES = ("You are a coach for World of Warcraft: Forever. Give advice only: suggest what I could do next, "
         "and never automate gameplay or act in the game for me.")
ASK = ("What is the next useful step for this character? Base it on the facts above, say Unknown for anything missing, "
       "and name the source and age.")
LEFT_OUT = "Some context was left out to keep this prompt under 16 KB."


def load(path):
    raw = path.read_bytes()
    return raw, json.loads(raw.decode("utf-8"))  # strict UTF-8: a bad byte fails here


def sample_pack():
    """A synthetic pack shaped like prepareTodayTurn's (names and times are made up)."""
    return {
        "format": "kitguide-coach-pack", "schema_version": 1, "pack_id": "sha256:" + "0123456789abcdef" * 4, "intent": "today",
        "template": "today/1", "built_at": "2026-12-07T18:00:00.000Z", "character": "Testa Shaman",
        "segments": {"rules": RULES, "brief": "Character: Testa Shaman\nSource: your profession skills file, 3 h old.", "ask": ASK},
        "pre_diagnosis": [{"id": "cooldown-ready", "severity": "info", "summary": "A cooldown is ready.", "fact_ids": ["C1"]}],
        "manifest": {"bytes": 512, "trimmed": False, "groups": ["skills", "cooldowns", "guild"], "origins": ["own_addon", "guild_core"],
                     "sources": [{"group": "skills", "line": "Source: your profession skills file, 3 h old."}],
                     "facts": [{"id": "S1", "group": "skills", "origin": "own_addon", "observed_at": None},
                               {"id": "C1", "group": "cooldowns", "origin": "own_addon", "observed_at": "2026-11-30 11:00 CT"}]},
    }


class TodayTemplateTest(unittest.TestCase):
    def assert_exact_template(self, raw):
        """Checks the file's bytes. Line endings are left to git: a Windows checkout may turn LF into CRLF."""
        self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))  # no BOM
        template = json.loads(raw.decode("utf-8"))
        self.assertEqual(template, {"intent": "today", "template": "today/1", "cap_bytes": 16384, "rules": RULES, "ask": ASK, "left_out": LEFT_OUT})
        self.assertIs(type(template["cap_bytes"]), int)
        self.assertTrue(all(isinstance(value, str) and "\n" not in value and "\r" not in value
                            for key, value in template.items() if key != "cap_bytes"))

    def test_exact_data_only_template(self):
        self.assert_exact_template(load(TEMPLATE)[0])

    def test_a_crlf_checkout_reads_the_same_template(self):
        lf = load(TEMPLATE)[0].replace(b"\r\n", b"\n")
        self.assert_exact_template(lf)
        self.assert_exact_template(lf.replace(b"\n", b"\r\n"))
        with self.assertRaises(AssertionError):
            self.assert_exact_template(b"\xef\xbb\xbf" + lf)

    def test_rules_are_advice_only(self):
        rules = load(TEMPLATE)[1]["rules"]
        self.assertIn("Give advice only", rules)
        self.assertIn("never automate gameplay", rules)
        self.assertIn("act in the game for me", rules)


class PackSchemaTest(unittest.TestCase):
    def setUp(self):
        self.schema = load(SCHEMA)[1]

    def test_schema_shape(self):
        walk_schema(self.schema)  # only supported keywords, every pattern anchored
        props = self.schema["properties"]
        self.assertEqual(self.schema["$schema"], "https://json-schema.org/draft/2020-12/schema")
        self.assertEqual(self.schema["required"], ["format", "schema_version", "pack_id", "intent", "template", "built_at", "character",
                                                   "segments", "pre_diagnosis", "manifest"])
        self.assertEqual((props["format"], props["schema_version"], props["intent"]), ({"const": "kitguide-coach-pack"}, {"const": 1}, {"const": "today"}))
        self.assertEqual(props["pack_id"]["pattern"], "^sha256:[0-9a-f]{64}$")
        self.assertEqual(props["segments"]["required"], ["rules", "brief", "ask"])
        self.assertEqual(props["manifest"]["required"], ["bytes", "trimmed", "groups", "origins", "sources", "facts"])
        self.assertEqual(props["manifest"]["properties"]["bytes"]["maximum"], load(TEMPLATE)[1]["cap_bytes"])
        self.assertEqual(self.schema["$defs"]["group"]["enum"], ["skills", "cooldowns", "raid_readiness", "addons", "guild"])
        self.assertEqual(self.schema["$defs"]["origin"]["enum"], ["own_addon", "app_local", "guild_core"])
        self.assertEqual(self.schema["$defs"]["finding"]["required"], ["id", "severity", "summary", "fact_ids"])
        objects = [self.schema, props["segments"], props["manifest"], *(self.schema["$defs"][n] for n in ("source", "fact", "finding"))]
        self.assertTrue(all(node["additionalProperties"] is False for node in objects))

    def test_sample_pack_passes_and_each_break_fails(self):
        assert_schema(sample_pack(), self.schema)
        empty = sample_pack()
        empty["pre_diagnosis"], empty["built_at"] = [], "Unknown"
        assert_schema(empty, self.schema)
        breaks = [
            lambda p: p.update(extra=1), lambda p: p.pop("manifest"), lambda p: p.update(pack_id="sha256:ABC"),
            lambda p: p.update(pack_id="sha256:" + "0" * 63), lambda p: p.update(schema_version=2), lambda p: p.update(intent="chat"),
            lambda p: p.update(built_at="yesterday"), lambda p: p["segments"].update(extra="x"), lambda p: p["segments"].pop("ask"),
            lambda p: p["manifest"].update(bytes=16385), lambda p: p["manifest"].update(bytes=-1), lambda p: p["manifest"].update(trimmed="no"),
            lambda p: p["manifest"]["groups"].append("raid"), lambda p: p["manifest"]["groups"].append("skills"),
            lambda p: p["manifest"]["origins"].append("model"), lambda p: p["manifest"]["sources"].append({"group": "skills", "line": "Age: 3 h"}),
            lambda p: p["manifest"]["facts"][0].update(observed_at=5), lambda p: p["manifest"]["facts"][0].pop("origin"),
            lambda p: p["pre_diagnosis"][0].update(severity="error"), lambda p: p["pre_diagnosis"][0].update(text="model said"),
            lambda p: p["pre_diagnosis"][0].update(fact_ids=["X1"]), lambda p: p["pre_diagnosis"][0].update(fact_ids=["C1", "X1"]),
            lambda p: p["pre_diagnosis"][0].update(id=""), lambda p: p["pre_diagnosis"][0].update(summary=""),
        ]
        for index, change in enumerate(breaks):
            pack = copy.deepcopy(sample_pack())
            change(pack)
            with self.subTest(index=index), self.assertRaises(AssertionError):
                assert_schema(pack, self.schema)

    def test_public_repo_hygiene(self):
        for path in (TEMPLATE, SCHEMA):
            text = path.read_text(encoding="utf-8")
            self.assertIsNone(re.search(r"[\w.+-]+@[\w-]+\.\w+|[A-Za-z]:\\\\|/home/|/Users/|\\\\Users\\\\", text), path.name)


if __name__ == "__main__":
    unittest.main()
