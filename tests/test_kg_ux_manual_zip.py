"""KG-UX-manual-zip part A: a CurseForge file named with one leading `!` downloads in the background, and a
file name the background download refuses stays a manual-download step (the Import downloaded ZIP routes) with its
own neutral message, never the "no publisher SHA-256" tail.

The reported live case: BugGrabber v12.1.3 from CurseForge, released as `!BugGrabber-v12.1.3.zip`. The background
download stopped at `publisher_browser.validate` ("Invalid ZIP selection."); that untyped refusal was turned
into a manual-download step and given the generic missing-checksum tail. Synthetic temp fixtures only: the
publisher browser is replaced by a stand-in that applies the real `validate` and saves the fixture ZIP.
"""
import ast
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from test_desktop_updates import UpdateFixture  # also puts tools/ on sys.path
from addon_files import StewardError, digest, write_json
from addon_workflow import PublisherDownloadRequired, identity
from portable_steward import desktop_updates, publisher_browser
from portable_steward.issues import ISSUE_ACTIONS
from portable_steward.publisher_browser import cdn_download_matches, firefox_receipt, validate

BUGGRABBER = "!BugGrabber-v12.1.3.zip"
NAME_REFUSED = ("Kitguide cannot download this file automatically because of its file name. "
                "Download it from the release page and import it.")
NO_CHECKSUM = "no publisher SHA-256"


def job(name, **changes):
    row = {"key": "bug-grabber", "slug": "bug-grabber", "project_id": 12, "file_id": 6123456, "name": name,
           "file_page": "https://www.curseforge.com/wow/addons/bug-grabber/files/6123456"}
    return row | changes


class LeadingBangNameTests(unittest.TestCase):
    def test_the_exact_buggrabber_release_name_passes_the_download_check(self):
        validate([job(BUGGRABBER)], True)
        validate([job("!bugGRABBER-v12.1.3.ZIP")], True)  # re.I, as before
        validate([job("Example (2) v1.0+beta_1.zip")], True)  # what the old rule accepted still passes

    def test_names_the_old_rule_refused_and_every_bang_variant_stay_refused(self):
        refused = ["", "!", "!.zip", "!!x.zip", "!!BugGrabber.zip", " !x.zip", "! x.zip", "x!.zip", "a!b.zip",
                   "..zip", ".x.zip", "../x.zip", "..\\x.zip", "a/b.zip", "a\\b.zip", "!../x.zip", "!/x.zip",
                   "!\\x.zip", "!..\\x.zip", "x.zip\n", "!x.zip\n", "\n!x.zip", "x.zip ", " x.zip", "x.zi",
                   "x.zip.exe", "!x", "x:y.zip", "x#y.zip", "é.zip", "!" + "a" * 152 + ".zip"]
        for name in refused:
            with self.subTest(name=name), self.assertRaises(StewardError) as raised:
                validate([job(name)], True)
            self.assertEqual(str(raised.exception), NAME_REFUSED)
        # The longest name the old rule accepted (151 characters before `.zip`) still passes, with a `!` too.
        validate([job("a" * 151 + ".zip")], True)
        validate([job("!" + "a" * 151 + ".zip")], True)

    def test_a_refused_name_is_a_manual_download_error_marked_without_the_checksum_tail(self):
        with self.assertRaises(StewardError) as raised:
            validate([job("bad/name.zip")], True)
        error = raised.exception
        self.assertEqual(type(error).__name__, "DownloadNameRefused")
        self.assertEqual((str(error), error.issue_kind), (NAME_REFUSED, "publisher_interaction"))
        self.assertIs(getattr(error, "manual_download", None), True)
        self.assertIs(getattr(error, "checksum_tail", None), False)
        # Neutral: no checksum claim and no button name (the result card and row show the real controls).
        self.assertNotIn("SHA-256", str(error))
        self.assertNotIn('"Import', str(error))

    def test_a_manual_download_error_passes_through_unless_typed_unchanged(self):
        with self.assertRaises(StewardError) as raised:
            validate([job("Bad#Name-2.0.zip")], True)
        refused = raised.exception
        # The same object, so its `checksum_tail` marker survives the background route (curseforge.download).
        self.assertIs(PublisherDownloadRequired.unless_typed(refused), refused)
        already = PublisherDownloadRequired("Open the release page.")
        self.assertIs(PublisherDownloadRequired.unless_typed(already), already)
        # Every other error as before: untyped (and a typed publisher interaction) -> the manual route; any other
        # typed cause is returned as it is.
        for error in (StewardError("Publisher fetch failed."), OSError("reset"), publisher_browser.BrowserVerificationRequired()):
            with self.subTest(error=error):
                replacement = PublisherDownloadRequired.unless_typed(error)
                self.assertIsInstance(replacement, PublisherDownloadRequired)
                self.assertEqual(str(replacement), str(error))
                self.assertFalse(hasattr(replacement, "checksum_tail"))
        for kind in ("low_space", "storage_unavailable", "invalid_archive", "unknown"):
            typed = StewardError("typed", issue_kind=kind)
            with self.subTest(kind=kind):
                self.assertIs(PublisherDownloadRequired.unless_typed(typed), typed)

    def test_project_and_file_id_checks_keep_their_message_and_stay_untyped(self):
        for changes in ({"project_id": None}, {"file_id": None}):
            with self.subTest(changes=changes), self.assertRaises(StewardError) as raised:
                validate([job(BUGGRABBER, **changes)], True)
            self.assertEqual((str(raised.exception), raised.exception.issue_kind), ("Invalid ZIP selection.", None))

    def test_the_bang_name_is_matched_on_the_cdn_and_saved_as_its_own_file(self):
        # Both download helpers compare the CDN URL's last segment (plain or URL-encoded) with the exact name.
        for url in ("https://mediafilez.forgecdn.net/files/6123/456/!BugGrabber-v12.1.3.zip",
                    "https://mediafilez.forgecdn.net/files/6123/456/%21BugGrabber-v12.1.3.zip"):
            with self.subTest(url=url):
                self.assertTrue(cdn_download_matches(url, 6123456, BUGGRABBER))
        self.assertFalse(cdn_download_matches("https://mediafilez.forgecdn.net/files/6123/456/BugGrabber-v12.1.3.zip",
                                              6123456, BUGGRABBER))
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as temporary:
            staging, directory = Path(temporary, "staging"), Path(temporary, "out")
            staging.mkdir()
            directory.mkdir()
            (staging / BUGGRABBER).write_bytes(b"PK\x05\x06" + bytes(18))
            receipt = {"key": "bug-grabber", "project_id": 12, "file_id": 6123456, "filename": BUGGRABBER,
                       "file_page": job(BUGGRABBER)["file_page"],
                       "source": "https://mediafilez.forgecdn.net/files/6123/456/%21BugGrabber-v12.1.3.zip"}
            row = firefox_receipt(receipt, job(BUGGRABBER), directory, staging)
            self.assertNotIn("reason", row)
            self.assertEqual([path.name for path in directory.iterdir()], [BUGGRABBER])


class FixtureIsolationTests(unittest.TestCase):
    def test_this_file_makes_every_temporary_directory_under_the_tests_folder(self):
        # Never the system TEMP: each temporary file or directory names its parent (dir=), as UpdateFixture does.
        makers = {"TemporaryDirectory", "mkdtemp", "mkstemp", "NamedTemporaryFile", "TemporaryFile", "gettempdir"}
        calls = [node for node in ast.walk(ast.parse(Path(__file__).read_text(encoding="utf-8")))
                 if isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", None)) in makers]
        self.assertTrue(calls)
        for call in calls:
            with self.subTest(line=call.lineno):
                self.assertIn("dir", [keyword.arg for keyword in call.keywords])


class ManualFixture(UpdateFixture):
    """End to end through the bridge's start_job / resume_update; only the publisher browser is a stand-in."""

    def setUp(self):
        super().setUp()
        launch = patch("desktop_bridge.launch", return_value={"message": "Launch requested"})
        launch.start()
        self.addCleanup(launch.stop)

    def start(self, keys):
        _, _, fingerprint = desktop_updates.selection(self.desktop)
        job = self.desktop.request("start_job", {"action": "update", "payload": {
            "keys": keys, "fingerprint": fingerprint, "play": False}})
        self.desktop.join_workers()
        return job["id"], self.desktop.job_status()

    def resume(self, job_id, key, path):
        job = self.desktop.request("resume_update", {"job_id": job_id, "package_id": key, "path": str(path)})
        self.desktop.join_workers()
        return job["id"], self.desktop.job_status()

    def curseforge(self, slug, folder, release_name):
        source = f"https://www.curseforge.com/wow/addons/{slug}"
        self.library.change(self.library.inspect(self.create_zip(folder, "1.0"), name=folder, source=source, version="1.0"))
        packages = self.library.read()["packages"]
        key = next(key for key, row in packages.items() if row["name"] == folder)
        newer = self.create_zip(folder, "2.0")
        archive = self.root / "released" / release_name.replace("/", "_")
        archive.parent.mkdir(exist_ok=True)
        newer.replace(archive)
        asset = {"id": 6123456, "project_id": 12, "version": "v12.1.3", "name": release_name,
                 "url": source + "/files/6123456", "changelog_url": source + "/files/6123456", "notes": "",
                 "beta": False, "provider": "curseforge", "flavour": "Forever", "game_version": "1.60.1"}
        cache = self.desktop.cache()
        cache["items"][key] = {"state": "Available", "candidate": asset, "installed": identity(packages[key])}
        write_json(self.desktop.cache_file(), cache)
        return key, archive

    def browser(self, archive, seen):
        """The publisher browser's contract: the real `validate`, then the exact file saved under its name."""
        def run(queue, home, directory=None, progress=None, preferred=None, session=None):
            seen.append([row.get("name") for row in queue])
            validate(queue, bool(directory))
            row, = queue
            (Path(directory) / row["name"]).write_bytes(archive.read_bytes())
            return {row["key"]: {"key": row["key"], "project_id": row["project_id"], "file_id": row["file_id"],
                                 "filename": row["name"], "file_page": row["file_page"]}}
        return run


class BackgroundNameRefusalTests(ManualFixture):
    def test_buggrabber_named_with_a_leading_bang_updates_in_the_background(self):
        key, archive = self.curseforge("bug-grabber", "BugGrabber", BUGGRABBER)
        seen = []
        with patch("portable_steward.curseforge.run", side_effect=self.browser(archive, seen)):
            _, status = self.start([key])
        item, = status["items"]
        self.assertEqual(seen, [[BUGGRABBER]])
        self.assertEqual((status["state"], item["state"]), ("complete", "installed"), item.get("message"))
        self.assertNotIn(NO_CHECKSUM, item["message"])
        row = self.library.read()["packages"][key]
        self.assertEqual((row["version"], row["archive_sha256"]), ("v12.1.3", digest(archive)))

    def refused(self, slug, folder, name):
        key, archive = self.curseforge(slug, folder, name)
        with patch("portable_steward.curseforge.run", side_effect=self.browser(archive, [])):
            job_id, status = self.start([key])
        item, = status["items"]
        self.assertEqual(item["state"], "manual_required", item.get("message"))
        self.assertEqual((item["issue"]["kind"], item["issue"]["action"]),
                         ("publisher_interaction", ISSUE_ACTIONS["publisher_interaction"]))
        # Its own message only: no checksum tail, so no claim about SHA-256 and no button named for another route.
        self.assertEqual(item["message"], NAME_REFUSED)
        self.assertEqual(item["issue"]["message"], NAME_REFUSED)
        self.assertNotIn(NO_CHECKSUM, status["message"])
        # The engine's retry view lists it, so the result card offers its import (jobResults.manualImport).
        self.assertIn(key, status["retry"]["retryable"])
        self.assertEqual(self.library.read()["packages"][key]["version"], "1.0")
        return key, archive, job_id, item

    def test_a_name_only_the_background_download_refuses_keeps_the_import_and_resume_route(self):
        # `#` the background rule refuses, but the manual route accepts this exact CurseForge file name.
        key, archive, job_id, item = self.refused("hash-name", "HashName", "Bad#Name-2.0.zip")
        self.assertEqual((item["manual_import_available"], item["manual_verification"]), (True, "user_selected_zip"))
        self.assertEqual(item["release_file"], "Bad#Name-2.0.zip")
        # "Import downloaded ZIP & resume": the hand-downloaded ZIP under its exact name installs this release.
        _, status = self.resume(job_id, key, archive)
        item, = status["items"]
        self.assertEqual(item["state"], "installed", item.get("message"))
        self.assertEqual(self.library.read()["packages"][key]["version"], "v12.1.3")

    def test_a_name_no_route_can_resume_offers_the_separate_import_without_the_tail(self):
        # A path separator: neither the background nor the resume rule accepts it, so the card's step is
        # 'unverifiable' and offers "Import downloaded ZIP" (manualImport.test.ts), the separate review.
        _, _, _, item = self.refused("bad-name", "BadName", "bad/name.zip")
        self.assertIs(item["manual_import_available"], False)

    def test_a_genuine_publisher_step_without_any_manual_verification_keeps_the_tail(self):
        key, _ = self.candidate("Echo")
        cache = self.desktop.cache()
        del cache["items"][key]["candidate"]["sha256"]  # A GitHub release with no publisher checksum.
        write_json(self.desktop.cache_file(), cache)
        with patch("portable_steward.publishers.download", side_effect=OSError("Publisher needs interaction")):
            _, status = self.start([key])
        item, = status["items"]
        self.assertEqual((item["state"], item["issue"]["kind"]), ("manual_required", "publisher_interaction"))
        self.assertFalse(item["manual_import_available"])
        self.assertIn(NO_CHECKSUM, item["message"])
        self.assertEqual(item["issue"]["message"], item["message"])

    def test_the_user_selected_zip_tail_is_for_the_publisher_step_never_for_a_chosen_zip_that_failed(self):
        key, archive = self.curseforge("foxtrot", "Foxtrot", "Foxtrot-2.0.zip")
        challenge = {"foxtrot": {"key": "foxtrot", "reason": publisher_browser.CHALLENGE}}
        with patch("portable_steward.curseforge.run", return_value=challenge):
            job_id, status = self.start([key])
        item, = status["items"]
        self.assertEqual((item["state"], item["manual_verification"]), ("manual_required", "user_selected_zip"))
        self.assertIn(NO_CHECKSUM, item["message"])
        self.assertIn("named exactly Foxtrot-2.0.zip", item["message"])
        # A hand-picked ZIP under another name fails with its own reason only.
        renamed = self.root / "Foxtrot-2.0 (1).zip"
        renamed.write_bytes(archive.read_bytes())
        _, status = self.resume(job_id, key, renamed)
        item, = status["items"]
        self.assertEqual((item["state"], item["issue"]["kind"]), ("manual_required", "invalid_archive"))
        self.assertIn("Choose the ZIP named Foxtrot-2.0.zip", item["message"])
        for text in (item["message"], item["issue"]["message"]):
            self.assertNotIn(NO_CHECKSUM, text)
            self.assertNotIn("to resume it", text)


APP = (Path(__file__).resolve().parents[1] / "tools" / "desktop" / "src" / "App.tsx").read_text(encoding="utf-8")
REVIEW, RESUME = "Import downloaded ZIP", "Import downloaded ZIP & resume"


class CopyNamesRealButtonsTests(ManualFixture):
    """Part C: the missing-checksum copy names the real buttons exactly, and each is a button in App.tsx."""

    def assert_button(self, label):
        self.assertIn(f">{label}</button>", APP)

    def test_a_release_without_any_manual_verification_names_the_import_button(self):
        key, _ = self.candidate("Golf")
        cache = self.desktop.cache()
        del cache["items"][key]["candidate"]["sha256"]
        write_json(self.desktop.cache_file(), cache)
        with patch("portable_steward.publishers.download", side_effect=OSError("Publisher needs interaction")):
            _, status = self.start([key])
        item, = status["items"]
        self.assertIn(NO_CHECKSUM, item["message"])
        self.assertIn(f'"{REVIEW}"', item["message"])
        self.assertIn("from the release page", item["message"])
        self.assertNotIn("separately review", item["message"])
        self.assert_button(REVIEW)

    def test_a_curseforge_resume_names_both_import_buttons_and_keeps_its_facts(self):
        key, _ = self.curseforge("hotel", "Hotel", "Hotel-2.0.zip")
        challenge = {"hotel": {"key": "hotel", "reason": publisher_browser.CHALLENGE}}
        with patch("portable_steward.curseforge.run", return_value=challenge):
            _, status = self.start([key])
        message = status["items"][0]["message"]
        self.assertIn(f'"{RESUME}"', message)
        self.assertIn(f'"{REVIEW}"', message)  # the addon row's separate review, not only the resume label
        for fact in (NO_CHECKSUM, "named exactly Hotel-2.0.zip", "every content check",
                     "not verified against a publisher checksum"):
            self.assertIn(fact, message)
        self.assert_button(RESUME)
        self.assert_button(REVIEW)

    def test_a_chosen_zip_for_a_release_without_verification_names_the_import_button(self):
        from addon_workflow import Workflow
        key, archive = self.candidate("India")
        asset = dict(self.desktop.cache()["items"][key]["candidate"])
        del asset["sha256"]
        with self.assertRaises(StewardError) as raised:
            Workflow(self.library).prepare("https://github.com/example/India", asset=asset, name="India",
                                           package_id=key, path=archive)
        self.assertIn(NO_CHECKSUM, str(raised.exception))
        self.assertIn(f'"{REVIEW}"', str(raised.exception))
        self.assertNotIn("separate ZIP review", str(raised.exception))
        self.assert_button(REVIEW)


if __name__ == "__main__":
    unittest.main()
