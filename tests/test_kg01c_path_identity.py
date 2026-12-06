"""KG-01c: one canonical identity for recorded and selected paths (game root, AddOns, Wow.exe, receipts).

The 8.3 cases use synthetic folders under the system TEMP with a long name, so Windows can give them a
distinct short spelling. They skip where GetShortPathNameW does not return one (not Windows, or a volume
without short names). Nothing here reads, launches or inspects a real WoW installation or Wow.exe.
"""

import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import addon_files
from addon_files import (LinkedPath, PathUnavailable, StewardError, canonical_path, location_keys,
                         process_matches, same_path, under_root)
from test_aw12_completed_undo import make_dir_link, remove_dir_link


def short_spelling(path):
    """The Windows 8.3 spelling of an existing path when it differs, else None (no short names, or not Windows)."""
    if os.name != "nt":
        return None
    import ctypes
    get_short = ctypes.windll.kernel32.GetShortPathNameW
    size = get_short(str(path), None, 0)
    buffer = ctypes.create_unicode_buffer(size)
    if not size or not get_short(str(path), buffer, size):
        return None
    return buffer.value if buffer.value.casefold() != str(path).casefold() else None


class SyntheticRoot:
    """A disposable long-named folder under the system TEMP (resolved, so its spelling is the long one)."""

    def long_root(self, label="KG01C long folder "):
        base = Path(tempfile.mkdtemp(prefix=label)).resolve()
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        return base

    def short(self, path):
        spelling = short_spelling(path)
        if spelling is None:
            self.skipTest("no distinct 8.3 spelling here (not Windows, or the volume has no short names)")
        return spelling


class ShortSpellingTests(SyntheticRoot, unittest.TestCase):
    """Windows with 8.3 names only."""

    def test_short_and_long_spellings_have_one_identity(self):
        root = self.long_root()
        (root / "Interface" / "AddOns").mkdir(parents=True)
        short = Path(self.short(root / "Interface" / "AddOns"))
        self.assertNotEqual(str(short).casefold(), str(root / "Interface" / "AddOns").casefold())
        self.assertEqual(canonical_path(short), root / "Interface" / "AddOns")
        self.assertEqual(str(canonical_path(short)), str(canonical_path(root / "Interface" / "AddOns")))
        self.assertTrue(same_path(short, root / "Interface" / "AddOns"))
        self.assertTrue(under_root(short, root))
        self.assertTrue(under_root(root / "Interface", self.short(root)))
        self.assertFalse(under_root(root, short))
        # A new destination below a short spelling becomes the long ancestor plus the remainder.
        self.assertEqual(canonical_path(short / "new" / "dest", must_exist=False), root / "Interface/AddOns/new/dest")
        self.assertIn(addon_files._spelling_key(root / "Interface/AddOns"), location_keys(short))
        self.assertIn(addon_files._spelling_key(short), location_keys(short))

    def test_junction_ancestor_is_refused_in_short_and_long_spellings(self):
        root = self.long_root()
        target = root / "real target"
        target.mkdir()
        (target / "_forever_").mkdir()
        link = root / "linked game folder"
        make_dir_link(self, target, link)
        self.addCleanup(remove_dir_link, link)
        short_link = self.short(link)
        for spelling in (link / "_forever_", Path(short_link) / "_forever_"):
            for must_exist in (True, False):
                with self.subTest(spelling=str(spelling), must_exist=must_exist), self.assertRaises(LinkedPath):
                    canonical_path(spelling, must_exist=must_exist)
            with self.subTest(spelling=str(spelling), check="location_keys"), self.assertRaises(LinkedPath):
                location_keys(spelling)

    def test_process_path_in_either_spelling_matches_either_spelling_of_the_root(self):
        root = self.long_root()
        (root / "Utils").mkdir()
        (root / "Utils" / "Helper.exe").write_bytes(b"")
        short_root = self.short(root)
        short_helper = self.short(root / "Utils" / "Helper.exe")
        for selected in (root, Path(short_root)):
            for reported in (str(root / "Utils" / "Helper.exe"), short_helper):
                with self.subTest(selected=str(selected), reported=reported):
                    self.assertTrue(process_matches(reported, roots=location_keys(selected)))
                    self.assertTrue(process_matches(reported, files=location_keys(selected / "Utils" / "Helper.exe")))

    def test_final_path_expands_a_short_spelling_of_a_missing_exe(self):
        """No resolver patching: the walk opens the short root's real folders and the kernel returns long names,
        so a missing (or unopenable) exe under a short spelling of the root is located inside the long root."""
        root = self.long_root()
        (root / "Utils").mkdir()
        short_root = self.short(root)
        self.assertEqual(addon_files._final_path(os.path.join(short_root, "Utils", "Missing.exe")),
                         str(root / "Utils" / "Missing.exe"))
        self.assertEqual(addon_files._final_path(os.path.join(short_root, "Gone", "Missing.exe")),
                         str(root / "Gone" / "Missing.exe"))


class CanonicalPathTests(SyntheticRoot, unittest.TestCase):
    """Every platform."""

    def test_existing_path_canonicalizes_to_its_resolved_spelling(self):
        root = self.long_root()
        (root / "AddOns").mkdir()
        self.assertEqual(canonical_path(root / "AddOns"), (root / "AddOns").resolve(strict=True))
        self.assertTrue(same_path(root / "AddOns", str(root / "AddOns")))
        self.assertTrue(under_root(root / "AddOns" / "not yet", root))
        self.assertFalse(under_root(root, root / "AddOns"))

    def test_relative_and_traversal_spellings_are_refused_before_any_lookup(self):
        root = self.long_root()
        for spelling in ("relative/AddOns", str(root / ".." / root.name), Path("AddOns")):
            with self.subTest(spelling=str(spelling)), patch.object(addon_files, "_resolve_existing") as resolve, \
                 self.assertRaisesRegex(StewardError, "absolute path without traversal"):
                canonical_path(spelling)
            resolve.assert_not_called()

    def test_missing_path_is_unavailable_unless_a_new_destination(self):
        root = self.long_root()
        with self.assertRaises(PathUnavailable):
            canonical_path(root / "missing")
        self.assertEqual(canonical_path(root / "missing" / "deeper", must_exist=False), root / "missing" / "deeper")

    def test_symlink_ancestor_is_refused_before_resolving(self):
        """Linux twin of the junction case: the link is found on the spelling as given, never resolved."""
        root = self.long_root()
        target = root / "real"
        (target / "AddOns").mkdir(parents=True)
        link = root / "alias"
        make_dir_link(self, target, link)
        self.addCleanup(remove_dir_link, link)
        for spelling, must_exist in ((link / "AddOns", True), (link / "AddOns" / "new", False), (link, True)):
            with self.subTest(spelling=str(spelling)), patch.object(addon_files, "_resolve_existing") as resolve:
                with self.assertRaises(LinkedPath):
                    canonical_path(spelling, must_exist=must_exist)
                resolve.assert_not_called()
        with self.assertRaises(LinkedPath):
            same_path(link / "AddOns", target / "AddOns")
        with self.assertRaises(LinkedPath):
            under_root(link / "AddOns", target)
        with self.assertRaises(LinkedPath):
            location_keys(link)

    def test_link_in_the_canonical_spelling_is_refused(self):
        """Step 4: a resolved spelling that crosses a link is refused even when the given one did not."""
        root = self.long_root()
        (root / "real").mkdir()
        link = root / "alias"
        make_dir_link(self, root / "real", link)
        self.addCleanup(remove_dir_link, link)
        with patch.object(addon_files, "_resolve_existing", return_value=link), self.assertRaises(LinkedPath):
            canonical_path(root / "real")

    def test_location_keys_keep_the_given_spelling_of_a_missing_location(self):
        keys = location_keys(Path("/games/World of Warcraft/_forever_"))
        self.assertIn(addon_files._spelling_key("/games/World of Warcraft/_forever_"), keys)


class ProcessMatchTests(unittest.TestCase):
    root = Path("/games/World of Warcraft/_forever_")

    def test_empty_path_never_matches_here(self):
        for path in (None, ""):
            with self.subTest(path=path):
                self.assertFalse(process_matches(path, roots=location_keys(self.root)))

    def test_root_and_file_matches(self):
        roots = location_keys(self.root)
        self.assertTrue(process_matches(str(self.root / "Utils" / "Helper.exe"), roots=roots))
        self.assertTrue(process_matches(str(self.root / "Wow.exe"), files=location_keys(self.root / "Wow.exe")))
        self.assertFalse(process_matches(str(self.root) + " Copy/Helper.exe", roots=roots))
        self.assertFalse(process_matches("/elsewhere/Helper.exe", roots=roots))

    def test_expanded_spelling_is_compared(self):
        """GetLongPathNameW's answer (simulated here; real 8.3 is in ShortSpellingTests) joins the comparison."""
        long_helper = str(self.root / "Utils" / "Helper.exe")
        with patch.object(addon_files, "_long_path_name", return_value=long_helper):
            self.assertTrue(process_matches("/games/WORLDO~1/_FOREV~1/Utils/Helper.exe", roots=location_keys(self.root)))

    def test_unexpandable_spelling_fails_closed_for_write_gates_only(self):
        with patch.object(addon_files, "_long_path_name", return_value=None):
            self.assertTrue(process_matches("/games/WORLDO~1/Helper.exe", roots=location_keys(self.root)))
            self.assertFalse(process_matches("/games/WORLDO~1/Helper.exe", roots=location_keys(self.root),
                                             fail_closed=False))
            # No `~` and its nearest ancestor that opens is outside the game: its own location decides.
            self.assertFalse(process_matches("/elsewhere/Helper.exe", roots=location_keys(self.root)))
            # Not a write gate: compared by its own spelling, as before.
            self.assertFalse(process_matches("/elsewhere/Helper.exe", roots=location_keys(self.root),
                                             fail_closed=False))

    def test_nothing_opens_fails_closed_for_write_gates_only(self):
        """Both seams fail (no long form, no ancestor opens): the path cannot be located, so write gates block."""
        roots = location_keys(self.root)
        with patch.object(addon_files, "_long_path_name", return_value=None), \
             patch.object(addon_files, "_final_path", return_value=None):
            for path in ("/elsewhere/Helper.exe", "/games/WOWALIAS/Helper.exe"):
                with self.subTest(path=path):
                    self.assertIsNone(addon_files.process_path_keys(path))
                    self.assertTrue(process_matches(path, roots=roots))
                    self.assertFalse(process_matches(path, roots=roots, fail_closed=False))

    def test_final_path_decides_an_unexpandable_tilde_free_path(self):
        """A tilde-free alias (simulated; real 8.3 is in ShortSpellingTests) is located by its final path."""
        roots = location_keys(self.root)
        reported = "/games/WOWALIAS/Utils/Helper.exe"
        with patch.object(addon_files, "_long_path_name", return_value=None):
            with patch.object(addon_files, "_final_path", return_value=str(self.root / "Utils" / "Helper.exe")):
                self.assertIn(addon_files._spelling_key(self.root / "Utils" / "Helper.exe"),
                              addon_files.process_path_keys(reported))
                self.assertTrue(process_matches(reported, roots=roots))
            for final in ("/games/Elsewhere/Helper.exe", str(self.root) + " Copy/Helper.exe"):
                with self.subTest(final=final), patch.object(addon_files, "_final_path", return_value=final):
                    self.assertFalse(process_matches(reported, roots=roots))

    def test_a_missing_exe_in_a_sibling_folder_does_not_block(self):
        """Real temp folders; GetLongPathNameW fails for a missing path (forced off Windows)."""
        base = Path(tempfile.mkdtemp(prefix="KG01C sibling ")).resolve()
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        (base / "_forever_").mkdir()
        (base / "_forever_ Copy").mkdir()
        roots = location_keys(base / "_forever_")
        with patch.object(addon_files, "_long_path_name", return_value=None):
            for missing in (base / "_forever_ Copy" / "Missing.exe", base / "Gone" / "Missing.exe"):
                with self.subTest(missing=str(missing)):
                    self.assertEqual(addon_files._final_path(str(missing)), str(missing))
                    self.assertFalse(process_matches(str(missing), roots=roots))
            # The same missing exe inside the game folder does block.
            self.assertTrue(process_matches(str(base / "_forever_" / "Gone" / "Missing.exe"), roots=roots))

    def test_final_path_walks_to_the_nearest_ancestor_that_opens(self):
        base = Path(tempfile.mkdtemp(prefix="KG01C final ")).resolve()
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        (base / "Utils").mkdir()
        (base / "Utils" / "Helper.exe").write_bytes(b"")
        self.assertEqual(addon_files._final_path(str(base / "Utils" / "Helper.exe")), str(base / "Utils" / "Helper.exe"))
        self.assertEqual(addon_files._final_path(str(base / "Utils" / "No" / "Such.exe")),
                         str(base / "Utils" / "No" / "Such.exe"))
        self.assertEqual(addon_files._final_path(str(base / "Utils") + os.sep), str(base / "Utils"))
        with patch.object(addon_files.os.path, "realpath", side_effect=OSError("unavailable")):
            self.assertIsNone(addon_files._final_path(str(base / "Utils" / "Helper.exe")))


if __name__ == "__main__":
    unittest.main()
