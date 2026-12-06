"""KG-01f: sibling writers bind under one per-collection sibling lock that the mover also takes.

Every writer of a collection sibling (`.protected.json`, `.sources.json`, `.features.json`, `.updates.json`,
`.last-update.json`, `.change-history.json`) binds its path with Library.sibling(suffix): the sibling lock, then a
fresh _locate(), rebound once to where the collection is now, or refused (a hold keeps its issue_kind; busy is
SiblingBusy). The mover holds the same lock for the whole move. A stray sibling beside a tombstone that names this
collection and differs from the canonical one holds (installation_changed) on every read; it is never moved or
merged.

Invariants: S1 no sibling write lands beside a tombstone or a post-switch `from` file (every writer, every state);
S2 a refused write writes nothing of its own (libraries/ is byte-identical to what the locked read() before it
leaves; the KG-01e M1 stamp belongs to that read, under writer.lock, and siblings.lock does not gate it); S3 writer
busy means nothing moves now (nothing planned, copied, switched, tombstoned or retired; the stamp step may still run),
mover busy means the writer refuses; S4 the stray backstop and its two manual exits; S5 the writer list is derived from code;
S6 nothing outside libraries/ is written by the binding (the lock lives in the existing installation lock home).

A second Library object stands in for a second process. Off Windows, msvcrt is replaced by FakeMsvcrt, which keeps
Windows' per-handle semantics (a second handle on a locked file is refused), so lock contention is real here; the
Windows-only test takes the lock from a real second process (the PC gate runs it). Synthetic folders under TEMP
only; never a real WoW folder.
"""

import ast
from contextlib import nullcontext
import errno
import json
import os
from pathlib import Path
import subprocess
import sys
import textwrap
import types
import unittest
from unittest.mock import patch
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from addon_files import StewardError, canonical_path, digest, write_json
from addon_workflow import identity
from desktop_bridge import Desktop
import feature_plan as feature_plan_module
import feature_preferences
import harness_state
import project_store
from portable_steward import desktop_updates, discovery
from portable_steward import library as library_module
from portable_steward.change_history import ChangeHistory
from portable_steward.library import LIBRARY_SIBLINGS, Library, installation_guard, installation_identity
from test_kg01c_installation_identity import VERSION
from test_kg01e_library_rekey import HELD, KEY, PACKAGES, Crash, RekeyLayout, tree

TOOLS = Path(__file__).resolve().parents[1] / "tools"
STATES = ("moved", "switched", "tombstoned", "done", "hold")


def tree_without_lock_bytes(folder):
    """tree(), but a `*.lock` file is listed without its bytes. On Windows a byte-range lock held by the mover (a
    sibling's .lock file in libraries/) makes read_bytes() raise PermissionError from the same process; a lock
    file carries no state, so its name is compared and its bytes are not."""
    return {name: (None if name.endswith(".lock") else data) for name, data in
            ((path.relative_to(folder).as_posix(), path.read_bytes() if path.is_file() and path.suffix != ".lock" else None)
             for path in sorted(folder.rglob("*")))} if folder.exists() else {}


class FakeMsvcrt(types.ModuleType):
    """msvcrt.locking with Windows' semantics inside one process: a byte-range lock belongs to its handle, so a
    second handle on the same file (another window, another Library) is refused with EACCES. Linux only."""
    LK_NBLCK, LK_UNLCK = 2, 0

    def __init__(self):
        super().__init__("msvcrt")
        self.held = {}

    def locking(self, descriptor, mode, _length):
        path = os.readlink(f"/proc/self/fd/{descriptor}")
        if mode == self.LK_UNLCK:
            self.held.pop(path, None)
            return
        if self.held.get(path, descriptor) != descriptor:
            raise OSError(errno.EACCES, "Permission denied (FakeMsvcrt)")
        self.held[path] = descriptor


def real_locks():
    """The real msvcrt on Windows; FakeMsvcrt elsewhere (the box stub is a no-op)."""
    if os.name == "nt":
        return nullcontext()
    if not os.path.isdir("/proc/self/fd"):
        raise unittest.SkipTest("no /proc/self/fd to map a lock handle to its file")
    return patch.dict(sys.modules, {"msvcrt": FakeMsvcrt()})


class SiblingLayout(RekeyLayout):
    def setUp(self):
        super().setUp()
        locks = real_locks()
        locks.__enter__()
        self.addCleanup(locks.__exit__, None, None, None)

    def fresh(self):
        """A new synthetic game folder and home (one per state), as CrashTests.fresh does."""
        self.make_layout()
        self.libraries, self.alias = self.home / "libraries", self.base.parent / "WORLDO~1" / "_forever_"

    def stale(self):
        """A Library opened through the old spelling before any move: `file` is the old key."""
        library = Library(self.home, self.game(self.alias))
        self.assertEqual(library.file, self.old)
        return library

    def put_in(self, state):
        """The second window: its own Library moves the collection, is interrupted at `state`, or moves it and the
        moved file is then replaced (a Rule T hold)."""
        mover = Library(self.home, self.game(self.alias))
        if state in ("switched", "tombstoned", "done"):
            def checkpoint(point):
                if point == f"migration_{state}":
                    raise Crash(point)

            mover.checkpoint = checkpoint
            with self.assertRaises(Crash):
                self.locked_read(mover)
            self.assertEqual(json.loads(self.new.with_suffix(".migration.json").read_bytes())["state"], state)
            return
        self.locked_read(mover)
        self.assertFalse(self.new.with_suffix(".migration.json").exists())
        self.assertEqual(json.loads(self.old.read_bytes())["moved_to"], self.new.name)
        if state == "hold":
            self.collection(self.new, packages={})  # Unstamped: Rule T holds on every spelling.

    def desktop(self, library):
        desktop = Desktop(self.home)
        desktop.library, desktop.installation_state = library, "connected"
        return desktop

    def stamped_alias(self):
        """A stamped legacy collection with every sibling: the move needs no stamp step first."""
        self.collection(self.old, installation=str(canonical_path(self.root)))
        return self.siblings(self.old)

    def assert_refused_hold(self, caught, result):
        self.assertTrue(result == "refused" or (caught is not None and caught.issue_kind == HELD),
                        f"not refused as a hold: {caught!r} {result!r}")


class WriterStateTests(SiblingLayout, unittest.TestCase):
    """S1 and S2, one writer at a time, each in every state. The writer reads before the second window moves (or
    is interrupted, or is held), then saves: a two-Library interleaving per writer."""

    def drive(self, suffix, writer, expect, *, setup=None, strict=True, rebinds=True, game_writes=False):
        for state in STATES:
            with self.subTest(state=state):
                self.fresh()
                siblings = (setup or self.legacy_alias)()
                stale = self.stale()
                game_before = tree(self.base)
                done = {}

                def move():
                    self.assertNotIn("before", done, "the writer moved twice")
                    self.put_in(state)
                    done["before"] = tree(self.libraries)

                caught, result = None, None
                try:
                    result = writer(stale, move)
                except StewardError as error:
                    caught = error
                self.assertIn("before", done, "the writer never let the second window move")
                after = tree(self.libraries)
                if not game_writes:
                    self.assertEqual(tree(self.base), game_before)  # S6: the game folder is never written.
                if state == "hold":
                    self.assert_refused_hold(caught, result)
                    self.assertEqual(after, done["before"])  # S2: byte-identical libraries/.
                    continue
                self.assertIsNone(caught)
                self.assertNotEqual(result, "refused")
                target = self.new.with_suffix(suffix)
                expect(json.loads(target.read_bytes()))
                old = self.old.with_suffix(suffix)
                self.assertTrue(not old.exists() or old.read_bytes() == siblings[suffix],
                                "a save landed beside the old (from) collection")
                if strict:
                    changed = {name for name in done["before"].keys() | after.keys()
                               if done["before"].get(name) != after.get(name)
                               and not any(part.endswith(".lock") for part in name.split("/"))}
                    self.assertEqual(changed, {target.name})  # Lock files carry no state.
                if rebinds:
                    self.assertEqual(stale.file, self.new)  # Rebound once.
                # The move finishes with no hold, and the save is still in the canonical sibling.
                self.locked_read(Library(self.home, self.game(self.alias)))
                self.assertFalse(self.new.with_suffix(".migration.json").exists())
                for other in LIBRARY_SIBLINGS:
                    self.assertFalse(self.old.with_suffix(other).exists(), other)
                expect(json.loads(target.read_bytes()))
                Library(self.home, self.game(self.alias)).read()  # Lockless: no stray hold either.

    # --- desktop_bridge.py ------------------------------------------------------------------------------------

    def test_begin_saves_the_last_update_beside_the_collection_as_it_is_now(self):
        def writer(stale, move):
            desktop = self.desktop(stale)
            desktop.job = {"id": "previous-update", "action": "update", "state": "complete",
                           "target": identity(str(installation_identity(stale.game.root)))}
            move()
            desktop._begin("apply")

        self.drive(".last-update.json", writer, lambda doc: self.assertEqual(doc["id"], "previous-update"))

    def test_check_saves_the_update_cache_it_read_beside_the_collection_as_it_is_now(self):
        def writer(stale, move):
            desktop = self.desktop(stale)

            def offline():
                move()  # The first window read the cache; the second moves while the publishers are checked.
                raise StewardError("Publisher check unavailable (KG-01f test).")

            with patch.object(Desktop, "workflow", side_effect=offline):
                try:
                    desktop.check()
                except StewardError as error:
                    if error.issue_kind:
                        raise

        def expect(doc):
            self.assertEqual(doc["items"], {KEY: {"state": "Current"}})  # Nothing the first window read is lost.
            self.assertIn("last_attempt_at", doc)

        self.drive(".updates.json", writer, expect)

    def test_feature_plan_save_rebinds_once_and_keeps_the_revision(self):
        def writer(stale, move):
            plan = self.desktop(stale).feature_plan()
            revision = plan.snapshot()["revision"]
            move()
            plan.change({"action": "save", "name": "Raid frames", "revision": revision})

        self.drive(".features.json", writer, self.expect_raid_frames)

    def expect_raid_frames(self, doc):
        self.assertIn("Maps", doc["features"])
        self.assertIn("Raid frames", [row.get("name") for row in doc["features"].values()])

    # --- feature_preferences.py, project_store.py -------------------------------------------------------------

    def dashboard(self):
        root = self.long_root("KG01F dashboard ")
        write_json(root / "reports/shared-store.json", {"schema": 1, "home": str(self.home),
                                                         "game": str(canonical_path(self.root))})
        write_json(root / "reports/session-state.json", {"target": {"game_root": str(canonical_path(self.root)),
                                                                    "build": VERSION}})
        return root

    def test_feature_preferences_save_rebinds_once(self):
        def writer(stale, move):
            with patch.object(project_store, "native", return_value=stale):
                plan = feature_preferences.store(self.dashboard())
                revision = plan.snapshot()["revision"]
                move()
                plan.change({"action": "save", "name": "Raid frames", "revision": revision})

        self.drive(".features.json", writer, self.expect_raid_frames)

    def test_connect_saves_the_plan_beside_the_settled_collection(self):
        def writer(stale, move):
            root = self.dashboard()
            (root / "reports/shared-store.json").unlink()
            write_json(root / "reports/addon-lock.json", {"packages": [
                {"key": "fixture", "package_status": "installed", "folders": ["Fixture"]}]})
            write_json(root / "config/feature-preferences.json", {"schema_version": 2, "features": {
                "raids": {"name": "Raid frames", "owner": "", "supports": []}}})
            move()
            with patch.object(project_store, "Game", side_effect=lambda *_args: stale.game), \
                    patch.object(harness_state, "ROOT", root):  # The dashboard's own TEMP workspace.
                project_store.connect(root, self.home)

        self.drive(".features.json", writer, self.expect_raid_frames, strict=False, rebinds=False)

    def test_a_busy_sibling_lock_refuses_connect_before_it_writes_anything(self):
        """S2 (review 1): a first connection to an already canonical, already stamped collection, with a dashboard
        plan to carry over, while another window holds the sibling lock: refused before its first write, so it
        writes nothing of its own. The collection is stamped, so the locked read() before the refusal writes nothing
        either: the collection, its siblings, the dashboard's evidence and binding, and the home are all
        byte-identical; a retry connects. An unstamped collection (the read's stamp is the one change) is
        test_a_busy_sibling_lock_refuses_connect_leaving_only_what_a_locked_read_writes."""
        self.collection(self.new, installation=str(canonical_path(self.root)))
        self.siblings(self.new)
        root = self.dashboard()
        (root / "reports/shared-store.json").unlink()
        write_json(root / "reports/addon-lock.json", {"packages": [
            {"key": "fixture", "package_status": "installed", "folders": ["Fixture"]}]})
        write_json(root / "reports/update-watch.json", {"items": []})
        write_json(root / "config/feature-preferences.json", {"schema_version": 2, "features": {
            "raids": {"name": "Raid frames", "owner": "", "supports": []}}})
        game = self.game()
        libraries, dashboard, home = tree(self.libraries), tree(root), tree(self.home, skip=("libraries",))
        with patch.object(project_store, "Game", side_effect=lambda *_args: game), \
                patch.object(harness_state, "ROOT", root):
            with library_module.sibling_guard(game):  # Another window is saving a sibling.
                with self.assertRaises(library_module.SiblingBusy) as caught:
                    project_store.connect(root, self.home)
            self.assertEqual(str(caught.exception), library_module.SIBLING_BUSY)
            self.assertEqual(tree(self.libraries), libraries)  # S2: byte-identical libraries/.
            self.assertEqual(tree(root), dashboard)  # No migration evidence, no binding.
            self.assertEqual(tree(self.home, skip=("libraries",)), home)
            project_store.connect(root, self.home)  # Retried with the lock free: connects.
        self.assertTrue((root / "reports/shared-store.json").is_file())
        self.assertTrue((root / "reports/shared-store-migration/before.json").is_file())
        self.assertEqual(json.loads(self.new.read_bytes())["packages"][KEY]["project_key"], "fixture")
        self.assertEqual(set(json.loads(self.new.with_suffix(".features.json").read_bytes())["features"]),
                         {"Maps", "raids"})

    def test_a_busy_sibling_lock_refuses_connect_leaving_only_what_a_locked_read_writes(self):
        """S2 (review pub-3): the same refused first connection, but the canonical collection has no stamp yet.
        connect's locked read() stamps it (KG-01e M1, under writer.lock; siblings.lock does not gate the stamp)
        before connect takes the sibling lock. That stamp is the only change: the collection is the original plus
        its canonical root, and the rest of libraries/, the dashboard and the home are byte-identical. A bare locked
        read afterwards writes nothing; a retry with the lock free connects."""
        original = json.loads(self.collection(self.new).read_bytes())
        self.assertNotIn("installation", original)
        self.siblings(self.new)
        root = self.dashboard()
        (root / "reports/shared-store.json").unlink()
        write_json(root / "reports/addon-lock.json", {"packages": [
            {"key": "fixture", "package_status": "installed", "folders": ["Fixture"]}]})
        write_json(root / "reports/update-watch.json", {"items": []})
        write_json(root / "config/feature-preferences.json", {"schema_version": 2, "features": {
            "raids": {"name": "Raid frames", "owner": "", "supports": []}}})
        game = self.game()
        canon = str(canonical_path(self.root))
        libraries = tree_without_lock_bytes(self.libraries)
        dashboard, home = tree(root), tree(self.home, skip=("libraries",))
        with patch.object(project_store, "Game", side_effect=lambda *_args: game), \
                patch.object(harness_state, "ROOT", root):
            with library_module.sibling_guard(game):  # Another window is saving a sibling.
                with self.assertRaises(library_module.SiblingBusy) as caught:
                    project_store.connect(root, self.home)
                after = tree_without_lock_bytes(self.libraries)
            self.assertEqual(str(caught.exception), library_module.SIBLING_BUSY)
            changed = {name for name in libraries.keys() | after.keys() if libraries.get(name) != after.get(name)}
            self.assertEqual(changed, {self.new.name})  # The read's stamp is the only write.
            self.assertEqual(json.loads(self.new.read_bytes()), {**original, "installation": canon})
            self.assertEqual(tree(root), dashboard)  # No migration evidence, no binding.
            self.assertEqual(tree(self.home, skip=("libraries",)), home)
            self.locked_read(Library(self.home, game))  # A bare locked read: already stamped, writes nothing.
            self.assertEqual(tree_without_lock_bytes(self.libraries), after)
            project_store.connect(root, self.home)  # Retried with the lock free: connects.
        self.assertTrue((root / "reports/shared-store.json").is_file())
        self.assertTrue((root / "reports/shared-store-migration/before.json").is_file())
        connected = json.loads(self.new.read_bytes())
        self.assertEqual(connected["installation"], canon)
        self.assertEqual(connected["packages"][KEY]["project_key"], "fixture")
        self.assertEqual(set(json.loads(self.new.with_suffix(".features.json").read_bytes())["features"]),
                         {"Maps", "raids"})

    def test_every_writer_refused_while_busy_writes_nothing_before_the_refusal(self):
        """S2/S3 (review 1 audit): another window holds the sibling lock; each writer action refuses before any write
        of its own: libraries/ and the rest of the home are byte-identical. The update's cache save (a refused
        projection keeps the committed update) and connect have their own tests."""
        self.collection(self.new, installation=str(canonical_path(self.root)))
        self.siblings(self.new)
        self.linked_addon()
        library = Library(self.home, self.game())
        desktop = self.desktop(library)
        plan = desktop.feature_plan()
        root = self.dashboard()
        with patch.object(project_store, "native", return_value=library):
            preferences = feature_preferences.store(root)
        token = "d" * 32
        library.completed_proofs = lambda _state: [{"id": token, "sha256": "e" * 64}]
        library.completed_record = lambda _token, _digest: (
            {"game": str(library.game.root), "build": library.game.version,
             "packages_before": {KEY: {"version": "1.0"}}, "packages_after": {KEY: {"version": "2.0"}}}, "f" * 64)

        def check():
            with patch.object(Desktop, "workflow", side_effect=StewardError("Publisher check unavailable (KG-01f).")):
                desktop.check()

        def begin():
            desktop.job = {"id": "previous-update", "action": "update", "state": "complete",
                           "target": identity(str(installation_identity(library.game.root)))}
            desktop._begin("apply")

        def history():
            entry = {"id": KEY, "name": "Fixture", "from_version": "1.0", "to_version": "2.0", "notes": ""}
            if not ChangeHistory(library).record(token, entry):
                raise library_module.SiblingBusy("refused")  # record() reports a refusal as False.

        writers = {
            "Desktop.check": check,
            "Desktop._begin": begin,
            "link_existing": lambda: discovery.link_existing(library, "Linked", "https://github.com/example/linked"),
            "FeaturePlan.change": lambda: plan.change({"action": "save", "name": "Raid frames",
                                                       "revision": plan.snapshot()["revision"]}),
            "feature_preferences": lambda: preferences.change({"action": "save", "name": "Raid frames",
                                                               "revision": preferences.snapshot()["revision"]}),
            "ChangeHistory.record": history,
        }
        libraries, home, dashboard = tree(self.libraries), tree(self.home, skip=("libraries",)), tree(root)
        for name, writer in writers.items():
            with self.subTest(writer=name):
                with library_module.sibling_guard(library.game):
                    with self.assertRaises(library_module.SiblingBusy):
                        writer()
                self.assertEqual(tree(self.libraries), libraries)  # S2: byte-identical libraries/.
                self.assertEqual(tree(self.home, skip=("libraries",)), home)
                self.assertEqual(tree(root), dashboard)

    def test_shared_project_library_file_follows_the_native_library(self):
        self.legacy_alias()
        stale = self.stale()
        root = self.dashboard()
        with patch.object(project_store, "native", return_value=stale):
            shared = project_store.SharedProjectLibrary(root)
        self.assertEqual(shared.file, self.old)
        self.put_in("moved")
        shared.native.read()
        self.assertEqual(shared.file, self.new)  # A property over native.file, never a copy.
        with shared.sibling(".updates.json") as path:
            write_json(path, {"items": {}, "checked_at": "shared"})
        self.assertEqual(json.loads(self.new.with_suffix(".updates.json").read_bytes())["checked_at"], "shared")
        self.assertFalse(self.old.with_suffix(".updates.json").exists())

    # --- portable_steward/discovery.py ------------------------------------------------------------------------

    def test_link_existing_saves_sources_beside_the_collection_as_it_is_now(self):
        def writer(stale, move):
            real, seen = discovery.inspect_existing, []

            def inspect(library, profiles=None):
                found = real(library, profiles)
                if not seen:
                    seen.append(True)
                    move()  # Inspected before the move; saved after it.
                return found

            with patch.object(discovery, "inspect_existing", side_effect=inspect):
                discovery.link_existing(stale, "Linked", "https://github.com/example/linked")

        def expect(doc):
            self.assertIn("Other", doc)
            self.assertEqual(doc["Linked"]["source"], "https://github.com/example/linked")

        self.drive(".sources.json", writer, expect, setup=self.linked_addon)

    def linked_addon(self):
        folder = self.root / "Interface" / "AddOns" / "Linked"  # Synthetic TEMP game folder.
        folder.mkdir()
        (folder / "Linked.toc").write_text("## Interface: 16001\n## Title: Linked\n## Version: 1.0\n")
        return self.legacy_alias()

    # --- portable_steward/change_history.py -------------------------------------------------------------------

    def test_a_change_history_made_before_the_move_saves_beside_the_collection_as_it_is_now(self):
        token = "d" * 32

        def writer(stale, move):
            history = ChangeHistory(stale)  # Stale: made before the move.
            stale.completed_proofs = lambda _state: [{"id": token, "sha256": "e" * 64}]

            def completed_record(_token, _digest):
                move()
                return ({"game": str(stale.game.root), "build": stale.game.version,
                         "packages_before": {KEY: {"version": "1.0"}}, "packages_after": {KEY: {"version": "2.0"}}}, "f" * 64)

            stale.completed_record = completed_record
            entry = {"id": KEY, "name": "Fixture", "from_version": "1.0", "to_version": "2.0", "notes": ""}
            return None if history.record(token, entry) else "refused"

        def expect(doc):
            self.assertEqual(doc["installation"], self.new.stem)
            self.assertEqual([row["receipt"] for row in doc["entries"]], ["d" * 32])

        self.drive(".change-history.json", writer, expect)

    # --- portable_steward/desktop_updates.py ------------------------------------------------------------------

    def installed_alias(self):
        """A real installed addon in a stamped collection under the old key, with every sibling and a candidate."""
        library = Library(self.home, self.find(self.base))
        self.assertEqual(library.file, self.new)
        source = "https://github.com/example/Example"
        self.archives = {name: self.addon_zip(version) for name, version in (("before", "1.0"), ("after", "2.0"))}
        library.change(library.inspect(self.archives["before"], name="Example", source=source, version="1.0"))
        os.replace(self.new, self.old)
        siblings = self.siblings(self.old)
        key, row = next(iter(json.loads(self.old.read_bytes())["packages"].items()))
        archive = self.archives["after"]
        asset = {"id": 7, "name": archive.name, "size": archive.stat().st_size, "sha256": digest(archive),
                 "version": "2.0", "notes": "", "url": f"{source}/releases/download/2.0/{archive.name}"}
        siblings[".updates.json"] = self.write(self.old.with_suffix(".updates.json"), {"items": {key: {
            "state": "Available", "candidate": asset, "installed": identity(row)}}}).read_bytes()
        self.update_key = key
        return siblings

    def addon_zip(self, version):
        archive = self.long_root("KG01F archive ") / f"Example-{version}.zip"
        with ZipFile(archive, "w") as output:
            output.writestr("Example/Example.toc", f"## Interface: 16001\n## Version: {version}\n")
        return archive

    def test_update_saves_its_cache_beside_the_collection_as_it_is_now(self):
        def writer(stale, move):
            desktop = self.desktop(stale)
            desktop.job = {"id": "kg01f", "action": "update", "state": "running"}
            _, _, fingerprint = desktop_updates.selection(desktop)
            move()

            def download(asset, destination, _progress):
                destination.write_bytes(self.archives["after"].read_bytes())

            with patch("portable_steward.publishers.download", side_effect=download):
                result = desktop_updates.update(desktop, [self.update_key], fingerprint)
            if result.get("failed"):
                return "refused"
            self.assertEqual([item["state"] for item in result["items"]], ["installed"])

        def expect(doc):
            self.assertEqual(doc["items"][self.update_key]["state"], "Current")

        self.drive(".updates.json", writer, expect, setup=self.installed_alias, strict=False, game_writes=True)

    def test_a_refused_update_cache_save_keeps_the_committed_update(self):
        self.fresh()
        self.installed_alias()
        library = self.stale()
        self.locked_read(library)
        desktop = self.desktop(library)
        desktop.job = {"id": "kg01f", "action": "update", "state": "running"}
        _, _, fingerprint = desktop_updates.selection(desktop)
        cache = self.new.with_suffix(".updates.json").read_bytes()
        real = Library.sibling

        def busy(library, suffix):
            if suffix == ".updates.json":
                raise library_module.SiblingBusy(library_module.SIBLING_BUSY)
            return real(library, suffix)

        def download(asset, destination, _progress):
            destination.write_bytes(self.archives["after"].read_bytes())

        with patch("portable_steward.publishers.download", side_effect=download), \
                patch.object(Library, "sibling", busy):
            result = desktop_updates.update(desktop, [self.update_key], fingerprint)
        self.assertEqual([item["state"] for item in result["items"]], ["installed"])
        self.assertEqual(self.new.with_suffix(".updates.json").read_bytes(), cache)  # Refused: not written.


class BindingTests(SiblingLayout, unittest.TestCase):
    def test_a_bound_save_writes_only_the_canonical_sibling_and_nothing_outside_libraries(self):
        self.legacy_alias()
        stale = self.stale()
        self.put_in("moved")
        home = tree(self.home, skip=("libraries",))
        before = tree(self.libraries)
        with stale.sibling(".sources.json") as path:
            self.assertEqual(path, self.new.with_suffix(".sources.json"))
            write_json(path, {"bound": True})
        after = tree(self.libraries)
        self.assertEqual({name for name in before.keys() | after.keys() if before.get(name) != after.get(name)},
                         {self.new.with_suffix(".sources.json").name})
        self.assertEqual(tree(self.home, skip=("libraries",)), home)  # S6.

    def test_the_hold_keeps_its_issue_kind_and_message_and_writes_nothing(self):
        self.legacy_alias()
        stale = self.stale()
        self.put_in("hold")
        before = tree(self.libraries)
        for suffix in LIBRARY_SIBLINGS:
            with self.subTest(suffix=suffix):
                with self.assertRaisesRegex(StewardError, "was moved from .* and .* is missing, unreadable, or not "
                                                          "the collection that was moved") as caught:
                    with stale.sibling(suffix) as path:
                        write_json(path, {"never": True})
                self.assertEqual(caught.exception.issue_kind, HELD)
        self.assertEqual(tree(self.libraries), before)

    def test_only_a_collection_sibling_binds(self):
        self.legacy_alias()
        with self.assertRaisesRegex(StewardError, "is not a Kitguide collection file"):
            with self.stale().sibling(".json"):
                pass

    def test_a_writer_inside_the_installation_lock_binds_without_moving_anything(self):
        """Lock order: writer.lock -> siblings.lock. sibling() locates only; it never settles."""
        self.legacy_alias()
        library = self.stale()
        before = tree(self.libraries)
        with installation_guard(library.game), patch.object(Library, "_settle", side_effect=AssertionError):
            with library.sibling(".updates.json") as path:
                self.assertEqual(path, self.old.with_suffix(".updates.json"))  # Not moved yet: the old key.
        self.assertEqual(tree(self.libraries), before)

    def test_feature_plan_rechecks_under_its_own_lock_and_follows_no_second_move(self):
        """An older build moves without the sibling lock between the bind and the plan's own lock: refused."""
        self.legacy_alias()
        stale = self.stale()
        plan = self.desktop(stale).feature_plan()
        revision = plan.snapshot()["revision"]
        real = feature_plan_module.locked
        state = {}

        def locked(path):
            if not state:
                state["moved"] = True
                older = Library(self.home, self.game(self.alias))
                with patch.object(library_module, "sibling_guard", lambda _game: nullcontext()):
                    self.locked_read(older)  # A KG-01e-era mover: no sibling lock.
                state["before"] = tree(self.libraries)
            return real(path)

        with patch.object(feature_plan_module, "locked", locked):
            with self.assertRaisesRegex(StewardError, "was moved while this was being saved"):
                plan.change({"action": "save", "name": "Raid frames", "revision": revision})
        self.assertEqual(tree(self.libraries), state["before"])

    def test_readers_relocate_and_never_write(self):
        self.legacy_alias()
        stale = self.stale()
        desktop = self.desktop(stale)
        self.put_in("moved")
        before = tree(self.libraries)
        self.assertEqual(desktop.cache(), {"items": {KEY: {"state": "Current"}}})
        self.assertEqual(desktop.cache_file(), self.new.with_suffix(".updates.json"))
        self.assertEqual(desktop._last_update_path(), self.new.with_suffix(".last-update.json"))
        self.assertEqual(ChangeHistory(stale).path, self.new.with_suffix(".change-history.json"))
        self.assertEqual(tree(self.libraries), before)


class LockBusyTests(SiblingLayout, unittest.TestCase):
    """S3, both ways, with Windows' lock semantics (FakeMsvcrt off Windows, the real msvcrt on it)."""

    def test_writer_busy_means_the_mover_moves_nothing_now_and_the_next_locked_read_moves(self):
        siblings = self.stamped_alias()
        library = self.stale()
        before = tree(self.libraries)
        with library_module.sibling_guard(library.game):  # Another window is saving a sibling.
            state = self.locked_read(library)
        self.assertEqual(state["packages"], PACKAGES)
        self.assertEqual(library.file, self.old)
        self.assertIn("another window is saving this collection", library.migration_notice)
        self.assertIn(library_module.SIBLING_BUSY, library.migration_notice)
        self.assertEqual(tree(self.libraries), before)  # Not a hold, and nothing written.
        library.read()  # A lockless read does not hold either.
        self.locked_read(Library(self.home, self.game(self.alias)))  # Retried: moves now.
        self.assertEqual(json.loads(self.old.read_bytes())["moved_to"], self.new.name)
        self.assertEqual(self.new.with_suffix(".sources.json").read_bytes(), siblings[".sources.json"])

    def test_writer_busy_stamps_an_unstamped_alias_and_moves_nothing(self):
        """S3 (review pub-3): as above, but the legacy collection has no stamp yet. The mover's locked read runs the
        KG-01e M1 stamp step (under writer.lock; siblings.lock does not gate it), then moves nothing: no marker, no
        copy at the canonical key, no tombstone, nothing retired. The stamp on the collection is the only change;
        with the writer gone, the next locked read moves it."""
        siblings = self.legacy_alias()
        original = json.loads(self.old.read_bytes())
        self.assertNotIn("installation", original)
        library = self.stale()
        before = tree_without_lock_bytes(self.libraries)
        with library_module.sibling_guard(library.game):  # Another window is saving a sibling.
            state = self.locked_read(library)
            after = tree_without_lock_bytes(self.libraries)
        changed = {name for name in before.keys() | after.keys() if before.get(name) != after.get(name)}
        self.assertEqual(changed, {self.old.name})  # The stamp step's write, and nothing of the move.
        stamped = self.old.read_bytes()
        self.assertEqual(json.loads(stamped), {**original, "installation": str(canonical_path(self.root))})
        self.assertEqual(state["packages"], PACKAGES)
        self.assertEqual(library.file, self.old)
        self.assertIn(library_module.SIBLING_BUSY, library.migration_notice)  # Stamped, then the move was refused.
        self.assertNotIn("moved_to", json.loads(stamped))
        self.assertFalse(self.new.with_suffix(".migration.json").exists())
        self.assertFalse(self.new.exists())
        self.assertEqual(self.retired(), [])
        for suffix, data in siblings.items():
            self.assertFalse(self.new.with_suffix(suffix).exists(), suffix)
            self.assertEqual(self.old.with_suffix(suffix).read_bytes(), data, suffix)
        library.read()  # A lockless read does not hold, and writes nothing.
        self.assertEqual(tree_without_lock_bytes(self.libraries), after)
        self.locked_read(Library(self.home, self.game(self.alias)))  # Retried: moves now.
        self.assert_migrated(stamped, siblings)

    def test_mover_busy_means_the_writer_refuses_with_a_clear_message(self):
        siblings = self.legacy_alias()
        writer = self.stale()
        mover = Library(self.home, self.game(self.alias))
        refused = []

        def checkpoint(point):
            if point == "migration_copied" and not refused:
                before = tree_without_lock_bytes(self.libraries)  # The mover holds the sibling .lock files here.
                with self.assertRaises(library_module.SiblingBusy) as caught:
                    with writer.sibling(".updates.json") as path:
                        write_json(path, {"never": True})
                self.assertEqual(str(caught.exception), library_module.SIBLING_BUSY)
                self.assertIsNone(caught.exception.issue_kind)  # Busy is not a hold.
                self.assertEqual(tree_without_lock_bytes(self.libraries), before)
                refused.append(True)

        mover.checkpoint = checkpoint
        self.locked_read(mover)
        self.assertTrue(refused)
        self.assertEqual(self.new.with_suffix(".updates.json").read_bytes(), siblings[".updates.json"])
        with writer.sibling(".updates.json") as path:  # After the move: rebound, saved at the canonical key.
            self.assertEqual(path, self.new.with_suffix(".updates.json"))

    def test_the_lock_is_one_for_every_spelling(self):
        self.legacy_alias()
        with library_module.sibling_guard(self.game(self.alias)):
            for game in (self.find(self.base), self.game()):
                with self.subTest(selected=game.selected):
                    with self.assertRaises(library_module.SiblingBusy):
                        with Library(self.home, game).sibling(".updates.json"):
                            pass

    @unittest.skipUnless(os.name == "nt", "real cross-process msvcrt contention needs Windows (the PC gate)")
    def test_another_process_holding_the_sibling_lock_defers_the_move_and_refuses_the_writer(self):
        siblings = self.stamped_alias()
        child = subprocess.Popen(
            [sys.executable, "-c", textwrap.dedent("""
                import sys
                sys.path.insert(0, sys.argv[1])
                from pathlib import Path
                from portable_steward.library import Game, sibling_guard
                with sibling_guard(Game(Path(sys.argv[2]), sys.argv[3])):
                    print("held", flush=True)
                    sys.stdin.readline()
                """), str(TOOLS), str(canonical_path(self.root)), VERSION],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.addCleanup(child.kill)
        self.assertEqual(child.stdout.readline().strip(), "held")
        library = self.stale()
        before = tree(self.libraries)
        self.locked_read(library)
        self.assertIn(library_module.SIBLING_BUSY, library.migration_notice)
        with self.assertRaises(library_module.SiblingBusy):
            with library.sibling(".updates.json") as path:
                write_json(path, {"never": True})
        self.assertEqual(tree(self.libraries), before)
        child.stdin.write("\n")
        child.stdin.flush()
        self.assertEqual(child.wait(timeout=60), 0)
        self.locked_read(library)
        self.assertEqual(library.file, self.new)
        self.assertEqual(self.new.with_suffix(".updates.json").read_bytes(), siblings[".updates.json"])


class StrayBackstopTests(SiblingLayout, unittest.TestCase):
    """S4: a sibling beside a tombstone that names this collection, differing from the canonical one, holds on a
    lockless read too; it is never moved or merged; both manual exits."""

    def moved(self):
        self.legacy_alias()
        self.put_in("moved")
        return {suffix: self.new.with_suffix(suffix).read_bytes() for suffix in LIBRARY_SIBLINGS}

    def spellings(self):
        return (self.game(self.alias), self.find(self.base), self.game())

    def assert_stray_holds(self, stray, canonical):
        before = tree(self.libraries)
        for game in self.spellings():
            with self.subTest(selected=game.selected):
                library = Library(self.home, game)  # Constructing never fails on the hold.
                message = self.assert_held(library, "^A Kitguide file was saved beside this game folder's moved "
                                                    "collection")
                for text in (stray.name, canonical.name, str(self.libraries), self.old.name,
                             f"Move {stray.name} out of that folder (keep a copy)", f"copy it over {canonical.name}"):
                    self.assertIn(text, message)
                with self.assertRaises(StewardError):
                    self.locked_read(library)
                with self.assertRaises(StewardError) as caught:
                    with library.sibling(".updates.json"):
                        pass
                self.assertEqual(caught.exception.issue_kind, HELD)
        self.assertEqual(tree(self.libraries), before)  # Never moved, merged or written.

    def test_a_differing_stray_holds_and_both_exits_clear_it(self):
        for suffix in LIBRARY_SIBLINGS:
            for exit_ in ("move it away", "copy it over"):
                with self.subTest(suffix=suffix, exit=exit_):
                    self.fresh()
                    self.moved()
                    stray, canonical = self.old.with_suffix(suffix), self.new.with_suffix(suffix)
                    data = self.write(stray, {"saved after the move": suffix}).read_bytes()
                    self.assert_stray_holds(stray, canonical)
                    if exit_ == "move it away":
                        os.replace(stray, self.home / stray.name)
                    else:
                        canonical.write_bytes(data)
                    for game in self.spellings():
                        self.locked_read(Library(self.home, game))
                    self.assertEqual(stray.exists(), exit_ == "copy it over")  # Kept where the user left it.
                    self.assertEqual(canonical.read_bytes() == data, exit_ == "copy it over")

    def test_a_stray_with_no_canonical_counterpart_holds(self):
        self.moved()
        canonical = self.new.with_suffix(".protected.json")
        canonical.unlink()
        stray = self.old.with_suffix(".protected.json")
        self.write(stray, ["Mine"])
        self.assert_stray_holds(stray, canonical)
        self.assertIn("(missing or unreadable)", self.assert_held(Library(self.home, self.game(self.alias))))

    def test_an_identical_stray_does_not_hold_and_is_never_moved(self):
        for suffix in LIBRARY_SIBLINGS:
            with self.subTest(suffix=suffix):
                self.fresh()
                originals = self.legacy_alias()
                self.put_in("moved")
                stray = self.write(self.old.with_suffix(suffix), originals[suffix])  # The pre-move bytes.
                before = tree(self.libraries)
                for game in self.spellings():
                    Library(self.home, game).read()
                    self.locked_read(Library(self.home, game))
                self.assertEqual(tree(self.libraries), before)
                self.assertEqual(stray.read_bytes(), originals[suffix])

    def test_lock_files_beside_the_tombstone_never_hold(self):
        self.moved()
        self.write(self.old.with_suffix(".features.lock"), b"")
        (self.old.with_suffix(".change-history.lock")).mkdir(exist_ok=True)
        for game in self.spellings():
            Library(self.home, game).read()


# --- S5: the sibling writers, derived from the code -------------------------------------------------------------

SIBLINGS = set(LIBRARY_SIBLINGS)
DESTINATION_WRITES = {"write_json", "write_json_atomic", "durable_write_json", "durable_write_bytes"}
ANY_ARGUMENT_WRITES = {"replace", "rename", "move", "copy", "copy2", "copyfile", "rmtree", "unlink", "remove"}
RECEIVER_WRITES = {"write_bytes", "write_text", "unlink", "touch", "rename", "replace", "mkdir", "rmdir"}
BINDERS = {"sibling", "saving"}


def _calls_named(node, names):
    return any(isinstance(item, ast.Call) and isinstance(item.func, ast.Attribute) and item.func.attr in names
               for item in ast.walk(node))


class _Scan:
    """Every write in tools/ whose target is a collection sibling path and is not bound (S5).

    A sibling path is `<x>.with_suffix("<a LIBRARY_SIBLINGS suffix>")`, a call to a function that returns one (a
    producer, found across every module), `self.<attr>` assigned one or a property returning one, a local name
    assigned one, or safe_path/Path of one. A write to one is allowed only inside a `with` that binds it
    (Library.sibling, FeaturePlan.saving). A FeaturePlan made on one must be given its library, and FeaturePlan's
    own saves (`self.path`/`plan.path`) must be inside saving()."""

    def __init__(self, sources):
        self.trees = {name: ast.parse(text) for name, text in sources.items()}
        self._class_of = {id(function): cls for module in self.trees.values()
                          for cls, function in self._functions(module)}
        self.producers, self.attributes = set(), {}
        classes = [node for module in self.trees.values() for node in module.body if isinstance(node, ast.ClassDef)]
        for _ in range(3):  # Producers can call producers, and attributes can hold what they return.
            self.attributes = {id(cls): self._attributes(cls) for cls in classes}
            for module in self.trees.values():
                for cls, function in self._functions(module):
                    attributes = self.attributes.get(id(cls), set())
                    local = self._locals(function, attributes)
                    if any(isinstance(node, ast.Return) and node.value is not None
                           and self._tainted(node.value, local, attributes) for node in ast.walk(function)):
                        self.producers.add(function.name)
        self.attributes = {id(cls): self._attributes(cls) for cls in classes}

    @staticmethod
    def _functions(module):
        for node in module.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                yield None, node
            elif isinstance(node, ast.ClassDef):
                for item in node.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        yield node, item

    def _attributes(self, cls):
        """`self.<attr>` names that hold a sibling path in this class: assigned one, or a property returning one."""
        found = set()
        if cls is None:
            return found
        for _ in range(2):
            for item in cls.body:
                if not isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                local = self._locals(item, found)
                for node in ast.walk(item):
                    if isinstance(node, ast.Assign) and self._tainted(node.value, local, found):
                        found |= {target.attr for target in node.targets if isinstance(target, ast.Attribute)
                                  and isinstance(target.value, ast.Name) and target.value.id == "self"}
                if any(isinstance(d, ast.Name) and d.id == "property" for d in item.decorator_list) and any(
                        isinstance(node, ast.Return) and node.value is not None
                        and self._tainted(node.value, local, found) for node in ast.walk(item)):
                    found.add(item.name)
        return found

    def _locals(self, function, attributes):
        names = set()
        for _ in range(3):
            for node in ast.walk(function):
                if isinstance(node, ast.Assign) and self._tainted(node.value, names, attributes):
                    names |= {target.id for target in node.targets if isinstance(target, ast.Name)}
        return names

    def _tainted(self, node, names, attributes):
        if isinstance(node, ast.Call):
            func = node.func
            if (isinstance(func, ast.Attribute) and func.attr == "with_suffix" and node.args
                    and isinstance(node.args[0], ast.Constant) and node.args[0].value in SIBLINGS):
                return True
            name = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else None
            if name in getattr(self, "producers", ()):
                return True
            if name in ("safe_path", "Path") and node.args:
                return self._tainted(node.args[0], names, attributes)
            return False
        if isinstance(node, ast.Name):
            return node.id in names
        if isinstance(node, ast.Attribute):
            return isinstance(node.value, ast.Name) and node.value.id == "self" and node.attr in attributes
        if isinstance(node, ast.IfExp):
            return self._tainted(node.body, names, attributes) or self._tainted(node.orelse, names, attributes)
        return False

    def violations(self):
        found = []
        for module_name, module in self.trees.items():
            for cls, function in self._functions(module):
                attributes = self.attributes.get(id(cls), set())
                local = self._locals(function, attributes)
                where = f"{module_name}:{(cls.name + '.') if cls else ''}{function.name}"
                found += [f"{where}:{line} {what}" for line, what in self._unbound(function, local, attributes)]
        return found

    def _unbound(self, function, local, attributes):
        def visit(node, bound):
            if isinstance(node, (ast.With, ast.AsyncWith)):
                bound = bound or any(_calls_named(item.context_expr, BINDERS) for item in node.items)
            if isinstance(node, ast.Call):
                yield from check(node, bound)
            for child in ast.iter_child_nodes(node):
                yield from visit(child, bound)

        def tainted(expr):
            return self._tainted(expr, local, attributes)

        cls = self._class_of.get(id(function))

        def check(call, bound):
            func = call.func
            name = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ""
            if name == "FeaturePlan" and call.args and tainted(call.args[0]) \
                    and "library" not in {keyword.arg for keyword in call.keywords}:
                yield call.lineno, "FeaturePlan on a sibling without its library"
            if bound:
                return
            targets = []
            if name in DESTINATION_WRITES and call.args:
                targets.append(call.args[0])
                plan_path = call.args[0]
                owner = plan_path.value.id if (isinstance(plan_path, ast.Attribute) and plan_path.attr == "path"
                                               and isinstance(plan_path.value, ast.Name)) else None
                if owner == "plan" or (owner == "self" and cls is not None and cls.name == "FeaturePlan"):
                    yield call.lineno, "a plan save outside saving()"
            if name in ANY_ARGUMENT_WRITES:
                targets += call.args
            if isinstance(func, ast.Attribute) and name in RECEIVER_WRITES:
                targets.append(func.value)
            if any(tainted(target) for target in targets):
                yield call.lineno, f"{name}() of a sibling outside Library.sibling()"

        yield from visit(function, False)

    def writers(self):
        """(module, function, suffix) for each bound save: a Library.sibling(<suffix>) or saving() call."""
        rows = set()
        for module_name, module in self.trees.items():
            for cls, function in self._functions(module):
                where = f"{(cls.name + '.') if cls else ''}{function.name}"
                for node in ast.walk(function):
                    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                        if node.func.attr == "sibling" and node.args and isinstance(node.args[0], ast.Constant):
                            rows.add((module_name, where, node.args[0].value))
                        elif node.func.attr == "saving" and not node.args:
                            rows.add((module_name, where, "saving()"))
        return rows


def tool_sources():
    return {path.relative_to(TOOLS).as_posix(): path.read_text(encoding="utf-8")
            for path in sorted(TOOLS.rglob("*.py")) if "ci" not in path.relative_to(TOOLS).parts[:1]
            and "node_modules" not in path.parts}


def sibling_write_violations(sources=None):
    return _Scan(tool_sources() if sources is None else sources).violations()


EXPECTED_WRITERS = {
    ("desktop_bridge.py", "Desktop.check", ".updates.json"),
    ("desktop_bridge.py", "Desktop._begin", ".last-update.json"),
    ("portable_steward/desktop_updates.py", "_update", ".updates.json"),
    ("portable_steward/discovery.py", "link_existing", ".sources.json"),
    ("portable_steward/change_history.py", "ChangeHistory.record", ".change-history.json"),
    ("project_store.py", "connect", ".features.json"),
    ("feature_plan.py", "FeaturePlan.saving", ".features.json"),
    ("feature_plan.py", "FeaturePlan.change", "saving()"),
    ("feature_plan.py", "FeaturePlan.draft", "saving()"),
    ("feature_plan.py", "FeaturePlan.accept", "saving()"),
    ("feature_plan.py", "FeaturePlan.undo", "saving()"),
    ("feature_exchange.py", "import_exchange", "saving()"),
    ("feature_exchange.py", "discard_stale_draft", "saving()"),
    ("feature_exchange.py", "apply_inbox", "saving()"),
}


class SiblingWriteScanTests(unittest.TestCase):
    """S5: extends test_kg01e's sibling-list scan (which pins LIBRARY_SIBLINGS to `.file.with_suffix(...)`)."""

    def test_no_sibling_is_written_outside_the_bound_api(self):
        self.assertEqual(sibling_write_violations(), [])

    def test_the_writer_list_is_derived_from_the_code(self):
        self.assertEqual(_Scan(tool_sources()).writers(), EXPECTED_WRITERS)

    def test_the_scan_catches_a_new_unbound_sibling_write(self):
        cases = {
            "inline": """
                def save(library):
                    write_json(library.file.with_suffix(".updates.json"), {})
            """,
            "local name": """
                def save(library):
                    path = safe_path(library.file.with_suffix(".sources.json"))
                    saved = read_json(path) if path.exists() else {}
                    write_json(path, saved)
            """,
            "producer": """
                class Window:
                    def cache_file(self):
                        return self.library.file.with_suffix(".updates.json")
                    def save(self, cache):
                        write_json(self.cache_file(), cache)
            """,
            "stale attribute": """
                class History:
                    def __init__(self, library):
                        self.path = library.file.with_suffix(".change-history.json")
                    def save(self, rows):
                        write_json(safe_path(self.path), rows)
            """,
            "property": """
                class History:
                    @property
                    def path(self):
                        return self.library.file.with_suffix(".change-history.json")
                    def save(self, rows):
                        write_json(self.path, rows)
            """,
            "path method": """
                def save(library):
                    library.file.with_suffix(".protected.json").write_text("[]")
            """,
            "rename": """
                def save(library, other):
                    os.replace(other, library.file.with_suffix(".last-update.json"))
            """,
            "plan without its library": """
                def plan(library):
                    return FeaturePlan(library.file.with_suffix(".features.json"))
            """,
            "plan save outside saving": """
                def save(plan, value):
                    with locked(plan.path):
                        write_json(plan.path, value)
            """,
            "feature plan's own save outside saving": """
                class FeaturePlan:
                    def change(self, value):
                        with locked(self.path):
                            write_json(self.path, value)
            """,
        }
        for name, source in cases.items():
            with self.subTest(case=name):
                self.assertEqual(len(sibling_write_violations({"new.py": textwrap.dedent(source)})), 1)

    def test_the_scan_allows_a_bound_write_and_a_read(self):
        source = textwrap.dedent("""
            def save(library):
                with library.sibling(".updates.json") as path:
                    write_json(path, {})
            def read(library):
                path = library.file.with_suffix(".updates.json")
                return read_json(path) if path.exists() else {}
            class History:
                @property
                def path(self):
                    return self.library.file.with_suffix(".change-history.json")
                def record(self, rows):
                    with self.library.sibling(".change-history.json"), exclusive(self.path.with_suffix(".lock")):
                        write_json(safe_path(self.path), rows)
            def plan(library):
                return FeaturePlan(library.file.with_suffix(".features.json"), library=library)
        """)
        self.assertEqual(sibling_write_violations({"new.py": source}), [])


if __name__ == "__main__":
    unittest.main()
