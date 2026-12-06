"""AW-01 Slice 3: reuse of unchanged TOC *header metadata* on disposable folders.

A cache hit only means the selected TOC's path, size, modification time and file
id still match a header already read. It is never file-integrity proof.
"""

from contextlib import ExitStack
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from portable_steward import library as library_module
from portable_steward.library import Game, Library, TocHeaderCache, toc_fields


class TocReads:
    """Count TOC opens so a header reuse can be told apart from a reread.

    The cached path opens through ``open_toc`` (no-follow); the
    uncached path still uses ``Path.open``. Both are counted.
    """

    def __init__(self, before_open=None):
        self.names = []
        self.before_open = before_open

    def __enter__(self):
        real_path_open, real_open_toc = Path.open, library_module.open_toc

        def counting(path, *args, **kwargs):
            if path.suffix.casefold() == ".toc":
                self.names.append(path.name)
            return real_path_open(path, *args, **kwargs)

        def counting_toc(toc):
            self.names.append(toc.name)
            if self.before_open:
                self.before_open(toc)
            return real_open_toc(toc)

        self.patchers = [patch.object(Path, "open", counting),
                         patch.object(library_module, "open_toc", counting_toc)]
        for patcher in self.patchers:
            patcher.start()
        return self

    def __exit__(self, *exc):
        for patcher in reversed(self.patchers):
            patcher.stop()


class LinkView:
    """Report chosen paths as links through the library's ``is_link`` helper.

    Windows test hosts cannot create real symlinks without privilege (WinError
    1314), so this exercises the same link-rejection branches without one.
    """

    def __init__(self, *linked):
        self.linked = {os.path.normcase(os.path.abspath(path)) for path in linked}
        self.real = library_module.is_link

    def add(self, path):
        self.linked.add(os.path.normcase(os.path.abspath(path)))

    def __call__(self, path):
        return os.path.normcase(os.path.abspath(path)) in self.linked or self.real(path)


class TocHeaderCacheTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.game = Game(self.root / "game/_forever_", "1.60.1.70938")
        self.game.addons.mkdir(parents=True)
        self.library = Library(self.root / "manager", self.game)
        self.folder = self.addon("Other", "## Interface: 16001\n## Title: Other\n## Version: 1.0\n")

    def addon(self, name, header):
        folder = self.game.addons / name
        folder.mkdir(exist_ok=True)
        (folder / f"{name}.toc").write_text(header, encoding="utf-8")
        return folder

    def entries(self):
        return self.library.toc_headers.entries

    def test_unchanged_toc_header_is_reused_without_reopening(self):
        with TocReads() as reads:
            first = self.library.toc_fields(self.folder)
            second = self.library.toc_fields(self.folder)
            _, other = self.library.inventory()
            _, again = self.library.inventory()
        self.assertEqual(first, ({"interface": "16001", "title": "Other", "version": "1.0"}, True))
        self.assertEqual(second, first)
        self.assertEqual(other, again)
        self.assertEqual(other, [("Other", "Other", "1.0")])
        self.assertEqual(reads.names, ["Other.toc"])

    def test_cached_header_is_a_copy_not_shared_state(self):
        fields, _ = self.library.toc_fields(self.folder)
        fields["title"] = "Edited by a caller"
        self.assertEqual(self.library.toc_fields(self.folder)[0]["title"], "Other")

    def test_size_change_invalidates_header(self):
        self.library.toc_fields(self.folder)
        (self.folder / "Other.toc").write_text("## Interface: 16001\n## Title: Other\n## Version: 1.10\n", encoding="utf-8")
        with TocReads() as reads:
            fields, compatible = self.library.toc_fields(self.folder)
        self.assertEqual(reads.names, ["Other.toc"])
        self.assertEqual(fields["version"], "1.10")
        self.assertTrue(compatible)

    def test_same_size_with_new_modification_time_invalidates_header(self):
        toc = self.folder / "Other.toc"
        self.library.toc_fields(self.folder)
        before = toc.stat()
        toc.write_text("## Interface: 16001\n## Title: Other\n## Version: 2.0\n", encoding="utf-8")
        os.utime(toc, ns=(before.st_atime_ns, before.st_mtime_ns + 5_000_000_000))
        self.assertEqual(toc.stat().st_size, before.st_size)
        with TocReads() as reads:
            fields, _ = self.library.toc_fields(self.folder)
        self.assertEqual(reads.names, ["Other.toc"])
        self.assertEqual(fields["version"], "2.0")

    def test_newly_preferred_toc_replaces_cached_selection(self):
        self.library.toc_fields(self.folder)
        (self.folder / "Other_Camelot.toc").write_text("## Interface: 16001\n## Title: Camelot\n", encoding="utf-8")
        self.assertEqual(self.library.toc_fields(self.folder)[0]["title"], "Camelot")

    def test_linked_folder_is_not_followed_or_cached(self):
        outside = self.root / "outside/Linked"
        outside.mkdir(parents=True)
        (outside / "Linked.toc").write_text("## Interface: 16001\n## Title: Target\n", encoding="utf-8")
        linked = self.game.addons / "Linked"
        try:
            os.symlink(outside, linked, target_is_directory=True)
        except (OSError, NotImplementedError) as error:
            self.skipTest(f"links unavailable: {error}")
        with TocReads() as reads:
            self.assertEqual(self.library.toc_fields(linked), ({}, False))
            _, other = self.library.inventory()
        self.assertEqual(reads.names, ["Other.toc"])
        self.assertIn(("Linked", "Linked", ""), other)
        self.assertNotIn(os.path.normcase(os.path.abspath(linked)), self.entries())

    def test_linked_toc_is_not_followed_and_drops_earlier_header(self):
        toc = self.folder / "Other.toc"
        self.library.toc_fields(self.folder)
        target = self.root / "outside.toc"
        shutil.copy2(toc, target)
        toc.unlink()
        try:
            os.symlink(target, toc)
        except (OSError, NotImplementedError) as error:
            self.skipTest(f"links unavailable: {error}")
        with TocReads() as reads:
            self.assertEqual(self.library.toc_fields(self.folder), ({}, False))
        self.assertEqual(reads.names, [])
        self.assertEqual(self.entries(), {})

    def test_mocked_linked_folder_is_not_globbed_opened_or_cached(self):
        key = os.path.normcase(os.path.abspath(self.folder))
        self.library.toc_fields(self.folder)
        self.assertIn(key, self.entries())
        real_glob = Path.glob
        globbed = []

        def tracking_glob(path, *args, **kwargs):
            globbed.append(path.name)
            return real_glob(path, *args, **kwargs)

        # Change the TOC so a cache hit could not hide an enumeration or read.
        (self.folder / "Other.toc").write_text("## Interface: 16001\n## Title: Behind link\n", encoding="utf-8")
        with patch.object(library_module, "is_link", LinkView(self.folder)), \
             patch.object(Path, "glob", tracking_glob), TocReads() as reads:
            self.assertEqual(self.library.toc_fields(self.folder), ({}, False))
            _, other = self.library.inventory()
        self.assertEqual(globbed, [])
        self.assertEqual(reads.names, [])
        self.assertNotIn(key, self.entries())
        self.assertEqual(other, [("Other", "Other", "")])

    def test_mocked_toc_that_becomes_a_link_during_read_is_discarded(self):
        toc = self.folder / "Other.toc"
        key = os.path.normcase(os.path.abspath(self.folder))
        self.library.toc_fields(self.folder)
        toc.write_text("## Interface: 16001\n## Title: Swapped title\n## Version: 9\n", encoding="utf-8")
        links = LinkView()
        with patch.object(library_module, "is_link", links), TocReads(before_open=links.add) as reads:
            self.assertEqual(self.library.toc_fields(self.folder), ({}, False))
        self.assertEqual(reads.names, ["Other.toc"])
        self.assertNotIn(key, self.entries())

        # Once the path is ordinary again it is read fresh, never from the discarded read.
        with TocReads() as reads:
            fields, compatible = self.library.toc_fields(self.folder)
        self.assertEqual(reads.names, ["Other.toc"])
        self.assertEqual((fields["title"], compatible), ("Swapped title", True))
        self.assertIn(key, self.entries())

    def test_toc_replaced_by_another_file_during_read_is_discarded(self):
        toc = self.folder / "Other.toc"
        self.library.toc_fields(self.folder)
        toc.write_text("## Interface: 16001\n## Title: Inspected\n", encoding="utf-8")
        other = self.root / "other.toc"
        other.write_text("## Interface: 16001\n## Title: Substitute file\n", encoding="utf-8")

        def replace_after_open(path):
            # Rename a different file over the path once it has been inspected.
            os.replace(other, path)

        with TocReads(before_open=replace_after_open):
            self.assertEqual(self.library.toc_fields(self.folder), ({}, False))
        self.assertEqual(self.entries(), {})

    def test_substitute_opened_then_restored_before_path_check_is_discarded(self):
        # The path is swapped to a same-size, same-mtime file just for the open and
        # swapped back before the post-read path check, so only the opened file's
        # own identity (device and file id) can tell the two apart.
        toc = self.folder / "Other.toc"
        key = os.path.normcase(os.path.abspath(self.folder))
        toc.write_text("## Interface: 16001\n## Title: Original\n", encoding="utf-8")
        substitute = self.root / "substitute.toc"
        substitute.write_text("## Interface: 16001\n## Title: Imposter\n", encoding="utf-8")
        before = toc.stat()
        os.utime(substitute, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.assertEqual(substitute.stat().st_size, before.st_size)
        self.assertEqual(substitute.stat().st_mtime_ns, before.st_mtime_ns)
        token = library_module.toc_token(toc)
        aside = self.root / "aside.toc"
        real_open_toc = library_module.open_toc

        def substitute_then_restore(path):
            os.replace(path, aside)
            os.replace(substitute, path)
            try:
                return real_open_toc(path)
            finally:
                os.replace(path, substitute)
                os.replace(aside, path)

        with patch.object(library_module, "open_toc", substitute_then_restore):
            self.assertEqual(self.library.toc_fields(self.folder), ({}, False))
        self.assertEqual(library_module.toc_token(toc), token)  # the path checks alone would pass
        self.assertNotIn(key, self.entries())

        with TocReads() as reads:
            fields, compatible = self.library.toc_fields(self.folder)
        self.assertEqual(reads.names, ["Other.toc"])
        self.assertEqual((fields["title"], compatible), ("Original", True))
        self.assertEqual(self.library.toc_fields(self.folder)[0]["title"], "Original")

    def test_toc_removed_during_read_is_discarded(self):
        self.library.toc_fields(self.folder)
        (self.folder / "Other.toc").write_text("## Interface: 16001\n## Title: Gone\n", encoding="utf-8")
        with TocReads(before_open=lambda path: path.unlink()):
            self.assertEqual(self.library.toc_fields(self.folder), ({}, False))
        self.assertEqual(self.entries(), {})

    def test_real_link_swapped_in_before_open_is_not_followed(self):
        # Windows opens with FILE_FLAG_OPEN_REPARSE_POINT; elsewhere O_NOFOLLOW is needed.
        if os.name != "nt" and not getattr(os, "O_NOFOLLOW", 0):
            self.skipTest("no O_NOFOLLOW; the post-read link and identity checks are the guard")
        target = self.root / "outside.toc"
        target.write_text("## Interface: 16001\n## Title: Outside target\n", encoding="utf-8")

        def swap_to_link(path):
            path.unlink()
            os.symlink(target, path)

        probe = self.root / "probe"
        try:
            os.symlink(target, probe)
        except (OSError, NotImplementedError) as error:
            self.skipTest(f"links unavailable: {error}")
        probe.unlink()
        with TocReads(before_open=swap_to_link) as reads:
            self.assertEqual(self.library.toc_fields(self.folder), ({}, False))
        self.assertEqual(reads.names, ["Other.toc"])
        self.assertEqual(self.entries(), {})

    def test_cached_open_requests_no_follow(self):
        flags = []
        if os.name == "nt":
            # Windows does not use os.open (O_NOFOLLOW is 0 there); CreateFileW must be
            # asked to open the final reparse point itself.
            real = library_module.create_file

            def recording(kernel, path, flag):
                flags.append(flag)
                return real(kernel, path, flag)

            with patch.object(library_module, "create_file", recording):
                fields, _ = self.library.toc_fields(self.folder)
            required = library_module.FILE_FLAG_OPEN_REPARSE_POINT
        else:
            real = os.open

            def recording(path, flag, *args, **kwargs):
                flags.append(flag)
                return real(path, flag, *args, **kwargs)

            with patch.object(library_module.os, "open", recording):
                fields, _ = self.library.toc_fields(self.folder)
            required = getattr(os, "O_NOFOLLOW", 0)
        self.assertEqual(fields["title"], "Other")
        self.assertEqual(len(flags), 1)
        self.assertEqual(flags[0] & required, required)

    def test_missing_or_replaced_folder_never_returns_stale_header(self):
        self.library.toc_fields(self.folder)
        shutil.rmtree(self.folder)
        self.assertEqual(self.library.toc_fields(self.folder), ({}, False))
        self.assertEqual(self.entries(), {})

        self.folder.write_text("not a folder", encoding="utf-8")
        self.assertEqual(self.library.toc_fields(self.folder), ({}, False))

        self.folder.unlink()
        self.addon("Other", "## Interface: 16001\n## Title: Replaced folder\n")
        fields, _ = self.library.toc_fields(self.folder)
        self.assertEqual(fields, {"interface": "16001", "title": "Replaced folder"})

    def test_toc_replaced_by_non_regular_entry_is_not_reused(self):
        toc = self.folder / "Other.toc"
        self.library.toc_fields(self.folder)
        toc.unlink()
        toc.mkdir()
        self.assertEqual(self.library.toc_fields(self.folder), ({}, False))
        self.assertEqual(self.entries(), {})

    def test_header_metadata_only_no_integrity_claim(self):
        # Changing a non-TOC addon file is invisible to the header cache by design.
        (self.folder / "Core.lua").write_text("print('one')", encoding="utf-8")
        first = self.library.toc_fields(self.folder)
        (self.folder / "Core.lua").write_text("print('tampered')", encoding="utf-8")
        self.assertEqual(self.library.toc_fields(self.folder), first)
        self.assertEqual(set(first[0]), {"interface", "title", "version"})
        self.assertFalse(hasattr(self.library.toc_headers, "verified"))

    def test_cache_is_bounded_and_per_library(self):
        cache = TocHeaderCache(limit=2)
        for name in ("A", "B", "C"):
            toc_fields(self.addon(name, f"## Interface: 16001\n## Title: {name}\n"), "16001", cache=cache)
        self.assertEqual(len(cache.entries), 2)
        self.assertEqual([Path(key).name.casefold() for key in cache.entries], ["b", "c"])
        other = Library(self.root / "manager", self.game)
        self.assertIsNot(other.toc_headers, self.library.toc_headers)
        self.assertEqual(other.toc_headers.entries, {})

    def test_uncached_toc_fields_still_reads_every_time(self):
        with TocReads() as reads:
            toc_fields(self.folder, "16001")
            toc_fields(self.folder, "16001")
        self.assertEqual(reads.names, ["Other.toc", "Other.toc"])


class FakeKernel:
    """Stand-in kernel32 so the Windows open path runs on any host.

    A "handle" is a real read-only descriptor; ``attributes`` is what
    GetFileInformationByHandle reports for it.
    """

    def __init__(self, attributes):
        self.attributes = attributes
        self.requests = []
        self.closed = []

    def CreateFileW(self, path, access, share, security, disposition, flags, template):
        self.requests.append((path, access, share, disposition, flags))
        return os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0))

    def GetFileInformationByHandle(self, handle, information):
        information._obj.attributes = self.attributes
        return 1

    def CloseHandle(self, handle):
        self.closed.append(handle)
        os.close(handle)
        return 1


class FakeMsvcrt:
    def __init__(self):
        self.converted = []

    def open_osfhandle(self, handle, flags):
        self.converted.append(handle)
        return handle


class WindowsTocOpenTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.game = Game(self.root / "game/_forever_", "1.60.1.70938")
        self.folder = self.game.addons / "Other"
        self.folder.mkdir(parents=True)
        self.toc = self.folder / "Other.toc"
        self.toc.write_text("## Interface: 16001\n## Title: Link target\n", encoding="utf-8")
        self.msvcrt = FakeMsvcrt()

    def windows(self, kernel):
        stack = ExitStack()
        stack.enter_context(patch.object(library_module, "windows_kernel", lambda: kernel))
        stack.enter_context(patch.dict(sys.modules, {"msvcrt": self.msvcrt}))
        return stack

    def test_windows_open_requests_reparse_point_and_reads_ordinary_file(self):
        kernel = FakeKernel(attributes=0x20)  # FILE_ATTRIBUTE_ARCHIVE
        with self.windows(kernel), library_module.open_toc_windows(self.toc) as stream:
            self.assertIn("Link target", stream.read())
        [(path, access, share, disposition, flags)] = kernel.requests
        self.assertEqual(path, str(self.toc))
        self.assertEqual(flags & library_module.FILE_FLAG_OPEN_REPARSE_POINT,
                         library_module.FILE_FLAG_OPEN_REPARSE_POINT)
        self.assertEqual(disposition, 3)  # OPEN_EXISTING
        self.assertEqual(len(self.msvcrt.converted), 1)
        self.assertEqual(kernel.closed, [])  # the descriptor owned and closed the handle

    def test_windows_reparse_or_directory_handle_is_closed_unread(self):
        for attributes in (0x400 | 0x20, 0x10):  # reparse point (link), directory
            with self.subTest(attributes=hex(attributes)):
                kernel = FakeKernel(attributes)
                with self.windows(kernel), self.assertRaises(OSError):
                    library_module.open_toc_windows(self.toc)
                self.assertEqual(len(kernel.requests), 1)
                self.assertEqual(len(kernel.closed), 1)
                self.assertEqual(self.msvcrt.converted, [])

    def test_windows_link_handle_is_never_returned_or_cached(self):
        library = Library(self.root / "manager", self.game)
        kernel = FakeKernel(attributes=0x400)
        with self.windows(kernel), patch.object(library_module, "open_toc", library_module.open_toc_windows):
            self.assertEqual(library.toc_fields(self.folder), ({}, False))
        self.assertEqual(len(kernel.closed), 1)
        self.assertEqual(self.msvcrt.converted, [])
        self.assertEqual(library.toc_headers.entries, {})


if __name__ == "__main__":
    unittest.main()
