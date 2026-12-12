"""App ID migration slice 4 (the flip): the Tauri identifier moves from OLD to NEW and nothing else in the config
changes, so the next launch passes --migrate-from to the engine (data copied, never moved). Read only: temp folders and
a synthetic drive letter; no real Windows path, no process, never the updater key's value in a message."""
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import windows_acceptance as wa  # noqa: E402

NEW, OLD = "io.kitguide.desktop", "io.addonwell.desktop"
CONFIG = ROOT / "tools/desktop/src-tauri/tauri.conf.json"
# sha256 of tauri.conf.json at base 0d0144e (git show 0d0144e:tools/desktop/src-tauri/tauri.conf.json | sha256sum).
BASE_SHA256 = "1f6fae3370aec9dd77a484cd995e0348eb567fd022ca54a6888571c8a5d04877"


def text(relative):
    return (ROOT / relative).read_text(encoding="utf-8")  # universal newlines: a CRLF checkout reads the same


class FlipTests(unittest.TestCase):
    def test_identifier_is_new_and_the_rest_of_the_config_is_pinned(self):
        raw = CONFIG.read_text(encoding="utf-8")
        config = json.loads(raw)
        self.assertEqual(config["identifier"], NEW)
        self.assertEqual(raw.count(NEW), 1)
        self.assertNotIn(OLD, raw)
        # Put OLD back in the one value: every other byte (updater key and endpoints included) must equal base.
        restored = raw.replace(f'"identifier": "{NEW}"', f'"identifier": "{OLD}"')
        self.assertEqual(hashlib.sha256(restored.encode("utf-8")).hexdigest(), BASE_SHA256)
        self.assertEqual((config["productName"], config["version"]), ("Kitguide", "0.6.8"))
        self.assertEqual(config["bundle"]["windows"]["nsis"]["installMode"], "currentUser")
        self.assertEqual((list(config["plugins"]), sorted(config["plugins"]["updater"])), (["updater"], ["endpoints", "pubkey"]))
        for key in ("publisher", "createUpdaterArtifacts", "allowDowngrades", "installerArgs", "installerHooks"):
            self.assertNotIn(key, raw)

    def test_old_id_is_still_the_migration_source(self):
        new = json.loads(CONFIG.read_text(encoding="utf-8"))["identifier"]
        self.assertNotEqual(new, OLD)
        # The engine's migrator constant, read as text: only the bridge may import that module (its own guard test).
        defined = {path.name: re.findall(r'^OLD_APP_ID = "(.*)"$', path.read_text(encoding="utf-8"), re.M)
                   for path in (ROOT / "tools").glob("*.py")}
        self.assertEqual([values for values in defined.values() if values], [[OLD]])
        main = text("tools/desktop/src-tauri/src/main.rs")
        self.assertIn(f'const OLD_APP_ID: &str = "{OLD}";', main)
        self.assertIn("let old = home.parent()?.join(OLD_APP_ID);\n    (old != home).then_some(old)", main)
        self.assertIn('if let Some(old) = old_home(&home) { command.arg("--migrate-from").arg(old); }', main)
        home = PureWindowsPath("X:\\Scratch\\AppData\\Local") / new  # app_local_data_dir for NEW, mirrored old_home
        old = home.parent / OLD
        self.assertNotEqual(old, home)  # old_home is Some: --migrate-from is passed on first start
        self.assertEqual((old.parent, old.name), (home.parent, OLD))

    def test_acceptance_app_id_is_new_and_the_roots_stay_four(self):
        self.assertEqual(wa.APP_ID, NEW)
        self.assertIn(f'APP_ID = "{NEW}"\n', text("tools/windows_acceptance.py"))  # a literal, never read from the config
        self.assertEqual(wa.LEGACY_APP_IDS, (OLD,))
        self.assertEqual(len(wa.ROOT_LABELS), 4)
        roots = wa.record_roots({"local_data_path": "X:\\Scratch\\Local", "roaming_data_path": "X:\\Scratch\\Roaming"})
        self.assertEqual((roots["app_local"], roots["app_roaming"]), (f"X:\\Scratch\\Local\\{NEW}", f"X:\\Scratch\\Roaming\\{NEW}"))
        self.assertEqual(sorted(roots), sorted(wa.ROOT_LABELS))


class OldHomeScanTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="appid-flip-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.local, self.roaming = self.root / "Local", self.root / "Roaming"
        self.roots = {"app_local": str(self.local / NEW), "app_roaming": str(self.roaming / NEW),
                      "local_addonwell": str(self.local / "Kitguide"), "roaming_addonwell": str(self.roaming / "Kitguide")}

    def snapshot(self, folder):
        return sorted((str(p.relative_to(folder)), p.read_bytes() if p.is_file() else b"", p.stat().st_mtime_ns)
                      for p in folder.rglob("*"))

    def test_old_home_beside_new_is_inherited_state(self):
        self.assertEqual(wa.scan_inherited(self.roots, []), [])  # nothing at all: no finding
        (self.local / NEW).mkdir(parents=True)
        self.assertEqual(wa.scan_inherited(self.roots, []), ["file:app_local"])  # NEW alone: unchanged finding
        old = self.local / OLD
        (old / "changes").mkdir(parents=True)
        (old / "desktop.json").write_text("{}")
        before = self.snapshot(old)
        found = wa.scan_inherited(self.roots, [])
        self.assertEqual(found, ["file:app_local", "file:legacy_app_local", "file:legacy_app_local/changes",
                                 "file:legacy_app_local/desktop.json"])
        (self.roaming / OLD).mkdir(parents=True)  # roaming OLD without a roaming NEW, and empty: presence only
        self.assertEqual(wa.scan_inherited(self.roots, []), found + ["file:legacy_app_roaming"])
        self.assertEqual(self.snapshot(old), before)  # read only: names, bytes and times unchanged after two scans

    def test_an_old_home_that_is_a_file_or_unreadable_is_not_clean(self):
        self.roaming.mkdir()
        (self.roaming / OLD).write_text("x")
        self.assertEqual(wa.scan_inherited(self.roots, []), ["file:legacy_app_roaming"])
        real, blocked = os.lstat, str(self.local / OLD)
        with patch.object(wa.os, "lstat", side_effect=lambda p: (_ for _ in ()).throw(PermissionError()) if str(p) == blocked else real(p)):
            self.assertIn("file:legacy_app_local?unreadable", wa.scan_inherited(self.roots, []))


class DocsTests(unittest.TestCase):
    def test_docs_name_new_and_not_old_as_the_app_home(self):
        acceptance = text("docs/WINDOWS-ACCEPTANCE.md")
        for phrase in (f"The home is `<local data>\\{NEW}`.", f"`%LOCALAPPDATA%\\{NEW}` (the app home), `%APPDATA%\\{NEW}`,",
                       f"On a clean account a leftover `{OLD}`", "beside either app folder is inherited state too",
                       "`legacy_app_local` or `legacy_app_roaming`"):
            self.assertIn(phrase, acceptance)
        self.assertEqual(acceptance.count(OLD), 1)  # only as inherited state, never as the home
        runbook = text("docs/lanes/app/release-runbook.md")
        for phrase in ("it creates no release, tag or branch.", "you sign by hand.", "The app ID flip has landed",
                       "first signed release (N) may now follow", f"`%LOCALAPPDATA%\\{NEW}`",
                       f"a leftover `{OLD}` folder there is inherited state"):
            self.assertIn(phrase, runbook)
        self.assertNotIn("sign or publish a release before then.", runbook)
        self.assertIsNone(re.search(rf"{re.escape(OLD)}`? \(the app home\)", acceptance + runbook))


if __name__ == "__main__":
    unittest.main()
