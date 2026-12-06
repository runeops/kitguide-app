"""AW-12 gap tests: completed Undo stays separate from Recover and personal settings, and fails closed.

Every assertion reads the disposable installation and private library directly; a returned message is
never the proof.
"""

import os
from pathlib import Path
import shutil
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from addon_files import StewardError, is_link, read_json, write_json
from portable_steward.library import COMPLETED_LIMIT, Game, Library, ordinary_tree
import test_completed_undo

Base = test_completed_undo.CompletedUndoTests
HOLD_FIELDS = {"hold", "held", "pin", "pinned", "ignore", "ignored", "version_eq", "exact_version",
               "update_preference", "locked_version"}


def tree_bytes(root):
    """Every file's bytes under `root`, read without following links."""
    root = Path(root)
    return {path.relative_to(root).as_posix(): path.read_bytes()
            for path in sorted(root.rglob("*")) if path.is_file() and not path.is_symlink()}


def is_dir_link(path):
    """A directory symlink or (Windows) junction, detected without following it."""
    return is_link(Path(path))  # The library's own rule: a symlink or any Windows reparse point.


def make_dir_link(test, target, link):
    """`link` -> `target` as a directory symlink; on unprivileged Windows (WinError 1314) a junction.

    Skips the calling (sub)test when neither can be made, so a link case never runs half set up.
    """
    try:
        os.symlink(target, link, target_is_directory=True)
        return
    except (OSError, NotImplementedError):
        if sys.platform != "win32":
            test.skipTest("symlinks unavailable")
    try:
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    except (ImportError, AttributeError, OSError):
        test.skipTest("symlinks/junctions unavailable")


def remove_dir_link(link):
    """Remove a directory symlink or junction itself, never its target; absent is fine."""
    link = Path(link)
    if not is_dir_link(link):
        return
    if sys.platform == "win32":
        os.rmdir(link)  # Removes a directory symlink or junction without touching the target.
    else:
        link.unlink()


def put_back(parked, original):
    """Undo a park-and-link setup in any partial state: drop the link, then move the folder home."""
    remove_dir_link(original)
    if parked.exists() and not os.path.lexists(original):
        parked.rename(original)


class Fixture(unittest.TestCase):
    # The shared disposable-client fixture; assigned rather than inherited so its tests run once.
    setUp = Base.setUp
    apply_release = Base.apply_release
    backup = Base.backup
    undo = Base.undo

    def snapshot(self):
        return tree_bytes(self.game.root), self.library.file.read_bytes()

    def assert_blocked(self, kind, action, before=None, pattern=""):
        """A reviewed blocker with a typed cause, and not one byte written to the game or library."""
        before = before or self.snapshot()
        with self.assertRaisesRegex(StewardError, pattern) as raised:
            action()
        self.assertEqual(raised.exception.issue_kind, kind, str(raised.exception))
        self.assertEqual(self.snapshot(), before)
        if self.library.read()["pending"] is None:
            self.assertEqual(list(self.game.addons.parent.glob(".steward-*")), [])
        return raised.exception

    def update_pair(self):
        key = self.apply_release("Example", "1")
        receipt = self.apply_release("Example", "2", key, extra="ExampleExtra")
        return key, receipt


class UndoKeepsIntentAndSettingsTests(Fixture):
    def test_update_undo_restores_the_exact_receipt_row_and_the_next_check_offers_the_update(self):
        key = self.apply_release("Example", "1")
        original = self.library.read()["packages"][key]
        receipt = self.apply_release("Example", "2", key)
        record = read_json(self.backup(receipt) / "receipt.json")
        self.undo(receipt)
        restored = self.library.read()["packages"][key]
        # A6: exactly the receipt's earlier row; nothing holds, pins, ignores or locks the version.
        self.assertEqual(restored, record["packages_before"][key])
        self.assertEqual(restored, original)
        self.assertFalse(HOLD_FIELDS & set(restored))
        self.assertEqual(restored["version"], "1")
        self.assertEqual(ordinary_tree(self.game.addons / "Example"), original["folders"]["Example"])

        from portable_steward import publishers
        release = {"id": 202, "version": "2", "name": "Example-2.zip", "beta": False, "notes": "",
                   "url": "https://github.com/test/Example/releases/download/v2/Example-2.zip",
                   "changelog_url": "https://github.com/test/Example/releases/tag/v2"}
        with patch.object(publishers, "releases", return_value=[release]):
            result = publishers.check_updates(self.library.read()["packages"])[key]
        self.assertEqual(result["state"], "Available", result)
        self.assertEqual((restored["version"], result["candidate"]["version"]), ("1", "2"))

    def test_settings_are_byte_identical_across_update_and_removal_undo(self):
        wtf = self.game.root / "WTF"
        for path, content in (("Config.wtf", b'SET locale "enUS"\r\n'),
                              ("Account/ME/SavedVariables/Example.lua", b"ExampleDB = { seen = 1 }\n"),
                              ("Account/ME/Realm/Hero/SavedVariables/ExampleExtra.lua", b"ExtraDB = {}\n")):
            (wtf / path).parent.mkdir(parents=True, exist_ok=True)
            (wtf / path).write_bytes(content)
        settings = tree_bytes(wtf)
        stamps = {path: path.stat().st_mtime_ns for path in wtf.rglob("*") if path.is_file()}
        key, receipt = self.update_pair()
        self.undo(receipt)
        first = self.apply_release("First", "1")
        second = self.apply_release("Second", "1", dependency="First")
        packages = self.library.read()["packages"]
        self.library.remove_many([first, second])
        grouped = self.library.read()["last_recovery"]
        self.undo(grouped)
        self.assertEqual(self.library.read()["packages"], packages)
        for name in ("First", "Second"):
            self.assertEqual(ordinary_tree(self.game.addons / name), packages[first if name == "First" else second]["folders"][name])
        self.undo(self.library.change(package_id=second))
        self.assertEqual(self.library.read()["packages"], packages)
        self.assertEqual(tree_bytes(wtf), settings)
        self.assertEqual({path: path.stat().st_mtime_ns for path in wtf.rglob("*") if path.is_file()}, stamps)
        # No settings backup or copy was made in Kitguide's own storage either.
        self.assertFalse(any("WTF" in path.parts or path.name.endswith(".lua")
                             for path in self.library.home.rglob("*")))


class UndoFailsClosedTests(Fixture):
    def test_external_modification_is_a_reviewed_blocker_and_files_stay_untouched(self):
        key, receipt = self.update_pair()
        review = self.library.undo_preview(receipt)
        (self.game.addons / "Example" / "local.lua").write_text("-- edited by hand\n")
        self.assert_blocked("changed_files", lambda: self.library.undo_preview(receipt), pattern="changed")
        self.assert_blocked("changed_files", lambda: self.library.undo_apply(receipt, review["id"]))
        self.assertEqual(self.library.read()["packages"][key]["version"], "2")

    def test_missing_tampered_or_linked_recovery_material_blocks_before_any_write(self):
        key, receipt = self.update_pair()
        review = self.library.undo_preview(receipt)
        backup = self.backup(receipt)
        retained = backup / "Example"
        parked = self.root / "parked"
        record = backup / "receipt.json"
        original = record.read_bytes()
        toc = (retained / "Example.toc").read_bytes()  # Restored byte-exact (no newline translation).
        cases = {
            "missing copy": ("recovery_copy_unverified",
                             lambda: retained.rename(parked), lambda: put_back(parked, retained)),
            "changed copy": ("recovery_copy_unverified",
                             lambda: (retained / "Example.toc").write_text("changed"),
                             lambda: (retained / "Example.toc").write_bytes(toc)),
            "link inside copy": ("recovery_copy_unverified",
                                 lambda: make_dir_link(self, self.root, retained / "elsewhere"),
                                 lambda: remove_dir_link(retained / "elsewhere")),
            "linked copy": ("recovery_copy_unverified",
                            lambda: (retained.rename(parked), make_dir_link(self, parked, retained)),
                            lambda: put_back(parked, retained)),
            "tampered receipt": ("receipt_unverified",
                                 lambda: record.write_bytes(original + b" "), lambda: record.write_bytes(original)),
            "hard-linked receipt": ("receipt_unverified",
                                    lambda: os.link(backup / "receipt.json", self.root / "receipt-copy.json"),
                                    lambda: (self.root / "receipt-copy.json").unlink(missing_ok=True)),
            "missing receipt": ("receipt_unverified",
                                lambda: (backup / "receipt.json").rename(self.root / "receipt.json"),
                                lambda: (self.root / "receipt.json").exists()
                                and (self.root / "receipt.json").rename(backup / "receipt.json")),
            "linked recovery folder": ("receipt_unverified",
                                       lambda: (backup.rename(parked), make_dir_link(self, parked, backup)),
                                       lambda: put_back(parked, backup)),
            "link in current folder": ("changed_files",
                                       lambda: make_dir_link(self, self.root, self.game.addons / "Example" / "elsewhere"),
                                       lambda: remove_dir_link(self.game.addons / "Example" / "elsewhere")),
        }
        for name, (kind, break_it, repair) in cases.items():
            with self.subTest(name):
                try:
                    # Inside the guard: a setup that fails or skips part-way is still rolled back, so
                    # no later case starts with a parked copy or a missing receipt or recovery folder.
                    break_it()
                    before = self.snapshot()
                    self.assert_blocked(kind, lambda: self.library.undo_preview(receipt), before)
                    self.assert_blocked(kind, lambda: self.library.undo_apply(receipt, review["id"]), before)
                finally:
                    repair()
                    self.assertFalse(os.path.lexists(parked), f"{name}: parked folder left behind")
                    self.assertFalse(is_dir_link(retained) or is_dir_link(backup), f"{name}: link left behind")
                self.assertEqual(self.library.undo_preview(receipt)["id"], review["id"])
        self.undo(receipt)
        self.assertEqual(self.library.read()["packages"][key]["version"], "1")

    def test_later_dependent_change_and_missing_dependency_are_typed_blockers(self):
        key, receipt = self.update_pair()
        self.apply_release("Consumer", "1", dependency="ExampleExtra")
        self.assert_blocked("dependency", lambda: self.library.undo_preview(receipt), pattern="Consumer still depends")
        first = self.apply_release("First", "1")
        second = self.apply_release("Second", "1", dependency="First")
        removed = self.library.change(package_id=second)
        self.library.change(package_id=first)
        self.assert_blocked("dependency", lambda: self.library.undo_preview(removed), pattern="(?i)Second needs First")

    def test_pending_journal_refuses_undo_and_recover_keeps_completed_history(self):
        key, receipt = self.update_pair()
        history = self.library.read()["completed_history"]
        self.assertEqual([proof["id"] for proof in history], [receipt])
        def interrupt(point):
            if point == "new_folder_placed":
                raise OSError("cut")

        with patch.object(self.library, "checkpoint", side_effect=interrupt):
            with self.assertRaisesRegex(OSError, "cut"):
                self.apply_release("Example", "3", key)
        self.assert_blocked("recovery_required", lambda: self.library.undo_preview(receipt), pattern="Recover")
        pending = self.library.recovery_status()["pending"]
        self.library.recover(pending["id"])
        # Recover answers the interrupted change only; it never consumes or rewrites completed history.
        self.assertEqual(self.library.read()["completed_history"], history)
        self.undo(receipt)
        self.assertEqual(self.library.read()["packages"][key]["version"], "1")


class InterruptedUndoTests(Fixture):
    def test_each_checkpoint_recovers_files_and_rows_together_and_keeps_the_original_proof(self):
        key, receipt = self.update_pair()
        review = self.library.undo_preview(receipt)
        state = self.library.read()
        folders = {name: ordinary_tree(self.game.addons / name) for name in ("Example", "ExampleExtra")}
        for boundary in ("journal_written", "old_folder_saved", "new_folder_placed", "before_commit"):
            with self.subTest(boundary=boundary):
                def interrupt(point):
                    if point == boundary:
                        raise OSError("interrupted undo")

                with patch.object(self.library, "checkpoint", side_effect=interrupt):
                    with self.assertRaisesRegex(OSError, "interrupted undo"):
                        self.library.undo_apply(receipt, review["id"])
                reopened = Library(self.library.home, self.game)
                pending = reopened.read()["pending"]
                self.assertEqual(pending["packages_before"], state["packages"])
                reopened.recover(pending["token"])
                after = reopened.read()
                self.assertEqual(after["packages"], state["packages"])
                self.assertEqual(after["completed_history"], state["completed_history"])
                self.assertEqual(after["last_recovery"], state["last_recovery"])
                self.assertEqual({name: ordinary_tree(self.game.addons / name) for name in folders}, folders)
                self.assertEqual(reopened.undo_preview(receipt)["id"], review["id"])

    def test_game_opening_between_folder_writes_leaves_a_recoverable_journal(self):
        key, receipt = self.update_pair()
        review = self.library.undo_preview(receipt)
        state = self.library.read()
        folders = {name: ordinary_tree(self.game.addons / name) for name in ("Example", "ExampleExtra")}
        calls = []

        def closed():
            calls.append(None)
            if len(calls) == 5:  # The second folder rename: after the journal and the first rename.
                raise StewardError("WoW opened", issue_kind="game_open")

        with patch.object(Game, "require_closed", side_effect=closed):
            with self.assertRaisesRegex(StewardError, "WoW opened"):
                self.library.undo_apply(receipt, review["id"])
        self.assertTrue(self.library.recovery_status()["pending"]["can_recover"])
        self.library.recover()
        self.assertEqual(self.library.read()["packages"], state["packages"])
        self.assertEqual({name: ordinary_tree(self.game.addons / name) for name in folders}, folders)
        self.assertEqual([row["receipt"] for row in self.library.undo_history()["entries"]], [receipt])


class HistoryScopeTests(Fixture):
    def test_retention_keeps_the_newest_25_and_add_or_undo_never_enter(self):
        key = self.apply_release("Example", "1")
        receipts = [self.apply_release("Example", str(version), key) for version in range(2, COMPLETED_LIMIT + 3)]
        history = [proof["id"] for proof in self.library.read()["completed_history"]]
        self.assertEqual(history, receipts[::-1][:COMPLETED_LIMIT])
        self.assertNotIn(receipts[0], history)
        added = self.apply_release("Other", "1")
        self.assertEqual([proof["id"] for proof in self.library.read()["completed_history"]], history)
        self.undo(receipts[-1])
        after = [proof["id"] for proof in self.library.read()["completed_history"]]
        self.assertEqual(after, history[1:])
        self.assertNotIn(self.library.read()["last_recovery"], after)
        self.assertIn(added, self.library.read()["packages"])

    def test_history_belongs_to_one_installation(self):
        key, receipt = self.update_pair()
        other_game = Game(self.root / "other/_forever_", self.game.version)
        other = Library(self.library.home, other_game)
        with patch.object(Game, "find", return_value=other_game):
            self.assertEqual(other.undo_history(), {"entries": []})
            # A proof copied into another installation's library is not that installation's history.
            write_json(other.file, {"schema": 1, "packages": {}, "pending": None,
                                    "completed_history": self.library.read()["completed_history"]})
            self.assertEqual(other.undo_history(), {"entries": []})
            with self.assertRaises(StewardError) as raised:
                other.undo_preview(receipt)
            self.assertEqual(raised.exception.issue_kind, "receipt_unverified")
        self.assertEqual([row["receipt"] for row in self.library.undo_history()["entries"]], [receipt])

    def test_legacy_pointer_is_never_undoable_and_the_next_commit_starts_history_fresh(self):
        key, receipt = self.update_pair()
        orphan = "b" * 32
        shutil.copytree(self.backup(receipt), self.backup(orphan))
        state = self.library.read()
        del state["completed_history"]
        write_json(self.library.file, state)
        # No fingerprint was stored when that change committed, so the legacy library has no Undo history.
        self.assertEqual(self.library.undo_history(), {"entries": []})
        for token in (receipt, orphan):
            self.assert_blocked("receipt_unverified", lambda: self.library.undo_preview(token),
                                pattern="older Addonwell without a fingerprint")
            self.assert_blocked("receipt_unverified", lambda: self.library.undo_apply(token, "0" * 64),
                                pattern="older Addonwell without a fingerprint")
        # A receipt and retained folder edited to agree with each other are still refused: nothing in the
        # library file vouches for either one.
        retained = self.backup(receipt) / "Example"
        (retained / "Example.toc").write_bytes(b"## Interface: 16001\n## Version: 0-tampered\n")
        (retained / "payload.lua").write_bytes(b"-- injected\n")
        forged = ordinary_tree(retained)
        record_path = self.backup(receipt) / "receipt.json"
        record = read_json(record_path)
        record["before"]["Example"] = forged
        record["packages_before"][key]["folders"]["Example"] = forged
        write_json(record_path, record)
        for attempt in (lambda: self.library.undo_preview(receipt), lambda: self.library.undo_apply(receipt, "0" * 64)):
            self.assert_blocked("receipt_unverified", attempt, pattern="older Addonwell without a fingerprint")
        self.assertEqual(self.library.read()["packages"][key]["version"], "2")
        self.assertFalse((self.game.addons / "Example" / "payload.lua").exists())
        # The first new commit starts the history fresh with only its own entry; nothing legacy is seeded.
        self.apply_release("Unrelated", "1")  # An add: it never enters the history.
        self.assertEqual(self.library.read()["completed_history"], [])
        removal = self.library.change(package_id=self.apply_release("Third", "1"))
        proofs = self.library.read()["completed_history"]
        self.assertEqual([proof["id"] for proof in proofs], [removal])
        self.assertEqual([row["receipt"] for row in self.library.undo_history()["entries"]], [removal])
        self.assert_blocked("receipt_unverified", lambda: self.library.undo_preview(receipt), pattern="older Addonwell")
        self.undo(removal)
        self.assertEqual(self.library.read()["packages"][key]["version"], "2")

    def test_legacy_pointer_for_another_installation_or_an_add_is_not_history(self):
        key = self.apply_release("Example", "1")
        state = self.library.read()
        del state["completed_history"]
        write_json(self.library.file, state)
        self.assertEqual(self.library.undo_history(), {"entries": []})  # The pointer names an add.
        receipt = self.apply_release("Example", "2", key)
        state = self.library.read()
        del state["completed_history"]
        write_json(self.library.file, state)
        record = read_json(self.backup(receipt) / "receipt.json")
        write_json(self.backup(receipt) / "receipt.json", record | {"game": str(self.root / "elsewhere")})
        self.assertEqual(self.library.undo_history(), {"entries": []})


class PreviewApplyDriftTests(Fixture):
    """A9: the library, the native bridge and the dashboard each recheck folders and dependencies at apply."""

    def desktop(self):
        from desktop_bridge import Desktop
        desktop = Desktop(self.library.home)
        desktop.library = self.library
        return lambda action, receipt, expected=None: desktop.request(
            action, {"receipt": receipt, **({"expected": expected} if expected else {})})

    def dashboard(self):
        import steward_gui
        root = self.root / "dashboard"
        write_json(root / "reports/session-state.json",
                   {"target": {"game_root": str(self.game.root), "build": self.game.version}})
        write_json(root / "reports/shared-store.json",
                   {"schema": 1, "home": str(self.library.home), "game": str(self.game.root)})
        sync = patch.object(steward_gui, "sync_records", return_value=True)
        sync.start()
        self.addCleanup(sync.stop)

        def call(action, receipt, expected=None):
            name = action.replace("_", "-")
            code, result = steward_gui.library_action(
                root, {"action": name, "receipt": receipt, **({"expected": expected} if expected else {})},
                None if name == "undo-preview" else (lambda *args, **kwargs: None))
            if code != 200:
                # A refusal is a reply (the direct route's body, or the apply job's recorded result).
                self.assertEqual(code, 400, result)
                self.dashboard_reply = result
                raise StewardError(result["message"], issue_kind=result.get("issue_kind"))
            return result
        return call

    def interfaces(self):
        return {"library": lambda action, receipt, expected=None: (
                    self.library.undo_preview(receipt) if action == "undo_preview"
                    else self.library.undo_apply(receipt, expected)),
                "desktop": self.desktop(), "dashboard": self.dashboard()}

    def test_folder_modified_after_preview_is_blocked_at_apply(self):
        for name, call in self.interfaces().items():
            with self.subTest(name):
                key = self.apply_release(f"Drift{name}", "1")
                receipt = self.apply_release(f"Drift{name}", "2", key)
                review = call("undo_preview", receipt)
                (self.game.addons / f"Drift{name}" / "local.lua").write_text("-- edited\n")
                self.assert_blocked("changed_files", lambda: call("undo_apply", receipt, review["id"]))
                (self.game.addons / f"Drift{name}" / "local.lua").unlink()
                result = call("undo_apply", receipt, call("undo_preview", receipt)["id"])
                self.assertTrue(result["receipt"])
                self.assertEqual(self.library.read()["packages"][key]["version"], "1")

    def test_dependency_removed_after_preview_is_blocked_at_apply(self):
        for name, call in self.interfaces().items():
            with self.subTest(name):
                provider = self.apply_release(f"Lib{name}", "1")
                consumer = self.apply_release(f"Use{name}", "1", dependency=f"Lib{name}")
                receipt = self.library.change(package_id=consumer)
                review = call("undo_preview", receipt)
                self.library.change(package_id=provider)
                self.assert_blocked("dependency", lambda: call("undo_apply", receipt, review["id"]),
                                    pattern=f"(?i)needs Lib{name}")
                self.assertNotIn(consumer, self.library.read()["packages"])
                self.assertFalse((self.game.addons / f"Use{name}").exists())

    def test_a_still_valid_change_after_preview_makes_the_review_stale(self):
        for name, call in self.interfaces().items():
            with self.subTest(name):
                key = self.apply_release(f"Stale{name}", "1")
                receipt = self.apply_release(f"Stale{name}", "2", key)
                review = call("undo_preview", receipt)
                self.apply_release(f"Bystander{name}", "1")
                self.assert_blocked("stale_review", lambda: call("undo_apply", receipt, review["id"]),
                                    pattern="Review this change again")
                self.assertEqual(self.library.read()["packages"][key]["version"], "2")

    def test_dashboard_route_names_recover_for_a_pending_journal(self):
        import json
        import threading
        import steward_gui
        from urllib.error import HTTPError
        from urllib.request import ProxyHandler, Request, build_opener
        self.dashboard()
        key, receipt = self.update_pair()

        def interrupt(point):
            if point == "journal_written":
                raise OSError("cut")

        with patch.object(self.library, "checkpoint", side_effect=interrupt), self.assertRaises(OSError):
            self.apply_release("Example", "3", key)
        before = self.snapshot()
        server, url = steward_gui.make_server(root=self.root / "dashboard")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            body = json.dumps({"action": "undo-preview", "receipt": receipt}).encode()
            origin = f"http://127.0.0.1:{server.server_port}"
            request = Request(url + "api/library", data=body, method="POST",
                              headers={"Content-Type": "application/json", "Origin": origin})
            with self.assertRaises(HTTPError) as refused:
                build_opener(ProxyHandler({})).open(request, timeout=10)
            self.assertEqual(refused.exception.code, 400)
            reply = json.loads(refused.exception.read())
            self.assertEqual(reply["issue_kind"], "recovery_required")
            self.assertIs(reply["pending"], True)
            self.assertRegex(reply["message"], "Recover the interrupted change")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
        self.assertEqual(self.snapshot(), before)


class ClosedGameAndPendingRoutingTests(PreviewApplyDriftTests):
    """AW-12 fixup: a review needs a closed game, and a pending journal always routes to Recover."""

    test_folder_modified_after_preview_is_blocked_at_apply = None
    test_dependency_removed_after_preview_is_blocked_at_apply = None
    test_a_still_valid_change_after_preview_makes_the_review_stale = None
    test_dashboard_route_names_recover_for_a_pending_journal = None

    @staticmethod
    def game_open():
        error = StewardError("Exit WoW and other addon managers first. Open: Wow.exe", issue_kind="game_open")
        error.game_running = True
        raise error

    def test_preview_with_the_game_open_is_refused_and_writes_nothing(self):
        key, receipt = self.update_pair()
        history = self.library.undo_history()
        for name, call in self.interfaces().items():
            with self.subTest(name), patch.object(Game, "require_closed", side_effect=self.game_open):
                self.assert_blocked("game_open", lambda: call("undo_preview", receipt), pattern="Exit WoW")
                # Listing completed changes only reads receipts, so it stays available while WoW is open.
                self.assertEqual(self.library.undo_history(), history)
        self.assertEqual(self.dashboard_reply["issue"]["kind"], "game_open")
        self.assertIs(self.dashboard_reply["pending"], False)
        self.assertEqual(self.library.read()["packages"][key]["version"], "2")
        self.assertEqual(self.library.undo_preview(receipt)["receipt"], receipt)

    def opens_mid_write(self):
        """WoW opens after the journal and the first folder move: the next require_closed refuses."""
        opened = []

        def checkpoint(_library, point):
            if point == "old_folder_saved":
                opened.append(point)

        def closed():
            if opened:
                self.game_open()

        return patch.multiple(Library, checkpoint=checkpoint), patch.object(Game, "require_closed", side_effect=closed)

    def assert_recoverable(self, state, folders):
        pending = self.library.recovery_status()["pending"]
        self.assertTrue(pending["can_recover"], pending)
        self.library.recover(pending["id"])
        self.assertEqual(self.library.read()["packages"], state["packages"])
        self.assertEqual({name: ordinary_tree(self.game.addons / name) for name in folders}, folders)

    def interrupted(self):
        key, receipt = self.update_pair()
        review = self.library.undo_preview(receipt)
        state = self.library.read()
        folders = {name: ordinary_tree(self.game.addons / name) for name in ("Example", "ExampleExtra")}
        return receipt, review, state, folders

    def test_dashboard_reply_and_job_route_to_recover_for_game_open_with_a_journal(self):
        import steward_gui
        from gui.jobs import Jobs
        import time
        call = self.dashboard()
        receipt, review, state, folders = self.interrupted()
        checkpoint, closed = self.opens_mid_write()
        root = self.root / "dashboard"
        jobs = Jobs(root)
        with checkpoint, closed:
            jobs.start("library-undo-apply", None, [], lambda progress: steward_gui.library_action(
                root, {"action": "undo-apply", "receipt": receipt, "expected": review["id"]}, progress))
            deadline = time.monotonic() + 10
            while (job := jobs.current())["status"] == "running" and time.monotonic() < deadline:
                time.sleep(0.02)
        # The job the dashboard follows: refused as game_open, yet the fresh journal read says Recover.
        self.assertEqual(job["status"], "failed", job)
        self.assertEqual(job["result"]["issue_kind"], "game_open")
        self.assertEqual(job["result"]["issue"]["kind"], "game_open")
        self.assertIs(job["result"]["pending"], True)
        self.assertRegex(job["result"]["message"], "Exit WoW")
        self.assertIsNotNone(self.library.read()["pending"])
        # A review while that journal is pending is refused too, and its reply also routes to Recover.
        with self.assertRaises(StewardError):
            call("undo_preview", receipt)
        self.assertEqual(self.dashboard_reply["issue_kind"], "recovery_required")
        self.assertIs(self.dashboard_reply["pending"], True)
        self.assert_recoverable(state, folders)
        with self.assertRaises(StewardError):
            call("undo_apply", receipt, "0" * 64)
        self.assertIs(self.dashboard_reply["pending"], False)

    def test_desktop_refusal_leaves_the_journal_state_the_interface_routes_on(self):
        from desktop_bridge import Desktop
        desktop = Desktop(self.library.home)
        desktop.library = self.library
        receipt, review, state, folders = self.interrupted()
        checkpoint, closed = self.opens_mid_write()
        with checkpoint, closed, self.assertRaisesRegex(StewardError, "Exit WoW") as refused:
            desktop.request("undo_apply", {"receipt": receipt, "expected": review["id"]})
        self.assertEqual(refused.exception.issue_kind, "game_open")
        self.assertEqual(desktop.job["state"], "failed")
        self.assertEqual(desktop.job["issue"]["kind"], "game_open")
        # App.tsx reads recovery_status after any refused Undo (undoNeedsRecovery) and the snapshot's
        # `pending`; both report the journal even though the refusal was game_open.
        self.assertIsNotNone(desktop.request("recovery_status", {})["pending"])
        self.assertIs(desktop.request("snapshot", {})["pending"], True)
        with self.assertRaisesRegex(StewardError, "Recover") as blocked:
            desktop.request("undo_preview", {"receipt": receipt})
        self.assertEqual(blocked.exception.issue_kind, "recovery_required")
        self.assert_recoverable(state, folders)
        self.assertIsNone(desktop.request("recovery_status", {})["pending"])
        self.assertEqual(desktop.request("undo_preview", {"receipt": receipt})["id"], review["id"])


class InterfaceSeparationTests(unittest.TestCase):
    """A2/A9: the dashboard keeps Undo, Recover and personal settings apart and re-reviews a refusal."""

    def test_dashboard_controls(self):
        app = (Path(__file__).resolve().parents[1] / "tools/gui/app.js").read_text(encoding="utf-8")
        tools = app[app.index("function recoveryTools"):app.index("$(\"#recover-library\")")]
        self.assertIn("data-open-recovery>Recover an interrupted change", tools)
        self.assertIn("data-undo-history>Undo a completed change", tools)
        self.assertIn("Neither one changes your saved settings (WTF and SavedVariables)", tools)
        start = app.index("const undoFolderActions")
        undo = app[start:app.index("document.addEventListener(\"click\"", start)]
        self.assertNotIn('action:"recover"', undo)
        self.assertIn("Saved settings (WTF and SavedVariables) are not changed", undo)
        # A refused review or apply offers Recover whenever a journal is pending, otherwise a fresh review.
        # The choice reads the journal (the reply's fresh `pending`, else recovery status), never the error kind.
        self.assertIn("const recover = await undoNeedsRecovery(error);", undo)
        self.assertIn('if (typeof error.pending === "boolean") return error.pending;', undo)
        self.assertIn('libraryRequest({action:"recovery-status"})', undo)
        self.assertNotIn("issueKind", undo)
        self.assertIn("pending: job.result?.pending", app)
        self.assertIn("pending: result.pending", app)
        self.assertIn('data-undo-preview="${esc(receipt)}">Review this change again', undo)
        self.assertIn("content.innerHTML = undoBlocked(request.receipt, recover)", undo)


if __name__ == "__main__":
    unittest.main()
