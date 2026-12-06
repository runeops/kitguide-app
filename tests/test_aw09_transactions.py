"""AW-09 row (a5): the records behind one claim describe one transaction. A case's transaction_receipt, folder_hashes and
launch_log name the same transaction_id, folder_hashes names that transaction's addon and operation, a cold launch_log
cannot finish its updates before its update receipt did, and protected/unknown listings name a transaction some
verified transaction_receipt in the receipt records."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_aw09_evidence import changed  # noqa: E402
from test_aw09_gate import (INSTALL, PENDING, TXN, V1, V2, RunTest, artifact, case, codes, recipient_run, temporary, tx,  # noqa: E402
                            update_all, wa)

MISMATCH = "evidence_transaction_mismatch"


class Binding(RunTest):
    def run_with(self, *changes):
        root = temporary(self)

        def change(steps):
            for item in changes:
                item(steps)
        return self.gate(recipient_run(root, change), root)

    def assertMismatch(self, verdict, *names):
        self.assertEqual(verdict["gate"], "failed")
        self.assertEqual({item.get("case") for item in verdict["unmet"] if item["code"] == MISMATCH}, set(names))
        self.assertEqual(codes(verdict), {MISMATCH})


class TransactionBindingTests(Binding):
    def test_the_complete_run_binds_every_record_to_its_transaction(self):
        self.assertEqual(self.gate(self.complete)["unmet"], [])

    def test_a_receipt_and_folder_hashes_about_different_transactions_fail(self):
        for name, other in (("install", TXN["update"]), ("update", TXN["install"]), ("packaged_interruption_recovery", "9" * 32),
                            ("install", "f" * 32)):
            with self.subTest(name=name, other=other):
                self.assertMismatch(self.run_with(changed(name, "folder_hashes", transaction_id=other)), name)
        with self.subTest("receipt side"):
            self.assertMismatch(self.run_with(changed("update", "transaction_receipt", transaction_id="9" * 32)), "update")

    def test_folder_hashes_must_name_the_transactions_addon_and_operation(self):
        for name, field, value in (("install", "addon", "OtherAddon"), ("install", "addon", "fixture"), ("install", "operation", "update"),
                                   ("update", "operation", "install"), ("packaged_interruption_recovery", "addon", "OtherAddon"),
                                   ("packaged_interruption_recovery", "operation", "update")):
            with self.subTest(name=name, field=field, value=value):
                self.assertMismatch(self.run_with(changed(name, "folder_hashes", **{field: value})), name)

    def test_an_install_receipt_for_one_addon_and_hashes_for_another_fail_even_when_each_is_consistent(self):
        verdict = self.run_with(changed("install", "transaction_receipt", addon="AddonA"),
                                changed("install", "folder_hashes", addon="AddonB"))
        self.assertIn(MISMATCH, codes(verdict, "install"))

    def test_the_cold_launch_log_waits_on_its_own_update_receipt(self):
        name = "cold_update_all_and_play"
        self.assertMismatch(self.run_with(changed(name, "launch_log", transaction_id=TXN["update"])), name)
        self.assertMismatch(self.run_with(changed(name, "transaction_receipt", transaction_id="9" * 32)), name)
        early = self.run_with(changed(name, "launch_log", updates_completed_at="2026-11-27T10:18:59Z"))
        self.assertMismatch(early, name)
        # Equal instants (in any offset) are not early.
        self.assertEqual(self.run_with(changed(name, "launch_log", updates_completed_at="2026-11-27T05:19:00-05:00"))["unmet"], [])
        # Launches must still come after updates_completed_at.
        late = self.run_with(changed(name, "transaction_receipt", completed_at="2026-11-27T10:20:00Z"),
                             changed(name, "launch_log", launches=["2026-11-27T10:19:30Z"]))
        self.assertEqual(codes(late), {"fact_contradicts_evidence"})

    def test_protected_and_unknown_listings_name_a_recorded_transaction(self):
        for name in ("protected_content_survives", "unknown_content_survives"):
            with self.subTest(name=name):
                self.assertMismatch(self.run_with(changed(name, "folder_hashes", transaction_id="9" * 32)), name)
                self.assertMismatch(self.run_with(changed(name, "folder_hashes", operation="update")), name)
                self.assertMismatch(self.run_with(changed(name, "folder_hashes", addon="OtherAddon")), name)
                survived_update = changed(name, "folder_hashes", transaction_id=TXN["update"], operation="update")
                self.assertEqual(self.run_with(survived_update)["unmet"], [])
                survived_cold = changed(name, "folder_hashes", transaction_id=TXN["cold"], addon=wa.ALL, operation="update_all")
                self.assertEqual(self.run_with(survived_cold)["unmet"], [])

    def test_a_listing_naming_a_transaction_whose_receipt_failed_verification_fails(self):
        def tampered(steps):  # the install receipt belongs to another run, so it is not verified
            steps["install"][0] = ("transaction_receipt", {**steps["install"][0][1], "run_id": "f" * 32})
        verdict = self.run_with(tampered)
        self.assertEqual({item.get("case") for item in verdict["unmet"] if item["code"] == MISMATCH},
                         {"install", "protected_content_survives", "unknown_content_survives"})

    def test_one_transaction_id_on_differing_receipts_fails(self):
        name = "cold_update_all_and_play"
        clash = self.run_with(changed(name, "transaction_receipt", transaction_id=TXN["update"], receipt_id="another-job"),
                              changed(name, "launch_log", transaction_id=TXN["update"]))
        self.assertEqual(codes(clash), {MISMATCH})
        self.assertEqual([item.get("case") for item in clash["unmet"]], [None])
        # The same receipt attached to two cases is one transaction, not a clash.
        same = self.mutated(lambda r: case(r, "saved_notes_offline_review")["evidence"].append(dict(case(r, "update")["evidence"][0])))
        self.assertEqual(self.gate(same)["unmet"], [])

    def test_transaction_ids_are_required_and_typed(self):
        for name, kind in (("install", "transaction_receipt"), ("install", "folder_hashes"), ("cold_update_all_and_play", "launch_log")):
            for value in (None, "", "1" * 31, "A" * 32, "1" * 33, 1, "g" * 32):
                with self.subTest(kind=kind, value=value):
                    def change(steps, name=name, kind=kind, value=value):
                        changed(name, kind)(steps)
                        for index, (item, payload) in enumerate(steps[name]):
                            if item == kind:
                                payload = {k: v for k, v in payload.items() if k != "transaction_id"}
                                steps[name][index] = (kind, payload if value is None else {**payload, "transaction_id": value})
                    self.assertIn("evidence_content_invalid", codes(self.run_with(change), name))
        for field in ("addon", "operation"):
            with self.subTest(field=field):
                bare = artifact("folder_hashes", transaction_id=TXN["install"], addon="Fixture", operation="install",
                                subject="installed_addon", installation_path=INSTALL, before={}, after={})
                del bare[field]
                self.assertTrue(wa.check_artifact_data(bare, "folder_hashes"))
        receipt = tx("install", "1.0.0")[1]
        del receipt["completed_at"]
        self.assertTrue(wa.check_artifact_data(receipt, "transaction_receipt"))
        self.assertTrue(wa.check_artifact_data({**tx("install", "1.0.0")[1], "completed_at": "yesterday"}, "transaction_receipt"))

    def test_the_committed_fixtures_still_fail(self):
        from test_aw09_gate import FIXTURES
        for path in sorted(FIXTURES.glob("*.json")):
            with self.subTest(path.name):
                self.assertEqual(wa.gate(path.read_bytes(), str(FIXTURES))["gate"], "failed")
        self.assertEqual(json.loads(json.dumps(wa.evidence_json_schema()))["oneOf"][2]["properties"]["transaction_id"]["pattern"],
                         f"^{wa.RUN_ID.pattern}$")


def details(verdict, code, name):
    return " ".join(item.get("detail", "") for item in verdict["unmet"] if item["code"] == code and item.get("case") == name)


class UpdateAllTests(Binding):  # F1: the cold case needs a real Update All, not one addon's update
    COLD = "cold_update_all_and_play"

    def cold(self, receipt):
        def change(steps):
            steps[self.COLD][2] = receipt
        return change

    def test_a_complete_update_all_passes(self):
        self.assertEqual(self.gate(self.complete)["unmet"], [])
        upper = self.run_with(self.cold(update_all(updated=["FIXTURE", "otheraddon"])))  # Windows compares names case-insensitively
        self.assertEqual(upper["unmet"], [])

    def test_a_single_addon_update_receipt_does_not_establish_update_all(self):
        verdict = self.run_with(self.cold(tx("update", "2.0.0", V1, TXN["cold"])))
        self.assertEqual(verdict["gate"], "failed")
        self.assertIn("evidence_wrong_subject", codes(verdict, self.COLD))
        self.assertIn("update_all", details(verdict, "evidence_wrong_subject", self.COLD))

    def test_the_updated_set_must_equal_the_pending_set(self):
        for updated in (["Fixture"], ["Fixture", "OtherAddon", "Third"], [], ["Fixture", "Third"]):
            with self.subTest(updated=updated):
                verdict = self.run_with(self.cold(update_all(updated=updated)))
                self.assertEqual(codes(verdict), {"fact_contradicts_evidence"})
                self.assertIn("updates_completed_before_launch", details(verdict, "fact_contradicts_evidence", self.COLD))

    def test_every_pending_addon_must_reach_its_expected_version(self):
        behind = [PENDING[0], {**PENDING[1], "installed_version": "5.0.0"}]
        for pending in (behind, [], [{**PENDING[0], "expected_version": "2.0.1"}]):
            with self.subTest(pending=pending):
                verdict = self.run_with(self.cold(update_all(pending=pending)))
                self.assertEqual(codes(verdict), {"fact_contradicts_evidence"})
        failed = self.run_with(self.cold(update_all(outcome="failed")))
        self.assertEqual(codes(failed), {"fact_contradicts_evidence"})

    def test_an_update_all_receipt_has_a_fixed_shape(self):
        good = update_all()[1]
        self.assertEqual(wa.check_artifact_data(good, "transaction_receipt"), [])
        single = tx("update", "2.0.0", V1)[1]
        broken = [{**good, "addon": "Fixture"}, {**good, "expected_version": "2.0.0"}, {**good, "installed_version": "2.0.0"},
                  {**single, "pending_updates": PENDING}, {**single, "updated_addons": ["Fixture"]}, {**single, "addon": wa.ALL},
                  {**good, "updated_addons": ["Fixture", wa.ALL]}, {**good, "pending_updates": [{**PENDING[0], "addon": wa.ALL}]},
                  {**good, "pending_updates": [PENDING[0], {**PENDING[1], "addon": "FIXTURE"}]},
                  {**good, "updated_addons": ["Fixture", "fixture"]}, {**good, "pending_updates": [{"addon": "Fixture"}]},
                  {**good, "pending_updates": [{**PENDING[0], "extra": 1}]}, {**good, "pending_updates": [{**PENDING[0], "addon": ""}]},
                  {**good, "pending_updates": "Fixture"}, {**good, "updated_addons": [""]},
                  {**good, "pending_updates": [PENDING[0]] * (wa.LIMITS["list"] + 1)}]
        for data in broken:
            with self.subTest(data={k: data[k] for k in ("operation", "addon", "pending_updates", "updated_addons")}):
                self.assertTrue(wa.check_artifact_data(data, "transaction_receipt"))
        verdict = self.run_with(self.cold(("transaction_receipt", {**good, "addon": "Fixture"})))
        self.assertIn("evidence_content_invalid", codes(verdict, self.COLD))


class WrittenFolderTests(Binding):  # F5: listings and retained copies lie in the folders the transaction wrote
    OTHER = {"Interface/AddOns/OtherAddon/main.lua": "a" * 64}

    def test_matching_folders_pass_case_insensitively(self):
        self.assertEqual(self.gate(self.complete)["unmet"], [])
        self.assertEqual(self.run_with(changed("install", "transaction_receipt", folders=["FIXTURE"]))["unmet"], [])
        options = {**V2, "Interface/AddOns/Fixture_Options/options.lua": "b" * 64}  # an update that adds a folder writes it too
        verdict = self.run_with(changed("update", "transaction_receipt", folders=["Fixture", "Fixture_Options"]),
                                changed("update", "folder_hashes", after=options))
        self.assertEqual(verdict["unmet"], [])

    def test_folder_hashes_of_another_folder_fail(self):
        for name, before, after in (("install", {}, self.OTHER), ("install", {}, {**V1, **self.OTHER}),
                                    ("packaged_interruption_recovery", {}, self.OTHER), ("update", V1, {**V2, **self.OTHER}),
                                    ("update", self.OTHER, V2)):
            with self.subTest(name=name, after=sorted(after)):
                verdict = self.run_with(changed(name, "folder_hashes", before=before, after=after))
                self.assertIn(MISMATCH, codes(verdict, name))
                self.assertIn("wrote interface/addons/fixture", details(verdict, MISMATCH, name))
        unlisted = self.run_with(changed("update", "transaction_receipt", folders=["Fixture", "Fixture_Options"]))
        self.assertMismatch(unlisted, "update")  # a folder the transaction wrote is missing from its listing

    def test_retained_files_outside_the_written_folders_fail(self):
        verdict = self.run_with(changed("update", "transaction_receipt", retained=self.OTHER))
        self.assertIn("evidence_wrong_subject", codes(verdict, "update"))
        self.assertIn("retained", details(verdict, "evidence_wrong_subject", "update"))
        inside = self.run_with(changed("update", "transaction_receipt", folders=["Fixture", "OtherAddon"], retained={**V1, **self.OTHER}),
                               changed("update", "folder_hashes", before={**V1, **self.OTHER}, after={**V2, **self.OTHER}))
        self.assertEqual(inside["unmet"], [])

    def test_protected_and_unknown_folders_stay_clear_of_every_written_folder(self):
        other = {"Interface/AddOns/OtherAddon/OtherAddon.toc": "c" * 64}  # written by the cold Update All only
        for name, listing in (("protected_content_survives", other), ("unknown_content_survives", {**other, "WTF/x.lua": "d" * 64})):
            with self.subTest(name=name):
                verdict = self.run_with(changed(name, "folder_hashes", before=listing, after=listing))
                self.assertEqual(codes(verdict), {"evidence_wrong_subject"})
                self.assertIn("interface/addons/otheraddon", details(verdict, "evidence_wrong_subject", name))

    def test_written_folders_are_plain_distinct_names(self):
        good = tx("install", "1.0.0")[1]
        for folders in ([], ["Fixture/Sub"], ["Fixture\\Sub"], ["CON"], ["nul.lua"], ["Fixture", "fixture"], [".."], ["."],
                        ["Fixture."], ["a:b"], ["x\x01"], [""], "Fixture", [1], ["x" * (wa.LIMITS["name"] + 1)]):
            with self.subTest(folders=folders):
                self.assertTrue(wa.check_artifact_data({**good, "folders": folders}, "transaction_receipt"))
        self.assertEqual(wa.check_artifact_data({**good, "folders": ["Fixture", "Fixture_Options", "Ünïcode"]}, "transaction_receipt"), [])


if __name__ == "__main__":
    unittest.main()
