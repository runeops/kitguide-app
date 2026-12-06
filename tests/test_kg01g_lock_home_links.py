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

Review 1: the first tempfile.gettempdir() of a process (tempfile.tempdir None) probes TMPDIR, TEMP, TMP, then the OS
folders, by creating, writing and deleting a file in the first usable one, without a link check. The probe tests
reset tempfile.tempdir to None, point those variables at a link (os.environ patched), and spy on os.open so even a
created-then-deleted file in the link's target is seen.

Review 2: that probe moves on to the next candidate whenever creating its file fails, even in a writable folder (a
full disk), so it could still reach a later, unchecked link. The probe tests make the first candidate fail that way
(the os.open spy raises ENOSPC under it), check that tempfile's own probe never runs, and check that a linked
fallback the probe never reaches is not refused.

KG-01h (the first temp-folder probe is link-checked): Kitguide's own probe must choose what Python's would. It opens
with tempfile's flags (read-write, not write-only), names its file as briefly as Python does (8 characters), and an
already-set tempfile.tempdir (str or bytes) is returned as str, as gettempdir() does. A differential test runs
Kitguide's probe and Python's own _get_default_tempdir() under the same os.open spy over link-free first candidates
(clean, missing, a file, ENOSPC, EACCES, read-write denied) and requires the same choice and the same attempts. A
reached linked candidate also leaves every folder time in its target unchanged (folders aged first, so even a file
created and deleted again would show), and the refusal names the link even if safe_path's wording changes.
"""

import ast
from contextlib import contextmanager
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
TEMP_VARIABLES = ("TMPDIR", "TEMP", "TMP")  # The order tempfile's first gettempdir() probes them in.
PYTHON_NAME_CHARACTERS = "abcdefghijklmnopqrstuvwxyz0123456789_"  # tempfile._RandomNameSequence's, 8 per name.
AGED_NS = 978_307_200 * 10**9  # 2001-01-01: every folder time is set to this before a check, so any change shows.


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


def folders_under(root):
    """`root` and every folder below it (never following links), as real paths."""
    folders = [Path(root)]
    for folder, directories, _files in os.walk(root, followlinks=False):
        folders.extend(Path(folder, name) for name in directories if not is_link(Path(folder, name)))
    return folders


def age_folders(root):
    """KG-01h: set every folder time under `root` to AGED_NS, so creating (or creating and deleting) any entry in
    one of them changes its time detectably even on a file system with coarse times."""
    for folder in folders_under(root):
        os.utime(folder, ns=(AGED_NS, AGED_NS))


def folder_times(root):
    """KG-01h: {folder: modification time in ns} for `root` and every folder below it (links not followed)."""
    return {folder.relative_to(root).as_posix(): os.lstat(folder).st_mtime_ns for folder in folders_under(root)}


@contextmanager
def created_paths(failing=()):
    """Records the absolute path of every os.open call that may create a file (O_CREAT in its flags; tempfile's
    probe is one), then calls through, so a file created and deleted again is still seen. Review 2: a create under
    a folder in `failing` is recorded and then fails with ENOSPC (a full disk), so the probe moves on from it."""
    recorded, real_open = [], os.open

    def spy(path, flags, *args, **kwargs):
        if flags & os.O_CREAT:
            recorded.append(os.path.abspath(os.fsdecode(path)))
            if any(inside(recorded[-1], folder) for folder in failing):
                raise OSError(errno.ENOSPC, "No space left on device (test)", recorded[-1])
        return real_open(path, flags, *args, **kwargs)

    with patch("os.open", spy):
        yield recorded


@contextmanager
def python_probe_calls():
    """Review 2: counts runs of tempfile's own first-gettempdir() probe (it link-checks nothing), calling through."""
    calls, real_probe = [], tempfile._get_default_tempdir

    def counted():
        calls.append(True)
        return real_probe()

    with patch("tempfile._get_default_tempdir", counted):
        yield calls


def inside(path, root):
    path, root = os.path.normcase(str(path)), os.path.normcase(str(root))
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def created_inside(recorded, link, target):
    """The recorded paths inside `target`, spelled through `link` or reached by resolving it."""
    real_target = os.path.realpath(target)
    return [path for path in recorded if inside(path, link) or inside(os.path.realpath(path), real_target)]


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

    def fresh_temp_probe(self, **variables):
        """tempfile.tempdir None, so the next gettempdir() probes, with only `variables` of TMPDIR/TEMP/TMP set."""
        environ = patch.dict(os.environ)
        environ.start()
        self.addCleanup(environ.stop)
        for name in TEMP_VARIABLES:
            os.environ.pop(name, None)
        os.environ.update({name: str(value) for name, value in variables.items()})
        temp = patch("tempfile.tempdir", None)
        temp.start()
        self.addCleanup(temp.stop)

    def set_tempdir(self, value):
        """KG-01h: tempfile.tempdir set to `value` as given (str or bytes), restored by cleanup."""
        temp = patch("tempfile.tempdir", value)
        temp.start()
        self.addCleanup(temp.stop)

    def open_spy(self):
        """KG-01h: (recorded, rules). Every os.open that may create (O_CREAT) is recorded as (absolute path, flags);
        a rule (folder, fail) calls fail(flags, path) first for a create inside folder, which may raise. Then it calls
        through, so a file created and deleted again is still seen. Installed once per test, restored by cleanup;
        clear `recorded` and replace `rules` in place between cases."""
        recorded, rules, real_open = [], [], os.open

        def spy(path, flags, *args, **kwargs):
            if flags & os.O_CREAT:
                absolute = os.path.abspath(os.fsdecode(path))
                recorded.append((absolute, flags))
                for folder, fail in list(rules):
                    if inside(absolute, folder):
                        fail(flags, absolute)
            return real_open(path, flags, *args, **kwargs)

        spying = patch("os.open", spy)
        spying.start()
        self.addCleanup(spying.stop)
        return recorded, rules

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
            self.assertIn(f"({link})", str(error))  # KG-01h: the link itself, in its own place in the message.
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

    def test_first_gettempdir_probe_never_runs_in_a_linked_temp_variable(self):
        # Review 1: TMPDIR, TEMP or TMP is a link into the WoW folder and tempfile.tempdir is not set yet. Before the
        # fix, gettempdir() created, wrote and deleted a probe file inside the WoW folder before _lock_home refused.
        linked_temp = self.scratch / "LinkedTemp"
        self.link(self.wow, linked_temp)
        for variable in TEMP_VARIABLES:
            for name, guard, filename in GUARDS:
                with self.subTest(variable=variable, guard=name):
                    self.fresh_temp_probe(**{variable: linked_temp})
                    with created_paths() as recorded:
                        self.assert_link_refused(guard, self.game, linked_temp, filename=filename)
                    self.assertEqual(created_inside(recorded, linked_temp, self.wow_base), [])
                    self.assertNotIn(LOCKS, names_under(self.wow_base))

    def test_probe_failing_in_a_clean_first_temp_never_falls_through_to_a_linked_later_one(self):
        # Review 2: the first candidate is a clean, existing, writable folder, but creating the probe file there fails
        # (a full disk). The probe moves on to the next candidate, a link into the WoW folder. Before the fix only the
        # candidates up to the first writable one were checked, and Python's probe then wrote inside the target.
        full = self.scratch / "FullTemp"
        full.mkdir()
        linked_temp = self.scratch / "LinkedTemp"
        self.link(self.wow, linked_temp)
        for first, second in (("TMPDIR", "TEMP"), ("TEMP", "TMP")):
            for name, guard, filename in GUARDS:
                with self.subTest(first=first, second=second, guard=name):
                    self.fresh_temp_probe(**{first: full, second: linked_temp})
                    with created_paths(failing=[full]) as recorded, python_probe_calls() as probes:
                        self.assert_link_refused(guard, self.game, linked_temp, filename=filename)
                    self.assertEqual(created_inside(recorded, linked_temp, self.wow_base), [])
                    self.assertEqual(probes, [])  # Python's unchecked probe never ran.
                    self.assertTrue([path for path in recorded if inside(path, full)], recorded)  # It was tried.
                    self.assertEqual(list(full.iterdir()), [])
                    self.assertIsNone(tempfile.tempdir)
                    self.assertNotIn(LOCKS, names_under(self.wow_base))

    def test_no_usable_temp_candidate_is_file_not_found_and_creates_nothing(self):
        # Review 2: every candidate is unusable (missing, below a file, a file, a full disk). The same error as
        # tempfile's, without running tempfile's own probe again over the same (unchecked) candidates.
        full = self.scratch / "FullTemp"
        full.mkdir()
        a_file = self.scratch / "NotAFolder"
        a_file.write_bytes(b"fixture")
        missing = self.scratch / "Missing" / "Temp"
        listed = [str(missing), str(a_file / "Temp"), str(a_file), str(full)]
        for label in ("tempfile's candidate list", "the TMPDIR/TEMP/TMP fallback"):
            with self.subTest(candidates=label):
                if label == "tempfile's candidate list":
                    self.fresh_temp_probe()
                    candidates = patch("tempfile._candidate_tempdir_list", lambda: list(listed))
                else:
                    self.fresh_temp_probe(TMPDIR=missing, TEMP=a_file, TMP=full)
                    candidates = patch("tempfile._candidate_tempdir_list", None)  # The private helper is gone.
                candidates.start()
                self.addCleanup(candidates.stop)
                before = tree_state(self.scratch)
                with created_paths(failing=[full]) as recorded, python_probe_calls() as probes:
                    for name, guard, _filename in GUARDS:
                        with self.assertRaises(FileNotFoundError) as raised:
                            with guard(self.game):
                                self.fail(f"{name} was acquired without a temporary folder.")
                        self.assertEqual(raised.exception.errno, errno.ENOENT)
                        self.assertIn("No usable temporary directory found in", str(raised.exception))
                self.assertEqual(probes, [])
                self.assertIsNone(tempfile.tempdir)
                self.assertTrue([path for path in recorded if inside(path, full)], recorded)
                self.assertEqual(tree_state(self.scratch), before)  # Nothing anywhere, link targets included.
                self.assertEqual(tree_state(self.wow_base), self.pristine)

    def test_a_reached_linked_temp_candidate_creates_nothing_even_transiently(self):
        # KG-01h H1: TMPDIR, TEMP or TMP is (or is below) a link into the WoW folder and the first probe reaches it,
        # directly or after a clean first candidate failed (a full disk). Nothing is created in the target, not even
        # a probe file created and deleted again: no create through the link or into its real path, no folder time
        # changed anywhere in the WoW-shaped folder (aged first), and every file and the listing byte-identical.
        linked_temp = self.scratch / "LinkedTemp"
        self.link(self.wow, linked_temp)
        linked_profile = self.scratch / "LinkedProfile"
        self.link(self.wow / "Interface", linked_profile)
        full = self.scratch / "FullTemp"
        full.mkdir()
        recorded, rules = self.open_spy()
        rules.append((full, lambda _flags, path: self._fail(errno.ENOSPC, path)))
        cases = [({variable: linked_temp}, linked_temp) for variable in TEMP_VARIABLES]
        cases += [({"TMPDIR": full, "TEMP": linked_temp}, linked_temp),
                  ({"TEMP": linked_profile / "AppData" / "Local" / "Temp"}, linked_profile)]
        for variables, link in cases:
            for name, guard, filename in GUARDS:
                with self.subTest(variables=sorted(variables), guard=name):
                    age_folders(self.wow_base)
                    aged = folder_times(self.wow_base)
                    self.assertEqual(set(aged.values()), {AGED_NS})
                    self.fresh_temp_probe(**variables)
                    recorded.clear()
                    with python_probe_calls() as probes:
                        self.assert_link_refused(guard, self.game, link, filename=filename)
                    self.assertEqual(probes, [])
                    paths = [path for path, _flags in recorded]
                    self.assertEqual(created_inside(paths, link, self.wow_base), [])
                    self.assertEqual(created_inside(paths, link, self.wow), [])
                    self.assertEqual(folder_times(self.wow_base), aged)  # Not even a created-and-deleted file.
                    self.assertEqual(tree_state(self.wow_base), self.pristine)
                    self.assertIsNone(tempfile.tempdir)
                    self.assertEqual(list(full.iterdir()), [])

    def test_refusal_names_the_link_whatever_safe_path_words_its_error(self):
        # KG-01h (review 3 D10): the friendly message took the link from safe_path's text after ": ". If that wording
        # changes, the message still names the link itself (not the folder checked, not safe_path's text).
        real_safe_path = library_module.safe_path

        def reworded(path):
            try:
                return real_safe_path(path)
            except LinkedPath as error:
                raise LinkedPath("A linked folder was refused") from error

        rewording = patch.object(library_module, "safe_path", reworded)
        rewording.start()
        self.addCleanup(rewording.stop)
        linked_temp = self.scratch / "LinkedTemp"
        self.link(self.wow, linked_temp)
        linked_profile = self.scratch / "LinkedProfile"
        self.link(self.wow, linked_profile)
        for label, link, setup in (
                ("TEMP is the link", linked_temp, lambda: self.use_temp(linked_temp)),
                ("TEMP below the link", linked_profile, lambda: self.use_temp(linked_profile / "AppData" / "Temp")),
                ("first probe in a linked TEMP", linked_temp, lambda: self.fresh_temp_probe(TEMP=linked_temp))):
            for name, guard, filename in GUARDS:
                with self.subTest(case=label, guard=name):
                    setup()
                    error = self.assert_link_refused(guard, self.game, link, filename=filename)
                    self.assertNotIn("A linked folder was refused", str(error))

    @staticmethod
    def _fail(code, path):
        raise OSError(code, os.strerror(code) + " (test)", path)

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


PROBE_CHILD = """
import json
import os
import sys

recorded, real_open = [], os.open
failing = sys.argv[5] if len(sys.argv) > 5 else None  # Review 2: creates under this folder fail (a full disk).


def inside(path, root):
    path, root = os.path.normcase(path), os.path.normcase(root)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def spy(path, flags, *args, **kwargs):
    if flags & os.O_CREAT:
        recorded.append(os.path.abspath(os.fsdecode(path)))
        if failing is not None and inside(recorded[-1], failing):
            import errno
            raise OSError(errno.ENOSPC, "No space left on device (test)", recorded[-1])
    return real_open(path, flags, *args, **kwargs)


os.open = spy  # Before anything else is imported, so the very first gettempdir() probe is seen.
from pathlib import Path
import tempfile
from types import SimpleNamespace

sys.path.insert(0, sys.argv[1])
from addon_files import LinkedPath
from portable_steward.library import installation_guard, update_job_guard

link, target = sys.argv[2], os.path.realpath(sys.argv[3])
results, fresh = {}, []
for name, guard in (("installation_guard", installation_guard), ("update_job_guard", update_job_guard)):
    fresh.append(tempfile.tempdir is None)
    try:
        with guard(SimpleNamespace(root=Path(sys.argv[4]))):
            results[name] = "acquired"
    except LinkedPath:
        results[name] = "LinkedPath"
    except Exception as error:
        results[name] = type(error).__name__ + ": " + str(error)
found = [path for path in recorded if inside(path, link) or inside(os.path.realpath(path), target)]
print(json.dumps({"results": results, "fresh": fresh, "inside": found}))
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

    def test_separate_process_first_gettempdir_with_a_temp_variable_junction_writes_nothing(self):
        # Review 1: a fresh process (tempfile.tempdir None) whose TEMP (or TMP, TMPDIR) is a real junction into the
        # WoW folder. The child spies on os.open before importing anything, so a probe file created and deleted
        # inside the target is reported; after the fact only the tree hash could be checked.
        junction = self.scratch / "JunctionTemp"
        self.junction(self.wow, junction)
        before = tree_state(self.wow_base)
        for variable in TEMP_VARIABLES:
            with self.subTest(variable=variable):
                age_folders(self.wow_base)  # KG-01h H1: even a created-and-deleted probe file would change a time.
                aged = folder_times(self.wow_base)
                environment = {key: value for key, value in os.environ.items() if key.upper() not in TEMP_VARIABLES}
                environment[variable] = str(junction)
                result = subprocess.run(
                    [sys.executable, "-B", "-c", PROBE_CHILD, str(TOOLS), str(junction), str(self.wow_base),
                     str(self.wow)],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8", timeout=60, env=environment)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                report = json.loads(result.stdout)
                self.assertEqual(report["results"], {"installation_guard": "LinkedPath",
                                                     "update_job_guard": "LinkedPath"})
                self.assertEqual(report["fresh"], [True, True])  # Each guard ran with tempfile.tempdir unset.
                self.assertEqual(report["inside"], [])
                self.assertEqual(tree_state(self.wow_base), before)
                self.assertEqual(folder_times(self.wow_base), aged)
                self.assertNotIn(LOCKS, names_under(self.wow_base))

    def test_separate_process_probe_failing_in_first_temp_never_falls_through_to_a_junction(self):
        # Review 2: a fresh process whose first candidate (TMPDIR, or TEMP) is a clean, writable folder where the probe
        # file cannot be created (the child's spy fails it with ENOSPC, a full disk), and whose next candidate is a
        # real junction into the WoW folder. Nothing may be created inside the junction's target.
        junction = self.scratch / "JunctionTemp"
        self.junction(self.wow, junction)
        full = self.scratch / "FullTemp"
        full.mkdir()
        before = tree_state(self.wow_base)
        for first, second in (("TMPDIR", "TEMP"), ("TEMP", "TMP")):
            with self.subTest(first=first, second=second):
                age_folders(self.wow_base)  # KG-01h H1: even a created-and-deleted probe file would change a time.
                aged = folder_times(self.wow_base)
                environment = {key: value for key, value in os.environ.items() if key.upper() not in TEMP_VARIABLES}
                environment[first], environment[second] = str(full), str(junction)
                result = subprocess.run(
                    [sys.executable, "-B", "-c", PROBE_CHILD, str(TOOLS), str(junction), str(self.wow_base),
                     str(self.wow), str(full)],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8", timeout=60, env=environment)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                report = json.loads(result.stdout)
                self.assertEqual(report["results"], {"installation_guard": "LinkedPath",
                                                     "update_job_guard": "LinkedPath"})
                self.assertEqual(report["fresh"], [True, True])
                self.assertEqual(report["inside"], [])
                self.assertEqual(tree_state(self.wow_base), before)
                self.assertEqual(folder_times(self.wow_base), aged)
                self.assertEqual(list(full.iterdir()), [])
                self.assertNotIn(LOCKS, names_under(self.wow_base))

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

    def test_first_gettempdir_probe_in_a_clean_temp_variable_still_locks(self):
        # Control for the probe tests: TEMP is a clean folder and tempfile.tempdir is not set yet. The guards lock as
        # before, the probe runs in the clean folder, and nothing is refused.
        clean = self.scratch / "CleanTemp"
        clean.mkdir()
        self.fresh_temp_probe(TEMP=clean)
        with created_paths() as recorded:
            with installation_guard(self.game):
                with update_job_guard(self.game):
                    home = installation_lock_home(self.game)
                    self.assertEqual(sorted(p.name for p in home.iterdir()), ["update-job.lock", "writer.lock"])
        self.assertEqual(tempfile.tempdir, str(clean))
        self.assertEqual(home, self.expected_home(canonical_path(self.wow)))
        self.assertEqual(home.parent.parent, clean)
        self.assertTrue([path for path in recorded if Path(path).parent == clean], recorded)  # The probe ran there.
        self.assertEqual(tree_state(self.wow_base), self.pristine)

    def test_probe_failing_in_the_first_temp_moves_on_to_a_clean_second_one(self):
        # Review 2: the first candidate's probe fails (a full disk), the second is clean: the guards lock in the
        # second, as Python's own probe would choose, and only the failed attempt touched the first.
        full, clean = self.scratch / "FullTemp", self.scratch / "CleanTemp"
        full.mkdir()
        clean.mkdir()
        self.fresh_temp_probe(TMPDIR=full, TEMP=clean)
        with created_paths(failing=[full]) as recorded, python_probe_calls() as probes:
            with installation_guard(self.game):
                with update_job_guard(self.game):
                    home = installation_lock_home(self.game)
                    self.assertEqual(sorted(p.name for p in home.iterdir()), ["update-job.lock", "writer.lock"])
        self.assertEqual(probes, [])
        self.assertEqual(tempfile.tempdir, str(clean))
        self.assertEqual(home.parent.parent, clean)
        attempts = [path for path in recorded if inside(path, full)]
        self.assertEqual([Path(path).parent for path in attempts], [full])  # One failed probe attempt, nothing else.
        self.assertEqual(list(full.iterdir()), [])
        self.assertEqual(tree_state(self.wow_base), self.pristine)

    def test_a_linked_fallback_that_is_never_reached_is_not_refused(self):
        # Review 2: no false refusal. The first candidate is clean and usable; a later one (TMP) is a link into the
        # WoW folder. The probe never reaches it, so Kitguide neither refuses nor writes there.
        clean = self.scratch / "CleanTemp"
        clean.mkdir()
        linked_temp = self.scratch / "LinkedTemp"
        self.link(self.wow, linked_temp)
        self.fresh_temp_probe(TMPDIR=clean, TMP=linked_temp)
        with created_paths() as recorded, python_probe_calls() as probes:
            with installation_guard(self.game):
                with update_job_guard(self.game):
                    home = installation_lock_home(self.game)
                    self.assertEqual(sorted(p.name for p in home.iterdir()), ["update-job.lock", "writer.lock"])
        self.assertEqual(probes, [])
        self.assertEqual(tempfile.tempdir, str(clean))
        self.assertEqual(home.parent.parent, clean)
        self.assertEqual(created_inside(recorded, linked_temp, self.wow_base), [])
        self.assertEqual(tree_state(self.wow_base), self.pristine)

    def test_temp_root_sets_tempfile_tempdir_to_the_checked_candidate(self):
        # Review 2: after _temp_root's own probe, tempfile.tempdir is the folder it checked and probed, so the later
        # whole-path check and every tempfile user agree, and Python's own probe never runs afterwards.
        clean = self.scratch / "CleanTemp"
        clean.mkdir()
        self.fresh_temp_probe(TEMP=clean)
        with created_paths() as recorded, python_probe_calls() as probes:
            self.assertEqual(library_module._temp_root(), str(clean))
            self.assertEqual(tempfile.tempdir, str(clean))
            self.assertEqual(tempfile.gettempdir(), str(clean))
            self.assertEqual(library_module._temp_root(), str(clean))
            self.assertEqual(installation_lock_home(self.game).parent.parent, clean)
        self.assertEqual(probes, [])
        self.assertEqual([Path(path).parent for path in recorded], [clean])  # One probe file, in the checked folder.
        self.assertEqual(list(clean.iterdir()), [])  # And it was removed again.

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


def fail_with(code, *, read_write_only=False):
    """A spy rule: a create fails with `code` (EACCES is a PermissionError); with read_write_only, only a create
    that asks for read access (O_RDWR) fails, as in a folder whose access list grants write but not read."""
    def fail(flags, path):
        if not read_write_only or flags & os.O_RDWR:
            raise OSError(code, os.strerror(code) + " (test)", path)
    return fail


class PythonProbeFidelityTests(LockHomeFixture, unittest.TestCase):
    """KG-01h: for link-free candidates Kitguide's first probe chooses what Python's own probe chooses (H2), and a
    pre-set tempfile.tempdir is honoured and returned as str (H3)."""

    def probes_in(self, recorded, folder):
        return [(path, flags) for path, flags in recorded if Path(path).parent == Path(folder)]

    def test_probe_opens_read_write_with_pythons_flags(self):
        # Review 3 Medium: the probe opened write-only, so a folder granting write but not read passed it, where
        # Python's probe (and exclusive()'s "a+b" open later) needs read-write and moves on.
        if hasattr(tempfile, "_bin_openflags"):
            self.assertEqual(library_module._PROBE_FLAGS, tempfile._bin_openflags)
        clean = self.scratch / "CleanTemp"
        clean.mkdir()
        self.fresh_temp_probe(TEMP=clean)
        recorded, _rules = self.open_spy()
        self.assertEqual(library_module._temp_root(), str(clean))
        probes = self.probes_in(recorded, clean)
        self.assertEqual(len(probes), 1, recorded)
        flags = probes[0][1]
        self.assertTrue(flags & os.O_RDWR, hex(flags))
        self.assertFalse(flags & os.O_WRONLY, hex(flags))
        self.assertTrue(flags & os.O_EXCL, hex(flags))
        self.assertEqual(flags, library_module._PROBE_FLAGS)

    def test_probe_file_name_is_as_short_as_pythons(self):
        # Review 3 D5: a 47-character probe name can fail near MAX_PATH in a candidate where Python's 8-character
        # name fits, so the two probes would choose different folders.
        clean = self.scratch / "CleanTemp"
        clean.mkdir()
        self.fresh_temp_probe(TEMP=clean)
        recorded, _rules = self.open_spy()
        self.assertEqual(library_module._temp_root(), str(clean))
        probes = self.probes_in(recorded, clean)
        self.assertEqual(len(probes), 1, recorded)
        name = Path(probes[0][0]).name
        self.assertEqual(len(name), 8, name)
        self.assertLessEqual(set(name), set(PYTHON_NAME_CHARACTERS), name)
        self.assertEqual(list(clean.iterdir()), [])

    def test_a_preset_tempdir_str_or_bytes_is_honoured_and_returned_as_str(self):
        # Review 3 Low: gettempdir() returns tempfile.tempdir through os.fsdecode, so a bytes value works at base.
        # Both early returns of _temp_root (before and after waiting for tempfile's lock) must do the same.
        expected = installation_lock_home(self.game)  # tempfile.tempdir is str(self.temp) here.
        self.assertEqual(expected.parent.parent, self.temp)
        recorded, _rules = self.open_spy()
        for label, value in (("str", str(self.temp)), ("bytes", os.fsencode(str(self.temp)))):
            with self.subTest(tempdir=label):
                self.set_tempdir(value)
                with python_probe_calls() as probes:
                    root = library_module._temp_root()
                    self.assertIsInstance(root, str)
                    self.assertEqual(root, str(self.temp))
                    self.assertEqual(installation_lock_home(self.game), expected)
                    self.assertEqual(library_module._lock_homes(self.game), [expected])
                    with installation_guard(self.game):
                        with update_job_guard(self.game):
                            self.assertEqual(sorted(p.name for p in expected.iterdir()),
                                             ["update-job.lock", "writer.lock"])
                self.assertEqual(probes, [])
                self.assertEqual(tempfile.tempdir, value)  # Honoured as set, not replaced.
        self.assertEqual(self.probes_in(recorded, self.temp), [])  # No probe ran.
        for label, value in (("str", str(self.temp)), ("bytes", os.fsencode(str(self.temp)))):
            with self.subTest(tempdir=label, set_while_waiting=True):
                # Another thread's gettempdir() finishes its probe while _temp_root waits for tempfile's lock.
                self.fresh_temp_probe(TEMP=self.scratch / "NeverProbed")
                self.patch_once_lock(value)
                recorded.clear()
                root = library_module._temp_root()
                self.assertIsInstance(root, str)
                self.assertEqual(root, str(self.temp))
                self.assertEqual(installation_lock_home(self.game), expected)
                self.assertEqual(recorded, [])

    def patch_once_lock(self, value):
        """tempfile's once-lock, replaced by one that sets tempfile.tempdir to `value` when it is entered."""
        class SetWhileWaiting:
            def __enter__(self_):
                tempfile.tempdir = value  # Inside the tempfile.tempdir patch, so restored by its cleanup.
                return self_

            def __exit__(self_, *_exc):
                return False

        once = patch("tempfile._once_lock", SetWhileWaiting())
        once.start()
        self.addCleanup(once.stop)

    def test_temp_root_chooses_what_pythons_own_probe_chooses(self):
        # KG-01h H2 (differential): over link-free states of the first candidate, with a clean second one, Kitguide's
        # probe and Python's own _get_default_tempdir() (fresh tempfile.tempdir, the same variables, the same os.open
        # spy) choose the same folder after the same attempts (folder and open flags of each create). One stated
        # difference: a candidate below a file cannot be link-checked, so Kitguide skips it without opening anything
        # where Python's open is tried and fails (off Windows); the attempts are compared without that folder.
        a_file = self.scratch / "NotAFolder"
        a_file.write_bytes(b"fixture")
        states = {  # label: (first candidate, or None for a new empty folder; spy rule for creates in it)
            "clean and writable": (None, None),
            "missing": (self.scratch / "Missing" / "Temp", None),
            "a file": (a_file, None),
            "below a file": (a_file / "Temp", None),
            "ENOSPC on create": (None, fail_with(errno.ENOSPC)),
            "EACCES on create": (None, fail_with(errno.EACCES)),
            "read-write create denied": (None, fail_with(errno.EACCES, read_write_only=True)),
        }
        recorded, rules = self.open_spy()
        for index, (label, (first, fail)) in enumerate(states.items()):
            with self.subTest(first=label):
                if first is None:
                    first = self.scratch / f"First{index}"
                    first.mkdir()
                second = self.scratch / f"Second{index}"
                second.mkdir()
                rules[:] = [(first, fail)] if fail is not None else []
                before = tree_state(self.scratch)

                self.fresh_temp_probe(TMPDIR=first, TEMP=second)
                recorded.clear()
                with python_probe_calls() as probes:
                    ours = library_module._temp_root()
                self.assertEqual(probes, [])
                ours_attempts = [(os.path.dirname(path), flags) for path, flags in recorded]

                self.set_tempdir(None)
                recorded.clear()
                pythons = tempfile._get_default_tempdir()
                python_attempts = [(os.path.dirname(path), flags) for path, flags in recorded]

                self.assertEqual(ours, pythons)
                if label == "below a file":
                    ours_attempts = [attempt for attempt in ours_attempts if not inside(attempt[0], first)]
                    python_attempts = [attempt for attempt in python_attempts if not inside(attempt[0], first)]
                self.assertEqual(ours_attempts, python_attempts)
                self.assertEqual(ours, str(first) if label == "clean and writable" else str(second))
                self.assertEqual(tree_state(self.scratch), before)  # Every probe file was removed again.
        self.assertEqual(tree_state(self.wow_base), self.pristine)

    def test_a_first_temp_denying_read_write_creates_is_skipped_and_the_guards_lock_in_the_second(self):
        # Review 3 Medium: a first candidate that grants write but not read (an access list) fails Python's
        # read-write probe, so Python moves on; Kitguide must too, and lock in the second candidate.
        write_only, clean = self.scratch / "WriteOnlyTemp", self.scratch / "CleanTemp"
        write_only.mkdir()
        clean.mkdir()
        self.fresh_temp_probe(TMPDIR=write_only, TEMP=clean)
        recorded, rules = self.open_spy()
        rules.append((write_only, fail_with(errno.EACCES, read_write_only=True)))
        with python_probe_calls() as probes:
            with installation_guard(self.game):
                with update_job_guard(self.game):
                    home = installation_lock_home(self.game)
                    self.assertEqual(sorted(p.name for p in home.iterdir()), ["update-job.lock", "writer.lock"])
        self.assertEqual(probes, [])
        self.assertEqual(tempfile.tempdir, str(clean))
        self.assertEqual(home.parent.parent, clean)
        self.assertTrue(self.probes_in(recorded, write_only), recorded)  # It was tried, read-write, and denied.
        self.assertEqual(list(write_only.iterdir()), [])
        self.assertEqual(tree_state(self.wow_base), self.pristine)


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
