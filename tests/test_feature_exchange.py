"""Waypoint file handoff stays inside the feature draft lane."""
import json
from pathlib import Path
from hashlib import sha256
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from addon_files import read_json, write_json
from desktop_bridge import Desktop
from feature_exchange import (INBOX_PARTS, MAX_BYTES, PUBLISHER_HOSTS, discard_stale_draft, ensure_inbox, export_batches, load_document,
                              review_inbox, scan_inbox)
from feature_plan import FeaturePlan, digest
from schema_check import CONTRACT, assert_schema, load_schemas, walk_schema
from portable_steward.library import Game, Library


OUTBOX = Path(__file__).resolve().parent / "fixtures" / "waypoint-outbox"
EXCHANGE = Path(__file__).resolve().parent / "fixtures" / "exchange"
ROUTE = "a" * 32
ARROW = "b" * 32
STAGED = "c" * 32
TOTEM = "d" * 32
ROUTE_URL = "https://github.com/Example/Route"
ARROW_URL = "https://github.com/example/arrow"
STAGED_URL = "https://github.com/example/staged"
TOTEM_URL = "https://www.curseforge.com/wow/addons/forevertotems"
MISSING_URL = "https://github.com/example/missing"
VENDORED_COMMIT = "38d7685b1ec2d17f86eeed4587f3985ba9c9127b"  # kitguide-data; see contract/waypoint-v1.SOURCE.md.
# Official vendor-set digest at VENDORED_COMMIT (kitguide-data contract/vendor-set.json), checked non-strict until C2.
CONTRACT_DIGEST = "sha256:58743191cb501912c5d60640831e3d21696c4cc7ced8562ec0d164130705f397"
VENDOR_SET = ("waypoint-suggestions.schema.json", "feature-owner-map.schema.json", "feature-plan-proposals.schema.json",
              "addon-checks.schema.json", "examples/waypoint-suggestions.json", "examples/feature-owner-map.json",
              "examples/feature-plan-proposals.json", "examples/addon-checks.json", "profession-cooldowns.schema.json",
              "examples/profession-cooldowns.json", "profession-skills.schema.json", "examples/profession-skills.json",
              "raid-readiness.schema.json", "examples/raid-readiness.json", "companion/schema/v2.json", "companion/schema/v3.json")
CARRIED_EXTRAS = {"README.md", "ah-prices.schema.json", "daily-snapshot.schema.json", "seed/feature-catalog.json"}
VENDORED = {  # sha256 of each file in contract/waypoint-v1, copied unaltered from kitguide-data at VENDORED_COMMIT.
    "README.md": "7ac43d0ca2ba907c8b9d81f1fcbef4901a83217de55cda515e5bd54e4cf4864d",
    "addon-checks.schema.json": "7fec6a90503d81dbacfee0ceaaa8b7afef55f51563678574b660be3e751130d8",
    "ah-prices.schema.json": "b8610d338ee51fd8eb52cc6048238b7684b0f0a2b4986e26c65d71b846635374",
    "companion/schema/v2.json": "f1edc3ab6f73d8b6e0a6ee0e29089026d2a4f4b59dcbbb1ff7b6f30063e539a0",
    "companion/schema/v3.json": "d38aebaebaaf3efceea29bf68a38c22c04ba8b5665fa69610395bee7e7aa1dc7",
    "daily-snapshot.schema.json": "b2f63f907c15e7da59e5cce61c8b6655f98c1cd1837c1162fd30c37af5ff9657",
    "examples/raid-readiness.json": "cdde40e0c1684195a98f8827214cd72e28fb64ace41b5a461959ab40889570a3",
    "examples/profession-skills.json": "b8cb9e035b3713c44458c0e06c2d9ded743ce570f0a9b32d47f5bb7b432a8c0d",
    "examples/profession-cooldowns.json": "125b847daf49eabe2db6138bcf93c12084058b17c068bb342363d42834f175ee",
    "examples/addon-checks.json": "501b480d21fdedd021fd6ad1db673a2a753462b9395aa5135740446f3d8b43c0",
    "examples/feature-owner-map.json": "2f984abe136be5bbb74b9b8293bcda58e1d07e5c64f606c2024636b4cf9cb42f",
    "examples/feature-plan-proposals.json": "eba2dae382661e75e13dca82d9d2b41bc8b5e4810ba4b5387d40cf37227d2c55",
    "examples/waypoint-suggestions.json": "8decefdf109276497f151d699ab1b0f788d39a178f12208524a72bc5f1030b84",
    "feature-owner-map.schema.json": "bfc454a124307ad4a1bcf9dcfea9e792bd42e9efe6fb01b11a4da712eff61260",
    "feature-plan-proposals.schema.json": "6bd2b46b512cb688df8d1512420536018fe93c11edd792818f347f79d3ca20a1",
    "profession-cooldowns.schema.json": "33eef5ae227455f749f2a1d2f79f2a4f2931689d65f94a2366e40c35d0624473",
    "profession-skills.schema.json": "dd4f0d62904f80032d7d61cd2ee5701954bfea6e05a7b112e8f855456a715620",
    "raid-readiness.schema.json": "1786cce96ca5a5430be467a1e40aa705183a7c1af194ead7117b022a97656c2d",
    "seed/feature-catalog.json": "57700212847698e32e8fadca0649ce7b4b327510a5d38b2b1415d6d7a727742e",
    "waypoint-suggestions.schema.json": "698edb936caec735af4ab74bb1be5888816abcf0e5cf5c68e842f50b7f388c23",
}


def contract_manifest(root):
    """sha256 of every file under `root`, keyed by POSIX path relative to it."""
    return {path.relative_to(root).as_posix(): sha256(path.read_bytes()).hexdigest()
            for path in sorted(root.rglob("*")) if path.is_file()}


def official_contract_digest(root, vendor_set=VENDOR_SET):
    """kitguide-data scripts/contract_digest.py: sha256 of the header plus '<vendor>\\t<sha256>\\n' sorted by vendor."""
    lines = sorted((vendor.encode(), sha256((root / vendor).read_bytes()).hexdigest().encode()) for vendor in vendor_set)
    return "sha256:" + sha256(b"kitguide-contract-digest v1\n" + b"".join(v + b"\t" + h + b"\n" for v, h in lines)).hexdigest()
NOTE = "PRIVATE-NOTE"
LEAK = "LEAKED-NOTE"


def passes(instance, schema):
    try:
        assert_schema(instance, schema)
    except AssertionError:
        return False
    return True


def keys(value):
    if isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from keys(item)
    elif isinstance(value, list):
        for item in value:
            yield from keys(item)


class ExchangeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.file = self.root / "plan.json"
        self.addons = [
            {"id": ROUTE, "name": "Route", "version": "1", "url": ROUTE_URL, "folders": ["Route"]},
            {"id": ARROW, "name": "Arrow", "version": "2", "url": ARROW_URL, "folders": ["Arrow"]},
            {"id": STAGED, "name": "Staged", "version": "3", "url": STAGED_URL, "folders": ["Staged"], "installed": False},
            {"id": TOTEM, "name": "ForeverTotems", "version": "1.4.0", "url": TOTEM_URL, "folders": ["ForeverTotems"]},
            {"id": "external:Wayfarer", "name": "Wayfarer", "version": "1", "folders": ["Wayfarer"], "external": True},
        ]
        self.plan = FeaturePlan(self.file, [{"feature": "navigation", "name": "Navigation", "owner": ROUTE, "scope": "Route"}], self.addons)
        self.schemas = load_schemas()

    def save(self, **changes):
        request = {"revision": self.plan.snapshot()["revision"], "action": "save", "feature": "navigation",
                   "name": "Navigation", "scope": "Choose the route", "owner": ROUTE, "supports": [],
                   "notes": NOTE, "protected": True} | changes
        return self.plan.change(request)

    def proposals(self, rows, revision=None):
        return {"format": "feature-plan-proposals", "schema_version": 1, "generated_by": "waypoint",
                "generated_at": "2026-11-23T15:04:00Z", "based_on_plan_revision": revision or "ab" * 32,
                "proposals": rows}

    def proposal(self, **changes):
        row = {"id": "pp_31c0", "op": "set_owner", "feature": "navigation",
               "expect_before": {"owner": {"url": "https://github.com/example/route", "name": "Route", "folders": ["Route"]},
                                 "scope": "Choose the route"},
               "after": {"owner": {"url": ARROW_URL, "name": "Arrow", "folders": ["Arrow"]}},
               "reason": "Arrow should own the route.",
               "evidence": [{"kind": "page", "url": ARROW_URL, "date": "2026-11-21"}],
               "confidence": "likely"}
        row.update(changes)
        return row

    def suggestions(self, rows):
        return {"format": "waypoint-suggestions", "schema_version": 1, "generated_by": "waypoint",
                "generated_at": "2026-11-23T15:04:00Z", "suggestions": rows}

    def import_rows(self, rows, **fields):
        revision = self.plan.snapshot()["revision"]
        return self.plan.import_exchange(self.proposals(rows, revision) | fields, revision)

    def test_publisher_allowlist_is_the_four_agreed_hosts(self):
        self.assertEqual(PUBLISHER_HOSTS, frozenset({"curseforge.com", "github.com", "wowinterface.com", "wago.io"}))

    def test_vendored_contract_is_waypoints_folder_unaltered(self):
        self.assertEqual(contract_manifest(CONTRACT), VENDORED)
        self.assertEqual(official_contract_digest(CONTRACT), CONTRACT_DIGEST)
        self.assertEqual(set(VENDORED) - set(VENDOR_SET), CARRIED_EXTRAS)  # no new extras beside the vendor-set
        for name in ("feature-plan-proposals.json", "waypoint-suggestions.json"):
            self.assertEqual((OUTBOX / name).read_bytes(), (CONTRACT / "examples" / name).read_bytes())
        self.assertFalse((CONTRACT.parent / "v1").exists(), "The rewritten contract copy should be gone.")
        source = (CONTRACT.parent / "waypoint-v1.SOURCE.md").read_text(encoding="utf-8")
        self.assertIn(VENDORED_COMMIT, source)
        self.assertIn(CONTRACT_DIGEST, source)
        # No real Windows username anywhere in the vendored copy (scrubbed upstream).
        for path in CONTRACT.rglob("*"):
            if path.is_file():
                with self.subTest(path=path.name):
                    self.assertNotRegex(path.read_text(encoding="utf-8"), r"(?i)C:\\Users\\(?!<user>)[^\\<]+\\")

    def test_any_changed_vendored_byte_fails_the_pins(self):
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "waypoint-v1"
            shutil.copytree(CONTRACT, copy)
            self.assertEqual(contract_manifest(copy), VENDORED)
            for rel in VENDORED:
                with self.subTest(rel=rel):
                    path = copy / rel
                    original = path.read_bytes()
                    path.write_bytes(original[:-1] + bytes([original[-1] ^ 0x01]))
                    self.assertNotEqual(contract_manifest(copy), VENDORED)
                    if rel in VENDOR_SET:
                        self.assertNotEqual(official_contract_digest(copy), CONTRACT_DIGEST)
                    path.write_bytes(original)
            (copy / "extra.schema.json").write_bytes(b"{}\n")  # a new extra fails too
            self.assertNotEqual(contract_manifest(copy), VENDORED)
            self.assertEqual(official_contract_digest(copy), CONTRACT_DIGEST)  # non-strict: extras do not move it

    def test_official_digest_does_not_depend_on_listing_order(self):
        self.assertEqual(len(set(VENDOR_SET)), 16)
        self.assertEqual(official_contract_digest(CONTRACT, tuple(reversed(VENDOR_SET))), CONTRACT_DIGEST)

    def test_vendored_schemas_and_examples_agree(self):
        self.assertEqual(set(self.schemas), {"feature-owner-map.schema.json", "feature-plan-proposals.schema.json",
                                             "waypoint-suggestions.schema.json", "addon-checks.schema.json",
                                             "ah-prices.schema.json", "daily-snapshot.schema.json",
                                             "profession-cooldowns.schema.json", "profession-skills.schema.json",
                                             "raid-readiness.schema.json"})
        for name, schema in self.schemas.items():
            with self.subTest(name=name):
                walk_schema(schema, name)
                example = CONTRACT / "examples" / name.replace(".schema.json", ".json")
                if name in ("ah-prices.schema.json", "daily-snapshot.schema.json"):
                    self.assertFalse(example.exists())  # Waypoint-internal formats ship without an example.
                    continue
                assert_schema(json.loads(example.read_text(encoding="utf-8")), schema)
        for name in ("feature-plan-proposals.json", "waypoint-suggestions.json"):
            load_document((CONTRACT / "examples" / name).read_text(encoding="utf-8"))

    def test_kitguide_fixtures_match_the_vendored_schemas(self):
        for name in ("feature-owner-map", "feature-plan-proposals", "waypoint-suggestions"):
            with self.subTest(name=name):
                fixture = json.loads((EXCHANGE / f"{name}.json").read_text(encoding="utf-8"))
                assert_schema(fixture, self.schemas[f"{name}.schema.json"])
        load_document((EXCHANGE / "feature-plan-proposals.json").read_text(encoding="utf-8"))
        load_document((EXCHANGE / "waypoint-suggestions.json").read_text(encoding="utf-8"))

    def test_files_valid_under_waypoints_schema_are_not_rejected_by_stricter_rules(self):
        link = {"url": ARROW_URL, "date": "2026-11-21", "quote": "Worth a look."}
        suggestion = {
            "id": "sg_loose", "addon": {"url": MISSING_URL, "name": "Missing", "folders": ["Missing"]},
            "reason": "Nothing installed covers this job.", "recommendation": "consider",
            "settings_to_change": ["s" * 300] * 25,
            "sources": [link] * 9,
            "overlap": {"with": [{"url": ROUTE_URL}] * 9},
            "interface": -1, "mentions": 2_000_000, "version_seen": "v" * 80,
        }
        suggestions = self.suggestions([suggestion]) | {"generated_at": "2026-11-23T15:04:00-00:00"}
        assert_schema(suggestions, self.schemas["waypoint-suggestions.schema.json"])
        listed = load_document(suggestions)["suggestions"][0]
        self.assertEqual(len(listed["evidence"]), 9)
        self.assertEqual(len(listed["overlap"]["with"]), 9)
        self.assertNotIn("rating", listed["overlap"])
        no_overlap_detail = self.suggestions([suggestion | {"overlap": {"rating": "low", "with": [{"feature": "navigation"}]}}])
        assert_schema(no_overlap_detail, self.schemas["waypoint-suggestions.schema.json"])
        load_document(no_overlap_detail)
        proposals = self.proposals([self.proposal(evidence=[{"kind": "page", "url": ARROW_URL}] * 9,
                                                  after={"owner": {"url": "https://github.com/example", "name": "Example", "folders": ["Example"]}})],
                                   revision="not-a-hex-revision") | {"generated_at": "2026-11-23T15:04:00.123-00:00"}
        assert_schema(proposals, self.schemas["feature-plan-proposals.schema.json"])
        parsed = load_document(proposals)
        self.assertEqual(len(parsed["proposals"][0]["evidence"]), 9)
        self.assertEqual(parsed["proposals"][0]["after"]["owner"]["url"], "https://github.com/example")
        for stamp in ("2026-11-23T15:04:00+01:00", "2026-11-23 15:04:00Z", "2026-11-23T15:04:00Z\n"):
            with self.subTest(stamp=stamp), self.assertRaises(ValueError):
                load_document(self.suggestions([]) | {"generated_at": stamp})

    def test_schema_valid_external_suggestion_without_a_url_loads(self):
        schema = self.schemas["waypoint-suggestions.schema.json"]
        document = self.suggestions([{"id": "sg_external", "addon": {"name": "External", "folders": ["External"], "external": True},
                                      "reason": "A local addon covers this job.", "recommendation": "consider"}])
        assert_schema(document, schema)
        listed, = load_document(document)["suggestions"]
        self.assertEqual(listed["folders"], ["External"])
        self.assertNotIn("url", listed)
        imported = self.plan.import_exchange(document, self.plan.snapshot()["revision"])
        self.assertEqual([row["name"] for row in imported["suggested_addons"]], ["External"])
        # Without external:true, or with no folder, the schema still needs a url, and so does Kitguide.
        for addon in ({"name": "External", "folders": ["External"]}, {"name": "External", "folders": [], "external": True}):
            with self.subTest(addon=addon):
                bad = self.suggestions([{"id": "sg_external", "addon": addon, "reason": "Local.", "recommendation": "add"}])
                self.assertFalse(passes(bad, schema))
                self.assertRaises(ValueError, load_document, bad)

    def test_suggestions_the_schema_rejects_are_rejected(self):
        schema = self.schemas["waypoint-suggestions.schema.json"]
        base = {"id": "sg_strict", "addon": {"url": MISSING_URL, "name": "Missing", "folders": []},
                "reason": "Nothing installed covers this job.", "recommendation": "add"}
        good = self.suggestions([base | {"version_seen": "v" * 80}])
        assert_schema(good, schema)
        self.assertEqual(load_document(good)["suggestions"][0]["version_seen"], "v" * 80)
        missing = dict(base)
        del missing["recommendation"]
        for name, row in (("missing recommendation", missing), ("null recommendation", base | {"recommendation": None}),
                          ("long version", base | {"version_seen": "v" * 81}), ("numeric version", base | {"version_seen": 2})):
            with self.subTest(name):
                bad = self.suggestions([row])
                self.assertFalse(passes(bad, schema))
                self.assertRaises(ValueError, load_document, bad)

    def test_parser_is_not_stricter_than_the_schema_on_repeats_and_whole_floats(self):
        suggestion = {"id": "sg_float", "addon": {"url": MISSING_URL, "name": "Missing", "folders": []},
                      "reason": "Fine.", "recommendation": "add", "mentions": 5.0, "interface": 11200.0}
        document = self.suggestions([suggestion])
        assert_schema(document, self.schemas["waypoint-suggestions.schema.json"])
        load_document(document)
        for field, value in (("mentions", 5.5), ("mentions", -1.0), ("interface", 1.5), ("mentions", True)):
            with self.subTest(field=field, value=value):
                bad = self.suggestions([suggestion | {field: value}])
                self.assertFalse(passes(bad, self.schemas["waypoint-suggestions.schema.json"]))
                self.assertRaises(ValueError, load_document, bad)
        self.save(protected=False)
        revision = self.plan.snapshot()["revision"]
        twice = self.proposals([self.proposal(), self.proposal(id="pp_scope", op="edit_scope", after={"scope": "Plan the route"})], revision)
        assert_schema(twice, self.schemas["feature-plan-proposals.schema.json"])
        self.assertEqual([row["feature"] for row in load_document(twice)["proposals"]], ["navigation", "navigation"])
        draft = self.plan.import_exchange(twice, revision)["draft"]
        # One change per feature in a draft. The other one is listed as not applied, never merged silently.
        self.assertEqual([row["id"] for row in draft["suggestions"]], ["pp_31c0"])
        self.assertEqual([row["id"] for row in draft["conflicts"]], ["pp_scope"])
        self.assertIn("same feature", draft["conflicts"][0]["conflict"])

    def test_a_repeated_feature_reviews_the_first_reviewable_proposal(self):
        # Re-check 2, call 3 and n4 (verify9): [add_support (stale), add_feature] used to leave 0 ready.
        stale = self.proposal(id="pp_stale", op="add_support", feature="bags",
                              expect_before={"owner": {"url": ROUTE_URL, "name": "Route", "folders": ["Route"]}},
                              after={"supports": [{"addon": {"url": ROUTE_URL, "name": "Route", "folders": ["Route"]}, "role": "Count"}]})
        fresh = self.proposal(id="pp_fresh", op="add_feature", feature="bags", expect_before=None,
                              after={"name": "Bags", "owner": {"url": ARROW_URL, "name": "Arrow", "folders": ["Arrow"]}})
        later = self.proposal(id="pp_later", op="add_feature", feature="bags", expect_before=None,
                              after={"name": "Bags too", "owner": {"url": ROUTE_URL, "name": "Route", "folders": ["Route"]}})
        document = self.proposals([stale, fresh, later])
        assert_schema(document, self.schemas["feature-plan-proposals.schema.json"])
        draft = self.import_rows([stale, fresh, later])["draft"]
        self.assertEqual([row["id"] for row in draft["suggestions"]], ["pp_fresh"])
        self.assertEqual([row["id"] for row in draft["conflicts"]], ["pp_stale", "pp_later"])
        for row in draft["conflicts"]:
            with self.subTest(row=row["id"]):
                self.assertIn("same feature", row["conflict"])
                self.assertNotIn("import this file again", row["conflict"])
                self.assertIn("separately", row["conflict"])
        # Nothing reviewable: the first proposal keeps its own reason and the rest are listed as repeats.
        draft = self.import_rows([stale, stale | {"id": "pp_stale_2"}])["draft"]
        self.assertEqual(draft["suggestions"], [])
        self.assertIn("not in the current plan", draft["conflicts"][0]["conflict"])
        self.assertIn("same feature", draft["conflicts"][1]["conflict"])

    def test_add_feature_without_a_name_takes_it_from_the_feature_id(self):
        # Re-check 2, n3: the schema does not require after.name, so the file must not be rejected.
        owner = {"url": ARROW_URL, "name": "Arrow", "folders": ["Arrow"]}
        rows = [self.proposal(id="pp_noname", op="add_feature", feature="bag_sorting", expect_before=None, after={"owner": owner}),
                self.proposal(id="pp_blank", op="add_feature", feature="loot", expect_before=None, after={"name": "", "owner": owner}),
                self.proposal(id="pp_nothing", op="add_feature", feature="__", expect_before=None, after={"owner": owner}),
                self.proposal(id="pp_named", op="add_feature", feature="maps", expect_before=None, after={"name": "World maps", "owner": owner})]
        document = self.proposals(rows)
        assert_schema(document, self.schemas["feature-plan-proposals.schema.json"])
        load_document(document)
        draft = self.import_rows(rows)["draft"]
        names = {row["id"]: row["name"] for row in draft["suggestions"]}
        self.assertEqual(names, {"pp_noname": "bag sorting", "pp_blank": "loot", "pp_named": "World maps"})
        # A feature id with no letters or digits gives no usable name: only that row is not applied.
        conflict, = draft["conflicts"]
        self.assertEqual(conflict["id"], "pp_nothing")
        self.assertIn("feature name", conflict["conflict"])
        accepted = self.plan.accept({"revision": self.plan.snapshot()["revision"], "draft_id": draft["id"], "ids": ["pp_noname"]})
        self.assertEqual(next(row for row in accepted["features"] if row["feature"] == "bag_sorting")["name"], "bag sorting")
        # A name that is not text is still invalid under the schema, and still rejected.
        bad = self.proposals([rows[0] | {"after": {"name": 5, "owner": owner}}])
        self.assertFalse(passes(bad, self.schemas["feature-plan-proposals.schema.json"]))
        self.assertRaises(ValueError, load_document, bad)

    def test_id_and_feature_patterns_match_waypoint_at_the_boundaries(self):
        schema = self.schemas["feature-plan-proposals.schema.json"]
        item = schema["properties"]["proposals"]["items"]["properties"]
        ids = {"pp_1": True, "a" * 80: True, "a" * 81: False, "a": False, "sonah.buff_reminders_off": True,
               "Pp_1": False, ".pp_1": False, "_pp": False, " pp_1": False, "pp_1 ": False, "pp_1\n": False}
        features = {"a": True, "a" * 80: True, "a" * 81: False, "nav-bar_2": True, "nav.bar": False,
                    "Nav": False, " nav": False, "nav ": False, "nav\n": False, "": False}
        for value, ok in ids.items():
            with self.subTest(id=value):
                self.assertEqual(passes(value, item["id"]), ok)
                document = self.proposals([self.proposal(id=value)])
                if ok:
                    load_document(document)
                else:
                    self.assertRaises(ValueError, load_document, document)
        for value, ok in features.items():
            with self.subTest(feature=value):
                self.assertEqual(passes(value, item["feature"]), ok)
                document = self.proposals([self.proposal(feature=value)])
                gap = self.suggestions([{"id": "sg_gap", "addon": {"url": MISSING_URL, "name": "Missing", "folders": []},
                                         "reason": "A gap.", "recommendation": "consider", "gap_feature": value}])
                self.assertEqual(passes(value, self.schemas["waypoint-suggestions.schema.json"]["properties"]["suggestions"]["items"]["properties"]["gap_feature"]), ok)
                if ok:
                    load_document(document)
                    load_document(gap)
                else:
                    self.assertRaises(ValueError, load_document, document)
                    if value:  # An empty gap_feature is the same as leaving it out.
                        self.assertRaises(ValueError, load_document, gap)
        self.save()
        stored = read_json(self.file)
        stored["features"]["nav.bar"] = dict(stored["features"]["navigation"])
        write_json(self.file, stored)
        with self.assertRaisesRegex(ValueError, "Unknown feature"):
            self.plan.change({"revision": self.plan.snapshot()["revision"], "action": "save", "feature": "nav.bar",
                              "name": "Dotted", "scope": "", "owner": "", "supports": [], "notes": ""})

    def test_kitguide_owner_map_fixture_shows_only_rows_kitguide_can_export(self):
        fixture = json.loads((EXCHANGE / "feature-owner-map.json").read_text(encoding="utf-8"))
        for row in fixture["features"]:
            with self.subTest(feature=row["feature"]):
                if row.get("origin") in ("accepted Waypoint draft", "accepted AI draft"):
                    self.assertIs(row["protected"], True)  # accept always protects
                self.assertNotIn("notes", row)
        # The vendored example agrees: every accepted Waypoint-draft row is protected.
        vendored = json.loads((CONTRACT / "examples" / "feature-owner-map.json").read_text(encoding="utf-8"))
        accepted = [row for row in vendored["features"] if row.get("origin") == "accepted Waypoint draft"]
        self.assertTrue(accepted)
        for row in accepted:
            with self.subTest(feature=row["feature"]):
                self.assertIs(row["protected"], True)

    def test_schema_checker_patterns_are_anchored(self):
        schema = {"type": "string", "pattern": "^[a-z0-9][a-z0-9._-]{1,79}$"}
        assert_schema("pp_1", schema)
        for bad in ("pp_1\n", " pp_1", "a" * 81, "Pp_1"):
            with self.subTest(value=bad), self.assertRaises(AssertionError):
                assert_schema(bad, schema)

    def test_export_round_trip_uses_urls_and_omits_notes_and_package_ids(self):
        self.save(supports=[{"addon": ARROW, "role": "Draw the arrow"}, {"addon": "external:Wayfarer", "role": "Keep local notes"}])
        self.plan.change({"revision": self.plan.snapshot()["revision"], "feature": "navigation", "action": "remove"})
        self.save(feature="", name="Totem bar", scope="Show the totem timers", owner=TOTEM, supports=[], protected=True)
        first = self.plan.export_map()
        second = self.plan.export_map()
        assert_schema(first, self.schemas["feature-owner-map.schema.json"])
        self.assertEqual({key: value for key, value in first.items() if key != "generated_at"},
                         {key: value for key, value in second.items() if key != "generated_at"})
        self.assertNotIn("notes", set(keys(first)))
        self.assertNotIn(NOTE, json.dumps(first))
        body = json.dumps({key: value for key, value in first.items() if key not in ("plan_revision", "collection_digest")})
        for opaque in (ROUTE, ARROW, STAGED, TOTEM, "external:Wayfarer"):
            self.assertNotIn(opaque, body)
        hidden = next(row for row in first["features"] if row["feature"] == "navigation")
        self.assertTrue(hidden["hidden"])
        self.assertTrue(hidden["protected"])
        self.assertEqual(hidden["supports"][0]["addon"]["url"], ARROW_URL)
        self.assertEqual(hidden["supports"][0]["addon"]["folders"], ["Arrow"])
        self.assertEqual(hidden["supports"][1]["addon"]["external"], True)
        self.assertEqual(hidden["supports"][1]["addon"]["folders"], ["Wayfarer"])
        self.assertNotIn("url", hidden["supports"][1]["addon"])
        totem = next(row for row in first["features"] if row["name"] == "Totem bar")
        self.assertEqual(totem["owner"]["url"], TOTEM_URL)
        self.assertEqual(totem["owner"]["folders"], ["ForeverTotems"])
        self.assertIn(first["plan_revision"], json.dumps(first))
        with self.assertRaisesRegex(ValueError, "cannot be imported"):
            self.plan.import_exchange(first, self.plan.snapshot()["revision"])

    def test_import_validation_limits_and_ignored_fields(self):
        self.save(protected=False)
        revision = self.plan.snapshot()["revision"]
        before = self.file.read_bytes()
        rejected = [
            (self.proposals([self.proposal()], revision) | {"schema_version": 2}, "newer Kitguide"),
            ({"format": "addon-checks", "schema_version": 1}, "not a Waypoint"),
            (self.proposals([self.proposal(after={"owner": {"url": "https://evil.example/addon"}})], revision), "allowlist"),
            (self.proposals([self.proposal(after={"owner": {"url": "http://github.com/example/arrow"}})], revision), "https"),
            (self.proposals([self.proposal(after={"owner": {"url": "https://user:secret@github.com/example/arrow"}})], revision), "https"),
            (self.proposals([self.proposal(after={"owner": {"url": "https://addons.wago.io/arrow"}})], revision), "allowlist"),
            (self.proposals([self.proposal(reason="two\nlines")], revision), "single-line"),
            ("[]", "not a Waypoint"),
            (" " * (MAX_BYTES + 1), "256 KB"),
        ]
        for document, message in rejected:
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                self.plan.import_exchange(document, revision)
            self.assertEqual(self.file.read_bytes(), before)
        rows = [self.proposal(id=f"pp_{index:04d}", feature=f"job_{index}") for index in range(31)]
        with self.assertRaisesRegex(ValueError, "too many proposals"):
            self.plan.import_exchange(self.proposals(rows, revision), revision)
        self.assertEqual(self.file.read_bytes(), before)
        leaked = self.proposal(notes=LEAK, after={"notes": LEAK, "owner": {"url": ARROW_URL}, "extra": "ignored"})
        result = self.import_rows([leaked], mystery="ignored")
        self.assertNotIn(LEAK, self.file.read_text(encoding="utf-8"))
        self.assertEqual(len(result["draft"]["suggestions"]), 1)
        accepted = self.plan.accept({"revision": result["revision"], "draft_id": result["draft"]["id"], "ids": [result["draft"]["suggestions"][0]["id"]]})
        saved = next(row for row in accepted["features"] if row["feature"] == "navigation")
        self.assertEqual(saved["notes"], NOTE)
        self.assertEqual(saved["owner"], ARROW)
        self.assertNotIn(LEAK, self.file.read_text(encoding="utf-8"))

    def test_stale_expect_before_is_shown_and_not_applied(self):
        self.save(protected=False)
        result = self.import_rows([self.proposal(expect_before={"scope": "Old scope"})])
        self.assertEqual(result["features"][0]["owner"], ROUTE)
        self.assertEqual(result["draft"]["suggestions"], [])
        self.assertTrue(result["draft"]["conflicts"][0]["conflict"].startswith("Stale:"))
        self.assertIn("scope", result["draft"]["conflicts"][0]["conflict"])
        with self.assertRaisesRegex(ValueError, "Select the suggestions"):
            self.plan.accept({"revision": result["revision"], "draft_id": result["draft"]["id"], "ids": ["pp_31c0"]})
        self.assertEqual(self.plan.snapshot()["features"][0]["owner"], ROUTE)
        missing_check = self.import_rows([self.proposal(expect_before=None)])
        self.assertTrue(missing_check["draft"]["conflicts"][0]["conflict"].startswith("Stale:"))

    def test_revision_mismatch_warns_without_blocking_a_matching_proposal(self):
        self.save(protected=False)
        result = self.import_rows([self.proposal()], based_on_plan_revision="cd" * 32)
        self.assertIn("different plan export", result["draft"]["revision_note"])
        self.assertEqual(len(result["draft"]["suggestions"]), 1)
        self.assertFalse(result["draft"]["stale"])

    def test_protected_and_hidden_features_are_skipped_with_reasons(self):
        self.save()
        protected = self.import_rows([self.proposal()])
        self.assertEqual(protected["draft"]["suggestions"], [])
        self.assertEqual(protected["draft"]["skipped_protected"], 1)
        self.assertIn("Protected", protected["draft"]["skipped"][0]["reason"])
        self.assertEqual(protected["features"][0]["notes"], NOTE)
        stored = read_json(self.file)
        stored["features"]["navigation"]["protected"] = False
        stored["features"]["navigation"]["hidden"] = True
        write_json(self.file, stored)
        hidden = self.import_rows([self.proposal()])
        self.assertIn("Hidden", hidden["draft"]["skipped"][0]["reason"])
        self.assertTrue(hidden["features"][0]["hidden"])
        self.assertEqual(hidden["features"][0]["notes"], NOTE)

    def test_missing_owner_or_support_goes_to_suggested_addons(self):
        self.save(protected=False, supports=[{"addon": ARROW, "role": "Draw the arrow"}])
        missing_owner = self.import_rows([self.proposal(after={"owner": {"url": MISSING_URL, "name": "Missing", "folders": ["Missing"]}})])
        self.assertEqual(missing_owner["draft"]["suggestions"], [])
        urls = lambda snapshot: [row.get("url") for row in snapshot["suggested_addons"]]
        self.assertIn(MISSING_URL, urls(missing_owner))
        missing_support = self.import_rows([self.proposal(
            id="pp_support", op="add_support",
            after={"supports": [{"addon": {"url": "https://wowinterface.com/downloads/info9-Pack.html", "name": "Pack"}, "role": "Pack the bags"}]})])
        self.assertEqual(missing_support["draft"]["suggestions"], [])
        self.assertIn("https://wowinterface.com/downloads/info9-Pack.html", urls(missing_support))
        staged = self.import_rows([self.proposal(id="pp_staged", op="set_owner", after={"owner": {"url": STAGED_URL, "name": "Staged"}})])
        self.assertEqual(staged["draft"]["suggestions"], [])
        staged_row = next(row for row in staged["suggested_addons"] if row.get("url") == STAGED_URL)
        self.assertIn(staged_row["evidence"][0]["url"], {ARROW_URL, "https://github.com/example/arrow"})
        self.assertIn("Nothing was installed", staged["message"])
        self.assertEqual(read_json(self.file)["features"]["navigation"]["owner"], ROUTE)
        self.assertEqual(read_json(self.file)["features"]["navigation"]["supports"], [{"addon": ARROW, "role": "Draw the arrow"}])
        self.assertEqual(read_json(self.file)["features"]["navigation"]["notes"], NOTE)

    def test_curseforge_and_github_links_match_installed_addons(self):
        self.save(protected=False, owner=TOTEM, scope="Show the totem timers")
        result = self.import_rows([self.proposal(
            expect_before={"owner": {"url": "https://curseforge.com/wow/addons/forevertotems"}, "scope": "Show the totem timers"},
            after={"owner": {"url": "https://github.com/example/route", "name": "Route"}})])
        self.assertEqual(len(result["draft"]["suggestions"]), 1)
        self.assertEqual(result["draft"]["conflicts"], [])

    def test_accept_and_undo_keep_private_notes(self):
        self.save(protected=False, supports=[{"addon": ARROW, "role": "Draw the arrow"}])
        result = self.import_rows([self.proposal(op="edit_scope", after={"scope": "Pick the next turn"})])
        self.assertEqual(result["draft"]["source"], "waypoint")
        accepted = self.plan.accept({"revision": result["revision"], "draft_id": result["draft"]["id"], "ids": ["pp_31c0"]})
        saved = next(row for row in accepted["features"] if row["feature"] == "navigation")
        self.assertEqual(saved["scope"], "Pick the next turn")
        self.assertEqual(saved["notes"], NOTE)
        self.assertEqual(saved["origin"], "accepted Waypoint draft")
        self.assertTrue(saved["protected"])
        self.plan.change({"revision": accepted["revision"], "action": "save", "feature": "navigation", "name": "Navigation",
                          "scope": "Later manual edit", "owner": ROUTE, "supports": [{"addon": ARROW, "role": "Draw the arrow"}],
                          "notes": NOTE, "protected": False})
        undone = self.plan.undo({"revision": self.plan.snapshot()["revision"]})
        self.assertEqual(undone["features"][0]["scope"], "Later manual edit")
        self.assertIn("Kept 1", undone["message"])
        self.assertEqual(undone["features"][0]["notes"], NOTE)

    def test_hide_accept_and_support_changes_use_the_same_undo_batch(self):
        self.save(protected=False, supports=[{"addon": ARROW, "role": "Draw the arrow"}])
        result = self.import_rows([
            self.proposal(id="pp_hide", op="hide_feature", after={}),
            self.proposal(id="pp_add", op="add_feature", feature="bags", expect_before=None,
                          after={"name": "Bags", "scope": "Sort the bags", "owner": {"url": ARROW_URL, "name": "Arrow"},
                                 "supports": [{"addon": {"url": ROUTE_URL, "name": "Route"}, "role": "Show the route beside the bags"}]}),
        ])
        self.assertEqual({row["id"] for row in result["draft"]["suggestions"]}, {"pp_hide", "pp_add"})
        accepted = self.plan.accept({"revision": result["revision"], "draft_id": result["draft"]["id"], "ids": ["pp_hide", "pp_add"]})
        hidden = next(row for row in accepted["features"] if row["feature"] == "navigation")
        added = next(row for row in accepted["features"] if row["feature"] == "bags")
        self.assertTrue(hidden["hidden"])
        self.assertEqual(hidden["notes"], NOTE)
        self.assertEqual(added["origin"], "accepted Waypoint draft")
        self.assertEqual(added["notes"], "")
        self.assertEqual(added["supports"], [{"addon": ROUTE, "role": "Show the route beside the bags"}])
        restored = self.plan.undo({"revision": accepted["revision"]})
        self.assertEqual(len(restored["features"]), 1)
        self.assertFalse(restored["features"][0]["hidden"])
        self.assertEqual(restored["features"][0]["notes"], NOTE)

    def test_remove_support_matches_by_publisher_url(self):
        self.save(protected=False, supports=[{"addon": ARROW, "role": "Draw the arrow"}, {"addon": "external:Wayfarer", "role": "Keep local notes"}])
        result = self.import_rows([self.proposal(
            op="remove_support",
            expect_before={"supports": [
                {"addon": {"url": "https://github.com/example/arrow"}, "role": "Draw the arrow"},
                {"addon": {"external": True, "folders": ["Wayfarer"]}, "role": "Keep local notes"},
            ]},
            after={"supports": [{"addon": {"external": True, "folders": ["Wayfarer"]}}]})])
        self.assertEqual(result["draft"]["suggestions"][0]["supports"], [{"addon": ARROW, "role": "Draw the arrow"}])
        self.assertEqual(result["draft"]["conflicts"], [])

    def test_waypoint_suggestions_do_not_touch_the_draft_or_notes(self):
        self.save()
        draft = self.import_rows([self.proposal()])
        document = self.suggestions([{
            "id": "sg_8f2a",
            "addon": {"url": MISSING_URL, "name": "Missing", "folders": ["Missing"]},
            "reason": "Nothing installed covers this job.",
            "sources": [{"url": MISSING_URL, "date": "2026-11-21", "quote": "Worth a look."}],
            "overlap": {"rating": "partial", "with": [{"url": ROUTE_URL, "feature": "navigation", "detail": "Route does not do this job."}]},
            "recommendation": "consider",
            "version_seen": "1.4.0-forever",
            "settings_to_change": ["Do not apply this from the file."],
            "gap_feature": "totem_bar",
        }])
        result = self.plan.import_exchange(document, draft["revision"])
        self.assertEqual(result["draft"]["id"], draft["draft"]["id"])
        self.assertEqual(result["features"][0]["notes"], NOTE)
        suggestion = result["suggested_addons"][0]
        self.assertEqual(suggestion["url"], MISSING_URL)
        self.assertEqual(suggestion["overlap"]["with"][0]["detail"], "Route does not do this job.")
        self.assertEqual(suggestion["evidence"][0]["url"], MISSING_URL)
        self.assertNotIn("settings_to_change", suggestion)
        self.assertIn("Nothing was installed", result["message"])
        self.assertNotIn("Do not apply", self.file.read_text(encoding="utf-8"))

    def test_codex_draft_origin_stays_distinct(self):
        self.save()
        suggestion = {"feature": "", "name": "Guide navigation", "scope": "Choose the route", "owner": ARROW,
                      "supports": [], "notes": "", "reason": "A second opinion."}
        with patch("public_summary.structured", return_value=(200, {"suggestions": [suggestion]})) as model:
            result = self.plan.draft({"revision": self.plan.snapshot()["revision"], "goals": "Less clutter"}, self.root, lambda *args, **kwargs: None)
        self.assertNotIn(NOTE, model.call_args.args[0])
        self.assertNotIn("source", result["draft"])
        accepted = self.plan.accept({"revision": result["revision"], "draft_id": result["draft"]["id"], "ids": [result["draft"]["suggestions"][0]["id"]]})
        added = next(row for row in accepted["features"] if row["name"] == "Guide navigation")
        self.assertEqual(added["origin"], "accepted AI draft")
        self.assertEqual(next(row for row in accepted["features"] if row["feature"] == "navigation")["notes"], NOTE)

    def test_thirty_proposals_import_and_thirty_one_do_not(self):
        self.save(protected=False)
        revision = self.plan.snapshot()["revision"]
        rows = [self.proposal(id=f"pp_{index:04d}", feature=f"job_{index}") for index in range(30)]
        result = self.plan.import_exchange(self.proposals(rows, revision), revision)
        self.assertEqual(len(result["draft"]["conflicts"]), 30)
        self.assertEqual(read_json(self.file)["features"]["navigation"]["notes"], NOTE)
        with self.assertRaisesRegex(ValueError, "too many"):
            self.plan.import_exchange(self.proposals(rows + [self.proposal(id="pp_more", feature="job_more")], revision), self.plan.snapshot()["revision"])


    def test_waypoint_seed_batch_imports_without_a_prior_export(self):
        batch = json.loads((CONTRACT / "examples" / "feature-plan-proposals.json").read_text(encoding="utf-8"))
        suggestions = json.loads((CONTRACT / "examples" / "waypoint-suggestions.json").read_text(encoding="utf-8"))
        self.assertEqual(len(batch["proposals"]), 28)
        self.assertIsNone(batch["based_on_plan_revision"])
        self.assertTrue(any(item.get("kind") == "files" and "url" not in item for row in batch["proposals"] for item in row["evidence"]))
        parsed = load_document(batch)
        self.assertIsNone(parsed["based_on_plan_revision"])
        load_document(suggestions)
        self.save()
        stored = read_json(self.file)
        stored["features"]["interface"] = {"name": "Interface", "scope": "Old", "owner": ROUTE, "supports": [],
                                           "notes": NOTE, "hidden": False, "protected": True, "origin": "manual"}
        write_json(self.file, stored)
        for row in self.plan.addons:
            if row["id"] == ROUTE:
                row.update(name="EllesmereUI", url="https://github.com/EllesmereGaming/EllesmereUI", folders=["EllesmereUI"])
        result = self.plan.import_exchange(batch, self.plan.snapshot()["revision"])
        self.assertNotIn("revision_note", result["draft"])
        self.assertTrue(any(row["feature"] == "interface" for row in result["draft"]["skipped"]))
        chronicle = next(row for row in result["draft"]["suggestions"] if row["feature"] == "chronicle")
        self.assertTrue(chronicle["protected"])
        self.assertEqual(next(row for row in result["features"] if row["feature"] == "interface")["notes"], NOTE)
        accepted = self.plan.accept({"revision": result["revision"], "draft_id": result["draft"]["id"], "ids": [chronicle["id"]]})
        saved = next(row for row in accepted["features"] if row["feature"] == "chronicle")
        self.assertTrue(saved["protected"])
        self.assertEqual(saved["origin"], "accepted Waypoint draft")
        self.assertEqual(next(row for row in accepted["features"] if row["feature"] == "interface")["notes"], NOTE)
        listed = self.plan.import_exchange(suggestions, accepted["revision"])
        self.assertGreaterEqual(len(listed["suggested_addons"]), 1)
        self.assertNotIn("settings_to_change", json.dumps(listed["suggested_addons"]))
        # Ids may be dotted. Feature keys may not (Waypoint's feature pattern has no dot).
        dotted = self.proposal(id="sonah.buff_reminders_off", op="add_feature", feature="sonah_buff_reminders_off", expect_before=None,
                               after={"name": "Sonah reminders", "scope": "Off", "owner": {"url": ARROW_URL, "name": "Arrow"}})
        loaded = load_document(self.proposals([dotted], self.plan.snapshot()["revision"]))
        self.assertEqual(loaded["proposals"][0]["id"], "sonah.buff_reminders_off")

    def test_export_splits_after_thirty_features(self):
        features = {f"job_{index}": {"name": f"Job {index}", "scope": "A job", "owner": "", "supports": [], "notes": NOTE,
                                    "hidden": False, "protected": True, "origin": "manual"} for index in range(31)}
        write_json(self.file, {"schema_version": 2, "features": features})
        batches = export_batches(FeaturePlan(self.file, addons=self.addons))
        self.assertEqual(len(batches), 2)
        self.assertEqual(len(batches[0]["features"]), 30)
        self.assertEqual(len(batches[1]["features"]), 1)
        self.assertEqual(batches[1]["batch"], 2)
        self.assertNotIn(NOTE, json.dumps(batches))
        for batch in batches:
            assert_schema({key: value for key, value in batch.items() if key not in {"batch", "batches"}}, self.schemas["feature-owner-map.schema.json"])

    def test_export_splits_to_stay_under_256_kib_per_file(self):
        def folders(prefix):
            return [f"{prefix}{index:02d}" + "é" * 70 for index in range(32)]
        addons = [{"id": f"{index:032x}", "name": f"Big {index}", "version": "1", "url": f"https://github.com/example/big{index}",
                   "folders": folders(f"B{index}")} for index in range(6)]
        features = {f"job_{index:02d}": {"name": "N" * 100, "scope": "S" * 500, "owner": addons[0]["id"],
                                         "supports": [{"addon": addon["id"], "role": "R" * 300} for addon in addons[1:]],
                                         "notes": NOTE, "hidden": False, "protected": True, "origin": "manual"} for index in range(30)}
        write_json(self.file, {"schema_version": 2, "features": features})
        batches = export_batches(FeaturePlan(self.file, addons=addons))
        self.assertGreater(len(batches), 1)
        self.assertEqual([row["feature"] for batch in batches for row in batch["features"]], sorted(features))
        for batch in batches:
            body = (json.dumps(batch, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
            self.assertLessEqual(len(body), MAX_BYTES)
            self.assertLessEqual(len(batch["features"]), 30)
            assert_schema(batch, self.schemas["feature-owner-map.schema.json"])
            self.assertEqual(batch["batches"], len(batches))
        self.assertNotIn(NOTE, json.dumps(batches))

    def test_export_never_writes_an_addon_reference_waypoint_rejects(self):
        addons = [
            {"id": "e" * 32, "name": "Local copy", "version": "1", "folders": ["Local"]},  # no link, not external
            {"id": "f" * 32, "name": "No folders", "version": "1", "url": ARROW_URL, "folders": []},
            {"id": "external:Empty", "name": "Empty", "version": "1", "folders": [], "external": True},
            {"id": "a" * 32, "name": "Twice", "version": "1", "url": ROUTE_URL, "folders": ["Route", "Route", "route"]},
        ]
        features = {"local": {"name": "Local", "scope": "", "owner": "e" * 32,
                              "supports": [{"addon": "external:Empty", "role": "Nothing"}, {"addon": "f" * 32, "role": "Draw"}],
                              "notes": "", "hidden": False, "protected": True, "origin": "manual"},
                    "twice": {"name": "Twice", "scope": "", "owner": "a" * 32, "supports": [], "notes": "",
                              "hidden": False, "protected": True, "origin": "manual"}}
        write_json(self.file, {"schema_version": 2, "features": features})
        document, = export_batches(FeaturePlan(self.file, addons=addons))
        assert_schema(document, self.schemas["feature-owner-map.schema.json"])
        local = next(row for row in document["features"] if row["feature"] == "local")
        self.assertNotIn("owner", local)
        self.assertEqual([item["addon"]["url"] for item in local["supports"]], [ARROW_URL])
        self.assertEqual(local["supports"][0]["addon"]["folders"], [])
        twice = next(row for row in document["features"] if row["feature"] == "twice")
        self.assertEqual(twice["owner"]["folders"], ["Route"])

    def test_inbox_banner_tracks_new_seen_changed_and_invalid_files(self):
        inbox = self.root.joinpath(*INBOX_PARTS)
        self.assertEqual(scan_inbox(inbox, set())["count"], 0)
        self.assertFalse(inbox.exists())
        inbox.parent.mkdir()
        created = ensure_inbox(inbox)
        self.assertTrue(created["created"])
        self.assertFalse(ensure_inbox(inbox)["created"])
        path = inbox / "feature-plan-proposals.json"
        path.write_text(json.dumps(self.proposals([self.proposal()])), encoding="utf-8")
        first = scan_inbox(inbox, set())
        self.assertEqual(first["count"], 1)
        seen = {first["files"][0]["sha256"]}
        self.assertEqual(scan_inbox(inbox, seen)["count"], 0)
        path.write_text(json.dumps(self.proposals([self.proposal(reason="Changed reason.")])), encoding="utf-8")
        changed = scan_inbox(inbox, seen)
        self.assertEqual(changed["count"], 1)
        (inbox / "feature-plan-proposals-bad.json").write_text("{", encoding="utf-8")
        broken = scan_inbox(inbox, set())
        self.assertTrue(any(item.get("error") for item in broken["files"]))
        before = path.read_bytes()
        self.save(protected=True)
        outcome = review_inbox(self.plan, inbox, set(), self.plan.snapshot()["revision"])
        self.assertTrue(any(item["error"] for item in outcome["errors"]))
        self.assertEqual(outcome["snapshot"]["draft"]["skipped_protected"], 1)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(next(row for row in outcome["snapshot"]["features"] if row["feature"] == "navigation")["notes"], NOTE)

    def test_one_bad_inbox_file_does_not_hide_the_others(self):
        self.save(protected=False)
        inbox = self.root / "inbox"
        inbox.mkdir()
        (inbox / "feature-plan-proposals-good.json").write_text(json.dumps(self.proposals([self.proposal()])), encoding="utf-8")
        (inbox / "feature-plan-proposals-op.json").write_text(json.dumps(self.proposals([self.proposal(op=[])])), encoding="utf-8")
        (inbox / "feature-plan-proposals-deep.json").write_text("[" * 100_000 + "]" * 100_000, encoding="utf-8")
        (inbox / "waypoint-suggestions-rec.json").write_text(json.dumps(self.suggestions([{
            "id": "sg_bad", "addon": {"url": MISSING_URL, "name": "Missing", "folders": []}, "reason": "Bad.", "recommendation": ["add"]}])), encoding="utf-8")
        scanned = scan_inbox(inbox, set())
        by_name = {item["name"]: item for item in scanned["files"]}
        self.assertEqual(scanned["count"], 4)
        self.assertNotIn("error", by_name["feature-plan-proposals-good.json"])
        for name in ("feature-plan-proposals-op.json", "feature-plan-proposals-deep.json", "waypoint-suggestions-rec.json"):
            with self.subTest(name=name):
                self.assertTrue(by_name[name]["error"])
                self.assertTrue(by_name[name]["sha256"])
        outcome = review_inbox(self.plan, inbox, set(), self.plan.snapshot()["revision"])
        self.assertEqual(len(outcome["snapshot"]["draft"]["suggestions"]), 1)
        self.assertEqual({row["name"] for row in outcome["errors"]},
                         {"feature-plan-proposals-op.json", "feature-plan-proposals-deep.json", "waypoint-suggestions-rec.json"})
        self.assertTrue(all(row["error"] for row in outcome["errors"]))
        for document in (self.proposals([self.proposal(confidence=[])]), self.proposals([self.proposal(op={})])):
            self.assertRaises(ValueError, load_document, document)
        with self.assertRaisesRegex(ValueError, "nested"):
            load_document("[" * 100_000 + "]" * 100_000)

    def test_an_unexpected_error_in_one_inbox_file_is_reported_for_that_file(self):
        inbox = self.root / "inbox"
        inbox.mkdir()
        (inbox / "feature-plan-proposals-a.json").write_text(json.dumps(self.proposals([self.proposal()])), encoding="utf-8")
        (inbox / "feature-plan-proposals-b.json").write_text(json.dumps(self.proposals([self.proposal(id="pp_b")])), encoding="utf-8")
        real = load_document
        def flaky(raw):
            if "pp_b" in raw:
                raise OSError("gone")
            return real(raw)
        with patch("feature_exchange.load_document", side_effect=flaky):
            scanned = scan_inbox(inbox, set())
        by_name = {item["name"]: item for item in scanned["files"]}
        self.assertNotIn("error", by_name["feature-plan-proposals-a.json"])
        self.assertIn("could not be read", by_name["feature-plan-proposals-b.json"]["error"])

    def test_each_inbox_file_is_its_own_draft_and_review_never_replaces_an_open_draft(self):
        self.save(protected=False)
        inbox = self.root / "inbox"
        inbox.mkdir()
        def batch(label, stamp):
            rows = [self.proposal(id=f"pp_{label}_{index}", op="add_feature", feature=f"job_{index}", expect_before=None,
                                  reason=f"{label} reason {index}",
                                  after={"name": f"Job {index}", "owner": {"url": ARROW_URL, "name": "Arrow", "folders": ["Arrow"]}})
                    for index in range(28)]
            return json.dumps(self.proposals(rows) | {"generated_at": stamp}).encode()
        older, newer = batch("older", "2026-11-22T09:00:00Z"), batch("newer", "2026-11-23T09:00:00Z")
        # The newer file sorts first by name, so order must come from generated_at.
        (inbox / "feature-plan-proposals-a.json").write_bytes(newer)
        (inbox / "feature-plan-proposals-b.json").write_bytes(older)
        self.assertEqual(scan_inbox(inbox, set())["count"], 2)

        first = review_inbox(self.plan, inbox, set(), self.plan.snapshot()["revision"])
        self.assertEqual(first["errors"], [])
        self.assertEqual(first["seen"], set())  # Loaded, not yet accepted or dismissed.
        draft = first["snapshot"]["draft"]
        self.assertEqual(draft["inbox_sha256"], sha256(older).hexdigest())
        self.assertEqual(len(draft["suggestions"]), 28)
        self.assertEqual({row["reason"] for row in draft["suggestions"]}, {f"older reason {index}" for index in range(28)})
        self.assertIn("1 more Waypoint proposals file", first["message"])
        self.assertEqual(scan_inbox(inbox, first["seen"])["count"], 2)

        # Review again while that draft is open: the same draft comes back, nothing is thrown away.
        second = review_inbox(self.plan, inbox, first["seen"], first["snapshot"]["revision"])
        self.assertEqual(second["errors"], [])
        self.assertEqual(second["seen"], set())
        self.assertEqual(second["snapshot"]["draft"]["id"], draft["id"])
        self.assertEqual(second["snapshot"]["draft"]["suggestions"], draft["suggestions"])
        self.assertIn("still open", second["message"])
        self.assertIn("1 more Waypoint proposals file", second["message"])

        # Accepting part of it keeps it open; the rest are still there on the next Review.
        accepted = self.plan.accept({"revision": second["snapshot"]["revision"], "draft_id": draft["id"],
                                     "ids": [draft["suggestions"][0]["id"]]})
        third = review_inbox(self.plan, inbox, set(), accepted["revision"])
        self.assertEqual(third["snapshot"]["draft"]["id"], draft["id"])
        self.assertEqual(len(third["snapshot"]["draft"]["suggestions"]), 27)

        # Dismissing the file in the banner sets the draft aside, so the next file can load.
        dismissed = {sha256(older).hexdigest()}
        fourth = review_inbox(self.plan, inbox, dismissed, third["snapshot"]["revision"])
        self.assertEqual(fourth["seen"], dismissed)
        draft = fourth["snapshot"]["draft"]
        self.assertEqual(draft["inbox_sha256"], sha256(newer).hexdigest())
        # job_0 was accepted from the older file, so it is protected now and skipped here.
        self.assertEqual({row["reason"] for row in draft["suggestions"]}, {f"newer reason {index}" for index in range(1, 28)})
        self.assertEqual([row["feature"] for row in draft["skipped"]], ["job_0"])
        self.assertNotIn("more Waypoint", fourth["message"])

    def test_rejected_and_empty_files_are_marked_seen_with_their_reason_reported_once(self):
        self.save(protected=False)
        inbox = self.root / "inbox"
        inbox.mkdir()
        empty = json.dumps(self.proposals([])).encode()
        listed = json.dumps(self.suggestions([])).encode()
        bad = json.dumps(self.proposals([self.proposal(op="nope")])).encode()
        good = json.dumps(self.proposals([self.proposal()]) | {"generated_at": "2026-11-24T09:00:00Z"}).encode()
        for name, payload in (("feature-plan-proposals-empty.json", empty), ("waypoint-suggestions-empty.json", listed),
                              ("feature-plan-proposals-bad.json", bad), ("feature-plan-proposals-good.json", good)):
            (inbox / name).write_bytes(payload)
        before = self.plan.snapshot()
        first = review_inbox(self.plan, inbox, set(), before["revision"])
        notes = {row["name"]: row["error"] for row in first["errors"]}
        self.assertEqual(set(notes), {"feature-plan-proposals-empty.json", "waypoint-suggestions-empty.json", "feature-plan-proposals-bad.json"})
        self.assertIn("empty", notes["feature-plan-proposals-empty.json"])
        self.assertIn("empty", notes["waypoint-suggestions-empty.json"])
        self.assertIn("unknown operation", notes["feature-plan-proposals-bad.json"])
        # The empty proposals file is older but does not hold up the good one, and is never read as suggestions.
        self.assertEqual([row["id"] for row in first["snapshot"]["draft"]["suggestions"]], ["pp_31c0"])
        self.assertEqual(first["snapshot"]["suggested_addons"], [])
        self.assertEqual(first["seen"], {sha256(payload).hexdigest() for payload in (empty, listed, bad)})
        self.assertNotIn("more Waypoint", first["message"])
        # Reported once: the next Review does not repeat them.
        second = review_inbox(self.plan, inbox, first["seen"], first["snapshot"]["revision"])
        self.assertEqual(second["errors"], [])

    def test_review_does_not_replace_an_open_draft_from_elsewhere(self):
        self.save(protected=False)
        imported = self.import_rows([self.proposal()])
        inbox = self.root / "inbox"
        inbox.mkdir()
        (inbox / "feature-plan-proposals.json").write_text(json.dumps(self.proposals([self.proposal(
            id="pp_inbox", op="add_feature", feature="bags", expect_before=None,
            after={"name": "Bags", "owner": {"url": ARROW_URL, "name": "Arrow"}})])), encoding="utf-8")
        outcome = review_inbox(self.plan, inbox, set(), imported["revision"])
        self.assertEqual(outcome["snapshot"]["draft"]["id"], imported["draft"]["id"])
        self.assertIn("still open", outcome["message"])
        self.assertEqual(outcome["seen"], set())

    def test_a_stale_open_inbox_draft_is_rebuilt_from_the_same_file(self):
        self.save(protected=False)
        inbox = self.root / "inbox"
        inbox.mkdir()
        older = json.dumps(self.proposals([self.proposal()]) | {"generated_at": "2026-11-22T09:00:00Z"}).encode()
        newer = json.dumps(self.proposals([self.proposal(id="pp_new", op="edit_scope", after={"scope": "New"})])).encode()
        (inbox / "feature-plan-proposals-old.json").write_bytes(older)
        (inbox / "feature-plan-proposals-new.json").write_bytes(newer)
        first = review_inbox(self.plan, inbox, set(), self.plan.snapshot()["revision"])
        self.assertEqual(first["snapshot"]["draft"]["inbox_sha256"], sha256(older).hexdigest())
        self.save(feature="", name="Bags", scope="Sort bags", owner=ARROW, protected=True)  # The plan changed elsewhere.
        self.assertTrue(self.plan.snapshot()["draft"]["stale"])
        again = review_inbox(self.plan, inbox, set(), self.plan.snapshot()["revision"])
        draft = again["snapshot"]["draft"]
        self.assertFalse(draft["stale"])
        self.assertEqual(draft["inbox_sha256"], sha256(older).hexdigest())
        self.assertEqual([row["id"] for row in draft["suggestions"]], ["pp_31c0"])
        self.assertEqual(again["seen"], set())

    def add_batch(self, label, count, stamp="2026-11-23T09:00:00Z"):
        rows = [self.proposal(id=f"pp_{label}_{index}", op="add_feature", feature=f"{label}_{index}", expect_before=None,
                              reason=f"{label} reason {index}",
                              after={"name": f"Job {index}", "owner": {"url": ARROW_URL, "name": "Arrow", "folders": ["Arrow"]}})
                for index in range(count)]
        return json.dumps(self.proposals(rows) | {"generated_at": stamp}).encode()

    def test_a_stale_draft_whose_file_was_overwritten_never_blocks_the_inbox(self):
        # Re-check 2, E (verify8): Waypoint rewrites the same file name and the plan is edited.
        self.save(protected=False)
        inbox = self.root / "inbox"
        inbox.mkdir()
        path = inbox / "feature-plan-proposals-1.json"
        first_batch, second_batch = self.add_batch("first", 3), self.add_batch("second", 28)
        path.write_bytes(first_batch)
        first = review_inbox(self.plan, inbox, set(), self.plan.snapshot()["revision"])
        old_draft = first["snapshot"]["draft"]
        self.assertIsNone(first["stale_draft"])
        path.write_bytes(second_batch)
        self.save(scope="Edited by hand")  # The draft is now out of date.
        blocked = review_inbox(self.plan, inbox, set(), self.plan.snapshot()["revision"])
        self.assertEqual(blocked["stale_draft"]["id"], old_draft["id"])
        self.assertIn("out of date", blocked["message"])
        self.assertIn("Discard stale draft", blocked["message"])
        self.assertNotIn("Accept the rows you want", blocked["message"])
        self.assertEqual(blocked["seen"], set())  # The new file is not dismissed or marked seen.
        self.assertEqual(blocked["snapshot"]["draft"]["id"], old_draft["id"])
        self.assertEqual(scan_inbox(inbox, blocked["seen"])["count"], 1)
        with self.assertRaisesRegex(ValueError, "changed"):
            discard_stale_draft(self.plan, inbox, set(), self.plan.snapshot()["revision"], "not-this-draft")
        discarded = discard_stale_draft(self.plan, inbox, blocked["seen"], self.plan.snapshot()["revision"], old_draft["id"])
        self.assertEqual(discarded["seen"], set())
        self.assertIsNone(discarded["stale_draft"])
        draft = discarded["snapshot"]["draft"]
        self.assertEqual(draft["inbox_sha256"], sha256(second_batch).hexdigest())
        self.assertEqual(len(draft["suggestions"]), 28)
        self.assertIn("discarded", discarded["message"])
        self.assertEqual(next(row for row in discarded["snapshot"]["features"] if row["feature"] == "navigation")["notes"], NOTE)

    def test_a_current_draft_whose_file_changed_can_be_discarded_or_accepted(self):
        self.save(protected=False)
        inbox = self.root / "inbox"
        inbox.mkdir()
        path = inbox / "feature-plan-proposals.json"
        path.write_bytes(self.add_batch("first", 2))
        first = review_inbox(self.plan, inbox, set(), self.plan.snapshot()["revision"])
        current = first["snapshot"]["revision"]
        # Not stale and its file is unchanged: Discard is not offered, and refuses.
        again = review_inbox(self.plan, inbox, set(), current)
        self.assertIsNone(again["stale_draft"])
        self.assertIn("still open", again["message"])
        with self.assertRaisesRegex(ValueError, "still current"):
            discard_stale_draft(self.plan, inbox, set(), current, first["snapshot"]["draft"]["id"])
        path.write_bytes(self.add_batch("second", 1))  # Same name, new hash: a new unseen file.
        changed = review_inbox(self.plan, inbox, set(), current)
        self.assertEqual(changed["stale_draft"]["id"], first["snapshot"]["draft"]["id"])
        self.assertIn("changed or is gone", changed["message"])
        self.assertEqual(changed["seen"], set())
        path.unlink()  # Gone entirely: still offered, and nothing new loads after it.
        gone = review_inbox(self.plan, inbox, set(), current)
        self.assertEqual(gone["stale_draft"]["id"], first["snapshot"]["draft"]["id"])
        cleared = discard_stale_draft(self.plan, inbox, set(), current, first["snapshot"]["draft"]["id"])
        self.assertIsNone(cleared["snapshot"]["draft"])
        self.assertEqual(cleared["seen"], set())

    def test_a_stale_manual_import_or_ai_draft_never_blocks_the_inbox(self):
        # Re-check 2, E (verify10): the same rule applies to a draft that did not come from the inbox.
        for source in ("import", "ai"):
            with self.subTest(source=source):
                self.file.unlink(missing_ok=True)
                self.save(protected=False)
                if source == "import":
                    draft_id = self.import_rows([self.proposal()])["draft"]["id"]
                else:
                    # The shape FeaturePlan.draft stores for a Codex draft.
                    value = read_json(self.file)
                    value["draft"] = {"id": "ai" * 16, "based_on": self.plan.snapshot()["revision"], "context": digest(self.plan.addons),
                                      "created_at": "2026-11-23T09:00:00+00:00", "skipped_protected": 0,
                                      "suggestions": [{"id": "s1", "feature": "navigation", "name": "Navigation", "scope": "AI",
                                                       "owner": ROUTE, "supports": [], "notes": "", "reason": "AI.", "before": None}]}
                    write_json(self.file, value)
                    self.assertFalse(self.plan.snapshot()["draft"]["stale"])
                    draft_id = "ai" * 16
                inbox = self.root / f"inbox-{source}"
                inbox.mkdir()
                waiting = self.add_batch("inbox", 2)
                (inbox / "feature-plan-proposals.json").write_bytes(waiting)
                self.save(feature="", name="Bags", scope="Sort bags", owner=ARROW, protected=True)  # Stale now.
                blocked = review_inbox(self.plan, inbox, set(), self.plan.snapshot()["revision"])
                self.assertEqual(blocked["stale_draft"]["id"], draft_id)
                self.assertIn("out of date", blocked["message"])
                self.assertEqual(blocked["seen"], set())
                discarded = discard_stale_draft(self.plan, inbox, set(), self.plan.snapshot()["revision"], draft_id)
                self.assertEqual(discarded["snapshot"]["draft"]["inbox_sha256"], sha256(waiting).hexdigest())
                self.assertEqual(len(discarded["snapshot"]["draft"]["suggestions"]), 2)
                self.assertEqual(discarded["seen"], set())

    def test_a_file_that_fails_to_apply_is_not_marked_seen(self):
        self.save(protected=False)
        inbox = self.root / "inbox"
        inbox.mkdir()
        good = json.dumps(self.suggestions([{"id": "sg_ok", "addon": {"url": MISSING_URL, "name": "Missing", "folders": []},
                                              "reason": "Fine.", "recommendation": "add"}])).encode()
        (inbox / "waypoint-suggestions.json").write_bytes(good)
        (inbox / "feature-plan-proposals.json").write_text(json.dumps(self.proposals([self.proposal()])), encoding="utf-8")
        with patch("feature_exchange.build_proposal_draft", side_effect=TypeError("boom")):
            outcome = review_inbox(self.plan, inbox, set(), self.plan.snapshot()["revision"])
        self.assertEqual(outcome["seen"], {sha256(good).hexdigest()})
        self.assertEqual([row["name"] for row in outcome["errors"]], ["feature-plan-proposals.json"])
        self.assertEqual(scan_inbox(inbox, outcome["seen"])["count"], 1)
        with self.assertRaisesRegex(ValueError, "another window"):
            review_inbox(self.plan, inbox, set(), "stale")

    def test_review_hashes_and_imports_the_same_single_read(self):
        import feature_exchange
        self.save(protected=False)
        inbox = self.root / "inbox"
        inbox.mkdir()
        path = inbox / "feature-plan-proposals.json"
        original = json.dumps(self.proposals([self.proposal(id="pp_first")])).encode()
        path.write_bytes(original)
        real = feature_exchange.read_capped
        def swap(target):
            payload = real(target)
            target.write_bytes(json.dumps(self.proposals([self.proposal(id="pp_later")])).encode())
            return payload
        with patch("feature_exchange.read_capped", side_effect=swap) as reader:
            outcome = review_inbox(self.plan, inbox, set(), self.plan.snapshot()["revision"])
        self.assertEqual(reader.call_count, 1)
        self.assertEqual([row["id"] for row in outcome["snapshot"]["draft"]["suggestions"]], ["pp_first"])
        self.assertEqual(outcome["snapshot"]["draft"]["inbox_sha256"], sha256(original).hexdigest())
        accepted = {outcome["snapshot"]["draft"]["inbox_sha256"]}  # What Accept marks seen.
        self.assertEqual(scan_inbox(inbox, accepted)["count"], 1)  # The changed file is still new.

    def test_a_file_removed_mid_scan_is_reported_and_the_rest_load(self):
        import feature_exchange
        inbox = self.root / "inbox"
        inbox.mkdir()
        (inbox / "feature-plan-proposals-a.json").write_text(json.dumps(self.proposals([self.proposal()])), encoding="utf-8")
        gone = inbox / "feature-plan-proposals-b.json"
        gone.write_text(json.dumps(self.proposals([self.proposal()])), encoding="utf-8")
        real = feature_exchange.read_capped
        def vanish(target):
            if target.name == gone.name:
                target.unlink()
            return real(target)
        with patch("feature_exchange.read_capped", side_effect=vanish):
            scanned = scan_inbox(inbox, set())
        by_name = {item["name"]: item for item in scanned["files"]}
        self.assertNotIn("error", by_name["feature-plan-proposals-a.json"])
        self.assertIn("could not be read", by_name[gone.name]["error"])

    def test_oversized_inbox_files_are_hashed_by_content(self):
        inbox = self.root / "inbox"
        inbox.mkdir()
        path = inbox / "waypoint-suggestions.json"
        path.write_bytes(b"a" * (MAX_BYTES + 10))
        first = scan_inbox(inbox, set())["files"][0]
        self.assertIn("256 KB", first["error"])
        self.assertEqual(first["sha256"], sha256(b"a" * (MAX_BYTES + 1)).hexdigest())
        path.write_bytes(b"b" * (MAX_BYTES + 10))  # Same name and size, different bytes.
        second = scan_inbox(inbox, {first["sha256"]})
        self.assertEqual(second["count"], 1)
        self.assertNotEqual(second["files"][0]["sha256"], first["sha256"])

    def test_inbox_under_a_linked_folder_is_not_read(self):
        real = self.root / "elsewhere" / "Waypoint"
        real.mkdir(parents=True)
        (real / "feature-plan-proposals.json").write_text(json.dumps(self.proposals([self.proposal()])), encoding="utf-8")
        profile = self.root / "profile"
        profile.mkdir()
        try:
            (profile / "Downloads").symlink_to(self.root / "elsewhere", target_is_directory=True)
        except OSError:
            self.skipTest("This system cannot create a folder link.")
        scanned = scan_inbox(profile.joinpath(*INBOX_PARTS), set())
        self.assertEqual(scanned["count"], 0)
        self.assertEqual(scanned["files"], [])

    # Waypoint outbox seed files, read exactly as Waypoint wrote them.

    def outbox(self, name):
        return (OUTBOX / name).read_text(encoding="utf-8")

    def empty_plan(self):
        return FeaturePlan(self.root / "empty.features.json")

    def test_outbox_seed_files_match_the_contract_schemas(self):
        batch = json.loads(self.outbox("feature-plan-proposals.json"))
        suggestions = json.loads(self.outbox("waypoint-suggestions.json"))
        assert_schema(batch, self.schemas["feature-plan-proposals.schema.json"])
        assert_schema(suggestions, self.schemas["waypoint-suggestions.schema.json"])

    def test_outbox_seed_files_parse_and_import_into_an_empty_plan(self):
        parsed = load_document(self.outbox("feature-plan-proposals.json"))
        self.assertEqual(len(parsed["proposals"]), 28)
        listed = load_document(self.outbox("waypoint-suggestions.json"))
        self.assertEqual(len(listed["suggestions"]), len(json.loads(self.outbox("waypoint-suggestions.json"))["suggestions"]))
        plan = self.empty_plan()
        result = plan.import_exchange(self.outbox("feature-plan-proposals.json"), plan.snapshot()["revision"])
        self.assertEqual(result["draft"]["conflicts"], [])
        self.assertEqual(result["draft"]["skipped"], [])
        self.assertGreater(len(result["suggested_addons"]), 0)
        result = plan.import_exchange(self.outbox("waypoint-suggestions.json"), result["revision"])
        self.assertIn("Nothing was installed", result["message"])
        self.assertEqual(result["features"], [])
        inbox = self.root / "inbox"
        inbox.mkdir()
        for name in ("feature-plan-proposals.json", "waypoint-suggestions.json"):
            (inbox / name).write_bytes((OUTBOX / name).read_bytes())
        self.assertEqual(scan_inbox(inbox, set())["count"], 2)
        fresh = FeaturePlan(self.root / "fresh.features.json")
        outcome = review_inbox(fresh, inbox, set(), fresh.snapshot()["revision"])
        self.assertEqual(outcome["errors"], [])
        self.assertEqual(outcome["snapshot"]["draft"]["conflicts"], [])
        self.assertEqual(len(outcome["seen"]), 2)

    def seed_collection(self, batch):
        """Every addon the seed proposals name, installed, the way Kitguide's library would list it."""
        addons = {}
        for row in batch["proposals"]:
            after = row.get("after") or {}
            refs = ([after["owner"]] if after.get("owner") else []) + [item["addon"] for item in after.get("supports") or []]
            for ref in refs:
                key = ref.get("url") or "external:" + "|".join(sorted(ref["folders"]))
                if key in addons:
                    continue
                if ref.get("url"):
                    addons[key] = {"id": f"{len(addons):032x}", "name": ref["name"], "version": "1", "url": ref["url"], "folders": list(ref["folders"])}
                else:
                    addons[key] = {"id": "external:" + ref["folders"][0], "name": ref["name"], "version": "1",
                                   "folders": list(ref["folders"]), "external": True}
        return list(addons.values())

    def test_seed_batch_against_a_full_collection_is_all_reviewable_and_accepts_protected(self):
        batch = json.loads(self.outbox("feature-plan-proposals.json"))
        addons = self.seed_collection(batch)
        self.assertEqual(len(addons), 22)
        plan = FeaturePlan(self.root / "full.features.json", addons=addons)
        result = plan.import_exchange(self.outbox("feature-plan-proposals.json"), plan.snapshot()["revision"])
        draft = result["draft"]
        self.assertEqual(len(draft["suggestions"]), 28)
        self.assertEqual(draft["conflicts"], [])
        self.assertEqual(draft["skipped"], [])
        self.assertEqual(result["suggested_addons"], [])
        accepted = plan.accept({"revision": result["revision"], "draft_id": draft["id"], "ids": [row["id"] for row in draft["suggestions"]]})
        self.assertEqual(len(accepted["features"]), 28)
        self.assertEqual({row["feature"] for row in accepted["features"]}, {row["feature"] for row in batch["proposals"]})
        for row in accepted["features"]:
            with self.subTest(feature=row["feature"]):
                self.assertTrue(row["protected"])
                self.assertEqual(row["origin"], "accepted Waypoint draft")
                self.assertEqual(row["notes"], "")
        self.assertIsNone(accepted["draft"])
        exported = export_batches(plan)
        for document in exported:
            assert_schema(document, self.schemas["feature-owner-map.schema.json"])

    def evidence_proposal(self, item):
        return self.proposals([self.proposal(evidence=[item])])

    def test_page_and_community_evidence_needs_a_url(self):
        for kind in ("page", "community"):
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, "needs a publisher link"):
                load_document(self.evidence_proposal({"kind": kind, "date": "2026-11-21"}))
            with self.subTest(kind=kind, schema=True), self.assertRaises(AssertionError):
                assert_schema(self.evidence_proposal({"kind": kind}), self.schemas["feature-plan-proposals.schema.json"])

    def test_files_and_savedvariables_evidence_does_not_need_a_url(self):
        for kind in ("files", "savedvariables"):
            with self.subTest(kind=kind):
                document = self.evidence_proposal({"kind": kind, "quote": "Polestar.toc"})
                assert_schema(document, self.schemas["feature-plan-proposals.schema.json"])
                parsed = load_document(document)
                self.assertEqual(parsed["proposals"][0]["evidence"], [{"kind": kind, "quote": "Polestar.toc"}])

    def test_evidence_schema_requires_url_only_for_link_kinds(self):
        schema = self.schemas["feature-plan-proposals.schema.json"]
        for kind, needs_url in (("page", True), ("community", True), ("files", False), ("savedvariables", False)):
            with self.subTest(kind=kind):
                without = self.evidence_proposal({"kind": kind, "quote": "Polestar.toc"})
                with_url = self.evidence_proposal({"kind": kind, "url": ARROW_URL})
                assert_schema(with_url, schema)
                load_document(with_url)
                if needs_url:
                    self.assertRaises(AssertionError, assert_schema, without, schema)
                    self.assertRaises(ValueError, load_document, without)
                else:
                    assert_schema(without, schema)
                    load_document(without)

    def test_hidden_flag_survives_parse_and_accept_and_reimport_is_skipped(self):
        batch = json.loads(self.outbox("feature-plan-proposals.json"))
        chronicle = next(row for row in batch["proposals"] if row["feature"] == "chronicle")
        chronicle["after"]["hidden"] = True
        parsed = load_document(batch)
        after = next(row for row in parsed["proposals"] if row["feature"] == "chronicle")["after"]
        self.assertIs(after["hidden"], True)
        self.assertIs(after["protected"], True)
        result = self.plan.import_exchange(batch, self.plan.snapshot()["revision"])
        suggestion = next(row for row in result["draft"]["suggestions"] if row["feature"] == "chronicle")
        self.assertTrue(suggestion["hidden"])
        accepted = self.plan.accept({"revision": result["revision"], "draft_id": result["draft"]["id"], "ids": [suggestion["id"]]})
        saved = next(row for row in accepted["features"] if row["feature"] == "chronicle")
        self.assertTrue(saved["hidden"])
        self.assertTrue(saved["protected"])
        again = self.plan.import_exchange(self.outbox("feature-plan-proposals.json"), accepted["revision"])
        skipped = next(row for row in again["draft"]["skipped"] if row["feature"] == "chronicle")
        self.assertIn("Protected", skipped["reason"])
        self.assertFalse(any(row["feature"] == "chronicle" for row in again["draft"]["suggestions"]))
        self.assertEqual(next(row for row in again["features"] if row["feature"] == "chronicle"), saved)

    def test_null_protected_and_hidden_are_treated_as_absent(self):
        for flag in ("protected", "hidden"):
            with self.subTest(flag=flag):
                row = self.proposal(after={"owner": {"url": ARROW_URL, "name": "Arrow"}, flag: None})
                document = self.proposals([row])
                # Waypoint's schema has no null here. Kitguide still reads it as "left out".
                self.assertRaises(AssertionError, assert_schema, document, self.schemas["feature-plan-proposals.schema.json"])
                parsed = load_document(document)
                self.assertNotIn(flag, parsed["proposals"][0]["after"])
        self.save(protected=False)
        result = self.import_rows([self.proposal(after={"owner": {"url": ARROW_URL}, "protected": None, "hidden": None})])
        suggestion = result["draft"]["suggestions"][0]
        self.assertNotIn("hidden", suggestion)
        accepted = self.plan.accept({"revision": result["revision"], "draft_id": result["draft"]["id"], "ids": [suggestion["id"]]})
        saved = next(row for row in accepted["features"] if row["feature"] == "navigation")
        self.assertFalse(saved["hidden"])
        self.assertTrue(saved["protected"])

    def test_null_expect_before_flags_are_treated_as_absent(self):
        expect = self.proposal()["expect_before"]
        for flag in ("protected", "hidden"):
            with self.subTest(flag=flag):
                parsed = load_document(self.proposals([self.proposal(expect_before=expect | {flag: None})]))
                self.assertNotIn(flag, parsed["proposals"][0]["expect_before"])
                with self.assertRaisesRegex(ValueError, "true or false"):
                    load_document(self.proposals([self.proposal(expect_before=expect | {flag: "no"})]))
        self.save(protected=False)
        result = self.import_rows([self.proposal(expect_before=expect | {"protected": None, "hidden": None})])
        self.assertEqual(result["draft"]["conflicts"], [])
        self.assertEqual(len(result["draft"]["suggestions"]), 1)

    def test_waypoint_cannot_unprotect_a_feature(self):
        parsed = load_document(self.proposals([self.proposal(after={"owner": {"url": ARROW_URL}, "protected": False})]))
        self.assertNotIn("protected", parsed["proposals"][0]["after"])
        self.save(protected=False)
        result = self.import_rows([
            self.proposal(after={"owner": {"url": ARROW_URL}, "protected": False}),
            self.proposal(id="pp_open", op="add_feature", feature="bags", expect_before=None,
                          after={"name": "Bags", "scope": "Sort the bags", "owner": {"url": ARROW_URL}, "protected": False}),
        ])
        self.assertEqual(len(result["draft"]["suggestions"]), 2)
        for suggestion in result["draft"]["suggestions"]:
            self.assertNotEqual(suggestion.get("protected"), False)
        accepted = self.plan.accept({"revision": result["revision"], "draft_id": result["draft"]["id"],
                                     "ids": [row["id"] for row in result["draft"]["suggestions"]]})
        for feature in ("navigation", "bags"):
            self.assertTrue(next(row for row in accepted["features"] if row["feature"] == feature)["protected"])

    def test_a_stored_waypoint_draft_cannot_unprotect_on_accept(self):
        self.save(protected=False)
        result = self.import_rows([self.proposal()])
        stored = read_json(self.file)
        stored["draft"]["suggestions"][0]["protected"] = False
        write_json(self.file, stored)
        accepted = self.plan.accept({"revision": result["revision"], "draft_id": result["draft"]["id"], "ids": ["pp_31c0"]})
        self.assertTrue(next(row for row in accepted["features"] if row["feature"] == "navigation")["protected"])

    def test_waypoint_protected_true_is_still_honored(self):
        result = self.import_rows([self.proposal(id="pp_lock", op="add_feature", feature="bags", expect_before=None,
                                                 after={"name": "Bags", "owner": {"url": ARROW_URL}, "protected": True})])
        self.assertIs(result["draft"]["suggestions"][0]["protected"], True)

    def test_a_proposal_that_only_adds_protection_is_reviewable(self):
        self.save(protected=False)
        same_owner = {"owner": {"url": ROUTE_URL, "name": "Route", "folders": ["Route"]}}
        result = self.import_rows([
            self.proposal(id="pp_lock", after=same_owner | {"protected": True}),
        ])
        self.assertEqual(result["draft"]["conflicts"], [])
        suggestion, = result["draft"]["suggestions"]
        self.assertIs(suggestion["protected"], True)
        accepted = self.plan.accept({"revision": result["revision"], "draft_id": result["draft"]["id"], "ids": ["pp_lock"]})
        saved = next(row for row in accepted["features"] if row["feature"] == "navigation")
        self.assertTrue(saved["protected"])
        self.assertEqual(saved["owner"], ROUTE)
        self.assertEqual(saved["notes"], NOTE)
        self.save(protected=False)
        unchanged = self.import_rows([self.proposal(id="pp_same", after=same_owner)])
        self.assertEqual(unchanged["draft"]["suggestions"], [])
        self.assertIn("does not change", unchanged["draft"]["conflicts"][0]["conflict"])
        unprotect = self.import_rows([self.proposal(id="pp_unlock", after=same_owner | {"protected": False})])
        self.assertEqual(unprotect["draft"]["suggestions"], [])
        self.assertIn("does not change", unprotect["draft"]["conflicts"][0]["conflict"])

    def test_suggestions_rows_with_protected_false_store_no_flag(self):
        document = self.suggestions([{"id": "sg_open", "addon": {"url": MISSING_URL, "name": "Missing"},
                                      "reason": "Worth a look.", "recommendation": "consider", "protected": False}])
        result = self.plan.import_exchange(document, self.plan.snapshot()["revision"])
        self.assertNotIn("protected", result["suggested_addons"][0])
        self.assertTrue(result["features"][0]["protected"])

    def collision_files(self):
        listed = self.suggestions([{
            "id": "sg_shared", "addon": {"url": MISSING_URL, "name": "Missing", "folders": ["Missing"]},
            "reason": "S reason", "recommendation": "consider", "version_seen": "1.2",
            "sources": [{"url": MISSING_URL, "date": "2026-11-21"}],
            "overlap": {"rating": "low", "with": [{"url": ROUTE_URL, "detail": "Route is close."}]},
        }])
        proposed = self.proposals([self.proposal(
            id="pp_shared", reason="P reason", evidence=[{"kind": "page", "url": ARROW_URL}],
            after={"owner": {"url": MISSING_URL + "/", "name": "Missing addon", "folders": ["Missing"]}})])
        return listed, proposed

    def import_in_order(self, name, documents):
        self.save(protected=False)
        plan = FeaturePlan(self.root / f"{name}.features.json", [{"feature": "navigation", "name": "Navigation", "owner": ROUTE, "scope": "Route"}], self.addons)
        stored = read_json(self.file)
        write_json(plan.path, stored)
        for document in documents:
            plan.import_exchange(document, plan.snapshot()["revision"])
        return plan.snapshot()["suggested_addons"]

    def test_suggested_addon_collisions_merge_the_same_in_either_order(self):
        listed, proposed = self.collision_files()
        first = self.import_in_order("sp", [listed, proposed])
        second = self.import_in_order("ps", [proposed, listed])
        self.assertEqual(first, second)
        row, = first
        self.assertEqual(row["url"], MISSING_URL)
        self.assertEqual(row["recommendation"], "consider")
        self.assertEqual(row["version_seen"], "1.2")
        self.assertEqual(row["reason"], "P reason S reason")
        self.assertEqual(row["overlap"]["rating"], "low")
        self.assertEqual(sorted(item["url"] for item in row["evidence"]), sorted([ARROW_URL, MISSING_URL]))
        again = self.import_in_order("sp_again", [listed, proposed, listed, proposed, listed])
        self.assertEqual(again, first)

    def test_external_folder_order_does_not_split_a_suggested_addon(self):
        def support(folders, index):
            return self.proposal(id=f"pp_ext{index}", op="add_support", feature="navigation",
                                 after={"supports": [{"addon": {"external": True, "name": "Pair", "folders": folders}, "role": "Pair it"}]})
        ba, ab = self.proposals([support(["Beta", "Alpha"], 1)]), self.proposals([support(["Alpha", "Beta"], 2)])
        first = self.import_in_order("ba", [ba, ab])
        second = self.import_in_order("ab", [ab, ba])
        self.assertEqual(first, second)
        self.assertEqual(len(first), 1)
        self.assertEqual(first[0]["folders"], ["Alpha", "Beta"])
        both = self.import_in_order("both", [self.proposals([support(["Beta", "Alpha"], 1), support(["Alpha", "Beta"], 2) | {"feature": "navigation_2"}])])
        self.assertEqual(len(both), 1)

    def suggested_keys(self, rows):
        return [(row.get("url") or "").casefold() or "folder:" + "|".join(row["folders"]).casefold() for row in rows]

    def test_suggestions_import_merges_with_proposal_suggested_addons_in_either_order(self):
        names = ("feature-plan-proposals.json", "waypoint-suggestions.json")
        results = {}
        for order in (names, names[::-1]):
            plan = FeaturePlan(self.root / f"{order[0]}.features.json")
            counts = []
            for name in order:
                snapshot = plan.import_exchange(self.outbox(name), plan.snapshot()["revision"])
                counts.append(len(snapshot["suggested_addons"]))
            keys = self.suggested_keys(snapshot["suggested_addons"])
            self.assertEqual(len(keys), len(set(keys)))
            # 22 distinct addons named by the 28 proposals plus 7 from the suggestions file, no overlap.
            self.assertEqual(len(keys), 29)
            self.assertEqual(sorted(counts), [7, 29] if order[0] == names[1] else [22, 29])
            results[order] = sorted(keys)
            again = plan.import_exchange(self.outbox(order[0]), plan.snapshot()["revision"])
            self.assertEqual(sorted(self.suggested_keys(again["suggested_addons"])), sorted(keys))
        self.assertEqual(results[names], results[names[::-1]])
        alone = {}
        for name in names:
            plan = FeaturePlan(self.root / f"alone-{name}.features.json")
            alone[name] = set(self.suggested_keys(plan.import_exchange(self.outbox(name), plan.snapshot()["revision"])["suggested_addons"]))
        self.assertEqual(set(results[names]), alone[names[0]] | alone[names[1]])


class BridgeExchangeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.app = Desktop(self.root / "user")
        self.game = Game(self.root / "Games" / "_forever_", "1.60.1.70938")
        self.game.addons.mkdir(parents=True)
        self.library = self.app.library = Library(self.app.home, self.game)
        finder = patch.object(Game, "find", return_value=self.game)
        closed = patch.object(Game, "require_closed")
        finder.start()
        closed.start()
        self.addCleanup(finder.stop)
        self.addCleanup(closed.stop)
        archive = self.root / "Example.zip"
        with ZipFile(archive, "w") as bundle:
            bundle.writestr("Example/Example.toc", "## Interface: 16001\n## Title: Example\n## Version: 1.0\n")
            bundle.writestr("Example/main.lua", "-- example")
        preview = self.library.inspect(archive, name="Example", source="https://github.com/example/addon", version="1.0")
        self.library.change(preview)
        wayfarer = self.game.addons / "Wayfarer"
        wayfarer.mkdir()
        (wayfarer / "Wayfarer.toc").write_text("## Interface: 16001\n## Title: Wayfarer\n## Version: 1\n", encoding="utf-8")
        self.library_bytes = self.library.file.read_bytes()
        self.game_files = {path.relative_to(self.game.addons).as_posix(): path.read_bytes() for path in self.game.addons.rglob("*") if path.is_file()}

    def test_bridge_export_and_import_do_not_touch_the_game(self):
        self.assertIsNone(self.app.job)
        key, = self.library.read()["packages"]
        snapshot = self.app.request("feature_snapshot", {})
        saved = self.app.request("feature_save", {"revision": snapshot["revision"], "action": "save", "feature": "",
                                                   "name": "Maps", "scope": "Draw the world map", "owner": "external:Wayfarer",
                                                   "supports": [{"addon": key, "role": "Share map pins"}], "notes": NOTE, "protected": False})
        document = self.app.request("feature_export", {})["document"]
        self.assertEqual(document["format"], "feature-owner-map")
        self.assertNotIn(NOTE, json.dumps(document))
        self.assertNotIn(key, json.dumps({name: value for name, value in document.items() if name not in ("plan_revision", "collection_digest")}))
        feature = document["features"][0]
        self.assertEqual(feature["owner"]["external"], True)
        self.assertEqual(feature["owner"]["folders"], ["Wayfarer"])
        self.assertEqual(feature["supports"][0]["addon"]["url"], "https://github.com/example/addon")
        self.assertEqual(feature["supports"][0]["addon"]["folders"], ["Example"])
        self.assertFalse(feature["protected"])
        proposal = {"format": "feature-plan-proposals", "schema_version": 1, "generated_by": "waypoint",
                    "generated_at": "2026-11-23T15:04:00Z", "based_on_plan_revision": document["plan_revision"],
                    "proposals": [
                        {"id": "pp_new", "op": "add_feature", "feature": "bags",
                         "after": {"name": "Bags", "scope": "Sort the bags", "owner": {"url": "https://github.com/example/addon", "name": "Example"}},
                         "reason": "Example can own bags."},
                        {"id": "pp_missing", "op": "set_owner", "feature": feature["feature"],
                         "expect_before": {"owner": {"external": True, "folders": ["Wayfarer"]}, "scope": "Draw the world map"},
                         "after": {"owner": {"url": "https://github.com/example/missing", "name": "Missing"}},
                         "reason": "A publisher copy might replace the local folder."},
                    ]}
        imported = self.app.request("feature_import", {"document": proposal, "revision": saved["revision"]})
        self.assertEqual(len(imported["draft"]["suggestions"]), 1)
        self.assertEqual(imported["draft"]["suggestions"][0]["feature"], "bags")
        self.assertEqual(imported["suggested_addons"][0]["url"], "https://github.com/example/missing")
        self.assertEqual(imported["features"][0]["notes"], NOTE)
        self.assertIn("Nothing was installed", imported["message"])
        accepted = self.app.request("feature_accept", {"revision": imported["revision"], "draft_id": imported["draft"]["id"], "ids": ["pp_new"]})
        self.assertEqual(next(row for row in accepted["features"] if row["feature"] == "bags")["origin"], "accepted Waypoint draft")
        self.assertEqual(next(row for row in accepted["features"] if row["owner"] == "external:Wayfarer")["notes"], NOTE)
        self.assertEqual(self.library.file.read_bytes(), self.library_bytes)
        files = {path.relative_to(self.game.addons).as_posix(): path.read_bytes() for path in self.game.addons.rglob("*") if path.is_file()}
        self.assertEqual(files, self.game_files)

    def batch(self, label, stamp, count=1):
        """A proposals file of add_feature rows owned by the installed Example addon."""
        rows = [{"id": f"pp_{label}_{index}", "op": "add_feature", "feature": f"{label}_{index}", "reason": f"{label} job {index}.",
                 "after": {"name": f"{label.title()} {index}", "owner": {"url": "https://github.com/example/addon", "name": "Example"}}}
                for index in range(count)]
        return json.dumps({"format": "feature-plan-proposals", "schema_version": 1, "generated_by": "waypoint",
                           "generated_at": stamp, "based_on_plan_revision": None, "proposals": rows}).encode()

    def test_dismiss_marks_only_the_open_drafts_file(self):
        profile = self.root / "profile"
        inbox = profile.joinpath(*INBOX_PARTS)
        inbox.mkdir(parents=True)
        older = self.batch("bags", "2026-11-22T09:00:00Z")
        (inbox / "feature-plan-proposals-b.json").write_bytes(older)
        with patch.dict("os.environ", {"USERPROFILE": str(profile)}):
            shown = self.app.request("waypoint_inbox", {})
            self.assertEqual(shown["count"], 1)
            self.assertEqual(shown["open_sha256"], "")
            # No draft is open, so Dismiss has nothing to set aside: an unopened file is never marked seen.
            dismissed = self.app.request("waypoint_inbox_dismiss", {"sha256": [item["sha256"] for item in shown["files"]]})
            self.assertEqual(dismissed["count"], 1)
            self.assertEqual(self.app._read_seen(), set())
            reviewed = self.app.request("waypoint_inbox_review", {"revision": self.app.request("feature_snapshot", {})["revision"]})
            self.assertEqual(reviewed["inbox"]["open_sha256"], sha256(older).hexdigest())
            # A file arrives after the banner was drawn, and the client sends every hash it has.
            (inbox / "waypoint-suggestions.json").write_bytes((OUTBOX / "waypoint-suggestions.json").read_bytes())
            later = self.app.request("waypoint_inbox", {})
            dismissed = self.app.request("waypoint_inbox_dismiss", {"sha256": [item["sha256"] for item in later["files"]]})
            self.assertEqual(self.app._read_seen(), {sha256(older).hexdigest()})
            self.assertEqual([item["name"] for item in dismissed["files"]], ["waypoint-suggestions.json"])
            self.assertEqual(dismissed["open_sha256"], "")
            for bad in ({}, {"sha256": "abc"}, {"sha256": ["g" * 64]}, {"sha256": [1]}, {"sha256": ["a" * 64] * 1001}):
                with self.subTest(payload=bad), self.assertRaises(Exception):
                    self.app.request("waypoint_inbox_dismiss", bad)
            self.assertEqual(self.app.request("waypoint_inbox", {})["count"], 1)

    def test_dismiss_after_a_partial_accept_keeps_the_waiting_file(self):
        # Re-check 2, D: Dismiss used to send every hash in the banner, so the waiting file was lost unread.
        profile = self.root / "profile"
        inbox = profile.joinpath(*INBOX_PARTS)
        inbox.mkdir(parents=True)
        older, newer = self.batch("bags", "2026-11-22T09:00:00Z", 2), self.batch("maps", "2026-11-23T09:00:00Z", 28)
        (inbox / "feature-plan-proposals-a.json").write_bytes(newer)
        (inbox / "feature-plan-proposals-b.json").write_bytes(older)
        with patch.dict("os.environ", {"USERPROFILE": str(profile)}):
            first = self.app.request("waypoint_inbox_review", {"revision": self.app.request("feature_snapshot", {})["revision"]})
            accepted = self.app.request("feature_accept", {"revision": first["revision"], "draft_id": first["draft"]["id"], "ids": ["pp_bags_0"]})
            self.assertEqual(len(accepted["draft"]["suggestions"]), 1)
            shown = self.app.request("waypoint_inbox", {})
            self.assertEqual(shown["count"], 2)
            self.assertEqual(shown["open_sha256"], sha256(older).hexdigest())
            dismissed = self.app.request("waypoint_inbox_dismiss", {"sha256": [item["sha256"] for item in shown["files"]]})
            self.assertEqual(dismissed["count"], 1)
            self.assertEqual([item["name"] for item in dismissed["files"]], ["feature-plan-proposals-a.json"])
            self.assertEqual(self.app._read_seen(), {sha256(older).hexdigest()})
            nxt = self.app.request("waypoint_inbox_review", {"revision": accepted["revision"]})
            self.assertEqual(len(nxt["draft"]["suggestions"]), 28)
            self.assertEqual(nxt["draft"]["inbox_sha256"], sha256(newer).hexdigest())

    def test_inbox_actions_that_write_are_tracked_like_feature_import(self):
        from desktop_bridge import READ_ACTIONS
        for action in ("waypoint_inbox_review", "waypoint_inbox_dismiss", "waypoint_inbox_create", "feature_import"):
            self.assertNotIn(action, READ_ACTIONS)
        self.assertIn("waypoint_inbox", READ_ACTIONS)
        profile = self.root / "profile"
        profile.joinpath("Downloads").mkdir(parents=True)
        with patch.dict("os.environ", {"USERPROFILE": str(profile)}):
            for action, payload in (("waypoint_inbox_create", {}), ("waypoint_inbox_dismiss", {"sha256": []}),
                                    ("waypoint_inbox_review", {"revision": self.app.request("feature_snapshot", {})["revision"]})):
                with self.subTest(action=action):
                    self.app.request(action, payload)
                    self.assertEqual(self.app.job["action"], action)
                    self.assertEqual(self.app.job["state"], "complete")
            self.app.request("waypoint_inbox", {})
            self.assertEqual(self.app.job["action"], "waypoint_inbox_review")

    def test_collection_digest_is_the_sha256_of_the_exact_collection_file_bytes(self):
        exported = self.app.request("export_collection", {})
        text = exported["text"]
        # Export collection writes this text verbatim, so these are the bytes of the file Waypoint sees.
        self.assertEqual(json.loads(text), exported["recipe"])
        self.assertEqual(text, json.dumps(exported["recipe"], indent=2, sort_keys=True, ensure_ascii=False))
        document = self.app.request("feature_export", {})["document"]
        self.assertEqual(document["collection_digest"], sha256(text.encode("utf-8")).hexdigest())
        self.assertNotEqual(document["collection_digest"], sha256(json.dumps(exported["recipe"]).encode()).hexdigest())
        # A plan export with no collection to hash says so with null, which the schema allows.
        alone = FeaturePlan(self.root / "alone.features.json").export_map()
        self.assertIsNone(alone["collection_digest"])
        schema = load_schemas()["feature-owner-map.schema.json"]
        assert_schema(document, schema)
        assert_schema(alone, schema)

    def test_inbox_file_is_marked_seen_when_its_draft_is_accepted(self):
        profile = self.root / "profile"
        inbox = profile.joinpath(*INBOX_PARTS)
        inbox.mkdir(parents=True)
        def batch(label, stamp):
            return json.dumps({"format": "feature-plan-proposals", "schema_version": 1, "generated_by": "waypoint",
                               "generated_at": stamp, "based_on_plan_revision": None, "proposals": [
                                   {"id": f"pp_{label}", "op": "add_feature", "feature": label, "reason": f"{label} job.",
                                    "after": {"name": label.title(), "owner": {"url": "https://github.com/example/addon", "name": "Example"}}}]}).encode()
        older, newer = batch("bags", "2026-11-22T09:00:00Z"), batch("maps", "2026-11-23T09:00:00Z")
        (inbox / "feature-plan-proposals-a.json").write_bytes(newer)
        (inbox / "feature-plan-proposals-b.json").write_bytes(older)
        with patch.dict("os.environ", {"USERPROFILE": str(profile)}):
            first = self.app.request("waypoint_inbox_review", {"revision": self.app.request("feature_snapshot", {})["revision"]})
            self.assertEqual([row["id"] for row in first["draft"]["suggestions"]], ["pp_bags"])
            self.assertEqual(self.app._read_seen(), set())
            again = self.app.request("waypoint_inbox_review", {"revision": first["revision"]})
            self.assertEqual(again["draft"]["id"], first["draft"]["id"])
            accepted = self.app.request("feature_accept", {"revision": again["revision"], "draft_id": again["draft"]["id"], "ids": ["pp_bags"]})
            self.assertIsNone(accepted["draft"])
            self.assertEqual(self.app._read_seen(), {sha256(older).hexdigest()})
            self.assertEqual([item["name"] for item in accepted["inbox"]["files"]], ["feature-plan-proposals-a.json"])
            nxt = self.app.request("waypoint_inbox_review", {"revision": accepted["revision"]})
            self.assertEqual([row["id"] for row in nxt["draft"]["suggestions"]], ["pp_maps"])

    def test_review_offers_and_performs_discard_of_a_stale_draft(self):
        profile = self.root / "profile"
        inbox = profile.joinpath(*INBOX_PARTS)
        inbox.mkdir(parents=True)
        path = inbox / "feature-plan-proposals-1.json"
        path.write_bytes(self.batch("bags", "2026-11-22T09:00:00Z", 2))
        renewed = self.batch("maps", "2026-11-23T09:00:00Z", 28)
        with patch.dict("os.environ", {"USERPROFILE": str(profile)}):
            first = self.app.request("waypoint_inbox_review", {"revision": self.app.request("feature_snapshot", {})["revision"]})
            self.assertIsNone(first["stale_draft"])
            path.write_bytes(renewed)  # Waypoint rewrites the same name; the plan is then edited by hand.
            saved = self.app.request("feature_save", {"revision": first["revision"], "action": "save", "feature": "",
                                                       "name": "Maps", "scope": "Draw", "owner": "external:Wayfarer",
                                                       "supports": [], "notes": "", "protected": True})
            blocked = self.app.request("waypoint_inbox_review", {"revision": saved["revision"]})
            self.assertEqual(blocked["stale_draft"]["id"], first["draft"]["id"])
            self.assertEqual(blocked["inbox"]["count"], 1)
            self.assertEqual(self.app._read_seen(), set())
            for bad in (1, ["x"]):
                with self.subTest(discard=bad), self.assertRaises(Exception):
                    self.app.request("waypoint_inbox_review", {"revision": blocked["revision"], "discard_draft": bad})
            done = self.app.request("waypoint_inbox_review", {"revision": blocked["revision"], "discard_draft": first["draft"]["id"]})
            self.assertEqual(done["draft"]["inbox_sha256"], sha256(renewed).hexdigest())
            self.assertEqual(len(done["draft"]["suggestions"]), 28)
            self.assertIsNone(done["stale_draft"])
            self.assertEqual(self.app._read_seen(), set())
            self.assertEqual(done["inbox"]["open_sha256"], sha256(renewed).hexdigest())

    def test_inbox_scan_works_while_another_action_is_running(self):
        profile = self.root / "profile"
        inbox = profile.joinpath(*INBOX_PARTS)
        inbox.mkdir(parents=True)
        (inbox / "feature-plan-proposals.json").write_bytes((OUTBOX / "feature-plan-proposals.json").read_bytes())
        busy = type("Busy", (), {"is_alive": lambda self: True})()
        self.app._worker = busy  # An update check is still running when the window regains focus.
        try:
            with patch.dict("os.environ", {"USERPROFILE": str(profile)}):
                self.assertEqual(self.app.request("waypoint_inbox", {})["count"], 1)
                with self.assertRaisesRegex(Exception, "still running"):
                    self.app.request("waypoint_inbox_review", {"revision": "x"})
        finally:
            self.app._worker = None

    def test_inbox_scan_does_not_create_a_folder_or_touch_the_library(self):
        profile = self.root / "profile"
        profile.mkdir()
        before = self.library.file.read_bytes()
        with patch.dict("os.environ", {"USERPROFILE": str(profile)}):
            status = self.app.request("waypoint_inbox", {})
        self.assertEqual(status["count"], 0)
        self.assertFalse((profile.joinpath(*INBOX_PARTS)).exists())
        self.assertEqual(self.library.file.read_bytes(), before)

    def test_inbox_dismiss_clears_the_banner_and_leaves_the_file_alone(self):
        profile = self.root / "profile"
        inbox = profile.joinpath(*INBOX_PARTS)
        inbox.mkdir(parents=True)
        path = inbox / "feature-plan-proposals.json"
        path.write_bytes(self.batch("bags", "2026-11-22T09:00:00Z"))
        before = path.read_bytes()
        stat = path.stat()
        with patch.dict("os.environ", {"USERPROFILE": str(profile)}):
            self.app.request("waypoint_inbox_review", {"revision": self.app.request("feature_snapshot", {})["revision"]})
            shown = self.app.request("waypoint_inbox", {})
            self.assertEqual(shown["count"], 1)
            dismissed = self.app.request("waypoint_inbox_dismiss", {"sha256": [item["sha256"] for item in shown["files"]]})
            self.assertEqual(dismissed["count"], 0)
            self.assertEqual(dismissed["files"], [])
            self.assertEqual(self.app.request("waypoint_inbox", {})["count"], 0)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(path.stat().st_mtime_ns, stat.st_mtime_ns)
        self.assertEqual([item.name for item in inbox.iterdir()], ["feature-plan-proposals.json"])
        self.assertTrue(self.app._seen_path().is_relative_to(self.app.home))


if __name__ == "__main__":
    unittest.main()
