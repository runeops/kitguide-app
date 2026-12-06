"""AW-09: the structural pre-install scans. No pre-existing browser profile root, the remaining credential checks,
Codex by installed-package inventory, temp-folder runtimes, and the findings' round trip through the environment_scan
artifact. Temporary folders, synthetic inventory strings and a fake winreg only."""
import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT / "tools"))
import windows_acceptance as wa  # noqa: E402
from test_aw09_gate import RunTest, codes, recipient_run, scan_artifact, temporary  # noqa: E402
import schema_check  # noqa: E402

NONE = "\nCurrently stored credentials:\n\n* NONE *\n"


def denied(*paths):
    """An os.lstat/os.listdir stand-in that raises PermissionError for these paths and defers otherwise."""
    def wrap(real):
        return lambda p: (_ for _ in ()).throw(PermissionError(p)) if str(p) in {str(x) for x in paths} else real(p)
    return wrap


class Account(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="aw09-scan-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.local, self.roaming, self.profile = self.root / "Local", self.root / "Roaming", self.root / "Profile"
        for folder in (self.local, self.roaming, self.profile):
            folder.mkdir()

    def credentials(self, env=None, store=NONE):
        return wa.scan_credentials(env or {}, str(self.profile), store, str(self.local), str(self.roaming))


class BrowserRootTests(Account):  # row (b): no pre-existing browser profile data
    ROOTS = (("roaming", "Mozilla/Firefox"), ("local", "Mozilla/Firefox"), ("roaming", "LibreWolf"), ("roaming", "Waterfox"),
             ("roaming", "Opera Software"), ("local", "Google/Chrome/User Data"), ("local", "Google/Chrome Beta/User Data"),
             ("local", "Google/Chrome SxS/User Data"), ("local", "Microsoft/Edge/User Data"), ("local", "Microsoft/Edge Dev/User Data"),
             ("local", "BraveSoftware/Brave-Browser/User Data"), ("local", "BraveSoftware/Brave-Browser-Nightly/User Data"),
             ("local", "Chromium/User Data"), ("local", "Vivaldi/User Data"))

    def base(self, scope):
        return self.local if scope == "local" else self.roaming

    def test_an_account_with_no_browser_root_is_clean_even_beside_unrelated_vendor_folders(self):
        self.assertEqual(self.credentials(), [])
        for folder in ("Google/Update", "Google/Chrome/Application", "Microsoft/Windows", "Microsoft/EdgeUpdate", "Mozilla/Extensions",
                       "BraveSoftware/Update"):
            (self.local / folder).mkdir(parents=True)
        (self.roaming / "Mozilla").mkdir()
        self.assertEqual(self.credentials(), [])

    def test_any_root_existing_at_all_is_a_finding(self):
        for scope, rel in self.ROOTS:
            with self.subTest(root=rel, scope=scope):
                node = self.base(scope) / rel
                node.mkdir(parents=True)  # even empty: nothing inside is opened or needed
                self.assertEqual(self.credentials(), [f"file:browser/{scope}/{rel}"])
                shutil.rmtree(self.base(scope) / rel.split("/")[0])

    def test_a_file_or_link_at_a_root_is_a_finding(self):
        (self.roaming / "Waterfox").write_text("not a folder")
        self.assertEqual(self.credentials(), ["file:browser/roaming/Waterfox"])
        (self.roaming / "Waterfox").unlink()
        elsewhere = self.root / "Elsewhere"
        (elsewhere / "Chrome" / "User Data").mkdir(parents=True)
        try:
            os.symlink(self.root / "missing", self.roaming / "Opera Software", target_is_directory=True)  # dangling: not absent
            (self.local / "Vivaldi").mkdir()
            os.symlink(elsewhere / "Chrome" / "User Data", self.local / "Vivaldi" / "User Data", target_is_directory=True)
            os.symlink(elsewhere, self.local / "Google", target_is_directory=True)  # a linked vendor folder is followed
        except (OSError, NotImplementedError):
            self.skipTest("symlinks are unavailable on this platform")
        self.assertEqual(self.credentials(), ["file:browser/local/Google/Chrome/User Data", "file:browser/local/Vivaldi/User Data",
                                              "file:browser/roaming/Opera Software"])

    def test_a_root_whose_existence_cannot_be_determined_is_a_finding(self):
        firefox = self.roaming / "Mozilla" / "Firefox"
        with patch.object(wa.os, "lstat", side_effect=denied(firefox)(os.lstat)):
            self.assertEqual(self.credentials(), ["file:browser/roaming/Mozilla/Firefox?unreadable"])
        (self.local / "Google").mkdir()
        with patch.object(wa.os, "listdir", side_effect=denied(self.local / "Google")(os.listdir)):
            self.assertEqual(self.credentials(), ["file:browser/local/Google?unreadable"])

    def test_roots_derive_from_the_recorded_local_and_roaming_paths_and_nothing_inside_is_opened(self):
        (self.local / "Microsoft" / "Edge" / "User Data" / "Default").mkdir(parents=True)
        (self.local / "Microsoft" / "Edge" / "User Data" / "Default" / "Login Data").write_text("secret")
        with patch("builtins.open", side_effect=AssertionError("a browser file was opened")):
            found = wa.scan_browser_roots(str(self.local), str(self.roaming))
        self.assertEqual(found, {"file:browser/local/Microsoft/Edge/User Data"})
        self.assertEqual(wa.scan_browser_roots(str(self.root / "Other"), str(self.roaming)), set())  # another account's data
        self.assertEqual(wa.scan_browser_roots(None, str(self.roaming)), {"file:browser?unscanned"})


class CredentialTests(Account):  # row (b): the remaining credential checks; unknown is never clean
    def test_unknown_environment_names_and_credential_files(self):
        clean = {"Path": "x", "PATHEXT": ".EXE", "USERNAME": "friend", "SESSIONNAME": "Console", "=C:": "C:\\", "windir": "C:\\Windows"}
        self.assertEqual(self.credentials(clean), [])
        env = {**clean, "github_token": "secret-value", "CURSEFORGE_KEY": "v", "OEM_THING": "v"}
        (self.profile / ".git-credentials").write_text("x")
        (self.profile / ".config" / "gh").mkdir(parents=True)
        (self.roaming / "GitHub CLI").mkdir()
        found = self.credentials(env)
        self.assertEqual(found, ["env:CURSEFORGE_KEY", "env:GITHUB_TOKEN", "env:OEM_THING", "file:profile/.config/gh",
                                 "file:profile/.git-credentials", "file:roaming/GitHub CLI"])
        self.assertNotIn("secret-value", json.dumps(found))
        with patch.object(wa.os, "lstat", side_effect=denied(self.profile / ".ssh")(os.lstat)):
            self.assertIn("file:profile/.ssh?unreadable", self.credentials(clean))
        self.assertEqual(wa.scan_credentials(clean, None, None), ["file:browser?unscanned", "file:credential_manager?unread",
                                                                  "file:profile?unscanned", "file:windows_vault?unscanned"])

    def test_credential_manager_is_empty_only_as_a_header_and_none(self):
        for output in (NONE, "\r\nGespeicherte Anmeldeinformationen:\r\n\r\n* NONE *\r\n"):
            self.assertEqual(wa.credential_manager(output), set())
        for output in ("Currently stored credentials:\n\n    Target: git:https://github.com\n    Type: Generic\n",
                       "Currently stored credentials:\n* NONE *\nTarget: x\n", "* NONE *", "", "Keine Einträge.\n"):
            with self.subTest(output=output):
                self.assertEqual(wa.credential_manager(output), {"file:credential_manager"})
        self.assertEqual(wa.credential_manager(None), {"file:credential_manager?unread"})

    def test_windows_vault_web_credentials(self):
        vault = self.local / "Microsoft" / "Vault" / "4BF4C442-9B8A-41A0-B380-DD4A704DDB28"
        vault.mkdir(parents=True)
        (vault / "Policy.vpol").write_bytes(b"x")
        (vault.parent / "stray.txt").write_text("x")
        self.assertEqual(self.credentials(), [])
        (vault / "ABCDEF.vcrd").write_bytes(b"x")
        self.assertEqual(self.credentials(), ["file:windows_vault/local=1"])
        with patch.object(wa.os, "listdir", side_effect=denied(vault)(os.listdir)):
            self.assertEqual(self.credentials(), ["file:windows_vault/local?unreadable"])

    def test_a_vcrd_directly_in_the_vault_or_one_level_down_counts(self):  # F4
        for scope, base in (("local", self.local), ("roaming", self.roaming)):
            with self.subTest(scope=scope):
                vault = base / "Microsoft" / "Vault"
                vault.mkdir(parents=True)
                self.assertEqual(self.credentials(), [])  # an empty vault is clean
                (vault / "Direct.VCRD").write_bytes(b"x")
                self.assertEqual(self.credentials(), [f"file:windows_vault/{scope}=1"])
                (vault / "4BF4C442-9B8A-41A0-B380-DD4A704DDB28").mkdir()
                (vault / "4BF4C442-9B8A-41A0-B380-DD4A704DDB28" / "Nested.vcrd").write_bytes(b"x")
                self.assertEqual(self.credentials(), [f"file:windows_vault/{scope}=2"])
                (vault / "Direct.VCRD").unlink()
                self.assertEqual(self.credentials(), [f"file:windows_vault/{scope}=1"])  # nested alone is found
                shutil.rmtree(base / "Microsoft")
        self.assertEqual(self.credentials(), [])  # no vault at all is clean


def symlink(test, target, link):
    try:
        os.symlink(target, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        test.skipTest("symlinks are unavailable on this platform")


class LinkedLocationTests(Account):  # F6: a dangling link or a file where a scanned folder belongs is never clean
    def test_entries_tell_absent_from_dangling_and_from_a_file(self):
        self.assertEqual(wa._entries(str(self.root / "absent")), ([], None))
        self.assertEqual(wa._entries(str(self.root / "absent" / "deeper")), ([], None))
        symlink(self, self.root / "missing", self.root / "dangling")
        self.assertEqual(wa._entries(str(self.root / "dangling")), ([], "unreadable"))
        self.assertEqual(wa._entries(str(self.root / "dangling" / "child")), ([], "unreadable"))  # under a link that cannot be followed
        (self.root / "file").write_text("x")
        self.assertEqual(wa._entries(str(self.root / "file")), ([], "not-a-folder"))
        self.assertEqual(wa._entries(str(self.root / "file"), file_ok=True), ([], None))
        symlink(self, self.root / "file", self.root / "file-link")
        self.assertEqual(wa._entries(str(self.root / "file-link"), file_ok=True), ([], "not-a-folder"))
        with patch.object(wa.os, "listdir", side_effect=ValueError("embedded null byte")):
            self.assertEqual(wa._entries(str(self.root)), ([], "unreadable"))

    def test_a_dangling_vault_or_vault_folder_is_unreadable(self):
        (self.local / "Microsoft").mkdir()
        symlink(self, self.root / "missing", self.local / "Microsoft" / "Vault")
        self.assertEqual(self.credentials(), ["file:windows_vault/local?unreadable"])
        (self.local / "Microsoft" / "Vault").unlink()
        (self.local / "Microsoft" / "Vault").mkdir()
        symlink(self, self.root / "missing", self.local / "Microsoft" / "Vault" / "4BF4C442")
        self.assertEqual(self.credentials(), ["file:windows_vault/local?unreadable"])
        (self.local / "Microsoft" / "Vault" / "4BF4C442").unlink()
        self.assertEqual(self.credentials(), [])
        (self.local / "Microsoft" / "Vault").rmdir()
        (self.local / "Microsoft" / "Vault").write_text("not a folder")
        self.assertEqual(self.credentials(), ["file:windows_vault/local?not-a-folder"])
        shutil.rmtree(self.local / "Microsoft")
        (self.local / "Microsoft").write_text("not a folder")  # nothing can be under a file: only the Edge* parent is flagged
        self.assertEqual(self.credentials(), ["file:browser/local/Microsoft?not-a-folder"])

    def test_a_dangling_or_file_wildcard_parent_is_not_clean(self):
        symlink(self, self.root / "missing", self.local / "Google")
        self.assertEqual(self.credentials(), ["file:browser/local/Google?unreadable"])
        (self.local / "Google").unlink()
        (self.local / "Google").write_text("not a folder")
        self.assertEqual(self.credentials(), ["file:browser/local/Google?not-a-folder"])

    def test_a_location_under_a_dangling_ancestor_is_unreadable(self):
        symlink(self, self.root / "missing", self.roaming / "Mozilla")
        self.assertEqual(self.credentials(), ["file:browser/roaming/Mozilla/Firefox?unreadable"])
        self.assertIsNone(wa._exists(str(self.roaming / "Mozilla" / "Firefox")))
        self.assertIs(wa._exists(str(self.roaming / "Absent" / "Deeper" / "Firefox")), False)
        (self.roaming / "Mozilla").unlink()
        symlink(self, self.root / "missing", self.profile / ".config")  # two levels above .config/git/credentials
        self.assertEqual(self.credentials(), ["file:profile/.config/gh?unreadable", "file:profile/.config/git/credentials?unreadable"])
        (self.profile / ".config").unlink()
        (self.profile / ".config").write_text("a file: nothing can be under it")
        self.assertEqual(self.credentials(), [])
        self.assertIs(wa._exists(str(self.profile / ".config" / "git" / "credentials")), False)

    def test_path_and_temp_entries_that_are_dangling_or_files_are_findings(self):
        symlink(self, self.root / "missing", self.root / "dangling")
        (self.root / "file").write_text("x")
        scan = lambda paths: wa.scan_codex({}, str(self.profile), str(self.roaming), path_values=[paths], inventories=None)  # noqa: E731
        found = scan(os.pathsep.join([str(self.root / "dangling"), str(self.root / "file"), str(self.root / "absent")]))
        self.assertIn("path:?unreadable-0", found)
        self.assertIn("path:?not-a-folder-1", found)
        self.assertFalse([item for item in found if item.startswith("path:") and item.endswith("-2")])  # a stale entry is absent
        roots = {label: str(self.root / "absent" / label) for label in wa.ROOT_LABELS}
        self.assertEqual(wa.scan_inherited(roots, [str(self.root / "dangling"), str(self.root / "file"), str(self.root / "absent")]),
                         ["file:temp?not-a-folder-1", "file:temp?unreadable-0"])


APPX = json.dumps([{"Name": "Microsoft.WindowsCalculator", "PackageFamilyName": "Microsoft.WindowsCalculator_8wekyb3d8bbwe",
                    "InstallLocation": "C:\\Program Files\\WindowsApps\\Microsoft.WindowsCalculator_11.0_x64__8wekyb3d8bbwe"}])
CODEX_APPX = json.dumps([{"Name": "OpenAI.Codex", "PackageFamilyName": "OpenAI.Codex_2p2nqsd0c76g0",
                          "InstallLocation": "C:\\Program Files\\WindowsApps\\OpenAI.Codex_1.0.0.0_x64__2p2nqsd0c76g0"}])
PACKAGES = json.dumps([{"Name": "7-Zip 24.08 (x64)", "ProviderName": "msi", "Source": None, "FullPath": None}])
WINGET = ("\r-\r\\\r|\r/\r                                                                    \r"
          "Name                 Id                       Version   Source\n"
          "----------------------------------------------------------------\n"
          "7-Zip 24.08 (x64)    7zip.7zip                24.08     winget\n"
          "Microsoft Edge       Microsoft.Edge           131.0     winget\n")


def inventories(**changes):
    clean = {"appx-user": APPX, "appx-allusers": APPX, "uninstall": {hive: [("{1111}", {"DisplayName": "Some Tool"})] for hive in wa.UNINSTALL_HIVES},
             "get-package": PACKAGES, "winget": WINGET}
    return {**clean, **{key.replace("_", "-"): value for key, value in changes.items()}}


class CodexInventoryTests(Account):  # row (c)
    def scan(self, env=None, path_values=("",), **changes):
        return wa.scan_codex(env or {}, str(self.profile), str(self.roaming), list(path_values), inventories(**changes), ";")

    def test_clean_inventories_are_clean(self):
        self.assertEqual(self.scan(), [])
        self.assertEqual(wa.absent_inventories(inventories()), [])

    def test_codex_in_each_inventory_is_a_finding(self):
        rows = {"appx_user": (CODEX_APPX, "pkg:appx-user/OpenAI.Codex"), "appx_allusers": (CODEX_APPX, "pkg:appx-allusers/OpenAI.Codex"),
                "get_package": (json.dumps([{"Name": "Codex CLI", "ProviderName": "Programs"}]), "pkg:get-package/Codex CLI"),
                "winget": (WINGET + "Codex                OpenAI.Codex             0.5.0     winget\n",
                           "pkg:winget/Codex OpenAI.Codex 0.5.0 winget")}
        for label, (output, finding) in rows.items():
            with self.subTest(label=label):
                self.assertEqual(self.scan(**{label: output}), [finding])
        located = json.dumps([{"Name": "Tool", "PackageFamilyName": "Vendor.Tool_x", "InstallLocation": "D:\\Apps\\codex\\tool"}])
        self.assertEqual(self.scan(appx_user=located), ["pkg:appx-user/D:\\Apps\\codex\\tool"])  # any recorded field
        lookalike = json.dumps([{"Name": "Codexian.Labs", "PackageFamilyName": "Codexian.Labs_x", "InstallLocation": None}])
        self.assertEqual(self.scan(appx_user=lookalike), [])  # codex only as a word

    def test_a_missing_or_failed_inventory_is_a_finding(self):
        for label in wa.INVENTORIES:
            if label == "uninstall":
                continue
            with self.subTest(label=label):
                self.assertEqual(self.scan(**{label.replace("-", "_"): None}), [f"pkg:{label}?unread"])
                trimmed = {k: v for k, v in inventories().items() if k != label}
                self.assertEqual(wa.scan_codex({}, str(self.profile), str(self.roaming), [""], trimmed), [f"pkg:{label}?unread"])
        self.assertEqual(len(wa.scan_codex({}, str(self.profile), str(self.roaming), [""], None)), len(wa.INVENTORIES))  # four pkg:?unread + reg:uninstall?unscanned

    def test_an_unparseable_inventory_is_a_finding(self):
        for raw in ("", "{not json", json.dumps({"Name": "x"}), json.dumps([["x"]]), json.dumps([{"Name": 1.5}]),
                    json.dumps([{"Name": {"x": "codex"}}]), '[{"Name": "a", "Name": "b"}]', "[NaN]"):
            for label in ("appx_user", "appx_allusers", "get_package"):
                with self.subTest(raw=raw, label=label):
                    self.assertEqual(self.scan(**{label: raw}), [f"pkg:{label.replace('_', '-')}?unparseable"])
        for raw in ("", "No installed package found matching input criteria.", "-----------\n7zip 1.0\n", "Name Id\n7zip 1.0\n"):
            with self.subTest(winget=raw):
                self.assertEqual(self.scan(winget=raw), ["pkg:winget?unparseable"])

    def test_an_empty_appx_inventory_was_not_really_read(self):
        self.assertEqual(self.scan(appx_user="[]"), ["pkg:appx-user?empty"])
        self.assertEqual(self.scan(appx_allusers="[]"), ["pkg:appx-allusers?empty"])
        self.assertEqual(self.scan(get_package="[]"), [])

    def test_json_rows_without_their_identity_field_are_unparseable(self):
        calculator = json.loads(APPX)[0]
        blank_appx = ([{}], [{"Name": ""}], [{"Name": None}], [{"Name": "  "}], [{"Name": " ", "PackageFamilyName": "\t"}],
                      [{"InstallLocation": "C:\\Apps\\Tool"}], [calculator, {}], [calculator, {"Name": None, "PackageFamilyName": ""}],
                      [{"Publisher": "OpenAI"}])
        for rows in blank_appx:
            for label in ("appx_user", "appx_allusers"):
                with self.subTest(rows=rows, label=label):
                    self.assertEqual(self.scan(**{label: json.dumps(rows)}), [f"pkg:{label.replace('_', '-')}?unparseable"])
                    self.assertEqual(wa.read_inventory(label.replace("_", "-"), json.dumps(rows)), ("unparseable", []))
        for rows in ([{}], [{"Name": ""}], [{"Name": None, "ProviderName": "msi"}], [{"Name": "  "}],
                     [{"ProviderName": "Programs", "FullPath": "C:\\Tools\\x.exe"}], [json.loads(PACKAGES)[0], {"Source": None}]):
            with self.subTest(get_package=rows):
                self.assertEqual(self.scan(get_package=json.dumps(rows)), ["pkg:get-package?unparseable"])

    def test_json_rows_are_matched_on_their_known_fields(self):
        family_only = json.dumps([{"Name": None, "PackageFamilyName": "Vendor.Tool_x", "InstallLocation": None}])
        self.assertEqual(wa.read_inventory("appx-user", family_only), ("read", [["Vendor.Tool_x"]]))
        self.assertEqual(self.scan(appx_user=family_only), [])
        codex_family = json.dumps([{"Name": "", "PackageFamilyName": "OpenAI.Codex_2p2nqsd0c76g0"}])
        self.assertEqual(self.scan(appx_user=codex_family), ["pkg:appx-user/OpenAI.Codex_2p2nqsd0c76g0"])
        self.assertEqual(self.scan(get_package=json.dumps([{"Name": "Tool", "FullPath": "D:\\codex\\tool.exe"}])),
                         ["pkg:get-package/D:\\codex\\tool.exe"])

    def test_an_empty_but_well_formed_get_package_or_winget_inventory_is_read(self):
        self.assertEqual(wa.read_inventory("get-package", "[]"), ("read", []))
        self.assertEqual(wa.read_inventory("appx-user", "[]"), ("empty", []))
        header = "Name                 Id                       Version   Source\n" + "-" * 64
        for table in (header, header + "\n", header + "\n\n"):
            with self.subTest(table=table):
                self.assertEqual(wa.read_inventory("winget", table), ("read", []))
                self.assertEqual(self.scan(winget=table), [])

    def test_winget_data_rows_without_a_name_or_id_are_unparseable(self):
        header = "Name                 Id                       Version   Source\n" + "-" * 64 + "\n"
        row = "7-Zip 24.08 (x64)    7zip.7zip                24.08     winget\n"
        for table in (header + "   \n", header + "\t\n", header + "\n" + row, header + row + "  \n" + row, header + "...   ---\n",
                      header + row + "   "):
            with self.subTest(table=table):
                self.assertEqual(self.scan(winget=table), ["pkg:winget?unparseable"])

    def test_uninstall_entries_need_a_subkey_name_and_a_values_map(self):
        clean = inventories()["uninstall"]
        for rows in ([("", {"DisplayName": "Tool"})], [("   ", {})], [(None, {})], [(1, {})], [("{1}",)], [("{1}", {}, "x")],
                     ["{1}"], [{"name": "{1}"}], [("{1}", "Codex")], [("{1}", ["Codex"])], [("{1}", {"DisplayName": 1})],
                     [("{1}", {"DisplayName": "Tool"}), ("", None)], "{1}", {"{1}": {}}):
            with self.subTest(rows=rows):
                self.assertEqual(self.scan(uninstall={**clean, "HKCU": rows}), ["reg:HKCU?unparseable"])
        self.assertEqual(self.scan(uninstall={**clean, "HKCU": [("{1}", {})], "HKLM": []}), [])  # the subkey name alone is identity
        self.assertEqual(self.scan(uninstall={**clean, "HKCU": [["{4}", None]]}), ["reg:HKCU/{4}?unreadable"])

    def test_an_absent_command_is_recorded_not_found_but_absent_appx_is_unknown(self):
        found = self.scan(get_package=wa.ABSENT, winget=wa.ABSENT)
        self.assertEqual(found, [])
        self.assertEqual(wa.absent_inventories(inventories(get_package=wa.ABSENT, winget=wa.ABSENT)), ["get-package", "winget"])
        self.assertEqual(self.scan(appx_user=wa.ABSENT, appx_allusers=wa.ABSENT), ["pkg:appx-allusers?unread", "pkg:appx-user?unread"])
        self.assertEqual(wa.absent_inventories(inventories(appx_user=wa.ABSENT)), [])

    def test_the_non_elevated_all_users_appx_inventory_is_a_finding(self):
        self.assertEqual(self.scan(appx_allusers=None), ["pkg:appx-allusers?unread"])

    def test_uninstall_keys_name_codex_as_a_word_and_unreadable_hives_are_findings(self):
        clean = inventories()["uninstall"]
        for field, value in (("DisplayName", "Codex CLI"), ("DisplayIcon", "C:\\Tools\\CODEX\\codex.exe,0"),
                             ("InstallLocation", "D:\\Apps\\OpenAI Codex\\")):
            with self.subTest(field=field):
                self.assertEqual(self.scan(uninstall={**clean, "HKCU": [("{2222}", {field: value})]}), ["reg:HKCU/{2222}"])
        self.assertEqual(self.scan(uninstall={**clean, "HKLM-WOW6432Node": [("OpenAI.Codex", {})]}), ["reg:HKLM-WOW6432Node/OpenAI.Codex"])
        self.assertEqual(self.scan(uninstall={**clean, "HKCU": [("{3}", {"DisplayName": "Codexian Suite"})]}), [])
        self.assertEqual(self.scan(uninstall={**clean, "HKLM": None}), ["reg:HKLM?unreadable"])
        self.assertEqual(self.scan(uninstall={**clean, "HKCU": [("{3333}", None)]}), ["reg:HKCU/{3333}?unreadable"])
        self.assertEqual(self.scan(uninstall={"HKLM": []}), ["reg:HKCU?unscanned", "reg:HKLM-WOW6432Node?unscanned"])
        self.assertEqual(self.scan(uninstall=None), ["reg:uninstall?unscanned"])

    def test_codex_on_any_path_scope(self):
        user, system = self.root / "user bin", self.root / "system bin"
        for folder in (user, system):
            folder.mkdir()
        self.assertEqual(self.scan(path_values=[f'"{user}";{self.root / "absent"}', str(system)]), [])
        (user / "codex.cmd").write_text("@echo off")
        (system / "CODEX.PS1").write_text("x")
        (system / "codex-x86_64-pc-windows-msvc.exe").write_bytes(b"MZ")
        (system / "codexian.txt").write_text("not codex")
        self.assertEqual(self.scan(path_values=[str(user), "", str(system)]),
                         ["path:CODEX.PS1", "path:codex-x86_64-pc-windows-msvc.exe", "path:codex.cmd"])
        self.assertEqual(self.scan(path_values=["", None]), ["path:?unreadable-scope-1"])
        self.assertEqual(self.scan(path_values=["%LOCALAPPDATA%\\Programs\\bin;bin"]), ["path:?relative-1", "path:?unexpanded-0"])
        with patch.object(wa.os, "listdir", side_effect=PermissionError("denied")):
            self.assertEqual(self.scan(path_values=[str(self.root)]), ["path:?unreadable-0"])

    def test_cheap_presence_checks_env_profile_codex_home_and_npm(self):
        home = self.root / "codex-home"
        self.assertEqual(self.scan({"codex_home": str(home), "OPENAI_BASE_URL": "x"}), ["env:CODEX_HOME", "env:OPENAI_BASE_URL"])
        home.mkdir()
        self.assertEqual(self.scan({"CODEX_HOME": str(home)}), ["env:CODEX_HOME", "file:codex_home"])
        (self.profile / ".codex").mkdir()
        npm = self.roaming / "npm" / "node_modules" / "@openai" / "codex"
        npm.mkdir(parents=True)
        self.assertEqual(self.scan(), ["file:npm/@openai/codex", "file:profile/.codex"])
        shutil.rmtree(self.roaming / "npm")
        prefix = self.root / "prefix"
        (prefix / "node_modules" / "@openai" / "codex").mkdir(parents=True)
        self.assertEqual(self.scan({"npm_config_prefix": str(prefix)}), ["file:npm/@openai/codex", "file:profile/.codex"])
        with patch.object(wa.os, "lstat", side_effect=denied(self.profile / ".codex")(os.lstat)):
            self.assertEqual(self.scan(), ["file:profile/.codex?unreadable"])
        self.assertEqual(wa.scan_codex({}, None, None, [""], inventories()), ["file:npm?unscanned", "file:profile?unscanned"])


class FakeKey:
    def __init__(self, path, tree):
        self.path, self.tree = path, tree

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def fake_winreg(tree, denied_keys=()):
    """A winreg stand-in over {path: {"keys": [...], "values": {...}}}; paths in denied_keys raise PermissionError."""
    module = type(sys)("winreg")
    module.HKEY_LOCAL_MACHINE, module.HKEY_CURRENT_USER, module.KEY_READ, module.KEY_WOW64_64KEY = "HKLM", "HKCU", 1, 2

    def open_key(parent, sub, reserved=0, access=0):
        path = (parent.path if isinstance(parent, FakeKey) else parent) + "\\" + sub
        if path in denied_keys:
            raise PermissionError(path)
        if path not in tree:
            raise FileNotFoundError(path)
        return FakeKey(path, tree)
    module.OpenKey = open_key
    module.QueryInfoKey = lambda key: (len(tree[key.path]["keys"]), 0, 0)
    module.EnumKey = lambda key, index: tree[key.path]["keys"][index]

    def query(key, name):
        if name not in tree[key.path]["values"]:
            raise FileNotFoundError(name)
        return tree[key.path]["values"][name], 1
    module.QueryValueEx = query
    return module


class HarnessInventoryTests(unittest.TestCase):
    def setUp(self):
        import windows_recipient_acceptance as harness
        self.harness = harness

    def test_the_harness_reads_every_uninstall_hive_into_the_scan_shape(self):
        key = "SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Uninstall"
        tree = {f"HKLM\\{key}": {"keys": ["{A}", "{B}"], "values": {}},
                f"HKLM\\{key}\\{{A}}": {"keys": [], "values": {"DisplayName": "Codex CLI", "Publisher": "x"}},
                f"HKCU\\{key}": {"keys": ["Tool"], "values": {}},
                f"HKCU\\{key}\\Tool": {"keys": [], "values": {"InstallLocation": "C:\\Tool"}}}
        with patch.dict(sys.modules, {"winreg": fake_winreg(tree, denied_keys=(f"HKLM\\{key}\\{{B}}",))}):
            rows = self.harness.uninstall_entries()
        self.assertEqual(rows, {"HKLM": [("{A}", {"DisplayName": "Codex CLI"}), ("{B}", None)], "HKLM-WOW6432Node": [],
                                "HKCU": [("Tool", {"InstallLocation": "C:\\Tool"})]})
        self.assertEqual(sorted(wa.scan_uninstall(rows)), ["reg:HKLM/{A}", "reg:HKLM/{B}?unreadable"])
        with patch.dict(sys.modules, {"winreg": fake_winreg(tree, denied_keys=(f"HKCU\\{key}",))}):
            self.assertIsNone(self.harness.uninstall_entries()["HKCU"])

    def test_powershell_is_bounded_strict_and_fails_closed(self):
        calls = []

        def run(code, out="[]"):
            def fake(argv, **kwargs):
                calls.append((argv, kwargs))
                return subprocess.CompletedProcess(argv, code, out, "")
            return fake
        with patch.object(self.harness.subprocess, "run", side_effect=run(0, APPX)):
            self.assertEqual(self.harness.powershell(self.harness.APPX.format("")), APPX)
        argv, kwargs = calls[-1]
        self.assertEqual(argv[1:3], ["-NoProfile", "-NonInteractive"])
        self.assertIn("ConvertTo-Json", argv[-1])
        self.assertIn("timeout", kwargs)
        with patch.object(self.harness.subprocess, "run", side_effect=run(3)):
            self.assertIs(self.harness.powershell(self.harness.GET_PACKAGE), wa.ABSENT)
        with patch.object(self.harness.subprocess, "run", side_effect=run(1)):
            self.assertIsNone(self.harness.powershell(self.harness.GET_PACKAGE))
        for error in (subprocess.TimeoutExpired("powershell", 1), FileNotFoundError("powershell")):
            with patch.object(self.harness.subprocess, "run", side_effect=error):
                self.assertIsNone(self.harness.powershell("x"))

    def test_winget_absent_is_absent_but_a_failing_winget_is_unknown(self):
        with patch.object(self.harness.shutil, "which", return_value=None):
            self.assertIs(self.harness.winget_list(), wa.ABSENT)
        with patch.object(self.harness.shutil, "which", return_value="winget.exe"):
            with patch.object(self.harness.subprocess, "run", side_effect=subprocess.TimeoutExpired("winget", 1)):
                self.assertIsNone(self.harness.winget_list())
            with patch.object(self.harness.subprocess, "run", return_value=subprocess.CompletedProcess([], 1, WINGET, "")):
                self.assertIsNone(self.harness.winget_list())

    def test_all_users_appx_needs_elevation_or_an_elevated_inventory_file(self):
        def collect(is_elevated, supplied=None):
            with patch.object(self.harness, "elevated", return_value=is_elevated), \
                 patch.object(self.harness, "powershell", side_effect=lambda script: "ALL" if "-AllUsers" in script else "USER"), \
                 patch.object(self.harness, "uninstall_entries", return_value={}), \
                 patch.object(self.harness, "winget_list", return_value=wa.ABSENT):
                return self.harness.codex_inventories(supplied)
        self.assertIsNone(collect(False)["appx-allusers"])
        self.assertEqual((collect(True)["appx-allusers"], collect(True)["appx-user"]), ("ALL", "USER"))
        directory = Path(tempfile.mkdtemp(prefix="aw09-appx-"))
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        (directory / "all.json").write_bytes(b"\xef\xbb\xbf" + CODEX_APPX.encode())
        self.assertEqual(collect(False, directory / "all.json")["appx-allusers"], CODEX_APPX)
        self.assertIsNone(collect(False, directory / "missing.json")["appx-allusers"])
        (directory / "utf16.json").write_bytes(CODEX_APPX.encode("utf-16"))  # a PowerShell `>` redirect: unparseable, never clean
        self.assertEqual(wa.read_inventory("appx-allusers", collect(False, directory / "utf16.json")["appx-allusers"])[0], "unparseable")


class TempRuntimeTests(unittest.TestCase):
    def test_leftover_browser_runtimes_in_temp_are_inherited(self):
        temp = Path(tempfile.mkdtemp(prefix="aw09-temp-"))
        self.addCleanup(shutil.rmtree, temp, ignore_errors=True)
        roots = {label: str(temp / "absent" / label) for label in wa.ROOT_LABELS}
        (temp / "unrelated.tmp").write_text("x")
        (temp / "_MEI12345").mkdir()
        self.assertEqual(wa.scan_inherited(roots, [str(temp), str(temp / "missing")]), [])
        for name in ("rust_mozprofileAbC123", "forever-update-check-x1y2", "addonwell-recipient-q9", "Kitguide-Recipient-k7"):
            (temp / name).mkdir()
        self.assertEqual(wa.scan_inherited(roots, [str(temp)]), ["file:temp/Kitguide-Recipient-k7", "file:temp/addonwell-recipient-q9",
                                                                 "file:temp/forever-update-check-x1y2", "file:temp/rust_mozprofileAbC123"])


class FindingRoundTripTests(RunTest):
    def test_findings_are_capped_sanitised_and_always_recordable(self):
        found = wa._finish({f"file:x/{index:04}" for index in range(400)} | {"path:a\x07b", "reg:" + "k" * 500})
        self.assertEqual(len(found), wa.LIMITS["list"])
        self.assertEqual(found[-1], "file:+147 more")
        self.assertEqual(wa._finish({"path:a\x07b", "pkg:" + "k" * 500}), ["path:a?b", "pkg:" + "k" * 200])
        self.assertEqual(wa.check_environment({"inherited_records": found, "credentials": [], "codex": [], "evidence": []}), [])

    def test_new_findings_round_trip_through_the_artifact_and_equal_the_receipt(self):
        environment = {"inherited_records": ["file:temp/rust_mozprofileAbC123"],
                       "credentials": ["file:browser/local/Google/Chrome Beta/User Data", "file:browser/local/Google?unreadable",
                                       "file:credential_manager?unread", "file:windows_vault/local=1"],
                       "codex": ["pkg:appx-allusers/OpenAI.Codex", "pkg:appx-allusers?unread", "pkg:winget?unparseable",
                                 "reg:HKLM-WOW6432Node/{2222}", "file:npm/@openai/codex"]}
        root = temporary(self)
        receipt = recipient_run(root, scan=scan_artifact(**environment, absent_inventories=["get-package"]))
        receipt["environment"].update(copy.deepcopy(environment))
        self.assertEqual(wa.validate_receipt(receipt), [])
        schema_check.assert_schema(receipt, wa.json_schema())
        data = json.loads((root / receipt["environment"]["evidence"][0]["path"]).read_text(encoding="utf-8"))
        schema_check.assert_schema(data, wa.evidence_json_schema())
        verdict = self.gate(receipt, root)
        self.assertEqual(codes(verdict), {"inherited_records", "credentials_present", "codex_present"})
        changed = copy.deepcopy(receipt)
        changed["environment"]["codex"] = environment["codex"][:1]  # the receipt drops a finding the scan recorded
        self.assertIn("evidence_contradicts_receipt", codes(self.gate(changed, root)))

    def test_absent_inventories_are_recorded_strictly(self):
        for absent, ok in (([], True), (["winget"], True), (["get-package", "winget"], True), (["winget", "winget"], False),
                           (["appx-user"], False), (["uninstall"], False), ("winget", False)):
            with self.subTest(absent=absent):
                root = temporary(self)
                verdict = self.gate(recipient_run(root, scan=scan_artifact(absent_inventories=absent)), root)
                self.assertEqual(verdict["gate"] == "passed", ok)
                scan = scan_artifact(absent_inventories=absent)
                self.assertEqual(schema_check.passes(scan, wa.evidence_json_schema(), wa.evidence_json_schema(), "$"), ok)
        scan = scan_artifact()
        del scan["absent_inventories"]
        root = temporary(self)
        self.assertIn("evidence_content_invalid", codes(self.gate(recipient_run(root, scan=scan), root)))


if __name__ == "__main__":
    unittest.main()
