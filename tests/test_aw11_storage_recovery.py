"""AW-11 C4: storage preflight at every boundary, the closed-game write boundary, and Recover.

Low space is refused with `low_space` before the first byte at each boundary separately: the download
destination (its declared size), review staging (expanded bytes), placement (prepared + recovery copies
on their own volumes) and the re-check right before the game writes. A game opened after review is
blocked at the write boundary. An interrupted placement of a multi-folder addon is restored by the
existing Recover path with ownership rows consistent. Game folders are compared byte for byte.
"""

from collections import namedtuple
import ctypes
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch
from zipfile import ZIP_STORED, ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from addon_files import StewardError, digest  # noqa: E402
from addon_workflow import Workflow  # noqa: E402
from portable_steward import storage  # noqa: E402
from portable_steward.library import Game, Library, ordinary_tree  # noqa: E402
from portable_steward.storage import RESERVE_BYTES, require_space  # noqa: E402
import test_cf_s1_downloads_pickup as s1  # noqa: E402  (module import: its fixtures are not collected here)

Usage = namedtuple("Usage", "free")
FOLDERS = ("QuestAudio", "QuestAudioAlliance", "QuestAudioHorde")
SOURCE = "https://github.com/example/questaudio"


def build(path, version, *, files=4, size=1024**2):
    """A multi-folder addon of incompressible data (stored, as audio packs are)."""
    block = os.urandom(size)
    with ZipFile(path, "w", ZIP_STORED) as bundle:
        for folder in FOLDERS:
            bundle.writestr(f"{folder}/{folder}.toc", f"## Interface: 16001\n## Version: {version}\n")
            for index in range(files):
                bundle.writestr(f"{folder}/voice/{index:03}.ogg", version.encode() + block)
    return path


class Fixture(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.game = Game(self.root / "game/_forever_", "1.60.1.70938")
        self.game.addons.mkdir(parents=True)
        (self.game.addons / "Unrelated").mkdir()
        (self.game.addons / "Unrelated/Unrelated.toc").write_text("## Interface: 16001\n", encoding="utf-8")
        self.library = Library(self.root / "manager", self.game)
        self.flow = Workflow(self.library)
        self.closed = patch.object(Game, "require_closed")
        self.close_check = self.closed.start()
        self.addCleanup(self.closed.stop)
        found = patch.object(Game, "find", return_value=self.game)
        found.start()
        self.addCleanup(found.stop)

    def install(self, version="1", **options):
        plan = self.flow.prepare("Local ZIP", path=build(self.root / f"QuestAudio-{version}.zip", version, **options))
        self.flow.apply(plan["id"])
        return next(key for key, row in self.library.read()["packages"].items() if "QuestAudio" in row["folders"])

    def state(self):
        library = self.library.file.read_bytes() if self.library.file.exists() else None
        return (ordinary_tree(self.game.root), library,
                sorted(p.name for p in self.game.addons.parent.glob(".steward-*")))

    def assert_unchanged(self, before):
        self.assertEqual(self.state(), before)
        if self.library.file.exists():
            self.assertIsNone(self.library.read()["pending"])


class LowSpaceTests(Fixture):
    def low(self, free=RESERVE_BYTES):
        return patch("portable_steward.storage.shutil.disk_usage", return_value=Usage(free))

    def assert_low_space(self, call):
        with self.assertRaises(StewardError) as caught:
            call()
        self.assertEqual(caught.exception.issue_kind, "low_space")
        return caught.exception

    def test_download_destination_needs_the_declared_asset_size(self):
        key = self.install("1", files=1, size=1024)
        self.flow.switch_source(key, SOURCE)
        archive = build(self.root / "QuestAudio-2.zip", "2", files=1, size=1024)
        asset = {"id": 8, "version": "v2", "name": archive.name, "size": archive.stat().st_size,
                 "url": f"{SOURCE}/releases/download/v2/{archive.name}", "sha256": digest(archive), "notes": ""}
        before = self.state()
        with patch("addon_workflow.publishers.download") as download, self.low(RESERVE_BYTES + asset["size"] - 1):
            self.assert_low_space(lambda: self.flow.prepare(SOURCE, asset=asset, package_id=key))
        download.assert_not_called()
        self.assert_unchanged(before)
        self.assertEqual(list(self.flow.cache.glob("prepare-*")), [])

    def test_review_staging_needs_the_expanded_bytes(self):
        archive = build(self.root / "QuestAudio-1.zip", "1")
        preview = self.library.inspect(archive, name="QuestAudio", source="Local ZIP")
        expanded = preview["audit"]["expanded_bytes"]
        before = self.state()
        with self.low(RESERVE_BYTES + expanded - 1):
            self.assert_low_space(lambda: self.library.review(preview))
        self.assertEqual(list(self.library.home.glob("inspect-*")), [])  # Nothing was unpacked.
        with self.low(RESERVE_BYTES + expanded):
            self.library.review(preview)  # Exactly enough is enough.
        self.assertEqual(list(self.library.home.glob("inspect-*")), [])
        self.assert_unchanged(before)

    def test_placement_needs_prepared_and_recovery_bytes(self):
        key = self.install("1")
        plan = self.flow.prepare("Local ZIP", path=build(self.root / "QuestAudio-2.zip", "2"), package_id=key)
        expanded = plan["preview"]["audit"]["expanded_bytes"]
        recovery = Library.folder_bytes(self.game.addons, FOLDERS)
        before = self.state()
        # One volume here: one reserve, plus the prepared files plus the recovery copies.
        with self.low(RESERVE_BYTES + expanded + recovery - 1):
            error = self.assert_low_space(lambda: self.flow.apply(plan["id"]))
        self.assertIn("prepared addon files", str(error))
        self.assert_unchanged(before)

    def test_space_is_rechecked_immediately_before_the_game_writes(self):
        key = self.install("1")
        plan = self.flow.prepare("Local ZIP", path=build(self.root / "QuestAudio-2.zip", "2"), package_id=key)
        before = self.state()
        calls = []

        def shrinking(*needs, **held):
            calls.append([activity for _, _, activity in needs])
            if len(calls) == 2:  # Space vanished while the prepared files were being unpacked.
                raise StewardError("Free at least 1 MiB for addon recovery copies and records, then retry.",
                                   issue_kind="low_space")
            return require_space(*needs, **held)
        with patch("portable_steward.library.require_space", side_effect=shrinking):
            self.assert_low_space(lambda: self.flow.apply(plan["id"]))
        self.assertEqual(calls, [["addon recovery copies and records", "prepared addon files"],
                                 ["addon recovery copies and records"]])
        self.assert_unchanged(before)


class DownloadsPickupLowSpaceTests(s1.PickupFixture):
    """The Downloads pickup copy is preflighted on the staging volume, before its folder is made."""

    def test_the_copy_needs_the_file_size_first(self):
        before = self.snapshot()
        size = self.download.stat().st_size
        with patch("portable_steward.storage.shutil.disk_usage", return_value=Usage(RESERVE_BYTES + size - 1)):
            with self.assertRaises(StewardError) as caught:
                self.pick()
        self.assertEqual(caught.exception.issue_kind, "low_space")
        self.assertNotIsInstance(caught.exception, s1.dp.PickupRefused)
        self.assertEqual(self.staged(), [])
        self.assertEqual(self.snapshot(), before)
        with patch("portable_steward.storage.shutil.disk_usage", return_value=Usage(RESERVE_BYTES + size)):
            self.assertEqual(self.pick().path.read_bytes(), self.download.read_bytes())
        self.assertEqual(storage._LEDGER, {})  # the copy's reservation was released

    def test_the_copy_counts_a_transfer_running_beside_it(self):
        size = self.download.stat().st_size
        held = storage.Reservation()
        self.addCleanup(held.release)
        with patch("portable_steward.storage.shutil.disk_usage", return_value=Usage(RESERVE_BYTES + size)):
            require_space((self.download, 1, "publisher ZIP download"), hold=held)
            with self.assertRaises(StewardError) as caught:
                self.pick()
        self.assertEqual(caught.exception.issue_kind, "low_space")
        self.assertEqual(self.staged(), [])


class LedgerHoldTests(Fixture):
    """AW-11 fixup 2: review staging and placement count, and hold, the one shared space ledger."""

    def other_writer(self, size):
        """A transfer running beside the operation (e.g. a GitHub download) holding `size` bytes."""
        held = storage.Reservation()
        with patch("portable_steward.storage.shutil.disk_usage", return_value=Usage(10**12)):
            require_space((self.root, size, "publisher ZIP download"), hold=held)
        self.addCleanup(held.release)
        return held

    def test_review_staging_counts_and_holds_the_ledger(self):
        archive = build(self.root / "QuestAudio-1.zip", "1")
        preview = self.library.inspect(archive, name="QuestAudio", source="Local ZIP")
        expanded = preview["audit"]["expanded_bytes"]
        key = storage.volume_for(self.root)
        other = self.other_writer(1024**2)
        with patch("portable_steward.storage.shutil.disk_usage", return_value=Usage(RESERVE_BYTES + expanded + 1024**2 - 1)):
            with self.assertRaises(StewardError) as caught:
                self.library.review(preview)
        self.assertEqual(caught.exception.issue_kind, "low_space")
        self.assertEqual(list(self.library.home.glob("inspect-*")), [])
        other.release()
        seen = []
        import portable_steward.library as library_module
        real = library_module.unpack

        def watched(archive_, audit, destination, reserved=None):
            seen.append(storage.outstanding(key))  # held before the first byte is written
            real(archive_, audit, destination, reserved)
            seen.append(storage.outstanding(key))  # every byte landed: nothing counted twice
        with patch("portable_steward.storage.shutil.disk_usage", return_value=Usage(RESERVE_BYTES + expanded)), \
                patch.object(library_module, "unpack", side_effect=watched):
            self.library.review(preview)
        self.assertEqual(seen, [expanded, 0])
        self.assertEqual(storage._LEDGER, {})

    def test_placement_counts_a_transfer_running_beside_it_and_releases_its_own(self):
        key = self.install("1")
        plan = self.flow.prepare("Local ZIP", path=build(self.root / "QuestAudio-2.zip", "2"), package_id=key)
        expanded = plan["preview"]["audit"]["expanded_bytes"]
        recovery = self.library.folder_bytes(self.game.addons, FOLDERS)
        enough = Usage(RESERVE_BYTES + expanded + recovery + 5 * 1024**2)  # one volume: both needs + the other
        before = self.state()
        other = self.other_writer(5 * 1024**2 + 1)
        with patch("portable_steward.storage.shutil.disk_usage", return_value=enough):
            with self.assertRaises(StewardError) as caught:
                self.flow.apply(plan["id"])
        self.assertEqual(caught.exception.issue_kind, "low_space")
        self.assert_unchanged(before)
        other.release()
        self.other_writer(5 * 1024**2)
        with patch("portable_steward.storage.shutil.disk_usage", return_value=enough):
            self.flow.apply(plan["id"])  # exactly enough beside the other transfer
        self.assertEqual(self.library.read()["packages"][key]["version"], "2")
        self.assertEqual(storage.outstanding(storage.volume_for(self.root)), 5 * 1024**2)  # only the other's

    def test_a_failed_placement_releases_its_reservations(self):
        key = self.install("1")
        plan = self.flow.prepare("Local ZIP", path=build(self.root / "QuestAudio-2.zip", "2"), package_id=key)
        with patch.object(Library, "check_scope", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.flow.apply(plan["id"])
        self.assertEqual(storage._LEDGER, {})


class ClosedGameBoundaryTests(Fixture):
    def test_game_opened_between_review_and_placement_blocks_the_writes(self):
        key = self.install("1")
        plan = self.flow.prepare("Local ZIP", path=build(self.root / "QuestAudio-2.zip", "2"), package_id=key)
        before, addons_before = self.state(), ordinary_tree(self.game.addons)
        checks = []

        def opened_after_unpack():
            prepared = list(self.game.addons.parent.glob(".steward-*/new"))
            checks.append(bool(prepared))
            if prepared:  # WoW started while the update was being prepared.
                raise StewardError("Exit WoW and other addon managers first. Open: Wow.exe", issue_kind="game_open")
        self.close_check.side_effect = opened_after_unpack
        with self.assertRaises(StewardError) as caught:
            self.flow.apply(plan["id"])
        self.assertEqual(caught.exception.issue_kind, "game_open")
        self.assertIn(True, checks)  # The refusal came at the write boundary, after preparation.
        self.assertEqual(ordinary_tree(self.game.addons), addons_before)  # AddOns byte-identical
        self.assertEqual(self.state()[1], before[1])                      # library record identical
        self.assertIsNone(self.library.read()["pending"])
        self.assertEqual({name: ordinary_tree(self.game.addons / name) for name in FOLDERS},
                         {name: self.library.read()["packages"][key]["folders"][name] for name in FOLDERS})
        # Existing rule (library.cleanup_work): with the game open, Kitguide deletes nothing in its
        # folder, so the prepared copy stays in Interface/.steward-<token>/new; no journal names it. Its
        # ownership marker was written first; the next closed-game change or Recover sweeps it
        # (library.sweep_workspaces, tests/test_aw11_workspace_sweep.py).
        workspace, = self.game.addons.parent.glob(".steward-*")
        self.assertEqual(sorted(p.name for p in workspace.iterdir()), ["addonwell-workspace.json", "new"])


class InterruptedPlacementTests(Fixture):
    BOUNDARIES = ("journal_written", "old_folder_saved", "new_folder_placed", "before_commit")

    def test_existing_recover_restores_every_boundary(self):
        key = self.install("1")
        packages = self.library.read()["packages"]
        archive = build(self.root / "QuestAudio-2.zip", "2")
        for boundary in self.BOUNDARIES:
            with self.subTest(boundary=boundary):
                before = ordinary_tree(self.game.root)
                plan = self.flow.prepare("Local ZIP", path=archive, package_id=key)

                def interrupt(point, boundary=boundary):
                    if point == boundary:
                        raise OSError("simulated power loss")
                with patch.object(Library, "checkpoint", side_effect=interrupt):
                    with self.assertRaisesRegex(OSError, "simulated power loss"):
                        self.flow.apply(plan["id"])
                reopened = Library(self.library.home, self.game)
                status = reopened.recovery_status()["pending"]
                self.assertTrue(status["can_recover"])
                self.assertEqual(sorted(row["name"] for row in status["folders"]), sorted(FOLDERS))
                self.assertEqual(reopened.recover(expected=status["id"])["receipt"], status["id"])
                self.assertEqual(ordinary_tree(self.game.root), before)
                self.assertEqual(reopened.read()["packages"], packages)
                self.assertIsNone(reopened.read()["pending"])
                self.assertEqual(list(self.game.addons.parent.glob(".steward-*")), [])
        # Afterwards the same reviewed update still completes normally.
        self.flow.apply(self.flow.prepare("Local ZIP", path=archive, package_id=key)["id"])
        self.assertEqual(self.library.read()["packages"][key]["version"], "2")


class WindowsVolumeTests(unittest.TestCase):
    """storage.volume_for's Windows branch, run on Linux with the kernel32 calls stubbed."""

    def kernel(self, volumes, fail=False):
        def path_name(path, buffer, _):
            if fail:
                return 0
            buffer.value = "C:\\Games\\" if path.startswith(str(self.games)) else "D:\\"
            return 1

        def volume_name(mount, buffer, _):
            buffer.value = volumes[mount.value]
            return 1
        return types.SimpleNamespace(GetVolumePathNameW=path_name, GetVolumeNameForVolumeMountPointW=volume_name)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.games, self.manager = root / "games", root / "manager"
        self.games.mkdir()
        self.manager.mkdir()

    def windows(self, volumes, fail=False):
        kernel = self.kernel(volumes, fail)
        return [patch.object(storage, "os", types.SimpleNamespace(name="nt")),
                patch.object(ctypes, "WinDLL", lambda *a, **k: kernel, create=True),
                patch.object(ctypes, "get_last_error", lambda: 5, create=True),
                patch.object(ctypes, "WinError", lambda code: OSError(code, "stubbed"), create=True)]

    def run_with(self, patches, call):
        for item in patches:
            item.start()
        try:
            return call()
        finally:
            for item in reversed(patches):
                item.stop()

    def test_mount_points_on_one_volume_share_one_reserve(self):
        same = {"C:\\Games\\": "\\\\?\\Volume{AAAA}\\", "D:\\": "\\\\?\\volume{aaaa}\\"}  # case-folded identity
        with patch("portable_steward.storage.shutil.disk_usage", return_value=Usage(RESERVE_BYTES + 10)):
            self.run_with(self.windows(same), lambda: require_space((self.games, 5, "a"), (self.manager, 5, "b")))
            with self.assertRaises(StewardError) as caught:
                self.run_with(self.windows(same), lambda: require_space((self.games, 6, "a"), (self.manager, 5, "b")))
            self.assertEqual(caught.exception.issue_kind, "low_space")
            distinct = {"C:\\Games\\": "\\\\?\\Volume{AAAA}\\", "D:\\": "\\\\?\\Volume{BBBB}\\"}
            self.run_with(self.windows(distinct), lambda: require_space((self.games, 6, "a"), (self.manager, 6, "b")))

    def test_an_unreadable_volume_is_storage_unavailable(self):
        with self.assertRaises(StewardError) as caught:
            self.run_with(self.windows({}, fail=True), lambda: require_space((self.games, 1, "review")))
        self.assertEqual(caught.exception.issue_kind, "storage_unavailable")


if __name__ == "__main__":
    unittest.main()
