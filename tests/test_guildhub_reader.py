"""The App's guildhub-share v1 reader matches the hub's validateShare and fails closed.

Oracle: the vendored fixtures/EXPECTED.json (hub answer 1). The rest ports hub unit tests at cf07a4d
(test/unit/validate-{envelope,canary,size,catalog}.test.ts) where they pin behaviour EXPECTED.json does not, plus
App-only checks: JS JSON.parse and number semantics, the shape probe, the kill list, and the reverse family test
against the exchange importer.
"""
import copy
import hashlib
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from guildhub import reader  # noqa: E402
from guildhub.reader import validate_share  # noqa: E402
from feature_exchange import load_document  # noqa: E402

VENDOR = ROOT / "tools" / "guildhub" / "vendor" / "v1"
FIX = VENDOR / "fixtures"
EXPECTED = json.loads((FIX / "EXPECTED.json").read_bytes())["fixtures"]
CATALOG = json.loads((VENDOR / "catalog.json").read_bytes())
VALID_BYTES = (FIX / "valid" / "share.json").read_bytes()
VALID_TEXT = VALID_BYTES.decode("utf-8")
E = "/sections/0/entries"
GUILDHUB_KINDS = ("valid", "invalid", "canary")
HUB_CODES = (
    "too_large", "bad_json", "duplicate_key", "wrong_type", "wrong_family", "unknown_format", "unknown_schema_version",
    "unknown_section_kind", "unknown_section_version", "unknown_field", "missing_field", "unexpected_field", "free_text",
    "pattern_mismatch", "enum_mismatch", "id_not_in_catalog", "out_of_range", "duplicate_entry", "canary",
)


def doc():
    return json.loads(VALID_TEXT)


def run(d):
    return validate_share(json.dumps(d))


def refused(*reasons):
    return {"ok": False, "reasons": [{"code": code, "path": path} for code, path in reasons]}


def digits(n):
    """A synthetic run of n digits (1234567890 repeated), built at test time. Never a real id."""
    return "".join(str((i + 1) % 10) for i in range(n))


def fixture_files(kind):
    return sorted(f"{kind}/{p.name}" for p in (FIX / kind).iterdir() if p.name.endswith(".json"))


def catalog_names():
    envelope = {f["path"] for f in CATALOG["envelope"]}
    section = {f["path"].split(".")[1] for s in CATALOG["sections"] for f in s["fields"] if f["path"].count(".") == 1}
    entry = {f["path"].split(".")[2] for s in CATALOG["sections"] for f in s["fields"] if f["path"].count(".") == 2}
    return envelope, section, entry


class ExpectedFixtureTests(unittest.TestCase):
    def test_expected_lists_exactly_the_61_fixture_files(self):
        files = [rel for kind in (*GUILDHUB_KINDS, "refuse-family") for rel in fixture_files(kind)]
        self.assertEqual(len(files), 61)
        self.assertEqual(sorted(EXPECTED), sorted(files))

    def test_every_fixture_gives_exactly_its_expected_result(self):
        for rel, want in sorted(EXPECTED.items()):
            with self.subTest(fixture=rel):
                got = validate_share((FIX / rel).read_bytes())
                if want["ok"]:
                    self.assertIs(got["ok"], True)
                    self.assertEqual(set(got), {"ok", "doc"})
                else:
                    self.assertEqual(got, want)

    def test_core_confirmation_fixtures_give_their_expected_results(self):
        cases = {"valid/core_observed.json": None, "valid/core_pending.json": None,
                 "invalid/enum_mismatch_core_result.json": ("enum_mismatch", "/sections/0/result"),
                 "invalid/missing_field_core_result.json": ("missing_field", "/sections/0/result"),
                 "invalid/out_of_range_core_revision_max.json": ("out_of_range", "/sections/0/core_revision"),
                 "invalid/out_of_range_core_revision_zero.json": ("out_of_range", "/sections/0/core_revision")}
        for rel, reason in cases.items():
            with self.subTest(fixture=rel):
                got = validate_share((FIX / rel).read_bytes())
                if reason is None:
                    self.assertEqual(EXPECTED[rel], {"ok": True})
                    self.assertIs(got["ok"], True)
                    self.assertIn("core.confirmation", [s["kind"] for s in got["doc"]["sections"]])
                else:
                    self.assertEqual(EXPECTED[rel], refused(reason))
                    self.assertEqual(got, refused(reason))

    def test_addons_inventory_and_core_confirmation_in_one_document_are_accepted(self):
        inventory = doc()["sections"][0]
        core = json.loads((FIX / "valid" / "core_pending.json").read_bytes())["sections"][0]
        for sections in ([inventory, core], [core, inventory]):
            d = doc()
            d["sections"] = copy.deepcopy(sections)
            with self.subTest(order=[s["kind"] for s in sections]):
                got = run(d)
                self.assertIs(got["ok"], True)
                self.assertEqual(got["doc"]["sections"], sections)

    def test_the_valid_document_holds_only_catalog_fields_and_null_with_reason(self):
        got = validate_share(VALID_BYTES)
        self.assertIs(got["ok"], True)
        result = got["doc"]
        self.assertEqual(result, json.loads(VALID_TEXT))
        envelope, section, entry = catalog_names()
        self.assertLessEqual(set(result), envelope)
        for s in result["sections"]:
            self.assertLessEqual(set(s), section)
            for key in ("source", "observed_at", "confidence"):
                self.assertIn(key, s)
            for row in s["entries"]:
                self.assertLessEqual(set(row), entry)
                if row["version"] is None:
                    self.assertIn(row["version_unknown_reason"], ("no_version_line", "not_a_version_token", "unreadable", "not_scanned"))
                if row["forever_compatible"] is None:
                    self.assertIn("unknown_reason", row)
        self.assertIs(type(result["schema_version"]), int)

    def test_reason_paths_hold_only_catalog_names_and_indexes(self):
        import re
        pointer = re.compile(r"^(/([a-z_]{1,40}|[0-9]{1,4}))*$")
        for rel in EXPECTED:
            got = validate_share((FIX / rel).read_bytes())
            for reason in got.get("reasons", []):
                self.assertRegex(reason["path"], pointer, rel)
                self.assertIn(reason["code"], HUB_CODES, rel)

    def test_str_bytes_bytearray_and_memoryview_inputs_agree(self):
        for rel in EXPECTED:
            raw = (FIX / rel).read_bytes()
            with self.subTest(fixture=rel):
                by_bytes = validate_share(raw)
                self.assertEqual(validate_share(bytearray(raw)), by_bytes)
                self.assertEqual(validate_share(memoryview(raw)), by_bytes)
                try:
                    text = raw.decode("utf-8")
                except UnicodeDecodeError:
                    continue
                self.assertEqual(validate_share(text), by_bytes)


class BuiltAtTestTimeCanaryTests(unittest.TestCase):
    """The hub fixtures stop at 16 digits by design; Discord-ID-length runs are built here (hub fixup 3)."""

    def test_long_digit_runs_in_family_and_version_refuse_as_canary_without_echo(self):
        for n in (17, 19, 20, 40):
            for key, value in (("family", f"sample-{digits(n)}"), ("family", digits(n)), ("version", digits(n)),
                               ("version", f"v{digits(n)}.0")):
                with self.subTest(n=n, key=key, value=value):
                    d = doc()
                    d["sections"][0]["entries"][0][key] = value
                    got = run(d)
                    self.assertEqual(got, refused(("canary", f"{E}/0/{key}")))
                    self.assertNotIn(digits(n), json.dumps(got))

    def test_a_long_number_as_an_unknown_key_is_unknown_field_and_canary_at_the_parent(self):
        d = doc()
        key = digits(17)
        d["sections"][0]["entries"][0][key] = True
        got = run(d)
        self.assertEqual(got, refused(("unknown_field", f"{E}/0"), ("canary", f"{E}/0")))
        self.assertNotIn(key, json.dumps(got))

    def test_short_version_tokens_and_a_ten_digit_timestamp_are_accepted(self):
        for value in ("1733130000", "11.0.5", "1.2.3-beta4", "20241202", "v110005", "1.15.5.58238", digits(10)):
            with self.subTest(value=value):
                d = doc()
                d["sections"][0]["entries"][0]["version"] = value
                self.assertIs(run(d)["ok"], True)


class JsonInputTests(unittest.TestCase):
    """Anything JS JSON.parse (or a fatal UTF-8 TextDecoder) rejects is bad_json, decided before the walk."""

    def assertBadJson(self, data):
        self.assertEqual(validate_share(data), refused(("bad_json", "")))

    def test_byte_order_mark_as_bytes_and_as_text(self):
        self.assertBadJson(b"\xef\xbb\xbf" + VALID_BYTES)
        self.assertBadJson("\ufeff" + VALID_TEXT)

    def test_invalid_utf8(self):
        self.assertBadJson(VALID_BYTES[:20] + b"\xc3\x28" + VALID_BYTES[20:])
        self.assertBadJson(VALID_BYTES.replace(b'"10.2.15"', b'"10.2.\xff"'))
        self.assertBadJson(VALID_BYTES.replace(b'"10.2.15"', b'"\xed\xa0\x80"'))  # encoded surrogate
        self.assertBadJson(VALID_BYTES.replace(b'"10.2.15"', b'"\xc0\xaf"'))  # overlong

    def test_nan_infinity_and_minus_infinity(self):
        for token in ("NaN", "Infinity", "-Infinity"):
            with self.subTest(token=token):
                self.assertBadJson(VALID_TEXT.replace('"managed": true', f'"managed": {token}', 1))
                self.assertBadJson(VALID_TEXT.replace('"schema_version": 1', f'"schema_version": {token}', 1))

    def test_other_constructs_js_json_parse_rejects(self):
        cases = {
            "empty": "", "whitespace only": " \n", "truncated": VALID_TEXT[:50], "trailing garbage": VALID_TEXT + "x",
            "single quotes": "{'format':'guildhub-share'}", "trailing comma in object": VALID_TEXT.replace('"verified",', '"verified",,', 1),
            "trailing comma in array": '{"format":"guildhub-share","sections":[1,]}', "comment": "/*x*/" + VALID_TEXT,
            "leading zero": VALID_TEXT.replace('"schema_version": 1', '"schema_version": 01', 1),
            "plus sign": VALID_TEXT.replace('"schema_version": 1', '"schema_version": +1', 1),
            "bare fraction": VALID_TEXT.replace('"schema_version": 1', '"schema_version": .5', 1),
            "dangling point": VALID_TEXT.replace('"schema_version": 1', '"schema_version": 1.', 1),
            "hex": VALID_TEXT.replace('"schema_version": 1', '"schema_version": 0x1', 1),
            "unicode digit": VALID_TEXT.replace('"schema_version": 1', '"schema_version": \u0661', 1),
            "capital True": VALID_TEXT.replace('"managed": true', '"managed": True', 1),
            "raw control character in a string": VALID_TEXT.replace('"10.2.15"', '"10.2\t15"', 1),
            "unknown escape": VALID_TEXT.replace('"10.2.15"', '"10.2\\x15"', 1),
            "short unicode escape": VALID_TEXT.replace('"10.2.15"', '"\\u12"', 1),
            "form feed as whitespace": VALID_TEXT + "\f",
            "no-break space as whitespace": "\u00a0" + VALID_TEXT,
            "unquoted key": '{format:"guildhub-share"}',
            "two documents": VALID_TEXT + VALID_TEXT,
        }
        for name, text in cases.items():
            with self.subTest(case=name):
                self.assertBadJson(text)
                self.assertBadJson(text.encode("utf-8"))

    def test_json_whitespace_around_the_document_is_allowed(self):
        self.assertIs(validate_share(" \t\r\n" + VALID_TEXT + " \t\r\n")["ok"], True)

    def test_deep_nesting_never_raises_and_gives_the_hubs_result(self):
        deep = "[" * 100_000 + "]" * 100_000
        self.assertIs(validate_share(f'{{"format":"guildhub-share","schema_version":1,"x":{deep}}}')["ok"], False)
        self.assertEqual(validate_share(f'{{"format":"guildhub-share","schema_version":1,"x":{deep}}}'),
                         refused(("unknown_field", ""), ("missing_field", "/generated_by"), ("missing_field", "/generated_at"),
                                 ("missing_field", "/sections")))
        self.assertEqual(validate_share(deep), refused(("wrong_type", "")))
        self.assertEqual(validate_share('{"a":' * 40_000 + "1" + "}" * 40_000), refused(("wrong_family", "/format")))
        self.assertEqual(validate_share("[" * 200_000), refused(("bad_json", "")))
        nested_sections = VALID_TEXT.replace('"sections": [', '"sections": [' + "[" * 50_000 + "]" * 50_000 + ",", 1)
        got = validate_share(nested_sections)
        self.assertEqual(got["reasons"][0], {"code": "wrong_type", "path": "/sections/0"})

    def test_duplicate_keys_anywhere_are_refused_last(self):
        self.assertEqual(validate_share(VALID_TEXT.replace('"format": "guildhub-share",', '"format": "addon-checks", "format": "guildhub-share",')),
                         refused(("duplicate_key", "")))
        self.assertEqual(validate_share(VALID_TEXT.replace('"source": "addon_files",', '"source": "addon_files", "source": "addon_files",')),
                         refused(("duplicate_key", "")))
        # The last copy wins, as in JSON.parse; the walk runs on it and its reasons come first.
        self.assertEqual(validate_share(VALID_TEXT.replace('"source": "addon_files",', '"source": "addon_files", "source": "other",')),
                         refused(("enum_mismatch", "/sections/0/source")))
        # Colons and quotes inside strings are not members.
        self.assertIs(validate_share(VALID_TEXT.replace('"generated_by": "addonwell"', '"generated_by" : "addonwell"', 1))["ok"], True)

    def test_a_lone_surrogate_in_a_text_input_is_free_text_not_an_exception(self):
        d = VALID_TEXT.replace('"10.2.15"', '"10.2.\ud800"', 1)
        self.assertEqual(validate_share(d), refused(("free_text", f"{E}/0/version")))
        escaped = VALID_TEXT.replace('"10.2.15"', '"10.2.\\ud800"', 1)
        self.assertEqual(validate_share(escaped), refused(("free_text", f"{E}/0/version")))

    def test_non_text_input_types_are_refused_not_raised(self):
        for value in (None, 1, {"format": "guildhub-share"}, ["x"]):
            with self.subTest(value=value):
                self.assertEqual(validate_share(value), refused(("bad_json", "")))


class NumberAndBooleanTests(unittest.TestCase):
    """JS has one number type and keeps booleans apart from numbers; the port matches it."""

    def test_schema_version_written_as_1_0_1e0_or_rounding_to_1_is_the_number_1(self):
        for token in ("1.0", "1e0", "10e-1", "1.0000000000000001"):
            with self.subTest(token=token):
                got = validate_share(VALID_TEXT.replace('"schema_version": 1', f'"schema_version": {token}', 1))
                self.assertIs(got["ok"], True)
                self.assertEqual(got["doc"]["schema_version"], 1)
                self.assertIs(type(got["doc"]["schema_version"]), int)
        got = validate_share(VALID_TEXT.replace('"section_version": 1', '"section_version": 1.0', 1))
        self.assertIs(got["ok"], True)

    def test_booleans_and_other_numbers_are_not_schema_version_1(self):
        for token in ("true", "false", "0", "2", "-0", "1.5", "1e400", "-1", '"1"', "null", "[1]", "{}"):
            with self.subTest(token=token):
                got = validate_share(VALID_TEXT.replace('"schema_version": 1', f'"schema_version": {token}', 1))
                self.assertEqual(got, refused(("unknown_schema_version", "/schema_version")))

    def test_booleans_are_not_section_version_1(self):
        for token in ("true", "0", "2", '"1"', "null"):
            with self.subTest(token=token):
                got = validate_share(VALID_TEXT.replace('"section_version": 1', f'"section_version": {token}', 1))
                self.assertEqual(got, refused(("unknown_section_version", "/sections/0/section_version")))

    def test_numbers_are_not_booleans(self):
        d = doc()
        d["sections"][0]["entries"][0]["forever_compatible"] = 0
        d["sections"][0]["entries"][1]["managed"] = 1
        self.assertEqual(run(d), refused(("wrong_type", f"{E}/0/forever_compatible"), ("wrong_type", f"{E}/1/managed")))


class FailClosedTests(unittest.TestCase):
    def test_unknown_format_schema_version_section_kind_section_version_and_field_never_yield_ok(self):
        variants = []
        for fmt in ("guildhub-", "guildhub-share-v2", "guildhub-roster", "guildhub-SHARE"):
            variants.append((("unknown_format", "/format"), lambda d, v=fmt: d.__setitem__("format", v)))
        for fmt in (None, 1, "", "guildhub", "Guildhub-share", " guildhub-share", "addon-checks", "waypoint-suggestions",
                    "feature-owner-map", "feature-plan-proposals"):
            variants.append((("wrong_family", "/format"), lambda d, v=fmt: d.__setitem__("format", v)))
        variants.append((("wrong_family", "/format"), lambda d: d.pop("format")))
        for version in (0, 2, "1", 1.5, None, [1], True):
            variants.append((("unknown_schema_version", "/schema_version"), lambda d, v=version: d.__setitem__("schema_version", v)))
        variants.append((("unknown_schema_version", "/schema_version"), lambda d: d.pop("schema_version")))
        for kind in ("items.tracked", "addons.enabled", "__proto__", "constructor", "ADDONS.INVENTORY", "addons inventory"):
            variants.append((("unknown_section_kind", "/sections/0/kind"), lambda d, v=kind: d["sections"][0].__setitem__("kind", v)))
        for version in (0, 2, "1", None, True):
            variants.append((("unknown_section_version", "/sections/0/section_version"),
                             lambda d, v=version: d["sections"][0].__setitem__("section_version", v)))
        variants.append((("unknown_field", ""), lambda d: d.__setitem__("notes", "x")))
        variants.append((("unknown_field", "/sections/0"), lambda d: d["sections"][0].__setitem__("raw_saved_variables", {})))
        variants.append((("unknown_field", f"{E}/1"), lambda d: d["sections"][0]["entries"][1].__setitem__("title", "Sample Raid Timers")))
        for reason, mutate in variants:
            d = doc()
            mutate(d)
            with self.subTest(reason=reason, doc=json.dumps(d)[:60]):
                got = run(d)
                self.assertIs(got["ok"], False)
                self.assertNotIn("doc", got)
                self.assertEqual(got, refused(reason))

    def test_unknown_keys_are_reported_at_the_parent_without_the_key(self):
        d = doc()
        d["notes"] = "x"
        d["sections"][0]["raw_saved_variables"] = {}
        d["sections"][0]["entries"][1]["title"] = "Sample Raid Timers"
        got = run(d)
        self.assertEqual(got, refused(("unknown_field", ""), ("unknown_field", "/sections/0"), ("unknown_field", f"{E}/1")))
        for text in ("notes", "raw_saved", "title", "Sample Raid"):
            self.assertNotIn(text, json.dumps(got))

    def test_a_proto_key_is_an_unknown_field(self):
        text = VALID_TEXT.replace('"managed": true,', '"managed": true, "__proto__": {"polluted": true},', 1)
        self.assertEqual(validate_share(text), refused(("unknown_field", f"{E}/0")))

    def test_reasons_never_echo_document_values(self):
        values = ["Player-4372-0A1B2C3D", "sample@example.com", "C:\\Games", "WTF\\Account\\SAMPLE", "Sample#1234",
                  "Creature-0-3061-0-11486-155831-00001A2B3C", digits(19)]
        for value in values:
            for target in ("family", "version", "unknown key"):
                d = doc()
                if target == "unknown key":
                    d["sections"][0]["entries"][0][value] = True
                else:
                    d["sections"][0]["entries"][0][target] = value
                got = run(d)
                with self.subTest(value=value, target=target):
                    self.assertIs(got["ok"], False)
                    self.assertIn("canary", [r["code"] for r in got["reasons"]])
                    serialized = json.dumps(got, ensure_ascii=False)
                    self.assertNotIn(value, serialized)
                    self.assertNotIn(json.dumps(value)[1:-1], json.dumps(got))
        # Free text and a bad enum value are not echoed either.
        d = doc()
        d["generated_by"] = "a secret value"
        d["sections"][0]["confidence"] = "zzzsecretzzz"
        got = run(d)
        self.assertNotIn("secret", json.dumps(got))

    def test_generated_by_is_the_catalog_enum_not_a_hard_coded_check(self):
        envelope = {f["path"]: f for f in CATALOG["envelope"]}
        self.assertEqual(envelope["generated_by"]["enum"], ["addonwell", "kitguide"])
        for value in envelope["generated_by"]["enum"]:
            d = doc()
            d["generated_by"] = value
            self.assertIs(run(d)["ok"], True, value)
        d = doc()
        d["generated_by"] = "waypoint"
        self.assertEqual(run(d), refused(("enum_mismatch", "/generated_by")))
        source = (ROOT / "tools" / "guildhub" / "reader.py").read_text(encoding="utf-8")
        self.assertNotIn('"addonwell"', source)
        self.assertNotIn('"kitguide"', source)


class ShapeProbeAndKillSwitchTests(unittest.TestCase):
    UNAVAILABLE = {"ok": False, "reasons": [{"code": "reader_unavailable", "path": ""}]}
    DISABLED = {"ok": False, "reasons": [{"code": "reader_disabled", "path": ""}]}

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def copy_catalog(self, data=None):
        path = self.dir / "catalog.json"
        path.write_bytes((VENDOR / "catalog.json").read_bytes() if data is None else data)
        return path

    def test_constants(self):
        self.assertEqual(reader.READER_ID, "guildhub-share/1")
        self.assertEqual(reader.KILLED_READERS, frozenset())
        self.assertIsInstance(reader.KILLED_READERS, frozenset)
        self.assertEqual(reader.APP_REASON_CODES, ("reader_unavailable", "reader_disabled"))
        self.assertEqual(reader.REASON_CODES, HUB_CODES)
        self.assertFalse(set(reader.APP_REASON_CODES) & set(HUB_CODES))
        self.assertEqual(reader._V1_SECTIONS, {"addons.inventory": 1, "core.confirmation": 1})
        self.assertEqual(reader._V1_AUDIENCES, frozenset({"hub", "guild", "self"}))
        self.assertIsInstance(reader._V1_AUDIENCES, frozenset)

    def test_an_untouched_copy_of_the_catalog_reads_the_valid_fixture(self):
        self.assertIs(reader._load_reader(self.copy_catalog()).validate(VALID_BYTES)["ok"], True)

    def test_a_missing_catalog_makes_every_call_reader_unavailable(self):
        loaded = reader._load_reader(self.dir / "catalog.json")
        for rel in ("valid/share.json", "invalid/bad_json.json", "refuse-family/addon-checks.json"):
            self.assertEqual(loaded.validate((FIX / rel).read_bytes()), self.UNAVAILABLE, rel)

    def test_a_tampered_catalog_fails_the_pinned_hash(self):
        original = (VENDOR / "catalog.json").read_bytes()
        for tampered in (original + b"\n", original.replace(b'"max_bytes": 262144', b'"max_bytes": 262145'),
                         original.replace(b'"enum": ["addonwell", "kitguide"]', b'"enum": ["addonwell", "kitguide", "x"]'), b"", b"{"):
            loaded = reader._load_reader(self.copy_catalog(tampered))
            self.assertEqual(loaded.validate(VALID_BYTES), self.UNAVAILABLE)

    def test_the_shape_probe_fails_closed_even_when_the_hash_is_re_pinned(self):
        original = (VENDOR / "catalog.json").read_bytes()
        cat = json.loads(original)
        bad = []
        for key, value in (("catalog", "other"), ("format", "guildhub-roster"), ("schema_version", 2), ("schema_version", True),
                           ("catalog_version", 2), ("family_prefix", "exchange-"), ("max_bytes", 1), ("max_bytes", "262144"),
                           ("sections", []), ("sections", {}), ("envelope", [])):
            c = copy.deepcopy(cat)
            c[key] = value
            bad.append(json.dumps(c).encode())
        c = copy.deepcopy(cat)
        del c["sections"]
        bad.append(json.dumps(c).encode())
        c = copy.deepcopy(cat)
        c["sections"].append(copy.deepcopy(c["sections"][0]) | {"kind": "items.tracked"})
        bad.append(json.dumps(c).encode())
        c = copy.deepcopy(cat)
        c["sections"][0]["fields"][2].pop("pattern")  # an open string: catalog.ts refuses to compile it
        bad.append(json.dumps(c).encode())
        c = copy.deepcopy(cat)
        c["envelope"][1]["type"] = "float"
        bad.append(json.dumps(c).encode())
        c = copy.deepcopy(cat)
        c["sections"] = [s for s in c["sections"] if s["kind"] != "core.confirmation"]
        bad.append(json.dumps(c).encode())
        for audience in ({"hub": "x", "guild": "x"}, dict(cat["vocab"]["audience"], everyone="x"), ["hub", "guild", "self"], None):
            c = copy.deepcopy(cat)
            c["vocab"]["audience"] = audience
            bad.append(json.dumps(c).encode())
        c = copy.deepcopy(cat)
        del c["vocab"]
        bad.append(json.dumps(c).encode())
        core = next(i for i, s in enumerate(cat["sections"]) if s["kind"] == "core.confirmation")
        for pick in (lambda c: c["sections"][core]["fields"][-1], lambda c: c["envelope"][0]):
            for change in (lambda f: f.__setitem__("audience", "everyone"), lambda f: f.pop("audience")):
                c = copy.deepcopy(cat)
                change(pick(c))
                bad.append(json.dumps(c).encode())
        bad.append(b"[]")
        bad.append(b'{"catalog": NaN}')
        for data in bad:
            with self.subTest(data=data[:80]):
                path = self.copy_catalog(data)
                loaded = reader._load_reader(path, catalog_sha256=hashlib.sha256(data).hexdigest())
                self.assertEqual(loaded.validate(VALID_BYTES), self.UNAVAILABLE)
        # The same re-pin hook accepts the real catalog, so the cases above fail on shape, not on the hook.
        path = self.copy_catalog(original)
        self.assertIs(reader._load_reader(path, catalog_sha256=hashlib.sha256(original).hexdigest()).validate(VALID_BYTES)["ok"], True)
        # Re-serialized but unchanged, it still loads, so the cases above fail on their change, not on json.dumps.
        data = json.dumps(cat).encode()
        loaded = reader._load_reader(self.copy_catalog(data), catalog_sha256=hashlib.sha256(data).hexdigest())
        self.assertIs(loaded.validate((FIX / "valid" / "core_observed.json").read_bytes())["ok"], True)

    def test_the_kill_list_disables_the_reader(self):
        with patch.object(reader, "KILLED_READERS", frozenset({reader.READER_ID})):
            self.assertEqual(validate_share(VALID_BYTES), self.DISABLED)
            self.assertEqual(validate_share(b"not json"), self.DISABLED)
            self.assertEqual(reader._load_reader(self.copy_catalog()).validate(VALID_BYTES), self.DISABLED)
        with patch.object(reader, "KILLED_READERS", frozenset({"guildhub-share/2", "other"})):
            self.assertIs(validate_share(VALID_BYTES)["ok"], True)
        self.assertIs(validate_share(VALID_BYTES)["ok"], True)


class ExchangeImporterRefusesGuildhubTests(unittest.TestCase):
    """Family refusal, the App's side (KITGUIDE section 6; hub README Vendoring step 4).

    load_document takes text or a parsed dict, so the family check passes the decoded text (and the parsed dict),
    never raw bytes: bytes are refused by type alone, which would prove nothing about the family.
    """

    def test_every_guildhub_fixture_is_refused_as_text_and_as_a_parsed_document(self):
        files = [rel for kind in GUILDHUB_KINDS for rel in fixture_files(kind)]
        self.assertEqual(len(files), 54)
        for rel in files:
            text = (FIX / rel).read_bytes().decode("utf-8", errors="replace")
            with self.subTest(fixture=rel, input="text"):
                with self.assertRaises(ValueError):
                    load_document(text)
            try:
                parsed = json.loads(text)
            except ValueError:
                continue
            with self.subTest(fixture=rel, input="parsed"):
                with self.assertRaises(ValueError):
                    load_document(parsed)

    def test_the_valid_share_is_refused_as_not_an_exchange_file(self):
        message = r"^This file is not a Waypoint suggestions or feature-plan proposals file\.$"
        with self.assertRaisesRegex(ValueError, message):
            load_document(VALID_TEXT)
        with self.assertRaisesRegex(ValueError, message):
            load_document(json.loads(VALID_TEXT))
        self.assertIs(validate_share(VALID_TEXT)["ok"], True)

    def test_the_too_large_and_bad_json_fixtures_reach_the_importer_as_text(self):
        for rel in ("invalid/too_large.json", "invalid/bad_json.json"):
            text = (FIX / rel).read_bytes().decode("utf-8", errors="replace")
            self.assertIsInstance(text, str)
            self.assertGreater(len(text), 0)
            with self.assertRaises(ValueError, msg=rel):
                load_document(text)

    def test_control_the_exchange_examples_go_to_their_own_family(self):
        for name, accepted in (("waypoint-suggestions.json", True), ("feature-plan-proposals.json", True),
                               ("feature-owner-map.json", False), ("addon-checks.json", False)):
            rel = f"refuse-family/{name}"
            raw = (FIX / rel).read_bytes()
            with self.subTest(fixture=rel):
                self.assertEqual(validate_share(raw), refused(("wrong_family", "/format")))
                if accepted:
                    self.assertEqual(load_document(raw.decode("utf-8"))["format"], name[:-5])
                else:
                    with self.assertRaises(ValueError):
                        load_document(raw.decode("utf-8"))


class HubWalkTests(unittest.TestCase):
    """Ported from hub test/unit/validate-envelope.test.ts (catalog walk) at cf07a4d."""

    def test_wrong_type_at_the_root(self):
        for text in ("[]", "null", "1", '"guildhub-share"', "true"):
            self.assertEqual(validate_share(text), refused(("wrong_type", "")), text)

    def test_missing_field(self):
        cases = [("", "generated_by"), ("", "generated_at"), ("", "sections"), ("/sections/0", "consent_group"),
                 ("/sections/0", "observed_at"), ("/sections/0", "source"), ("/sections/0", "confidence"),
                 ("/sections/0", "entries"), (f"{E}/0", "family"), (f"{E}/0", "version"), (f"{E}/0", "managed"),
                 (f"{E}/0", "forever_compatible"), ("/sections/0", "kind"), ("/sections/0", "section_version")]
        for parent, name in cases:
            d = doc()
            target = d if parent == "" else d["sections"][0] if parent == "/sections/0" else d["sections"][0]["entries"][0]
            del target[name]
            self.assertEqual(run(d), refused(("missing_field", f"{parent}/{name}")), name)

    def test_null_with_a_reason(self):
        a = doc()
        del a["sections"][0]["entries"][2]["version_unknown_reason"]
        del a["sections"][0]["entries"][3]["unknown_reason"]
        self.assertEqual(run(a), refused(("missing_field", f"{E}/2/version_unknown_reason"), ("missing_field", f"{E}/3/unknown_reason")))
        b = doc()
        b["sections"][0]["entries"][0]["version_unknown_reason"] = "unreadable"
        b["sections"][0]["entries"][1]["unknown_reason"] = "not_scanned"
        self.assertEqual(run(b), refused(("unexpected_field", f"{E}/0/version_unknown_reason"), ("unexpected_field", f"{E}/1/unknown_reason")))

    def test_wrong_type(self):
        def entry(i, key, value):
            return lambda d: d["sections"][0]["entries"][i].__setitem__(key, value)
        cases = [
            (entry(0, "managed", None), f"{E}/0/managed"), (entry(0, "managed", "yes"), f"{E}/0/managed"),
            (entry(0, "forever_compatible", 0), f"{E}/0/forever_compatible"), (entry(0, "family", None), f"{E}/0/family"),
            (entry(0, "version", 10.2), f"{E}/0/version"),
            (lambda d: d["sections"][0].__setitem__("entries", {}), E),
            (lambda d: d["sections"][0]["entries"].__setitem__(0, []), f"{E}/0"),
            (lambda d: d["sections"].__setitem__(0, "addons.inventory"), "/sections/0"),
            (lambda d: d["sections"][0].__setitem__("kind", 1), "/sections/0/kind"),
            (lambda d: d.__setitem__("sections", {}), "/sections"),
        ]
        for mutate, path in cases:
            d = doc()
            mutate(d)
            self.assertEqual(run(d), refused(("wrong_type", path)), path)

    def test_free_text_and_pattern_mismatch_in_family(self):
        for value, code in (("sample raid", "free_text"), ("sample\traid", "free_text"), ("sample\nraid", "free_text"),
                            ("s\u00e4mple", "free_text"), ("a\u0000b", "free_text"), ("", "pattern_mismatch")):
            d = doc()
            d["sections"][0]["entries"][0]["family"] = value
            self.assertEqual(run(d), refused((code, f"{E}/0/family")), repr(value))

    def test_pattern_mismatch(self):
        for key, value in (("family", "Sample"), ("family", "sample.raid"), ("version", ".1"), ("version", "1/2"),
                           ("version", "@project-version@"), ("version", "|cff00ff001.0|r"), ("family", "12-34_56"),
                           ("family", "1234567890")):
            d = doc()
            d["sections"][0]["entries"][0][key] = value
            self.assertEqual(run(d), refused(("pattern_mismatch", f"{E}/0/{key}")), value)

    def test_family_needs_a_letter(self):
        for value in ("a", "sample-raid-timers", "1-a", "9z", "item-3", "-x-", "a" * 80):
            d = doc()
            d["sections"][0]["entries"][0]["family"] = value
            self.assertIs(run(d)["ok"], True, value)

    def test_real_date_times(self):
        for value, ok in (("2026-12-15T23:10:00Z", True), ("2026-12-15T23:10:00.123456789Z", True), ("2024-02-29T00:00:00Z", True),
                          ("2000-02-29T00:00:00Z", True), ("2100-02-29T00:00:00Z", False), ("2026-02-29T00:00:00Z", False),
                          ("2026-12-15T24:00:00Z", False), ("2026-13-01T00:00:00Z", False), ("2026-12-00T00:00:00Z", False),
                          ("2026-04-31T00:00:00Z", False), ("2026-12-15T23:60:00Z", False), ("2026-12-15T23:10:60Z", False),
                          # Date.UTC maps years 0-99 to 1900-1999, so year 0000 is not a leap year in the hub.
                          ("0000-02-29T00:00:00Z", False), ("0004-02-29T00:00:00Z", True), ("0100-02-29T00:00:00Z", False)):
            with self.subTest(value=value):
                self.assertIs(reader._is_real_date_time(value), ok)
                d = doc()
                d["generated_at"] = value
                self.assertIs(run(d)["ok"], ok)
        for value in ("2026-12-15T23:10:00+00:00", "2026-12-15 23:10:00Z", "2026-12-15T23:10:00z", "2026-12-15T23:10Z", "2026-12-15"):
            d = doc()
            d["sections"][0]["observed_at"] = value
            self.assertIn(run(d)["reasons"][0]["code"], ("pattern_mismatch", "free_text"), value)

    def test_enum_mismatch(self):
        cases = [(lambda d: d.__setitem__("generated_by", "waypoint"), "/generated_by"),
                 (lambda d: d["sections"][0].__setitem__("source", "saved_variables"), "/sections/0/source"),
                 (lambda d: d["sections"][0].__setitem__("confidence", "Verified"), "/sections/0/confidence"),
                 (lambda d: d["sections"][0]["entries"][3].__setitem__("unknown_reason", "guess"), f"{E}/3/unknown_reason"),
                 (lambda d: d["sections"][0]["entries"][2].__setitem__("version_unknown_reason", "0"), f"{E}/2/version_unknown_reason")]
        for mutate, path in cases:
            d = doc()
            mutate(d)
            self.assertEqual(run(d), refused(("enum_mismatch", path)), path)

    def test_consent_group(self):
        for value, code in (("items.tracked", "id_not_in_catalog"), ("addons.enabled", "id_not_in_catalog"),
                            ("Addons.Inventory", "pattern_mismatch"), ("addons..inventory", "pattern_mismatch")):
            d = doc()
            d["sections"][0]["consent_group"] = value
            self.assertEqual(run(d), refused((code, "/sections/0/consent_group")), value)

    def test_out_of_range(self):
        d = doc()
        d["sections"][0]["entries"][0]["family"] = "a" * 81
        d["sections"][0]["entries"][1]["version"] = "1." * 16 + "1"
        self.assertEqual(run(d), refused(("out_of_range", f"{E}/0/family"), ("out_of_range", f"{E}/1/version")))
        d = doc()
        d["sections"] = []
        self.assertEqual(run(d), refused(("out_of_range", "/sections")))
        d = doc()
        d["sections"][0]["entries"] = [{"family": f"f{i}", "version": "1", "managed": True, "forever_compatible": True} for i in range(501)]
        self.assertEqual(run(d), refused(("out_of_range", E)))
        d = doc()
        d["sections"] = [copy.deepcopy(d["sections"][0]) for _ in range(9)]
        self.assertEqual(run(d), refused(("out_of_range", "/sections")))

    def test_500_entries_and_an_empty_list_are_accepted(self):
        d = doc()
        d["sections"][0]["entries"] = [{"family": f"f{i}", "version": "1", "managed": True, "forever_compatible": True} for i in range(500)]
        self.assertIs(run(d)["ok"], True)
        d["sections"][0]["entries"] = []
        self.assertIs(run(d)["ok"], True)

    def test_one_section_per_kind_and_one_entry_per_family(self):
        d = doc()
        d["sections"].append(copy.deepcopy(d["sections"][0]))
        d["sections"][0]["entries"][3]["family"] = d["sections"][0]["entries"][0]["family"]
        self.assertEqual(run(d), refused(("duplicate_entry", f"{E}/3"), ("duplicate_entry", "/sections/1")))

    def test_every_reason_in_one_pass_in_document_order(self):
        d = doc()
        d["generated_by"] = "other"
        d["sections"][0]["confidence"] = "x y"
        d["sections"][0]["entries"][0]["family"] = "BAD"
        d["sections"][0]["entries"][1]["managed"] = 1
        self.assertEqual(run(d), refused(("enum_mismatch", "/generated_by"), ("free_text", "/sections/0/confidence"),
                                         ("pattern_mismatch", f"{E}/0/family"), ("wrong_type", f"{E}/1/managed")))

    def test_reasons_are_capped_at_64(self):
        d = doc()
        d["sections"][0]["entries"] = [{"family": f"F{i}", "version": "?", "managed": "no", "forever_compatible": "x"} for i in range(500)]
        got = run(d)
        self.assertIs(got["ok"], False)
        self.assertEqual(len(got["reasons"]), 64)
        self.assertEqual(reader.MAX_REASONS, 64)

    def test_the_catalog_sections_example_passes(self):
        sections = next(f for f in CATALOG["envelope"] if f["path"] == "sections")["example"]
        d = {"format": "guildhub-share", "schema_version": 1, "generated_by": "addonwell", "generated_at": "2026-12-15T23:10:00Z",
             "sections": sections}
        self.assertIs(run(d)["ok"], True)


class HubSizeTests(unittest.TestCase):
    """Ported from hub test/unit/validate-size.test.ts."""

    def test_utf8_length_matches_a_js_text_encoder(self):
        for s, n in (("", 0), ("ascii", 5), ("\u00e9", 2), ("\u20ac", 3), ("\U0001f600", 4), ("a\U0001f600b\u20ac\u00e9", 11),
                     ("\ud800", 3), ("x\udc00y", 5), ("\ud83d", 3), ("\ud83d\ude00", 4)):
            self.assertEqual(reader._utf8_length(s), n, repr(s))

    def test_the_cap_is_from_the_catalog(self):
        self.assertEqual(reader.MAX_BYTES, CATALOG["max_bytes"])
        self.assertEqual(reader.MAX_BYTES, 262_144)

    def test_a_valid_document_at_the_cap_passes_and_one_byte_more_is_too_large(self):
        at_cap = VALID_TEXT + " " * (262_144 - len(VALID_BYTES))
        self.assertIs(validate_share(at_cap)["ok"], True)
        self.assertIs(validate_share(at_cap.encode())["ok"], True)
        self.assertEqual(validate_share(at_cap + " "), refused(("too_large", "")))
        self.assertEqual(validate_share((at_cap + " ").encode()), refused(("too_large", "")))

    def test_too_large_is_decided_before_decoding_or_parsing(self):
        self.assertEqual(validate_share(b"\xff" * 262_145), refused(("too_large", "")))
        self.assertEqual(validate_share("{" * 300_000), refused(("too_large", "")))
        s = '{"format":"' + "\u00e9" * 131_100 + '"}'
        self.assertLess(len(s), 262_144)
        self.assertEqual(validate_share(s), refused(("too_large", "")))
        self.assertEqual(validate_share("\U0001f600" * 65_536)["reasons"], [{"code": "bad_json", "path": ""}])
        self.assertEqual(validate_share("\U0001f600" * 65_536 + "a"), refused(("too_large", "")))

    def test_a_max_size_valid_document_passes(self):
        entries = []
        for i in range(500):
            if i % 2:
                version = (f"{i}." + "9999999999." * 4)[:32]
                entries.append({"family": f"f{i}-".ljust(80, "x"), "version": version, "managed": True, "forever_compatible": True})
            else:
                entries.append({"family": f"f{i}-".ljust(80, "y"), "version": None, "version_unknown_reason": "not_a_version_token",
                                "managed": False, "forever_compatible": None, "unknown_reason": "interface_not_recognized"})
        d = doc()
        d["sections"][0]["entries"] = entries
        text = json.dumps(d, indent=1)
        text += " " * (262_144 - len(text.encode()))
        self.assertEqual(len(text.encode()), 262_144)
        self.assertIs(validate_share(text.encode())["ok"], True)


class HubCanaryTests(unittest.TestCase):
    """Ported from hub test/unit/validate-canary.test.ts: the shapes, their order, hits and misses."""

    HITS = [
        ("player_guid", "Player-4372-0A1B2C3D"), ("player_guid", "player-1-abcdef"), ("player_guid", "x Player-12345-00FF y"),
        ("windows_path", "C:\\Games"), ("windows_path", "d:/wow/_classic_"), ("windows_path", "see C:\\x"),
        ("windows_path", "\\\\sample-pc\\addons"), ("windows_path", "\\\\?\\C:\\x"), ("wtf_account", "WTF\\Account\\SAMPLE"),
        ("wtf_account", "WTF/Account/SAMPLE"), ("wtf_account", "wtf//account/x"), ("battletag", "Sample#1234"),
        ("battletag", "\u00dcn\u00efcode#98765"), ("battletag", "a1#123456"), ("email", "sample@example.com"),
        ("email", "first.last+tag@mail.example.org"), ("email", "a@b.co"), ("player_guid", "player-12345678901-abcdef"),
        ("player_guid", "pLaYeR-98765432109-0a1B"), ("windows_path", "build7C:\\Games"), ("windows_path", "//sample-pc/addons"),
        ("windows_path", "\\/sample-pc/addons"), ("windows_path", "/\\sample-pc\\addons"), ("windows_path", "\\??\\UNC\\sample-pc\\addons"),
        ("wtf_account", "_retail_\\WTF\\Account"), ("wtf_account", "WTF/Account"), ("wtf_account", "WTF///Account/SAMPLE"),
        ("wtf_account", "wtf/\\/account\\x"), ("battletag", "Zoe\u0308#1234"), ("battletag", "\u0928\u092e\u0938\u094d\u0924\u0947#1234"),
        ("email", "a@" + "b" * 64 + ".example"), ("email", "\u00e9@example.com"), ("email", "sample@b\u00fccher.example"),
        ("email", "\u7528\u6237@\u4f8b\u5b50\u3002\u5e7f\u544a"), ("email", "a@b\uff0eco"), ("email", '"q"@example.com'),
        ("player_guid", "PLAYER-1-ABCDEF"), ("windows_path", "\\\\.\\pipe\\x"), ("windows_path", "file:///C:/x"),
        ("wtf_account", "wTf//AcCoUnT/x"), ("battletag", "\u0421\u044d\u043c\u043f\u043b#1234"), ("battletag", "\uc0d8\ud50c#12345"),
        ("battletag", "\U0001d400#1234"),
        ("game_guid", "Creature-0-3061-0-11486-155831-00001A2B3C"), ("game_guid", "creature-0-3-1-2-3"),
        ("game_guid", "Item-3061-0-4000000123ABCDEF"), ("game_guid", "item-3-0-abcdef"), ("game_guid", "BattlePet-0-000005F2D8A4"),
        ("game_guid", "GAMEOBJECT-0-3061-0-1-2-0A1B"), ("game_guid", "pEt-0-3061-0-11486-1-0A1b2C"),
        ("game_guid", "seen x Transport-0-3061-0-1-2-0A y"), ("long_number", "12345678901"), ("long_number", "sample-12345678901"),
        ("long_number", "v12345678901.0"), ("long_number", "1.2.12345678901"),
    ]
    GAME_GUID_MISSES = [
        "item-rack", "pet-tracker", "creature-codex", "itemrack", "vehicle-ui", "transport-tracker", "battle-pet-breed-id",
        "battlepet-tracker", "cast-bar", "castbar-2", "gameobject-tracker", "vignette-alerts", "corpse-run", "areatrigger-debug",
        "scenario-tracker", "instance-timer", "follower-mission-table", "uniq-ids", "item-level-2", "pet-2", "item-3", "uniq-3",
        "item-3-", "creature-0-", "cast-2-xyz", "pet-1-r2", "item-rack-2", "item_3_0_abc", "item-x3-0-a", "creature0-3-1",
    ]
    MISSES = [
        "10.2.15", "4.1.0-beta2", "1.0.0+build.5", "r1203", "sample-raid-timers", "sample_unit_frames", "addons.inventory",
        "2026-12-15T23:10:00Z", "addon_files", "player-one", "player-1", "https://github.com/sample/repo", "#1234", "a#12",
        "user@localhost", "C:", "ab:/x", "WTF", "account/x", "@example.com", "player-1-", "player--abc", "pkg@1.2.3",
        "v10.2.7-alpha", "1.2.3+build.4", "ftp://sample.example/x", "#12345678", "11.0.5", "1.2.3-beta4", "20241202", "v110005",
        "1733130000", "110005", "58238", "1.15.5.58238", "2024.12.02", "r1733130000", "1733130000.123456789",
        "9999999999-9999999999", "_#1234", "\u00a0@example.com", "a@b.1", "a@b.\u0661",
        # JS /i without the u flag folds ASCII only; Python re.IGNORECASE alone would also fold these.
        "play\u0131r-1-a", "\u017fample@x", "\u212aitem",
    ]

    def test_shapes_in_hub_order_with_long_number_last(self):
        self.assertEqual([name for name, _ in reader.CANARIES],
                         ["player_guid", "game_guid", "windows_path", "wtf_account", "battletag", "email", "long_number"])

    def test_hits(self):
        # As in the hub: the named shape itself matches, and the validator's first hit (CANARIES order) is not None.
        shapes = dict(reader.CANARIES)
        for name, value in self.HITS:
            with self.subTest(value=value):
                self.assertTrue(shapes[name](value), name)
                self.assertIsNotNone(reader._canary_hit(value))

    def test_misses(self):
        for value in self.MISSES + self.GAME_GUID_MISSES:
            with self.subTest(value=value):
                self.assertIsNone(reader._canary_hit(value))

    def test_ascii_only_case_folding(self):
        self.assertIsNone(reader._canary_hit("play\u0131r-1-a"))   # dotless i
        self.assertIsNone(reader._canary_hit("\u0130tem-3-0-a"))    # dotted capital I
        self.assertIsNone(reader._canary_hit("tran\u017fport-1-a"))  # long s is not s
        self.assertEqual(reader._canary_hit("TRANSPORT-1-A"), "game_guid")

    def test_long_number_runs(self):
        for n in (11, 12, 16, 17, 18, 19, 20, 40):
            for s in (digits(n), f"sample-{digits(n)}", f"v{digits(n)}.0", f"1.2.{digits(n)}-beta", f"{digits(n)}x"):
                self.assertEqual(reader._canary_hit(s), "long_number", s)
        for n in range(1, 11):
            for s in (digits(n), f"sample-{digits(n)}", f"{digits(n)}.{digits(n)}", f"{digits(n)}-{digits(n)}"):
                self.assertIsNone(reader._canary_hit(s), s)

    def test_guids_with_long_digit_groups_keep_their_own_name(self):
        self.assertEqual(reader._canary_hit(f"Player-{digits(11)}-0A"), "player_guid")
        self.assertEqual(reader._canary_hit(f"player-{digits(20)}-abcdef"), "player_guid")
        self.assertEqual(reader._canary_hit(f"Creature-0-{digits(17)}-0-1-2-0A"), "game_guid")
        self.assertEqual(reader._canary_hit(f"{digits(17)}@example.com"), "email")

    def test_every_game_guid_type_any_case_two_groups(self):
        for kind in ("Creature", "Pet", "GameObject", "Vehicle", "Item", "Vignette", "Cast", "BattlePet", "Corpse", "AreaTrigger",
                     "Scenario", "Instance", "Follower", "Transport", "Uniq"):
            for t in (kind, kind.lower(), kind.upper()):
                for n in (1, 4, 11, 40):
                    self.assertEqual(reader._canary_hit(f"{t}-{'3' * n}-0-3061-0A"), "game_guid")
                self.assertEqual(reader._canary_hit(f"{t}-3-a"), "game_guid")
                for miss in (f"{t}-3", f"{t}-3-", f"{t}-x-0", f"{t}-3-z", f"{t}3-0-a", f"{t}-tracker"):
                    self.assertIsNone(reader._canary_hit(miss), miss)

    def test_a_canary_in_every_string_field_is_refused_at_that_field(self):
        def at(i, key):
            return lambda d, v: d["sections"][0]["entries"][i].__setitem__(key, v)
        targets = [
            ("/generated_by", lambda d, v: d.__setitem__("generated_by", v)),
            ("/generated_at", lambda d, v: d.__setitem__("generated_at", v)),
            ("/sections/0/kind", lambda d, v: d["sections"][0].__setitem__("kind", v)),
            ("/sections/0/consent_group", lambda d, v: d["sections"][0].__setitem__("consent_group", v)),
            ("/sections/0/observed_at", lambda d, v: d["sections"][0].__setitem__("observed_at", v)),
            ("/sections/0/source", lambda d, v: d["sections"][0].__setitem__("source", v)),
            ("/sections/0/confidence", lambda d, v: d["sections"][0].__setitem__("confidence", v)),
            (f"{E}/0/family", at(0, "family")), (f"{E}/0/version", at(0, "version")),
            (f"{E}/2/version_unknown_reason", at(2, "version_unknown_reason")), (f"{E}/3/unknown_reason", at(3, "unknown_reason")),
            (f"{E}/0/managed", at(0, "managed")), (f"{E}/1/forever_compatible", at(1, "forever_compatible")),
        ]
        samples = [value for i, (_, value) in enumerate(self.HITS) if i % 3 == 0]
        for path, put in targets:
            for value in samples:
                d = doc()
                put(d, value)
                got = run(d)
                with self.subTest(path=path, value=value):
                    self.assertEqual(got, refused(("canary", path)))
                    self.assertNotIn(value, json.dumps(got, ensure_ascii=False))

    def test_widened_shapes_as_unknown_keys(self):
        for key in ("player-12345678901-abcdef", "Creature-0-3061-0-1-2-0A", "item-3-0-abcdef", "//sample-pc/x",
                    "_retail_\\WTF\\Account", "Zoe\u0308#1234", "a@" + "b" * 64 + ".example", "sample@example.com"):
            d = doc()
            d["sections"][0]["entries"][0][key] = True
            got = run(d)
            self.assertEqual(got, refused(("unknown_field", f"{E}/0"), ("canary", f"{E}/0")), key)
            self.assertNotIn(key, json.dumps(got, ensure_ascii=False))

    def test_ordinary_family_keys_built_from_guid_words_are_accepted(self):
        import re
        family = re.compile(r"^[0-9_-]{0,79}[a-z][a-z0-9_-]{0,79}$")
        for value in self.GAME_GUID_MISSES:
            if not family.match(value):
                continue
            d = doc()
            d["sections"][0]["entries"][0]["family"] = value
            self.assertIs(run(d)["ok"], True, value)

    def test_canaries_stay_fast_on_256_kib_adversarial_strings(self):
        import time
        adversarial = ["a" * 262_000, "Player-1" * 32_000, "a:" * 131_000, "x\\" * 130_000, "WTF\\" * 65_000, "a#123" * 52_000,
                       "a@a" * 87_000, ("a" * 64 + "@" + "a" * 63) * 2_000, "\u00e9" * 131_000, "player-" + "1" * 262_000,
                       "a@" + "b" * 262_000, ("a@" + "b" * 40) * 6_000, "@" * 262_000, "\u0308#123" * 43_000, "#" * 262_000,
                       "creature-" + "1" * 262_000, (digits(10) + "a") * 23_800, ("Player-" + digits(10) + "z") * 14_000]
        for s in adversarial:
            start = time.perf_counter()
            reader._canary_hit(s)
            self.assertLess(time.perf_counter() - start, 2.0, s[:20])


if __name__ == "__main__":
    unittest.main()
