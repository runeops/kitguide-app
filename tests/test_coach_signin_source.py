"""ChatGPT sign-in slice 4, the dark PKCE loopback client. Stdlib only: reads source files, runs only the e2e engine, opens no credential."""
from pathlib import Path
import json, re, subprocess, sys, tempfile, tomllib, unittest

CRATE = Path(__file__).resolve().parents[1] / "tools/desktop/src-tauri"
read = lambda path: (CRATE / path).read_text(encoding="utf-8")  # noqa: E731
MODULE, TESTS, MAIN = read("src/coach_signin.rs"), read("src/test_coach_signin.rs"), read("src/main.rs")
CODE = re.sub(r"(?<!:)//.*", "", MODULE)  # comments dropped; the "//" in https:// stays
SIX = {"sha2", "base64", "getrandom", "ring", "rustls", "reqwest"}
SIGN_IN_FILES = {"coachSignin.ts", "CoachSignin.tsx", "coachSignin.test.ts", "CoachSignin.test.tsx"}

class SignInSource(unittest.TestCase):
    def test_nothing_secret_can_print_and_errors_are_fixed_kinds(self):
        self.assertTrue(MODULE.startswith("#![allow(dead_code)]") and "slice 5" in MODULE.splitlines()[0])
        for banned in ("print!", "println!", "dbg!", "log::", "debug!", "info!", "warn!", "error!", "trace!", "panic!", "todo!", "unimplemented!",
                       "unreachable!", ".unwrap()", ".expect(", "std::fs", "File", "tauri", "Clone", "Display", "siwc", "open_url", "0.0.0.0", "localhost"):
            self.assertNotIn(banned, CODE, banned)
        self.assertEqual(re.findall(r"\w+\(\w*\)", re.search(r"pub enum SignInError \{([^}]*)\}", CODE).group(1)), ["Store(StoreError)"])
        self.assertTrue('f.write_str("Attempt(<redacted>)")' in CODE and "Provider::openai" not in TESTS and set(re.findall(r', "([^"\\]*\{[^"\\]*)"\)', TESTS)) <= {"{target}", "{part}", "case {i}"} and all(a.startswith("challenge(") or ".err()," in a.split(";")[0] for a in TESTS.split("assert_eq!(")[1:]))  # failing tests never print a url, state, nonce, code or token
    def test_loopback_and_http_guardrails(self):
        self.assertEqual(re.findall(r"TcpListener::bind\([^;]*;", CODE), ["TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).map_err(|_| SignInError::Loopback)?;"])
        self.assertRegex(CODE, r'const PAGE: &str = "[^"{}]*";')
        self.assertEqual(re.findall(r"write!\(stream, .*", CODE), ['write!(stream, "HTTP/1.1 200 OK\\r\\nContent-Type: text/html; charset=utf-8\\r\\nContent-Length: {}\\r\\n'
                         'Cache-Control: no-store\\r\\nConnection: close\\r\\n\\r\\n{PAGE}", PAGE.len());'])  # one static page, nothing reflected
        for part in ("const MAX_REQUEST_BYTES: usize = 8192;", "redirect(reqwest::redirect::Policy::none())", ".https_only(!cfg!(test))", ".connect_timeout(Duration::from_secs(10))",
                     ".timeout(Duration::from_secs(30))", "response.take(MAX_HTTP_BYTES + 1)", "if body.len() as u64 > MAX_HTTP_BYTES", "!= reqwest::StatusCode::OK",
                     "rustls::crypto::ring::default_provider().install_default()", 'const AUTH: &str = "https://auth.openai.com";',
                     "pub fn openai() -> Self { Self { base: AUTH.into() } }", "#[cfg(test)]\n    pub(crate) fn at(base: &str)"):
            self.assertIn(part, CODE, part)
        self.assertEqual(CODE.count("Self { base:"), 2)
    def test_dark_and_the_crates_live_only_in_the_windows_table(self):
        self.assertEqual(re.findall(r"coach_signin\w*", MAIN), ["coach_signin", *(f"coach_signin_{a}" for a in ("status", "start", "disconnect", "manage_usage"))])  # the mod line and the four action names
        self.assertEqual(MAIN.count("#[cfg(windows)]\nmod coach_signin;\n"), 1)
        self.assertIn("tauri::generate_handler![request, choose_game, import_zip, resume_update, open_publisher, save_collection, read_collection, save_feature_plan, read_waypoint_file, check_for_update, install_update, retry_home_move]", MAIN)
        self.assertTrue(SIX <= (cargo := tomllib.loads(read("Cargo.toml")))["target"]["cfg(windows)"]["dependencies"].keys() and not SIX & cargo["dependencies"].keys())
        self.assertFalse({p["name"] for p in tomllib.loads(read("Cargo.lock"))["package"]} & {"siwc", "aws-lc-rs", "aws-lc-sys"})
        src, union = CRATE.parent / "src", " | 'coach_signin_status' | 'coach_signin_start' | 'coach_signin_disconnect' | 'coach_signin_manage_usage';"
        for path in [CRATE / "tauri.conf.json", *(CRATE / "capabilities").rglob("*"), *(CRATE.parent / "src").rglob("*.ts*")]:
            text = path.read_text(encoding="utf-8") if path.is_file() else ""  # slice 5b: the four exact action names, only in the sign-in files and once in api.ts's union
            text = re.sub(r"\bcoach_signin_(?:status|start|disconnect|manage_usage)\b", "", text) if path.parent == src and path.name in SIGN_IN_FILES else text
            self.assertNotRegex(text.replace(union, ";", 1) if path == src / "api.ts" else text, r"coach_signin|auth\.openai\.com", path)
    def test_the_e2e_engine_answers_status_only_in_the_coach_signin_scenario(self):
        root, said, asks = CRATE.parents[2], {}, "".join(json.dumps({"id": i, "action": a, "payload": {}}) + "\n" for i, a in enumerate(("coach_signin_status", "coach_signin_start"), 1))
        for folder in ("coach-signin", "coach-shared-log"):
            with tempfile.TemporaryDirectory() as tmp:  # each answer is the reply to one id; progress events have none
                said[folder] = [m for m in map(json.loads, subprocess.run([sys.executable, "-B", str(root / "tests/e2e/engine.py"), "--scenario", str(root / "tests/fixtures/e2e" / folder / "scenario.json"),
                                "--profile", str(Path(tmp) / "p")], input=asks, capture_output=True, text=True, encoding="utf-8", cwd=root, timeout=60).stdout.splitlines()) if "id" in m]
        self.assertEqual(said["coach-signin"], [{"id": 1, "ok": True, "data": {"state": "signed_out"}}, said["coach-shared-log"][1]])  # start goes to the engine as before
        self.assertEqual([m["ok"] for m in said["coach-shared-log"]], [False, False])  # any other folder: the engine's own refusal, so Today shows no sign-in block
