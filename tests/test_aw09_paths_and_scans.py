"""AW-09: different account/path checks, the shared game installation rule, evidence references, the inherited-state
scan and receipt assembly."""
from contextlib import redirect_stderr
import copy
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT / "tools"))
import windows_acceptance as wa  # noqa: E402
from test_aw09_gate import BUILDER, INSTALL, RUN_ID, RunTest, case, codes, dump  # noqa: E402


class WindowsPathTests(RunTest):  # row (f1)
    def test_equal_forms_overlap(self):
        for first, second in (("C:\\Users\\Friend", "c:/users/friend/"), ("C:\\Users\\friend", "C:\\\\Users\\\\friend\\\\"),
                              ("\\\\?\\C:\\Users\\friend", "C:\\Users\\friend"), ("\\\\?\\UNC\\srv\\share\\a", "\\\\srv\\share\\a"),
                              ("//srv/share/a", "\\\\SRV\\Share\\A"), ("\\\\srv\\share", "\\\\srv\\share\\x"), ("C:\\", "C:\\Users")):
            with self.subTest(first=first, second=second):
                self.assertTrue(wa.paths_overlap(first, second))

    def test_nesting_overlaps_in_either_direction(self):
        self.assertTrue(wa.paths_overlap("C:\\Users\\builder\\Friend data", "C:\\Users\\builder"))
        self.assertTrue(wa.paths_overlap("C:\\Users\\builder", "c:\\users\\BUILDER\\AppData\\Local\\io.addonwell.desktop"))

    def test_distinct_paths_do_not_overlap(self):
        for first, second in (("C:\\Users\\friend", "C:\\Users\\builder"), ("C:\\Users\\bob", "C:\\Users\\bobby"),
                              ("D:\\Users\\friend", "C:\\Users\\friend"), ("\\\\srv\\a\\x", "\\\\srv\\b\\x"),
                              ("\\\\?\\D:\\Friend", "C:\\Friend")):
            with self.subTest(first=first, second=second):
                self.assertFalse(wa.paths_overlap(first, second))

    def test_unverifiable_paths_count_as_the_same(self):
        for value in ("C:Users\\friend", "Users\\friend", "\\Users\\friend", "C:\\Users\\FRIEND~1", "C:\\Users\\x\\..\\friend",
                      "C:\\Users\\.\\friend", "C:\\Users\\friend.", "C:\\Users\\friend ", "\\\\.\\C:\\Users\\friend",
                      "\\??\\C:\\Users\\friend", "C:\\Users\\friend:stream", "\\\\srv", "\\\\?\\Volume{1}\\x", "", "C:\\a\x00b"):
            with self.subTest(value=value):
                self.assertIsNone(wa.windows_path_key(value))
                self.assertTrue(wa.paths_overlap(value, "E:\\Completely\\Elsewhere"))

    def test_device_names_make_a_path_unverifiable(self):  # F7 sibling: CON or NUL.txt is not a folder
        for value in ("D:\\Games\\CON\\_retail_", "D:\\nul.txt", "C:\\Users\\aux", "\\\\srv\\COM1\\x", "C:\\lpt\u00b9"):
            with self.subTest(value=value):
                self.assertIsNone(wa.windows_path_key(value))
        for value in ("D:\\Games\\CONSOLE\\_retail_", "D:\\COM10", "C:\\Users\\auxiliary"):
            with self.subTest(value=value):
                self.assertIsNotNone(wa.windows_path_key(value))
        verdict = self.gate(self.mutated(lambda r: r.update(installation_path="D:\\Games\\CON\\_retail_")))
        self.assertIn("installation_path_unverifiable", codes(verdict))

    def test_a_recipient_nested_in_the_builder_profile_is_the_same_path_and_caps_every_tier(self):
        receipt = self.mutated(lambda r: r["recipient"].update(home_path="C:\\Users\\builder\\Friend\\io.addonwell.desktop"))
        verdict = self.gate(receipt)
        self.assertIn("same_path", codes(verdict))
        self.assertNotIn("same_account", codes(verdict))
        self.assertEqual({row["effective_tier"] for row in verdict["cases"].values()}, {"engine_test"})
        self.assertEqual({item["case"] for item in verdict["unmet"] if item["code"] == "case_tier_below_minimum"}, set(wa.REQUIRED))

    def test_a_same_account_run_fails_and_caps_every_tier(self):
        same = lambda r: r.update(recipient={k: r["builder"][k] for k in wa.IDENTITY},  # noqa: E731
                                  comparison={"account_differs": False, "path_differs": False})
        verdict = self.gate(self.mutated(same))
        self.assertTrue({"same_account", "same_path", "case_tier_below_minimum"} <= codes(verdict))
        self.assertFalse(any(route["supported"] for route in verdict["routes"].values()))
        different_path = self.mutated(lambda r: r["recipient"].update(account_sha256=r["builder"]["account_sha256"]))
        self.assertEqual(codes(self.gate(different_path)) - {"case_tier_below_minimum"}, {"same_account", "evidence_contradicts_receipt", "environment_without_evidence"})

    def test_claimed_and_recomputed_comparisons_must_both_say_different(self):
        self.assertEqual(codes(self.gate(self.mutated(lambda r: r["comparison"].update(path_differs=False))))
                         - {"case_tier_below_minimum"}, {"same_path"})
        self.assertEqual(codes(self.gate(self.mutated(lambda r: r["comparison"].update(account_differs=False))))
                         - {"case_tier_below_minimum"}, {"same_account"})
        short = self.mutated(lambda r: r["recipient"].update(profile_path="C:\\Users\\FRIEND~1"))
        self.assertIn("same_path", codes(self.gate(short)))

    def test_account_digest_is_case_insensitive_and_redacted(self):
        sid = "S-1-5-21-1000-1000-1000-1002"
        self.assertEqual(wa.account_digest(sid), wa.account_digest(sid.lower() + " "))
        self.assertNotIn(sid, json.dumps(self.complete))

    def test_the_installation_is_recorded_provable_and_outside_the_builder_paths(self):
        for value, code in ((None, "installation_not_recorded"), ("D:\\Games\\WOW~1\\_retail_", "installation_path_unverifiable"),
                            ("C:\\Users\\builder\\Games\\_retail_", "installation_in_builder_paths"),
                            ("C:\\Users\\friend\\Games\\_retail_", "installation_in_recipient_paths"),
                            ("c:/users/friend/appdata/local/io.addonwell.desktop/game", "installation_in_recipient_paths"),
                            ("C:\\", "installation_in_builder_paths")):
            with self.subTest(value=value):
                verdict = self.gate(self.mutated(lambda r: r.update(installation_path=value)))
                self.assertIn(code, codes(verdict))
                self.assertIn("evidence_contradicts_receipt", codes(verdict))  # every record names the recorded installation
        same = self.mutated(lambda r: r.update(installation_path="d:/games/world of warcraft/_retail_/"))
        self.assertEqual(self.gate(same)["gate"], "passed")


class SharedInstallationTests(RunTest):  # row (f3)
    def shared(self, games, declared):
        return self.gate(self.mutated(lambda r: (r["builder"].update(game_installation_paths=games),
                                                 r.update(shared_game_install=declared))))

    def test_a_declared_computed_shared_installation_passes_and_is_reported(self):
        for games in ([INSTALL], ["d:/games/WORLD OF WARCRAFT/_retail_/"], ["D:\\Games\\World of Warcraft"],
                      [INSTALL + "\\Interface"], ["E:\\Other", "\\\\?\\D:\\Games\\World of Warcraft\\_retail_"]):
            with self.subTest(games=games):
                verdict = self.shared(games, True)
                self.assertEqual((verdict["gate"], verdict["unmet"]), ("passed", []))
                self.assertIs(verdict["shared_game_install"], True)
                self.assertEqual(verdict["installation_comparison"], {"installation_path": INSTALL, "builder_game_installation_paths": games,
                                                                      "overlapping": [g for g in games if g != "E:\\Other"]})
                self.assertTrue(all(row["effective_tier"] == row["tier"] for row in verdict["cases"].values()))  # never caps

    def test_an_undeclared_overlap_fails(self):
        for games in ([INSTALL], ["D:\\Games"], ["D:\\GAMES~1\\World of Warcraft"], ["Games\\World of Warcraft"]):
            with self.subTest(games=games):  # an unverifiable builder path cannot be proven separate: it overlaps
                verdict = self.shared(games, False)
                self.assertEqual(codes(verdict), {"undeclared_shared_installation"})
                self.assertIs(verdict["shared_game_install"], False)
                self.assertEqual(verdict["installation_comparison"]["overlapping"], games)
        self.assertEqual(self.shared(["D:\\GAMES~1\\World of Warcraft"], True)["gate"], "passed")

    def test_a_declared_share_that_does_not_overlap_contradicts_the_computation(self):
        for games in ([], ["C:\\Games\\World of Warcraft\\_retail_"], ["D:\\Games\\World of Warcraft\\_classic_"]):
            with self.subTest(games=games):
                verdict = self.shared(games, True)
                self.assertEqual(codes(verdict), {"shared_installation_contradicted"})
                self.assertIs(verdict["shared_game_install"], False)
        self.assertEqual(self.shared([], False)["gate"], "passed")  # [] records explicitly that the builder has none

    def test_a_missing_or_mistyped_flag_or_list_is_invalid(self):
        for change in (lambda r: r.pop("shared_game_install"), lambda r: r.update(shared_game_install=1),
                       lambda r: r["builder"].pop("game_installation_paths"), lambda r: r["builder"].update(game_installation_paths="D:\\Games"),
                       lambda r: r["builder"].update(game_installation_paths=[INSTALL] * (wa.GAME_PATHS_MAX + 1))):
            verdict = self.gate(self.mutated(change))
            self.assertEqual((verdict["valid"], codes(verdict)), (False, {"invalid_receipt"}))

    def test_sharing_never_relaxes_account_profile_isolation_or_location(self):
        def shared(receipt):
            receipt["builder"]["game_installation_paths"] = [INSTALL]
            receipt["shared_game_install"] = True
        for change, code in ((lambda r: r["recipient"].update(account_sha256=r["builder"]["account_sha256"]), "same_account"),
                             (lambda r: r["comparison"].update(path_differs=False), "same_path"),
                             (lambda r: r["environment"].update(credentials=["file:browser/local/Google/Chrome/User Data"]),
                              "credentials_present")):
            with self.subTest(code=code):
                self.assertIn(code, codes(self.gate(self.mutated(lambda r: (shared(r), change(r))))))
        inside = "C:\\Users\\builder\\Games\\_retail_"
        verdict = self.gate(self.mutated(lambda r: (shared(r), r["builder"].update(game_installation_paths=[inside]),
                                                    r.update(installation_path=inside))))
        self.assertIn("installation_in_builder_paths", codes(verdict))
        self.assertNotIn("undeclared_shared_installation", codes(verdict))


class EvidenceTests(RunTest):  # row (f2)
    def setUp(self):
        self.copy = Path(tempfile.mkdtemp(prefix="aw09-evidence-"))
        self.addCleanup(shutil.rmtree, self.copy, ignore_errors=True)
        shutil.copytree(self.root / "evidence", self.copy / "evidence")
        self.ref = copy.deepcopy(case(self.complete, "install")["evidence"][0])
        self.other = copy.deepcopy(case(self.complete, "update")["evidence"][0])

    def test_a_matching_regular_file_inside_the_root_passes(self):
        self.assertIsNone(wa.check_evidence(self.copy, self.ref, self.complete))
        self.assertEqual(wa.verify(dump(self.complete), str(self.copy))["evidence"], [])

    def test_hash_mismatch(self):
        (self.copy / self.ref["path"]).write_bytes(b"changed")
        self.assertEqual(wa.check_evidence(self.copy, self.ref), "evidence_sha256_mismatch")
        verdict = self.gate(self.complete, self.copy)
        self.assertEqual(verdict["unmet"][0], {"code": "evidence_sha256_mismatch", "case": "install",
                                               "detail": f"{self.ref['path']} (transaction_receipt)"})
        # folder_hashes + capture remain; they (and the listings that survived the install) name an unverified transaction
        self.assertEqual(codes(verdict), {"evidence_sha256_mismatch", "case_missing_evidence_kind", "evidence_transaction_mismatch"})

    def test_missing_file_directory_and_root(self):
        (self.copy / self.ref["path"]).unlink()
        self.assertEqual(wa.check_evidence(self.copy, self.ref), "evidence_missing")
        (self.copy / self.ref["path"]).mkdir()
        self.assertEqual(wa.check_evidence(self.copy, self.ref), "evidence_not_file")
        self.assertEqual(wa.check_evidence(self.copy / "absent", self.ref), "evidence_root_missing")
        self.assertEqual(wa.check_evidence(self.copy / self.other["path"], self.ref), "evidence_root_missing")
        verdict = self.gate(self.complete, self.copy / "absent")
        self.assertIn("evidence_root_missing", codes(verdict))
        self.assertEqual({row["effective_tier"] for row in verdict["cases"].values()}, {"fixture"})
        self.assertFalse(verdict["routes"]["browser_route_chrome"]["supported"])

    def test_links_never_count_even_when_the_hash_matches(self):
        outside = Path(tempfile.mkdtemp(prefix="aw09-outside-"))
        self.addCleanup(shutil.rmtree, outside, ignore_errors=True)
        target = self.copy / self.ref["path"]
        shutil.copyfile(target, outside / "install.json")
        target.unlink()
        try:
            os.symlink(outside / "install.json", target)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks are unavailable on this platform")
        self.assertEqual(wa.check_evidence(self.copy, self.ref), "evidence_link")
        shutil.move(str(self.copy / "evidence"), str(outside / "evidence"))
        os.symlink(outside / "evidence", self.copy / "evidence", target_is_directory=True)
        self.assertEqual(wa.check_evidence(self.copy, self.other), "evidence_link")

    def test_traversal_and_windows_forms_are_rejected_before_the_filesystem(self):
        for path in ("../evidence/install.txt", "evidence/../evidence/install.txt", "/etc/passwd", "C:/evidence/install.txt",
                     "C:evidence", "evidence\\install.txt", "\\\\srv\\share\\x", "//srv/share/x", "evidence/./install.txt",
                     "evidence/CON.txt", "evidence/nul", "evidence/install.txt.", "evidence/install.txt:stream",
                     "evidence//install.txt", "evidence/", "", ".hidden", "evidence/inst all.txt"):
            with self.subTest(path=path):
                self.assertEqual(wa.check_evidence(self.copy, {**self.ref, "path": path}), "evidence_path_invalid")
                receipt = self.mutated(lambda r: case(r, "install")["evidence"][0].update(path=path))
                self.assertEqual(wa.parse_receipt(dump(receipt))[0], "invalid")


class ScanTests(unittest.TestCase):  # rows (b), (c) collectors
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="aw09-scan-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.home, self.profile = self.root / "home", self.root / "profile"
        self.profile.mkdir()
        self.roots = {label: str(self.root / label) for label in wa.ROOT_LABELS} | {"app_local": str(self.home)}

    def test_record_roots_cover_all_four_app_folders(self):
        local, roaming = "C:\\Users\\friend\\AppData\\Local", "C:\\Users\\friend\\AppData\\Roaming"
        roots = wa.record_roots({"local_data_path": local, "roaming_data_path": roaming})
        self.assertEqual(roots, {"app_local": "C:\\Users\\friend\\AppData\\Local\\io.addonwell.desktop",
                                 "app_roaming": "C:\\Users\\friend\\AppData\\Roaming\\io.addonwell.desktop",
                                 "local_addonwell": "C:\\Users\\friend\\AppData\\Local\\Kitguide",
                                 "roaming_addonwell": "C:\\Users\\friend\\AppData\\Roaming\\Kitguide"})
        self.assertEqual(wa.record_roots({"local_data_path": "\\\\srv\\redirected\\friend", "roaming_data_path": roaming})["app_local"],
                         "\\\\srv\\redirected\\friend\\io.addonwell.desktop")  # redirected folders are derived, not assumed

    def test_record_roots_refuse_aliased_nested_or_unverifiable_locations(self):
        local = "C:\\Users\\friend\\AppData\\Local"
        for roaming in (local, "c:/users/FRIEND/appdata/local/", local + "\\io.addonwell.desktop", local + "\\Addonwell\\x",
                        "C:\\Users\\FRIEND~1\\AppData\\Roaming", "Roaming", "", None, []):
            with self.subTest(roaming=roaming):
                self.assertEqual(wa.record_roots({"local_data_path": local, "roaming_data_path": roaming}), {})
        self.assertEqual(wa.record_roots({"local_data_path": local}), {})
        self.assertEqual(wa.scan_inherited(wa.record_roots({"local_data_path": local, "roaming_data_path": local}), []),
                         sorted(f"file:{label}?unscanned" for label in wa.ROOT_LABELS))

    def test_record_roots_refuse_nested_data_paths_even_when_the_four_folders_differ(self):
        local, roaming = "C:\\Users\\friend\\AppData\\Local", "C:\\Users\\friend\\AppData\\Roaming"
        nested = [(local, local + "\\Other"), (roaming + "\\Other", roaming), (local, "c:\\users\\FRIEND\\AppData\\Local\\Other"),
                  (local, "C:/Users/friend/AppData/Local//Other/"), (local, "\\\\?\\C:\\Users\\friend\\AppData\\Local\\Other"),
                  ("\\\\?\\c:\\USERS\\friend\\appdata\\roaming\\x", roaming), ("\\\\srv\\share\\friend", "\\\\?\\UNC\\SRV\\share\\friend\\Roaming")]
        for first, second in nested:
            with self.subTest(local=first, roaming=second):
                derived = {wa.windows_path_key(wa.ntpath.join(base, name)) for base in (first, second) for name in (wa.APP_ID, wa.PRODUCT_INSTALL)}
                self.assertEqual(len(derived), 4)  # the four folders alone look separate; the bases are what overlap
                self.assertEqual(wa.record_roots({"local_data_path": first, "roaming_data_path": second}), {})
        for second in (local, "C:/USERS/friend/appdata/LOCAL/", "\\\\?\\c:\\users\\friend\\appdata\\local"):  # equal
            with self.subTest(roaming=second):
                self.assertEqual(wa.record_roots({"local_data_path": local, "roaming_data_path": second}), {})

    def test_record_roots_accept_the_normal_layout_under_one_profile(self):
        identity = {"profile_path": "C:\\Users\\x", "local_data_path": "C:\\Users\\x\\AppData\\Local",
                    "roaming_data_path": "C:\\Users\\x\\AppData\\Roaming", "home_path": "C:\\Users\\x\\AppData\\Local\\io.addonwell.desktop"}
        roots = wa.record_roots(identity)  # the profile contains both data paths and the home sits under local
        self.assertEqual(sorted(roots), sorted(wa.ROOT_LABELS))
        self.assertTrue(wa.same_path(roots["app_local"], identity["home_path"]))
        local = identity["local_data_path"]
        self.assertEqual(len(wa.record_roots({"local_data_path": local, "roaming_data_path": local + "Other"})), 4)  # a prefix, not a parent

    def test_any_pre_existing_entry_is_inherited_without_a_name_allowlist(self):
        self.assertEqual(wa.scan_inherited(self.roots, []), [])
        self.home.mkdir()
        self.assertEqual(wa.scan_inherited(self.roots, []), ["file:app_local"])  # the folder existing at all is inherited
        names = ("desktop-job.json", "update-job.json", "desktop-brief.json", "browser-preference.json", "waypoint-inbox.json",
                 "changes", "staging", "ai-scratch", "publisher-scratch", "summary-scratch", "notes.txt", "anything-new")
        for name in names:
            (self.home / name).mkdir() if "." not in name else (self.home / name).write_text("{}")
        self.assertEqual(wa.scan_inherited(self.roots, []), sorted(["file:app_local"] + [f"file:app_local/{n}" for n in names]))
        (self.root / "roaming_addonwell").write_text("not a folder")
        self.assertIn("file:roaming_addonwell", wa.scan_inherited(self.roots, []))

    def test_unscanned_unreadable_and_huge_folders_are_not_clean(self):
        self.assertEqual(wa.scan_inherited({}, []), sorted(f"file:{label}?unscanned" for label in wa.ROOT_LABELS))
        self.assertEqual(wa.scan_inherited(self.roots), ["file:temp?unscanned"])  # temp folders not given: not clean
        self.home.mkdir()
        for index in range(wa.SCAN_SHOWN + 7):
            (self.home / f"entry-{index:03}").write_text("x")
        found = wa.scan_inherited(self.roots, [])
        self.assertIn("file:app_local/+7 more", found)
        self.assertLessEqual(len(found), wa.LIMITS["list"])
        with patch.object(wa.os, "listdir", side_effect=PermissionError("denied")):
            self.assertEqual(wa.scan_inherited(self.roots, [str(self.root)]),
                             ["file:app_local", "file:app_local?unreadable", "file:temp?unreadable-0"])

    def test_a_leftover_addonwell_install_folder_is_inherited(self):
        # WAY-51: productName is Kitguide; a prior Addonwell install dir must still fail the clean gate.
        local = self.root / "Local"
        (local / "Kitguide").mkdir(parents=True)
        roots = {**self.roots, "local_addonwell": str(local / "Kitguide"), "roaming_addonwell": str(self.root / "Roaming" / "Kitguide")}
        self.assertEqual([n for n in wa.scan_inherited(roots, []) if n.startswith("file:legacy_")], [])
        leftover = local / "Addonwell"
        leftover.mkdir()
        (leftover / "uninstaller.exe").write_text("x")
        found = wa.scan_inherited(roots, [])
        self.assertIn("file:legacy_local_addonwell", found)
        self.assertIn("file:legacy_local_addonwell/uninstaller.exe", found)
        self.assertFalse(any(n.startswith("file:legacy_roaming_addonwell") for n in found))

    def test_a_root_whose_existence_cannot_be_determined_is_not_clean(self):
        real = os.lstat
        with patch.object(wa.os, "lstat", side_effect=lambda p: (_ for _ in ()).throw(PermissionError()) if str(p) == str(self.home) else real(p)):
            self.assertEqual(wa.scan_inherited(self.roots, []), ["file:app_local?unreadable"])


class AssemblyTests(RunTest):
    def setUp(self):
        self.builder, self.recipient = copy.deepcopy(self.complete["builder"]), copy.deepcopy(self.complete["recipient"])
        self.environment = copy.deepcopy(self.complete["environment"])

    def test_harness_receipts_validate_and_never_pass(self):
        observed = {name: copy.deepcopy({key: case(self.complete, name)[key] for key in ("evidence", "facts")})
                    | {"tier": "engine_test", "status": "passed"} for name in ("first_launch_empty", "install", "update")}
        receipt = wa.assemble_receipt("2026-11-27T10:15:00+00:00", RUN_ID, self.complete["build"], self.builder, self.recipient,
                                      self.environment, observed)
        self.assertEqual(wa.validate_receipt(receipt), [])
        self.assertEqual((receipt["provenance"], receipt["installation_path"]), ("harness_partial", None))
        self.assertEqual(receipt["comparison"], {"account_differs": True, "path_differs": True})
        self.assertIs(receipt["shared_game_install"], False)
        named = wa.assemble_receipt("2026-11-27T10:15:00Z", RUN_ID, self.complete["build"], self.builder, self.recipient,
                                    self.environment, {}, INSTALL, False)
        self.assertEqual((named["installation_path"], wa.validate_receipt(named)), (INSTALL, []))
        self.assertEqual(case(receipt, "cold_update_all_and_play"), {"id": "cold_update_all_and_play", "tier": "runtime",
                                                                      "status": "not_run", "evidence": [], "facts": {}})
        verdict = self.gate(receipt)
        self.assertTrue({"provenance_not_recipient_run", "installation_not_recorded"} <= codes(verdict))
        self.assertEqual(codes(verdict, "install"), {"case_tier_below_minimum", "evidence_contradicts_receipt",
                                                     "case_missing_evidence_kind"})
        lines = wa.checklist(receipt)
        self.assertEqual(len(lines), len(wa.CASES) + 2)
        self.assertTrue(any(line.startswith("[ ] cold_update_all_and_play (required) needs runtime with "
                                            "screen_recording + launch_log + transaction_receipt") for line in lines))
        self.assertTrue(lines[-1].startswith("[ ] provenance"))

    def test_same_account_assembly_records_it(self):
        receipt = wa.assemble_receipt("2026-11-27T10:15:00Z", RUN_ID, self.complete["build"], self.builder,
                                      {k: self.builder[k] for k in wa.IDENTITY}, self.environment, {})
        self.assertEqual(receipt["comparison"], {"account_differs": False, "path_differs": False})

    def test_builder_identity_files_are_strict_and_never_crash(self):
        directory = Path(tempfile.mkdtemp(prefix="aw09-identity-"))
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        path = directory / "builder.json"
        path.write_text(json.dumps({"schema": wa.IDENTITY_SCHEMA, **self.builder}), encoding="utf-8")
        self.assertEqual(wa.load_identity(path), self.builder)
        for broken in ({"schema": "other/1", **self.builder}, {"schema": wa.IDENTITY_SCHEMA, **self.builder, "sid": "S-1"},
                       {"schema": wa.IDENTITY_SCHEMA, **self.builder, "account_sha256": "S-1-5-21"},
                       {"schema": [], **self.builder}, {"schema": wa.IDENTITY_SCHEMA, **self.builder, "profile_path": {}}, [], None, "x",
                       {"schema": wa.IDENTITY_SCHEMA, **{k: self.builder[k] for k in wa.IDENTITY}},  # game paths never default to none
                       {"schema": wa.IDENTITY_SCHEMA, **self.builder, "game_installation_paths": None},
                       {"schema": wa.IDENTITY_SCHEMA, **self.builder, "game_installation_paths": ["D:\\Games", ""]}):
            path.write_text(json.dumps(broken), encoding="utf-8")
            with self.subTest(broken=broken), self.assertRaises(ValueError):
                wa.load_identity(path)
        for raw in (b"[" * 100000, b"\xff", b"{} {}"):
            path.write_bytes(raw)
            with self.assertRaises(ValueError):
                wa.load_identity(path)
        with self.assertRaises(ValueError):
            wa.load_identity(directory)

    @unittest.skipIf(os.name == "nt", "the harness refuses only off Windows")
    def test_the_recipient_harness_refuses_to_run_off_windows(self):
        import windows_recipient_acceptance
        with redirect_stderr(io.StringIO()) as err:
            self.assertEqual(windows_recipient_acceptance.main([]), 2)
        self.assertIn("only on Windows", err.getvalue())

    def test_the_harness_requires_explicit_builder_game_installations(self):
        import windows_recipient_acceptance as harness
        for paths, none in (([], False), (["D:\\Games\\WoW"], True)):
            with self.subTest(paths=paths, none=none), self.assertRaises(SystemExit):
                harness.game_installations(paths, none)
        self.assertEqual(harness.game_installations([], True), [])
        with patch.object(harness.os.path, "realpath", side_effect=lambda p: p), patch.object(harness.os.path, "isdir", return_value=True):
            self.assertEqual(harness.game_installations(["D:\\Games\\WoW"], False), ["D:\\Games\\WoW"])
            with self.assertRaises(SystemExit):
                harness.game_installations(["D:\\GAMES~1\\WoW"], False)
        with patch.object(harness.os.path, "realpath", side_effect=lambda p: p), self.assertRaises(SystemExit):
            harness.game_installations(["D:\\No such folder for aw09"], False)

    def test_the_harness_refuses_a_shared_flag_that_disagrees_with_the_overlap(self):
        import windows_recipient_acceptance as harness
        self.assertIs(harness.confirm_sharing(BUILDER, INSTALL, False), False)
        self.assertIs(harness.confirm_sharing(BUILDER, BUILDER["game_installation_paths"][0] + "\\WTF", True), True)
        for installation, flagged in ((INSTALL, True), (BUILDER["game_installation_paths"][0], False)):
            with self.subTest(installation=installation, flagged=flagged), self.assertRaises(SystemExit):
                harness.confirm_sharing(BUILDER, installation, flagged)

    def test_the_harness_writes_typed_run_bound_artifacts(self):
        import windows_recipient_acceptance as harness
        directory = Path(tempfile.mkdtemp(prefix="aw09-harness-"))
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        (directory / "evidence").mkdir()
        ref = harness.write_evidence(directory / "evidence", "engine-transcript.json", "engine_exchange", RUN_ID,
                                     {"exchanges": [{"requests": ['{"id": 1}'], "replies": ['{"id": 1, "ok": true}'], "exit": 0}]})
        self.assertEqual(ref["kind"], "engine_exchange")
        code, data, _ = wa.check_artifact(directory, ref, {"run_id": RUN_ID})
        self.assertEqual((code, data["run_id"]), (None, RUN_ID))
        self.assertEqual(wa.check_artifact(directory, ref, {"run_id": "f" * 32})[0], "evidence_run_mismatch")

    def test_docs_list_every_case_with_its_minimum_tier_and_kinds(self):
        text = (ROOT / "docs/WINDOWS-ACCEPTANCE.md").read_text(encoding="utf-8")
        for name, spec in wa.CASES.items():
            with self.subTest(name=name):
                self.assertRegex(text, rf"\| `{name}` \| `{spec.minimum}` \|")
        for kind in wa.KINDS:
            self.assertIn(f"`{kind}`", text)


if __name__ == "__main__":
    unittest.main()
