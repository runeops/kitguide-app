"""Coach is advice only (Ring 1 Coach v1, design item 9): its chat modules render text, never reach the network or the shell on their
own, and never touch addon install, update, remove, Gate or launch code. Stdlib only: reads source files, runs nothing."""
from pathlib import Path
import re, tempfile, unittest
DESKTOP = Path(__file__).resolve().parents[1] / "tools/desktop"
WEB, SHELL = DESKTOP / "src", DESKTOP / "src-tauri/src"
CHAT = ("CoachChatCard.tsx", "CoachTodayChat.tsx", "coachTurnController.ts", "coachCitations.ts", "coachPack.ts",
        "coachPreDiagnosis.ts", "coachCanary.ts", "coachChatSend.ts", "coachContext.ts", "coachPrompt.ts")
SIGNIN = {"CoachSignin.tsx", "coachSignin.ts"}  # sign-in, not chat: guarded by test_coach_signin_source.py
RUST = {"coach_chat.rs", "coach_commands.rs", "coach_session.rs", "coach_signin.rs", "coach_tokens.rs", "coach_wire.rs"}
# Strings are matched first and kept, so a "//" or "/*" inside a string (a URL) never hides the code after it.
TOKENS = re.compile(r"(\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`)|/\*.*?\*/|//[^\n]*", re.S)
SINKS = re.compile(r"dangerouslySetInnerHTML|innerHTML|outerHTML|insertAdjacentHTML|document\s*\.\s*write|\beval\s*\(|\bnew\s+Function\b")
REACH = re.compile(r"\bfetch\s*\(|XMLHttpRequest|WebSocket|@tauri-apps/|deferUpdate|undoReview|GuildForget|guildPairing|guildConsent|"
                   r"libraryView|manualImport|apply_updates|install_addon|remove_addon|launch_game")
SHELL_BANS = re.compile(r"Interface[\\/]+AddOns|SavedVariables|apply_updates|install_addon|remove_addon|launch_game|battle\.net|"
                        r"process::Command|Command::new", re.I)
SPECS = re.compile(r"""\bfrom\s*['"]([^'"]+)['"]|\bimport\s*\(?\s*['"]([^'"]+)['"]|\brequire\s*\(\s*['"]([^'"]+)['"]""")

def strip(text):
    return TOKENS.sub(lambda m: m.group(1) or "", text)

def code(path):
    return strip(path.read_text(encoding="utf-8"))

def specifiers(text):
    return [a or b or c for a, b, c in SPECS.findall(text)]

def target(spec):  # a relative specifier as a src-relative module name without extension; bare packages unchanged
    if not spec.startswith("."):
        return spec
    path = (WEB / spec).resolve()
    path = path.with_suffix("") if path.suffix in (".ts", ".tsx") else path
    return path.relative_to(WEB.resolve()).as_posix() if path.is_relative_to(WEB.resolve()) else path.as_posix()

def discover(root=WEB):  # root-relative POSIX paths, never p.name, so a nested file with a listed basename cannot hide
    return {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file() and p.name.lower().startswith("coach")
            and p.suffix in (".ts", ".tsx") and ".test." not in p.name}

def importers(module):
    return {name for name in CHAT if module in {target(s) for s in specifiers(code(WEB / name))}}

class CoachAdviceOnlySource(unittest.TestCase):
    def test_every_coach_chat_module_exists_and_none_is_unguarded(self):
        for name in CHAT:
            self.assertTrue((WEB / name).is_file(), name)
        found = discover(WEB)
        self.assertEqual(found - SIGNIN, set(CHAT))  # a new Coach module must be added to CHAT (and so to every ban below)
        self.assertEqual(len(CHAT), len(set(CHAT)))

    def test_discovery_keeps_subdirectories_so_listed_basenames_cannot_hide(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "sub/coachDir").mkdir(parents=True)  # a coach-named directory is not a module
            for rel in (*CHAT, *SIGNIN, "sub/coachPack.ts", "sub/CoachSignin.tsx", "sub/coachPack.test.ts", "sub/notes.ts"):
                (root / rel).write_text("export {};\n", encoding="utf-8")
            found = discover(root)
            self.assertIn("sub/coachPack.ts", found)  # POSIX '/' on every OS, not reduced to the listed 'coachPack.ts'
            self.assertIn("sub/CoachSignin.tsx", found - SIGNIN)  # SIGNIN excludes only the top-level sign-in modules
            self.assertNotIn("sub/coachPack.test.ts", found)
            self.assertEqual(found - SIGNIN - set(CHAT), {"sub/coachPack.ts", "sub/CoachSignin.tsx"})
            self.assertNotEqual(found - SIGNIN, set(CHAT))  # so the live guard above would fail on these files

    def test_no_module_renders_raw_html_or_evaluates_code(self):
        for name in CHAT:
            self.assertEqual(SINKS.findall(code(WEB / name)), [], name)

    def test_no_module_reaches_the_network_the_shell_or_addon_changes(self):
        for name in CHAT:
            text = code(WEB / name)
            self.assertEqual(REACH.findall(text), [], name)
            self.assertEqual({s for s in specifiers(text) if not s.startswith(".")} - {"react"}, set(), name)  # no package but React

    def test_only_the_transport_imports_api_and_only_today_imports_the_transport(self):
        self.assertEqual(importers("api"), {"coachChatSend.ts"})
        self.assertEqual(importers("coachChatSend"), {"CoachTodayChat.tsx"})
        send = code(WEB / "coachChatSend.ts")
        self.assertEqual(re.findall(r"\bimport\s+([^;]*?)\s*from\s*'\./api(?:\.ts)?'", send), ["{ request }"])  # api.ts's one engine call
        self.assertEqual(re.findall(r"\brequest\s*(?:<[^>()]*>)?\s*\(\s*([^,)]*)", send), ["'coach_chat_send'"])
        self.assertEqual(len(re.findall(r"\brequest\b", send)), 2)  # the import and the one call, never passed on

    def test_no_shell_coach_module_touches_addons_or_launches_anything(self):
        found = {p.name for p in SHELL.glob("coach_*.rs")}  # test_coach_*.rs never match
        self.assertTrue(RUST <= found, RUST - found)
        for name in sorted(found):
            self.assertEqual(SHELL_BANS.findall(code(SHELL / name)), [], name)

    def test_comment_stripping_drops_only_comments_and_the_bans_catch_real_code(self):
        sample = "a(); // innerHTML eval(\nb /* fetch(\n new Function */ c('https://example.com/x', \"x//y\", `p/*q`); d();"
        self.assertEqual(strip(sample), "a(); \nb  c('https://example.com/x', \"x//y\", `p/*q`); d();")
        self.assertEqual(strip("x = 'a//b'; el.innerHTML = y;"), "x = 'a//b'; el.innerHTML = y;")  # a // in a string hides nothing
        self.assertEqual(len(SINKS.findall(strip("<p dangerouslySetInnerHTML={x} />; el.outerHTML = y; eval (z); new  Function('w'); document.write(v)"))), 5)
        self.assertEqual(len(REACH.findall("fetch (u); new WebSocket(u); import { invoke } from '@tauri-apps/api/core'; deferUpdate(); guildConsent")), 5)
        self.assertEqual(SHELL_BANS.findall('r"Interface\\\\AddOns"; "interface/addons"; std::process::Command; Command::new("x"); battle.net'),
                         ["Interface\\\\AddOns", "interface/addons", "process::Command", "Command::new", "battle.net"])
        self.assertEqual(SHELL_BANS.findall("std::process::id()"), [])  # temp-file naming stays allowed
        self.assertEqual([target(s) for s in specifiers("import a from './api.ts'; export { b } from '../src/api'; import('./coachChatSend')")],
                         ["api", "api", "coachChatSend"])

if __name__ == "__main__":
    unittest.main()
