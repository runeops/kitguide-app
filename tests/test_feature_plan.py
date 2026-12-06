"""Feature preferences are local intent; AI drafts cannot change live settings."""
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from addon_files import read_json, write_json
from feature_plan import FeaturePlan
from public_summary import structured


class FeatureTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.file = self.root / "plan.json"
        self.addons = [{"id": "route", "name": "Route", "version": "1"}, {"id": "arrow", "name": "Arrow", "version": "2"},
                       {"id": "staged", "name": "Staged", "installed": False}]
        self.plan = FeaturePlan(self.file, [{"feature": "navigation", "owner": "route", "scope": "Route"}], self.addons)

    def save(self, **changes):
        request = {"revision": self.plan.snapshot()["revision"], "action": "save", "feature": "navigation", "name": "Navigation",
                   "scope": "Choose the route", "owner": "route", "supports": [{"addon": "arrow", "role": "Draw the arrow"}],
                   "notes": "PRIVATE-NOTE", "protected": True} | changes
        return self.plan.change(request)

    def suggestion(self, **changes):
        return {"feature": "", "name": "Guide navigation", "scope": "Choose the route", "owner": "route",
                "supports": [{"addon": "arrow", "role": "Draw the arrow"}], "notes": "", "reason": "Complementary roles; confirm available controls."} | changes

    def draft(self, suggestions):
        with patch("public_summary.structured", return_value=(200, {"suggestions": suggestions})) as model:
            result = self.plan.draft({"revision": self.plan.snapshot()["revision"], "goals": "Less clutter"}, self.root / "scratch", lambda *a, **k: None)
        self.assertNotIn("PRIVATE-NOTE", model.call_args.args[0])
        return result

    def accept(self, result, ids=None):
        return self.plan.accept({"revision": result["revision"], "draft_id": result["draft"]["id"],
                                 "ids": ids or [s["id"] for s in result["draft"]["suggestions"]]})

    def test_empty_portable_plan_and_legacy_preferences_are_preserved(self):
        self.assertEqual(FeaturePlan(self.root / "empty.json").snapshot()["features"], [])
        write_json(self.file, {"schema_version": 1, "features": {"navigation": {"owner": "arrow", "name": "My route", "notes": "PRIVATE-NOTE"}}})
        before = self.file.read_bytes()
        snap = self.plan.snapshot()
        self.assertTrue(snap["features"][0]["protected"])
        self.assertEqual(snap["features"][0]["owner"], "arrow")
        self.assertEqual(self.file.read_bytes(), before)

    def test_pair_and_manual_protection_and_selective_accept(self):
        self.save()
        result = self.draft([self.suggestion(feature="navigation"), self.suggestion(name="New job"), self.suggestion(name="Another job")])
        self.assertEqual(result["draft"]["skipped_protected"], 1)
        self.assertEqual(len(result["features"]), 1)
        result = self.accept(result, [result["draft"]["suggestions"][0]["id"]])
        self.assertEqual(len(result["features"]), 2)
        self.assertEqual(len(result["draft"]["suggestions"]), 1)
        manual = next(row for row in result["features"] if row["feature"] == "navigation")
        self.assertEqual(manual["notes"], "PRIVATE-NOTE")
        self.assertEqual(manual["supports"], [{"addon": "arrow", "role": "Draw the arrow"}])
        self.assertTrue(all(row["protected"] for row in result["features"]))
        self.assertEqual(len(self.accept(result)["features"]), 3)

    def test_stale_draft_after_manual_edit_and_collection_change(self):
        result = self.draft([self.suggestion()])
        self.save(scope="New manual scope")
        with self.assertRaisesRegex(ValueError, "another window"):
            self.accept(result)
        self.assertTrue(self.plan.snapshot()["draft"]["stale"])
        result = self.draft([self.suggestion()])
        self.plan.addons[0]["version"] = "NEW"
        with self.assertRaisesRegex(ValueError, "out of date"):
            self.accept(result)

    def test_undo_keeps_later_manual_edits_and_restores_other_changes(self):
        self.save(protected=False)
        result = self.draft([self.suggestion(feature="navigation"), self.suggestion(name="Other job")])
        accepted = self.accept(result)
        self.assertEqual(next(r for r in accepted["features"] if r["feature"] == "navigation")["notes"], "PRIVATE-NOTE")
        self.save(scope="Later manual edit")
        result = self.plan.undo({"revision": self.plan.snapshot()["revision"]})
        self.assertEqual(len(result["features"]), 1)
        self.assertEqual(result["features"][0]["scope"], "Later manual edit")
        self.assertIn("Kept 1", result["message"])

    def test_removed_and_same_name_protected_features_cannot_be_revived_by_ai(self):
        self.save()
        self.plan.change({"revision": self.plan.snapshot()["revision"], "feature": "navigation", "action": "remove"})
        result = self.draft([self.suggestion(feature="navigation"), self.suggestion(name="Navigation")])
        self.assertEqual(result["draft"]["suggestions"], [])
        self.assertTrue(result["features"][0]["hidden"])

    def test_unknown_or_duplicate_addons_and_staged_ai_owners_are_rejected(self):
        for proposal in [self.suggestion(owner="unknown"), self.suggestion(owner="staged"),
                         self.suggestion(supports=[{"addon": "route", "role": "Same job"}]),
                         self.suggestion(supports=[{"addon": "arrow", "role": ""}]),
                         self.suggestion(feature="hallucinated")]:
            with self.subTest(proposal=proposal), self.assertRaises(ValueError):
                self.draft([proposal])
        self.assertFalse(self.file.exists())

    def test_draft_result_cannot_override_a_concurrent_manual_save(self):
        def model(*args):
            self.save()
            return 200, {"suggestions": [self.suggestion()]}
        with patch("public_summary.structured", side_effect=model), self.assertRaisesRegex(ValueError, "another window"):
            self.plan.draft({"revision": self.plan.snapshot()["revision"]}, self.root, lambda *a, **k: None)
        self.assertIsNone(self.plan.snapshot()["draft"])

    def test_manual_edit_works_without_codex_and_no_game_paths_are_touched(self):
        with patch("public_summary.structured", side_effect=AssertionError("AI must be optional")):
            self.save()
        self.assertEqual({p.name for p in self.root.iterdir()}, {"plan.json", "plan.lock"})

    def test_chatgpt_only_runner_tool_free_and_temporary_files_cleaned(self):
        calls = []
        def run(command, **kwargs):
            calls.append((command, kwargs))
            if "status" in command:
                return SimpleNamespace(returncode=0, stdout="Logged in using ChatGPT", stderr="")
            Path(command[command.index("--output-last-message") + 1]).write_text('{"suggestions":[]}', encoding="utf-8")
            return SimpleNamespace(returncode=0)
        with patch("public_summary.shutil.which", return_value="codex.cmd"), patch("public_summary.subprocess.run", side_effect=run), patch.dict("os.environ", {"OPENAI_API_KEY": "secret", "CODEX_API_KEY": "secret"}):
            code, result = structured("test", {"type": "object"}, self.root)
        self.assertEqual((code, result), (200, {"suggestions": []}))
        self.assertNotIn("OPENAI_API_KEY", calls[1][1]["env"])
        self.assertIn("--ignore-user-config", calls[1][0])
        self.assertIn("read-only", calls[1][0])
        self.assertIn("shell_tool", calls[1][0])
        self.assertEqual(list(self.root.iterdir()), [])
        with patch("public_summary.shutil.which", return_value="codex.cmd"), patch("public_summary.subprocess.run", return_value=SimpleNamespace(returncode=0, stdout="API key", stderr="")) as run:
            self.assertEqual(structured("test", {}, self.root)[0], 409)
            self.assertEqual(run.call_count, 1)


if __name__ == "__main__":
    unittest.main()
