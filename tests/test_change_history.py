"""Offline history from exact transaction receipts."""
from hashlib import sha256
import os
from pathlib import Path
import shutil
import sys
import time
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from addon_files import read_json, write_json
from portable_steward.change_history import ChangeHistory, MAX_NOTES, note_coverage, with_cached_notes
from portable_steward.library import Game, Library
from public_changelogs import CACHE_SECONDS, ELLESMERE, attach, cache_path, select

ELLESMERE_RELEASE = "https://github.com/EllesmereGaming/EllesmereUI/releases/tag/3.0"
ROWS = [{"version": v, "notes": "Saved notes for " + v} for v in ("3.1", "3.0", "2.0", "1.0")]
KEY = "c" * 32
FOLDERS = {"Example": "d" * 64}


class ChangeHistoryTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.library = Library(self.home, Game(self.home / "first-wow", "1.60.1.70938"))
        self.token = "a" * 32
        self.entry = {"id": KEY, "name": "Example", "from_version": "1", "to_version": "3",
                      "url": "https://github.com/example/addon/releases/tag/v3", "notes": "Target notes"}

    def receipt(self, before="1", after="3", prove=True):
        """A committed update receipt and, unless prove is False, the library's completed proof of it."""
        row = {"name": "Example", "source": "https://github.com/example/addon", "folders": FOLDERS}
        path = self.home / "recovery" / self.token / "receipt.json"
        write_json(path, {**self.library.recovery_target(), "action": "update", "before": FOLDERS, "after": FOLDERS,
                          "completed_at": "2026-11-26T00:00:00+00:00",
                          "packages_before": {KEY: {**row, "version": before}},
                          "packages_after": {KEY: {**row, "version": after}}})
        if prove:
            state = self.library.read()
            state["completed_history"] = [{"id": self.token, "sha256": sha256(path.read_bytes()).hexdigest()},
                                          *state.get("completed_history", [])]
            write_json(self.library.file, state)
        return path

    def test_history_reopens_with_only_confirmed_installation_receipts(self):
        history = ChangeHistory(self.library)
        self.assertFalse(history.record(self.token, self.entry))
        self.receipt()
        self.assertFalse(history.record(self.token, {**self.entry, "to_version": "2"}))
        self.assertTrue(history.record(self.token, self.entry))
        self.assertTrue(history.record(self.token, self.entry))
        row, = ChangeHistory(self.library).entries()
        self.assertEqual(row["receipt"], self.token)
        self.assertEqual(row["coverage"], "exact_release")
        self.assertEqual(row["notes"], "Target notes")
        second = Library(self.home, Game(self.home / "second-wow", "1.60.1.70938"))
        self.assertFalse(ChangeHistory(second).record(self.token, self.entry))
        self.assertEqual(ChangeHistory(second).entries(), [])

    def test_receipt_file_without_a_completed_proof_is_refused(self):
        history = ChangeHistory(self.library)
        path = self.receipt(prove=False)
        self.assertFalse(history.record(self.token, self.entry))  # A receipt file alone proves nothing.
        write_json(self.library.file, {**self.library.read(), "completed_history": [{"id": self.token, "sha256": "0" * 64}]})
        self.assertFalse(history.record(self.token, self.entry))  # Nor does a proof of different bytes.
        write_json(self.library.file, {**self.library.read(), "completed_history": [{"id": "b" * 32, "sha256":
                                       sha256(path.read_bytes()).hexdigest()}]})
        self.assertFalse(history.record(self.token, self.entry))  # Nor a proof for another transaction.
        self.assertFalse(history.path.exists())

    def test_saved_row_needs_its_unchanged_receipt_but_not_the_rotating_proof_list(self):
        path = self.receipt()
        history = ChangeHistory(self.library)
        self.assertTrue(history.record(self.token, self.entry))
        row, = history.entries()
        self.assertEqual(row["receipt_sha256"], sha256(path.read_bytes()).hexdigest())
        write_json(self.library.file, {**self.library.read(), "completed_history": []})  # Rotated out.
        self.assertEqual(len(ChangeHistory(self.library).entries()), 1)
        record = read_json(path)
        record["packages_after"][KEY]["version"] = "4"
        write_json(path, record)  # Changed after it was verified.
        self.assertEqual(ChangeHistory(self.library).entries(), [])
        path.unlink()
        self.assertEqual(ChangeHistory(self.library).entries(), [])
        self.assertEqual(len(read_json(history.path)["entries"]), 1)  # Hidden, not rewritten by a read.

    def test_edited_row_is_hidden_when_it_no_longer_matches_its_unchanged_receipt(self):
        receipt = self.receipt()
        digest = sha256(receipt.read_bytes()).hexdigest()
        history = ChangeHistory(self.library)
        self.assertTrue(history.record(self.token, self.entry))
        saved = read_json(history.path)
        row, = saved["entries"]
        self.assertEqual(row["receipt_sha256"], digest)
        write_json(self.library.file, {**self.library.read(), "completed_history": []})  # Rotated out.
        self.assertEqual(ChangeHistory(self.library).entries(), [row])  # Unedited row still reviewable.
        for field, value in (("id", "e" * 32), ("from_version", "2"), ("to_version", "4")):
            with self.subTest(field):
                write_json(history.path, {**saved, "entries": [{**row, field: value}]})  # Same receipt and digest.
                self.assertEqual(ChangeHistory(self.library).entries(), [])
                self.assertEqual(read_json(history.path)["entries"][0][field], value)  # Hidden, not rewritten.
        self.assertEqual(sha256(receipt.read_bytes()).hexdigest(), digest)
        write_json(history.path, saved)
        self.assertEqual(ChangeHistory(self.library).entries(), [row])

    def test_long_intervening_release_never_pushes_out_the_target_notes(self):
        rows = [{"version": "3.0", "notes": "TARGET PARAGRAPH: the selected release fixes the bag bar."},
                {"version": "2.0", "notes": "older " * 2000}, {"version": "1.0", "notes": "installed"}]
        linked = select(rows, "1.0", "3.0") | {"fetched_at": "2026-11-26T00:00:00+00:00"}
        entry = attach(self.linked_entry(), linked)
        self.assertGreater(len(entry["notes"]), MAX_NOTES)
        self.assertLess(entry["notes"].index("older"), entry["notes"].index("TARGET PARAGRAPH"))
        view = note_coverage(entry)
        self.assertLessEqual(len(view["notes"]), MAX_NOTES)
        self.assertTrue(view["truncated"])
        # 2.0 was dropped from the saved excerpt, so history claims only the target release.
        self.assertEqual((view["coverage"], view["versions"]), ("exact_release", ["3.0"]))
        self.assertTrue(view["coverage_reason"].endswith("The saved text is an excerpt."))
        self.assertIn("Version 3.0\nTARGET PARAGRAPH: the selected release fixes the bag bar.", view["notes"])
        self.assertIn(f"See {ELLESMERE}", view["notes"])
        self.assertIn("Publisher patch notes: " + ELLESMERE + "\nCoverage: published_interval", view["notes"])
        self.assertIn("Earlier release notes omitted", view["notes"])
        self.assertNotIn("older", view["notes"])
        # The same excerpt is what history saves for this receipt.
        self.receipt(before="1.0", after="3.0")
        self.assertTrue(ChangeHistory(self.library).record(self.token, entry))
        row, = ChangeHistory(self.library).entries()
        self.assertEqual((row["notes"], row["truncated"]), (view["notes"], True))
        self.assertEqual((row["coverage"], row["versions"]), ("exact_release", ["3.0"]))

    def test_publisher_link_is_distinct_from_populated_notes(self):
        entry = {**self.entry, "notes": f"See the full patch notes: {ELLESMERE}"}
        view = note_coverage(entry)
        self.assertEqual(view["coverage"], "external_link")
        self.assertEqual(view["url"], ELLESMERE)
        self.assertEqual(note_coverage({"url": "file:///local/folder", "notes": ""})["coverage"], "uncaptured")
        view = note_coverage({**self.entry, "notes": "x" * (MAX_NOTES + 1)})
        self.assertEqual(len(view["notes"]), MAX_NOTES)
        self.assertTrue(view["truncated"])

    def test_release_prose_with_a_publisher_link_is_the_release_notes(self):
        view = note_coverage({**self.entry, "notes": f"Fixed the map and quest tracker. See {ELLESMERE}"})
        self.assertEqual(view["coverage"], "exact_release")
        self.assertIn("Fixed the map and quest tracker.", view["notes"])
        self.assertNotIn("versions", view)
        # Invitations to follow the link, with little else, remain a link.
        for notes in (f"See the full patch notes: {ELLESMERE}", f"Read patch notes: {ELLESMERE}.",
                      f"Check out the latest changes here: {ELLESMERE}", f"Fixed bugs and more at {ELLESMERE}"):
            with self.subTest(notes):
                self.assertEqual(note_coverage({**self.entry, "notes": notes})["coverage"], "external_link")

    def test_any_publisher_link_without_release_prose_is_a_link(self):
        github = "https://github.com/example/addon/releases/tag/2.0"
        curseforge = "https://www.curseforge.com/wow/addons/example/files/123"
        for link in (github, curseforge, ELLESMERE):
            for notes in (f"See full changelog: {link}", f"Full changelog: {link}.", f"Release notes ({link})",
                          # A version number names the release; it does not describe its changes.
                          f"Full changelog for version 3.0: {link}", f"Release notes for v1.2.3 ({link})",
                          f"Changes in versions 2.0 and 3.0: {link}"):
                with self.subTest(notes):
                    view = note_coverage({**self.entry, "notes": notes})
                    self.assertEqual(view["coverage"], "external_link")
                    self.assertEqual(view["notes"], notes)  # The text is kept, only not called release notes.
                    self.assertNotIn("versions", view)
            with self.subTest(prose=link):  # Real release prose with the same link remains the release's notes.
                view = note_coverage({**self.entry, "notes": f"Fixed the map and quest tracker. See {link}"})
                self.assertEqual(view["coverage"], "exact_release")
        self.assertEqual(note_coverage({**self.entry, "notes": "Hotfix"})["coverage"], "exact_release")
        # The release's own public URL is preferred; without one, a public URL from the notes is used.
        self.assertEqual(note_coverage({**self.entry, "notes": f"See full changelog: {curseforge}"})["url"], self.entry["url"])
        bare = {**self.entry, "url": ""}
        self.assertEqual(note_coverage({**bare, "notes": f"See full changelog: {github}."})["url"], github)
        self.assertEqual(note_coverage({**bare, "notes": f"See full changelog: {curseforge})"})["url"], curseforge)
        # A link that is not a supported public page is never surfaced as the source.
        for unsafe in ("https://evil.example/changelog", "http://github.com/example/addon/releases",
                       "https://github.com/example/addon/releases?token=1", "https://user:pw@github.com/example/addon"):
            with self.subTest(unsafe):
                view = note_coverage({**bare, "notes": f"See full changelog: {unsafe}"})
                self.assertEqual((view["coverage"], view["url"]), ("uncaptured", ""))
                self.assertNotIn(unsafe, view["coverage_reason"])

    def linked_entry(self, **changes):
        return {**self.entry, "from_version": "1.0", "to_version": "3.0", "url": ELLESMERE_RELEASE,
                "notes": f"See {ELLESMERE}", **changes}

    def linked_receipt(self):
        self.receipt(before="1.0", after="3.0")

    def cache(self, start="1.0", end="3.0"):
        write_json(cache_path(self.home, start, end), select(ROWS, start, end) | {"fetched_at": "2026-11-26T00:00:00+00:00"})
        return cache_path(self.home, start, end)

    def test_only_the_exact_cached_linked_interval_is_reused(self):
        self.linked_receipt()
        self.cache("2.0", "3.0")  # Another installed version is another interval.
        history = ChangeHistory(self.library)
        self.assertTrue(history.record(self.token, self.linked_entry()))
        self.assertEqual(history.entries()[0]["coverage"], "external_link")
        shutil.rmtree(self.home / "publisher-notes")
        self.cache()
        self.token = "b" * 32
        self.linked_receipt()
        self.assertTrue(history.record(self.token, self.linked_entry()))
        row = history.entries()[0]
        self.assertEqual((row["coverage"], row["versions"]), ("published_interval", ["2.0", "3.0"]))
        self.assertIn(f"See {ELLESMERE}", row["notes"])
        self.assertIn("Saved notes for 2.0", row["notes"])
        self.assertNotIn("Saved notes for 3.1", row["notes"])
        self.assertEqual((row["url"], row["release_url"]), (ELLESMERE, ELLESMERE_RELEASE))
        self.assertEqual(row["captured_at"], "2026-11-26T00:00:00+00:00")

    def test_leftover_capture_is_not_recorded_for_a_changed_source(self):
        self.linked_receipt()
        path = self.cache()
        expired = time.time() - CACHE_SECONDS - 60
        os.utime(path, (expired, expired))
        changed = (self.linked_entry(url="https://github.com/someone/fork/releases/tag/3.0"),
                   self.linked_entry(url="https://www.curseforge.com/wow/addons/ellesmereui", notes="Own release notes"),
                   self.linked_entry(from_version="2.0"))
        for entry in changed:
            self.assertIs(with_cached_notes(self.home, entry), entry)
        self.assertEqual(note_coverage(changed[0])["coverage"], "external_link")
        self.assertEqual(note_coverage(changed[1])["coverage"], "exact_release")
        for label, cached in (("an older cache shape", {"url": ELLESMERE, "coverage": "published_interval", "notes": "LEFTOVER"}),
                              ("a foreign page", select(ROWS, "1.0", "3.0") | {"url": "https://example.com/patch-notes"})):
            with self.subTest(label):
                write_json(path, cached)
                os.utime(path, (expired, expired))
                self.assertEqual(with_cached_notes(self.home, self.linked_entry()), self.linked_entry())

    def test_reviewed_capture_older_than_the_cache_ttl_is_still_recorded(self):
        self.linked_receipt()
        path = self.cache()
        expired = time.time() - CACHE_SECONDS - 60
        os.utime(path, (expired, expired))
        self.assertTrue(ChangeHistory(self.library).record(self.token, self.linked_entry()))
        row, = ChangeHistory(self.library).entries()
        self.assertEqual((row["coverage"], row["url"], row["release_url"]), ("published_interval", ELLESMERE, ELLESMERE_RELEASE))
        self.assertEqual(row["versions"], ["2.0", "3.0"])
        self.assertIn("Saved notes for 2.0", row["notes"])

    def test_notes_saved_with_the_selection_are_reviewable_offline_after_reopen(self):
        self.linked_receipt()
        self.assertEqual(with_cached_notes(self.home, self.linked_entry()), self.linked_entry())  # Nothing cached.
        self.cache()
        selected = with_cached_notes(self.home, self.linked_entry())
        self.assertEqual(selected, attach(self.linked_entry(), select(ROWS, "1.0", "3.0")
                                          | {"fetched_at": "2026-11-26T00:00:00+00:00"}))
        shutil.rmtree(self.home / "publisher-notes")  # Offline: no cache and no live page.
        self.assertFalse(ChangeHistory(self.library).record(self.token, {**selected, "from_version": "2.0"}))
        self.assertTrue(ChangeHistory(self.library).record(self.token, selected))
        row, = ChangeHistory(self.library).entries()
        self.assertEqual(row["coverage"], "published_interval")
        self.assertIn("Saved notes for 2.0", row["notes"])
        other = Library(self.home, Game(self.home / "second-wow", "1.60.1.70938"))
        self.assertEqual(ChangeHistory(other).entries(), [])
        self.assertFalse(ChangeHistory(other).record(self.token, selected))


if __name__ == "__main__":
    unittest.main()
