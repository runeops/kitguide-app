"""Real-data end-to-end gate: fixtures, engine parity, hygiene and wiring. The browser run is `npm run e2e --prefix tools/desktop`."""
import json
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
from raid_readiness_exchange import raid_readiness_view
from skills_exchange import skills_view

ENGINE = ROOT / "tests" / "e2e" / "engine.py"
sys.path.insert(0, str(ENGINE.parent))
import engine  # tests/e2e/engine.py
FIXTURES = ROOT / "tests" / "fixtures" / "e2e"
SCENARIOS = sorted(FIXTURES.glob("*/scenario.json"))
BASELINE = FIXTURES / "baseline" / "scenario.json"
READERS = {"raid_readiness_view": raid_readiness_view, "skills_view": skills_view, "cooldowns_view": cooldowns_view}
FORMATS = {"raid-readiness": raid_readiness_view, "profession-skills": skills_view, "profession-cooldowns": cooldowns_view}
KEYS, REAL_KEYS = {"id", "description", "provenance", "clock", "browser_timezone", "inbox", "pages"}, {"anonymized_by", "source_snapshot_date", "names"}
PAGE_KEYS, EXPECT_KEYS = {"id", "nav", "wait_for", "expect"}, {"block", "contains", "rows", "from", "absent", "absent_regex", "trace"}
PLACEHOLDER = re.compile(r"^(Goldfix|Test[a-z]*)( [A-Za-z]+)?$")
RULES = {"a user folder path": r"[A-Za-z]:[\\/]+Users[\\/]+(?!<)|/home/[a-z]", "the game folder": r"World of Warcraft|WTF[\\/]+Account",
         "SavedVariables table text": r"(?m)^[A-Za-z_]+\s*=\s*\{", "a player GUID": r"Player-[0-9]+-[0-9A-F]{8}",
         "an email address": r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "a host name": r"(?i)desktop-[a-z0-9]+"}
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
    check(all(set(item) in ({"from", "as"}, {"file"}) for item in doc.get("inbox", [None])), "inbox entry keys")
    pages = doc.get("pages") or [{}]
    check(len({page.get("id") for page in pages}) == len(pages), "page ids")
    for page in pages:
        check(PAGE_KEYS <= set(page) <= PAGE_KEYS | {"forbid_selectors"} and strs(page.get("forbid_selectors", [])), "page keys")
        for entry in page.get("expect", []):
            block = entry.get("block")
            check(set(entry) <= EXPECT_KEYS and isinstance(block, list) and len(block) == 2 and isinstance(block[0], str)
                  and isinstance(block[1], (str, type(None))), "expect block or keys")
            check(all(strs(entry.get(key, [])) for key in ("contains", "absent", "absent_regex", "trace")), "expect lists")
            check(isinstance(entry.get("rows", []), list) and all(strs(row) for row in entry.get("rows", [])), "expect rows")
    if real:
        check(isinstance(doc.get("anonymized_by"), str) and doc["anonymized_by"].strip(), "anonymized_by")
        check(isinstance(doc.get("source_snapshot_date"), str) and re.fullmatch(r"\d{4}-\d\d-\d\d", doc["source_snapshot_date"]), "date")
        check(strs(doc.get("names")) and doc["names"], "names")
    return found


def hygiene(fixtures=FIXTURES, extra=(ROOT / "tests" / "e2e", ROOT / "docs" / "lanes" / "app" / "e2e-real-data-gate.md")):
    """Public-repo scan. A message names the file and the rule, never the matched text."""
    found, label = [], lambda path: path.relative_to(ROOT).as_posix() if ROOT in path.parents else path.name
    def names(where, values):
        found.extend(f"{where}: name {i} is not a Goldfix or Test placeholder" for i, value in enumerate(values)
                     if not (isinstance(value, str) and PLACEHOLDER.match(value)))
    for path in sorted(fixtures.rglob("*.json")):
        doc = json.loads(path.read_text(encoding="utf-8"))
        names(label(path), names_in(path.read_text(encoding="utf-8")))
        if path.name != "scenario.json":
            continue
        names(f"{label(path)} names list", doc.get("names", []))
        for item in doc["inbox"]:
            source = ROOT / item["from"] if "from" in item else path.parent / item["file"]
            listed = names_in(source.read_text(encoding="utf-8"))
            names(label(source), listed)
            if doc.get("provenance") == "real-anonymized":
                found.extend(f"{label(source)}: name {i} is not on the names list" for i, name in enumerate(listed) if name not in doc["names"])
    for path in sorted(p for base in (fixtures, *extra) for p in ([base] if base.is_file() else base.rglob("*"))
                       if p.is_file() and "__pycache__" not in p.parts):
        if path.suffix.lower() == ".lua":
            found.append(f"{label(path)}: a Lua file")
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        found.extend(f"{label(path)}: {rule}" for rule, pattern in RULES.items() if re.search(pattern, text))
    return found


class E2EFixtureTests(unittest.TestCase):
    def test_every_scenario_is_well_formed_and_baseline_and_empty_ship(self):
        self.assertEqual([path.parent.name for path in SCENARIOS], ["baseline", "empty"])
        for path in SCENARIOS:  # real-anonymized scenarios arrive with a later fixture slice
            doc = engine.load_scenario(path)
            self.assertEqual((problems(doc, path.parent.name), doc["provenance"]), ([], "synthetic"), path.parent.name)

    def test_the_format_check_catches_each_rule(self):
        good = engine.load_scenario(BASELINE)
        real = dict(good, provenance="real-anonymized", anonymized_by="coach exporter", source_snapshot_date="2026-12-01", names=["Testa Shaman"])
        self.assertEqual(problems(real, "baseline"), [])
        bad = [dict(good, extra=1), dict(good, provenance="real"), dict(good, id="other"), dict(good, clock="2026-12-07 18:00"),
               dict(good, browser_timezone="America/Chicago"), dict(real, names=[]), {k: v for k, v in real.items() if k != "anonymized_by"},
               dict(good, inbox=[{"from": "x.json"}]), dict(good, pages=[good["pages"][0], good["pages"][0]]),
               dict(good, pages=[dict(good["pages"][0], wait=1)]), dict(good, pages=[dict(good["pages"][0], expect=[{"contains": ["x"]}])]),
               dict(good, pages=[dict(good["pages"][0], expect=[{"block": ["x", None], "rows": ["not a row"]}])])]
        for index, doc in enumerate(bad):
            with self.subTest(case=index):
                self.assertNotEqual(problems(doc, "baseline"), [])

    def test_inbox_files_are_copied_byte_for_byte_and_pass_their_real_readers(self):
        for path in SCENARIOS:
            with self.subTest(scenario=path.parent.name), tempfile.TemporaryDirectory() as tmp:
                inbox = engine.prepare_profile(path, Path(tmp) / "p")["inbox"]
                doc, formats = engine.load_scenario(path), set()
                for item in doc["inbox"]:
                    source = ROOT / item["from"] if "from" in item else path.parent / item["file"]
                    copy = inbox / (item.get("as") or source.name)
                    self.assertEqual(copy.read_bytes(), source.read_bytes())
                    formats.add(json.loads(copy.read_text(encoding="utf-8"))["format"])
                for name, reader in FORMATS.items():
                    view = reader(inbox)
                    self.assertEqual((view["found"], view["error"]), (name in formats, ""), name)
                for page in doc["pages"]:
                    for trace in (t for entry in page["expect"] for t in entry.get("trace", [])):
                        file, where, literal = re.fullmatch(r"([^#]+)#([^=]+)=(.+)", trace).groups()
                        self.assertEqual(reduce(lambda doc, key: doc[int(key)] if isinstance(doc, list) else doc[key], where.lstrip("/").split("/"),
                                                json.loads((inbox / file).read_text(encoding="utf-8"))), json.loads(literal), trace)

    def test_prepare_profile_never_empties_a_foreign_folder_and_refuses_unsafe_paths(self):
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
            for entry in ({"from": "contract/waypoint-v1/examples/raid-readiness.json", "as": "../x.json"}, {"from": "/etc/hosts", "as": "x.json"},
                          {"from": "../outside.json", "as": "x.json"}, {"from": "C:/x.json", "as": "x.json"}, {"file": "inbox/../x.json"},
                          {"file": "other/x.json"}, {"from": "contract/waypoint-v1/examples/raid-readiness.json", "as": "a/b.json"}):
                with self.subTest(entry=entry):
                    scenario = Path(tmp) / "scenario.json"
                    scenario.write_text(json.dumps({"inbox": [entry]}), encoding="utf-8")
                    with self.assertRaises(ValueError):
                        engine.prepare_profile(scenario, Path(tmp) / "unsafe")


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


class E2EHygieneTests(unittest.TestCase):
    def test_the_tree_is_clean(self):
        self.assertTrue((ROOT / "docs" / "lanes" / "app" / "e2e-real-data-gate.md").is_file())
        self.assertEqual(hygiene(), [])

    def test_each_rule_fires_on_a_temp_copy_without_printing_the_text(self):
        skills = Path("baseline") / "inbox" / "profession-skills-2026-12-07.json"
        cases = {"Qwerty Sample": skills, "C:\\Users\\example\\Downloads": "README.md", "-- empty": "notes.lua",
                 "Player-4395-0A1B2C3D": "README.md", "someone@example.org": "README.md", "Sample = {": "README.md"}
        for text, file in cases.items():
            with self.subTest(rule=file), tempfile.TemporaryDirectory() as tmp:
                copy = Path(tmp) / "e2e"
                shutil.copytree(FIXTURES, copy)
                target = copy / file
                body = target.read_text(encoding="utf-8") if target.exists() else ""
                target.write_text(body.replace("Testi Ghost", text) if file == skills else body + "\n" + text + "\n", encoding="utf-8")
                found = hygiene(copy, extra=())
                self.assertNotEqual(found, [])
                self.assertNotIn(text, "\n".join(found))


class E2ESourceGuardTests(unittest.TestCase):
    def test_the_driver_has_no_fixed_sleep_or_browser_download_and_stubs_loudly(self):
        for path in (ROOT / "tests" / "e2e").glob("*.mjs"):
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("waitForTimeout", text, path.name)
            self.assertNotIn("playwright install", text, path.name)
        run = (ROOT / "tests" / "e2e" / "run.mjs").read_text(encoding="utf-8")
        for needle in ("import { checkPage } from './assertions.mjs'", "'unstubbed command: '", "setFixedTime(", "'Pacific/Kiritimati'",
                       "page.addInitScript(tauriStub)", "fullPage: true", "report.json", "15_000", "30_000"):
            self.assertIn(needle, run)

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


if __name__ == "__main__":
    unittest.main()
