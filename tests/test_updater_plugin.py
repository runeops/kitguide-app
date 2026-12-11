"""Updater plugin (unified rollout #2 part B): the App links tauri-plugin-updater with the default builder.
Read-only and offline: these tests read the repo files; nothing checks for updates or opens the network.
The plugin's default rule installs a release only when its version is newer, so a replayed or older signed release
is refused. That rule lives in the plugin; here we prove nothing overrides it. The real proof is the owner's N3."""
import json
from pathlib import Path
import re
import tomllib
import unittest

ROOT = Path(__file__).resolve().parents[1]
TAURI = ROOT / "tools" / "desktop" / "src-tauri"
REGISTRATION = ".plugin(tauri_plugin_updater::Builder::new().build())"


def text(name):
    return (TAURI / name).read_text(encoding="utf-8")


def rust_code(name):  # main.rs without // comments, so a commented-out line never counts
    return "\n".join(line.split("//")[0] if not line.strip().startswith("//") else "" for line in text(name).splitlines())


def no_duplicates(pairs):
    assert len(pairs) == len(dict(pairs)), [name for name, _ in pairs]
    return dict(pairs)


class CrateIsLinked(unittest.TestCase):
    def test_cargo_toml_adds_only_the_updater_plugin(self):
        dependencies = tomllib.loads(text("Cargo.toml"))["dependencies"]
        self.assertEqual(dependencies["tauri-plugin-updater"], "2")
        self.assertEqual(sorted(dependencies), ["serde", "serde_json", "tauri", "tauri-plugin-dialog",
                                                "tauri-plugin-opener", "tauri-plugin-single-instance",
                                                "tauri-plugin-updater", "url"])
        self.assertEqual(text("Cargo.toml").count("tauri-plugin-updater"), 1)

    def test_cargo_lock_resolves_it_once_for_the_app(self):
        packages = tomllib.loads(text("Cargo.lock"))["package"]
        updater = [p for p in packages if p["name"] == "tauri-plugin-updater"]
        self.assertEqual(len(updater), 1)
        self.assertTrue(updater[0]["version"].startswith("2."), updater[0]["version"])
        self.assertIn("registry+", updater[0]["source"])
        app = next(p for p in packages if p["name"] == "addonwell")
        self.assertIn("tauri-plugin-updater", app["dependencies"])


class PluginIsRegisteredWithTheDefaultRule(unittest.TestCase):
    def test_main_registers_the_plugin_once_with_the_other_plugins(self):
        code = rust_code("src/main.rs")
        self.assertEqual(code.count("tauri_plugin_updater"), 1)
        self.assertEqual(code.count(REGISTRATION), 1)
        main = code[code.index("fn main()"):]
        self.assertLess(main.index("tauri_plugin_opener::init()"), main.index(REGISTRATION))
        self.assertLess(main.index(REGISTRATION), main.index(".manage(Engine::new())"))

    def test_nothing_overrides_the_newer_only_rule_or_checks_at_startup(self):
        code = rust_code("src/main.rs")
        for forbidden in ("version_comparator", "UpdaterExt", ".updater(", "updater_builder", ".check(",
                          "download_and_install", "allow_downgrades"):
            self.assertNotIn(forbidden, code)

    def test_comment_lines_are_ignored(self):  # guards the helper: a commented-out copy never counts
        self.assertEqual(rust_code("src/main.rs").count("// Default builder"), 0)
        self.assertIn("// Default builder", text("src/main.rs"))


class ConfigAndCapabilityStayTight(unittest.TestCase):
    def test_the_capability_adds_only_updater_default(self):
        capability = json.loads(text("capabilities/main.json"), object_pairs_hook=no_duplicates)
        self.assertEqual(capability["permissions"], ["core:default", "updater:default"])
        self.assertEqual(sorted(capability), ["$schema", "description", "identifier", "permissions", "windows"])
        self.assertEqual((capability["identifier"], capability["windows"]), ("main-window", ["main"]))

    def test_the_config_keeps_https_signed_updates_only(self):
        config = json.loads(text("tauri.conf.json"))
        updater = config["plugins"]["updater"]
        self.assertEqual(sorted(updater), ["endpoints", "pubkey"])  # no dangerous*, allowDowngrades or windows args
        self.assertTrue(all(url.startswith("https://") for url in updater["endpoints"]), updater["endpoints"])
        raw = text("tauri.conf.json")
        for forbidden in ("createUpdaterArtifacts", "dangerous", "allowDowngrades", "allow-downgrades"):
            self.assertNotIn(forbidden, raw)
        self.assertEqual(config["identifier"], "io.addonwell.desktop")

    def test_the_webview_csp_is_unchanged(self):  # the plugin fetches from Rust; the webview gains no host
        csp = json.loads(text("tauri.conf.json"))["app"]["security"]["csp"]
        self.assertEqual(re.search(r"connect-src ([^;]*)", csp).group(1).split(), ["ipc:", "http://ipc.localhost"])


if __name__ == "__main__":
    unittest.main()
