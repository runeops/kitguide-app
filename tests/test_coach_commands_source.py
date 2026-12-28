"""ChatGPT sign-in slice 5a, the coach_signin_* actions answered in Rust. Stdlib only: reads source files, runs nothing."""
from pathlib import Path
import re, unittest
SRC = Path(__file__).resolve().parents[1] / "tools/desktop/src-tauri/src"
MODULE, TESTS, MAIN, SIGNIN = ((SRC / name).read_text(encoding="utf-8") for name in ("coach_commands.rs", "test_coach_commands.rs", "main.rs", "coach_signin.rs"))
CODE = re.sub(r"(?<!:)//.*", "", MODULE)  # comments dropped; the "//" in https:// stays
NAMES = ["coach_signin_status", "coach_signin_start", "coach_signin_disconnect", "coach_signin_manage_usage"]

class SignInCommandsSource(unittest.TestCase):
    def test_the_four_actions_are_answered_in_request_before_the_engine(self):
        for name in NAMES:
            variant = "".join(part.title() for part in name.split("_"))
            self.assertEqual((len(re.findall(rf"\b{variant}\b", MAIN)), MAIN.count(f'Self::{variant} => "{name}"')), (2, 1))
        body = MAIN[MAIN.index("async fn request("):MAIN.index("async fn choose_game(")]
        self.assertLess(body.index("coach_commands::handle(&app, action.name())"), body.index("exchange_with_code(&app, action.name(), payload)"))
        self.assertIn("pub const ACTIONS: [&str; 4] = [" + ", ".join(f'"{n}"' for n in NAMES) + "];", CODE)
        self.assertTrue("-> Option<Result<Value, &'static str>>" in CODE and "payload" not in CODE and MAIN.count("#[tauri::command]") == 12)  # fixed texts by type; no new command
    def test_coach_chat_send_is_answered_in_request_before_the_sign_in_actions_and_the_engine(self):
        self.assertEqual((len(re.findall(r"\bCoachChatSend\b", MAIN)), MAIN.count('Self::CoachChatSend => "coach_chat_send"')), (4, 1))  # enum, name, route, and the test's rejected spelling
        body = MAIN[MAIN.index("async fn request("):MAIN.index("async fn choose_game(")]
        route = "else if matches!(action, Action::CoachChatSend) { Ok(coach_commands::chat(&app, &payload)) } else {"
        self.assertTrue(body.index(route) < body.index("coach_commands::handle(&app, action.name())") < body.index("exchange_with_code(&app, action.name(), payload)"))
        self.assertTrue(MAIN.count("#[tauri::command]") == 12 and "coach_chat" not in CODE[CODE.index("pub const ACTIONS"):CODE.index("pub fn chat(")])  # not a sign-in action
    def test_windows_chat_reads_the_request_first_then_turns_through_the_lease_and_maps_four_outcomes(self):
        chat = CODE[CODE.index("#[cfg(windows)] pub fn chat("):CODE.index("struct Ids")]
        order = ["let ask = match ask_of(request) { Ok(ask) => ask, Err(reply) => return reply };", "(app.path().app_local_data_dir().ok(), CredentialManager::open().map(TokenStore::new).ok()) else { return refused(\"store\") };",
                 "turn(&ERA, &store, || read_ids(&dir).map(|ids| ids.map(|i| i.client_id)), |lease| Chat::openai().ask(&Leased(lease, &provider), ask.instructions, ask.input, ask.model))"]
        self.assertEqual([chat.index(part) for part in order], sorted(chat.index(part) for part in order))  # a bad request replies before any folder, store or network
        for part in ("Ok(Ok(answer)) => answered(&answer.text, &answer.model)", "Ok(Err(e)) => refused(e.category())", 'Err(Gate::SignedOut) => refused("signed_out")', 'Err(Gate::Store) => refused("store")',
                     "const _: () = assert!(MAX_ASK == coach_chat::MAX_INPUT_BYTES);", "#[cfg(windows)] pub fn chat(app: &tauri::AppHandle, request: &Value) -> Value {"):
            self.assertIn(part, chat, part)
        self.assertIn("#[cfg(not(windows))] pub fn chat(_: &tauri::AppHandle, _: &Value) -> Value { crate::coach_wire::windows_only() }", CODE)
        self.assertTrue(CODE.count("pub fn chat(") == 2 and "ERA." not in chat and ".with(" not in chat and "refresh(" not in chat)  # the lock only inside turn and Leased, never across a request
    def test_nothing_secret_can_print_and_only_two_fixed_hosts_open(self):
        for banned in ("print!", "dbg!", "log::", "panic!", "todo!", "unimplemented!", "unreachable!", ".unwrap()", ".expect(", ":?}", "{e}", "map_err(|e|", "e.to_string()"):
            self.assertNotIn(banned, CODE, banned)
        for banned in ("assert_eq!", "assert_ne!", "print!", "dbg!", ":?}", "{u}", "{url}", "{q"):
            self.assertNotIn(banned, TESTS, banned)  # a failing test never prints a URL, state, nonce, code or token
        for part in ('const USAGE: &str = "https://chatgpt.com/settings/usage";', "if !auth_url(&url) || open(&url).is_err()",
                     'u.scheme() == "https" && u.host_str() == Some("auth.openai.com") && u.username().is_empty() && u.password().is_none() && u.port().is_none()'):
            self.assertIn(part, CODE, part)
        self.assertEqual(re.findall(r"(?<![.:\w])open\(([^)]*)\)", CODE), ["USAGE", "&url"])  # the opener closure; File::open and .open(&temp) are files
        self.assertTrue(CODE.count("open_url(") == 1 and CODE.index("Attempt::begin(&host_id)") < CODE.index("open(&url)"))
    def test_the_id_file_is_atomic_never_follows_a_link_and_is_written_only_after_sign_in(self):
        for part in ("create_new(true)", "file.sync_all()", "fs::rename(&temp, &path)", "let _ = fs::remove_file(&temp);", "take(MAX_FILE + 1)", "const MAX_FILE: u64 = 4096;"):
            self.assertIn(part, CODE, part)
        self.assertEqual((CODE.count("fs::symlink_metadata("), CODE.count("write_ids(")), (3, 2))  # read, write, delete; the function and commit
        self.assertLess(CODE.index("finish(attempt, issued, &held)"), CODE.index("commit(dir, store, mine, &token, &ids)"))
        self.assertNotRegex(CODE, r"fs::write\(|File::create|token\.expose|access|IdToken")
    def test_revoke_and_the_windows_gate(self):
        self.assertIn('p.send("/api/accounts/oauth/revoke", Some(form(&[("token", token.expose()), ("token_type_hint", "refresh_token"), ("client_id", client_id)]))).map(|_| ())', SIGNIN)
        self.assertIn("let (credential, file) = (store.is_some_and(|s| s.disconnect().is_ok()), dir.is_some_and(|d| delete_ids(d).is_ok()));", CODE)
        for item in ("use {crate::coach_signin::", "fn answer(app", "fn new_host_id(", "fn start<", "fn disconnect<"):
            self.assertEqual((CODE.count(item), CODE.count("#[cfg(windows)] " + item)), (1, 1), item)
        self.assertTrue("#[cfg(not(windows))] fn answer" in CODE and '#[cfg(all(test, windows))]\n#[path = "test_coach_commands.rs"]\nmod tests;' in MODULE)
    def test_review_1_fixes(self):
        read = CODE[CODE.index("fn read_ids("):CODE.index("fn write_ids(")]  # an unreadable file is an error; the open follows no link
        for part in ("Err(e) if e.kind() != ErrorKind::NotFound => return Err(())", "#[cfg(windows)] options.custom_flags(0x0020_0000);", "if !file.metadata().map_err(|_| ())?.file_type().is_file() { return Ok(None); }"):
            self.assertIn(part, read, part)
        self.assertNotIn("File::open", CODE)
        self.assertIn('Some(_) if read_ids(dir).map_err(|()| READ)?.is_some() => "signed_in"', CODE)
        self.assertLess(CODE.index('if action == "coach_signin_disconnect"'), CODE.index("store.ok_or(STORE)?"))  # disconnect runs even without Credential Manager
        self.assertTrue("Err(if store.disconnect().is_ok() { SAVE } else { HALF })" in CODE and "let _ = store.disconnect()" not in CODE)
        commit, disconnect = CODE[CODE.index("fn commit<"):CODE.index("fn new_host_id(")], CODE[CODE.index("fn disconnect<"):]
        self.assertTrue(commit.index("ERA.replace(mine, ||") < commit.index("store.save(token)") < commit.index("}).unwrap_or(Err(STOPPED))"))
        self.assertTrue(disconnect.index("{ ERA.clear(|| -> Result<Value, &'static str> {") < disconnect.index("revoke(") and disconnect.rstrip().endswith("}) }\n#[cfg(all(test, windows))]\n#[path = \"test_coach_commands.rs\"]\nmod tests;"))
        self.assertTrue(CODE.index("let (_busy, mine) = (Busy, ERA.now());") < CODE.index("Attempt::begin(&host_id)") and "finish(attempt, issued, p, store" not in CODE)
