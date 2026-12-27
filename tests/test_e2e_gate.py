"""Real-data end-to-end gate: fixtures, engine parity, hygiene and wiring. The browser run is `npm run e2e --prefix tools/desktop`."""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from functools import reduce
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from cooldowns_exchange import cooldowns_view
from desktop_bridge import Desktop
from portable_steward.library import canonical_path, collection_problem, library_key
from raid_readiness_exchange import raid_readiness_view
from skills_exchange import skills_view

ENGINE = ROOT / "tests" / "e2e" / "engine.py"
sys.path.insert(0, str(ENGINE.parent))
import engine  # tests/e2e/engine.py
FIXTURES = ROOT / "tests" / "fixtures" / "e2e"
SCENARIOS = sorted(FIXTURES.glob("*/scenario.json"))
BASELINE = FIXTURES / "baseline" / "scenario.json"
LIBRARY, LIBRARY_ENTRY = FIXTURES / "guild-matrix-library" / "scenario.json", {"file": "inbox/guild-matrix-library.json"}  # the one saved-collection inbox file (Lead F2)
READERS = dict(raid_readiness_view=raid_readiness_view, skills_view=skills_view, cooldowns_view=cooldowns_view)
FORMATS = dict([("raid-readiness", raid_readiness_view), ("profession-skills", skills_view), ("profession-cooldowns", cooldowns_view)])
KEYS, REAL_KEYS = {"id", "description", "provenance", "clock", "browser_timezone", "inbox", "pages"}, {"anonymized_by", "source_snapshot_date", "names"}
PAGE_KEYS, EXPECT_KEYS = {"id", "nav", "wait_for", "expect"}, {"block", "contains", "rows", "from", "trace", "absent", "absent_regex"}
VALUE_KEYS = frozenset(("selector", "contains", "absent"))  # an expect_values entry: one form control's value (innerText leaves it out)
PLACEHOLDER = re.compile(r"^(Goldfix|Test[a-z]*)( [A-Za-z]+)?$")
RULES = [  # (rule, pattern, texts it must catch, texts it must allow). A text that would trip the scan is joined from pieces, never literal.
    ("a user folder path", r"(?i)(?:\busers[\\/]+|/home/)[\w.-]", ["C:\\Us" + "ers\\example", "c:/us" + "ers/example", "Us" + "ers\\example", "Us" + "ers/example",
                                                                    "/ho" + "me/example"], ["Users\\<name>", "Users/<name>", "/home/<name>", "what users see"]),
    ("the game folder", r"(?i)World of Warcraf[t]|WTF[\\/]+Account", ["World of " + "Warcraft", "wtf/" + "account"], ["World of Goldfix"]),
    ("SavedVariables table text", r"(?m)^[A-Za-z_]+\s*=\s*\{", ["Sample" + " = {"], ["const sample = {", '  "inbox": {']),
    ("a player GUID", r"(?i)Player-[0-9]+-[0-9a-f]{8,}", ["Player-" + "4395-0A1B2C3D", "Player-" + "4395-0a1b2c3d4e"], ["Player-4395", "Player-one-two"]),
    ("an email address", r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", ["someone" + "@" + "example.org"], ["someone at example.org"]),
    ("a host name", r"(?i)desktop-[a-z0-9]+", ["desktop-" + "ab12"], ["desktop_bridge", "tools/desktop"])]
strs = lambda value: isinstance(value, list) and all(isinstance(item, str) for item in value)


def names_in(text):  # every display_name value, at any depth
    found = []
    json.loads(text, object_pairs_hook=lambda pairs: found.extend(v for k, v in pairs if k == "display_name") or dict(pairs))
    return found


def problems(doc, folder):
    """Every way a scenario.json breaks the format; empty when it is well formed."""
    found, real = [], doc.get("provenance") == "real-anonymized"
    check = lambda ok, what: ok or found.append(what)
    check(set(doc) == KEYS | (REAL_KEYS if real else set()), "keys")
    check(doc.get("provenance") in ("synthetic", "real-anonymized"), "provenance")
    check(doc.get("id") == folder, "id is not the folder name")
    check(isinstance(doc.get("clock"), str) and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", doc["clock"]), "clock")
    check(doc.get("browser_timezone") not in (None, "America/Chicago"), "browser_timezone must not be CT")
    check(all(isinstance(item, dict) and set(item) in ({"from", "as"}, {"file"}) for item in doc.get("inbox", [{}])), "inbox entry keys")
    pages = doc.get("pages") or [{}]
    check(len({page.get("id") for page in pages}) == len(pages), "page ids")
    for page in pages:
        check(PAGE_KEYS <= set(page) <= PAGE_KEYS | {"forbid_selectors", "fixtureless", "expect_values"} and strs(page.get("forbid_selectors", [])), "page keys")
        values = page.get("expect_values", [])
        check(isinstance(values, list) and all(isinstance(e, dict) and set(e) <= VALUE_KEYS and isinstance(e.get("selector"), str) and e["selector"].strip()
                                               and strs(e.get("contains", [])) and strs(e.get("absent", [])) for e in values), "expect_values")
        check(isinstance(page.get("expect"), list) and page["expect"] and page.get("fixtureless", True) is True, "expect is empty or fixtureless is not true")
        for entry in page.get("expect", []):
            block = entry.get("block")
            check(set(entry) <= EXPECT_KEYS and isinstance(block, list) and len(block) == 2 and isinstance(block[0], str)
                  and isinstance(block[1], (str, type(None))), "expect block or keys")
            check(all(strs(entry.get(key, [])) for key in ("contains", "trace", "absent", "absent_regex")), "expect lists")
            check(isinstance(entry.get("rows", []), list) and all(strs(row) for row in entry.get("rows", [])), "expect rows")
    if real:
        check(isinstance(doc.get("anonymized_by"), str) and doc["anonymized_by"].strip(), "anonymized_by")
        check(isinstance(doc.get("source_snapshot_date"), str) and re.fullmatch(r"\d{4}-\d\d-\d\d", doc["source_snapshot_date"]), "date")
        check(strs(doc.get("names")) and doc["names"], "names")
    for page in [] if found else pages:  # a page asserts fixture data: a traced value inside one of its whole lines, or (empty inbox only) fixtureless
        said = lambda e: [line for line in e.get("contains", []) + ["\t".join(row) for row in e.get("rows", [])] if line != page["wait_for"]]
        traced = any(re.search(rf"(?<!\w){re.escape(value)}(?!\w)", line) for e in page["expect"] for t in e.get("trace", [])
                     for value in [t.partition("#")[2].partition("=")[2].strip('"')] if value not in ("", "null") for line in said(e))
        check(any(map(said, page["expect"])) and doc["inbox"] == [] if page.get("fixtureless") else traced, f"page {page['id']} asserts no fixture value")
    return found


def name_problems(where, values, listed=None):
    """Allowlist only (no hash of any name): a name that is not a placeholder, or not on a real-anonymized names list, fails unprinted."""
    return ([f"{where}: name {i} is not a Goldfix or Test placeholder" for i, v in enumerate(values) if not (isinstance(v, str) and PLACEHOLDER.match(v))]
            + [f"{where}: name {i} is not on the names list" for i, v in enumerate(values) if listed is not None and v not in listed])


def reader_problems(folder, name, source):
    """One inbox file, alone in an empty folder under its inbox name, must be accepted by the real reader of its JSON format."""
    with tempfile.TemporaryDirectory() as tmp:
        try:
            reader = FORMATS[json.loads(source.read_text(encoding="utf-8"))["format"]]
            shutil.copyfile(source, Path(tmp) / name)
            view = reader(Path(tmp))
            ok = (view["found"], view["error"]) == (True, "")
        except (KeyError, TypeError, ValueError, OSError):  # not JSON, no or an unsupported format
            ok = False
    return [] if ok else [f"{folder}/{name}: not accepted on its own by the reader of its format"]  # never the content


def library_problems(path, item, folder, name, source):
    """Only LIBRARY_ENTRY of guild-matrix-library, beside its library/, is a saved collection; every other inbox file keeps reader_problems."""
    if not (path.name == "scenario.json" and path.parent.name == LIBRARY.parent.name and item == LIBRARY_ENTRY and (path.parent / "library").is_dir()):
        return reader_problems(folder, name, source)
    try:
        ok = collection_problem(json.loads(source.read_text(encoding="utf-8"))) is None
    except (ValueError, OSError):
        ok = False
    return [] if ok else [f"{folder}/{name}: not accepted as a saved addon collection"]


def validate(path):
    """Every reason a scenario folder is refused: the schema (traces included), each inbox file alone through its reader, and the allowlist. Empty = accepted."""
    doc, folder = engine.load_scenario(path), path.parent.name
    found = problems(doc, folder)
    if found:
        return found
    listed = doc["names"] if doc["provenance"] == "real-anonymized" else None
    found += name_problems(f"{folder} names list", doc.get("names", []))
    try:  # the one path gate, for every entry, before any read
        entries = [engine.source_path(path, item) for item in doc["inbox"]]
    except ValueError as error:
        return found + [f"{folder}: {error}"]
    files = dict(entries)  # trace lookup; a name listed twice would be overwritten in the inbox, so it is refused
    found += [f"{folder}/{name}: listed twice in the inbox" for name in sorted(files) if [n for n, _ in entries].count(name) > 1]
    for item, (name, source) in zip(doc["inbox"], entries):  # every entry, not one per inbox name
        found += ((library_problems(path, item, folder, name, source) or name_problems(f"{folder}/{name}", names_in(source.read_text(encoding="utf-8")), listed)) if source.is_file()
                  else [f"{folder}/{name}: no such file"])
    for trace in (t for page in doc["pages"] for entry in page["expect"] for t in entry.get("trace", [])):
        try:
            file, where, literal = re.fullmatch(r"([^#]+)#(/[^=]*)=(.+)", trace).groups()
            data = json.loads(files[file].read_text(encoding="utf-8"))
            ok = reduce(lambda doc, key: doc[int(key)] if isinstance(doc, list) else doc[key], where[1:].split("/"), data) == json.loads(literal)
        except (AttributeError, KeyError, IndexError, TypeError, ValueError, OSError):
            ok = False
        found += [] if ok else [f"{folder}: trace {trace} does not resolve to its literal"]
    return found


def hygiene(fixtures=FIXTURES, extra=(ROOT / "tests" / "e2e", ROOT / "tests" / "test_e2e_gate.py", ROOT / "docs" / "lanes" / "app" / "e2e-real-data-gate.md")):
    """Public-repo scan. A message names the file and the rule, never the matched text."""
    found, label = [], lambda path: path.relative_to(ROOT).as_posix() if ROOT in path.parents else path.name
    for path in sorted(p for base in (fixtures, *extra) for p in ([base] if base.is_file() else base.rglob("*"))
                       if p.is_file() and "__pycache__" not in p.parts):
        if path.suffix.lower() == ".lua":
            found.append(f"{label(path)}: a Lua file")
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if path.suffix == ".json" and fixtures in path.parents:
            found += name_problems(label(path), names_in(text)) + (validate(path) if path.name == "scenario.json" else [])
        found.extend(f"{label(path)}: {rule}" for rule, pattern, _, _ in RULES if re.search(pattern, text))
    return found


def scenario_copy(tmp, folder="baseline", **changes):
    """A temp copy of the baseline folder named `folder`, its scenario.json updated (a None value drops the key)."""
    shutil.copytree(FIXTURES / "baseline", Path(tmp) / folder)
    doc = {k: v for k, v in dict(engine.load_scenario(BASELINE), id=folder, **changes).items() if v is not None}
    (path := Path(tmp) / folder / "scenario.json").write_text(json.dumps(doc), encoding="utf-8")
    return path


class E2EFixtureTests(unittest.TestCase):
    def test_every_scenario_folder_passes_the_schema_and_the_allowlist(self):
        self.assertLessEqual({"baseline", "empty", "goldens"}, {path.parent.name for path in SCENARIOS})
        for path in SCENARIOS:  # any folder, synthetic or real-anonymized, is accepted only by validate()
            self.assertEqual(validate(path), [], path.parent.name)

    def test_a_scenario_is_accepted_only_with_both_the_schema_and_the_allowlist(self):
        other = "".join(["Qwe", "rty"]) + " Sample"  # built at run time: no such literal in a tracked file
        real = {"provenance": "real-anonymized", "anonymized_by": "coach exporter", "source_snapshot_date": "2026-12-01",
                "names": ["Testa Shaman", "Testo Druid", "Goldfix Ghost"]}
        (drift := engine.load_scenario(BASELINE)["pages"])[0]["expect"][0]["trace"] = ["raid-readiness-2026-12-07.json#/characters/0/bags/total=29"]  # it is 68
        cases = {"real": (real, None, []), "unknown key": ({"extra": 1}, None, ["keys"]), "no anonymized_by": (dict(real, anonymized_by=None), None, ["keys"]),
                 "bad date": (dict(real, source_snapshot_date="Dec 1"), None, ["date"]), "trace drift": ({"pages": drift}, None, ["does not resolve"]),
                 "name": ({}, other, ["not a Goldfix or Test placeholder"]),
                 "listed name": (dict(real, names=real["names"] + [other]), None, ["names list: name 3"]),
                 "unlisted name": (dict(real, names=real["names"][:2]), None, ["not on the names list"]),
                 "real, bad name": (real, other, ["not a Goldfix or Test placeholder"])}
        for case, (changes, name, wanted) in cases.items():
            with self.subTest(case=case), tempfile.TemporaryDirectory() as tmp:
                path = scenario_copy(tmp, "case", **changes)
                skills = path.parent / "inbox" / "profession-skills-2026-12-07.json"
                skills.write_text(skills.read_text(encoding="utf-8").replace("Testi Ghost", name or "Goldfix Ghost"), encoding="utf-8")
                found = validate(path)
                self.assertEqual(found == [], not wanted, found)
                self.assertTrue(all(any(w in line for line in found) for w in wanted), found)
                self.assertNotIn(other, "\n".join(found))

    def test_the_format_check_catches_each_rule(self):
        good, empty, bags = engine.load_scenario(BASELINE), engine.load_scenario(FIXTURES / "empty" / "scenario.json"), "Bags: 29/68 free Saved 2026-11-23 02:53 CT"
        real = dict(good, provenance="real-anonymized", anonymized_by="coach exporter", source_snapshot_date="2026-12-01", names=["Testa Shaman"])
        self.assertEqual(problems(real, "baseline"), [])
        bad = [dict(good, extra=1), dict(good, provenance="real"), dict(good, id="other"), dict(good, clock="2026-12-07 18:00"),
               dict(good, browser_timezone="America/Chicago"), dict(real, names=[]), {k: v for k, v in real.items() if k != "anonymized_by"},
               dict(good, inbox=[{"from": "x.json"}]), dict(good, pages=[good["pages"][0], good["pages"][0]]),
               dict(good, pages=[dict(good["pages"][0], wait=1)]), dict(good, pages=[dict(good["pages"][0], expect=[{"contains": ["x"]}])]),
               dict(good, pages=[dict(good["pages"][0], expect=[{"block": ["x", None], "rows": ["not a row"]}])]), dict(good, pages=[dict(good["pages"][0], expect=[])]),
               dict(good, pages=[dict(p, expect=[{k: v for k, v in e.items() if k != "trace"} for e in p["expect"]]) for p in good["pages"]]),  # no trace
               dict(good, pages=[dict(good["pages"][0], wait_for=bags, expect=[dict(good["pages"][0]["expect"][0], contains=[bags], rows=[])])]),  # only in wait_for
               dict(good, pages=[dict(p, fixtureless=True) for p in good["pages"]]), dict(empty, pages=[dict(empty["pages"][0], fixtureless=False)]),
               dict(empty, pages=[{k: v for k, v in p.items() if k != "fixtureless"} for p in empty["pages"]])]  # fixtureless needs an empty inbox, and an empty inbox needs it
        sel = "textarea[aria-label='Coach prompt']"  # each malformed expect_values: not a list, not a dict, no or a blank or non-string selector, bad lists, an unknown key
        bad += [dict(good, pages=[dict(good["pages"][0], expect_values=v)]) for v in ({"selector": sel}, [sel], [{}], [{"selector": " "}], [{"selector": 7}],
                [{"selector": sel, "contains": "x"}], [{"selector": sel, "absent": [1]}], [{"selector": sel, "rows": []}])]
        self.assertEqual(problems(dict(good, pages=[dict(good["pages"][0], expect_values=[{"selector": sel, "contains": ["x"], "absent": []}])]), "baseline"), [])
        self.assertEqual(problems(empty, "empty"), [])
        for index, doc in enumerate(bad):
            with self.subTest(case=index):
                self.assertNotEqual(problems(doc, "baseline"), [])

    def test_inbox_files_are_copied_byte_for_byte(self):
        for path in SCENARIOS:
            with self.subTest(scenario=path.parent.name), tempfile.TemporaryDirectory() as tmp:
                inbox = engine.prepare_profile(path, Path(tmp) / "p")["inbox"]
                for name, source in (engine.source_path(path, item) for item in engine.load_scenario(path)["inbox"]):
                    self.assertEqual((inbox / name).read_bytes(), source.read_bytes())

    def test_the_goldens_inbox_is_the_vendored_golden_bytes(self):
        # kitguide-data tests/fixtures/golden, sha256 as its MANIFEST.json records them; an edited byte fails
        goldens = FIXTURES / "goldens"
        files = json.loads((goldens / "SOURCE.json").read_text(encoding="utf-8"))["files"]
        self.assertEqual({name: entry["sha256"][:8] for name, entry in files.items()},
                         {"profession-cooldowns-2026-12-07.json": "281c607d", "profession-skills-2026-12-07.json": "1ba3da23", "raid-readiness-2026-12-08.json": "76bdb7e7"})
        self.assertEqual(sorted(p.name for p in (goldens / "inbox").iterdir()), sorted(files))
        self.assertEqual(sorted(item["file"] for item in engine.load_scenario(goldens / "scenario.json")["inbox"]), [f"inbox/{name}" for name in sorted(files)])
        for name, entry in files.items():
            self.assertEqual(hashlib.sha256((goldens / "inbox" / name).read_bytes()).hexdigest(), entry["sha256"], name)

    def test_validate_refuses_an_inbox_file_its_own_reader_does_not_accept_alone(self):
        valid = json.loads((FIXTURES / "baseline" / "inbox" / "profession-skills-2026-12-07.json").read_text(encoding="utf-8"))
        older = json.dumps(dict(valid, generated_at="2026-12-06T15:00:00Z", characters="Secret body"))  # supported format, broken body
        cases = {"unsupported format": ("waypoint-notes-2026-12-07.json", json.dumps({"format": "waypoint-notes", "note": "Secret body"})),
                 "malformed older file": ("profession-skills-2026-12-06.json", older), "name its reader ignores": ("skills-2026-12-07.json", json.dumps(valid)),
                 "not JSON": ("profession-cooldowns-2026-12-06.json", "{Secret body")}
        for case, (name, body) in cases.items():
            with self.subTest(case=case), tempfile.TemporaryDirectory() as tmp:
                path = scenario_copy(tmp, "case", inbox=engine.load_scenario(BASELINE)["inbox"] + [{"file": f"inbox/{name}"}])
                (path.parent / "inbox" / name).write_text(body, encoding="utf-8")
                self.assertEqual(validate(path), [f"case/{name}: not accepted on its own by the reader of its format"])
                if case == "malformed older file":  # the whole inbox still reads: a one-result-per-format check would pass it
                    self.assertEqual(skills_view(path.parent / "inbox")["found"], True)
        with tempfile.TemporaryDirectory() as tmp:  # a bad source listed first under a name a later valid entry reuses: still checked, and the reuse refused
            raid = {"from": "contract/waypoint-v1/examples/raid-readiness.json", "as": "profession-skills-2026-12-07.json"}
            path = scenario_copy(tmp, "case", inbox=[raid, *engine.load_scenario(BASELINE)["inbox"]])
            self.assertEqual(validate(path), ["case/profession-skills-2026-12-07.json: listed twice in the inbox",
                                              "case/profession-skills-2026-12-07.json: not accepted on its own by the reader of its format"])

    def test_a_library_scenario_seeds_its_collection_under_the_library_key_inside_the_profile_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            import portable_steward.library as lib
            calls, lib.windows_query = [], lambda script, **env: calls.append(env) or "0.0.0.0"
            home = engine.prepare_profile(LIBRARY, Path(tmp) / "p")["home"]
            game = json.loads((home / "desktop.json").read_text(encoding="utf-8"))["game"]
            self.assertEqual((game, [p.name for p in (home / "libraries").iterdir()]), (str(canonical_path(Path(tmp) / "p" / "game" / "_forever_")), [f"{library_key(game)}.json"]))
            seeded = home / "libraries" / f"{library_key(game)}.json"
            self.assertEqual((seeded.read_bytes(), (Path(game) / "Wow.exe").read_bytes(), list(LIBRARY.parent.rglob("Wow.exe"))), ((LIBRARY.parent / "library" / "home" / "libraries" / "collection.json").read_bytes(), b"", []))  # Wow.exe made empty in the profile, never committed
            desktop, other_exe = Desktop(home), lib.windows_query("q", STEWARD_GAME_EXE=str(Path(tmp, "Wow.exe")))
            self.assertEqual((desktop.connection_state(), desktop.library.game.version, desktop.library.file, other_exe, len(calls)), ("connected", "1.15.8.12345", seeded, "0.0.0.0", 1))  # connected without powershell; any other Wow.exe still asks Windows
            self.assertEqual([r["name"] + " " + r["version"] for r in json.loads(seeded.read_text(encoding="utf-8"))["packages"].values()], ["GoldfixTimers 1.4.2", "TestBags 3.0.1", "GoldfixMaps 2.1.0"])
            self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()), ["p"])  # nothing outside the profile
            other = engine.prepare_profile(BASELINE, Path(tmp) / "b")  # no library/ folder: as before
            self.assertEqual((sorted(p.name for p in Path(tmp, "b").iterdir()), list(other["home"].iterdir())), ([".e2e-profile", "home", "user"], []))

    def test_the_library_allowance_is_one_exact_inbox_entry_of_one_exact_scenario(self):
        refused = lambda folder, name: [f"{folder}/{name}: not accepted on its own by the reader of its format"]
        with tempfile.TemporaryDirectory() as tmp:
            renamed = LIBRARY.parent / "inbox" / "guild-matrix-library.json"  # the real scenario, the same file under another name
            self.assertEqual(library_problems(LIBRARY, {"file": "inbox/other.json"}, "guild-matrix-library", "other.json", renamed), refused("guild-matrix-library", "other.json"))
            for folder, wanted in (("guild-matrix-library", []), ("case", refused("case", "guild-matrix-library.json"))):  # the whole folder elsewhere, renamed
                path = Path(shutil.copytree(LIBRARY.parent, Path(tmp) / "copies" / folder)) / "scenario.json"
                path.write_text(json.dumps(dict(engine.load_scenario(LIBRARY), id=folder)), encoding="utf-8")
                self.assertEqual(validate(path), wanted, folder)
            shutil.rmtree(path.parent.parent / "guild-matrix-library" / "library")  # the right folder and entry, but no library/ folder
            self.assertEqual(validate(path.parent.parent / "guild-matrix-library" / "scenario.json"), refused("guild-matrix-library", "guild-matrix-library.json"))
            entry = {"from": "tests/fixtures/e2e/guild-matrix-library/inbox/guild-matrix-library.json", "as": "guild-matrix-library.json"}
            path = scenario_copy(tmp, "case", inbox=engine.load_scenario(BASELINE)["inbox"] + [entry])  # the allowed file, listed by another scenario
            self.assertEqual(validate(path), refused("case", "guild-matrix-library.json"))

    def test_prepare_profile_never_empties_a_foreign_folder_and_one_gate_refuses_every_unsafe_path_before_any_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            (foreign := Path(tmp) / "foreign").mkdir()
            (foreign / "keep.txt").write_text("keep", encoding="utf-8")
            with self.assertRaises(ValueError):
                engine.prepare_profile(BASELINE, foreign)
            self.assertTrue((foreign / "keep.txt").is_file())
            profile = Path(tmp) / "profile"
            engine.prepare_profile(BASELINE, profile)
            (profile / "stray.txt").write_text("x", encoding="utf-8")
            engine.prepare_profile(BASELINE, profile)  # the marker allows a re-run
            self.assertFalse((profile / "stray.txt").exists())
            (outside := Path(tmp) / "outside.json").write_text("{}", encoding="utf-8")  # a real file outside the repo: never read
            unsafe = [{"from": f, "as": "x.json"} for f in (outside.as_posix(), "/etc/hosts", "../x.json", "a/../x.json", "C:/x.json", "C:x.json", "a\\x.json",
                      "\\\\host\\share\\x.json", "//host/share/x.json", "nul", "a/CON.json", "x.json.", "x.json ", "a//x.json", "./x.json", "", 7)]
            unsafe += [{"from": "README.md", "as": a} for a in ("../x.json", "a/b.json", "aux.json", 7)] + [{"file": f} for f in ("inbox/../x.json", "other/x.json", "inbox/a/b.json", "inbox", "/inbox/x.json", 7)]
            for index, entry in enumerate(unsafe):
                with self.subTest(entry=index):
                    path = scenario_copy(tmp, f"case{index}", inbox=[entry])
                    self.assertRaises(ValueError, engine.prepare_profile, path, Path(tmp) / "unsafe")
                    self.assertFalse((Path(tmp) / "unsafe").exists())
                    self.assertEqual(validate(path), [f"case{index}: The scenario lists an unsafe inbox path."])


class E2EEngineParityTests(unittest.TestCase):
    def test_the_engine_answers_exactly_like_the_readers_and_like_the_shipped_dispatcher(self):
        with tempfile.TemporaryDirectory() as tmp:
            profile, answers = Path(tmp) / "profile", {}
            with subprocess.Popen([sys.executable, "-B", str(ENGINE), "--scenario", str(BASELINE), "--profile", str(profile)],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8", cwd=ROOT) as process:
                for number, action in enumerate([*READERS, "no_such_action"], 1):
                    process.stdin.write(json.dumps({"id": number, "action": action, "payload": {}}) + "\n")
                    process.stdin.flush()
                    while (message := json.loads(process.stdout.readline())).get("id") != number:
                        self.assertEqual(message.get("event"), "progress")
                    answers[action] = message
                process.stdin.close()  # the bridge loop ends at end of input
                self.assertEqual(process.wait(timeout=60), 0)
            inbox = profile / "user" / "Downloads" / "Waypoint"
            for number, (action, reader) in enumerate(READERS.items(), 1):
                with self.subTest(action=action):
                    expected = json.loads(json.dumps(reader(inbox), ensure_ascii=False))
                    self.assertEqual(answers[action], {"id": number, "ok": True, "data": expected})
                    self.assertTrue(expected["found"])
            with self.assertRaises(Exception) as shipped:
                Desktop(str(Path(tmp) / "direct"), lambda value: None).request("no_such_action", {})
            self.assertEqual(answers["no_such_action"], {"id": 4, "ok": False, "error": str(shipped.exception)})

    def test_only_the_coach_today_chat_folder_is_signed_in_and_every_other_action_still_reaches_the_engine(self):
        today = FIXTURES / "coach-today-chat" / "scenario.json"
        self.assertIn(today, SCENARIOS)
        self.assertEqual(validate(today), [])
        source = ENGINE.read_text(encoding="utf-8")
        self.assertEqual(source.count('{"state": "signed_in"}'), 1)
        self.assertIn('parent.name == "coach-today-chat":', source.split('{"state": "signed_in"}')[0].splitlines()[-3])  # its guard, two lines above
        asks, said = "".join(json.dumps({"id": i, "action": a, "payload": {}}) + "\n" for i, a in enumerate(("coach_signin_status", "coach_signin_start"), 1)), {}
        for folder in ("coach-today-chat", "coach-signin", "coach-shared-log"):
            with self.subTest(folder), tempfile.TemporaryDirectory() as tmp:  # progress events carry no id
                out = subprocess.run([sys.executable, "-B", str(ENGINE), "--scenario", str(FIXTURES / folder / "scenario.json"), "--profile", str(Path(tmp) / "p")],
                                     input=asks, capture_output=True, text=True, encoding="utf-8", cwd=ROOT, timeout=60).stdout
                said[folder] = [m for m in map(json.loads, out.splitlines()) if "id" in m]
        self.assertEqual(said["coach-today-chat"], [{"id": 1, "ok": True, "data": {"state": "signed_in"}}, said["coach-shared-log"][1]])
        self.assertEqual(said["coach-signin"], [{"id": 1, "ok": True, "data": {"state": "signed_out"}}, said["coach-shared-log"][1]])  # its twin is not shadowed
        self.assertEqual([m["ok"] for m in said["coach-shared-log"]], [False, False])  # any other folder: the engine's own refusal

    def test_the_two_home_scenarios_move_a_synthetic_old_folder_inside_the_profile_only(self):
        import desktop_bridge
        for folder, want in (("home-moved", {"ok": True, "migration": {"status": "migrated", "files": 1}}),
                             ("home-stopped", {"ok": False, "error": desktop_bridge.STOPPED, "migration": {"status": "conflict", "files": 0}})):
            with self.subTest(folder), tempfile.TemporaryDirectory() as tmp:
                profile = Path(tmp) / "p"
                with subprocess.Popen([sys.executable, "-B", str(ENGINE), "--scenario", str(FIXTURES / folder / "scenario.json"), "--profile", str(profile)],
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8", cwd=ROOT) as process:
                    reply, _ = process.communicate(json.dumps({"id": 1, "action": "snapshot", "payload": {}}) + "\n", timeout=60)
                reply = json.loads(reply.splitlines()[-1])
                self.assertEqual({key: reply["data"]["migration"] if key == "migration" and reply["ok"] else reply[key] for key in want}, want)
                self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()), ["p"])  # nothing outside the profile
                self.assertEqual(sorted(p.name for p in (profile / "old-id").iterdir()), ["synthetic-note.txt", "writer.lock"])  # the old folder is only read
                self.assertEqual((profile / "home" / "synthetic-note.txt").is_file(), folder == "home-moved")


class E2EHygieneTests(unittest.TestCase):
    def test_the_tree_is_clean_and_the_scan_covers_this_file_with_no_exemption(self):
        self.assertTrue((ROOT / "docs" / "lanes" / "app" / "e2e-real-data-gate.md").is_file())
        self.assertIn(ROOT / "tests" / "test_e2e_gate.py", hygiene.__defaults__[1])
        self.assertEqual(hygiene(), [])
        with tempfile.TemporaryDirectory() as tmp:  # a copy of this file elsewhere: clean under every rule, and one added address is caught
            (copy := Path(tmp) / "test_e2e_gate.py").write_text(Path(__file__).read_text(encoding="utf-8") + "\n# someone" + "@" + "example.org\n", encoding="utf-8")
            self.assertEqual(hygiene(copy, extra=()), ["test_e2e_gate.py: an email address"])

    def test_each_rule_catches_its_samples_and_only_them_without_printing_the_text(self):
        skills = Path("baseline") / "inbox" / "profession-skills-2026-12-07.json"
        cases = [("Qwe" + "rty Sample", skills, "placeholder"), ("-- " + "empty", "notes.lua", "a Lua file"), ("Sample" + " = {", "sample.py", "SavedVariables table text")]
        cases += [(text, "notes.md", rule) for rule, _, caught, _ in RULES for text in caught]
        for index, (text, file, rule) in enumerate(cases):
            with self.subTest(case=index), tempfile.TemporaryDirectory() as tmp:
                copy = Path(shutil.copytree(FIXTURES, Path(tmp) / "e2e"))
                (copy / file).write_text((copy / file).read_text(encoding="utf-8").replace("Testi Ghost", text) if file == skills else text + "\n", encoding="utf-8")
                found = hygiene(copy, extra=())
                self.assertTrue(found and all(rule in line for line in found), found)  # its own rule fires, and no other
                self.assertNotIn(text, "\n".join(found))
        with tempfile.TemporaryDirectory() as tmp:  # every allowed text in one file: no rule fires
            (Path(tmp) / "notes.md").write_text("\n".join(text for *_, allowed in RULES for text in allowed), encoding="utf-8")
            self.assertEqual(hygiene(Path(tmp), extra=()), [])


class E2ESourceGuardTests(unittest.TestCase):
    def test_the_driver_has_no_fixed_sleep_or_browser_download_and_stubs_loudly(self):
        for path in (ROOT / "tests" / "e2e").glob("*.mjs"):
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("waitForTimeout", text, path.name)
            self.assertNotIn("playwright install", text, path.name)
        run = (ROOT / "tests" / "e2e" / "run.mjs").read_text(encoding="utf-8")
        for needle in ("import { checkPage, checkValue } from './assertions.mjs'", "for (const entry of spec.expect_values ?? [])", "count !== 1", "inputValue(", "'unstubbed command: '", "setFixedTime(", "'Pacific/Kiritimati'",
                       "page.addInitScript(tauriStub)", "fullPage: true", "report.json", "15_000", "30_000"):
            self.assertIn(needle, run)

    def test_the_coach_prompt_box_value_is_checked_by_the_gate(self):
        page = engine.load_scenario(FIXTURES / "coach-copy-prompt" / "scenario.json")["pages"][0]  # the lines TodayPage renders at the fixed clock
        self.assertEqual(page["expect_values"], [{"selector": "textarea[aria-label='Coach prompt']", "contains": [
            "Character: Testo Druid", "Gold: Unknown", "Source: your profession skills file, 3 h old."], "absent": ["Testa Shaman", "Testu Mage", "Testi Ghost"]}])
        page = engine.load_scenario(FIXTURES / "coach-context" / "scenario.json")["pages"][0]  # every section, as rendered: addons sorted by name, guild switch on
        self.assertEqual(page["expect_values"], [{"selector": "textarea[aria-label='Coach prompt']", "contains": [
            "Character: Testo Druid", "Professions: Tailoring 150", "Source: your profession skills file, 3 h old.",
            "Cooldowns: Unknown (your cooldowns file has nothing saved for this character).", "Source: your profession cooldowns file, 1 h old.",
            "Raid readiness: Unknown (your raid readiness file has nothing saved for this character).", "Source: your raid readiness file, 3 h old.",
            "Your addons:", "- GoldfixMaps: 2.1.0", "- GoldfixTimers: 1.4.2", "- TestBags: 3.0.1", "Source: your collection on this PC, age Unknown.",
            "Guild:", "Guild sharing: Not shared", "Your addon list: 3 addons on this PC",
            "Source: your guild sharing status, age Unknown, and your collection on this PC, age Unknown."],
            "absent": ["Testa Shaman", "Testi Ghost", "couldn't be read", "isn't loaded", ".json"]}])
        page = engine.load_scenario(FIXTURES / "coach-shared-log" / "scenario.json")["pages"][0]  # no library, so no game: the collection is not loaded, never empty
        self.assertEqual(page["expect_values"], [{"selector": "textarea[aria-label='Coach prompt']", "contains": [
            "Character: Testo Druid", "Professions: Tailoring 150", "Source: your profession skills file, 3 h old.",
            "Cooldowns: Unknown (your cooldowns file has nothing saved for this character).", "Source: your profession cooldowns file, 1 h old.",
            "Raid readiness: Unknown (your raid readiness file has nothing saved for this character).", "Source: your raid readiness file, 3 h old.",
            "Your addons: Unknown (your collection isn't loaded).", "Source: your collection on this PC (not loaded), age Unknown.",
            "Guild:", "Guild sharing: Not shared", "Your addon list: Unknown (your collection isn't loaded)",
            "Source: your guild sharing status, age Unknown, and your collection on this PC (not loaded), age Unknown."],
            "absent": ["Testa Shaman", "Testi Ghost", "couldn't be read", "none in your collection", "addons on this PC", ".json"]}])
        self.assertEqual([p.parent.name for p in SCENARIOS if any("expect_values" in pg for pg in engine.load_scenario(p)["pages"])],
                         ["coach-context", "coach-copy-prompt", "coach-shared-log"])

    def test_package_json_adds_one_script_and_one_exact_dependency(self):
        package = json.loads((ROOT / "tools" / "desktop" / "package.json").read_text(encoding="utf-8"))
        self.assertEqual(package["scripts"]["e2e"], "vite build --outDir ../../staging/e2e/dist --emptyOutDir && node ../../tests/e2e/run.mjs")
        version = package["devDependencies"]["playwright-core"]
        self.assertRegex(version, r"^\d+\.\d+\.\d+$")
        locked = json.loads((ROOT / "tools" / "desktop" / "package-lock.json").read_text(encoding="utf-8"))["packages"]["node_modules/playwright-core"]
        self.assertEqual((locked["version"], "hasInstallScript" in locked), (version, False))

    def test_windows_yml_runs_the_gate_inside_the_windows_job_in_order(self):
        text = (ROOT / ".github" / "workflows" / "windows.yml").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"(?m)^  ([A-Za-z0-9_-]+):\s*$", text.split("\njobs:\n", 1)[1]), ["windows", "nonadmin-spike"])
        job = text.split("\n  windows:\n", 1)[1].split("\n  nonadmin-spike:\n", 1)[0]
        marks = ["- name: Workflow and interface tests", "- name: Real-data end-to-end gate", "npm.cmd run e2e --prefix tools/desktop",
                 "if: always()", "name: Kitguide-e2e-screenshots", "path: staging/e2e/shots/*.png", "- name: Build Windows installer"]
        self.assertEqual([job.count(mark) for mark in marks], [1] * len(marks))
        self.assertEqual(sorted(marks, key=job.index), marks)

    @unittest.skipIf(shutil.which("node") is None, "node is not on PATH; CI installs it, the self-test runs there")
    def test_a_wrong_expectation_fails(self):
        result = subprocess.run(["node", str(ROOT / "tests" / "e2e" / "assertions.mjs"), "--self-test"], cwd=ROOT,
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipIf(shutil.which("node") is None, "node is not on PATH; CI installs it, the check runs there")
    def test_contains_and_rows_are_whole_lines_in_the_listed_order(self):
        top, druid, pole = engine.load_scenario(BASELINE)["pages"][0]["expect"]  # page text built from the baseline's own lines, then broken
        page = lambda e: "\n".join([e["block"][0], *e.get("contains", []), *("\t".join(row) for row in e.get("rows", [])), e["block"][1] or ""])
        swap = lambda e, key, a, b: dict(e, **{key: [e[key][b] if i == a else e[key][a] if i == b else x for i, x in enumerate(e[key])]})
        cases = [(page(top), top, False), (page(druid), druid, False), (page(druid).replace("Durability: Unknown.", "Durability: Unknown. Estimate only."), druid, True),
                 (page(swap(top, "rows", 1, 2)), top, True), (page(swap(top, "contains", 3, 4)), top, True)]  # an extra suffix, two runs, two Polestar lines
        polestar = "\n".join([pole["block"][0], *top["contains"][3:7], pole["block"][1]])  # the real Polestar lines under the baseline's forbidden-wording rule
        cases += [(polestar, pole, False)] + [(polestar.replace("core-a", f"core-a {bad}"), pole, True)
                                              for bad in ("Done", "DONE", "Remaining", "remaining", "\u2713", "\u2714", "\u2705", "3/4", "3 of 4")]
        script = (f"import {{ checkExpect }} from {json.dumps((ROOT / 'tests' / 'e2e' / 'assertions.mjs').as_uri())}; let s = ''; process.stdin.on('data', d => s += d)"
                  ".on('end', () => console.log(JSON.stringify(JSON.parse(s).map(([text, entry]) => checkExpect(text, entry).length > 0))));")
        result = subprocess.run(["node", "--input-type=module", "-e", script], input=json.dumps([case[:2] for case in cases]), cwd=ROOT,
                                capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(json.loads(result.stdout or "null"), [case[2] for case in cases], result.stderr)

    def test_the_driver_fails_a_mutated_scenario_naming_scenario_page_and_string(self):
        node, desktop = shutil.which("node"), ROOT / "tools" / "desktop"
        if node is None or not (desktop / "node_modules" / "playwright-core").is_dir():
            self.skipTest("node or playwright-core is missing (npm ci --prefix tools/desktop installs it; CI and the box have both)")
        if not (ROOT / "staging" / "e2e" / "dist" / "index.html").is_file():  # CI runs this suite before the e2e step builds
            subprocess.run([node, "node_modules/vite/bin/vite.js", "build", "--outDir", "../../staging/e2e/dist", "--emptyOutDir"],
                           cwd=desktop, check=True, capture_output=True, timeout=300)
        tmp = Path(tempfile.mkdtemp(prefix="mutated-", dir=ROOT / "staging"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        raid, wrong = engine.load_scenario(BASELINE)["pages"][0], "Bags: 30/68 free Saved 2026-11-23 02:53 CT"
        raid["expect"] = [dict(e, contains=[wrong if s.startswith("Bags: 29/68 free") else s for s in e.get("contains", [])]) for e in raid["expect"]]
        scenario = scenario_copy(tmp, "mutated", pages=[raid])
        env = dict(os.environ, E2E_PYTHON=sys.executable, **({"E2E_NO_SANDBOX": "1"} if os.name == "posix" and os.geteuid() == 0 else {}))
        result = subprocess.run([node, str(ROOT / "tests" / "e2e" / "run.mjs"), "--scenario", str(scenario), "--out", str(tmp / "out")],
                                cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", timeout=180)
        self.assertFalse(result.returncode == 2 and "Neither Chrome nor Edge" in result.stderr,
                         "no Chrome or Edge could be started: the gate is required, so this fails instead of skipping")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(f'FAIL mutated/raid: block ["Testa Shaman","Testo Druid"]: missing "{wrong}"', result.stdout)
        self.assertTrue((tmp / "out" / "shots" / "mutated-raid.png").is_file())


if __name__ == "__main__":
    unittest.main()
