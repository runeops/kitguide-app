"""AW-07: exceptional update states name a cause, keep the evidence and the release, and give one next action."""
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from addon_files import StewardError, digest, write_json
from addon_workflow import identity
from portable_steward import desktop_updates, issues, publishers
from test_desktop_updates import UpdateFixture

NAMED = ("publisher_interaction", "incompatible_artifact", "ambiguous_identity", "changed_local_files",
         "required_dependency", "interrupted_transaction", "explicit_user_hold")


class TaxonomyTests(unittest.TestCase):
    def test_the_seven_named_categories_each_have_a_specific_action(self):
        self.assertEqual(tuple(issues.NAMED_CATEGORIES), NAMED)
        actions = {issues.ISSUE_ACTIONS[kind] for kind in issues.NAMED_CATEGORIES.values()}
        self.assertEqual(len(actions), 7)
        self.assertNotIn(issues.ISSUE_ACTIONS["unknown"], actions)
        # Every kind has an action and a place in the resolution order.
        self.assertEqual(set(issues.ISSUE_ACTIONS), set(issues.PRECEDENCE))

    def test_storage_unavailable_is_its_own_cause_with_its_evidence(self):
        issue = issues.issue_for(StewardError("Could not check available space for publisher ZIP download.",
                                              issue_kind="storage_unavailable"))
        self.assertEqual((issue["kind"], issue["action"]), ("storage_unavailable", "check_storage"))
        self.assertEqual(issue["message"], "Could not check available space for publisher ZIP download.")

    def test_a_technical_error_never_becomes_an_explicit_user_hold(self):
        for issue in (issues.issue_for(StewardError("Disk full", issue_kind="user_hold")),
                      issues.issue_for("Withheld by a sibling", kind="user_hold")):
            self.assertEqual(issue["kind"], "unknown")
            self.assertNotEqual(issue["action"], "review_hold")
        self.assertEqual(issues.issue_for(StewardError("Disk full", issue_kind="user_hold"))["message"], "Disk full")

    def test_ordered_keeps_every_kind_once_first_prerequisite_first(self):
        causes = [{"kind": "dependency", "action": "review_dependencies", "message": "needs ItemRack"},
                  {"kind": "stale_selection", "action": "refresh_updates", "message": "changed"},
                  {"kind": "dependency", "action": "review_dependencies", "message": "duplicate"},
                  {"kind": "recovery_required", "action": "recover", "message": "pending"}]
        self.assertEqual([(cause["kind"], cause["message"]) for cause in issues.ordered(causes)],
                         [("recovery_required", "pending"), ("stale_selection", "changed"),
                          ("dependency", "needs ItemRack")])


class CategoryFixture(UpdateFixture):
    def replace_candidate(self, key, archive):
        cache = self.desktop.cache()
        asset = cache["items"][key]["candidate"]
        asset.update(name=archive.name, size=archive.stat().st_size, sha256=digest(archive))
        write_json(self.desktop.cache_file(), cache)
        self.archives[asset["id"]] = archive

    def zip_with(self, name, files):
        # A replacement ZIP of the installed addon's own release family (AW-10 family identity).
        archive = self.root / f"custom-{len(list(self.root.glob('custom-*')))}" / f"{name}-Forever-2.0.zip"
        archive.parent.mkdir()
        with ZipFile(archive, "w") as output:
            for path, text in files.items():
                output.writestr(path, text)
        return archive

    def wrong_bytes(self, *keys):
        broken = {self.desktop.cache()["items"][key]["candidate"]["id"] for key in keys}

        def download(asset, destination, progress):
            if asset["id"] in broken:
                destination.write_bytes(b"not the publisher ZIP")
                return
            return self.download(asset, destination, progress)
        return download

    def items(self, result):
        return {item["id"]: item for item in result["items"]}

    def assert_cause(self, item, kind, action, evidence):
        self.assertEqual(item["issue"]["kind"], kind)
        self.assertEqual(item["issue"]["action"], action)
        self.assertEqual(item["next_action"], action)
        self.assertIn(evidence, item["issue"]["message"])
        self.assertIn(evidence, item["message"])
        # The affected release stays on the record next to its cause.
        self.assertEqual((item["from_version"], item["to_version"]), ("1.0", "2.0"))
        self.assertTrue(item["release_url"])


class CategoryFixtureTests(CategoryFixture):
    """Each fixture produces a concrete action, keeps the original evidence and names the release."""

    def test_publisher_interaction(self):
        alpha, _ = self.candidate("Alpha")
        with patch("portable_steward.publishers.download", side_effect=OSError("HTTP Error 403: Forbidden")):
            result = self.update([alpha])
        item = self.items(result)[alpha]
        self.assertEqual(item["state"], "manual_required")
        self.assert_cause(item, "publisher_interaction", "open_publisher", "HTTP Error 403: Forbidden")

    def test_incompatible_artifact_is_a_file_check_and_never_retried_as_is(self):
        alpha, _ = self.candidate("Alpha")
        bravo, _ = self.candidate("Bravo")
        self.replace_candidate(alpha, self.zip_with("Alpha", {"Alpha/Alpha.toc": "## Interface: 110000\n## Version: 2.0\n"}))
        with patch("portable_steward.publishers.download", side_effect=self.download):
            result = self.update([alpha, bravo])
        items = self.items(result)
        self.assert_cause(items[alpha], "incompatible_artifact", "find_compatible_release",
                          "The ZIP has no matching Forever TOC for interface 16001.")
        # A file check only: nothing claims the addon fails in game.
        self.assertNotIn("runtime", items[alpha]["message"].casefold())
        self.assertEqual(items[bravo]["state"], "installed")
        view = self.desktop.last_update()
        self.assertEqual(view["retry"]["resolve_first"], [alpha])
        self.assertEqual(view["retry"]["retryable"], [])
        self.assertEqual(view["retry"]["blocked_by"], "resolve_first")
        self.assertEqual(self.library.read()["packages"][alpha]["version"], "1.0")

    def test_ambiguous_identity_from_a_check_needs_an_explicit_choice(self):
        package = {"source": "https://github.com/example/Alpha", "version": "1.0", "folders": {"Alpha": "x"}}
        rows = [{"id": 1, "name": "Alpha-2.0.zip", "version": "2.0", "url": "https://example.invalid/1"},
                {"id": 2, "name": "Alpha-2.0-classic.zip", "version": "2.0", "url": "https://example.invalid/2"}]
        with patch("portable_steward.publishers.releases", return_value=rows):
            result = publishers.check_updates({"alpha": package})["alpha"]
        self.assertEqual((result["state"], result["candidate"], result["issue_kind"]),
                         ("Choose manually", None, "ambiguous_identity"))

        alpha, _ = self.candidate("Alpha")
        cache = self.desktop.cache()
        cache["items"][alpha] = {**{k: v for k, v in result.items()},
                                 "installed": identity(self.library.read()["packages"][alpha])}
        write_json(self.desktop.cache_file(), cache)
        row = next(row for row in self.desktop.snapshot()["packages"] if row["id"] == alpha)
        self.assertEqual((row["status"], row["candidate"]), ("Choose manually", None))
        self.assertEqual(row["issue"], {"kind": "ambiguous_identity", "action": "choose_release",
                                        "message": "This release has several ZIPs. Choose the Forever package once."})

    def test_a_cache_without_a_recorded_cause_stays_a_publisher_step(self):
        alpha, _ = self.candidate("Alpha")
        cache = self.desktop.cache()
        cache["items"][alpha] = {"state": "Choose manually", "candidate": None, "reason": "Open the publisher.",
                                 "installed": identity(self.library.read()["packages"][alpha])}
        write_json(self.desktop.cache_file(), cache)
        row = next(row for row in self.desktop.snapshot()["packages"] if row["id"] == alpha)
        self.assertEqual(row["issue"]["kind"], "publisher_interaction")

    def test_changed_local_files_are_left_unchanged_and_distinct_from_a_folder_collision(self):
        alpha, _ = self.candidate("Alpha")
        bravo, _ = self.candidate("Bravo")
        edited = self.library.game.addons / "Alpha" / "Edited.lua"
        edited.write_text("-- my local change")
        # Bravo's new release adds a folder that something outside Steward already installed.
        (self.library.game.addons / "BravoExtras").mkdir()
        self.replace_candidate(bravo, self.zip_with("Bravo", {
            "Bravo/Bravo.toc": "## Interface: 16001\n## Version: 2.0\n",
            "BravoExtras/BravoExtras.toc": "## Interface: 16001\n## Version: 2.0\n"}))
        with patch("portable_steward.publishers.download", side_effect=self.download):
            result = self.update([alpha, bravo])
        items = self.items(result)
        self.assert_cause(items[alpha], "changed_files", "review_changed_files",
                          "An owned addon folder was changed or removed outside Steward.")
        self.assert_cause(items[bravo], "ownership", "review_ownership",
                          "A folder with this name is already installed outside Steward.")
        self.assertEqual(edited.read_text(), "-- my local change")
        self.assertNotIn("held", items[alpha]["message"])
        view = self.desktop.last_update()
        self.assertEqual(sorted(view["retry"]["resolve_first"]), sorted([alpha, bravo]))
        self.assertEqual(view["retry"]["retryable"], [])

    def test_an_owned_folder_that_became_a_link_is_changed_files_and_left_unchanged(self):
        alpha, _ = self.candidate("Alpha")
        owned = self.library.game.addons / "Alpha"
        outside = self.root / "outside" / "Alpha"
        outside.parent.mkdir(parents=True)
        shutil.move(str(owned), str(outside))
        try:
            os.symlink(outside, owned, target_is_directory=True)
        except (OSError, NotImplementedError) as error:
            shutil.move(str(outside), str(owned))
            self.skipTest(f"links unavailable: {error}")
        before = {path.relative_to(outside).as_posix(): path.read_bytes() for path in outside.rglob("*") if path.is_file()}
        with patch("portable_steward.publishers.download", side_effect=self.download):
            result = self.update([alpha])
        item = self.items(result)[alpha]
        self.assert_cause(item, "changed_files", "review_changed_files",
                          "An owned folder became a link. Its files were left unchanged.")
        self.assertNotIn("reparse point", item["message"])
        # Steward neither replaced the link nor wrote through it.
        self.assertTrue(owned.is_symlink())
        self.assertEqual(owned.resolve(), outside.resolve())
        self.assertEqual({path.relative_to(outside).as_posix(): path.read_bytes()
                          for path in outside.rglob("*") if path.is_file()}, before)
        self.assertEqual(self.library.read()["packages"][alpha]["version"], "1.0")

    def test_required_dependency_names_its_provider(self):
        itemrack, _ = self.candidate("ItemRack")
        options, _ = self.candidate("ItemRackOptions", requires="ItemRack")
        with patch("portable_steward.publishers.download", side_effect=self.wrong_bytes(itemrack)):
            result = self.update([options, itemrack])
        item = self.items(result)[options]
        self.assert_cause(item, "dependency", "review_dependencies", "requires ItemRack")
        self.assertEqual(item["issue"]["requires"], [itemrack])

    def test_dependent_is_not_retried_while_its_provider_must_be_resolved_first(self):
        itemrack, _ = self.candidate("ItemRack")
        options, _ = self.candidate("ItemRackOptions", requires="ItemRack")
        charlie, _ = self.candidate("Charlie")
        self.replace_candidate(itemrack, self.zip_with("ItemRack", {"ItemRack/ItemRack.toc": "## Interface: 110000\n"}))
        with patch("portable_steward.publishers.download", side_effect=self.wrong_bytes(charlie)):
            result = self.update([options, itemrack, charlie])
        items = self.items(result)
        self.assertEqual(items[itemrack]["issue"]["kind"], "incompatible_artifact")
        self.assertEqual((items[options]["issue"]["kind"], items[options]["issue"]["requires"]), ("dependency", [itemrack]))
        self.assertEqual(items[charlie]["issue"]["kind"], "invalid_archive")

        view = self.desktop.last_update()
        # The unrelated sibling still retries; the dependent waits with its provider.
        self.assertEqual(view["retry"]["retryable"], [charlie])
        self.assertEqual(view["retry"]["resolve_first"], [options, itemrack])
        self.assertIsNone(view["retry"]["blocked_by"])
        self.assertEqual(self.items(view)[options]["next_action"], "review_dependencies")
        self.assertEqual(desktop_updates.retry_selection(self.desktop, view)["keys"], [charlie])
        self.assertEqual(desktop_updates.retry_selection(self.desktop, view, [charlie])["keys"], [charlie])
        with self.assertRaisesRegex(StewardError, "requires ItemRack") as raised:
            desktop_updates.retry_selection(self.desktop, view, [options])
        # The refusal keeps the provider's own evidence.
        self.assertIn("no matching Forever TOC", str(raised.exception))
        self.assertEqual(desktop_updates.issue_for(raised.exception)["kind"], "dependency")
        with self.assertRaisesRegex(StewardError, "ItemRack"):
            desktop_updates.retry_selection(self.desktop, view, [options, charlie])
        packages = self.library.read()["packages"]
        self.assertEqual((packages[itemrack]["version"], packages[options]["version"]), ("1.0", "1.0"))

    def test_dependent_named_without_its_retryable_provider_is_refused(self):
        itemrack, _ = self.candidate("ItemRack")
        options, _ = self.candidate("ItemRackOptions", requires="ItemRack")
        with patch("portable_steward.publishers.download", side_effect=self.wrong_bytes(itemrack)):
            self.update([options, itemrack])
        view = self.desktop.last_update()
        # A ready provider retries together with its dependent.
        self.assertEqual(view["retry"]["retryable"], [options, itemrack])
        self.assertEqual(desktop_updates.retry_selection(self.desktop, view, [options, itemrack])["keys"],
                         [options, itemrack])
        self.assertEqual(desktop_updates.retry_selection(self.desktop, view, [itemrack])["keys"], [itemrack])
        with self.assertRaisesRegex(StewardError, "requires ItemRack"):
            desktop_updates.retry_selection(self.desktop, view, [options])

    def test_a_missing_required_addon_is_resolved_first_and_never_retried(self):
        options, _ = self.candidate("ItemRackOptions")
        charlie, _ = self.candidate("Charlie")
        # The new release requires an addon that is neither installed nor part of this batch.
        self.replace_candidate(options, self.zip_with("ItemRackOptions", {
            "ItemRackOptions/ItemRackOptions.toc": "## Interface: 16001\n## Version: 2.0\n## Dependencies: ItemRack\n"}))
        with patch("portable_steward.publishers.download", side_effect=self.wrong_bytes(charlie)):
            result = self.update([options, charlie])
        items = self.items(result)
        self.assert_cause(items[options], "dependency", "review_dependencies", "needs itemrack")
        self.assertNotIn("requires", items[options]["issue"])
        view = self.desktop.last_update()
        self.assertEqual(view["retry"]["resolve_first"], [options])
        self.assertEqual(view["retry"]["retryable"], [charlie])
        self.assertEqual(desktop_updates.retry_selection(self.desktop, view)["keys"], [charlie])
        with self.assertRaisesRegex(StewardError, "needs its own action") as raised:
            desktop_updates.retry_selection(self.desktop, view, [options])
        self.assertIn("needs itemrack", str(raised.exception))
        self.assertEqual(desktop_updates.issue_for(raised.exception)["kind"], "dependency")
        self.assertEqual(self.library.read()["packages"][options]["version"], "1.0")

    def test_interrupted_transaction_needs_recovery_first(self):
        alpha, _ = self.candidate("Alpha")

        def power_loss(point):
            if point == "before_commit":
                raise OSError("Power lost before commit")
        with patch("portable_steward.publishers.download", side_effect=self.download), \
             patch.object(self.library, "checkpoint", side_effect=power_loss):
            result = self.update([alpha])
        item = self.items(result)[alpha]
        self.assertEqual(item["state"], "interrupted")
        self.assert_cause(item, "recovery_required", "recover", "Power lost before commit")
        view = self.desktop.last_update()
        self.assertEqual(view["prerequisites"][0]["action"], "recover")
        self.assertEqual(view["retry"]["blocked_by"], "recovery_required")

    def test_explicit_user_hold_is_shown_honestly_and_never_retried(self):
        alpha, _ = self.candidate("Alpha")
        bravo, _ = self.candidate("Bravo")
        with patch("portable_steward.publishers.download", side_effect=self.wrong_bytes(alpha, bravo)):
            self.update([alpha, bravo])
        # No writer creates holds in this slice (AW-24 owns that). A recorded hold still reads honestly.
        hold = {"kind": "user_hold", "action": "review_hold", "message": "You kept Alpha 1.0 for now."}
        for item in self.desktop.job["items"]:
            if item["id"] == alpha:
                item["issue"] = hold
        view = self.desktop.last_update()
        items = self.items(view)
        self.assertEqual((items[alpha]["next_action"], items[alpha]["causes"]), ("review_hold", [hold]))
        self.assertEqual((view["retry"]["retryable"], view["retry"]["resolve_first"]), ([bravo], [alpha]))
        self.assertEqual(desktop_updates.retry_selection(self.desktop, view)["keys"], [bravo])
        with self.assertRaisesRegex(StewardError, "needs its own action") as raised:
            desktop_updates.retry_selection(self.desktop, view, [alpha, bravo])
        # The refusal is technical: recording it gives a typed issue that is never itself a hold.
        self.assertNotEqual(desktop_updates.issue_for(raised.exception)["kind"], "user_hold")
        # The technical blocker on Bravo was never recorded as a hold.
        self.assertEqual(items[bravo]["issue"]["kind"], "invalid_archive")


class SimultaneousCauseTests(CategoryFixture):
    """Several causes in one selection and on one release, with the first prerequisite named."""

    def test_mixed_causes_are_all_shown_ordered_and_never_retried_together(self):
        alpha, _ = self.candidate("Alpha")
        bravo, _ = self.candidate("Bravo")
        itemrack, _ = self.candidate("ItemRack")
        options, _ = self.candidate("ItemRackOptions", requires="ItemRack")
        charlie, _ = self.candidate("Charlie")
        self.replace_candidate(alpha, self.zip_with("Alpha", {"Alpha/Alpha.toc": "## Interface: 110000\n"}))
        (self.library.game.addons / "Bravo" / "Edited.lua").write_text("-- local")
        launch = MagicMock()
        with patch("portable_steward.publishers.download", side_effect=self.wrong_bytes(itemrack)):
            result = self.update([options, alpha, bravo, itemrack, charlie], play=True, launch_game=launch)
        launch.assert_not_called()
        items = self.items(result)
        self.assertEqual({key: items[key]["state"] for key in items},
                         {options: "blocked", alpha: "blocked", bravo: "blocked", itemrack: "blocked",
                          charlie: "installed"})

        # Bravo's release also changed at the publisher after the attempt: two causes on one release.
        cache = self.desktop.cache()
        cache["items"][bravo]["candidate"]["id"] = 99
        write_json(self.desktop.cache_file(), cache)
        view = self.desktop.last_update()
        shown = self.items(view)
        self.assertEqual([cause["kind"] for cause in shown[bravo]["causes"]], ["stale_selection", "changed_files"])
        self.assertEqual(shown[bravo]["next_action"], "refresh_updates")
        self.assertIn("changed or removed outside Steward", shown[bravo]["causes"][1]["message"])

        order = [(row["id"], row["kind"]) for row in view["prerequisites"]]
        self.assertEqual(order, [(bravo, "stale_selection"), (alpha, "incompatible_artifact"),
                                 (itemrack, "invalid_archive"), (options, "dependency")])
        first = view["prerequisites"][0]
        self.assertEqual((first["name"], first["from_version"], first["to_version"], first["also"]),
                         ("Bravo", "1.0", "2.0", ["changed_files"]))
        self.assertEqual(view["prerequisites"][-1]["requires"], [itemrack])
        # Every entry keeps its evidence; none is a generic failure.
        self.assertTrue(all(row["message"] and row["action"] != "review_details" for row in view["prerequisites"]))

        # No retry-everything: only the provider and its dependent may retry, provider first.
        self.assertEqual(view["retry"]["retryable"], [options, itemrack])
        self.assertEqual(view["retry"]["needs_review"], [bravo])
        self.assertEqual(view["retry"]["resolve_first"], [alpha])
        self.assertEqual(desktop_updates.retry_selection(self.desktop, view, view["retry"]["retryable"])["keys"],
                         [options, itemrack])
        with self.assertRaisesRegex(StewardError, "Alpha"):
            desktop_updates.retry_selection(self.desktop, view, [alpha])
        for item in shown.values():
            for cause in item.get("causes") or []:
                self.assertNotEqual(cause["kind"], "user_hold")

        # Retrying the permitted pair installs them; the incompatible and changed releases stay untouched.
        with patch("portable_steward.publishers.download", side_effect=self.download):
            final = self.update([options, itemrack], job_id="retry", prior_items=view["items"],
                                prior_job_id=view["id"])
        states = {item["id"]: item["state"] for item in final["items"]}
        self.assertEqual((states[options], states[itemrack], states[alpha], states[bravo]),
                         ("installed", "installed", "blocked", "blocked"))


class WarningIsNotABlockerTests(CategoryFixture):
    def test_publisher_warning_or_missing_test_does_not_exclude_or_invent_a_failure(self):
        alpha, _ = self.candidate("Alpha")
        cache = self.desktop.cache()
        cache["items"][alpha]["candidate"].update(
            notes="Untested on Forever. May cause Lua errors with old profiles.",
            warning="The publisher has not tested this release with your game version.")
        cache["items"][alpha]["last_seen_at"] = cache["checked_at"] = desktop_updates.now()
        write_json(self.desktop.cache_file(), cache)
        row = next(row for row in self.desktop.snapshot()["packages"] if row["id"] == alpha)
        self.assertEqual((row["status"], row["issue"]), ("Available", None))
        self.assertTrue(desktop_updates.eligible(alpha, self.library.read()["packages"], self.desktop.cache()["items"]))
        with patch("portable_steward.publishers.download", side_effect=self.download):
            result = self.update([alpha], brief=True)
        item = self.items(result)[alpha]
        self.assertEqual(item["state"], "installed")
        self.assertNotIn("issue", item)
        self.assertNotIn("failed", result)
        self.assertNotIn("runtime", result["message"].casefold())
        view = self.desktop.last_update()
        self.assertEqual((view["prerequisites"], view["continuation"]["install"]["state"]), ([], "complete"))


class DashboardJobIssueTests(unittest.TestCase):
    def test_a_failed_library_job_keeps_the_typed_cause_and_its_evidence(self):
        from gui.jobs import Jobs
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as directory:
            jobs = Jobs(Path(directory))

            def runner(_progress):
                raise StewardError("An owned folder became a link. Its files were left unchanged.",
                                   issue_kind="changed_files")
            jobs.start("library-apply", None, [], runner)
            deadline = time.monotonic() + 5
            while (job := jobs.current())["status"] == "running" and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual(job["status"], "failed")
            self.assertEqual(job["result"]["issue"], {"kind": "changed_files", "action": "review_changed_files",
                                                      "message": "An owned folder became a link. Its files were left unchanged."})
            self.assertEqual(job["result"]["message"], job["result"]["issue"]["message"])

            def untyped(_progress):
                raise RuntimeError("Something unexpected")
            jobs.start("library-apply", None, [], untyped)
            deadline = time.monotonic() + 5
            while (job := jobs.current())["status"] == "running" and time.monotonic() < deadline:
                time.sleep(0.01)
            # No cause is invented for an untyped failure; its message is kept.
            self.assertNotIn("issue", job["result"])
            self.assertEqual(job["result"]["message"], "Something unexpected")


class ConnectedDashboardUpdateTests(CategoryFixture):
    def test_a_shared_update_with_an_unfinished_release_keeps_its_typed_result_on_the_dashboard_job(self):
        import steward_gui
        from desktop_bridge import Desktop
        from gui.jobs import Jobs
        alpha, _ = self.candidate("Alpha")
        bravo, _ = self.candidate("Bravo")
        self.replace_candidate(alpha, self.zip_with("Alpha", {"Alpha/Alpha.toc": "## Interface: 110000\n"}))
        cache = self.desktop.cache()["items"]
        plan = {"id": "plan-1", "proposed": [alpha, bravo],
                "rows": [{"key": key, "candidate_file_id": cache[key]["candidate"]["id"],
                          "candidate_version": cache[key]["candidate"]["version"]} for key in (alpha, bravo)]}
        shared = Desktop(self.desktop.home, channel="dashboard")
        shared.library = self.library
        workflow = MagicMock()
        workflow.library.key.side_effect = lambda key: key
        dashboard = self.root / "dashboard"
        with patch.object(steward_gui, "build_snapshot", return_value={"update_plan": plan}), \
             patch.object(steward_gui, "library_workflow", return_value=workflow), \
             patch.object(steward_gui, "shared_desktop", return_value=shared), \
             patch.object(steward_gui, "sync_records", return_value=True), \
             patch("project_store.project"), patch("project_store.binding", return_value=True), \
             patch("portable_steward.publishers.download", side_effect=self.download):
            jobs = Jobs(dashboard)
            jobs.start("update-addons", "plan-1", [alpha, bravo],
                       lambda progress: steward_gui.run_native_update(dashboard, "plan-1", [alpha, bravo], progress))
            deadline = time.monotonic() + 10
            while (job := jobs.current())["status"] == "running" and time.monotonic() < deadline:
                time.sleep(0.01)
        self.assertEqual(job["status"], "failed")
        result = job["result"]
        # The engine's typed cause and original evidence, not an untyped failure.
        self.assertEqual((result["issue"]["kind"], result["issue"]["action"]),
                         ("incompatible_artifact", "find_compatible_release"))
        self.assertIn("no matching Forever TOC", result["issue"]["message"])
        # Only what committed counts as installed; the affected release stays visible.
        self.assertEqual(result["installed"], 1)
        items = {item["key"]: item for item in result["items"]}
        self.assertEqual((items[alpha]["state"], items[bravo]["state"]), ("blocked", "installed"))
        self.assertEqual((items[alpha]["from_version"], items[alpha]["to_version"]), ("1.0", "2.0"))
        self.assertEqual(items[alpha]["next_action"], "find_compatible_release")
        self.assertEqual([row["id"] for row in result["prerequisites"]], [alpha])
        self.assertEqual(self.library.read()["packages"][alpha]["version"], "1.0")


if __name__ == "__main__":
    unittest.main()
