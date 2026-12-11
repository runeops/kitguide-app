"""App ID migration, slice 2: --migrate-from in the engine bridge, against synthetic folders in a scratch dir only."""
from contextlib import contextmanager
import hashlib, io, json, os, re, shutil, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import Mock, patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))
import desktop_bridge as bridge
from addon_files import LinkedPath, StewardError
from home_migration import DONE, HomeMismatch, Outcome

FILES = {"desktop.json": b"{}", "libraries/a.json": b"[1]", "recovery/t1/receipt.json": b"{}", "writer.lock": b"",
         "EBWebView/Default/x": b"web", "workflow/downloads/a.zip": b"zip", "staging/x/y": b"tmp"}
COPIED = 3  # the files above outside the skipped names (locks, EBWebView, the caches)
REFUSED = ("conflict", "refused_link", "verify_failed", "old_app_running", "home_mismatch", "failed")


def tree(root):
    """Every file's SHA-256 and every folder (None) by relative path: any write or new entry shows."""
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None
            for p in sorted(Path(root).rglob("*"))}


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

    def lock(self, busy, real):
        taken = set()
        @contextmanager
        def held(home, **_):
            if real:  # like exclusive: the lock file is really made, and a second take of a held one is refused
                home.mkdir(parents=True, exist_ok=True)
                (home / "writer.lock").open("a+b").close()
            if Path(home) in busy or os.path.realpath(home) in taken:
                raise StewardError("Steward is already open for this Windows account.")
            taken.add(os.path.realpath(home))
            self.locks.append(("take", Path(home).name))
            try:
                yield
            finally:
                taken.discard(os.path.realpath(home))
                self.locks.append(("free", Path(home).name))
        return held

    def run_main(self, *extra, requests=1, busy=(), engine=True, real=False):
        """main() with a fake lock, scripted stdin and captured stdout; returns the reply lines."""
        self.locks = []
        stdin = io.StringIO("".join(json.dumps({"id": n + 1, "action": "snapshot", "payload": {}}) + "\n" for n in range(requests)))
        stdout = io.StringIO()
        with patch.object(bridge, "exclusive", self.lock(busy, real)), patch.object(sys, "argv", ["bridge", "--home", str(self.new), *extra]), \
                patch.object(sys, "stdin", stdin), patch.object(sys, "stdout", stdout), \
                patch.object(bridge, "Desktop", wraps=bridge.Desktop) as desktop:
            bridge.main()
        self.assertEqual(desktop.called, engine)
        takes = [name for kind, name in self.locks if kind == "take"]  # nested and every one released
        self.assertEqual(self.locks, [("take", n) for n in takes] + [("free", n) for n in reversed(takes)])
        self.assertEqual(takes[0], "new-id")
        return [json.loads(line) for line in stdout.getvalue().splitlines()]

    def test_without_the_flag_nothing_moves_and_the_snapshot_says_so(self):
        reply, = self.run_main()
        self.assertEqual((reply["ok"], reply["data"]["migration"]), (True, None))
        self.assertEqual((self.locks, tree(self.new), tree(self.old)), ([("take", "new-id"), ("free", "new-id")], {}, self.before))

    def test_a_move_runs_under_both_locks_before_the_engine_and_leaves_the_old_folder_whole(self):
        real, seen = bridge.migrate_home, []
        def spy(old, new):
            seen.append((list(self.locks), bridge.Desktop.called))
            return real(old, new)
        with patch.object(bridge, "migrate_home", spy):
            reply, = self.run_main("--migrate-from", str(self.old))
        self.assertEqual(seen, [([("take", "new-id"), ("take", "old-id")], False)])
        self.assertEqual(reply["data"]["migration"], {"status": "migrated", "files": COPIED})
        self.assertEqual(self.locks, [("take", "new-id"), ("take", "old-id"), ("free", "old-id"), ("free", "new-id")])
        self.assertEqual(tree(self.old), self.before)
        copied = {k: v for k, v in tree(self.new).items() if v and not k.startswith("home-migration")}
        self.assertEqual(copied, {k: v for k, v in self.before.items() if k in ("desktop.json", "libraries/a.json", "recovery/t1/receipt.json")})

    def test_a_second_start_after_the_engine_changed_its_files_is_already_migrated(self):
        self.run_main("--migrate-from", str(self.old))
        (self.new / "desktop.json").write_bytes(b'{"changed": "by the engine"}')  # the engine owns the new folder now
        (self.old / "libraries" / "late.json").write_bytes(b"[]")  # the old app ran once more: never copied again
        before = tree(self.old)
        reply, = self.run_main("--migrate-from", str(self.old))
        self.assertEqual(reply["data"]["migration"], {"status": "already_migrated", "files": 0})
        self.assertEqual((self.locks, tree(self.old)), ([("take", "new-id"), ("free", "new-id")], before))
        self.assertFalse((self.new / "libraries" / "late.json").exists())

    def test_a_missing_old_folder_or_the_same_folder_with_its_lock_really_held_is_not_an_error(self):
        for path, status in ((self.root / "never-existed", "nothing_to_migrate"), (self.new, "same_folder"), (self.new / "x" / "..", "same_folder")):
            with self.subTest(status):
                reply, = self.run_main("--migrate-from", str(path), real=True)  # main's lock made new-id/writer.lock
                self.assertEqual((reply["data"]["migration"], self.locks), ({"status": status, "files": 0}, [("take", "new-id"), ("free", "new-id")]))
        self.assertFalse((self.root / "never-existed").exists())

    def test_a_link_or_an_odd_marker_after_the_done_marker_still_refuses(self):
        self.run_main("--migrate-from", str(self.old))
        (outside := self.root / "outside").mkdir()
        for where in ("old-id/linked", "old-id/workflow/linked", "old-id/EBWebView/linked", "new-id/linked", "new-id/staging/linked"):
            with self.subTest(where):
                try:
                    (self.root / where).parent.mkdir(exist_ok=True)
                    os.symlink(outside, self.root / where, target_is_directory=True)
                except (OSError, NotImplementedError):
                    self.skipTest("this account cannot make symlinks")
                replies = self.run_main("--migrate-from", str(self.old), engine=False)
                self.assertEqual((replies[0]["migration"], replies[0]["error"]), ({"status": "refused_link", "files": 0}, bridge.STOPPED))
                os.unlink(self.root / where)
        (self.new / DONE).unlink()
        (self.new / DONE).mkdir()
        replies = self.run_main("--migrate-from", str(self.old), engine=False)
        self.assertEqual((replies[0]["migration"], self.locks), ({"status": "conflict", "files": 0}, [("take", "new-id"), ("free", "new-id")]))
        with patch.object(bridge, "precheck", side_effect=OSError("unlisted")):  # a folder that cannot be listed
            self.assertEqual(self.run_main("--migrate-from", str(self.old), engine=False)[0]["migration"], {"status": "failed", "files": 0})

    def test_an_old_folder_that_never_ran_the_engine_is_read_without_creating_a_lock_file(self):
        (self.old / "writer.lock").unlink()
        before = tree(self.old)
        reply, = self.run_main("--migrate-from", str(self.old))
        self.assertEqual(reply["data"]["migration"], {"status": "migrated", "files": COPIED})
        self.assertEqual((tree(self.old), self.locks), (before, [("take", "new-id"), ("free", "new-id")]))

    def test_a_failed_move_never_starts_the_engine_and_answers_every_request_with_the_typed_outcome(self):
        for name, files, result in (("verify_failed", 3, {"return_value": Outcome("verify_failed", 3)}),
                                    ("home_mismatch", 0, {"side_effect": HomeMismatch(f"secret {self.root}")}),
                                    ("failed", 0, {"side_effect": OSError(f"disk {self.root}")}),
                                    ("failed", 0, {"side_effect": StewardError(f"oops {self.root}")})):
            with self.subTest(name), patch.object(bridge, "migrate_home", **result):
                replies = self.run_main("--migrate-from", str(self.old), requests=2, engine=False)
                self.assertEqual(replies, [{"id": n, "ok": False, "error": bridge.STOPPED, "migration": {"status": name, "files": files}}
                                           for n in (1, 2)])
                self.assertNotIn(str(self.root), json.dumps(replies))
                self.assertEqual(tree(self.old), self.before)
        self.assertNotRegex(bridge.STOPPED, r"[/\\]|old-id|new-id|secret|disk|oops")

    def test_conflict_and_a_busy_old_app_stop_with_both_folders_untouched(self):
        (self.new / "libraries").mkdir(parents=True)
        (self.new / "libraries" / "own.json").write_bytes(b"own")
        mine = tree(self.new)
        replies = self.run_main("--migrate-from", str(self.old), engine=False)
        self.assertEqual(replies[0]["migration"], {"status": "conflict", "files": 0})
        self.assertEqual((tree(self.old), tree(self.new)), (self.before, mine))
        shutil.rmtree(self.new / "libraries")
        replies = self.run_main("--migrate-from", str(self.old), busy=(self.old,), engine=False)
        self.assertEqual((replies[0]["migration"], replies[0]["error"]), ({"status": "old_app_running", "files": 0}, bridge.STOPPED))
        self.assertEqual((tree(self.old), tree(self.new)), (self.before, {}))

    def test_a_linked_old_folder_or_lock_file_is_refused(self):
        try:
            os.symlink(self.old, self.root / "linked", target_is_directory=True)
            (self.root / "lock-target").write_bytes(b"")
            (self.root / "other").mkdir()
            (self.root / "other" / "desktop.json").write_bytes(b"{}")
            os.symlink(self.root / "lock-target", self.root / "other" / "writer.lock")
        except (OSError, NotImplementedError):
            self.skipTest("this account cannot make symlinks")
        for old in ("linked", "other"):
            with self.subTest(old):
                replies = self.run_main("--migrate-from", str(self.root / old), engine=False)
                self.assertEqual(replies[0]["migration"], {"status": "refused_link", "files": 0})
        self.assertEqual((tree(self.old), tree(self.new)), (self.before, {}))

    def test_the_old_lock_home_is_link_checked_again_right_before_it_is_locked(self):
        real, calls = bridge.safe_path, []  # KG-01g: a link put in place after the first check is caught at the lock
        def late_link(path):
            calls.append(Path(path))
            return real(path) if calls.count(self.old) < 2 else Mock(side_effect=LinkedPath("linked"))()
        with patch.object(bridge, "safe_path", late_link):
            replies = self.run_main("--migrate-from", str(self.old), engine=False)
        self.assertEqual((replies[0]["migration"], replies[0]["error"]), ({"status": "refused_link", "files": 0}, bridge.STOPPED))
        self.assertEqual((self.locks, tree(self.old), tree(self.new)), ([("take", "new-id"), ("free", "new-id")], self.before, {}))

    def test_a_garbled_request_line_still_gets_the_stopped_reply(self):
        out, outcome = [], {"status": "failed", "files": 0}
        lines = "not json\n[1]\n{\"action\": \"snapshot\"}\n{\"id\": {\"x\": 1}}\n{\"id\": 7}\n"
        bridge.refuse_to_start(outcome, io.StringIO(lines), out.append)
        self.assertEqual([r["id"] for r in out], [None, None, None, None, 7])
        self.assertTrue(all(r == {"id": r["id"], "ok": False, "error": bridge.STOPPED, "migration": outcome} for r in out))

    def test_the_type_and_the_shell_agree_with_the_engine(self):
        ts = (REPO / "tools/desktop/src/api.ts").read_text(encoding="utf-8")
        union = re.search(r"export type HomeMigration = \{ status: ([^;]+); files: number \}", ts).group(1)
        self.assertEqual(set(re.findall(r"'([a-z_]+)'", union)), set(bridge.MOVED) | set(REFUSED))
        self.assertTrue(set(bridge.MOVED).isdisjoint(REFUSED))
        self.assertIn("migration?: HomeMigration | null;", ts)
        rust = (REPO / "tools/desktop/src-tauri/src/main.rs").read_text(encoding="utf-8")
        self.assertEqual((rust.count('"--migrate-from"'), rust.count('const OLD_APP_ID: &str = "io.addonwell.desktop";')), (1, 1))
        self.assertIn('if let Some(old) = old_home(&home) { command.arg("--migrate-from").arg(old); }', rust)
        self.assertIn("(old != home).then_some(old)", rust)


if __name__ == "__main__":
    unittest.main()
