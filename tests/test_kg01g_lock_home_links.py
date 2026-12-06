"""KG-01g: the TEMP lock home is checked for links before anything is created in it.

installation_guard (writer.lock) and update_job_guard (update-job.lock) keep their lock files in
TEMP/Addonwell-installation-locks/<hash>. A link or junction at TEMP (or above it), at
Addonwell-installation-locks, at a <hash> home (canonical or an older spelling's) or at the lock file itself must
be refused with LinkedPath before anything is created, so nothing is ever written into the link's target (a WoW
folder, if that is where it points; KITGUIDE section 3 hard rule 2). A link is never reported as busy, and a real
busy is never reported as a link.

Every TEMP here is a scratch folder (tempfile.tempdir patched) and every link target is a synthetic WoW-shaped
folder inside the test's own scratch folder. The real TEMP and real WoW folders are never touched. Links are
symlinks off Windows (make_dir_link); WindowsJunctionLockHomeTests makes real junctions and runs only on Windows.
"""

import ast
import errno
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
from types import SimpleNamespace
import unittest
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
from addon_files import LinkedPath, StewardError, canonical_path, is_link
from portable_steward import library as library_module
from portable_steward.library import (Game, UpdateJobBusy, installation_guard, installation_lock_home,
                                      update_job_guard, writer_lock_held)
from test_aw12_completed_undo import make_dir_link, remove_dir_link

VERSION = "1.60.1.70938"
LOCKS = "Addonwell-installation-locks"
GUARDS = (("installation_guard", installation_guard, "writer.lock"),
          ("update_job_guard", update_job_guard, "update-job.lock"))
ALREADY_OPEN = "Steward is already open"


def noop_msvcrt():
    """The box's msvcrt stand-in (no byte-range locks); only used off Windows."""
    return SimpleNamespace(LK_NBLCK=2, LK_UNLCK=0, locking=lambda *args: None)


def build_wow_shaped(root):
    """A synthetic WoW-shaped folder: addons, SavedVariables and a config-like file, all fixture bytes."""
    files = {
        "_forever_/Wow.exe": b"MZ synthetic",
        "_forever_/Interface/AddOns/AlphaBars/AlphaBars.toc":
            b"## Interface: 11507\n## Title: AlphaBars\nAlphaBars.lua\n",
        "_forever_/Interface/AddOns/AlphaBars/AlphaBars.lua": b"local AlphaBars = {}\nreturn AlphaBars\n",
        "_forever_/Interface/AddOns/BetaMap/BetaMap.toc": b"## Interface: 11507\n## Title: BetaMap\nBetaMap.lua\n",
        "_forever_/Interface/AddOns/BetaMap/BetaMap.lua": b"BetaMapDB = BetaMapDB or {}\n",
        "_forever_/Interface/AddOns/GammaLoot/GammaLoot.toc": b"## Interface: 11507\nGammaLoot.lua\n",
        "_forever_/Interface/AddOns/GammaLoot/GammaLoot.lua": b"-- synthetic\n",
        "_forever_/WTF/Account/SYNTHETIC/SavedVariables/AlphaBars.lua": b"AlphaBarsDB = {\n\t[\"scale\"] = 1,\n}\n",
        "_forever_/WTF/Account/SYNTHETIC/SavedVariables/BetaMap.lua": b"BetaMapDB = {}\n",
        "_forever_/WTF/SyntheticConfig.wtf": b"SET synthetic \"1\"\nSET fixtureOnly \"yes\"\n",
    }
    for relative, data in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return root / "_forever_"


def tree_state(root):
    """sha256 of every file's bytes plus the sorted listing (files, directories and links), never following links."""
    root = Path(root)
    listing, digest = [], sha256()
    for folder, directories, files in os.walk(root, followlinks=False):
        for name in directories + files:
            path = Path(folder, name)
            kind = "l" if is_link(path) else "d" if path.is_dir() else "f"
            listing.append(f"{kind} {path.relative_to(root).as_posix()}")
    listing.sort()
    for entry in listing:
        digest.update(entry.encode() + b"\n")
        if entry.startswith("f "):
            digest.update(sha256((root / entry[2:]).read_bytes()).digest())
    return digest.hexdigest(), listing


def names_under(root):
    return {name for _folder, directories, files in os.walk(root, followlinks=False) for name in directories + files}


class LockHomeFixture:
    """A scratch folder holding a scratch TEMP (tempfile.tempdir) and a synthetic WoW-shaped folder."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(directory.cleanup)
        self.scratch = Path(directory.name)
        self.wow_base = self.scratch / "World of Warcraft"
        self.wow = build_wow_shaped(self.wow_base)
        self.pristine = tree_state(self.wow_base)  # Every check compares with the folder as built.
        self.game = Game(self.wow, VERSION)
        self.temp = self.scratch / "Temp"
        self.temp.mkdir()
        self.use_temp(self.temp)
        if sys.platform != "win32":
            try:
                import msvcrt  # noqa: F401  (the box runner's stub, when present)
            except ImportError:
                stub = patch.dict(sys.modules, {"msvcrt": noop_msvcrt()})
                stub.start()
                self.addCleanup(stub.stop)

    def use_temp(self, path):
        temp = patch("tempfile.tempdir", str(path))
        temp.start()
        self.addCleanup(temp.stop)

    def link(self, target, link):
        make_dir_link(self, target, link)
        self.addCleanup(remove_dir_link, link)

    def expected_home(self, spelling):
        """The lock home spelled out independently of library._lock_home."""
        key = sha256(os.path.normcase(os.path.abspath(spelling)).encode()).hexdigest()
        return Path(tempfile.gettempdir()) / LOCKS / key

    def assert_link_refused(self, guard, game, link, *, filename, new_message=True):
        """`guard` raises LinkedPath (not busy) naming `link`, and the WoW-shaped tree is byte-identical."""
        before = self.pristine
        with self.assertRaises(LinkedPath) as raised:
            with guard(game):
                self.fail("The guard was acquired through a link.")
        error = raised.exception
        after = tree_state(self.wow_base)
        self.assertEqual(after[1], before[1], "The WoW-shaped folder gained or lost entries.")
        self.assertEqual(after[0], before[0], "The WoW-shaped folder changed.")
        self.assertNotIn(filename, names_under(self.wow_base))
        self.assertNotIsInstance(error, UpdateJobBusy)
        self.assertNotIn(ALREADY_OPEN, str(error))
        self.assertNotIn("Another update is running", str(error))
        self.assertIn(str(link), str(error))
        if new_message:
            self.assertIn("lock files", str(error))
            self.assertIn("link or junction", str(error))
            self.assertIn("Nothing was changed", str(error))
        return error


class LinkedLockHomeTests(LockHomeFixture, unittest.TestCase):
    """A link at each part of the TEMP lock home, for both guards (symlinks off Windows; make_dir_link)."""

    def test_temp_itself_linked_into_wow_folder_refuses_and_creates_nothing(self):
        # The headline case: TEMP is a link (a junction on Windows) into the WoW folder, and the lock folders do not
        # exist yet. Before KG-01g, exclusive() created Addonwell-installation-locks/<hash> inside the WoW folder.
        linked_temp = self.scratch / "LinkedTemp"
        self.link(self.wow, linked_temp)
        self.use_temp(linked_temp)
        for name, guard, filename in GUARDS:
            with self.subTest(guard=name):
                self.assert_link_refused(guard, self.game, linked_temp, filename=filename)
                self.assertNotIn(LOCKS, names_under(self.wow_base))  # A4

    def test_temp_below_a_linked_ancestor_refuses_and_creates_nothing(self):
        # A4: TEMP itself is missing below a link (an ancestor of TEMP), so every missing part would be created
        # inside the target.
        linked_profile = self.scratch / "LinkedProfile"
        self.link(self.wow, linked_profile)
        self.use_temp(linked_profile / "AppData" / "Local" / "Temp")
        for name, guard, filename in GUARDS:
            with self.subTest(guard=name):
                self.assert_link_refused(guard, self.game, linked_profile, filename=filename)
                self.assertFalse((self.wow / "AppData").exists())
                self.assertNotIn(LOCKS, names_under(self.wow_base))

    def test_lock_folder_linked_into_wow_folder_refuses_and_creates_nothing(self):
        link = self.temp / LOCKS
        self.link(self.wow / "Interface", link)
        for name, guard, filename in GUARDS:
            with self.subTest(guard=name):
                self.assert_link_refused(guard, self.game, link, filename=filename)
                self.assertEqual(sorted(p.name for p in (self.wow / "Interface").iterdir()), ["AddOns"])

    def test_canonical_hash_home_linked_into_wow_folder_refuses(self):
        home = installation_lock_home(self.game)
        self.assertEqual(home, self.expected_home(canonical_path(self.wow)))
        home.parent.mkdir(parents=True)  # The lock folder is real; only <hash> is a link.
        self.link(self.wow / "WTF", home)
        for name, guard, filename in GUARDS:
            with self.subTest(guard=name):
                self.assert_link_refused(guard, self.game, home, filename=filename)

    def test_older_spelling_home_linked_into_wow_folder_refuses_before_any_home_is_made(self):
        older = self.wow_base.parent / "WORLDO~1" / "_forever_"  # Never created; only a lock key.
        game = Game(self.wow, VERSION, selected=str(older))
        homes = library_module._lock_homes(game)
        self.assertEqual(homes, [self.expected_home(canonical_path(self.wow)), self.expected_home(older)])
        homes[1].parent.mkdir(parents=True)
        self.link(self.wow / "WTF" / "Account", homes[1])
        for name, guard, filename in GUARDS:
            with self.subTest(guard=name):
                self.assert_link_refused(guard, game, homes[1], filename=filename)
                # A4: refused before the canonical home was made, not after taking its lock.
                self.assertFalse(homes[0].exists())

    def test_lock_file_link_refuses_without_opening_the_target(self):
        home = installation_lock_home(self.game)
        home.mkdir(parents=True)
        config = self.wow / "WTF" / "SyntheticConfig.wtf"
        for name, guard, filename in GUARDS:
            for label, target in (("dangling", self.wow / "WTF" / f"new-{filename}"), ("existing", config)):
                with self.subTest(guard=name, target=label):
                    link = home / filename
                    self.file_link(target, link)
                    try:
                        self.assert_link_refused(guard, self.game, link, filename=filename, new_message=False)
                        self.assertFalse((self.wow / "WTF" / f"new-{filename}").exists())
                    finally:
                        link.unlink()

    def file_link(self, target, link):
        try:
            os.symlink(target, link)
        except OSError:
            self.skipTest("file symlinks unavailable (unprivileged Windows)")


CHILD = """
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace

sys.path.insert(0, sys.argv[1])
tempfile.tempdir = sys.argv[2]
from addon_files import LinkedPath
from portable_steward.library import installation_guard, update_job_guard

results = {}
for name, guard in (("installation_guard", installation_guard), ("update_job_guard", update_job_guard)):
    try:
        with guard(SimpleNamespace(root=Path(sys.argv[3]))):
            results[name] = "acquired"
    except LinkedPath as error:
        results[name] = "LinkedPath"
    except Exception as error:
        results[name] = type(error).__name__ + ": " + str(error)
print(json.dumps(results))
sys.exit(0 if set(results.values()) == {"LinkedPath"} else 1)
"""


@unittest.skipUnless(sys.platform == "win32", "requires Windows junctions")
class WindowsJunctionLockHomeTests(LockHomeFixture, unittest.TestCase):
    """KG-01g: real junctions (_winapi.CreateJunction) at TEMP, the lock folder and <hash>, in this process and in
    a separate Python process. Windows with 8.3 names only: the PC gate requires these to run, not skip."""

    def junction(self, target, link):
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
        self.addCleanup(remove_dir_link, link)

    def test_junction_at_temp_refuses_and_creates_nothing(self):
        junction = self.scratch / "JunctionTemp"
        self.junction(self.wow, junction)
        for label, temp in (("TEMP is the junction", junction), ("TEMP below the junction", junction / "Temp")):
            with self.subTest(temp=label):
                self.use_temp(temp)
                for name, guard, filename in GUARDS:
                    with self.subTest(guard=name):
                        self.assert_link_refused(guard, self.game, junction, filename=filename)
                        self.assertNotIn(LOCKS, names_under(self.wow_base))
                        self.assertFalse((self.wow / "Temp").exists())

    def test_junction_at_lock_folder_refuses_and_creates_nothing(self):
        junction = self.temp / LOCKS
        self.junction(self.wow / "Interface", junction)
        for name, guard, filename in GUARDS:
            with self.subTest(guard=name):
                self.assert_link_refused(guard, self.game, junction, filename=filename)

    def test_junction_at_hash_home_refuses(self):
        home = installation_lock_home(self.game)
        home.parent.mkdir(parents=True)
        self.junction(self.wow / "WTF", home)
        for name, guard, filename in GUARDS:
            with self.subTest(guard=name):
                self.assert_link_refused(guard, self.game, home, filename=filename)

    def test_separate_process_with_temp_behind_a_junction_refuses_and_creates_nothing(self):
        junction = self.scratch / "JunctionProfile"
        self.junction(self.wow, junction)
        before = tree_state(self.wow_base)
        result = subprocess.run([sys.executable, "-B", "-c", CHILD, str(TOOLS), str(junction / "Temp"), str(self.wow)],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8", timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout),
                         {"installation_guard": "LinkedPath", "update_job_guard": "LinkedPath"})
        self.assertEqual(tree_state(self.wow_base), before)
        self.assertFalse((self.wow / "Temp").exists())


class CleanLockHomeTests(LockHomeFixture, unittest.TestCase):
    """Negative controls: no link still locks in the same place, and a real busy is still busy."""

    def test_clean_temp_takes_both_guards_in_the_same_place(self):
        older = self.wow_base.parent / "WORLDO~1" / "_forever_"
        game = Game(self.wow, VERSION, selected=str(older))
        homes = [self.expected_home(canonical_path(self.wow)), self.expected_home(older)]
        self.assertEqual(installation_lock_home(game), homes[0])
        self.assertEqual(library_module._lock_homes(game), homes)
        before = tree_state(self.wow_base)
        with installation_guard(game):
            self.assertTrue(writer_lock_held(game))
            with update_job_guard(game):
                for home in homes:
                    self.assertEqual(sorted(p.name for p in home.iterdir()), ["update-job.lock", "writer.lock"])
        self.assertFalse(writer_lock_held(game))
        self.assertEqual(sorted(p.name for p in (self.temp / LOCKS).iterdir()), sorted(h.name for h in homes))
        self.assertEqual(tree_state(self.wow_base), before)

    def test_real_busy_is_still_busy_not_a_link_refusal(self):
        def held(*_args):
            raise PermissionError(errno.EACCES, "Permission denied")

        busy = SimpleNamespace(LK_NBLCK=2, LK_UNLCK=0, locking=held)
        with patch.dict(sys.modules, {"msvcrt": busy}):
            with self.assertRaisesRegex(UpdateJobBusy, "^Another update is running for this installation$"):
                with update_job_guard(self.game):
                    self.fail("A busy lease was acquired.")
            with self.assertRaises(StewardError) as raised:
                with installation_guard(self.game):
                    self.fail("A busy writer lock was acquired.")
        self.assertNotIsInstance(raised.exception, LinkedPath)
        self.assertEqual(str(raised.exception), "Steward is already open for this Windows account.")

    def test_writer_lock_held_is_false_when_the_home_is_linked(self):
        # (a) writer_lock_held catches StewardError: while the writer lock is held, a TEMP that now reaches the lock
        # home through a link reads as "not held", so Library.read() never stamps or moves a collection on its
        # account (fail-closed), and nothing is created through the link.
        linked_temp = self.scratch / "LinkedTemp"
        self.link(self.wow, linked_temp)
        with installation_guard(self.game):
            self.assertTrue(writer_lock_held(self.game))
            with patch("tempfile.tempdir", str(linked_temp)):
                self.assertFalse(writer_lock_held(self.game))
            self.assertTrue(writer_lock_held(self.game))
        self.assertNotIn(LOCKS, names_under(self.wow_base))


def scan_exclusive_calls(source, filename="<source>"):
    """(number of `exclusive(` calls, the calls whose first argument is not safe_path(...)). Allowed without it: a
    direct installation_lock_home(...) call (sibling_guard; its path is checked by _lock_home), and the one in
    _exclusive_all, whose `home` comes from `for home in _lock_homes(...)` (each is checked by _lock_home)."""
    tree = ast.parse(source, filename)
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}

    def name_of(node):
        return node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else None

    def checked(call):
        first = call.args[0] if call.args else None
        if isinstance(first, ast.Call) and name_of(first.func) in ("safe_path", "installation_lock_home"):
            return True
        node = call
        while node in parents and not isinstance(node, (ast.For, ast.FunctionDef)):
            node = parents[node]
        return (isinstance(first, ast.Name) and isinstance(node, ast.For) and isinstance(node.target, ast.Name)
                and node.target.id == first.id and isinstance(node.iter, ast.Call)
                and name_of(node.iter.func) == "_lock_homes")

    calls = sorted((node for node in ast.walk(tree)
                    if isinstance(node, ast.Call) and name_of(node.func) == "exclusive"), key=lambda node: node.lineno)
    return len(calls), [f"{filename}:{node.lineno}" for node in calls if not checked(node)]


class ExclusiveCallScanTests(unittest.TestCase):
    """Every lock home handed to exclusive() (which creates folders before its own link check) is checked first."""

    def test_every_exclusive_call_in_tools_gets_a_checked_path(self):
        found, calls = [], 0
        for path in sorted(TOOLS.rglob("*.py")):
            if TOOLS / "ci" in path.parents or "node_modules" in path.parts:
                continue
            source = path.read_text(encoding="utf-8")
            count, unchecked = scan_exclusive_calls(source, str(path.relative_to(TOOLS)))
            calls, found = calls + count, found + unchecked
        self.assertGreaterEqual(calls, 4)  # Not vacuous: the guards, the bridge, history and collection locks.
        self.assertEqual(found, [])

    def test_scan_catches_an_unchecked_path(self):
        unchecked = textwrap.dedent("""
            def bad(folder):
                with exclusive(Path(folder)):
                    pass
            def also_bad(game):
                for home in [Path(game.root)]:
                    stack.enter_context(exclusive(home, filename="x.lock"))
            def fine(folder):
                with library.exclusive(safe_path(folder)):
                    pass
            def _exclusive_all(game, filename="writer.lock"):
                for home in _lock_homes(game):
                    stack.enter_context(exclusive(home, filename=filename))
            """)
        self.assertEqual(scan_exclusive_calls(unchecked), (4, ["<source>:3", "<source>:7"]))

    def test_scan_accepts_installation_lock_home_and_still_flags_an_unchecked_path(self):
        # installation_lock_home(game) returns _lock_home's link-checked path (sibling_guard's siblings.lock). Only
        # a direct call is accepted: a bare name, or a call wrapping it, is still flagged, as is a plain Path.
        source = textwrap.dedent("""
            def sibling(game):
                with exclusive(installation_lock_home(game), filename="siblings.lock"):
                    pass
            def qualified(game):
                with library.exclusive(library.installation_lock_home(game)):
                    pass
            def bad(folder):
                with exclusive(Path(folder)):
                    pass
            def wrapped(game):
                with exclusive(Path(installation_lock_home(game)) / "x"):
                    pass
            def bare(home=installation_lock_home):
                with exclusive(home):
                    pass
            """)
        self.assertEqual(scan_exclusive_calls(source), (5, ["<source>:9", "<source>:12", "<source>:15"]))


if __name__ == "__main__":
    unittest.main()
