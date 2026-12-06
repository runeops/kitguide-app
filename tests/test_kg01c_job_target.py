"""KG-01c review 1: a desktop update job saved before the upgrade still names its installation.

Before KG-01c Game.find kept the spelling the game was selected with, so a job recorded the hash of that
spelling (an 8.3 root such as C:\\PROGRA~2\\WORLDO~1\\_forever_). Game.find now returns the canonical root and
keeps the selected spelling in Game.selected. The job stays bound to its installation: the target check accepts
the hashes of this session's own spellings, and still refuses any other installation. A stand-in spelling (a
nonexistent path, as Game.selected) runs everywhere; the 8.3 mechanics are covered in test_kg01c_installation_identity.
"""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from addon_files import StewardError, read_json, write_json
from addon_workflow import identity
from desktop_bridge import Desktop
from portable_steward import desktop_updates
from portable_steward.library import Game, Library, installation_identity, library_key
from test_hotfix_defer_until_closed import DeferFixture, wow_open


class JobTargetTests(DeferFixture):
    def setUp(self):
        super().setUp()
        game = self.library.game
        # What Game.find now returns after a pre-upgrade 8.3 selection: the long root, the old spelling kept aside.
        self.alias = str(game.root.parent / "WORLDO~1" / "_forever_")
        self.upgraded = Library(self.desktop.home, Game(game.root, game.version, self.alias))
        # KG-01e: with no collection under the selected spelling's key, the upgraded session opens the canonical
        # key's collection, the one the fixture built under the root and the job was saved against.
        self.assertFalse((self.library.file.parent / f"{library_key(self.alias)}.json").exists())
        self.assertEqual(self.upgraded.file, self.library.file)

    def start(self, keys, **payload):
        _, _, fingerprint = desktop_updates.selection(self.desktop)
        return self.desktop.request("start_job", {"action": "update", "payload": {
            "keys": keys, "fingerprint": fingerprint, **payload}})

    def test_target_hashes(self):
        root = self.upgraded.game.root
        self.assertEqual(desktop_updates.job_target(self.upgraded), identity(str(installation_identity(root))))
        for spelling in (str(installation_identity(root)), str(root), self.alias):
            with self.subTest(spelling=spelling):
                self.assertTrue(desktop_updates.is_job_target(self.upgraded, identity(spelling)))
        # Only this session's own spellings: the old alias is unknown to a game found without it.
        self.assertFalse(desktop_updates.is_job_target(self.library, identity(self.alias)))
        for other in (identity(str(self.root / "other" / "_forever_")), identity(self.alias.upper() + "X"),
                      None, 7, ""):
            with self.subTest(other=other):
                self.assertFalse(desktop_updates.is_job_target(self.upgraded, other))

    def test_waiting_job_saved_under_the_selected_spelling_resumes_after_upgrade(self):
        alpha, _ = self.candidate("Alpha")
        self.closed.side_effect = wow_open
        with patch("portable_steward.publishers.download", side_effect=self.download) as download, \
             patch("desktop_bridge.launch") as launch:
            job = self.start([alpha], defer_until_closed=True)
            self.until(lambda: (self.desktop.job or {}).get("state") == "waiting", "waiting")
            self.desktop.stop_waiting()
            self.desktop.join_workers()
            self.assertEqual(read_json(self.desktop.job_path)["target"], desktop_updates.job_target(self.library))
            # Rewritten as an Addonwell before KG-01c saved it: the hash of the 8.3 spelling it was found under.
            saved = read_json(self.desktop.job_path)
            write_json(self.desktop.job_path, saved | {"target": identity(self.alias)})

            # A game found without that spelling cannot prove it is the same installation: the job waits.
            stranger = Desktop(self.desktop.home)
            stranger.library = self.library
            self.assertIsNone(stranger.resume_deferred())
            self.assertEqual(stranger.job["state"], "waiting")

            reopened = Desktop(self.desktop.home)
            reopened.library = self.upgraded
            reopened.game_poll_seconds = 0.01
            self.closed.side_effect = None  # WoW is closed.
            self.assertEqual(reopened.resume_deferred()["id"], job["id"])
            reopened.join_workers()
        launch.assert_not_called()
        self.assertEqual(download.call_count, 1)  # The saved plan was reused.
        status = reopened.job_status()
        self.assertEqual((status["id"], status["state"]), (job["id"], "complete"))
        self.assertEqual(self.upgraded.read()["packages"][alpha]["version"], "2.0")
        receipt = status["items"][0]["receipt"]
        self.assertIsNotNone(desktop_updates.load_receipt(reopened, receipt))
        # The receipt still has to be this build of this installation.
        path = self.upgraded.home / "recovery" / receipt / "receipt.json"
        write_json(path, read_json(path) | {"build": "1.60.1.1"})
        self.assertIsNone(desktop_updates.load_receipt(reopened, receipt))
        write_json(path, read_json(path) | {"build": self.upgraded.game.version, "game": str(self.root / "other")})
        self.assertIsNone(desktop_updates.load_receipt(reopened, receipt))

    def test_retry_of_a_job_saved_under_the_selected_spelling(self):
        alpha, _ = self.candidate("Alpha")
        with patch("portable_steward.publishers.download", side_effect=StewardError("Publisher unavailable")):
            failed = self.start([alpha])
            self.desktop.join_workers()
        self.assertEqual(self.desktop.job_status()["state"], "failed")
        write_json(self.desktop.job_path, read_json(self.desktop.job_path) | {"target": identity(self.alias)})
        stranger = Desktop(self.desktop.home)
        stranger.library = self.library
        self.assertEqual(desktop_updates.retry_eligibility(stranger, stranger.job)["blocked_by"],
                         "different_installation")
        reopened = Desktop(self.desktop.home)
        reopened.library = self.upgraded
        self.assertIsNone(desktop_updates.retry_eligibility(reopened, reopened.job)["blocked_by"])
        self.assertEqual(desktop_updates.retry_selection(reopened, reopened.job)["keys"], [alpha])
        self.assertEqual(reopened.job["id"], failed["id"])


if __name__ == "__main__":
    unittest.main()
