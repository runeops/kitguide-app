"""AW-04 Slice 1: Battle.net launch checks and the install / Play / brief continuation view.

Everything here is mocked: no registry, PowerShell, Battle.net or WoW process is touched,
and the 90 second Battle.net wait runs on a fake clock.
"""
from contextlib import ExitStack
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from addon_files import StewardError
from portable_steward import desktop_updates, platform
from portable_steward.library import Game


class FakeKey:
    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


def fake_winreg(command=None, missing=False):
    module = types.ModuleType("winreg")
    module.HKEY_CLASSES_ROOT = "HKCR"
    opened = []

    def open_key(hive, path):
        opened.append((hive, path))
        if missing:
            raise FileNotFoundError(2, "The system cannot find the file specified")
        return FakeKey()

    module.OpenKey = open_key
    module.QueryValueEx = lambda key, name: (command, 1)
    module.opened = opened
    return module


class FakeClock:
    """A monotonic clock that only moves when the launcher sleeps."""

    def __init__(self):
        self.now = 1000.0
        self.sleeps = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class LauncherIdentityTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.exe = self.root / "Battle.net" / "Battle.net.exe"
        self.exe.parent.mkdir()
        self.exe.write_bytes(b"MZ")

    def launcher(self, winreg, product="Battle.net\r\n"):
        query = MagicMock(return_value=product)
        with patch.dict(sys.modules, {"winreg": winreg}), patch.object(platform, "windows_query", query):
            return platform.launcher(), query

    def test_registered_battle_net_with_product_name_is_accepted(self):
        winreg = fake_winreg(f'"{self.exe}" --from-registry "%1"')
        path, query = self.launcher(winreg)
        self.assertEqual(path, self.exe)
        self.assertEqual(winreg.opened, [("HKCR", r"battlenet\shell\open\command")])
        script, = query.call_args.args
        self.assertIn("VersionInfo.ProductName", script)
        self.assertEqual(query.call_args.kwargs, {"ADDONWELL_LAUNCHER": str(self.exe)})

    def test_missing_registration_asks_to_install_battle_net(self):
        for winreg in (fake_winreg(missing=True), fake_winreg(None), fake_winreg("")):
            with self.subTest(winreg=winreg), self.assertRaisesRegex(StewardError, "^Install or repair Battle.net"):
                self.launcher(winreg)

    def test_unquoted_registered_command_is_refused(self):
        with self.assertRaisesRegex(StewardError, "^Install or repair Battle.net"):
            self.launcher(fake_winreg(f"{self.exe} --from-registry %1"))

    def test_registered_executable_must_be_battle_net_exe_and_exist(self):
        other = self.root / "Battle.net" / "Launcher.exe"
        other.write_bytes(b"MZ")
        for command in (f'"{other}" "%1"', f'"{self.root / "Missing" / "Battle.net.exe"}" "%1"'):
            with self.subTest(command=command), patch.object(platform, "windows_query") as query:
                with patch.dict(sys.modules, {"winreg": fake_winreg(command)}):
                    with self.assertRaisesRegex(StewardError, "registered launcher is unavailable"):
                        platform.launcher()
                query.assert_not_called()

    def test_windows_product_name_must_be_battle_net(self):
        for product in ("", "Battle.net Helper", "Blizzard Agent"):
            with self.subTest(product=product), self.assertRaisesRegex(StewardError, "did not identify"):
                self.launcher(fake_winreg(f'"{self.exe}" "%1"'), product)


class RunningGameTests(unittest.TestCase):
    def test_running_game_matches_the_selected_wow_exe_path(self):
        # KG-01c: PowerShell lists Wow.exe processes; the path compare (every spelling of both sides) is in Python.
        game = Game(Path("/games/_forever_"), "1.60.1.70938")
        selected = {"ProcessId": 7, "ExecutablePath": str(game.root / "Wow.exe")}
        rows = [selected, {"ProcessId": 8, "ExecutablePath": "/games/other/_forever_/Wow.exe"},
                {"ProcessId": 9, "ExecutablePath": None}]
        with patch.object(platform, "windows_query", return_value=json.dumps(rows)) as query:
            self.assertEqual(platform.running_game(game), [selected])
        script, = query.call_args.args
        self.assertIn("Win32_Process", script)
        self.assertIn("$_.Name -eq 'Wow.exe'", script)
        self.assertEqual(query.call_args.kwargs, {})
        with patch.object(platform, "windows_query", return_value=json.dumps(selected)):
            self.assertEqual(platform.running_game(game), [selected])
        for raw in ("", "[]"):
            with patch.object(platform, "windows_query", return_value=raw):
                self.assertEqual(platform.running_game(game), [])


class LaunchTests(unittest.TestCase):
    def setUp(self):
        self.game = Game(Path("/games/_forever_"), "1.60.1.70938")
        self.exe = Path("/apps/Battle.net/Battle.net.exe")
        self.clock = FakeClock()
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(Game, "find", return_value=self.game))
        self.stack.enter_context(patch.object(platform, "time", types.SimpleNamespace(
            monotonic=self.clock.monotonic, sleep=self.clock.sleep)))
        self.popen = self.stack.enter_context(patch.object(platform.subprocess, "Popen"))
        self.find_launcher = self.stack.enter_context(patch.object(platform, "launcher", return_value=self.exe))
        self.play = self.stack.enter_context(patch.object(platform, "launcher_play", return_value="play_invoked"))
        self.progress = []

    def running(self, rows_after=None):
        def query(game):
            self.assertIs(game, self.game)
            return [{"ProcessId": 9}] if rows_after is not None and self.clock.now - 1000 >= rows_after else []
        return self.stack.enter_context(patch.object(platform, "running_game", side_effect=query))

    def launch(self):
        return platform.launch(self.game, lambda *args, **details: self.progress.append(details))

    def test_already_open_game_is_reported_without_contacting_battle_net(self):
        self.stack.enter_context(patch.object(platform, "running_game", return_value=[{"ProcessId": 3}]))
        result = self.launch()
        self.assertEqual(result, {"message": "WoW Forever is already running.", "already_running": True, "observed": True})
        self.find_launcher.assert_not_called(); self.popen.assert_not_called(); self.play.assert_not_called()

    def test_cold_battle_net_times_out_after_90_seconds_and_needs_attention(self):
        self.running()
        result = self.launch()
        self.assertEqual(result["message"], "Your addons are ready. Battle.net needs attention—check sign-in or its Play button.")
        self.assertEqual((result["requested"], result["observed"], result["needs_attention"], result["play_invoked"]),
                         (True, False, True, True))
        # The Play fallback runs once, only after 15 seconds of waiting, and the wait ends at 90 seconds.
        self.play.assert_called_once_with(self.exe, self.game)
        self.assertEqual(self.clock.now - 1000, 90)
        self.assertEqual(self.progress[-1]["elapsed_seconds"], 88)
        self.assertEqual(set(self.clock.sleeps), {2})
        command, = self.popen.call_args.args
        self.assertTrue(command.endswith(' --exec="launch WoWF"'))
        self.assertEqual(self.popen.call_args.kwargs["cwd"], self.exe.parent)

    def test_play_fallback_waits_15_seconds_before_pressing_play(self):
        calls = []
        self.play.side_effect = lambda *_: calls.append(self.clock.now - 1000) or "play_invoked"
        self.running()
        self.launch()
        self.assertEqual(len(calls), 1)
        self.assertGreaterEqual(calls[0], 15)
        self.assertLess(calls[0], 17)

    def test_unconfirmed_play_fallback_is_retried_and_reported_as_not_invoked(self):
        calls = []
        # 'not_ready' means the Battle.net window had no single Play button yet.
        self.play.side_effect = lambda *_: calls.append(self.clock.now - 1000) or "not_ready"
        self.running()
        result = self.launch()
        self.assertTrue(result["needs_attention"])
        self.assertFalse(result["observed"])
        self.assertFalse(result["play_invoked"])
        self.assertGreater(len(calls), 1)
        self.assertGreaterEqual(min(calls), 15)
        self.assertLess(max(calls), 90)

    def test_cold_start_observed_after_play_fallback(self):
        self.running(rows_after=20)
        result = self.launch()
        self.assertEqual((result["observed"], result["play_invoked"], result.get("needs_attention")), (True, True, None))
        self.assertEqual(result["processes"], [{"ProcessId": 9}])

    def test_missing_launcher_raises_before_starting_anything(self):
        self.running()
        self.find_launcher.side_effect = StewardError("Install or repair Battle.net to use Update All & Play.")
        with self.assertRaisesRegex(StewardError, "Install or repair Battle.net"):
            self.launch()
        self.popen.assert_not_called(); self.play.assert_not_called()

    def test_changed_installation_is_refused_before_any_process_check(self):
        Game.find.return_value = Game(Path("/games/other"), "1.60.1.70938")
        with patch.object(platform, "running_game") as running:
            with self.assertRaisesRegex(StewardError, "WoW changed"):
                self.launch()
        running.assert_not_called(); self.popen.assert_not_called()


def job(**fields):
    return {"id": "j", "action": "update", "state": "complete", **fields}


INSTALLED = {"id": "a", "name": "A", "from_version": "1", "to_version": "2", "state": "installed", "receipt": "r"}
BLOCKED = {"id": "b", "name": "B", "from_version": "1", "to_version": "2", "state": "blocked",
           "issue": {"kind": "unknown", "action": "review_details", "message": "Publisher unavailable"}}


class ContinuationViewTests(unittest.TestCase):
    def view(self, value):
        return desktop_updates.continuation_view(value)

    def test_launch_attention_after_install_keeps_install_complete(self):
        launch = {"message": "Battle.net needs attention.", "needs_attention": True, "observed": False,
                  "play_invoked": True, "state": "needs_attention"}
        view = self.view(job(items=[INSTALLED], play_requested=True, launch_requested=True, launch=launch,
                             install_message="Updated 1 addon. Your settings were kept.",
                             message="Updated; game launch needs attention.",
                             result={"message": "Updated; game launch needs attention.", "launch": launch,
                                     "install_message": "Updated 1 addon. Your settings were kept.", "installed": 1}))
        self.assertEqual(view["install"], {"state": "complete", "message": "Updated 1 addon. Your settings were kept.",
                                           "installed": 1, "total": 1})
        self.assertEqual(view["launch"], {"state": "needs_attention", "requested": True, "message": "Battle.net needs attention.",
                                          "observed": False, "play_invoked": True})
        self.assertEqual(view["brief"], {"state": "none", "requested": False})

    def test_failed_update_reports_launch_not_attempted(self):
        message = "B (2): Publisher unavailable No addons from this batch were installed."
        view = self.view(job(state="failed", items=[BLOCKED], play_requested=True, brief_requested=True, message=message,
                             result={"message": message, "install_message": message, "failed": True}))
        self.assertEqual(view["install"]["state"], "failed")
        self.assertEqual(view["install"]["message"], message)
        self.assertEqual(view["launch"]["state"], "not_attempted")
        self.assertEqual(view["launch"]["message"], "WoW was not started because the update did not finish.")
        self.assertNotIn("observed", view["launch"])
        self.assertEqual(view["brief"], {"state": "none", "requested": True})

    def test_refused_update_without_items_still_has_a_continuation(self):
        refused = job(state="failed", play_requested=True, message="Your collection or publisher results changed.",
                      result={"message": "Your collection or publisher results changed.", "failed": True})
        view = desktop_updates.results_view(None, refused)["continuation"]
        self.assertEqual(view["install"]["state"], "failed")
        self.assertEqual(view["launch"]["state"], "not_attempted")
        self.assertNotIn("outcome", refused)

    def test_play_only_update_has_no_install_and_a_launch_result(self):
        launch = {"message": "WoW Forever is running. Enjoy your adventure.", "observed": True, "state": "complete"}
        value = desktop_updates.results_view(None, job(
            items=[], play_requested=True, launch=launch, install_message="No addon updates were selected.",
            result={"message": launch["message"], "launch": launch, "install_message": "No addon updates were selected."}))
        self.assertEqual(value["continuation"]["install"]["state"], "none")
        self.assertEqual(value["continuation"]["launch"]["state"], "complete")
        self.assertEqual(value["outcome"]["total"], 0)

    def test_running_update_waits_for_install_before_play(self):
        view = self.view(job(state="running", items=[dict(INSTALLED, state="preparing")], play_requested=True,
                             message="Preparing A"))
        self.assertEqual(view["install"]["state"], "running")
        self.assertEqual(view["launch"], {"state": "not_attempted", "requested": True,
                                          "message": "Play starts after the selected updates finish."})
        requested = self.view(job(state="running", items=[INSTALLED], play_requested=True, launch_requested=True,
                                  launch={"state": "requested"}, install_message="Updated 1 addon."))
        self.assertEqual(requested["install"]["state"], "complete")
        self.assertEqual(requested["launch"]["state"], "requested")

    def test_running_job_with_every_item_installed_reports_install_complete(self):
        # The last "installed" report lands before install_message is stored at launch_requested.
        view = self.view(job(state="running", phase="installed", items=[INSTALLED], play_requested=True,
                             message="Installed A"))
        self.assertEqual(view["install"], {"state": "complete", "message": "Installed 1 selected release.",
                                           "installed": 1, "total": 1})
        self.assertEqual(view["launch"]["state"], "not_attempted")
        mid = self.view(job(state="running", items=[INSTALLED, dict(INSTALLED, id="b", state="preparing")],
                            message="Preparing B"))
        self.assertEqual(mid["install"], {"state": "running", "message": "Preparing B", "installed": 1, "total": 2})
        play_only = self.view(job(state="running", items=[], play_requested=True, message="Starting"))
        self.assertEqual(play_only["install"]["state"], "running")

    def test_stopped_while_waiting_for_battle_net_needs_attention_not_a_new_launch(self):
        view = self.view(job(state="interrupted", items=[INSTALLED], play_requested=True, launch_requested=True,
                             phase="launch_requested", launch={"state": "requested"},
                             install_message="Updated 1 addon. Your settings were kept.",
                             message="The previous action stopped. Review its result or recover before retrying."))
        self.assertEqual(view["install"]["state"], "complete")
        self.assertEqual(view["install"]["message"], "Updated 1 addon. Your settings were kept.")
        self.assertEqual(view["launch"]["state"], "needs_attention")
        self.assertFalse(view["launch"]["observed"])

    def test_brief_failure_changes_only_the_brief(self):
        launch = {"message": "WoW Forever is running. Enjoy your adventure.", "observed": True, "state": "complete"}
        base = job(items=[INSTALLED], play_requested=True, brief_requested=True, launch=launch,
                   install_message="Updated 1 addon. Your settings were kept.",
                   result={"message": "Updated 1 addon. Your settings were kept.", "launch": launch,
                           "install_message": "Updated 1 addon. Your settings were kept."})
        before = self.view(base)
        for brief in ({"job_id": "j", "state": "failed", "message": "Codex is not installed"},
                      {"job_id": "j", "state": "interrupted", "message": "The optional brief stopped before completion."}):
            after = self.view(dict(base, brief=brief))
            self.assertEqual((after["install"], after["launch"]), (before["install"], before["launch"]))
            self.assertEqual(after["brief"], {"state": brief["state"], "requested": True, "message": brief["message"]})
        sync = self.view(dict(base, result=dict(base["result"], brief_error="The optional brief was unavailable: no Codex")))
        self.assertEqual(sync["brief"]["state"], "failed")
        self.assertEqual((sync["install"], sync["launch"]), (before["install"], before["launch"]))

    def test_unrequested_play_and_brief_are_none(self):
        view = self.view(job(items=[INSTALLED], result={"message": "Updated 1 addon.", "install_message": "Updated 1 addon."}))
        self.assertEqual(view["launch"], {"state": "none", "requested": False})
        self.assertEqual(view["brief"], {"state": "none", "requested": False})
        self.assertIsNone(self.view({"action": "check", "state": "complete"}))


if __name__ == "__main__":
    unittest.main()
