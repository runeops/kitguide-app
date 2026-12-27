"""ChatGPT sign-in slice 3, the dark token store. Stdlib only: reads source files, runs nothing, opens no credential."""
from pathlib import Path
import json, re, tomllib, unittest

CRATE = Path(__file__).resolve().parents[1] / "tools/desktop/src-tauri"
read = lambda path: (CRATE / path).read_text(encoding="utf-8")  # noqa: E731
MODULE = read("src/coach_tokens.rs")
CODE = "\n".join(line.split("//")[0] for line in MODULE.splitlines())  # comments dropped
SIGNIN_CRATES = {"sha2": "0.10", "base64": "0.23", "getrandom": "0.3", "ring": "0.17", "rustls": {"version": "0.23", "default-features": False, "features": ["ring", "std"]}, "reqwest": {"version": "0.13", "default-features": False, "features": ["rustls-no-provider", "blocking"]}}  # slice 4
RENDERER_SEND = {"api.ts", "coachChatSend.ts", "coachChatSend.test.ts"}
HANDLERS = "request, choose_game, import_zip, resume_update, open_publisher, save_collection, read_collection, save_feature_plan, read_waypoint_file, check_for_update, install_update, retry_home_move"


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
        self.assertEqual(re.findall(r"(?m)^mod \w+;", main), ["mod coach_chat;", "mod coach_commands;", "mod coach_session;", "mod coach_signin;", "mod coach_tokens;", "mod coach_wire;"])
        self.assertEqual(main.count("coach_tokens"), 1)
        self.assertIn(f"tauri::generate_handler![{HANDLERS}]", main)
        for path in ("tauri.conf.json", "capabilities/main.json"):
            self.assertNotRegex(read(path).lower(), r"coach|keyring|credential", path)
        for path in (CRATE.parent / "src").rglob("*.ts*"):
            self.assertNotRegex(path.read_text(encoding="utf-8"), r"coach_tokens|TokenStore|keyring", path)

    def test_coach_chat_is_windows_only_reached_through_the_lease_and_sends_no_extra_fields(self):  # Ring 1 coach chat backend: coach_chat_send, dark from the UI
        main, raw, tests = read("src/main.rs"), read("src/coach_chat.rs"), read("src/test_coach_chat.rs")
        chat, commands = (re.sub(r"(?<!:)//.*", "", text) for text in (raw, read("src/coach_commands.rs")))  # comments dropped; the "//" in https:// stays
        self.assertEqual((main.count("#[cfg(windows)]\nmod coach_chat;\nmod coach_commands;\n"), re.findall(r"coach_chat\w*", main), main.count("#[tauri::command]")), (1, ["coach_chat", "coach_chat_send", "coach_chat_send", "coach_chat_models"], 12))
        self.assertEqual((re.findall(r"coach_chat\w*", commands), commands.count("Chat::openai().ask(&Leased(lease, &provider),"), commands.count("Chat::")), (["coach_chat", "coach_chat"], 1, 1))  # one call, through the lease
        for path in (CRATE.parent / "src").rglob("*.ts*"):  # the renderer names only the action, only in api.ts's union and its transport (and that transport's test)
            self.assertEqual(set(re.findall(r"coach_chat\w*", path.read_text(encoding="utf-8"))), {"coach_chat_send"} if path.name in RENDERER_SEND else set(), path)
        api = (CRATE.parent / "src/api.ts").read_text(encoding="utf-8")
        self.assertEqual((api.count("coach_chat_send"), re.findall(r"(?m)^export type Action = .*'coach_shared_log_view' \| 'coach_chat_send' \| 'coach_signin_status' .*'coach_signin_manage_usage';$", api) != []), (1, True))  # the sign-in guard's union tail stays last
        for banned in ("print!", "dbg!", "log::", "debug!", "info!", "warn!", "trace!", "panic!", "todo!", "unreachable!", ".unwrap()", ".expect(", "std::fs", "File", "tauri",
                       "Clone", "Display", "previous_response_id", "tools", "temperature", "top_p", "max_output_tokens", "metadata", "retry", "sleep", "secs(30)"):
            self.assertNotIn(banned, chat, banned)
        for part in ('const API: &str = "https://api.openai.com/v1";', "redirect(reqwest::redirect::Policy::none())", ".https_only(!cfg!(test))", ".connect_timeout(Duration::from_secs(10))",
                     "idle: Duration::from_secs(60), overall: Duration::from_secs(180)", "pub const MAX_INPUT_BYTES: usize = 16384;", "pub const MAX_ANSWER_BYTES: usize = 64 * 1024;",
                     "const MAX_ERROR_BYTES: u64 = 8 * 1024;", "rustls::crypto::ring::default_provider().install_default()", ".bearer_auth(access.expose())", 'format!("{}/models", self.base)', 'format!("{}/responses", self.base)',
                     'json!({"model": model, "instructions": instructions, "input": [{"role": "user", "content": input}], "store": false, "stream": true})',
                     "#[cfg(test)]\n    pub(crate) fn at(base: &str)", '#[cfg(test)]\n#[path = "test_coach_chat.rs"]\nmod tests;'):
            self.assertIn(part, chat, part)
        self.assertEqual((chat.count("Self { base:"), chat.count("self.post("), chat.count("access.token()?")), (2, 2, 3))  # one resend, after the one 401 refresh
        self.assertLess(chat.index("if instructions.len() + input.len() > MAX_INPUT_BYTES"), chat.index("let mut bearer = access.token()?"))  # size check before refresh
        for part in ("pub trait Access { fn token(&self) -> Result<AccessToken, ChatError>; fn current(&self) -> bool; }", "pub fn models(&self, access: &impl Access)", "pub fn ask(&self, access: &impl Access, ",
                     "lease.with(|store, client_id| token(store, p, client_id)).unwrap_or(Err(ChatError::SignedOut))", "fn current(&self) -> bool { self.0.current() }"):
            self.assertIn(part, chat, part)  # the seam: every refresh is one Lease::with step with the lease's client id; once the sign-in changed, SignedOut
        check = "if !live.current() { return Err(ChatError::SignedOut); }"
        self.assertEqual((chat.count(check), chat.count(".send()"), chat.count("token(store, p, client_id)"), chat.count("refresh(")), (2, 2, 1, 1))
        for send in ("fn list(", "fn post("):  # the send check, immediately before GET /v1/models and before each POST /v1/responses (the resend is the second post)
            body = chat[chat.index(send):]; between = body[body.index(check) + len(check):body.index(".send()")]
            self.assertTrue(body.index(check) < body.index(".send()") and ";" not in between and "?" not in between, send)
        self.assertTrue("Chat::openai" not in tests and "assert_eq!" not in tests and "api.openai.com" not in tests and "127.0.0.1" not in raw)  # tests use the local fake only
