"""App ID migration, slice 2b: --migrate-from in the engine bridge, one test per bridge table row (B1-B15, I1), scratch folders only."""
from contextlib import ExitStack, contextmanager, nullcontext
import hashlib, inspect, io, json, re, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import Mock, patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))
import desktop_bridge as bridge
import home_migration as hm
from addon_files import LinkedPath, StewardError
from home_migration import Outcome
try:
    from tests.test_home_migration import hold  # a real OS lock, held the way main() holds writer.lock
except ImportError:  # unittest discover -s tests
    from test_home_migration import hold

FILES = {"desktop.json": b"{}", "libraries/a.json": b"[1]", "recovery/t1/receipt.json": b"{}", "writer.lock": b"",
         "EBWebView/Default/x": b"web", "workflow/downloads/a.zip": b"zip", "staging/x/y": b"tmp"}
COPIED = ("desktop.json", "libraries/a.json", "recovery/t1/receipt.json")  # outside the skipped names (locks, EBWebView, caches)
REFUSED = ("conflict", "refused_link", "verify_failed", "old_app_running", "failed")
ONLY_NEW = [("take", "new-id"), ("free", "new-id")]


def tree(root):
    """Every file's SHA-256 and every folder (None) by relative path: any write or new entry shows."""
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None
            for p in sorted(Path(root).rglob("*"))}


@contextmanager
def real_lock(home, **_):
    """Like exclusive() off Windows: the lock file is opened (made if missing) and a held one is refused."""
    with ExitStack() as stack:
        try:
            stack.enter_context(hold(Path(home) / "writer.lock"))
        except OSError as error:
            raise StewardError("Steward is already open for this Windows account.") from error
        yield


class WiringTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()  # under the default temp dir (the gate sets TMPDIR), never tests/
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.old, self.new = self.root / "old-id", self.root / "new-id"
        for rel, data in FILES.items():
            (self.old / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.old / rel).write_bytes(data)
        self.before = tree(self.old)

    def fake_lock(self, refuse, real=None, change=None):
        """Records take and free in order; `refuse`: folder name -> its lock's error; `real`: old's own open after `change`."""
        @contextmanager
        def held(home, **_):
            if Path(home).name in refuse:
                raise refuse[Path(home).name]
            change and change()  # B15: the old folder changes after plan(), before the bridge's no-create open
            with (real or nullcontext)(home):  # real: the bridge's exclusive_existing, msvcrt faked
                self.locks.append(("take", Path(home).name))
                try:
                    yield
                finally:
                    self.locks.append(("free", Path(home).name))
        return held

    def run_main(self, *extra, requests=1, refuse={}, engine=True, change=None):
        """main() with recording fake locks, scripted stdin and captured stdout; returns the reply lines."""
        self.locks, self.msvcrt = [], Mock(LK_NBLCK=2, LK_UNLCK=0)
        old_lock = self.fake_lock(refuse, bridge.exclusive_existing, change)
        stdin = io.StringIO("".join(json.dumps({"id": n + 1, "action": "snapshot", "payload": {}}) + "\n" for n in range(requests)))
        stdout = io.StringIO()
        with patch.object(bridge, "exclusive", self.fake_lock(refuse)), patch.object(bridge, "exclusive_existing", old_lock), \
                patch.dict(sys.modules, msvcrt=self.msvcrt), patch.object(sys, "argv", ["bridge", "--home", str(self.new), *extra]), \
                patch.object(sys, "stdin", stdin), patch.object(sys, "stdout", stdout), patch.object(bridge, "browsers", return_value=[]), \
                patch.object(bridge, "Desktop", wraps=bridge.Desktop) as desktop:
            bridge.main()
        self.assertEqual(desktop.called, engine)
        takes = [name for kind, name in self.locks if kind == "take"]  # nested, and every one released
        self.assertEqual(self.locks, [("take", n) for n in takes] + [("free", n) for n in reversed(takes)])
        self.assertEqual(takes[0], "new-id")
        return [json.loads(line) for line in stdout.getvalue().splitlines()]

    def stopped(self, status, old, files=0, requests=1, **kw):
        """A row that must not start the engine: every request gets STOPPED and the typed outcome, no path anywhere."""
        replies = self.run_main("--migrate-from", str(old), requests=requests, engine=False, **kw)
        self.assertEqual(replies, [{"id": n + 1, "ok": False, "error": bridge.STOPPED, "migration": {"status": status, "files": files}}
                                   for n in range(requests)])
        self.assertNotIn(str(self.root), json.dumps(replies))
        self.assertEqual(tree(self.old), self.before)

    def moved(self, old, status, files=0):
        reply, = self.run_main("--migrate-from", str(old))
        self.assertEqual((reply["ok"], reply["data"]["migration"]), (True, {"status": status, "files": files}))

    def test_B1_without_the_flag_nothing_moves_and_the_snapshot_says_null(self):
        reply, = self.run_main()
        self.assertEqual((reply["ok"], reply["data"]["migration"]), (True, None))
        self.assertEqual((self.locks, tree(self.old)), (ONLY_NEW, self.before))
        self.assertFalse((self.new / "libraries").exists())

    def test_B2_an_empty_value_is_failed_not_absent_and_no_engine_starts(self):
        self.stopped("failed", "", requests=2)
        self.assertEqual(self.locks, ONLY_NEW)

    def test_B3_a_blank_relative_root_or_verbatim_value_is_failed(self):
        for value in ("  ", "old-id", self.root.anchor, "\\\\?\\" + str(self.old)):
            with self.subTest(value=value):
                self.stopped("failed", value)
                self.assertEqual(self.locks, ONLY_NEW)

    def test_B4_a_copy_runs_under_both_locks_before_the_engine_and_leaves_the_old_folder_whole(self):
        real, seen = hm.migrate_home, []
        def spy(old, new):
            seen.append(list(self.locks))
            return real(old, new)
        with patch.object(hm, "migrate_home", spy):
            self.moved(self.old, "migrated", len(COPIED))
        self.assertEqual(seen, [[("take", "new-id"), ("take", "old-id")]])
        self.assertEqual(self.locks, [("take", "new-id"), ("take", "old-id"), ("free", "old-id"), ("free", "new-id")])
        self.assertEqual([c.args[1] for c in self.msvcrt.locking.call_args_list], [2, 0])  # old/writer.lock locked, then freed
        self.assertEqual(tree(self.old), self.before)
        self.assertEqual({k: v for k, v in tree(self.new).items() if v and not k.startswith("home-migration")},
                         {k: self.before[k] for k in COPIED})

    def test_B5_every_outcome_plan_returns_comes_back_at_once_without_the_old_lock(self):
        for status in ("failed", "refused_link", "conflict", "same_folder", "nothing_to_migrate", "already_migrated"):
            with self.subTest(status=status), patch.object(hm, "plan", return_value=Outcome(status)), \
                    patch.object(hm, "migrate_home", side_effect=AssertionError("copied")):
                if status in bridge.MOVED:
                    self.moved(self.old, status)
                else:
                    self.stopped(status, self.old)
                self.assertEqual(self.locks, ONLY_NEW)
        for old, status in ((self.root / "never", "nothing_to_migrate"), (self.new, "same_folder"), (self.new / "x" / "..", "same_folder")):
            with self.subTest(old=old.name):
                self.moved(old, status)
                self.assertEqual(self.locks, ONLY_NEW)
        (self.new / "libraries").mkdir(parents=True)
        (self.new / "libraries" / "own.json").write_bytes(b"own")  # new holds data of its own: conflict, the old lock never taken
        mine = tree(self.new)
        self.stopped("conflict", self.old)
        self.assertEqual((self.locks, tree(self.new)), (ONLY_NEW, mine))
        self.assertFalse((self.root / "never").exists())

    def test_B5_the_same_folder_with_its_lock_file_really_held_is_same_folder(self):
        self.new.mkdir()
        with hold(self.new / "writer.lock"), patch.object(bridge, "exclusive", real_lock):  # held the way main() holds it
            for old in (self.new, self.new / "x" / ".."):
                self.assertEqual(bridge.move_old_home(self.new, str(old)), {"status": "same_folder", "files": 0})
        self.assertEqual(tree(self.new), {"writer.lock": hashlib.sha256(b"").hexdigest()})

    def test_B6_a_busy_old_lock_is_old_app_running_and_both_folders_are_untouched(self):
        self.stopped("old_app_running", self.old, refuse={"old-id": StewardError("Steward is already open.")})
        self.assertEqual((self.locks, tree(self.new)), (ONLY_NEW, {}))
        with patch.dict(sys.modules, msvcrt=Mock(locking=Mock(side_effect=OSError))), self.assertRaises(StewardError), bridge.exclusive_existing(self.old): pass

    def test_B7_a_copy_with_no_old_lock_file_is_failed_and_makes_none(self):
        (self.old / "writer.lock").unlink()
        self.before = tree(self.old)
        self.stopped("failed", self.old)
        self.assertEqual((self.locks, tree(self.new)), (ONLY_NEW, {}))

    def test_B8_a_disk_error_or_a_steward_error_is_failed(self):
        for name, where, error in (("plan", hm, OSError(f"disk {self.root}")), ("migrate_home", hm, OSError(f"disk {self.root}")),
                                   ("migrate_home", hm, StewardError(f"oops {self.root}"))):
            with self.subTest(name=name, error=type(error).__name__), patch.object(where, name, side_effect=error):
                self.stopped("failed", self.old, requests=2)
        self.stopped("failed", self.old, refuse={"old-id": OSError(f"disk {self.root}")})  # the old lock file cannot be opened
        self.assertEqual(tree(self.new), {})

    def test_B9_a_copy_that_does_not_read_back_is_verify_failed(self):
        with patch.object(hm, "migrate_home", return_value=Outcome("verify_failed", 3)):
            self.stopped("verify_failed", self.old, files=3, requests=2)
        self.assertEqual(self.locks, [("take", "new-id"), ("take", "old-id"), ("free", "old-id"), ("free", "new-id")])

    def test_B10_an_old_folder_that_became_a_link_after_plan_is_refused_at_the_lock(self):
        with patch.object(hm, "migrate_home", side_effect=AssertionError("copied")):
            self.stopped("refused_link", self.old, refuse={"old-id": LinkedPath(f"linked {self.root}")})
        self.assertEqual((self.locks, tree(self.new)), (ONLY_NEW, {}))

    def test_B11_a_stopped_engine_answers_garbled_lines_and_ends_quietly_on_a_closed_pipe(self):
        out, outcome = [], {"status": "failed", "files": 0}
        lines = "not json\n[1]\n{\"action\": \"snapshot\"}\n{\"id\": {\"x\": 1}}\n{\"id\": \"7\"}\n" + "[" * 100_000 + "\n\xff\n{\"id\": 7}\n"
        bridge.refuse_to_start(outcome, io.TextIOWrapper(io.BytesIO(lines.encode("latin-1")), "utf-8"), out.append)  # \xff: not UTF-8
        self.assertEqual(out, [{"id": n, "ok": False, "error": bridge.STOPPED, "migration": outcome} for n in (None,) * 7 + (7,)])
        def closed(value):
            raise BrokenPipeError
        self.assertIsNone(bridge.refuse_to_start(outcome, io.StringIO("{\"id\": 1}\n" * 3), closed))
        self.assertNotRegex(bridge.STOPPED, r"[/\\{}]|old-id|new-id|disk|oops|Error|!")

    def test_B12_the_typescript_union_is_moved_plus_the_refusals(self):
        ts = (REPO / "tools/desktop/src/api.ts").read_text(encoding="utf-8")
        line = re.search(r"export type HomeMigration = \{ status: ([^;]+); files: number \};", ts)
        self.assertEqual(set(re.findall(r"'([a-z_]+)'", line.group(1))), set(bridge.MOVED) | set(REFUSED))
        self.assertTrue(set(bridge.MOVED).isdisjoint(REFUSED))
        self.assertEqual(ts.count("migration?: HomeMigration | null;"), 1)
        self.assertNotRegex(line.group(0), r"#[0-9a-fA-F]{3}|rgba?\(|hsla?\(")

    def test_B13_main_rs_passes_the_old_folder_only_through_old_home(self):
        rust = (REPO / "tools/desktop/src-tauri/src/main.rs").read_text(encoding="utf-8")
        self.assertEqual(rust.count('"--migrate-from"'), 1)
        self.assertEqual(rust.count(f'const OLD_APP_ID: &str = "{hm.OLD_APP_ID}";'), 1)
        call = 'if let Some(old) = old_home(&home) { command.arg("--migrate-from").arg(old); }'
        self.assertLess(rust.index(call), rust.index('command.arg("--home").arg(home)'))
        self.assertIn("(old != home).then_some(old)", rust)
        self.assertIn("assert_eq!(old_home(&parts(&[\"data\", OLD_APP_ID])), None);", rust)

    def test_B14_a_second_start_after_the_engine_edited_its_files_is_already_migrated(self):
        self.moved(self.old, "migrated", len(COPIED))
        (self.new / "desktop.json").write_bytes(b'{"changed": "by the engine"}')  # the engine owns the new folder now
        (self.old / "libraries" / "late.json").write_bytes(b"[]")  # the old app ran once more: never copied again
        before = tree(self.old)
        self.moved(self.old, "already_migrated")
        self.assertEqual((self.locks, tree(self.old)), (ONLY_NEW, before))
        self.assertFalse((self.new / "libraries" / "late.json").exists())

    def test_B15_old_changing_after_plan_is_failed_and_the_bridge_makes_or_changes_nothing_in_old(self):
        for status in ("nothing_to_migrate", "already_migrated", "same_folder"):  # the status guard, whatever old became
            with self.subTest(status), patch.object(hm, "migrate_home", return_value=Outcome(status)):
                self.stopped("failed", self.old)
        changes = {"renamed": lambda: self.old.rename(self.root / "moved"), "lock removed": lambda: (self.old / "writer.lock").unlink(),
                   "emptied": lambda: [(self.old / rel).unlink() for rel in COPIED]}  # migrate_home: nothing_to_migrate
        for name, change in changes.items():
            with self.subTest(name):
                def changed(): change(); self.before = tree(self.old) if self.old.exists() else {}  # what the change left
                self.stopped("failed", self.old, change=changed)
                self.assertEqual((self.old.exists(), tree(self.new)), (name != "renamed", {}))  # no folder re-created
                self.setUp()

    def test_I1_nothing_under_the_old_home_is_ever_created_or_written(self):
        for home in (self.root / "gone", self.root):  # no folder, then a folder with no lock file
            with self.subTest(home.name), patch.dict(sys.modules, msvcrt=Mock()), self.assertRaises(FileNotFoundError), bridge.exclusive_existing(home): pass
        self.assertEqual([p.name for p in self.root.iterdir()], ["old-id"])  # neither "gone" nor a writer.lock was made
        source = inspect.getsource(bridge.move_old_home) + inspect.getsource(bridge.exclusive_existing)
        self.assertNotRegex(source, r"\bexclusive\((?!\))|mkdir\(|\.write|write_|\.touch|open\(\"[aw]")  # no exclusive() on old


if __name__ == "__main__":
    unittest.main()
