"""AW-11 fixup 2: change workspaces left in Interface while the game was open are swept, fail-closed.

When WoW opens mid-change, `cleanup_work` deletes nothing in the game folder, and no journal names the
prepared copy left in Interface/.steward-<token>. The next `place_change` or `recover` (installation
lock held by its caller, game checked closed) sweeps such workspaces. Only a real folder directly in
Interface, named exactly `.steward-<32 hex>`, carrying this installation's ownership marker for its
token, with no link or reparse point at it or inside it, and with the game still closed, is deleted;
the pending journal's own workspace is left for Recover. Anything else stays and is reported as a typed
`workspace_kept` notice. AddOns, WTF and SavedVariables are never touched.
"""

import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import addon_files  # noqa: E402
from addon_files import StewardError  # noqa: E402
from portable_steward import library as library_module  # noqa: E402
from portable_steward.library import Library, ordinary_tree  # noqa: E402
from test_aw11_storage_recovery import FOLDERS, Fixture, build  # noqa: E402
from aw11_portability import (folds_case, is_dir_link, make_dir_link, make_file_link,  # noqa: E402
                              remove_dir_link, remove_file_link)

TOKEN = "0123456789abcdef0123456789abcdef"
MARKER = library_module.WORKSPACE_MARKER


class SweepFixture(Fixture):
    def setUp(self):
        super().setUp()
        self.interface = self.game.addons.parent
        wtf = self.game.root / "WTF" / "Account" / "ME" / "SavedVariables"
        wtf.mkdir(parents=True)
        (wtf / "QuestAudio.lua").write_text("QuestAudioDB = {}\n", encoding="utf-8")

    def protected(self):
        """Everything the sweep must never touch: AddOns, WTF (SavedVariables) and the library file."""
        return (ordinary_tree(self.game.addons), ordinary_tree(self.game.root / "WTF"),
                self.library.file.read_bytes() if self.library.file.exists() else None)

    def orphan(self, token=TOKEN, marker=True, owner=None):
        """A workspace as place_change leaves it when WoW opened after preparing: marker, then new/."""
        path = self.interface / f".steward-{token}"
        path.mkdir()
        if marker:
            (path / MARKER).write_text(json.dumps(owner or self.library.workspace_owner(token)), encoding="utf-8")
        (path / "new" / "QuestAudio").mkdir(parents=True)
        (path / "new" / "QuestAudio" / "voice.ogg").write_bytes(b"v" * 4096)
        return path

    def sweep(self):
        return self.library.sweep_workspaces(self.library.read())

    def kept(self, path, notices):
        self.assertTrue(path.exists())
        self.assertTrue((path / "new" / "QuestAudio" / "voice.ogg").is_file())
        self.assertIn(path.name, [row["workspace"] for row in notices])
        self.assertTrue(all(row["issue_kind"] == "workspace_kept" for row in notices))


class OrphanSweepTests(SweepFixture):
    def leave_orphan(self, key):
        """WoW opens after the update is prepared: the change is refused and its workspace is left."""
        plan = self.flow.prepare("Local ZIP", path=build(self.root / "QuestAudio-2.zip", "2", files=1, size=1024),
                                 package_id=key)

        def opened_after_unpack():
            if list(self.interface.glob(".steward-*/new")):
                raise StewardError("Exit WoW and other addon managers first. Open: Wow.exe", issue_kind="game_open")
        self.close_check.side_effect = opened_after_unpack
        with self.assertRaises(StewardError):
            self.flow.apply(plan["id"])
        workspace, = self.interface.glob(".steward-*")
        self.assertEqual(json.loads((workspace / MARKER).read_text(encoding="utf-8")),
                         self.library.workspace_owner(workspace.name[len(".steward-"):]))
        return workspace

    def test_an_orphan_is_swept_by_the_next_closed_game_change(self):
        key = self.install("1", files=1, size=1024)
        workspace = self.leave_orphan(key)
        self.close_check.side_effect = None  # WoW closed again
        self.flow.apply(self.flow.prepare("Local ZIP", path=build(self.root / "QuestAudio-3.zip", "3", files=1, size=1024),
                                          package_id=key)["id"])
        self.assertFalse(workspace.exists())
        self.assertEqual(list(self.interface.glob(".steward-*")), [])
        self.assertEqual(self.library.read()["packages"][key]["version"], "3")
        self.assertEqual(self.library.workspace_notices, [])

    def test_with_the_game_open_the_orphan_is_kept(self):
        key = self.install("1", files=1, size=1024)
        workspace = self.leave_orphan(key)
        self.close_check.side_effect = StewardError("Exit WoW first.", issue_kind="game_open")
        before = self.protected()
        with self.assertRaises(StewardError):  # the next change is refused before anything is swept
            self.flow.apply(self.flow.prepare("Local ZIP", path=build(self.root / "QuestAudio-3.zip", "3", files=1,
                                                                    size=1024), package_id=key)["id"])
        self.assertTrue(workspace.exists())
        notices = self.sweep()  # and the sweep itself re-checks the game before each deletion
        self.assertTrue((workspace / "new").is_dir())
        self.assertEqual([row["workspace"] for row in notices], [workspace.name])
        self.assertIn("Exit WoW", notices[0]["reason"])
        self.assertEqual(self.protected(), before)

    def test_the_pending_journals_workspace_is_left_for_recover_and_recover_still_works(self):
        key = self.install("1", files=1, size=1024)
        before = ordinary_tree(self.game.root)
        orphan = self.orphan()
        plan = self.flow.prepare("Local ZIP", path=build(self.root / "QuestAudio-2.zip", "2", files=1, size=1024),
                                 package_id=key)
        with patch.object(Library, "checkpoint", side_effect=lambda point: (_ for _ in ()).throw(OSError("power loss"))
                          if point == "new_folder_placed" else None):
            with self.assertRaises(OSError):
                self.flow.apply(plan["id"])
        self.assertFalse(orphan.exists())  # swept at the start of that change
        pending = self.library.read()["pending"]
        journal = self.interface / f".steward-{pending['token']}"
        snapshot = ordinary_tree(journal)
        self.assertEqual(self.sweep(), [])
        self.assertEqual(ordinary_tree(journal), snapshot)  # untouched: Recover's job
        second = self.orphan()
        status = self.library.recovery_status()["pending"]
        self.assertTrue(status["can_recover"])
        self.library.recover(expected=status["id"])
        self.assertFalse(second.exists())   # Recover swept the other orphan
        self.assertFalse(journal.exists())  # and cleaned its own workspace as before
        self.assertEqual(ordinary_tree(self.game.root), before)
        self.assertIsNone(self.library.read()["pending"])


class FailClosedTests(SweepFixture):
    def setUp(self):
        super().setUp()
        self.install("1", files=1, size=1024)
        self.before = self.protected()

    def tearDown(self):
        self.assertEqual(self.protected(), self.before)  # AddOns, WTF, SavedVariables, library untouched

    def test_a_marked_orphan_is_swept(self):
        path = self.orphan()
        self.assertEqual(self.sweep(), [])
        self.assertFalse(path.exists())

    def test_a_missing_marker_keeps_it(self):
        path = self.orphan(marker=False)
        self.kept(path, self.sweep())

    def test_a_marker_for_another_token_game_or_library_keeps_it(self):
        owner = self.library.workspace_owner(TOKEN)
        for field, value in (("token", "f" * 32), ("game", "C:/Other"), ("library", "other.json"), ("schema_version", 2)):
            with self.subTest(field=field):
                path = self.orphan(owner={**owner, field: value})
                self.kept(path, self.sweep())
                library_module.shutil.rmtree(path)

    def test_an_unreadable_or_oversized_marker_keeps_it(self):
        for content in (b"{not json", b"\xff\xfe", b" " * 5000 + json.dumps(self.library.workspace_owner(TOKEN)).encode()):
            with self.subTest(content=content[:8]):
                path = self.orphan(marker=False)
                (path / MARKER).write_bytes(content)
                self.kept(path, self.sweep())
                library_module.shutil.rmtree(path)

    def test_a_marker_that_is_a_link_keeps_it(self):
        path = self.orphan(marker=False)
        real = self.root / "forged.json"
        real.write_text(json.dumps(self.library.workspace_owner(TOKEN)), encoding="utf-8")
        make_file_link(self, real, path / MARKER)  # skips where the account may not create symlinks
        try:
            self.kept(path, self.sweep())
            self.assertTrue(real.exists())
        finally:
            remove_file_link(path / MARKER)

    def test_a_marker_that_is_a_folder_keeps_it(self):
        path = self.orphan(marker=False)
        (path / MARKER).mkdir()
        self.kept(path, self.sweep())

    def test_a_link_inside_keeps_it_and_its_target(self):
        path = self.orphan()
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "keep.txt").write_text("mine", encoding="utf-8")
        linked = path / "new" / "QuestAudio" / "linked"
        make_dir_link(self, outside.absolute(), linked)  # a junction on unprivileged Windows
        try:
            self.kept(path, self.sweep())
            self.assertTrue(is_dir_link(linked))
        finally:
            remove_dir_link(linked)  # the link itself, never through it
        self.assertEqual((outside / "keep.txt").read_text(encoding="utf-8"), "mine")

    def test_a_workspace_that_is_itself_a_link_keeps_it_and_its_target(self):
        target = self.root / "elsewhere"
        target.mkdir()
        (target / MARKER).write_text(json.dumps(self.library.workspace_owner(TOKEN)), encoding="utf-8")
        link = self.interface / f".steward-{TOKEN}"
        make_dir_link(self, target.absolute(), link)
        try:
            notices = self.sweep()
            self.assertTrue(is_dir_link(link))
            self.assertTrue((target / MARKER).is_file())
            self.assertEqual([row["workspace"] for row in notices], [link.name])
        finally:
            remove_dir_link(link)

    def test_a_windows_reparse_point_inside_keeps_it(self):
        """The `st_file_attributes & FILE_ATTRIBUTE_REPARSE_POINT` branch of is_link, stubbed on Linux."""
        path = self.orphan()
        junction = path / "new" / "QuestAudio"
        real_lstat = Path.lstat

        class Attributes:
            def __init__(self, info):
                self.st_mode, self.st_file_attributes = info.st_mode, 0x400

        def lstat(self_):
            info = real_lstat(self_)
            return Attributes(info) if self_ == junction else info
        with patch.object(addon_files.Path, "lstat", lstat):
            notices = self.sweep()
        self.kept(path, notices)
        self.assertIn("contains a link", notices[0]["reason"])

    def test_a_windows_reparse_point_at_the_workspace_keeps_it(self):
        path = self.orphan()
        real_lstat = Path.lstat

        class Attributes:
            def __init__(self, info):
                self.st_mode, self.st_file_attributes = info.st_mode, 0x400

        def lstat(self_):
            info = real_lstat(self_)
            return Attributes(info) if self_ == path else info
        with patch.object(addon_files.Path, "lstat", lstat):
            notices = self.sweep()
        self.kept(path, notices)
        self.assertIn("is a link", notices[0]["reason"])

    def test_siblings_that_do_not_match_exactly_are_untouched(self):
        owner = self.library.workspace_owner
        names = (".steward-notes", f".steward-{TOKEN[:31]}", f".steward-{TOKEN}0", f".steward-{TOKEN.upper()}",
                 f"steward-{TOKEN}", f".Steward-{TOKEN}", f"x.steward-{TOKEN}")
        nested = self.game.addons / f".steward-{TOKEN}"  # not a direct child of Interface
        nested.mkdir()
        (nested / MARKER).write_text(json.dumps(owner(TOKEN)), encoding="utf-8")
        self.before = self.protected()
        # Where the filesystem folds letter case (NTFS), `.steward-<HEX>` and `.Steward-<hex>` are one name:
        # each case variant then gets its own round instead of colliding with the other.
        rounds = [list(names)]
        if folds_case(self.interface):
            rounds = []
            for name in names:
                free = next((group for group in rounds if name.casefold() not in {n.casefold() for n in group}), None)
                if free is None:
                    rounds.append(free := [])
                free.append(name)
        for group in rounds:
            with self.subTest(names=group):
                made = []
                try:
                    for name in group:
                        path = self.interface / name
                        path.mkdir()
                        made.append(path)
                        (path / MARKER).write_text(json.dumps(owner(name.rsplit("-", 1)[-1])), encoding="utf-8")
                        (path / "note.txt").write_text("user data", encoding="utf-8")
                    self.assertEqual(self.sweep(), [])
                    for name in group:
                        self.assertEqual((self.interface / name / "note.txt").read_text(encoding="utf-8"), "user data")
                    self.assertTrue((nested / MARKER).is_file())
                finally:
                    if len(rounds) > 1:  # roll this round back so the next one starts clean
                        for path in made:
                            library_module.shutil.rmtree(path)  # real folders this round made, no links

    def test_an_interrupted_deletion_keeps_its_marker_and_finishes_next_time(self):
        path = self.orphan()
        (path / "old").mkdir()
        (path / "old" / "a.txt").write_text("a", encoding="utf-8")
        real = library_module.shutil.rmtree
        calls = []

        def failing(target, *args, **kwargs):
            calls.append(Path(target).name)
            if len(calls) == 2:
                raise PermissionError("file in use")
            return real(target, *args, **kwargs)
        with patch.object(library_module.shutil, "rmtree", side_effect=failing):
            notices = self.sweep()
        self.assertEqual([row["workspace"] for row in notices], [path.name])
        self.assertTrue((path / MARKER).is_file())  # deleted last: ownership is still proven
        self.assertEqual(self.sweep(), [])
        self.assertFalse(path.exists())

    def test_one_kept_workspace_does_not_stop_the_others(self):
        kept = self.orphan(marker=False)
        swept = self.orphan(token="f" * 32)
        notices = self.sweep()
        self.kept(kept, notices)
        self.assertFalse(swept.exists())


if __name__ == "__main__":
    unittest.main()
