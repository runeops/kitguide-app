"""Coach session lease core and chat request/reply shapes (APP-coach-session-lease-v1), wired to coach_chat_send on Windows (APP-coach-chat-command-v2). Stdlib only: reads source files, runs nothing."""
from pathlib import Path
import re, unittest
SRC = Path(__file__).resolve().parents[1] / "tools/desktop/src-tauri/src"
read = lambda name: (SRC / name).read_text(encoding="utf-8")  # noqa: E731
strip = lambda text: re.sub(r"(?<!:)//.*", "", text)  # noqa: E731  comments dropped
MAIN, SESSION, WIRE, SESSION_TESTS, WIRE_TESTS = (read(n) for n in ("main.rs", "coach_session.rs", "coach_wire.rs", "test_coach_session.rs", "test_coach_wire.rs"))
NEW = {"coach_session.rs", "coach_wire.rs", "test_coach_session.rs", "test_coach_wire.rs"}
RACES = ["a_lease_needs_the_token_and_the_client_id_and_reads_both_under_the_lock", "a_refresh_is_one_step_under_the_lock_with_the_leases_client_id_and_the_lock_is_free_between_steps",
         "a_disconnect_before_the_refresh_wins_and_nothing_is_read_sent_or_written", "a_disconnect_and_a_new_sign_in_before_the_refresh_leave_the_new_sign_in_untouched",
         "a_disconnect_and_a_new_sign_in_between_two_refreshes_of_one_ask_leave_the_new_sign_in_untouched", "a_disconnect_during_the_request_sees_the_rotated_token_and_no_answer_is_returned",
         "signing_in_again_without_a_disconnect_also_ends_the_lease", "a_sign_in_that_began_before_a_disconnect_cannot_commit_and_every_commit_or_disconnect_moves_the_generation",
         "a_disconnect_waits_for_a_refresh_in_flight_then_deletes_what_it_saved", "chats_with_their_own_stores_refresh_one_at_a_time_so_no_rotation_is_lost_or_sent_twice",
         "a_poisoned_lock_recovers", "any_mix_of_chats_disconnects_and_sign_ins_on_real_threads_never_reuses_a_token_or_leaves_a_grant_behind"]
WIRES = ["a_chat_request_is_both_strings_unchanged_with_an_optional_model_and_unknown_keys_ignored", "a_malformed_or_blank_request_is_invalid_response_with_a_fixed_text",
         "over_16384_utf8_bytes_is_too_large_and_exactly_16384_is_accepted", "a_success_reply_has_text_equal_to_answer_and_no_code_or_error",
         "failure_replies_hold_only_ok_code_and_a_fixed_error_never_an_input", "every_chat_error_category_is_its_code_with_its_fixed_text_on_every_platform"]

class SessionLeaseSource(unittest.TestCase):
    def test_both_modules_are_declared_on_every_platform_and_their_tests_always_compile(self):
        self.assertTrue("\nmod coach_commands;\nmod coach_session;\n#[cfg(windows)]\nmod coach_signin;\nmod coach_tokens;\nmod coach_wire;\n" in MAIN and MAIN.count("#[tauri::command]") == 12)
        self.assertEqual((MAIN.count("coach_session"), MAIN.count("coach_wire")), (1, 1))
        for name, module, tests in (("session", SESSION, SESSION_TESTS), ("wire", WIRE, WIRE_TESTS)):
            self.assertTrue(module.startswith("#![cfg_attr(not(windows), allow(dead_code))]") and module.rstrip().endswith(f'#[cfg(test)]\n#[path = "test_coach_{name}.rs"]\nmod tests;'), name)
            for text in (module, tests):
                self.assertNotRegex(text, r"cfg\((all\()?(test, )?windows\)|#\[ignore\]|let Some\([^)]*\) = [^;]* &&", name)  # no Windows gate, no let-chains (Rust 1.85)
    def test_only_the_chat_command_and_the_chat_seam_call_the_lease_or_wire_functions(self):
        uses = {"coach_commands.rs": ["coach_wire", "windows_only", "coach_wire", "ask_of", "ask_of", "refused(", "turn(", "answered(", "refused(", "Gate::", "refused(", "Gate::", "refused("],
                "coach_chat.rs": ["Lease", "Lease", ".with(|store,"], "test_coach_chat.rs": ["Lease", "turn(", ".lease(", "turn(", "Gate::", "turn(", "Gate::"]}  # chat: parse, turn, the four outcomes; Leased: one refresh through Lease::with; its leased tests
        for path in SRC.glob("*.rs"):
            if path.name in NEW: continue
            code = strip(path.read_text(encoding="utf-8")).replace("\nmod coach_wire;\n", "\n")  # main.rs's mod line, pinned above
            pattern = r"coach_wire|\.lease\(|\bturn\(|\bLease\b|Gate::|\.with\(\|[^|]*,|ask_of|CHAT_TEXTS|MALFORMED|windows_only|answered\(|refused\("
            self.assertEqual(re.findall(pattern, code), uses.get(path.name, []), path.name)
            if path.name == "coach_commands.rs":
                self.assertEqual(re.findall(pattern, code), re.findall(pattern, code[code.index("pub fn chat("):code.index("struct Ids")]))  # chat only, never sign-in
                self.assertEqual((re.findall(r"coach_session::\w+", code), sorted(set(re.findall(r"\bERA\.\w+", code)))), (["coach_session::Era"] * 2, ["ERA.clear", "ERA.now", "ERA.replace"]))
            elif path.name in ("coach_chat.rs", "test_coach_chat.rs"):  # Leased's Lease; the leased tests' real Era, turn and Gate
                self.assertEqual(re.findall(r"coach_session::[^;]+", code), {"coach_chat.rs": ["coach_session::Lease"], "test_coach_chat.rs": ["coach_session::{turn, Era, Gate}"]}[path.name])
            elif path.name != "main.rs":
                self.assertNotIn("coach_session", code, path.name)
        for path in (SRC.parent.parent / "src").rglob("*.ts*"):  # the action name only in api.ts's union and its transport (and that transport's test)
            text = path.read_text(encoding="utf-8")
            self.assertEqual(("coach_chat_send" in text, re.search(r"coach_session|coach_wire", text)), (path.name in ("api.ts", "coachChatSend.ts", "coachChatSend.test.ts"), None), path.name)
    def test_the_lock_moves_the_generation_first_and_guards_every_read_and_refresh(self):
        code = strip(SESSION)
        self.assertEqual((code.count("self.0.lock()"), code.count("Mutex::new(0)")), (1, 1))  # one way in, and it recovers from poison
        self.assertIn("fn lock(&self) -> MutexGuard<'_, u64> { self.0.lock().unwrap_or_else(PoisonError::into_inner) }", code)
        replace, lease, with_ = (code[code.index(a):code.index(b)] for a, b in (("pub fn replace<", "pub fn clear<"), ("pub fn lease<", "pub struct Lease<"), ("pub fn with<", "pub fn current(")))
        self.assertTrue(replace.index("if *now != since { return None; }") < replace.index("*now = now.wrapping_add(1);") < replace.index("Some(write())"))
        self.assertIn("{ let mut now = self.lock(); *now = now.wrapping_add(1); write() }", code)
        self.assertTrue(lease.index("let now = self.lock();") < lease.index("match (ids(), store.load())") < lease.index("generation: *now"))
        self.assertIn("(Err(()), _) | (_, Err(_)) => Err(Gate::Store),", lease)
        self.assertTrue(with_.index("let now = self.era.lock();") < with_.index("if *now == self.generation { Some(step(self.store, &self.client_id)) } else { None }"))
        self.assertIn("if lease.current() { Ok(reply) } else { Err(Gate::SignedOut) }", code)
        self.assertNotRegex(code, r"Clone|expose|delete|disconnect\(|refresh\(|save\(")  # the core never touches the secret or writes on its own
    def test_the_wire_keeps_round_1s_model_fix_and_its_texts_out_of_the_sign_in_view(self):
        code = strip(WIRE)
        self.assertIn('Some(_) => Some(text("model").ok_or_else(|| failed("invalid_response", MALFORMED))?)', code)
        self.assertIn('static MALFORMED: &str = "', code)
        self.assertNotRegex(code, r'const \w+: &str|use crate::|std::fs|tauri|Debug')  # no sign-in text, no store, no file, nothing printable
    def test_nothing_can_print_and_every_named_test_exists(self):
        for name, text in (("coach_session.rs", SESSION), ("coach_wire.rs", WIRE)):
            for banned in ("print!", "dbg!", "log::", "debug!", "info!", "warn!", "trace!", "panic!", "todo!", "unimplemented!", "unreachable!", ".unwrap()", ".expect(", ":?}", "{e}"):
                self.assertNotIn(banned, strip(text), f"{name}: {banned}")
        for tests, names in ((SESSION_TESTS, RACES), (WIRE_TESTS, WIRES)):
            for banned in ("assert_eq!", "assert_ne!", "print!", "dbg!", ":?}", "CredentialManager", "keyring", "TcpStream", "reqwest", "http"):
                self.assertNotIn(banned, tests, banned)  # a failing test never prints a token, and nothing real is touched
            self.assertEqual([m for line in tests.splitlines() if "assert!(" in line for m in re.findall(r',\s*"[^"]*"\s*\);', strip(line))], [])  # asserts carry no message
            self.assertEqual(re.findall(r"#\[test\] fn (\w+)\(", tests), names)

if __name__ == "__main__":
    unittest.main()
