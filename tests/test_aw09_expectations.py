"""AW-09: places, contents and challenge states come from verifier-derived expectations, never from a bare claim.

* The environment scan must name exactly the four app folders derived from the recorded recipient.
* folder_hashes names installation-relative files in the folders its subject allows; protected and unknown folders
  never coincide with a managed one.
* Install, update and recovery need a non-empty (and, where it applies, changed) listing; empty never passes.
* A browser route is challenged when its claim or any verified artifact says so, and must record that state.
"""
import copy
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_aw09_evidence import changed  # noqa: E402
from test_aw09_gate import (BUILDER, PROTECTED, RECIPIENT, ROOTS, UNKNOWN, V1, V2, RunTest, artifact, br, case, codes,  # noqa: E402
                            dump, png, recipient_run, scan_artifact, sha, temporary, wa)

FRIEND = "C:\\Users\\friend"


def details(verdict, code, name=None):
    return " ".join(item.get("detail", "") for item in verdict["unmet"] if item["code"] == code and (name is None or item.get("case") == name))


class ScanRootTests(RunTest):  # finding 1, row (b)
    def scan_verdict(self, scan, receipt_change=None):
        root = temporary(self)
        receipt = recipient_run(root, scan=scan)
        if receipt_change:
            receipt_change(receipt)
        return self.gate(receipt, root)

    def assertContradicts(self, verdict, field):
        self.assertEqual(codes(verdict), {"evidence_contradicts_receipt", "environment_without_evidence"})
        self.assertIn(field, details(verdict, "evidence_contradicts_receipt"))

    def test_four_roots_aliased_to_one_folder_fail(self):
        for target in (ROOTS["app_local"], FRIEND + "\\empty", FRIEND + "\\AppData\\Local\\Kitguide"):
            with self.subTest(target=target):
                self.assertContradicts(self.scan_verdict(scan_artifact(roots={label: target for label in wa.ROOT_LABELS})), "roots")

    def test_swapped_nested_or_relocated_roots_fail(self):
        swapped = {**ROOTS, "app_local": ROOTS["local_addonwell"], "local_addonwell": ROOTS["app_local"]}
        nested = {**ROOTS, "roaming_addonwell": ROOTS["app_roaming"] + "\\Kitguide"}
        for roots in (swapped, nested, {**ROOTS, "app_roaming": FRIEND + "\\AppData\\Local\\io.addonwell.desktop"},
                      {**ROOTS, "local_addonwell": "C:\\Users\\builder\\AppData\\Local\\Kitguide"},
                      {**ROOTS, "app_roaming": FRIEND + "\\AppData\\Roaming\\IO~1"}):
            with self.subTest(roots=roots):
                self.assertContradicts(self.scan_verdict(scan_artifact(roots=roots)), "roots")

    def test_a_missing_or_extra_root_is_not_a_scan(self):
        missing = {key: value for key, value in ROOTS.items() if key != "roaming_addonwell"}
        for roots in (missing, {**ROOTS, "extra": FRIEND + "\\AppData\\Local\\Other"}):
            with self.subTest(roots=sorted(roots)):
                verdict = self.scan_verdict(scan_artifact(roots=roots))
                self.assertEqual(codes(verdict), {"evidence_content_invalid", "environment_without_evidence"})

    def test_equal_forms_of_the_derived_roots_pass(self):
        roots = {label: value.upper().replace("\\", "/") + "/" for label, value in ROOTS.items()}
        self.assertEqual(self.scan_verdict(scan_artifact(roots=roots))["gate"], "passed")

    def test_roots_derive_from_the_recorded_recipient_not_from_the_scan(self):
        aliased = {"roaming_data_path": RECIPIENT["local_data_path"]}  # receipt and scan agree, but local == roaming
        roots = {**ROOTS, "app_roaming": ROOTS["app_local"], "roaming_addonwell": ROOTS["local_addonwell"]}
        verdict = self.scan_verdict(scan_artifact(roots=roots, **aliased), lambda r: r["recipient"].update(aliased))
        self.assertIn("evidence_contradicts_receipt", codes(verdict))
        self.assertIn("roots", details(verdict, "evidence_contradicts_receipt"))
        moved = {"roaming_data_path": "E:\\Redirected\\friend\\Roaming"}  # a redirected roaming folder is fine when scanned
        roots = {**ROOTS, "app_roaming": "E:\\Redirected\\friend\\Roaming\\io.addonwell.desktop",
                 "roaming_addonwell": "E:\\Redirected\\friend\\Roaming\\Kitguide"}
        self.assertEqual(self.scan_verdict(scan_artifact(roots=roots, **moved), lambda r: r["recipient"].update(moved))["gate"], "passed")
        self.assertContradicts(self.scan_verdict(scan_artifact(**moved), lambda r: r["recipient"].update(moved)), "roots")

    def test_nested_data_paths_fail_even_when_receipt_scan_and_four_folders_agree(self):
        local = RECIPIENT["local_data_path"]
        for nested in ({"roaming_data_path": local + "\\Other"},
                       {"local_data_path": RECIPIENT["roaming_data_path"] + "\\Other",
                        "home_path": RECIPIENT["roaming_data_path"] + "\\Other\\io.addonwell.desktop"}):
            with self.subTest(nested=nested):
                identity = {**RECIPIENT, **nested}
                roots = {label: wa.ntpath.join(identity[key], name) for label, (key, name) in wa.ROOT_FOLDERS.items()}
                verdict = self.scan_verdict(scan_artifact(roots=roots, **nested), lambda r: r["recipient"].update(nested))
                self.assertEqual(verdict["gate"], "failed")
                self.assertIn("roots", details(verdict, "evidence_contradicts_receipt"))

    def test_the_home_must_be_the_app_folder_under_local_data(self):
        home = {"home_path": FRIEND + "\\AppData\\Local\\Elsewhere"}
        verdict = self.scan_verdict(scan_artifact(**home), lambda r: r["recipient"].update(home))
        self.assertContradicts(verdict, "home_path")

    def test_the_scan_records_roaming_data_and_the_identity_files_require_it(self):
        scan = scan_artifact()
        del scan["roaming_data_path"]
        self.assertEqual(codes(self.scan_verdict(scan)), {"evidence_content_invalid", "environment_without_evidence"})
        self.assertContradicts(self.scan_verdict(scan_artifact(roaming_data_path=FRIEND + "\\Roaming")), "roaming_data_path")
        receipt = self.mutated(lambda r: r["recipient"].pop("roaming_data_path"))
        self.assertEqual(wa.parse_receipt(dump(receipt))[0], "invalid")
        directory = Path(tempfile.mkdtemp(prefix="aw09-identity-"))
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        (directory / "builder.json").write_text(json.dumps({"schema": wa.IDENTITY_SCHEMA, **{k: v for k, v in BUILDER.items()
                                                                                            if k != "roaming_data_path"}}))
        with self.assertRaises(ValueError):
            wa.load_identity(directory / "builder.json")

    def test_a_recipient_roaming_folder_inside_a_builder_path_is_the_same_path(self):
        verdict = self.gate(self.mutated(lambda r: r["recipient"].update(roaming_data_path="C:\\Users\\builder\\AppData\\Roaming")))
        self.assertIn("same_path", codes(verdict))


class FolderSubjectTests(RunTest):  # finding 1 sibling, row (a3)
    def verdict(self, *changes):
        root = temporary(self)

        def change(steps):
            for item in changes:
                item(steps)
        return self.gate(recipient_run(root, change), root)

    def assertWrongSubject(self, verdict, name, text=""):
        self.assertEqual(verdict["gate"], "failed")
        self.assertIn("evidence_wrong_subject", codes(verdict, name))
        self.assertIn(text, details(verdict, "evidence_wrong_subject", name))

    def test_a_protected_folder_equal_to_the_managed_folder_fails(self):
        for managed in ({"Interface/AddOns/Fixture/Fixture.toc": sha("p")}, {"interface/addons/FIXTURE/notes.lua": sha("p")}):
            with self.subTest(managed=managed):
                verdict = self.verdict(changed("protected_content_survives", "folder_hashes", before=managed, after=managed))
                self.assertWrongSubject(verdict, "protected_content_survives", "interface/addons/fixture")

    def test_unknown_content_must_be_an_unmanaged_unprotected_addon_folder_plus_wtf(self):
        wtf = {"WTF/Recipient-settings.lua": sha("settings")}
        rows = (({**V1, **wtf}, "managed or protected"), ({**PROTECTED, **wtf}, "managed or protected"),
                ({"Interface/AddOns/RecipientUnknown/RecipientUnknown.toc": sha("u")}, "WTF settings"), (wtf, "WTF settings"),
                ({**UNKNOWN, "Cache/WDB/x.wdb": sha("c")}, "WTF settings"))
        for listing, text in rows:
            with self.subTest(listing=sorted(listing)):
                verdict = self.verdict(changed("unknown_content_survives", "folder_hashes", before=listing, after=listing))
                self.assertWrongSubject(verdict, "unknown_content_survives", text)

    def test_managed_listings_lie_in_addon_folders(self):
        for name in ("install", "packaged_interruption_recovery"):
            for after in ({**V1, "WTF/Config.wtf": sha("w")}, {"Interface/AddOns/main.lua": sha("x")}, {"Fonts/x.ttf": sha("f")}):
                with self.subTest(name=name, after=sorted(after)):
                    self.assertWrongSubject(self.verdict(changed(name, "folder_hashes", after=after)), name, "outside Interface/AddOns")

    def test_retained_copies_lie_in_addon_folders(self):
        verdict = self.verdict(changed("install", "transaction_receipt", retained={"WTF/Config.wtf": sha("w")}))
        self.assertWrongSubject(verdict, "install", "retained")

    def test_listing_names_are_installation_relative_files(self):
        for name in ("../Interface/AddOns/Fixture/main.lua", "Interface\\AddOns\\Fixture\\main.lua", "C:/Games/x.lua", "/Interface/x",
                     "Interface//AddOns/x", "Interface/AddOns/Fixture/main.lua:stream", "Interface/AddOns/Fixture/main.lua.", "./x"):
            with self.subTest(name=name):
                verdict = self.verdict(changed("install", "folder_hashes", after={name: sha("1")}))
                self.assertIn("evidence_content_invalid", codes(verdict, "install"))
        collide = {"Interface/AddOns/Fixture/main.lua": sha("1"), "interface/addons/fixture/MAIN.lua": sha("2")}
        self.assertIn("evidence_content_invalid", codes(self.verdict(changed("install", "folder_hashes", after=collide)), "install"))

    def test_device_names_and_control_characters_are_never_installation_files(self):  # F7
        bad = ("CON", "com1.txt", "nul.lua", "Aux.", "PRN", "lpt9.dat", "COM0", "CON .txt", "conin$", "CONOUT$.log", "COM\u00b9",
               "lpt\u00b3.x", "tab\there", "bell\x07", "esc\x1b.lua")
        for part in bad:
            for name in (f"Interface/AddOns/{part}/main.lua", f"Interface/AddOns/Fixture/{part}", f"{part}/AddOns/Fixture/x.lua"):
                with self.subTest(name=name):
                    self.assertFalse(wa.relative_file(name))
                    self.assertTrue(wa._hashes({name: sha("x")}, "$"))
        self.assertIn("evidence_content_invalid",
                      codes(self.verdict(changed("install", "folder_hashes", after={"Interface/AddOns/CON/main.lua": sha("1")})), "install"))
        for part in ("CONSOLE", "COM10", "LPT", "console.lua", "nullable.lua", "Auxiliary", "com1x.txt", "Ünïcode.lua", "COM\u00b4"):
            with self.subTest(part=part):
                self.assertTrue(wa.relative_file(f"Interface/AddOns/Fixture/{part}"))
                self.assertTrue(wa.relative_file(f"Interface/AddOns/{part}/main.lua"))
                self.assertTrue(wa.plain_name(part))

    def test_case_differences_alone_are_not_a_change(self):
        lower = {name.lower(): digest for name, digest in V1.items()}
        verdict = self.verdict(changed("update", "folder_hashes", after=lower))
        self.assertEqual(codes(verdict, "update"), {"fact_contradicts_evidence"})


class ContentTests(RunTest):  # finding 3, row (a3)
    def assertContradicts(self, change, name, fact, also=()):
        root = temporary(self)
        verdict = self.gate(recipient_run(root, change), root)
        self.assertEqual(codes(verdict, name), {"fact_contradicts_evidence", *also})
        self.assertIn(fact, details(verdict, "fact_contradicts_evidence", name))

    def test_install_needs_installed_files(self):
        # an empty listing also covers none of the folders the install wrote
        self.assertContradicts(changed("install", "folder_hashes", after={}), "install", "installed_version_matches",
                               ("evidence_transaction_mismatch",))
        self.assertContradicts(changed("install", "folder_hashes", before=V1, after=V1), "install", "installed_version_matches")

    def test_update_needs_changed_files_and_a_non_empty_retained_copy(self):
        self.assertContradicts(changed("update", "folder_hashes", after={}), "update", "updated_version_matches")
        self.assertContradicts(changed("update", "folder_hashes", after=V1), "update", "updated_version_matches")
        root = temporary(self)

        def nothing_before(steps):
            changed("update", "folder_hashes", before={})(steps)
            changed("update", "transaction_receipt", retained={})(steps)
        verdict = self.gate(recipient_run(root, nothing_before), root)
        self.assertEqual(codes(verdict, "update"), {"fact_contradicts_evidence"})
        self.assertIn("updated_version_matches", details(verdict, "fact_contradicts_evidence", "update"))
        self.assertIn("previous_files_retained", details(verdict, "fact_contradicts_evidence", "update"))

    def test_recovery_needs_recovered_files(self):
        self.assertContradicts(changed("packaged_interruption_recovery", "folder_hashes", after={}),
                               "packaged_interruption_recovery", "files_and_ownership_reconciled", ("evidence_transaction_mismatch",))

    def test_survival_needs_a_non_empty_identical_listing(self):
        for name, also in (("protected_content_survives", ()), ("unknown_content_survives", ("evidence_wrong_subject",))):
            with self.subTest(name=name):  # an empty unknown listing also names no unknown folder or WTF settings
                self.assertContradicts(changed(name, "folder_hashes", before={}, after={}), name, "bytes_unchanged", also)

    def test_the_complete_listings_pass(self):
        self.assertEqual(self.gate(self.complete)["gate"], "passed")
        root = temporary(self)
        reinstall = changed("install", "folder_hashes", before=V2, after=V1)  # a changed, non-empty listing is shown
        self.assertEqual(self.gate(recipient_run(root, reinstall), root)["gate"], "passed")


class ChallengeTests(RunTest):  # finding 4, row (e)
    def route(self, facts, status, evidence):
        root = temporary(self)

        def change(steps):
            steps["browser_route_chrome"] = list(evidence)
        receipt = recipient_run(root, change)
        case(receipt, "browser_route_chrome").update(status=status, facts=facts)
        return receipt, root

    def observation(self):
        return ("challenge_observation", artifact("challenge_observation", route="chrome", challenged=True, observed_at="2026-11-27T10:30:00Z"))

    def test_a_passed_or_limited_route_must_record_its_challenge_state(self):
        for name in wa.ROUTES:
            for status in ("passed", "limited"):
                with self.subTest(name=name, status=status):
                    def unrecorded(receipt):
                        case(receipt, name).update(status=status)
                        del case(receipt, name)["facts"]["challenged"]
                    receipt = self.mutated(unrecorded)
                    kind, _, errors = wa.parse_receipt(dump(receipt))
                    self.assertEqual(kind, "invalid")
                    self.assertIn("must record whether it was challenged", " ".join(errors))
        for status in ("failed", "not_run", "blocked"):
            receipt = self.mutated(lambda r: case(r, "browser_route_chrome").update(status=status, facts={}))
            self.assertEqual(wa.parse_receipt(dump(receipt))[0], "receipt")

    def test_a_challenged_download_receipt_needs_the_challenge_observation(self):
        evidence = (br("chrome", challenged=True, imported=False), ("screen_capture", png()))
        receipt, root = self.route({"challenged": False}, "limited", evidence)  # the review's case, with the now-required fact
        verdict = self.gate(receipt, root)
        self.assertEqual(codes(verdict), {"fact_contradicts_evidence", "case_missing_evidence_kind"})
        self.assertIn("challenge_observation", details(verdict, "case_missing_evidence_kind", "browser_route_chrome"))
        self.assertEqual(verdict["routes"]["browser_route_chrome"], {"status": "limited", "challenged": True, "supported": False})
        receipt, root = self.route({"challenged": True}, "limited", evidence)
        verdict = self.gate(receipt, root)
        self.assertEqual(codes(verdict), {"case_missing_evidence_kind"})
        self.assertEqual(verdict["routes"]["browser_route_chrome"]["challenged"], True)

    def test_a_challenged_route_with_its_observation_is_limited_and_does_not_block(self):
        evidence = (br("chrome", challenged=True, imported=False), self.observation(), ("screen_capture", png()))
        receipt, root = self.route({"challenged": True, "release_downloaded": False}, "limited", evidence)
        verdict = self.gate(receipt, root)
        self.assertEqual((verdict["gate"], verdict["routes"]["browser_route_chrome"]),
                         ("passed", {"status": "limited", "challenged": True, "supported": False}))

    def test_the_route_report_keeps_a_challenge_shown_only_by_artifacts(self):
        receipt, root = self.route({}, "failed", (self.observation(), ("screen_capture", png())))
        verdict = self.gate(receipt, root)
        self.assertEqual(verdict["gate"], "passed")  # an optional route that failed never blocks
        self.assertEqual(verdict["routes"]["browser_route_chrome"], {"status": "failed", "challenged": True, "supported": False})
        receipt, root = self.route({}, "not_run", ())
        self.assertIsNone(self.gate(receipt, root)["routes"]["browser_route_chrome"]["challenged"])

    def test_supported_needs_a_clean_verified_download_receipt(self):
        receipt, root = self.route({"challenged": False, "release_downloaded": True, "supported_route_observed": True}, "passed",
                                   (("screen_capture", png()),))
        verdict = self.gate(receipt, root)
        self.assertEqual(codes(verdict), {"case_missing_evidence_kind"})
        self.assertFalse(verdict["routes"]["browser_route_chrome"]["supported"])
        self.assertTrue(self.gate(self.complete)["routes"]["browser_route_chrome"]["supported"])

    def test_firefox_challenged_by_its_artifact_cannot_pass(self):
        root = temporary(self)
        verdict = self.gate(recipient_run(root, changed("browser_route_firefox", "browser_download_receipt", challenged=True)), root)
        self.assertEqual(codes(verdict, "browser_route_firefox"), {"fact_contradicts_evidence", "case_missing_evidence_kind"})
        self.assertEqual(verdict["routes"]["browser_route_firefox"], {"status": "passed", "challenged": True, "supported": False})


class DerivedNotClaimedTests(RunTest):  # finding 4 sibling: requirement sets never come from optional claims alone
    def test_claimed_facts_never_lower_the_evidence_requirement(self):
        for name, facts in (("manual_no_helper_route", {"helper_used": False, "zip_imported": True}),
                            ("cold_update_all_and_play", {"cold_start": True, "updates_completed_before_launch": True, "launched_once": True})):
            with self.subTest(name=name):
                verdict = self.gate(self.mutated(lambda r: case(r, name).update(evidence=[], facts=copy.deepcopy(facts))))
                self.assertTrue({"case_without_evidence", "case_missing_evidence_kind", "case_tier_below_minimum"} <= codes(verdict, name))

    def test_artifacts_override_the_claimed_helper_and_cold_start(self):
        for name, kind, field in (("manual_no_helper_route", "browser_download_receipt", {"helper_used": True}),
                                  ("cold_update_all_and_play", "launch_log", {"battle_net_running_at_start": True})):
            with self.subTest(name=name):
                root = temporary(self)
                self.assertEqual(codes(self.gate(recipient_run(root, changed(name, kind, **field)), root), name), {"fact_contradicts_evidence"})


if __name__ == "__main__":
    unittest.main()
