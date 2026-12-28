"""Updater plugin (unified rollout #2 part B, #3 commands): the App links tauri-plugin-updater with the default builder.
Read-only and offline: these tests read the repo files; nothing checks for updates or opens the network.
The plugin's default rule installs a release only when its version is newer, so a replayed or older signed release
is refused. That rule lives in the plugin; here we prove nothing overrides it. The real proof is the owner's N3."""
import json
from pathlib import Path
import re
import sys
import tomllib
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from app_release import manifest_builder as mb  # noqa: E402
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


def fn_body(code, name):  # one top-level fn, from its name to its closing brace at column 0
    start = re.search(rf"\bfn {name}[(<]", code).start()
    return code[start:code.index("\n}\n", start)]


class PluginIsRegisteredWithTheDefaultRule(unittest.TestCase):
    def test_main_registers_the_plugin_once_with_the_other_plugins(self):
        code = rust_code("src/main.rs")
        self.assertEqual(code.count(REGISTRATION), 1)
        # #3 adds only the UpdaterExt import, the pending Update type and reply_of (the plugin's Result and its parse errors)
        self.assertEqual(code.split("mod tests {")[0].count("tauri_plugin_updater"), 5)
        self.assertEqual(code.count("use tauri_plugin_updater::Error::{Semver, Serialization};"), 1)
        self.assertEqual([fn_body(code, name).count("reply_of(app.updater()") for name in ("check_for_update", "install_update")], [1, 1])
        self.assertEqual(code.count("use tauri_plugin_updater::UpdaterExt;"), 1)
        main = fn_body(code, "main")
        self.assertLess(main.index("tauri_plugin_opener::init()"), main.index(REGISTRATION))
        self.assertLess(main.index(REGISTRATION), main.index(".manage(Engine::new())"))
        self.assertLess(main.index(".manage(Engine::new())"), main.index(".manage(UpdateState::new())"))

    def test_nothing_overrides_the_newer_only_rule(self):
        code = rust_code("src/main.rs")
        for forbidden in ("version_comparator", "updater_builder", "allow_downgrades", "allowDowngrades"):
            self.assertNotIn(forbidden, code)

    def test_step3_commands_are_registered_and_only_the_install_click_installs(self):
        code = rust_code("src/main.rs")
        handlers = re.search(r"generate_handler!\[([^\]]*)\]", code).group(1).replace(" ", "").split(",")
        self.assertEqual(handlers[-3:], ["check_for_update", "install_update", "retry_home_move"])
        for name in ("check_for_update", "install_update"):
            self.assertEqual(code.count(f"#[tauri::command]\nasync fn {name}(app: tauri::AppHandle)"), 1)
        check, install, main = (fn_body(code, name) for name in ("check_for_update", "install_update", "main"))
        self.assertEqual(code.count("download_and_install"), 0)  # Slice C: download, then install only under the bridge lock
        self.assertEqual([code.count(s) for s in (".download(", ".install(")], [install.count(s) for s in (".download(", ".install(")])
        self.assertEqual([install.count("update.download(|_, _| {}, || {}).await"), install.count("update.install(bytes)"), code.count(".install(")], [1, 1, 1])
        self.assertEqual((code.count(".updater()"), check.count(".updater()"), install.count(".updater()")), (2, 1, 1))
        self.assertEqual((code.count(".check()"), code.count("restart()"), install.count("app.restart()")), (2, 1, 1))
        for forbidden in (".updater(", ".check(", ".download(", ".install(", "restart"):  # no check or install at startup
            self.assertNotIn(forbidden, main)
        self.assertNotIn(".download(", check)
        order = ['claim_install(&state.installing).ok_or("An update install is already in progress.")?', "update.download(",
                 "install_unless_busy(&engine.bridge,", "update.install(bytes)", "app.restart()"]
        self.assertEqual([install.index(s) for s in order], sorted(install.index(s) for s in order))
        self.assertIn("impl Drop for InstallGuard<'_> { fn drop(&mut self) { self.0.store(false, Ordering::SeqCst); } }", code)

    def test_install_runs_only_under_the_held_bridge_lock_and_refuses_with_the_fixed_words(self):
        code, notice = rust_code("src/main.rs"), (ROOT / "tools/desktop/src/updateNotice.tsx").read_text(encoding="utf-8")
        words = "An addon update is still running. Wait for it to finish, then try Install update again."
        self.assertEqual((code.count(f'const BUSY_REFUSAL: &str = "{words}";'), notice.count(f"const BUSY_REFUSAL = '{words}';")), (1, 1))
        guard, install = fn_body(code, "install_unless_busy"), fn_body(code, "install_update")
        held = install[install.index("install_unless_busy(&engine.bridge,"):install.index("update.install(bytes)")]
        self.assertNotIn(".await", held)  # the std lock never spans an await
        self.assertEqual((guard.count("lock.lock().map_err(|_| BUSY_REFUSAL.to_owned())?"), code.split("mod tests {")[0].count("try_lock")), (1, 1))  # only the close guard
        self.assertLess(guard.index("if busy(&mut slot) { return Err(BUSY_REFUSAL.to_owned()); }"), guard.index("install()"))
        self.assertIn("matches!(bridge.child.try_wait(), Ok(Some(_))), bridge.update_active", install)  # exchange's exited rule, the close guard's flag
        self.assertEqual(fn_body(code, "addon_update_running").count("matches!(bridge, Some((false, true)))"), 1)

    def test_comment_lines_are_ignored(self):  # guards the helper: a commented-out copy never counts
        self.assertEqual(rust_code("src/main.rs").count("// Default builder"), 0)
        self.assertIn("// Default builder", text("src/main.rs"))

    def test_the_e2e_harness_stubs_every_command_the_notice_calls(self):  # an unstubbed one logs a console error on every page
        stub = (ROOT / "tests/e2e/run.mjs").read_text(encoding="utf-8").split("function tauriStub()")[1].split("\n}\n")[0]
        notice = (ROOT / "tools/desktop/src/updateNotice.tsx").read_text(encoding="utf-8")
        replies = {"check_for_update": "return null;", "install_update": "throw new Error('e2e: no install');"}  # silent, never installs
        self.assertEqual(sorted(re.findall(r"'(\w+)'", re.search(r"type Command = ([^;]+);", notice).group(1))), sorted(replies))
        for name, reply in replies.items():
            self.assertEqual((stub.count(f"'{name}'"), stub.count(f"if (cmd === '{name}') {reply}")), (1, 1), name)
            self.assertLess(stub.index(f"if (cmd === '{name}')"), stub.index("console.error('unstubbed command: '"), name)


class TheBuilderFitsTheNotice(unittest.TestCase):  # read-only: the notice's real values from its source, the builder's own rules
    def test_the_builder_writes_nothing_the_notice_refuses(self):
        notice = (ROOT / "tools/desktop/src/updateNotice.tsx").read_text(encoding="utf-8")
        cap = re.findall(r"^const NOTES_MAX = (\d+);", notice, re.M)
        js = {name: re.compile(body, re.ASCII) for name, body in re.findall(r"^const (CONTROL|VERSION|DATE) = /(.+?)/u?;", notice, re.M)}
        self.assertEqual((cap, sorted(js)), (["400"], ["CONTROL", "DATE", "VERSION"]))  # JS \d is ASCII, hence re.ASCII
        self.assertEqual((int(cap[0]), mb.MAX_NOTES), (400, 400))
        matched = [cp for cp in range(0x10000) if js["CONTROL"].search(chr(cp))]
        self.assertTrue({0x0, 0x9, 0x7f, 0x202e, 0xd800} <= set(matched) and 0xa not in matched)
        self.assertEqual([hex(cp) for cp in matched if not mb.NOTES_FORBIDDEN.search(chr(cp))], [])
        for value in ("0.0.0", "999999.999999.999999"):
            self.assertTrue(js["VERSION"].search(value) and mb._VERSION.fullmatch(value), value)
        for value in ("1000-01-01T00:00:00Z", "9999-12-31T23:59:59Z"):
            self.assertTrue(js["DATE"].search(value) and mb._is_utc_time(value), value)
        self.assertEqual((mb._VERSION.fullmatch("1000000.0.0"), mb._is_utc_time("0999-12-31T23:59:59Z")), (None, False))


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
