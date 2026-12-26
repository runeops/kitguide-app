"""ChatGPT sign-in slice 3, the dark token store. Stdlib only: reads source files, runs nothing, opens no credential."""
from pathlib import Path
import json, re, tomllib, unittest

CRATE = Path(__file__).resolve().parents[1] / "tools/desktop/src-tauri"
read = lambda path: (CRATE / path).read_text(encoding="utf-8")  # noqa: E731
MODULE = read("src/coach_tokens.rs")
CODE = "\n".join(line.split("//")[0] for line in MODULE.splitlines())  # comments dropped
SIGNIN_CRATES = {"sha2": "0.10", "base64": "0.23", "getrandom": "0.3", "ring": "0.17", "rustls": {"version": "0.23", "default-features": False, "features": ["ring", "std"]}, "reqwest": {"version": "0.13", "default-features": False, "features": ["rustls-no-provider", "blocking"]}}  # slice 4
HANDLERS = "request, choose_game, import_zip, resume_update, open_publisher, save_collection, read_collection, save_feature_plan, read_waypoint_file, retry_home_move"


class TokenStoreSource(unittest.TestCase):
    def test_no_leak_path_and_the_name_and_limit(self):
        self.assertTrue(MODULE.startswith("#![allow(dead_code)]") and "slice 5a" in MODULE.splitlines()[0])
        for banned in ("println!", "print!", "dbg!", "log::", "debug!", "info!", "warn!", "error!", "trace!", "panic!",
                       "todo!", "unreachable!", ".unwrap()", ".expect(", "format!", "std::fs", "File", "tauri", "serde",
                       "localStorage", "Clone", "Display"):
            self.assertNotIn(banned, CODE, banned)
        self.assertEqual(re.findall(r"write\w*\([^)]*\"[^\"]*\"", CODE), ['write_str("RefreshToken(<redacted>)"'])
        self.assertIn('#[cfg(test)]\n#[path = "test_coach_tokens.rs"]\nmod tests;', MODULE)
        self.assertIn('pub const CREDENTIAL_NAME: &str = "Kitguide ChatGPT sign-in";', CODE)
        for part in (json.loads(read("tauri.conf.json"))["identifier"], "addonwell", "io.", "desktop"):
            self.assertNotIn(part, "kitguide chatgpt sign-in")
        self.assertIn("pub const MAX_SECRET_BYTES: usize = 2400;", CODE)

    def test_the_keyring_crates_live_only_in_the_windows_part(self):
        head, windows = CODE.split("#[cfg(windows)]", 1)
        self.assertNotRegex(head, r"keyring|windows_native")
        items = re.findall(r"(?m)^(.*)\n(?:pub )?(?:struct|impl|fn|use|mod|static|const)\b", "#[cfg(windows)]" + windows.split("#[cfg(test)]")[0])
        self.assertEqual(set(items), {"#[cfg(windows)]"})
        cargo = tomllib.loads(read("Cargo.toml"))
        self.assertEqual(cargo["target"], {"cfg(windows)": {"dependencies": {"keyring-core": "1", "windows-native-keyring-store": "1", **SIGNIN_CRATES}}})
        self.assertEqual(len(re.findall(r"(?m)^\s*\S*keyring\S*\s*=", read("Cargo.toml"))), 2)  # so no `keyring =` either
        lock = {p["name"]: p["version"] for p in tomllib.loads(read("Cargo.lock"))["package"] if "keyring" in p["name"]}
        self.assertEqual(lock, {"keyring-core": "1.1.0", "windows-native-keyring-store": "1.1.0"})

    def test_the_credential_is_created_local_to_this_pc_not_roaming(self):  # library default is Enterprise (may roam)
        windows = CODE.split("#[cfg(windows)]", 1)[1].split("#[cfg(test)]")[0]
        self.assertNotRegex(windows, r"Entry::new\s*\(")
        self.assertRegex(windows, r'keyring_core::Entry::new_with_modifiers\(\s*CREDENTIAL_NAME,\s*"refresh token",\s*'
                                  r'&std::collections::HashMap::from\(\[\("persistence", "local"\)\]\)\s*\)')
        self.assertEqual(re.findall(r"Entry::new\w*", CODE), ["Entry::new_with_modifiers"])

    def test_main_rs_only_declares_the_module_and_nothing_calls_it(self):
        main = read("src/main.rs")
        self.assertEqual(re.findall(r"(?m)^mod \w+;", main), ["mod coach_chat;", "mod coach_commands;", "mod coach_signin;", "mod coach_tokens;"])
        self.assertEqual(main.count("coach_tokens"), 1)
        self.assertIn(f"tauri::generate_handler![{HANDLERS}]", main)
        for path in ("tauri.conf.json", "capabilities/main.json"):
            self.assertNotRegex(read(path).lower(), r"coach|keyring|credential", path)
        for path in (CRATE.parent / "src").rglob("*.ts*"):
            self.assertNotRegex(path.read_text(encoding="utf-8"), r"coach_tokens|TokenStore|keyring", path)

    def test_coach_chat_is_windows_only_wired_through_request_and_sends_no_extra_fields(self):  # Ring 1 coach chat backend: coach_chat_send only
        main, raw, tests = read("src/main.rs"), read("src/coach_chat.rs"), read("src/test_coach_chat.rs")
        chat = re.sub(r"(?<!:)//.*", "", raw)  # comments dropped; the "//" in https:// stays
        self.assertEqual((main.count("#[cfg(windows)]\nmod coach_chat;\nmod coach_commands;\n"), len(re.findall(r"\bcoach_chat\b", main)), main.count("#[tauri::command]")), (1, 1, 10))
        commands = re.sub(r"(?<!:)//.*", "", read("src/coach_commands.rs"))  # only the Windows-only import and the one ask, both behind cfg(windows)
        self.assertEqual((re.findall(r"(?m)^.*\bcoach_chat::.*$", commands), commands.count("Chat::openai().ask("), commands.count("#[cfg(windows)] pub fn chat(app")), (["#[cfg(windows)] use crate::coach_chat::{Chat, ChatError};"], 1, 1))
        for path in (CRATE.parent / "src").rglob("*.ts*"):
            self.assertNotIn("coach_chat", path.read_text(encoding="utf-8"), path)
        for banned in ("print!", "dbg!", "log::", "debug!", "info!", "warn!", "trace!", "panic!", "todo!", "unreachable!", ".unwrap()", ".expect(", "std::fs", "File", "tauri",
                       "Clone", "Display", "previous_response_id", "tools", "temperature", "top_p", "max_output_tokens", "metadata", "retry", "sleep", "secs(30)"):
            self.assertNotIn(banned, chat, banned)
        for part in ('const API: &str = "https://api.openai.com/v1";', "redirect(reqwest::redirect::Policy::none())", ".https_only(!cfg!(test))", ".connect_timeout(Duration::from_secs(10))",
                     "idle: Duration::from_secs(60), overall: Duration::from_secs(180)", "pub const MAX_INPUT_BYTES: usize = 16384;", "pub const MAX_ANSWER_BYTES: usize = 64 * 1024;",
                     "const MAX_ERROR_BYTES: u64 = 8 * 1024;", "rustls::crypto::ring::default_provider().install_default()", ".bearer_auth(access.expose())", 'format!("{}/models", self.base)', 'format!("{}/responses", self.base)',
                     'json!({"model": model, "instructions": instructions, "input": [{"role": "user", "content": input}], "store": false, "stream": true})',
                     "#[cfg(test)]\n    pub(crate) fn at(base: &str)", '#[cfg(test)]\n#[path = "test_coach_chat.rs"]\nmod tests;'):
            self.assertIn(part, chat, part)
        self.assertEqual((chat.count("Self { base:"), chat.count("self.post("), chat.count("token(store, p, client_id)?")), (2, 2, 3))  # one resend, after the one 401 refresh
        self.assertLess(chat.index("if instructions.len() + input.len() > MAX_INPUT_BYTES"), chat.index("let mut access = token("))  # size check before refresh
        self.assertTrue("Chat::openai" not in tests and "assert_eq!" not in tests and "api.openai.com" not in tests and "127.0.0.1" not in raw)  # tests use the local fake only
