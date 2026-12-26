"""ChatGPT sign-in slice 5a, the coach_signin_* actions answered in Rust. Stdlib only: reads source files, runs nothing."""
from pathlib import Path
import re, unittest
SRC = Path(__file__).resolve().parents[1] / "tools/desktop/src-tauri/src"
MODULE, TESTS, MAIN, SIGNIN, CHAT_TESTS = ((SRC / name).read_text(encoding="utf-8") for name in ("coach_commands.rs", "test_coach_commands.rs", "main.rs", "coach_signin.rs", "test_coach_chat_command.rs"))
CODE = re.sub(r"(?<!:)//.*", "", MODULE)  # comments dropped; the "//" in https:// stays
NAMES = ["coach_signin_status", "coach_signin_start", "coach_signin_disconnect", "coach_signin_manage_usage"]

class SignInCommandsSource(unittest.TestCase):
    def test_the_four_actions_are_answered_in_request_before_the_engine(self):
        for name in NAMES:
            variant = "".join(part.title() for part in name.split("_"))
            self.assertEqual((len(re.findall(rf"\b{variant}\b", MAIN)), MAIN.count(f'Self::{variant} => "{name}"')), (2, 1))
        body = MAIN[MAIN.index("async fn request("):MAIN.index("async fn choose_game(")]
        self.assertLess(body.index("coach_commands::handle(&app, action.name())"), body.index("exchange_with_code(&app, action.name(), payload)"))
        self.assertLess(body.index("else if matches!(action, Action::CoachChatSend) { Ok(coach_commands::chat(&app, &payload)) } else {"), body.index("coach_commands::handle(&app, action.name())"))
        self.assertEqual((len(re.findall(r"\bCoachChatSend\b", MAIN)), MAIN.count('Self::CoachChatSend => "coach_chat_send"')), (4, 1))  # enum, name(), the request route, the test's rejected spelling
        self.assertIn("pub const ACTIONS: [&str; 4] = [" + ", ".join(f'"{n}"' for n in NAMES) + "];", CODE)
        self.assertTrue("-> Option<Result<Value, &'static str>>" in CODE and "payload" not in CODE and MAIN.count("#[tauri::command]") == 10)  # fixed texts by type; no new command
    def test_nothing_secret_can_print_and_only_two_fixed_hosts_open(self):
        for banned in ("print!", "dbg!", "log::", "panic!", "todo!", "unimplemented!", "unreachable!", ".unwrap()", ".expect(", ":?}", "{e}", "map_err(|e|", "e.to_string()"):
            self.assertNotIn(banned, CODE, banned)
        for banned in ("assert_eq!", "assert_ne!", "print!", "dbg!", ":?}", "{u}", "{url}", "{q"):
            self.assertNotIn(banned, TESTS + CHAT_TESTS, banned)  # a failing test never prints a URL, state, nonce, code, token or chat input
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
        for item in ("use {crate::coach_signin::", "use crate::coach_chat::", "pub fn chat(app", "fn chat_failed(", "fn answer(app", "fn new_host_id(", "fn start<", "fn disconnect<"):
            self.assertEqual((CODE.count(item), CODE.count("#[cfg(windows)] " + item)), (1, 1), item)
        self.assertTrue("#[cfg(not(windows))] fn answer" in CODE and '#[cfg(all(test, windows))]\n#[path = "test_coach_commands.rs"]\nmod tests;' in MODULE)
        self.assertIn("#[cfg(not(windows))] pub fn chat(_: &tauri::AppHandle, _: &Value) -> Value { windows_only() }", CODE)
        self.assertIn('failed("unsupported", "In-app Coach chat is available only on Windows.")', CODE)
        self.assertIn('#[cfg(test)]\n#[path = "test_coach_chat_command.rs"]\nmod chat_tests;', MODULE)  # the pure chat tests run on every platform
    def test_review_1_fixes(self):
        read = CODE[CODE.index("fn read_ids("):CODE.index("fn write_ids(")]  # an unreadable file is an error; the open follows no link
        for part in ("Err(e) if e.kind() != ErrorKind::NotFound => return Err(())", "#[cfg(windows)] options.custom_flags(0x0020_0000);", "if !file.metadata().map_err(|_| ())?.file_type().is_file() { return Ok(None); }"):
            self.assertIn(part, read, part)
        self.assertNotIn("File::open", CODE)
        self.assertIn('Some(_) if read_ids(dir).map_err(|()| READ)?.is_some() => "signed_in"', CODE)
        self.assertLess(CODE.index('if action == "coach_signin_disconnect"'), CODE.index("store.ok_or(STORE)?"))  # disconnect runs even without Credential Manager
        self.assertTrue("Err(if store.disconnect().is_ok() { SAVE } else { HALF })" in CODE and "let _ = store.disconnect()" not in CODE)
        commit, disconnect = CODE[CODE.index("fn commit<"):CODE.index("fn new_host_id(")], CODE[CODE.index("fn disconnect<"):]
        self.assertLess(commit.index("let now = epoch(); if *now != mine { return Err(STOPPED); }"), commit.index("store.save(token)"))
        self.assertLess(disconnect.index("let mut now = epoch(); *now = now.wrapping_add(1);"), disconnect.index("revoke("))
        self.assertTrue(CODE.index("let (_busy, mine) = (Busy, *epoch());") < CODE.index("Attempt::begin(&host_id)") and "finish(attempt, issued, p, store" not in CODE)
    def test_chat_send_replies_and_the_disconnect_race(self):
        for part in ('json!({"ok": true, "text": text, "answer": text, "model": model})', 'json!({"ok": false, "code": code, "error": error})', "const MAX_ASK: usize = 16384;",
                     "Chat::openai().ask(s, &Provider::openai(), id, ask.instructions, ask.input, ask.model)", "converse(&dir, credential, &EPOCH,", "Ok(Err(e)) => chat_failed(&e)"):
            self.assertIn(part, CODE, part)
        converse = CODE[CODE.index("fn converse<"):CODE.index("struct Ids")]  # the epoch is read, released, the call runs, then it is checked under the lock
        order = ["let mine = *era.lock().unwrap_or_else(PoisonError::into_inner);", "let store = TokenStore::new(Fenced { inner: credential, era, mine });", "let reply = ask(&store, &client_id);",
                 "if *era.lock().unwrap_or_else(PoisonError::into_inner) != mine { return Err(Gate::SignedOut); }", "Ok(reply)"]
        self.assertEqual([converse.index(part) for part in order], sorted(converse.index(part) for part in order))
        self.assertTrue("derive(Debug" not in CODE[CODE.index("fn answered("):CODE.index("struct Ask<")] and "Chat::openai" not in CHAT_TESTS and "CredentialManager" not in CHAT_TESTS)
        # coachSignin.test.ts reads every `const NAME: &str = "..."` here (less FILE and USAGE) as the sign-in view's 12 fixed texts; the chat's own texts stay static
        texts = dict(re.findall(r'const (\w+): &str = "([^"]*)";', MODULE))
        self.assertEqual(sorted(texts), sorted(["FILE", "USAGE", "STORE", "FOLDER", "BUSY", "BROWSER", "SIGN_IN", "TIMEOUT", "DENIED", "SAVE", "DELETE", "READ", "STOPPED", "HALF"]))
        self.assertTrue('static MALFORMED: &str = "' in CODE and "static CHAT_TEXTS: [(&str, &str); 9] = [" in CODE and "LONG" not in CODE)
    def test_review_3_fence(self):  # the ask's refresh writes or deletes the credential only under the epoch lock, and only with no disconnect since the ask began
        fence = CODE[CODE.index("struct Fenced<"):CODE.index("fn converse<")]
        self.assertIn("let now = self.era.lock().unwrap_or_else(PoisonError::into_inner); if *now != self.mine { return Err(StoreError::Backend); }\n        change(&self.inner)", fence)
        for part in ("fn read(&self) -> Result<Option<Vec<u8>>, StoreError> { self.inner.read() }", "{ self.fenced(|s| s.write(secret)) }", "{ self.fenced(S::delete) }"):
            self.assertIn(part, fence, part)
        self.assertTrue("CredentialManager::open().map(TokenStore::new)) else" not in CODE and "_redeleted" not in CODE)  # chat hands converse the bare credential to fence
        self.assertIn("#[test] fn after_a_disconnect_and_a_new_sign_in_during_the_ask_the_new_token_stays_and_no_answer_is_returned()", CHAT_TESTS)
    def test_review_2_fixes(self):  # a present model must be non-blank text; the ChatError mapping is plain data tested on every platform
        self.assertIn('let model = match request.get("model") { None => None, Some(_) => Some(text("model").ok_or_else(|| failed("invalid_response", MALFORMED))?) };', CODE)
        self.assertIn("fn chat_failed(e: &ChatError) -> Value { refused(e.category()) }", CODE)
        self.assertTrue("Err(gate) => gate.refusal()," in CODE and "#[cfg(windows)] static CHAT_TEXTS" not in CODE and "#[cfg(windows)] fn refused" not in CODE)
        mapping = CHAT_TESTS.index("#[test] fn every_chat_error_category_is_its_code_with_its_fixed_text_on_every_platform()")
        self.assertNotIn("cfg(", CHAT_TESTS[mapping - 40:mapping])  # not gated to Windows
        for model in ('"model": null}', '"model": ""}', '"model": " \\t"}'):
            self.assertIn(model, CHAT_TESTS, model)
        chat = (SRC / "coach_chat.rs").read_text(encoding="utf-8")  # CHAT_TEXTS equals ChatError's category() and message(), pair by pair, in order
        codes = re.findall(r'Self::(\w+) => "(\w+)"', chat[chat.index("fn category("):chat.index("fn message(")])
        texts = dict(re.findall(r'Self::(\w+) => "([^"]+)"', chat[chat.index("fn message("):chat.index("pub struct Answer")]))
        table = re.findall(r'\("(\w+)", "([^"]+)"\)', CODE[CODE.index("static CHAT_TEXTS"):CODE.index("fn refused(")])
        self.assertEqual((len(codes), table), (9, [(code, texts[name]) for name, code in codes]))
