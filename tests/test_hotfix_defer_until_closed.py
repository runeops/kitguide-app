"""Hotfix 3: "Prepare now & finish when WoW closes".

A normal update while WoW is open still stops at `game_open`, now with `defer_available` when WoW
itself is one of the blockers. The explicit deferred choice prepares into Kitguide's private storage
without touching Interface\\AddOns, saves the batch as `waiting`, and commits only after
require_closed passes. It never starts Play or the optional brief, survives a reload without being
reported as a crash, commits exactly once, and can be cancelled without any game-folder write.
"""
import errno
import json
import os
from pathlib import Path
import sys
from threading import Lock
from time import monotonic, sleep
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from addon_files import StewardError, write_json
from desktop_bridge import Desktop
from portable_steward import desktop_updates
from portable_steward.library import Game
from test_desktop_updates import UpdateFixture

REAL_REQUIRE_CLOSED = Game.require_closed


def wow_open(*_args):
    """require_closed while WoW itself is open. A fresh error each time, so no test shares its attributes."""
    error = StewardError("Exit WoW and other addon managers first. Open: Wow.exe", issue_kind="game_open")
    error.game_running = True
    raise error


class FakeMsvcrt:
    """Off Windows only: nonblocking byte-range locks that refuse a second holder of the same file."""
    LK_NBLCK, LK_UNLCK = 2, 0

    def __init__(self):
        self.held, self.guard = {}, Lock()

    def locking(self, fd, mode, _size):
        path = os.path.realpath(f"/proc/self/fd/{fd}")
        with self.guard:
            if mode == self.LK_UNLCK:
                self.held.pop(path, None)
            elif self.held.get(path, fd) != fd:
                raise OSError(errno.EACCES, "Locked")
            else:
                self.held[path] = fd


def processes(*names):
    return json.dumps([{"Name": name, "ExecutablePath": f"C:\\Elsewhere\\{name}"} for name in names])


class DeferFixture(UpdateFixture):
    def setUp(self):
        super().setUp()
        if sys.platform != "win32":
            locks = patch.dict(sys.modules, {"msvcrt": FakeMsvcrt()})
            locks.start()
            self.addCleanup(locks.stop)
        temp = patch("tempfile.tempdir", str(self.root))
        temp.start()
        self.addCleanup(temp.stop)
        self.desktop.game_poll_seconds = 0.01
        # Engine-level game checks and writer applies, in order. The writer's own internal
        # require_closed calls during a commit are not engine checks and are not recorded.
        self.events, self.writing = [], []

    def addon_files(self):
        addons = self.library.game.addons
        return sorted((path.relative_to(addons).as_posix(), path.read_bytes())
                      for path in addons.rglob("*") if path.is_file())

    def changes(self):
        calls, real = [], self.library.change

        def change(preview=None, package_id=None):
            calls.append(package_id)
            self.events.append(("apply", package_id))
            self.writing.append(package_id)
            try:
                return real(preview, package_id)
            finally:
                self.writing.pop()
        return calls, patch.object(self.library, "change", side_effect=change)

    def engine_check(self, decide):
        """A require_closed side effect: `decide()` answers engine checks; checks inside a write pass."""
        def closed():
            if not self.writing:
                self.events.append("check")
                decide()
        return closed

    def broken(self, *failing):
        cache = self.desktop.cache()["items"]
        ids = {cache[key]["candidate"]["id"] for key in failing}

        def download(asset, destination, progress):
            if asset["id"] in ids:
                destination.write_bytes(b"not the publisher ZIP")
                return
            return self.download(asset, destination, progress)
        return download

    def until(self, predicate, what):
        deadline = monotonic() + 10
        while not predicate():
            if monotonic() > deadline:
                self.fail(f"Timed out waiting for {what}")
            sleep(0.005)


class DeferOfferTests(DeferFixture):
    def test_normal_update_while_wow_is_open_still_refuses_and_offers_defer(self):
        key, _ = self.candidate("Alpha")
        before = self.addon_files()
        launch = MagicMock()
        self.closed.side_effect = lambda: REAL_REQUIRE_CLOSED(self.library.game)
        with patch("portable_steward.library.windows_query", return_value=processes("Wow.exe", "Battle.net.exe")), \
             patch("portable_steward.publishers.download", side_effect=self.download) as download:
            with self.assertRaises(StewardError) as raised:
                self.update([key], play=True, brief=True, launch_game=launch)
        issue = desktop_updates.issue_for(raised.exception)
        self.assertEqual((issue["kind"], issue["action"], issue["defer_available"]), ("game_open", "close_game", True))
        self.assertIn("Wow.exe", issue["message"])
        self.assertNotIn("Battle.net", issue["message"])
        download.assert_not_called()
        launch.assert_not_called()
        self.assertEqual(self.addon_files(), before)
        self.assertEqual(self.library.read()["packages"][key]["version"], "1.0")
        # The job remembers the exact selection so the UI can resubmit it with the explicit option.
        self.assertEqual(self.desktop.job["selection"]["keys"], [key])
        self.assertTrue(self.desktop.job["play_requested"])

    def test_only_a_competing_manager_open_keeps_the_close_first_blocker(self):
        key, _ = self.candidate("Alpha")
        self.closed.side_effect = lambda: REAL_REQUIRE_CLOSED(self.library.game)
        for names, offered in ((("CurseForge.exe",), False), (("WowUp.exe", "Battle.net.exe"), False),
                               (("Wow.exe", "CurseForge.exe"), True), (("WowClassic-64.exe",), True)):
            with self.subTest(names=names), \
                 patch("portable_steward.library.windows_query", return_value=processes(*names)):
                with self.assertRaises(StewardError) as raised:
                    self.update([key])
                issue = desktop_updates.issue_for(raised.exception)
                self.assertEqual(issue["kind"], "game_open")
                self.assertEqual(issue.get("defer_available", False), offered)
        # Battle.net and its Agent alone never block (Hotfix 1).
        with patch("portable_steward.library.windows_query", return_value=processes("Battle.net.exe", "Agent.exe")):
            REAL_REQUIRE_CLOSED(self.library.game)

    def test_retry_while_wow_is_open_is_not_offered_the_defer_path(self):
        key, _ = self.candidate("Alpha")
        self.closed.side_effect = wow_open
        with self.assertRaises(StewardError) as raised:
            self.update([key], prior_items=[{"id": "other", "state": "installed"}])
        self.assertNotIn("defer_available", desktop_updates.issue_for(raised.exception))


class DeferredEngineTests(DeferFixture):
    def test_prepares_privately_while_wow_is_open_then_commits_only_after_it_closes(self):
        alpha, _ = self.candidate("Alpha")
        bravo, _ = self.candidate("Bravo")
        before = self.addon_files()
        launch = MagicMock()
        calls, spy = self.changes()
        game = {"open": True}
        self.closed.side_effect = self.engine_check(lambda: game["open"] and wow_open())
        seen = {}

        def wait_for_game():
            job = self.desktop.job
            seen.update(state=job["state"], phase=job["phase"], message=job["message"],
                        items={item["id"]: dict(item) for item in job["items"]},
                        deferred=dict(job["deferred"]), files=self.addon_files(), events=list(self.events),
                        view=desktop_updates.continuation_view(job))
            game["open"] = False  # WoW closes.
            return "closed"

        with patch("portable_steward.publishers.download", side_effect=self.download), spy:
            result = self.update([alpha, bravo], play=True, brief=True, launch_game=launch,
                                 defer_until_closed=True, wait_for_game=wait_for_game)

        # While waiting: prepared in private storage, nothing written, honestly waiting.
        self.assertEqual((seen["state"], seen["phase"]), ("waiting", "waiting_for_game"))
        self.assertEqual(seen["files"], before)
        self.assertEqual(seen["events"], [])  # No game check and no write while preparing.
        for key in (alpha, bravo):
            item = seen["items"][key]
            self.assertEqual(item["state"], "prepared")
            plan = Path(self.desktop.workflow().load(item["plan_id"])["preview"]["archive"])
            self.assertTrue(plan.is_file())
            self.assertNotIn(str(self.library.game.root), str(plan))
        self.assertEqual(seen["deferred"]["keys"], [alpha, bravo])
        self.assertEqual(seen["deferred"]["state"], "waiting")
        self.assertTrue(seen["deferred"]["play_skipped"] and seen["deferred"]["brief_skipped"])
        self.assertIn("Nothing in your AddOns folder has changed yet", seen["message"])
        for word in ("Installed", "installed", "Finished", "up to date"):
            self.assertNotIn(word, seen["message"])
        self.assertEqual(seen["view"]["install"]["state"], "waiting")
        self.assertEqual(seen["view"]["launch"]["state"], "not_attempted")
        self.assertEqual(seen["view"]["brief"]["state"], "none")
        self.assertFalse(self.desktop.job["play_requested"])

        # After WoW closed: require_closed before each apply, real receipts, no Play, no brief.
        launch.assert_not_called()
        self.assertEqual(self.events, ["check", ("apply", alpha), "check", ("apply", bravo)])
        self.assertNotIn("failed", result)
        self.assertNotIn("launch", result)
        self.assertNotIn("brief_pending", result)
        for item in result["items"]:
            self.assertEqual(item["state"], "installed")
            self.assertIsNotNone(desktop_updates.load_receipt(self.desktop, item["receipt"]))
        self.assertEqual(self.desktop.job["state"], "complete")
        view = desktop_updates.continuation_view(self.desktop.job)
        self.assertEqual(view["launch"], {"state": "not_attempted", "requested": False, "deferred": True,
                                          "message": desktop_updates.DEFERRED_PLAY})

    def test_failed_sibling_keeps_independent_releases_staged_and_withholds_its_dependent(self):
        itemrack, _ = self.candidate("ItemRack")
        options, _ = self.candidate("ItemRackOptions", requires="ItemRack")
        charlie, _ = self.candidate("Charlie")
        launch = MagicMock()
        calls, spy = self.changes()
        self.closed.side_effect = wow_open
        staged = {}

        def wait_for_game():
            staged.update({item["id"]: item["state"] for item in self.desktop.job["items"]},
                          keys=list(self.desktop.job["deferred"]["keys"]))
            self.closed.side_effect = None
            return "closed"

        with patch("portable_steward.publishers.download", side_effect=self.broken(itemrack)), spy:
            result = self.update([options, itemrack, charlie], play=True, launch_game=launch,
                                 defer_until_closed=True, wait_for_game=wait_for_game)
        self.assertEqual(staged["keys"], [charlie])
        self.assertEqual((staged[options], staged[itemrack], staged[charlie]), ("blocked", "blocked", "prepared"))
        launch.assert_not_called()
        self.assertEqual(calls, [charlie])
        self.assertTrue(result["failed"])
        items = {item["id"]: item for item in result["items"]}
        self.assertEqual(items[charlie]["state"], "installed")
        self.assertIsNotNone(desktop_updates.load_receipt(self.desktop, items[charlie]["receipt"]))
        self.assertEqual(items[options]["issue"]["kind"], "dependency")
        self.assertNotIn("receipt", items[options])
        self.assertTrue(result["message"].startswith("Updated 1 of 3 addons. ItemRack (2.0): "))
        retry = desktop_updates.retry_selection(self.desktop, self.desktop.job)
        self.assertEqual(retry["keys"], [options, itemrack])

    def test_prepared_provider_commits_before_its_prepared_dependent(self):
        itemrack, _ = self.candidate("ItemRack")
        options, _ = self.candidate("ItemRackOptions", requires="ItemRack")
        calls, spy = self.changes()
        with patch("portable_steward.publishers.download", side_effect=self.download), spy:
            result = self.update([options, itemrack], defer_until_closed=True, wait_for_game=lambda: "closed")
        self.assertEqual(calls, [itemrack, options])
        self.assertEqual([item["state"] for item in result["items"]], ["installed", "installed"])

    def test_wow_reopening_mid_commit_keeps_receipts_and_never_plays(self):
        alpha, _ = self.candidate("Alpha")
        bravo, _ = self.candidate("Bravo")
        launch = MagicMock()
        calls, spy = self.changes()

        # WoW opens again after Alpha committed, before Bravo's write.
        self.closed.side_effect = self.engine_check(lambda: calls and wow_open())
        with patch("portable_steward.publishers.download", side_effect=self.download), spy:
            result = self.update([alpha, bravo], play=True, launch_game=launch,
                                 defer_until_closed=True, wait_for_game=lambda: "closed")
        launch.assert_not_called()
        self.assertEqual(self.events, ["check", ("apply", alpha), "check"])
        items = {item["id"]: item for item in result["items"]}
        self.assertEqual((items[alpha]["state"], items[bravo]["state"]), ("installed", "untouched"))
        self.assertIsNotNone(desktop_updates.load_receipt(self.desktop, items[alpha]["receipt"]))
        self.assertEqual(items[bravo]["next_action"], "close_game")
        self.assertNotIn("defer_available", result["issue"])
        self.assertTrue(result["failed"])
        self.assertEqual(self.library.read()["packages"][bravo]["version"], "1.0")

    def test_cancelled_wait_writes_nothing_and_stays_retryable(self):
        alpha, _ = self.candidate("Alpha")
        before = self.addon_files()
        calls, spy = self.changes()
        self.closed.side_effect = wow_open
        with patch("portable_steward.publishers.download", side_effect=self.download), spy:
            result = self.update([alpha], play=True, defer_until_closed=True, wait_for_game=lambda: "cancelled")
        self.assertEqual(calls, [])
        self.assertEqual(self.addon_files(), before)
        self.assertTrue(result["failed"] and result["cancelled"])
        self.assertEqual(result["installed"], 0)
        self.assertEqual(result["items"][0]["state"], "untouched")
        self.assertEqual(result["items"][0]["message"], desktop_updates.DEFERRED_CANCELLED_ITEM)
        self.assertEqual(self.desktop.job["deferred"]["state"], "cancelled")
        self.assertEqual(desktop_updates.continuation_view(self.desktop.job)["install"]["state"], "cancelled")
        self.assertEqual(desktop_updates.retry_selection(self.desktop, self.desktop.job)["keys"], [alpha])


class DeferredBridgeTests(DeferFixture):
    def start(self, keys, **payload):
        _, _, fingerprint = desktop_updates.selection(self.desktop)
        return self.desktop.request("start_job", {"action": "update", "payload": {
            "keys": keys, "fingerprint": fingerprint, **payload}})

    def wait_for_state(self, app, state):
        self.until(lambda: (app.job or {}).get("state") == state, f"job state {state}")

    def test_wow_open_refusal_then_explicit_defer_waits_and_cancel_writes_nothing(self):
        alpha, _ = self.candidate("Alpha")
        bravo, _ = self.candidate("Bravo")
        before = self.addon_files()
        self.closed.side_effect = wow_open
        with patch("portable_steward.publishers.download", side_effect=self.download), \
             patch("desktop_bridge.launch") as launch:
            refused = self.start([alpha, bravo], play=True, brief=True)
            self.desktop.join_workers()
            failed = self.desktop.job_status()
            self.assertEqual(failed["state"], "failed")
            self.assertEqual(failed["issue"]["kind"], "game_open")
            self.assertTrue(failed["issue"]["defer_available"])
            self.assertEqual(failed["selection"]["keys"], [alpha, bravo])

            # The explicit choice resubmits the same selection and flags with defer_until_closed.
            job = self.desktop.request("start_job", {"action": "update", "payload": {
                **failed["selection"], "play": True, "brief": True, "defer_until_closed": True}})
            self.assertNotEqual(job["id"], refused["id"])
            self.wait_for_state(self.desktop, "waiting")
            status = self.desktop.job_status()
            self.assertEqual(status["continuation"]["install"]["state"], "waiting")
            self.assertNotIn("retry", status)
            self.assertEqual(self.addon_files(), before)

            # One staged batch per installation: no overlapping update or other change while it waits.
            for action, payload in (("start_job", {"action": "update", "payload": failed["selection"]}),
                                    ("start_job", {"action": "check"}), ("retry_update", {"job_id": job["id"]})):
                with self.assertRaisesRegex(StewardError, "waiting for WoW to close"):
                    self.desktop.request(action, payload)

            cancelled = self.desktop.request("cancel_update", {"job_id": job["id"]})
        launch.assert_not_called()
        self.assertFalse(self.desktop._worker.is_alive())
        self.assertEqual(cancelled["state"], "failed")
        self.assertEqual(cancelled["deferred"]["state"], "cancelled")
        self.assertEqual(cancelled["result"]["cancelled"], True)
        self.assertEqual(cancelled["continuation"]["install"]["state"], "cancelled")
        self.assertEqual({item["state"] for item in cancelled["items"]}, {"untouched"})
        self.assertNotIn("receipt", json.dumps(cancelled["items"]))
        self.assertIsNone(self.desktop.brief)
        self.assertEqual(self.addon_files(), before)
        with self.assertRaisesRegex(StewardError, "still waiting"):
            self.desktop.request("cancel_update", {"job_id": job["id"]})

        # A later update can start, and installs once WoW is closed.
        self.closed.side_effect = None
        with patch("portable_steward.publishers.download", side_effect=self.download):
            self.start([alpha, bravo])
            self.desktop.join_workers()
        self.assertEqual(self.desktop.job_status()["state"], "complete")

    def test_reload_while_waiting_keeps_waiting_then_commits_exactly_once(self):
        alpha, _ = self.candidate("Alpha")
        bravo, _ = self.candidate("Bravo")
        before = self.addon_files()
        self.closed.side_effect = wow_open
        with patch("portable_steward.publishers.download", side_effect=self.download) as download, \
             patch("desktop_bridge.launch") as launch:
            job = self.start([alpha, bravo], play=True, defer_until_closed=True)
            self.wait_for_state(self.desktop, "waiting")
            # Kitguide closes while the batch waits: the waiter stops and the batch stays saved.
            self.desktop.stop_waiting()
            self.desktop.join_workers()
            self.assertEqual(download.call_count, 2)

            reopened = Desktop(self.desktop.home)
            reopened.library = self.library
            reopened.game_poll_seconds = 0.01
            self.assertEqual(reopened.job["id"], job["id"])
            self.assertEqual(reopened.job["state"], "waiting")
            self.assertEqual([item["state"] for item in reopened.job["items"]], ["prepared", "prepared"])
            self.assertNotIn("Stopped before installing", json.dumps(reopened.job))
            self.assertEqual(reopened.job_status()["continuation"]["install"]["state"], "waiting")
            with self.assertRaisesRegex(StewardError, "waiting for WoW to close"):
                reopened.request("start_job", {"action": "update", "payload": {"keys": [alpha], "fingerprint": "x"}})

            # Resumed while WoW is still open: it keeps waiting.
            calls, spy = self.changes()
            with spy:
                self.assertEqual(reopened.resume_deferred()["id"], job["id"])
                self.until(lambda: reopened.job.get("deferred", {}).get("resumed"), "resumed wait")
                self.assertEqual(reopened.job["state"], "waiting")
                self.assertIsNone(reopened.resume_deferred())
                self.closed.side_effect = None  # WoW closes.
                reopened.join_workers()
                self.assertIsNone(reopened.resume_deferred())
        launch.assert_not_called()
        self.assertEqual(download.call_count, 2)  # The saved plans were reused, not downloaded again.
        self.assertEqual(calls, [alpha, bravo])
        status = reopened.job_status()
        self.assertEqual((status["id"], status["state"]), (job["id"], "complete"))
        self.assertEqual(status["deferred"]["state"], "finished")
        self.assertEqual(len({item["receipt"] for item in status["items"]}), 2)
        self.assertEqual(status["continuation"]["launch"]["state"], "not_attempted")
        self.assertFalse(status["continuation"]["launch"]["requested"])
        self.assertNotEqual(self.addon_files(), before)

        again = Desktop(self.desktop.home)
        again.library = self.library
        self.assertIsNone(again.resume_deferred())
        self.assertEqual(again.job["state"], "complete")

    def test_reload_of_a_mixed_batch_still_reports_failed_after_its_staged_keys_commit(self):
        itemrack, _ = self.candidate("ItemRack")
        options, _ = self.candidate("ItemRackOptions", requires="ItemRack")
        charlie, _ = self.candidate("Charlie")
        self.closed.side_effect = wow_open
        with patch("portable_steward.publishers.download", side_effect=self.broken(itemrack)) as download, \
             patch("desktop_bridge.launch") as launch:
            job = self.start([options, itemrack, charlie], play=True, brief=True, defer_until_closed=True)
            self.wait_for_state(self.desktop, "waiting")
            self.desktop.stop_waiting()
            self.desktop.join_workers()
            prepared = download.call_count

            reopened = Desktop(self.desktop.home)
            reopened.library = self.library
            reopened.game_poll_seconds = 0.01
            self.assertEqual(reopened.job["state"], "waiting")
            self.assertEqual(reopened.job["deferred"]["keys"], [charlie])
            calls, spy = self.changes()
            with spy:
                self.assertEqual(reopened.resume_deferred()["id"], job["id"])
                self.until(lambda: reopened.job.get("deferred", {}).get("resumed"), "resumed wait")
                self.closed.side_effect = None  # WoW closes.
                reopened.join_workers()
                self.assertIsNone(reopened.resume_deferred())
        launch.assert_not_called()
        self.assertEqual(download.call_count, prepared)  # Nothing prepared again.
        self.assertEqual(calls, [charlie])  # Committed once; the unfinished siblings were never applied.
        self.assertIsNone(reopened.brief)

        status = reopened.job_status()
        self.assertEqual((status["id"], status["state"]), (job["id"], "failed"))
        self.assertEqual(status["deferred"]["state"], "finished")
        self.assertTrue(status["result"]["failed"])
        self.assertFalse(status["result"]["manual_required"])
        self.assertNotIn("launch", status["result"])
        self.assertTrue(status["result"]["message"].startswith("Updated 1 of 3 addons. "))
        self.assertIn("2 selected releases still need attention.", status["result"]["message"])
        self.assertNotIn("Your settings were kept", status["result"]["message"])
        self.assertEqual(status["continuation"]["launch"]["state"], "not_attempted")

        items = {item["id"]: item for item in status["items"]}
        self.assertEqual(items[charlie]["state"], "installed")
        self.assertIsNotNone(desktop_updates.load_receipt(self.desktop, items[charlie]["receipt"]))
        self.assertEqual((items[itemrack]["state"], items[options]["state"]), ("blocked", "blocked"))
        self.assertEqual(items[options]["issue"]["kind"], "dependency")
        for key in (itemrack, options):
            self.assertNotIn("receipt", items[key])
            self.assertEqual(self.library.read()["packages"][key]["version"], "1.0")
        self.assertEqual(sorted(status["retry"]["retryable"]), sorted([options, itemrack]))
        self.assertEqual(sorted(desktop_updates.retry_selection(reopened, reopened.job)["keys"]),
                         sorted([options, itemrack]))

    def test_cancel_after_reload_without_a_waiting_thread(self):
        alpha, _ = self.candidate("Alpha")
        before = self.addon_files()
        self.closed.side_effect = wow_open
        with patch("portable_steward.publishers.download", side_effect=self.download):
            job = self.start([alpha], defer_until_closed=True)
            self.wait_for_state(self.desktop, "waiting")
            self.desktop.stop_waiting()
            self.desktop.join_workers()
        reopened = Desktop(self.desktop.home)
        reopened.library = self.library
        status = reopened.request("cancel_update", {"job_id": job["id"]})
        self.assertEqual((status["state"], status["deferred"]["state"]), ("failed", "cancelled"))
        self.assertEqual(status["items"][0]["state"], "untouched")
        self.assertEqual(status["retry"]["retryable"], [alpha])
        self.assertEqual(self.addon_files(), before)
        self.assertIsNone(reopened.resume_deferred())

    def test_cancel_still_works_when_the_installation_is_unavailable(self):
        alpha, _ = self.candidate("Alpha")
        self.closed.side_effect = wow_open
        with patch("portable_steward.publishers.download", side_effect=self.download):
            job = self.start([alpha], defer_until_closed=True)
            self.wait_for_state(self.desktop, "waiting")
            self.desktop.stop_waiting()
            self.desktop.join_workers()
        reopened = Desktop(self.desktop.home)
        reopened.library, reopened.installation_state = self.library, "unavailable"
        self.assertIsNone(reopened.resume_deferred())
        with self.assertRaisesRegex(StewardError, "installation unavailable"):
            reopened.request("start_job", {"action": "check"})
        status = reopened.request("cancel_update", {"job_id": job["id"]})
        self.assertEqual((status["state"], status["deferred"]["state"]), ("failed", "cancelled"))
        self.assertEqual(status["retry"]["blocked_by"], "installation_unavailable")

    def test_engine_death_mid_commit_still_reads_as_an_interruption(self):
        alpha, _ = self.candidate("Alpha")
        self.desktop.job = {"id": "deferred", "action": "update", "state": "running", "phase": "committing",
                            "deferred": {"state": "committing", "keys": [alpha]},
                            "items": [{"id": alpha, "name": "Alpha", "state": "prepared", "plan_id": "p"}]}
        write_json(self.desktop.job_path, self.desktop.job)
        reopened = Desktop(self.desktop.home)
        self.assertEqual(reopened.job["state"], "interrupted")
        self.assertEqual(reopened.job["items"][0]["state"], "untouched")
        reopened.library = self.library
        self.assertIsNone(reopened.resume_deferred())

    def test_synchronous_update_request_refuses_to_wait(self):
        alpha, _ = self.candidate("Alpha")
        _, _, fingerprint = desktop_updates.selection(self.desktop)
        with self.assertRaisesRegex(StewardError, "background update"):
            self.desktop.request("update", {"keys": [alpha], "fingerprint": fingerprint, "defer_until_closed": True})


if __name__ == "__main__":
    unittest.main()
