"""WAY-51: the user-visible name is Kitguide (mark "K", no tagline); the KEEP identifiers are unchanged.
WAY-51b: internal names (comments, docstrings, thread names, the PowerShell namespace) say Kitguide too.

The KEEP list (AppData identifier, sidecar path, package names, header, exchange format names, schema ids and
hosts, on-disk marker files, ownership values, the helper id, environment variable names, lock-home folder,
temp-runtime match, historical Undo text) must stay bitwise the same until a deliberate migration or schema
bump changes them. These pins read the files that own each identifier, so a broad search-and-replace fails
here instead of in a user's AppData folder. Read only; no game folder is involved.
"""

import json
from pathlib import Path
import re
import sys
import tomllib
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import windows_acceptance as wa  # noqa: E402

DESKTOP = ROOT / "tools/desktop"
# The retired brand slogans and eyebrows. Page copy (the Updates heading and subtitle) is not branding.
TAGLINES = ("Know what’s changing", "Know what's changing", "Clear changes. Back to playing", "WELL KEPT",
            "Made for your next adventure", "WORLD OF WARCRAFT ADDONS", "WOW FOREVER ADDONS")


def text(relative):
    return (ROOT / relative).read_text(encoding="utf-8")


class KeepListTests(unittest.TestCase):
    def test_tauri_identifier_and_sidecar_path_are_unchanged(self):
        config = json.loads(text("tools/desktop/src-tauri/tauri.conf.json"))
        self.assertEqual(config["identifier"], "io.addonwell.desktop")
        self.assertEqual(config["bundle"]["externalBin"], ["binaries/addonwell-engine"])
        self.assertEqual(list(config["plugins"]), ["updater"])  # the pinned key and host are tests/test_updater_pin.py

    def test_package_names_are_unchanged(self):
        self.assertEqual(json.loads(text("tools/desktop/package.json"))["name"], "addonwell-desktop")
        lock = json.loads(text("tools/desktop/package-lock.json"))
        self.assertEqual((lock["name"], lock["packages"][""]["name"]), ("addonwell-desktop", "addonwell-desktop"))
        self.assertEqual(tomllib.loads(text("tools/desktop/src-tauri/Cargo.toml"))["package"]["name"], "addonwell")
        packages = tomllib.loads(text("tools/desktop/src-tauri/Cargo.lock"))["package"]
        self.assertIn("addonwell", {package["name"] for package in packages})
        self.assertNotIn("kitguide", {package["name"] for package in packages})

    def test_sidecar_lookup_header_and_export_suffix_are_unchanged(self):
        main = text("tools/desktop/src-tauri/src/main.rs")
        self.assertIn('join("addonwell-engine.exe")', main)
        self.assertIn('binaries/addonwell-engine-x86_64-pc-windows-msvc.exe', main)
        self.assertIn('set_file_name("My-addons.addonwell.json")', main)
        self.assertIn('"X-Addonwell-Source"', text("tools/steward_gui.py"))
        self.assertIn('"X-Addonwell-Source":source', text("tools/gui/app.js"))
        self.assertIn("--name addonwell-engine", text("tools/build_windows.ps1"))

    def test_exchange_format_names_are_unchanged(self):
        self.assertIn('"generated_by": "addonwell",', text("tools/feature_exchange.py"))
        fixture = json.loads(text("tests/fixtures/exchange/feature-owner-map.json"))
        self.assertEqual(fixture["generated_by"], "addonwell")
        schema = json.loads(text("contract/waypoint-v1/feature-owner-map.schema.json"))
        self.assertIn("addonwell", json.dumps(schema["properties"]["generated_by"]))
        self.assertIn('FORMAT = "addonwell-collection"', text("tools/collection_recipe.py"))

    def test_acceptance_schema_ids_scan_labels_and_app_id_are_unchanged(self):
        source = text("tools/windows_acceptance.py")
        for line in ('SCHEMA = "addonwell-windows-acceptance/1"', 'EVIDENCE_SCHEMA = "addonwell-windows-acceptance-evidence/1"',
                     'IDENTITY_SCHEMA = "addonwell-windows-builder-identity/1"',
                     'VERDICT_SCHEMA = "addonwell-windows-acceptance-verdict/1"', 'APP_ID = "io.addonwell.desktop"',
                     'ROOT_LABELS = ("app_local", "app_roaming", "local_addonwell", "roaming_addonwell")'):
            self.assertIn(line, source)

    def test_on_disk_names_are_unchanged(self):
        library = text("tools/portable_steward/library.py")
        self.assertIn('"Addonwell-installation-locks"', library)
        self.assertIn('WORKSPACE_MARKER = "addonwell-workspace.json"', library)
        self.assertIn('STORAGE_KEYS = { density: \'addonwell.rowDensity\', hidden: \'addonwell.hiddenColumns\' }',
                      text("tools/desktop/src/libraryView.ts"))
        replacement = text("tools/replacement_transaction.py")
        self.assertIn('WORK_MARKER = "addonwell-replacement-work.json"', replacement)
        self.assertIn('"owner": "Addonwell replacement harness"', replacement)  # read back by _owned
        self.assertIn('download="My collection.addonwell.json"', text("tools/gui/app.js"))

    def test_native_writer_value_is_unchanged(self):
        self.assertIn('if owner == "addonwell:native":', text("tools/gui/update_plan.py"))
        store = text("tools/project_store.py")
        self.assertIn('installation_writer="addonwell:native"', store)
        self.assertIn('managed_by="addonwell:native"', store)
        workflow = text("tools/workflow_project.py")
        self.assertIn('"installation_writer": "addonwell:native"', workflow)
        self.assertIn('installation_writer="addonwell:native"', workflow)

    def test_firefox_helper_id_is_unchanged(self):
        self.assertEqual(text("tools/portable_steward/publisher_browser.py").count('"addonwell-publisher@local.invalid"'), 2)

    def test_acceptance_schema_hosts_are_unchanged(self):
        ids = {"windows-acceptance-receipt": "https://addonwell.invalid/schemas/windows-acceptance-1.json",
               "windows-acceptance-evidence": "https://addonwell.invalid/schemas/windows-acceptance-evidence-1.json"}
        self.assertEqual((wa.json_schema()["$id"], wa.evidence_json_schema()["$id"]), tuple(ids.values()))
        for name, schema_id in ids.items():
            self.assertEqual(json.loads(text(f"docs/acceptance/{name}.schema.json"))["$id"], schema_id)
        self.assertEqual(json.loads(text("docs/acceptance/windows-acceptance-receipt.schema.json"))["properties"]["schema"],
                         {"const": "addonwell-windows-acceptance/1"})

    def test_environment_variable_names_are_unchanged(self):
        for path in ("tools/steward.py", "tools/launch_brief.py", "tools/harness_state.py", "tools/ui_evidence.py"):
            self.assertIn('os.environ["ADDONWELL_STEWARD_ROOT"]', text(path), path)
        self.assertEqual(text("tools/steward_gui.py").count('os.environ["ADDONWELL_STEWARD_ROOT"] = '), 2)
        platform = text("tools/portable_steward/platform.py")
        self.assertIn("ADDONWELL_LAUNCHER=str(path)", platform)
        self.assertIn("ADDONWELL_LAUNCHER=str(executable),", platform)
        self.assertIn("ADDONWELL_GAME_EXE=str(game_executable(game))", platform)
        play = text("tools/portable_steward/battle_net_play.ps1")
        self.assertIn("$launcher = Get-Spellings $env:ADDONWELL_LAUNCHER", play)
        self.assertIn("$game = Get-Spellings $env:ADDONWELL_GAME_EXE", play)

    def test_leftover_addonwell_temp_runtimes_and_install_folder_still_count(self):
        for name in ("addonwell-recipient-q9", "Addonwell-x", "kitguide-recipient-q9", "rust_mozprofileA", "forever-update-check-1"):
            self.assertTrue(wa.RUNTIME_TEMP.match(name), name)
        self.assertFalse(wa.RUNTIME_TEMP.match("unrelated-addonwell-x"))
        self.assertEqual((wa.PRODUCT_INSTALL, wa.LEGACY_INSTALLS), ("Kitguide", ("Addonwell",)))

    def test_historical_undo_text_names_the_older_addonwell(self):
        library = text("tools/portable_steward/library.py")
        self.assertIn('"This change was recorded by an older Addonwell without a fingerprint, so it cannot be undone. "', library)
        self.assertIn('"This change has no fingerprint in the Undo history: it was recorded by an older Addonwell "', library)


class KitguideNameTests(unittest.TestCase):
    def test_window_installer_and_page_titles_are_kitguide(self):
        config = json.loads(text("tools/desktop/src-tauri/tauri.conf.json"))
        self.assertEqual(config["productName"], "Kitguide")
        self.assertEqual([window["title"] for window in config["app"]["windows"]], ["Kitguide"])
        self.assertEqual(config["bundle"]["shortDescription"], "Kitguide")
        self.assertEqual(tomllib.loads(text("tools/desktop/src-tauri/Cargo.toml"))["package"]["description"], "Kitguide")
        self.assertIn("<title>Kitguide</title>", text("tools/desktop/index.html"))
        self.assertIn("<title>Kitguide</title>", text("tools/gui/index.html"))

    def test_artifact_and_installer_names_are_kitguide(self):
        workflow = text(".github/workflows/windows.yml")
        self.assertIn("name: Kitguide-Windows-preview", workflow)
        self.assertIn("dist/Kitguide-*-Windows-Preview-setup.exe", workflow)
        self.assertIn('"dist/Kitguide-$previewVersion-Windows-Preview-setup.exe"', text("tools/build_windows.ps1"))

    def test_brand_is_the_name_and_mark_k_without_a_tagline(self):
        app = text("tools/desktop/src/App.tsx")
        brand = re.search(r'<a [^>]*className="brand".*?</a>', app).group(0)
        self.assertIn('aria-label="Kitguide home"', brand)
        self.assertIn('<span className="brand-mark">K</span><span>Kitguide</span>', brand)
        self.assertNotIn("<small>", brand)
        footer = re.search(r"<footer>.*?</footer>", app).group(0)
        self.assertEqual(footer, "<footer><small>Kitguide{data?.version ? ` ${data.version}` : ''} · Windows preview</small></footer>")
        gui = text("tools/gui/index.html")
        legacy = re.search(r'<a class="brand".*?</a>', gui, re.DOTALL).group(0)
        self.assertIn('aria-label="Kitguide home"', legacy)
        self.assertIn('<path d="M18 17v21M31 17 18 29M22 26l10 12"/></svg>', legacy)  # the crest draws "K"
        self.assertNotIn("M17 38V17h16M17 26h12", legacy)  # the earlier crest letter
        self.assertNotIn("<small>", legacy)
        for path in ("tools/desktop/src/App.tsx", "tools/gui/index.html", "tools/desktop/src-tauri/tauri.conf.json",
                     "tools/desktop/src-tauri/Cargo.toml", "README.md"):
            for slogan in TAGLINES:
                self.assertNotIn(slogan.lower(), text(path).lower(), (path, slogan))

    def test_no_addonwell_brand_is_left_in_the_desktop_interface(self):
        """Every remaining "Addonwell" in the desktop UI source is a KEEP identifier or a code comment."""
        for path in sorted((DESKTOP / "src").glob("*.ts*")):
            if ".test." in path.name:
                continue
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                code = line.split("//", 1)[0] if not line.lstrip().startswith("//") else ""
                code = code.replace("addonwell.rowDensity", "").replace("addonwell.hiddenColumns", "")
                self.assertNotIn("addonwell", code.lower(), f"{path.name}:{number}")



class KitguideInternalNameTests(unittest.TestCase):
    """WAY-51b: names a developer, a thread list or a schema reader sees say Kitguide when they mean the product."""

    # Files whose every product mention was renamed; none of them owns a KEEP string spelled "Addonwell".
    RENAMED = ("tools/addon_workflow.py", "tools/check_updates.py", "tools/desktop_bridge.py", "tools/feature_exchange.py",
               "tools/public_summary.py", "tools/size_policy.py", "tools/workflow_project.py",
               "tools/portable_steward/battle_net_play.ps1", "tools/portable_steward/change_history.py",
               "tools/portable_steward/desktop_updates.py", "tools/portable_steward/downloads_pickup.py",
               "tools/portable_steward/issues.py", "tools/portable_steward/storage.py",
               "tools/portable_steward/storage_summary.py", "tools/desktop/src-tauri/capabilities/main.json",
               "tools/desktop/src-tauri/src/main.rs", "tools/desktop/src/api.ts", "tools/desktop/src/jobPolling.ts",
               "tools/desktop/src/jobResults.ts")

    def test_renamed_files_say_kitguide(self):
        for path in self.RENAMED:
            self.assertNotIn("Addonwell", text(path), path)  # case-sensitive: ADDONWELL_* and addonwell-* are KEEP

    def test_thread_names_and_powershell_namespace_are_kitguide(self):
        bridge = text("tools/desktop_bridge.py")
        self.assertIn('Thread(target=work, name="Kitguide optional brief", daemon=True)', bridge)
        self.assertIn('Thread(target=work, name=f"Kitguide {action}")', bridge)
        play = text("tools/portable_steward/battle_net_play.ps1")
        self.assertIn("Add-Type -Namespace Kitguide -Name PathNames -MemberDefinition", play)
        self.assertIn("[Kitguide.PathNames]::GetLongPathName(", play)

    def test_capability_and_test_only_temp_names_are_kitguide(self):
        capability = json.loads(text("tools/desktop/src-tauri/capabilities/main.json"))
        self.assertEqual(capability["description"], "Local Kitguide interface; no frontend filesystem or shell access.")
        self.assertIn('format!("kitguide-export-test-{}"', text("tools/desktop/src-tauri/src/main.rs"))
        self.assertIn('tempfile.TemporaryDirectory(prefix="kitguide-recipient-")', text("tests/windows_recipient_acceptance.py"))

    def test_acceptance_titles_and_runbook_name_kitguide(self):
        titles = (wa.json_schema()["title"], wa.evidence_json_schema()["title"])
        self.assertEqual(titles, ("Kitguide Windows recipient acceptance receipt",
                                  "Kitguide Windows acceptance JSON evidence artifact"))
        runbook = text("docs/WINDOWS-ACCEPTANCE.md")
        for phrase in ("`%LOCALAPPDATA%\\Kitguide` and `%APPDATA%\\Kitguide`", "**before Kitguide is installed**",
                       "writes to `%LOCALAPPDATA%\\Kitguide`", "**Harness, before installing Kitguide.**",
                       "**Journey.** Install Kitguide", "A leftover `%LOCALAPPDATA%\\Addonwell` or",
                       "`legacy_local_addonwell`", "`legacy_roaming_addonwell`"):
            self.assertIn(phrase, runbook)
        self.assertNotIn("before installing Addonwell", runbook)
        self.assertNotIn("Install Addonwell", runbook)


if __name__ == "__main__":
    unittest.main()
