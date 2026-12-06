"""KG-01c (Medium): recorded paths in another spelling no longer cause false refusals; links still refuse.

Sites: live_preflight.check (layout, instawow addon_dir, snapshot sources.AddOns, backup receipt),
live_replacement_transaction._targets (instawow addon_dir), live_replace_updates (backup_receipt before
assert_local_path; journal vs session in continuation_plan and recover_run), steward.make_snapshot (recorded
sources, destination/source overlap). Each case runs twice: with every recorded path in the 8.3 spelling
(Windows with short names only) and in the same spelling (everywhere, a guard on the rewritten compares).
The game folder, instawow profile, snapshot and workspace are synthetic, under TEMP; PowerShell is stubbed.
"""

from contextlib import closing
from hashlib import sha256
import json
import sqlite3
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from addon_files import LinkedPath, StewardError
import harness_state
import live_preflight
import live_replace_updates
import live_replacement_transaction
import steward
from test_aw12_completed_undo import make_dir_link, remove_dir_link
from test_kg01c_path_identity import SyntheticRoot

BUILD = "1.60.1.70938"
TOC = b"## Title: Emberkeep\n"


class Workspace(SyntheticRoot):
    def spell(self, path):
        raise NotImplementedError

    def setUp(self):
        self.ws = self.long_root()
        self.root = self.ws / "World of Warcraft" / "_forever_"
        self.addons = self.root / "Interface" / "AddOns"
        (self.addons / "Emberkeep").mkdir(parents=True)
        (self.addons / "Emberkeep" / "Emberkeep.toc").write_bytes(TOC)
        self.exe = self.root / "Wow.exe"
        self.exe.write_bytes(b"MZ")
        self.profile = self.ws / "instawow profiles" / "wowf"
        self.profile.mkdir(parents=True)
        self.snapshot = self.ws / "backups" / "baseline snapshot"
        (self.snapshot / "AddOns" / "Emberkeep").mkdir(parents=True)
        (self.snapshot / "AddOns" / "Emberkeep" / "Emberkeep.toc").write_bytes(TOC)
        self.receipt = self.snapshot / "snapshot.json"
        self.reports = self.ws / "reports"
        self.reports.mkdir()
        for name, value in (("ROOT", self.ws),):
            patcher = patch.object(harness_state, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def write_config(self, addon_dir):
        (self.profile / "config.json").write_text(json.dumps(
            {"profile": "wowf", "addon_dir": str(addon_dir), "flavour_override": None}), encoding="utf-8")

    def write_snapshot(self, source):
        files = {"Emberkeep/Emberkeep.toc": {"size": len(TOC), "sha256": sha256(TOC).hexdigest()}}
        self.receipt.write_text(json.dumps({"status": "verified", "sources": {"AddOns": str(source)},
                                            "files": {"AddOns": files}, "file_count": 1, "total_bytes": len(TOC)}),
                                encoding="utf-8")

    def session(self, **target):
        return {"target": {"product": "wowf", "game_root": self.spell(self.root), "addons_path": str(self.addons),
                           "executable": self.spell(self.exe), "protected_folder": "Emberkeep", "build": BUILD,
                           **target},
                "manager_profile_path": self.spell(self.profile), "manager_profile": "wowf",
                "backup_receipt": self.spell(self.receipt)}

    @staticmethod
    def powershell(script, *, environment=None):
        if "FileVersion" in script:
            return BUILD
        return json.dumps([{"Name": "explorer.exe", "ExecutablePath": "C:\\Windows\\explorer.exe"}])


class RecordedPathCases(Workspace):
    def test_preflight_accepts_mixed_spellings_of_one_installation(self):
        self.write_config(self.spell(self.addons))
        self.write_snapshot(self.spell(self.addons))
        for addons in (str(self.addons), self.spell(self.addons)):
            with self.subTest(addons=addons), patch.object(live_preflight, "_powershell", side_effect=self.powershell):
                result = live_preflight.check(self.session(addons_path=addons), required_free_bytes=0)
                self.assertEqual(result["target"], str(self.root.resolve(strict=True)))
                self.assertEqual(result["baseline_receipt"], str(self.receipt.resolve(strict=True)))
                self.assertEqual(result["recovery_snapshot"], {"file_count": 1, "total_bytes": len(TOC)})

    def test_preflight_still_refuses_another_folder(self):
        other = self.ws / "Other" / "AddOns"
        other.mkdir(parents=True)
        self.write_config(self.spell(self.addons))
        self.write_snapshot(other)
        with patch.object(live_preflight, "_powershell", side_effect=self.powershell), \
             self.assertRaisesRegex(RuntimeError, "not verified for this AddOns target"):
            live_preflight.check(self.session(), required_free_bytes=0)
        self.write_snapshot(self.spell(self.addons))
        self.write_config(other)
        with patch.object(live_preflight, "_powershell", side_effect=self.powershell), \
             self.assertRaisesRegex(RuntimeError, "no longer targets the verified AddOns"):
            live_preflight.check(self.session(), required_free_bytes=0)
        with patch.object(live_preflight, "_powershell", side_effect=self.powershell), \
             self.assertRaisesRegex(RuntimeError, "verified Forever layout"):
            live_preflight.check(self.session(addons_path=str(other)), required_free_bytes=0)

    def test_transaction_accepts_instawow_addon_dir_in_another_spelling(self):
        for given, recorded in ((self.spell(self.addons), self.addons), (self.addons, self.spell(self.addons))):
            with self.subTest(given=str(given), recorded=str(recorded)):
                self.write_config(recorded)
                addons, profile = live_replacement_transaction._targets(given, self.spell(self.profile))
                self.assertEqual((addons, profile), (self.addons.resolve(strict=True), self.profile.resolve(strict=True)))
        self.write_config(self.ws / "Other")
        with self.assertRaisesRegex(ValueError, "does not target these AddOns"):
            live_replacement_transaction._targets(self.addons, self.profile)

    def test_instawow_provenance_is_found_for_addon_dir_in_another_spelling(self):
        from portable_steward.discovery import instawow_records
        from portable_steward.library import Game
        profiles = self.profile.parent
        with closing(sqlite3.connect(self.profile / "db.sqlite")) as db:
            db.executescript("CREATE TABLE pkg(source TEXT,id TEXT,url TEXT,version TEXT);"
                             "CREATE TABLE pkg_folder(name TEXT,pkg_source TEXT,pkg_id TEXT);")
            db.execute("INSERT INTO pkg VALUES ('github','1','https://github.com/owner/emberkeep','1.0')")
            db.execute("INSERT INTO pkg_folder VALUES ('Emberkeep','github','1')")
            db.commit()
        for root, recorded in ((self.root, self.spell(self.addons)), (Path(self.spell(self.root)), self.addons)):
            with self.subTest(root=str(root), recorded=str(recorded)):
                self.write_config(recorded)
                self.assertEqual(set(instawow_records(Game(root, BUILD), profiles)), {"emberkeep"})
        self.write_config(self.ws / "Other")
        self.assertEqual(instawow_records(Game(self.root, BUILD), profiles), {})

    def test_backup_receipt_is_canonicalized_before_workspace_containment(self):
        self.write_snapshot(self.addons)
        state = {"backup_receipt": self.spell(self.receipt),
                 "target": {"protected_folder": "Emberkeep", "addons_path": self.spell(self.addons)}}
        self.assertEqual(live_replace_updates.verify_protected(state), 1)

    def test_journal_and_session_compare_in_any_spelling(self):
        self.assertTrue(live_replace_updates.same_target(str(self.addons.resolve()), self.spell(self.addons)))
        self.assertTrue(live_replace_updates.same_target(None, None))
        self.assertFalse(live_replace_updates.same_target(str(self.addons), None))
        self.assertFalse(live_replace_updates.same_target(str(self.addons), str(self.profile)))
        self.assertFalse(live_replace_updates.same_target(str(self.addons), str(self.ws / "missing")))

    def harness(self):
        self.write_snapshot(self.addons)  # session() records its short spelling, so it must exist.
        run = self.ws / "backups" / "live-replacement" / ("run-" + "a" * 32)
        run.mkdir(parents=True)
        lock = self.reports / "addon-lock.json"
        lock.write_text(json.dumps({"packages": []}), encoding="utf-8")
        state = self.reports / "session-state.json"
        for name, value in (("STATE", state), ("LOCK", lock), ("RUNS", run.parent), ("REPORTS", self.reports),
                            ("ROOT", self.ws), ("ACTIVE", self.reports / "live-replacements" / "active.json")):
            patcher = patch.object(live_replace_updates, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        return run, lock, state

    def test_committed_recovery_matches_the_journal_in_any_spelling(self):
        run, lock, state = self.harness()
        state.write_text(json.dumps(self.session(addons_path=self.spell(self.addons))), encoding="utf-8")
        lock_digest = sha256(lock.read_bytes()).hexdigest()
        (run / "apply-intent.json").write_text(json.dumps({"manager_profile": "wowf", "target_build": BUILD,
                                                           "installed_lock_sha256": "0" * 64,
                                                           "next_lock_sha256": lock_digest}), encoding="utf-8")
        live_replace_updates.ACTIVE.parent.mkdir(parents=True)

        def recover(journal_addons):
            live_replace_updates.ACTIVE.write_text(json.dumps({"run_id": run.name}), encoding="utf-8")
            (run / "live-transaction.json").write_text(json.dumps(
                {"state": "committed", "addons": str(journal_addons), "profile": str(self.profile.resolve())}),
                encoding="utf-8")
            with patch.object(live_replace_updates, "scoped_preflight"), \
                 patch.object(live_replace_updates, "verify_protected", return_value=1), \
                 patch.object(live_replacement_transaction, "commit") as commit:
                result = live_replace_updates.recover_run(run)
            commit.assert_called_once_with(run)
            return result

        self.assertEqual(recover(self.addons.resolve())["status"], "installed_files_verified_runtime_pending")
        other = self.ws / "Other" / "AddOns"
        other.mkdir(parents=True)
        with self.assertRaisesRegex(RuntimeError, "does not match the current client"):
            recover(other)

    def test_pilot_continuation_matches_the_journal_in_any_spelling(self):
        import ui_evidence
        run, lock, state = self.harness()
        prior = run / "addon-lock.before.json"
        prior.write_text(json.dumps({"packages": []}), encoding="utf-8")
        session = self.session(addons_path=self.spell(self.addons))
        session["latest_prepared_update_pilot"] = {"receipt": "reports/pilot.json"}
        state.write_text(json.dumps(session), encoding="utf-8")
        (self.reports / "smoke-tests.json").write_text(json.dumps({"cases": [
            {"id": "prepared-update-pilot", "runtime_event_ids": [], "mode": "manual"}]}), encoding="utf-8")
        (self.reports / "pilot.json").write_text(json.dumps({
            "review_plan_id": "plan", "target_build": BUILD, "status": "installed_files_verified_runtime_pending",
            "run_id": run.name, "rehearsal_receipt": "reports/no-rehearsal-here.json"}), encoding="utf-8")
        (run / "apply-intent.json").write_text(json.dumps(
            {"installed_lock_sha256": sha256(prior.read_bytes()).hexdigest()}), encoding="utf-8")

        def continuation(journal_addons):
            (run / "live-transaction.json").write_text(json.dumps(
                {"state": "committed", "addons": str(journal_addons)}), encoding="utf-8")
            with patch.object(ui_evidence, "evaluate", return_value={"status": "satisfied"}):
                live_replace_updates.continuation_plan("plan", english_only=False)

        # Past the target compare, the next step reads the (absent) rehearsal receipt.
        with self.assertRaises(FileNotFoundError):
            continuation(self.addons.resolve())
        other = self.ws / "Other" / "AddOns"
        other.mkdir(parents=True)
        with self.assertRaisesRegex(ValueError, "live target or installed baseline changed"):
            continuation(other)

    def test_snapshot_records_canonical_sources_and_catches_overlap_in_any_spelling(self):
        with patch.object(steward, "check_closed"):
            result = steward.make_snapshot([f"AddOns={self.spell(self.addons)}"], str(self.ws / "backups" / "new"), True)
            receipt = json.loads(Path(result["receipt"]).read_text(encoding="utf-8"))
            self.assertEqual(receipt["sources"], {"AddOns": str(self.addons.resolve(strict=True))})
            for sources, destination, message in (
                    ([f"AddOns={self.addons}"], Path(self.spell(self.addons)) / "inside", "must be disjoint"),
                    ([f"AddOns={self.spell(self.addons)}"], self.addons / "Emberkeep" / "inside", "must be disjoint"),
                    ([f"Game={self.spell(self.root)}"], self.addons / "new" / "deeper", "must be disjoint"),
                    ([f"AddOns={self.spell(self.addons)}", f"Interface={self.root / 'Interface'}"],
                     self.ws / "backups" / "other", "Overlapping snapshot source trees")):
                with self.subTest(sources=sources, destination=str(destination)), \
                     self.assertRaisesRegex(StewardError, message):
                    steward.make_snapshot(sources, str(destination), True)
                self.assertFalse(Path(destination).exists())


class ShortRecordedPathTests(RecordedPathCases, unittest.TestCase):
    """Every recorded path in its Windows 8.3 spelling (Windows with short names only)."""

    def spell(self, path):
        return self.short(path)


class SameSpellingRecordedPathTests(RecordedPathCases, unittest.TestCase):
    """The same compares with one spelling everywhere."""

    def spell(self, path):
        return str(path)


class LinkedRecordedPathTests(Workspace, unittest.TestCase):
    """Links are still refused at every rewritten site (symlink, or a junction on unprivileged Windows)."""

    def spell(self, path):
        return str(path)

    def link(self, target, name):
        link = self.ws / name
        make_dir_link(self, target, link)
        self.addCleanup(remove_dir_link, link)
        return link

    def test_links_are_refused_not_resolved(self):
        addons_link = self.link(self.addons, "addons link")
        receipt_link = self.link(self.snapshot, "snapshot link")
        self.write_config(addons_link)
        with self.assertRaisesRegex(ValueError, "does not target these AddOns"):
            live_replacement_transaction._targets(self.addons, self.profile)
        with self.assertRaises(LinkedPath):
            live_replacement_transaction._targets(addons_link, None)
        self.write_config(self.addons)
        self.write_snapshot(addons_link)
        with patch.object(live_preflight, "_powershell", side_effect=self.powershell), \
             self.assertRaisesRegex(RuntimeError, "not verified for this AddOns target"):
            live_preflight.check(self.session(), required_free_bytes=0)
        self.write_snapshot(self.addons)
        with patch.object(live_preflight, "_powershell", side_effect=self.powershell), \
             self.assertRaisesRegex(RuntimeError, "crosses a link or junction"):
            live_preflight.check(self.session(addons_path=str(addons_link)), required_free_bytes=0)
        with patch.object(live_preflight, "_powershell", side_effect=self.powershell), \
             self.assertRaisesRegex(RuntimeError, "crosses a link or junction"):
            live_preflight.check({**self.session(), "backup_receipt": str(receipt_link / "snapshot.json")},
                                 required_free_bytes=0)
        state = {"backup_receipt": str(receipt_link / "snapshot.json"),
                 "target": {"protected_folder": "Emberkeep", "addons_path": str(self.addons)}}
        with self.assertRaises(LinkedPath):
            live_replace_updates.verify_protected(state)
        self.assertFalse(live_replace_updates.same_target(str(addons_link), str(self.addons)))
        from portable_steward.discovery import instawow_records
        from portable_steward.library import Game
        self.write_config(addons_link)
        (self.profile / "db.sqlite").write_bytes(b"")
        self.assertEqual(instawow_records(Game(self.root, BUILD), self.profile.parent), {})
        with patch.object(steward, "check_closed"):
            with self.assertRaises(LinkedPath):
                steward.make_snapshot([f"AddOns={addons_link}"], str(self.ws / "backups" / "new"), True)
            with self.assertRaises(LinkedPath):
                steward.make_snapshot([f"AddOns={self.addons}"], str(addons_link / "inside"), True)

    def test_receipt_outside_the_workspace_is_still_refused(self):
        outside = self.long_root("KG01C outside ")
        (outside / "snapshot.json").write_text("{}", encoding="utf-8")
        state = {"backup_receipt": str(outside / "snapshot.json"),
                 "target": {"protected_folder": "Emberkeep", "addons_path": str(self.addons)}}
        with self.assertRaisesRegex(ValueError, "escapes steward workspace"):
            live_replace_updates.verify_protected(state)

    def test_relative_or_traversing_records_are_refused(self):
        for value in ("reports/snapshot.json", str(self.snapshot / ".." / self.snapshot.name / "snapshot.json")):
            with self.subTest(value=value), self.assertRaisesRegex(StewardError, "without traversal"):
                live_replace_updates.verify_protected({"backup_receipt": value, "target": {"protected_folder": "Emberkeep"}})


if __name__ == "__main__":
    unittest.main()
