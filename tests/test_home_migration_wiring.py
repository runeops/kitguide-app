"""App ID migration, slice 2b v3: --migrate-from in the engine bridge, one test per BRIDGE TABLE v3 row (F1, G1-G6, K1-K4,
C1-C5, Q1-Q3, T1-T2, I1, N1), scratch folders only. Seams: S1 main's lock is a recorder; S2 the old lock is a recorder that
runs a change() hook, then the real exclusive_existing; S3 msvcrt is a scripted Mock or real_locks(); S4 hm.plan and
hm.migrate_home are Mocks; S5 Path.open raises at the open. No test makes a link, a pipe or a chmod."""
from contextlib import contextmanager, nullcontext
import errno, hashlib, inspect, io, json, re, sys, tempfile, unittest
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
    from tests.test_kg01f_sibling_lock import real_locks  # FakeMsvcrt on the box, the real msvcrt on Windows
except ImportError:  # unittest discover -s tests
    from test_home_migration import hold
    from test_kg01f_sibling_lock import real_locks

FILES = {"desktop.json": b"{}", "libraries/a.json": b"[1]", "recovery/t1/receipt.json": b"{}", "writer.lock": b"",
         "EBWebView/Default/x": b"web", "workflow/downloads/a.zip": b"zip", "staging/x/y": b"tmp"}
COPIED = ("desktop.json", "libraries/a.json", "recovery/t1/receipt.json")  # outside the skipped names (locks, EBWebView, caches)
NEW = [("take", "new-id"), ("free", "new-id")]
BOTH = [("take", "new-id"), ("take", "old-id"), ("free", "old-id"), ("free", "new-id")]
FAILED = {"status": "failed", "files": 0}
REAL = bridge.exclusive_existing


def tree(root):
    """Every file's SHA-256 and every folder (None) by relative path: any write or new entry shows."""
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None
            for p in sorted(Path(root).rglob("*"))} if Path(root).exists() else {}


class WiringTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()  # under the default temp dir (the gate sets TMPDIR), never tests/
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.old, self.new = self.root / "old-id", self.root / "new-id"
        for rel, data in FILES.items():
            (self.old / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.old / rel).write_bytes(data)
        self.before, self.locks, self.tried = tree(self.old), [], []

    def recorder(self, real=nullcontext, change=None):
        """S1 (main's lock, nothing real) or S2 (old's: every attempt in `tried`, change(), then the real exclusive_existing)."""
        @contextmanager
        def held(home, **_):
            if real is REAL:
                self.tried.append(Path(home).name)
                change and change()
            with real(home):
                self.locks.append(("take", Path(home).name))
                try:
                    yield
                finally:
                    self.locks.append(("free", Path(home).name))
        return held

    def old_lock(self, change=None):
        return patch.object(bridge, "exclusive_existing", self.recorder(REAL, change))

    def run_main(self, *extra, requests=1, engine=True, change=None, msvcrt=None):
        """main() with S1, S2, msvcrt (S3), scripted stdin and captured stdout; the reply lines."""
        self.locks, self.tried, self.msvcrt = [], [], msvcrt or Mock(LK_NBLCK=2, LK_UNLCK=0)
        stdin = io.StringIO("".join(json.dumps({"id": n + 1, "action": "snapshot", "payload": {}}) + "\n" for n in range(requests)))
        stdout = io.StringIO()
        with patch.object(bridge, "exclusive", self.recorder()), self.old_lock(change), patch.dict(sys.modules, msvcrt=self.msvcrt), \
                patch.object(sys, "argv", ["bridge", "--home", str(self.new), *extra]), patch.object(sys, "stdin", stdin), \
                patch.object(sys, "stdout", stdout), patch.object(bridge, "browsers", return_value=[]), \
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

    def moved(self, old, status, files=0, **kw):
        reply, = self.run_main("--migrate-from", str(old), **kw)
        self.assertEqual((reply["ok"], reply["data"]["migration"]), (True, {"status": status, "files": files}))

    def test_F1_without_the_flag_nothing_moves(self):
        with patch.object(hm, "plan") as gate:
            reply, = self.run_main()
        gate.assert_not_called()
        self.assertEqual((reply["ok"], reply["data"]["migration"], self.locks, tree(self.old)), (True, None, NEW, self.before))
        self.assertFalse((self.new / "libraries").exists())

    def test_G1_an_empty_value_is_failed_not_absent(self):
        self.stopped("failed", "", requests=2)
        self.assertEqual((self.locks, self.tried), (NEW, []))

    def test_G2_blank_relative_root_or_verbatim_is_failed(self):
        for value in ("  ", "old-id", self.root.anchor, "\\\\?\\" + str(self.old)):
            with self.subTest(value=value):
                self.stopped("failed", value)
                self.assertEqual((self.locks, self.tried), (NEW, []))  # no lock tried, not even on <cwd>/writer.lock

    def test_G3_every_gate_answer_returns_without_the_old_lock(self):
        for status in ("failed", "refused_link", "conflict", "same_folder", "nothing_to_migrate", "already_migrated"):
            with self.subTest(status=status), patch.object(hm, "plan", return_value=Outcome(status)), \
                    patch.object(hm, "migrate_home") as mover:
                self.moved(self.old, status) if status in bridge.MOVED else self.stopped(status, self.old)
                mover.assert_not_called()
                self.assertEqual((self.locks, self.tried), (NEW, []))
        for old, status in ((self.root / "never", "nothing_to_migrate"), (self.new, "same_folder"), (self.new / "x" / "..", "same_folder")):
            with self.subTest(old=old.name):
                self.moved(old, status)
                self.assertEqual((self.locks, self.tried), (NEW, []))
        (self.new / "libraries").mkdir(parents=True)
        (self.new / "libraries" / "own.json").write_bytes(b"own")  # new holds data of its own: conflict, the old lock never tried
        mine = tree(self.new)
        self.stopped("conflict", self.old)
        self.assertEqual((self.locks, self.tried, tree(self.new)), (NEW, [], mine))
        self.assertFalse((self.root / "never").exists())

    def test_G4_same_folder_with_its_lock_really_held(self):
        self.new.mkdir()
        with hold(self.new / "writer.lock"), self.old_lock():  # held the way main() holds it
            for old in (self.new, self.new / "x" / ".."):
                self.assertEqual(bridge.move_old_home(self.new, str(old)), {"status": "same_folder", "files": 0})
        self.assertEqual((self.tried, tree(self.new)), ([], {"writer.lock": hashlib.sha256(b"").hexdigest()}))

    def test_G5_second_start_after_engine_edits(self):
        self.moved(self.old, "migrated", len(COPIED))
        (self.new / "desktop.json").write_bytes(b'{"changed": "by the engine"}')  # the engine owns the new folder now
        (self.old / "libraries" / "late.json").write_bytes(b"[]")  # the old app ran once more: never copied again
        before = tree(self.old)
        self.moved(self.old, "already_migrated")
        self.assertEqual((self.locks, self.tried, tree(self.old)), (NEW, [], before))
        self.assertFalse((self.new / "libraries" / "late.json").exists())

    def test_G6_an_unlisted_gate_answer_or_a_gate_error_is_failed(self):
        answers = [Outcome(s, 3) for s in ("migrated", "verify_failed", "old_app_running", "unknown")] + [Mock(status="same_folder", files=0)]
        for answer in answers + [OSError(errno.EIO, str(self.root)), RuntimeError(str(self.root)), StewardError(str(self.root))]:
            effect = {"side_effect": answer} if isinstance(answer, BaseException) else {"return_value": answer}
            with self.subTest(answer=repr(answer)), patch.object(hm, "plan", **effect), patch.object(hm, "migrate_home") as mover:
                self.stopped("failed", self.old)
                mover.assert_not_called()
                self.assertEqual((self.locks, self.tried), (NEW, []))

    def test_K1_C1_a_copy_runs_under_both_locks(self):
        real, seen = hm.migrate_home, []
        def spy(old, new):
            seen.append(list(self.locks))
            return real(old, new)
        with patch.object(hm, "migrate_home", spy):
            self.moved(self.old, "migrated", len(COPIED))
        self.assertEqual((seen, self.locks), ([BOTH[:2]], BOTH))
        self.assertEqual([c.args[1:] for c in self.msvcrt.locking.call_args_list], [(2, 1), (0, 1)])  # locked, then freed
        self.assertEqual(tree(self.old), self.before)
        self.assertEqual({k: v for k, v in tree(self.new).items() if v and not k.startswith("home-migration")},
                         {k: self.before[k] for k in COPIED})

    def test_K_real_the_old_lock_is_really_taken_and_a_held_one_is_old_app_running(self):
        other = self.root / "other-id"
        with real_locks():  # no Mock: FakeMsvcrt (Windows' per-handle rule) on the box, the real msvcrt on Windows
            self.assertEqual(bridge.move_old_home(self.new, str(self.old)), {"status": "migrated", "files": len(COPIED)})
            self.assertEqual(tree(self.old), self.before)  # released: a held byte-range lock would block this read on Windows
            with bridge.exclusive_existing(self.old):  # the old app holds its lock
                self.assertEqual(bridge.move_old_home(other, str(self.old)), {"status": "old_app_running", "files": 0})
            self.assertFalse(other.exists())
        self.assertEqual(tree(self.old), self.before)

    def test_K2_K4_only_eacces_from_the_lock_call_is_contention(self):
        errors = [OSError(n, "x") for n in (errno.EACCES, errno.EBADF, errno.EINVAL, 36, errno.ENOLCK)] + [OSError("x"), ValueError()]
        for error in errors:
            with self.subTest(error=repr(error)):
                status = "old_app_running" if error.args[:1] == (errno.EACCES,) else "failed"
                self.stopped(status, self.old, msvcrt=Mock(LK_NBLCK=2, LK_UNLCK=0, locking=Mock(side_effect=error)))
                self.assertEqual((self.locks, self.tried, tree(self.new)), (NEW, ["old-id"], {}))
        with self.old_lock(), patch.dict(sys.modules, msvcrt=Mock()), patch.object(Path, "open", side_effect=PermissionError(errno.EACCES, "x")):
            self.assertEqual(bridge.move_old_home(self.new, str(self.old)), FAILED)  # S5: EACCES at the open is not contention
        self.assertEqual(self.tried, ["old-id"] * 2)  # the last row's attempt, then the open's

    def test_K3_K4_a_link_is_refused_no_folder_or_lock_file_is_failed_and_nothing_is_made(self):
        with self.old_lock(), patch.object(bridge, "safe_path", side_effect=LinkedPath(str(self.root))), \
                patch.dict(sys.modules, msvcrt=Mock()), patch.object(hm, "migrate_home") as mover:
            self.assertEqual(bridge.move_old_home(self.new, str(self.old)), {"status": "refused_link", "files": 0})
        mover.assert_not_called()
        self.assertNotRegex(inspect.getsource(hm), r"LinkedPath|safe_path")  # the gate and the mover never raise it: only the lock
        changes = {"missing lock": None, "renamed away": lambda: self.old.rename(self.root / "moved"),
                   "lock removed": lambda: (self.old / "writer.lock").unlink(),
                   "lock is a folder": lambda: ((self.old / "writer.lock").unlink(), (self.old / "writer.lock").mkdir())}
        for name, change in changes.items():
            with self.subTest(name):
                if change is None:  # B7: no lock file before the start
                    (self.old / "writer.lock").unlink()
                    self.before = tree(self.old)
                def changed(): change and change(); self.before = tree(self.old)  # what the change left
                self.stopped("failed", self.old, change=changed)
                self.assertEqual((self.old.exists(), self.tried, tree(self.new)), (name != "renamed away", ["old-id"], {}))
                self.setUp()

    def test_C2_C3_C4_only_five_answers_pass_under_the_lock(self):
        with patch.object(hm, "migrate_home", return_value=Outcome("verify_failed", 3)):
            self.stopped("verify_failed", self.old, files=3, requests=2)
        self.assertEqual(self.locks, BOTH)
        for status in ("conflict", "refused_link", "failed", "nothing_to_migrate", "already_migrated", "same_folder",
                       "old_app_running", "unknown"):
            with self.subTest(status), patch.object(hm, "migrate_home", return_value=Outcome(status)):
                self.stopped(status if status in ("conflict", "refused_link") else "failed", self.old)
                self.assertEqual(self.locks, BOTH)
        def emptied(): [(self.old / rel).unlink() for rel in COPIED]; self.before = tree(self.old)  # the mover: nothing_to_migrate
        self.stopped("failed", self.old, change=emptied)
        self.assertEqual((self.locks, tree(self.new)), (BOTH, {}))

    def test_C5_any_exception_from_the_copy_or_the_unlock_is_failed(self):
        for answer in (OSError(errno.EIO, str(self.root)), StewardError(str(self.root)), RuntimeError(str(self.root)), None,
                       Mock(status="migrated", files=3)):  # not an Outcome, though it looks like one (review-1 High)
            effect = {"side_effect": answer} if isinstance(answer, BaseException) else {"return_value": answer}
            with self.subTest(answer=repr(answer)), patch.object(hm, "migrate_home", **effect):
                self.stopped("failed", self.old, requests=2)
                self.assertEqual(self.locks, BOTH)
        unlock = Mock(LK_NBLCK=2, LK_UNLCK=0, locking=Mock(side_effect=[None, OSError(errno.EBADF, "x")]))
        self.stopped("failed", self.old, msvcrt=unlock)  # a good copy, then freeing the old lock raises (Lead ruling 4)
        self.assertEqual((self.locks, (self.new / hm.DONE).exists()), (BOTH, True))  # the next start is already_migrated

    def test_N1_a_folder_put_at_the_old_path_before_the_lock_is_the_one_copied(self):
        def swapped():
            self.old.rename(self.root / "was-old")
            (self.old / "libraries").mkdir(parents=True)
            (self.old / "writer.lock").write_bytes(b"")
            (self.old / "libraries" / "b.json").write_bytes(b"[2]")
            self.before = tree(self.old)
        self.moved(self.old, "migrated", 1, change=swapped)
        self.assertEqual((self.locks, tree(self.old)), (BOTH, self.before))
        self.assertEqual({k for k, v in tree(self.new).items() if v and not k.startswith("home-migration")}, {"libraries/b.json"})

    def test_Q_a_stopped_engine_answers_every_chunk(self):
        out, outcome = [], {"status": "failed", "files": 0}
        chunks = ["not json", "[1]", '{"action": "snapshot"}', '{"id": {"x": 1}}', '{"id": "7"}', '{"id": true}', '{"id": 7.0}',
                  "[" * 100_000, "\xff", '{"id": 7}' + " " * bridge.MAX_MESSAGE, '{"id": 7}']  # \xff: not UTF-8; then over-long
        bridge.refuse_to_start(outcome, io.TextIOWrapper(io.BytesIO("\n".join(chunks + [""]).encode("latin-1")), "utf-8"), out.append)
        self.assertEqual(out, [{"id": n, "ok": False, "error": bridge.STOPPED, "migration": outcome} for n in (None,) * 11 + (7,)])
        for error in (BrokenPipeError(), OSError(errno.EINVAL, "x")):  # a closed pipe on write, then on read
            self.assertIsNone(bridge.refuse_to_start(outcome, io.StringIO('{"id": 1}\n' * 3), Mock(side_effect=error)))
            self.assertIsNone(bridge.refuse_to_start(outcome, Mock(readline=Mock(side_effect=error)), out.append))
        self.assertEqual(len(out), 12)
        self.assertNotRegex(bridge.STOPPED, r"[/\\{}]|old-id|new-id|Error|!")

    def test_T1_the_union_is_the_two_allowlists_plus_old_app_running(self):
        ts = (REPO / "tools/desktop/src/api.ts").read_text(encoding="utf-8")
        line = re.search(r"export type HomeMigration = \{ status: ([^;]+); files: number \};", ts)
        union = re.findall(r"'([a-z_]+)'", line.group(1))
        self.assertEqual((set(union), len(union)), (bridge.GATE | bridge.AFTER_COPY | {"old_app_running"}, 9))
        self.assertEqual((bridge.GATE & bridge.MOVED, bridge.AFTER_COPY & bridge.MOVED),  # the four ways to start
                         ({"same_folder", "nothing_to_migrate", "already_migrated"}, {"migrated"}))
        source = inspect.getsource(bridge.move_old_home)
        self.assertEqual(re.findall(r'_typed\(|"status": "(\w+)"', source), ["", "", "refused_link", "old_app_running", "failed"])
        self.assertEqual(re.findall(r"except (\w+)", source), ["LinkedPath", "OldAppRunning", "Exception"])
        self.assertEqual(ts.count("migration?: HomeMigration | null;"), 1)
        self.assertNotRegex(line.group(0), r"#[0-9a-fA-F]{3}|rgba?\(|hsla?\(")

    def test_T2_main_rs_passes_the_old_folder_only_through_old_home(self):
        rust = (REPO / "tools/desktop/src-tauri/src/main.rs").read_text(encoding="utf-8")
        self.assertEqual(rust.count('"--migrate-from"'), 1)
        self.assertEqual(rust.count(f'const OLD_APP_ID: &str = "{hm.OLD_APP_ID}";'), 1)
        call = 'if let Some(old) = old_home(&home) { command.arg("--migrate-from").arg(old); }'
        self.assertLess(rust.index(call), rust.index('command.arg("--home").arg(home)'))
        self.assertIn("(old != home).then_some(old)", rust)
        self.assertIn("assert_eq!(old_home(&parts(&[\"data\", OLD_APP_ID])), None);", rust)

    def test_I1_nothing_under_old_is_created_or_written(self):
        for home in (self.root / "gone", self.root):  # no folder, then a folder with no lock file
            with self.subTest(home.name), patch.dict(sys.modules, msvcrt=Mock()), self.assertRaises(FileNotFoundError), REAL(home): pass
        self.assertEqual([p.name for p in self.root.iterdir()], ["old-id"])  # neither "gone" nor a writer.lock was made
        source = inspect.getsource(bridge.move_old_home) + inspect.getsource(REAL)
        self.assertNotRegex(source, r"\bexclusive\((?!\))|mkdir\(|\.write|write_|\.touch|open\(\"(?!r\+b\")")  # no exclusive() on old
        self.assertEqual(source.count("open("), 1)


if __name__ == "__main__":
    unittest.main()
