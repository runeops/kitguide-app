"""AW-CF-S1: verified single-file Downloads pickup for a CurseForge manual resume.

Temp folders and fakes only: the Downloads folder is a temp directory, the Zone.Identifier reader is
injected (it only exists on Windows NTFS), and the publisher challenge comes from the S0 fixture. One
real alternate-data-stream test runs only on Windows.
"""
import glob
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from addon_files import StewardError, digest, write_json
from portable_steward import downloads_pickup as dp
from portable_steward import publisher_browser as pb

import test_desktop_updates as base
from test_cf_s0_lifecycle import CF

FILE_ID = 22
NAME = "Charlie-2.0.zip"
HOST = f"https://mediafilez.forgecdn.net/files/0/{FILE_ID}/{NAME}"


def zone(host=HOST, extra=""):
    return f"[ZoneTransfer]\r\nZoneId=3\r\nReferrerUrl=https://www.curseforge.com/wow/addons/charlie\r\nHostUrl={host}\r\n{extra}"


class PickupFixture(base.UpdateFixture):
    """The S0 waiting CurseForge item (file 22, `Charlie-2.0.zip`, no publisher checksum)."""

    def setUp(self):
        super().setUp()
        self.source = CF + "charlie"
        self.library.change(self.library.inspect(self.create_zip("Charlie", "1.0"), name="Charlie", source=self.source, version="1.0"))
        self.key = next(k for k, row in self.library.read()["packages"].items() if row["name"] == "Charlie")
        self.archive = self.create_zip("Charlie", "2.0")
        self.assertEqual(self.archive.name, NAME)
        candidate = {"id": FILE_ID, "project_id": 12, "version": "2.0", "name": NAME, "url": self.source + f"/files/{FILE_ID}",
                     "changelog_url": self.source + f"/files/{FILE_ID}", "notes": "", "beta": False, "provider": "curseforge",
                     "flavour": "Forever", "game_version": "1.60.1"}
        cache = self.desktop.cache()
        cache["items"][self.key] = {"state": "Available", "candidate": candidate,
                                    "installed": base.identity(self.library.read()["packages"][self.key])}
        write_json(self.desktop.cache_file(), cache)
        challenged = patch("portable_steward.curseforge.run", return_value={"charlie": {"key": "charlie", "reason": pb.CHALLENGE}})
        challenged.start()
        self.addCleanup(challenged.stop)
        self.waiting = self.update([self.key])
        self.item, = self.waiting["items"]
        self.assertEqual((self.item["state"], self.item["manual_verification"]), ("manual_required", "user_selected_zip"))
        self.downloads = self.root / "Downloads"
        self.downloads.mkdir()
        self.staging = self.root / "manager" / "staging" / "test"
        self.download = self.downloads / NAME
        self.download.write_bytes(self.archive.read_bytes())
        self.before_package = self.library.read()["packages"][self.key]

    def pick(self, item=None, text=None, **options):
        reader = options.pop("read_zone", lambda path: zone() if text is None else text)
        return dp.pickup(item or self.item, self.staging, downloads_dir=self.downloads, read_zone=reader, **options)

    def staged(self):
        return sorted(self.staging.iterdir()) if self.staging.exists() else []

    def refused(self, pattern, **options):
        before = self.staged()
        with self.assertRaisesRegex(dp.PickupRefused, pattern):
            self.pick(**options)
        # Refusal leaves no staged copy behind.
        self.assertEqual(self.staged(), before)

    def snapshot(self, path=None):
        path = path or self.download
        return path.read_bytes(), os.stat(path).st_mtime_ns


class LocateAndFileStateTests(PickupFixture):
    def test_the_exact_released_name_is_staged_with_cdn_provenance_and_the_original_is_untouched(self):
        before = self.snapshot()
        picked = self.pick()
        self.assertEqual(picked.path.name, NAME)
        self.assertEqual(picked.path.parent.parent, self.staging)
        self.assertEqual(picked.path.read_bytes(), self.archive.read_bytes())
        self.assertEqual(picked.evidence, {"source": "downloads", "evidence_class": "browser_attested_cdn_url",
                                           "zone_host_url": HOST, "zone_id": 3, "staged_sha256": digest(self.archive),
                                           "size": self.archive.stat().st_size})
        self.assertEqual(self.snapshot(), before)

    def test_a_differently_cased_file_on_disk_is_refused(self):
        self.refused("differently named", resolve=lambda fd, path: path.name.lower())

    def test_other_files_are_ignored_and_the_folder_is_never_enumerated(self):
        for other in ("Charlie-2.0 (1).zip", "charlie-2.0.zip.bak", "Other.zip"):
            (self.downloads / other).write_bytes(b"not looked at")
        forbidden = AssertionError("Downloads must never be listed")
        with patch("os.listdir", side_effect=forbidden), patch("os.scandir", side_effect=forbidden), \
                patch("os.walk", side_effect=forbidden), patch.object(glob, "glob", side_effect=forbidden), \
                patch.object(glob, "iglob", side_effect=forbidden), patch.object(Path, "iterdir", side_effect=forbidden), \
                patch.object(Path, "glob", side_effect=forbidden), patch.object(Path, "rglob", side_effect=forbidden):
            picked = self.pick()
        self.assertEqual(picked.path.read_bytes(), self.archive.read_bytes())

    def test_a_missing_file_is_refused(self):
        self.download.unlink()
        self.refused("not in your Downloads folder")

    @unittest.skipUnless(hasattr(os, "symlink"), "symlinks unavailable")
    def test_a_symlink_with_the_expected_name_is_refused(self):
        target = self.root / "elsewhere.zip"
        target.write_bytes(self.archive.read_bytes())
        self.download.unlink()
        try:
            os.symlink(target, self.download)
        except OSError:
            self.skipTest("symlinks not permitted")
        self.refused("[Ll]ink")

    def test_a_directory_with_the_expected_name_is_refused(self):
        self.download.unlink()
        self.download.mkdir()
        self.refused("folder")

    def test_a_reparse_point_is_refused(self):
        real = os.lstat

        def lstat(path, *args, **kwargs):
            info = real(path, *args, **kwargs)
            if Path(path) == self.download:
                return types.SimpleNamespace(st_mode=info.st_mode, st_size=info.st_size, st_mtime_ns=info.st_mtime_ns,
                                             st_dev=info.st_dev, st_ino=info.st_ino, st_file_attributes=0x400)
            return info
        with patch("os.lstat", side_effect=lstat):
            self.refused("[Ll]ink")

    def test_a_partial_sibling_means_still_downloading(self):
        for suffix in dp.PARTIAL_SUFFIXES:
            with self.subTest(suffix=suffix):
                partial = self.downloads / (NAME + suffix)
                partial.write_bytes(b"")
                self.refused("still downloading, try again")
                partial.unlink()
        self.pick()

    def test_size_mismatch_zero_over_cap_and_non_zip_are_refused(self):
        self.refused("not the size CurseForge released", item=self.item | {"release_size": self.archive.stat().st_size + 1})
        self.pick(item=self.item | {"release_size": self.archive.stat().st_size})
        # AW-11: the cap is the declared size policy, read at call time.
        with patch("size_policy.MAX_ARCHIVE_BYTES", 10):
            self.refused("larger than 10 bytes")
        self.download.write_bytes(b"")
        self.refused("empty")
        self.download.write_bytes(b"PK but not really a zip archive")
        before = self.snapshot()
        self.refused("not a ZIP")
        self.assertEqual(self.snapshot(), before)

    def test_a_locked_file_is_refused(self):
        real = os.open

        def locked(path, *args, **kwargs):
            if Path(path) == self.download:
                raise PermissionError(13, "The process cannot access the file")
            return real(path, *args, **kwargs)
        with patch("os.open", side_effect=locked):
            self.refused("locked or still downloading, try again")

    def test_a_file_that_changes_around_the_copy_is_refused_and_not_staged(self):
        def growing(fd, path):
            with open(path, "ab") as more:
                more.write(b"more bytes from the browser")
            return path.name
        self.refused("still downloading, try again", resolve=growing)
        texts = iter([zone(), zone(extra="ZoneId=2\r\n")])
        self.refused("still downloading, try again", read_zone=lambda path: next(texts))

    def test_a_partial_sibling_that_appears_during_the_copy_is_refused_and_nothing_is_staged(self):
        for suffix in dp.PARTIAL_SUFFIXES:
            partial = self.downloads / (NAME + suffix)
            with self.subTest(suffix=suffix, during="the opened-handle copy"):
                def appears(fd, path):  # Called with the handle open: once before and once after the copy.
                    partial.write_bytes(b"")
                    return path.name
                self.refused("is still downloading, try again", resolve=appears)
                partial.unlink()
            with self.subTest(suffix=suffix, during="the stream re-read after the copy"):
                calls = []

                def reader(path):
                    calls.append(path)
                    if len(calls) == 2:
                        partial.write_bytes(b"")
                    return zone()
                self.refused("is still downloading, try again", read_zone=reader)
                self.assertEqual(len(calls), 2)
                partial.unlink()
        self.pick()

    def test_every_pre_copy_check_is_re_verified_after_the_copy(self):
        resolved = []

        def renamed(fd, path):
            resolved.append(fd)
            return path.name if len(resolved) == 1 else path.name.lower()
        self.refused("differently named", resolve=renamed)
        self.assertEqual(len(resolved), 2)
        real, copied = os.lstat, []

        def lstat(path, *args, **kwargs):
            info = real(path, *args, **kwargs)
            if copied and Path(path) == self.download:
                return types.SimpleNamespace(st_mode=info.st_mode, st_size=info.st_size, st_mtime_ns=info.st_mtime_ns,
                                             st_dev=info.st_dev, st_ino=info.st_ino, st_file_attributes=0x400)
            return info

        def mark(fd, path):
            copied.append(fd)
            return path.name
        with patch("os.lstat", side_effect=lstat):
            self.refused("[Ll]ink", resolve=mark)
        self.assertEqual(len(copied), 2)
        # A same-bytes, same-size, same-mtime file swapped in after the copy: only its identity differs.
        # The swap happens at the post-copy stream re-read, once pickup's handle is closed, because
        # Windows refuses to replace a file that is open (so it is portable and the path re-check is real).
        swapped = self.root / "swapped.zip"
        swapped.write_bytes(self.archive.read_bytes())
        original = os.stat(self.download)
        os.utime(swapped, ns=(original.st_atime_ns, original.st_mtime_ns))
        real_open, real_close, held, reads = os.open, os.close, set(), []

        def tracked_open(path, *args, **kwargs):
            fd = real_open(path, *args, **kwargs)
            if Path(path) == self.download:
                held.add(fd)
            return fd

        def tracked_close(fd):
            held.discard(fd)
            return real_close(fd)

        def reader(path):
            reads.append(path)
            if len(reads) == 2:
                self.assertEqual(held, set(), "the Downloads handle must be closed before the post-copy re-check")
                os.replace(swapped, path)
            return zone()
        with patch("os.open", side_effect=tracked_open), patch("os.close", side_effect=tracked_close):
            self.refused("changed while reading", read_zone=reader)
        self.assertEqual(len(reads), 2)
        self.assertEqual(self.download.read_bytes(), self.archive.read_bytes())

    def test_each_pickup_stages_into_its_own_folder_and_a_refusal_removes_only_its_own(self):
        first, second = self.pick(), self.pick()
        self.assertNotEqual(first.path.parent, second.path.parent)
        self.assertEqual((first.path.parent.parent, second.path.parent.parent), (self.staging, self.staging))
        real, created = tempfile.mkdtemp, []

        def mkdtemp(*args, **kwargs):
            created.append(Path(real(*args, **kwargs)))
            return str(created[-1])
        texts = iter([zone(), zone(extra="ZoneId=2\r\n")])
        with patch("tempfile.mkdtemp", side_effect=mkdtemp):
            self.refused("changed while reading", read_zone=lambda path: next(texts))
        self.assertEqual([folder.parent for folder in created], [self.staging])
        self.assertFalse(created[0].exists())
        self.assertNotIn(created[0], (first.path.parent, second.path.parent))
        for picked in (first, second):
            self.assertEqual(picked.path.read_bytes(), self.archive.read_bytes())
        self.assertEqual(self.staged(), sorted([first.path.parent, second.path.parent]))

    def test_ineligible_items_are_refused_before_any_file_is_read(self):
        hashed = self.item | {"manual_verification": "publisher_sha256", "release_sha256": "a" * 64}
        cases = {"github": self.item | {"source": "https://github.com/example/Charlie"},
                 "publisher sha": hashed,
                 "sha on a user-selected row": self.item | {"release_sha256": "a" * 64},
                 "not waiting": self.item | {"state": "installed"},
                 "no manual import": self.item | {"manual_import_available": False},
                 "no file id": self.item | {"release_id": None}}
        for label, item in cases.items():
            with self.subTest(label), patch("os.lstat", side_effect=AssertionError("read")):
                with self.assertRaisesRegex(dp.PickupRefused, "cannot be picked up"):
                    self.pick(item=item)
        for name in ("../Charlie-2.0.zip", "sub/Charlie-2.0.zip", "a\\b.zip", "Charlie..zip", "x:Zone.zip",
                     "CON.zip", "Charlie-2.0.txt", " Charlie-2.0.zip", "Char\x01lie.zip", "",
                     "Char\x7flie.zip", "Char\x85lie.zip", "Char\x9flie.zip", "Char\u200blie.zip", "Char\u202elie.zip",
                     "Char\ufefflie.zip", "Char\ue000lie.zip", "Char\ud800lie.zip", "Char\u0378lie.zip",
                     "Char\u2028lie.zip", "Charlie-2.0.zip\u200b", "CON .zip", "com\xb9.zip", "CONIN$.zip", "lpt1.tar.zip"):
            with self.subTest(name=name), self.assertRaisesRegex(dp.PickupRefused, "cannot be looked up"):
                self.pick(item=self.item | {"release_file": name})
        # The one name rule still admits ordinary printable names, including non-ASCII letters and spaces.
        for name in (NAME, "Caf\xe9 Addon-2.0.ZIP", "Console-1.0.zip", "com10.zip", "Charlie (beta).zip"):
            with self.subTest(accepted=name):
                self.assertTrue(dp.valid_release_name(name))


class ZoneIdentifierTests(PickupFixture):
    def test_a_missing_stream_is_refused_and_reading_is_windows_only(self):
        self.refused("no browser download record", read_zone=lambda path: None)
        if sys.platform != "win32":
            self.assertIsNone(dp.read_zone_identifier(self.download))

    def test_malformed_duplicate_and_missing_entries_are_refused(self):
        cases = {"empty": "", "blank": "  \r\n", "junk": "[ZoneTransfer]\r\nHostUrl\r\n",
                 "key before section": f"HostUrl={HOST}\r\n[ZoneTransfer]\r\n",
                 "no section": f"ZoneId=3\r\n",
                 "other section only": f"[Other]\r\nHostUrl={HOST}\r\n",
                 "duplicate section": zone() + f"[zonetransfer]\r\nHostUrl={HOST}\r\n",
                 "duplicate HostUrl": zone() + f"HostUrl={HOST}\r\n",
                 "no HostUrl": "[ZoneTransfer]\r\nZoneId=3\r\n",
                 "empty HostUrl": "[ZoneTransfer]\r\nZoneId=3\r\nHostUrl=  \r\n"}
        for label, text in cases.items():
            with self.subTest(label):
                self.refused("Zone.Identifier|ZoneTransfer|HostUrl", text=text)

    def test_every_line_must_follow_the_strict_grammar(self):
        cases = {"broken section after a valid record": zone(extra="[broken=1\r\n"),
                 "broken section ending the stream": zone() + "[broken=1",
                 "HostUrl without =": zone(extra="HostUrl\r\n"),
                 "=value": zone(extra="=value\r\n"),
                 "empty section": zone(extra="[]\r\n"),
                 "blank section": zone(extra="[ ]\r\n"),
                 "bracket inside a section": f"[Zone]Transfer]\r\nHostUrl={HOST}\r\n",
                 "bracket inside a later section": zone(extra="[Zone]Transfer]\r\n"),
                 "= inside a section": zone(extra="[a=b]\r\n"),
                 "unclosed section": zone(extra="[Other\r\n"),
                 "key with a space": zone(extra="Referrer Url=x\r\n"),
                 "key starting with a digit": zone(extra="1Key=x\r\n"),
                 "non-ASCII key": zone(extra="H\xf3st=x\r\n"),
                 "bracketed key": zone(extra="[Key=x\r\n"),
                 "control character": zone(extra="Note=a\x0bb\r\n"),
                 "lone CR inside a line": f"[ZoneTransfer]\rHostUrl={HOST}\r\n",
                 "stray BOM": zone(extra="\ufeffKey=x\r\n")}
        for label, text in cases.items():
            with self.subTest(label):
                with self.assertRaisesRegex(dp.PickupRefused, "malformed"):
                    dp.parse_zone(text)
                self.refused("malformed", text=text)

    def test_non_printing_characters_are_refused_wherever_they_sit_before_any_trimming(self):
        # Python's bare str.strip() would remove several of these; the raw text is checked first.
        chars = {"NEL": "\x85", "VT": "\x0b", "FF": "\x0c", "FS": "\x1c", "LS": " ", "PS": " ",
                 "DEL": "\x7f", "ZWSP": "​", "stray CR": "\r"}
        places = {"after a valid HostUrl": lambda c: f"[ZoneTransfer]\r\nZoneId=3\r\nHostUrl={HOST}{c}\r\n",
                  "on its own line": lambda c: zone(extra=f"{c}\r\n"),
                  "inside the key": lambda c: f"[ZoneTransfer]\r\nZoneId=3\r\nHost{c}Url={HOST}\r\n"}
        for char_label, char in chars.items():
            for place_label, build in places.items():
                text = build(char)
                with self.subTest(char=char_label, place=place_label):
                    with self.assertRaisesRegex(dp.PickupRefused, "malformed"):
                        dp.parse_zone(text)
        for alone in ("\x85", "\x0b", " ", "\r\r\n"):
            with self.subTest(only=repr(alone)), self.assertRaisesRegex(dp.PickupRefused, "malformed"):
                dp.parse_zone(alone)

    def test_only_ascii_space_and_tab_are_trimmed_in_crlf_and_lf_streams(self):
        for newline in ("\r\n", "\n"):
            text = newline.join(["\t; comment", " \t[ZoneTransfer] \t", "\tZoneId \t= 3 ", f"  HostUrl\t=\t {HOST} \t",
                                 "", "\t"]) + newline
            with self.subTest(newline=repr(newline)):
                self.assertEqual(dp.parse_zone(text), {"host_url": HOST, "zone_id": 3})
        # A non-ASCII space is not trimmed: a line of it is not empty and is refused.
        with self.assertRaisesRegex(dp.PickupRefused, "malformed"):
            dp.parse_zone(zone(extra="　\r\n"))
        self.assertEqual(dp.parse_zone(f"[ZoneTransfer]\nHostUrl={HOST} \n")["host_url"], HOST + " ")

    def test_a_missing_stream_is_none_but_an_unreadable_one_is_refused(self):
        with patch.object(sys, "platform", "win32"):
            with patch("builtins.open", side_effect=FileNotFoundError(2, "No such file")):
                self.assertIsNone(dp.read_zone_identifier(self.download))
            with patch("builtins.open", side_effect=PermissionError(13, "Access is denied")):
                with self.assertRaisesRegex(dp.PickupRefused, r"could not be read: Access is denied\. Use "
                                                              r"\"Import downloaded ZIP & resume\""):
                    dp.read_zone_identifier(self.download)

    def test_valid_records_are_parsed_strictly_and_zone_id_is_recorded_not_required(self):
        self.assertEqual(dp.parse_zone(zone()), {"host_url": HOST, "zone_id": 3})
        self.assertEqual(dp.parse_zone(f"[zonetransfer]\nhosturl =  {HOST}  \n"), {"host_url": HOST, "zone_id": None})
        self.assertEqual(dp.parse_zone(f"; comment\n[ZoneTransfer]\nZoneId=2\nHostUrl={HOST}\n[Other]\nHostUrl=x\n"),
                         {"host_url": HOST, "zone_id": 2})
        self.assertEqual(self.pick(text=f"[ZoneTransfer]\nHostUrl={HOST}\n").evidence["zone_id"], None)
        # The fields Edge and Chrome write; keys may hold digits, `_`, `.` and `-`.
        browser = (f"[ZoneTransfer]\r\nZoneId=3\r\nHostIpAddress=104.18.0.1\r\nLastWriterPackageFamilyName="
                   f"Microsoft.MicrosoftEdge_8wekyb3d8bbwe\r\nApp-Zone.Id_2=4\r\nHostUrl={HOST}\r\n")
        self.assertEqual(dp.parse_zone(browser), {"host_url": HOST, "zone_id": 3})
        # A ZoneId in non-ASCII digits is not one plain integer: it is not recorded.
        self.assertEqual(dp.parse_zone(f"[ZoneTransfer]\nZoneId=\u0663\nHostUrl={HOST}\n")["zone_id"], None)

    def test_stream_bytes_decode_strictly(self):
        text = zone()
        for data in (text.encode("utf-8"), b"\xef\xbb\xbf" + text.encode("utf-8"), text.encode("utf-16"),
                     text.encode("cp1252")):
            self.assertEqual(dp.decode_zone(data), text)
        self.assertEqual(dp.decode_zone("[ZoneTransfer]\nReferrerUrl=caf\xe9\n".encode("cp1252")),
                         "[ZoneTransfer]\nReferrerUrl=caf\xe9\n")
        for bad in (b"\x81\x8d\x8f", text.encode("utf-16-le"), b"\xff\xfe\x00\xd8"):
            with self.subTest(bad=bad[:8]), self.assertRaises(dp.PickupRefused):
                dp.decode_zone(bad)

    def test_only_this_files_cdn_address_is_accepted(self):
        path = f"/files/0/{FILE_ID}/{NAME}"
        for host in ("https://edge.forgecdn.net" + path, "https://media.forgecdn.net" + path):
            self.assertEqual(self.pick(text=zone(host)).evidence["zone_host_url"], host)
        refused = {"wrong host": "https://cdn.example.com" + path,
                   "lookalike": "https://mediafilez.forgecdn.net.example.com" + path,
                   "parent domain": "https://forgecdn.net" + path,
                   "http": "http://mediafilez.forgecdn.net" + path,
                   "port 443": "https://mediafilez.forgecdn.net:443" + path,
                   "userinfo": "https://user@mediafilez.forgecdn.net" + path,
                   "query": HOST + "?x=1", "fragment": HOST + "#x",
                   "wrong file id": f"https://mediafilez.forgecdn.net/files/0/23/{NAME}",
                   "padded remainder": f"https://mediafilez.forgecdn.net/files/0/022/{NAME}",
                   "wrong file name": "https://mediafilez.forgecdn.net/files/0/22/Charlie-2.1.zip",
                   "case-changed name": "https://mediafilez.forgecdn.net/files/0/22/charlie-2.0.zip",
                   "referrer only": "https://www.curseforge.com/wow/addons/charlie/files/22"}
        for label, host in refused.items():
            with self.subTest(label):
                self.refused("not downloaded from this release's CurseForge file address", text=zone(host))


class BridgePickupTests(PickupFixture):
    def setUp(self):
        super().setUp()
        launch = patch("desktop_bridge.launch", return_value={"message": "Launch requested"})
        launch.start()
        self.addCleanup(launch.stop)
        self.desktop.downloads_dir = self.downloads
        self.desktop.job = {"id": "latest", "action": "update", "state": "manual_required", "items": self.waiting["items"],
                            "target": base.identity(str(self.library.game.root))}
        self.desktop._save_job()
        reader = patch.object(dp, "read_zone_identifier", side_effect=lambda path: zone())
        self.reader = reader.start()
        self.addCleanup(reader.stop)

    def request(self, **payload):
        self.desktop.request("resume_from_downloads", {"job_id": "latest", "package_id": self.key} | payload)
        self.desktop.join_workers()
        return self.desktop.last_update()

    def assert_unchanged(self):
        self.assertEqual(self.library.read()["packages"][self.key], self.before_package)

    def test_a_verified_pickup_resumes_with_honest_provenance_and_leaves_downloads_alone(self):
        before = self.snapshot()
        result = self.request()
        item = next(item for item in result["items"] if item["id"] == self.key)
        self.assertEqual(item["state"], "installed")
        self.assertEqual(item["manual_zip"], {
            "verification": "user_selected_zip", "file_name": NAME, "local_sha256": digest(self.archive),
            "pickup": {"source": "downloads", "evidence_class": "browser_attested_cdn_url", "zone_host_url": HOST,
                       "zone_id": 3, "staged_sha256": digest(self.archive), "size": self.archive.stat().st_size}})
        self.assertIsNone(item["release_sha256"])
        self.assertNotIn("publisher SHA-256", item["message"])
        self.assertIn("not verified against a publisher checksum", item["message"])
        row = self.library.read()["packages"][self.key]
        self.assertEqual((row["version"], row["archive_sha256"]), ("2.0", digest(self.archive)))
        self.assertIsNone((row.get("asset") or {}).get("sha256"))
        self.assertEqual(self.snapshot(), before)
        staging = self.desktop.home / "staging" / "downloads-pickup"
        self.assertEqual(list(staging.iterdir()) if staging.exists() else [], [])

    def test_a_pickup_never_removes_another_pickups_staged_zip(self):
        parent = self.desktop.home / "staging" / "downloads-pickup"
        # Another desktop process's verified copy, its worker not yet started.
        other = dp.pickup(self.item, parent, downloads_dir=self.downloads, read_zone=lambda path: zone())
        real, picks = dp.pickup, []

        def recording(*args, **kwargs):
            picks.append(real(*args, **kwargs))
            return picks[-1]

        class Refused:
            def __enter__(self):
                raise StewardError("Another Kitguide update is already running.")

            def __exit__(self, *details):
                return False

        def intact():
            self.assertEqual(other.path.read_bytes(), self.archive.read_bytes())
            self.assertEqual(sorted(parent.iterdir()), [other.path.parent])
        with self.subTest("refused by the update lease after staging"):
            with patch.object(dp, "pickup", side_effect=recording), \
                    patch("portable_steward.library.update_job_guard", return_value=Refused()):
                with self.assertRaisesRegex(StewardError, "already running"):
                    self.request()
            self.assertNotEqual(picks[-1].path.parent, other.path.parent)
            self.assertFalse(picks[-1].path.parent.exists())
            intact()
        with self.subTest("refused by the pickup itself"):
            self.reader.side_effect = lambda path: None
            with self.assertRaisesRegex(StewardError, "no browser download record"):
                self.request()
            self.reader.side_effect = lambda path: zone()
            intact()
        with self.subTest("the job runs to its end"):
            with patch.object(dp, "pickup", side_effect=recording):
                result = self.request()
            self.assertEqual(next(item for item in result["items"] if item["id"] == self.key)["state"], "installed")
            self.assertFalse(picks[-1].path.parent.exists())
            intact()

    def test_a_pickup_whose_worker_cannot_start_removes_only_its_own_folder(self):
        parent = self.desktop.home / "staging" / "downloads-pickup"
        other = dp.pickup(self.item, parent, downloads_dir=self.downloads, read_zone=lambda path: zone())
        real, picks = dp.pickup, []

        def recording(*args, **kwargs):
            picks.append(real(*args, **kwargs))
            return picks[-1]

        class Unstartable:
            def __init__(self, *args, **kwargs):
                pass

            def start(self):
                raise RuntimeError("can't start new thread")

            def join(self):
                pass
        with patch.object(dp, "pickup", side_effect=recording), patch("desktop_bridge.Thread", Unstartable):
            with self.assertRaisesRegex(RuntimeError, "start new thread"):
                self.request()
        self.assertFalse(picks[-1].path.parent.exists())
        self.assertEqual(other.path.read_bytes(), self.archive.read_bytes())
        self.assertEqual(sorted(parent.iterdir()), [other.path.parent])

    def test_a_refusal_names_why_and_points_to_the_manual_picker(self):
        self.reader.side_effect = lambda path: None
        before = self.snapshot()
        with self.assertRaisesRegex(StewardError, r"no browser download record.*Import downloaded ZIP & resume"):
            self.request()
        self.reader.side_effect = lambda path: zone("https://cdn.example.com/files/0/22/" + NAME)
        with self.assertRaisesRegex(StewardError, r"CurseForge file address.*Import downloaded ZIP & resume"):
            self.request()
        self.assertEqual(self.snapshot(), before)
        self.assert_unchanged()
        # The manual picker route is untouched and still resumes the same waiting item.
        self.assertEqual(self.desktop.last_update()["items"][0]["state"], "manual_required")

    def test_gating_matches_resume_update(self):
        with self.assertRaisesRegex(StewardError, "latest update results"):
            self.request(job_id="older")
        for key in ("another-package", None, 5):
            with self.subTest(key=key), self.assertRaisesRegex(StewardError, "cannot be picked up from Downloads"):
                self.request(package_id=key)
        for changed in ({"state": "installed"}, {"manual_verification": "publisher_sha256", "release_sha256": "a" * 64},
                        {"manual_import_available": False}):
            self.desktop.job["items"] = [self.item | changed]
            self.desktop._save_job()
            with self.subTest(changed=changed), self.assertRaisesRegex(StewardError, "cannot be picked up from Downloads"):
                self.request()
        self.reader.assert_not_called()
        self.assert_unchanged()

    def test_a_symlinked_home_staging_folder_is_refused_with_the_manual_picker_fallback(self):
        target = self.root / "LinkTarget"
        target.mkdir()
        (target / "keep.txt").write_bytes(b"user data")
        linkable(self, target, self.desktop.home / "staging")
        before, downloads = self.snapshot(), sorted(os.listdir(self.downloads))
        with self.assertRaises(StewardError) as caught:
            self.request()
        self.assertNotIsInstance(caught.exception, dp.PickupRefused)
        self.assertEqual(caught.exception.issue_kind, "invalid_archive")
        self.assertRegex(str(caught.exception), r"staging folder is a link.*Import downloaded ZIP & resume")
        self.assertEqual(sorted(os.listdir(target)), ["keep.txt"])
        self.assertEqual((self.snapshot(), sorted(os.listdir(self.downloads))), (before, downloads))
        self.assert_unchanged()
        self.assertEqual(self.desktop.last_update()["items"][0]["state"], "manual_required")

    def test_staged_bytes_that_differ_from_the_reviewed_bytes_are_refused(self):
        picked = self.pick()
        result = self.update([self.key], job_id="latest", manual_files={self.key: str(picked.path)},
                             manual_evidence={self.key: picked.evidence | {"staged_sha256": "0" * 64}},
                             prior_items=self.waiting["items"])
        self.assertEqual(result["items"][0]["state"], "manual_required")
        self.assertIn("changed before its review", result["items"][0]["message"])
        self.assert_unchanged()
        with self.assertRaisesRegex(StewardError, "exact waiting release"):
            self.update([self.key], job_id="latest", manual_evidence={self.key: picked.evidence},
                        prior_items=self.waiting["items"])


def linkable(test, target, link):
    """`link` -> `target` as a real directory symlink, or skip where symlinks cannot be made."""
    if not hasattr(os, "symlink"):
        test.skipTest("symlinks unavailable")
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.symlink(target, link, target_is_directory=True)
    except OSError:
        test.skipTest("symlinks unavailable")


def tree(path):
    """Every file and folder under `path` (not following links), with file bytes: proves nothing changed."""
    out = {}
    for current, dirs, files in os.walk(path):
        for name in dirs:
            out[os.path.relpath(os.path.join(current, name), path)] = None
        for name in files:
            full = os.path.join(current, name)
            out[os.path.relpath(full, path)] = Path(full).read_bytes()
    return out


class StagingLinkTests(PickupFixture):
    """Row (f2): verified bytes are staged only in Kitguide's own area, never through a link or reparse point."""

    def setUp(self):
        super().setUp()
        # A stand-in for the user's Downloads (or any other folder) that a link might point at.
        self.target = self.root / "LinkTarget"
        self.target.mkdir()
        (self.target / "keep.txt").write_bytes(b"user data")
        (self.target / "sub").mkdir()
        self.target_before = tree(self.target)
        self.listing_before = sorted(os.listdir(self.target))

    def assert_target_untouched(self):
        self.assertEqual(sorted(os.listdir(self.target)), self.listing_before)
        self.assertEqual(tree(self.target), self.target_before)

    def refused_link(self, staging, **patches):
        before = self.snapshot()
        with self.assertRaisesRegex(dp.PickupRefused, "staging folder is a link or Windows reparse point"):
            dp.pickup(self.item, staging, downloads_dir=self.downloads, read_zone=lambda path: zone())
        self.assertEqual(self.snapshot(), before)
        self.assert_target_untouched()

    def flag_as_reparse(self, *flagged):
        import addon_files
        real = addon_files.is_link
        flagged = {Path(os.path.abspath(path)) for path in flagged}
        return patch("addon_files.is_link", side_effect=lambda path: Path(path) in flagged or real(path))

    def test_a_symlinked_staging_root_is_refused_and_its_target_is_left_unchanged(self):
        linkable(self, self.target, self.staging)
        with patch("tempfile.mkdtemp", side_effect=AssertionError("nothing may be created")):
            self.refused_link(self.staging)
        self.refused_link(self.staging)

    def test_a_symlinked_staging_parent_is_refused_before_anything_is_created_in_its_target(self):
        parent = self.root / "manager" / "staging"
        self.assertFalse(os.path.lexists(parent))
        linkable(self, self.target, parent)
        self.refused_link(parent / "downloads-pickup")
        self.assertFalse(os.path.lexists(self.target / "downloads-pickup"))

    def test_a_simulated_junction_on_the_staging_root_or_its_parent_is_refused_before_any_creation(self):
        with self.subTest("existing root flagged as a reparse point"):
            self.staging.mkdir(parents=True)
            with self.flag_as_reparse(self.staging), \
                    patch("tempfile.mkdtemp", side_effect=AssertionError("nothing may be created")):
                self.refused_link(self.staging)
            self.assertEqual(list(self.staging.iterdir()), [])
        with self.subTest("existing parent flagged, root not yet created"):
            missing = self.root / "manager" / "staging" / "fresh"
            with self.flag_as_reparse(missing.parent), \
                    patch.object(Path, "mkdir", side_effect=AssertionError("nothing may be created")):
                self.refused_link(missing)
            self.assertFalse(os.path.lexists(missing))
        with self.subTest("os.path.isjunction, where Python has it"):
            real = os.path.isjunction if hasattr(os.path, "isjunction") else (lambda path: False)
            with patch("os.path.isjunction", create=True,
                       side_effect=lambda path: Path(path) == self.staging or real(path)):
                self.refused_link(self.staging)
            self.assertEqual(list(self.staging.iterdir()), [])

    def test_a_link_swapped_in_during_the_copy_is_refused_and_nothing_under_it_is_deleted(self):
        real, moved = dp._copy_to_staging, self.root / "moved"

        def swap(path, before, staged, resolve):
            digest_ = real(path, before, staged, resolve)
            os.replace(self.staging, moved)
            linkable(self, self.target, self.staging)
            return digest_
        with patch.object(dp, "_copy_to_staging", side_effect=swap):
            self.refused_link(self.staging)
        folder, = moved.iterdir()  # Left where it is: never removed through or under a link.
        self.assertEqual((folder / NAME).read_bytes(), self.archive.read_bytes())

    def test_cleanup_removes_only_its_own_real_folder_directly_under_the_staging_root(self):
        mine, other = self.pick().path.parent, self.pick().path.parent
        root = self.staging
        elsewhere = self.target / "pickup-outside"
        elsewhere.mkdir()
        (elsewhere / NAME).write_bytes(b"not ours")
        before = tree(self.target)
        nested = mine / "pickup-nested"
        nested.mkdir()
        not_ours = root / "not-a-pickup"
        not_ours.mkdir()
        linked = root / "pickup-link"
        linkable(self, elsewhere, linked)
        a_file = root / "pickup-file"
        a_file.write_bytes(b"x")
        for folder, staging_root in ((linked, root), (elsewhere, root),
                                     (nested, root), (not_ours, root), (a_file, root), (mine, root / "pickup-link")):
            with self.subTest(folder=folder.name, root=staging_root.name):
                self.assertFalse(dp.remove_pickup_folder(folder, staging_root))
        self.assertEqual(tree(self.target), before)
        self.assertTrue(nested.is_dir() and not_ours.is_dir() and a_file.is_file() and os.path.islink(linked))
        with self.subTest("under a linked staging root"):
            under = self.root / "manager" / "staging" / "via-link"
            linkable(self, self.target, under)
            self.assertFalse(dp.remove_pickup_folder(under / "pickup-outside", under))
            self.assertEqual(tree(self.target), before)
        with self.subTest("a simulated junction"):
            with self.flag_as_reparse(other):
                self.assertFalse(dp.remove_pickup_folder(other, root))
            self.assertTrue((other / NAME).is_file())
            with self.flag_as_reparse(root):
                self.assertFalse(dp.remove_pickup_folder(other, root))
            self.assertTrue((other / NAME).is_file())
        nested.rmdir()
        self.assertTrue(dp.remove_pickup_folder(mine, root))
        self.assertFalse(mine.exists())
        self.assertTrue((other / NAME).is_file())
        self.assertTrue(root.is_dir())

    def test_a_missing_root_is_created_one_level_at_a_time_and_an_existing_root_is_reused(self):
        fresh = self.root / "manager" / "staging" / "a" / "b"
        real, calls = Path.mkdir, []

        def mkdir(path, *args, **kwargs):
            calls.append((path, args, kwargs))
            return real(path, *args, **kwargs)
        with patch.object(Path, "mkdir", mkdir):
            picked = dp.pickup(self.item, fresh, downloads_dir=self.downloads, read_zone=lambda path: zone())
        self.assertEqual(calls, [(self.root / "manager" / "staging", (), {}), (fresh.parent, (), {}), (fresh, (), {})])
        again = dp.pickup(self.item, fresh, downloads_dir=self.downloads, read_zone=lambda path: zone())
        for result in (picked, again):
            self.assertEqual(result.path.parent.parent, fresh)
            self.assertTrue(result.path.parent.name.startswith("pickup-"))
            self.assertEqual(result.path.read_bytes(), self.archive.read_bytes())
            self.assertEqual(result.evidence["staged_sha256"], digest(self.archive))
        self.assertEqual(sorted(fresh.iterdir()), sorted([picked.path.parent, again.path.parent]))


@unittest.skipUnless(sys.platform == "win32", "NTFS alternate data streams exist only on Windows")
class RealZoneIdentifierTests(PickupFixture):
    def test_a_real_zone_identifier_stream_is_read_end_to_end(self):
        try:
            with open(str(self.download) + ":Zone.Identifier", "w", encoding="utf-8", newline="") as stream:
                stream.write(zone())
        except OSError:
            self.skipTest("this temp volume does not support alternate data streams")
        if dp.read_zone_identifier(self.download) is None:
            self.skipTest("this temp volume does not keep alternate data streams")
        before = self.snapshot()
        picked = dp.pickup(self.item, self.staging, downloads_dir=self.downloads)
        self.assertEqual((picked.path.read_bytes(), picked.evidence["zone_host_url"]), (self.archive.read_bytes(), HOST))
        self.assertEqual(self.snapshot(), before)


if __name__ == "__main__":
    unittest.main()
