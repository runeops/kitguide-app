"""AW-11 F1: a ZIP's central directory is bounded from its end records before zipfile opens it.

zipfile.ZipFile reads the whole central directory and builds one ZipInfo per record while it opens a
file, so `addon_files.zip_index_bounds` checks the end of central directory record (and the ZIP64
locator and record) with a fixed number of bounded reads first. Crafted, malformed and truncated end
records are refused as `invalid_archive` before any zipfile call; honest archives, including one with
the longest possible comment and ZIP64 ones, still pass.
"""

import builtins
import io
from pathlib import Path
import random
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import addon_files  # noqa: E402
from addon_files import NotZipArchive, StewardError, audit_archive, zip_index_bounds  # noqa: E402
import size_policy  # noqa: E402

EOCD, LOCATOR, Z64 = b"PK\x05\x06", b"PK\x06\x07", b"PK\x06\x06"
TOC = "## Interface: 16001\n## Version: 2\n"
# The pre-parser's whole read budget: the last 22 + 65,535 bytes, then a ZIP64 locator and record.
READ_BUDGET = 22 + 22 + 0xFFFF + 20 + 56


def addon_zip(path, *, comment=b"", zip64=False, force_zip64=False, files=2):
    """A small honest addon ZIP; `zip64` makes zipfile write ZIP64 end records for it."""
    limit = 1 if zip64 else zipfile.ZIP_FILECOUNT_LIMIT
    with patch("zipfile.ZIP_FILECOUNT_LIMIT", limit), zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as bundle:
        bundle.comment = comment
        bundle.writestr("Example/Example.toc", TOC)
        for index in range(files - 1):
            with bundle.open(f"Example/part{index}.lua", "w", force_zip64=force_zip64) as sink:
                sink.write(b"-- addon code\n" * 50)
    return path


def edit(path, fields, *, record="eocd"):
    """Overwrite named fields of the end record (`eocd`), ZIP64 locator or ZIP64 record in place."""
    data = bytearray(path.read_bytes())
    end = data.rfind(EOCD)
    layouts = {
        "eocd": (end, {"disk": "<H@4", "cd_disk": "<H@6", "disk_entries": "<H@8", "entries": "<H@10",
                       "cd_size": "<I@12", "cd_offset": "<I@16", "comment": "<H@20"}),
        "locator": (end - 20, {"sig": "<4s@0", "z64_disk": "<I@4", "record": "<Q@8", "disks": "<I@16"}),
    }
    if record == "zip64":
        at = struct.unpack_from("<Q", data, end - 20 + 8)[0]
        layouts["zip64"] = (at, {"sig": "<4s@0", "size": "<Q@4", "disk": "<I@16", "cd_disk": "<I@20",
                                 "disk_entries": "<Q@24", "entries": "<Q@32", "cd_size": "<Q@40", "cd_offset": "<Q@48"})
    base, names = layouts[record]
    for name, value in fields.items():
        form, offset = names[name].split("@")
        struct.pack_into(form, data, base + int(offset), value)
    path.write_bytes(bytes(data))
    return path


class Counting(io.RawIOBase):
    """A file wrapper that records every read request and how many bytes it returned."""

    def __init__(self, handle, log):
        self.handle, self.log = handle, log

    def read(self, size=-1):
        data = self.handle.read(size)
        self.log.append((size, len(data)))
        return data

    def seek(self, *args):
        return self.handle.seek(*args)

    def fileno(self):
        return self.handle.fileno()

    def close(self):
        self.handle.close()
        super().close()


class Fixture(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def refused(self, path, pattern, error=StewardError):
        """Refused as invalid_archive before zipfile is used at all, through the audit too."""
        with patch("zipfile.ZipFile", side_effect=AssertionError("zipfile opened before the end-record check")), \
                patch("zipfile.is_zipfile", side_effect=AssertionError("zipfile parsed before the end-record check")):
            with self.assertRaisesRegex(error, pattern) as caught:
                zip_index_bounds(path)
            self.assertEqual(caught.exception.issue_kind, "invalid_archive")
            with self.assertRaisesRegex(StewardError, pattern) as caught:
                audit_archive(path)
            self.assertEqual(caught.exception.issue_kind, "invalid_archive")


class CraftedCountsAndSizes(Fixture):
    def test_entry_count_over_the_cap_in_the_classic_end_record(self):
        archive = edit(addon_zip(self.root / "count.zip"), {"disk_entries": 0xFFFE, "entries": 0xFFFE})
        with patch("size_policy.MAX_ENTRIES", 60_000):
            self.refused(archive, "more than 60,000 entries")
        honest = addon_zip(self.root / "honest.zip")
        with patch("size_policy.MAX_ENTRIES", 1):
            self.refused(honest, "more than 1 entries")

    def test_entry_count_over_the_cap_in_the_zip64_record(self):
        archive = edit(addon_zip(self.root / "count64.zip", zip64=True),
                       {"disk_entries": 10**9, "entries": 10**9}, record="zip64")
        self.refused(archive, "more than 150,000 entries")

    def test_central_directory_over_the_policy_bound(self):
        archive = edit(addon_zip(self.root / "huge-cd.zip"), {"cd_size": size_policy.MAX_CENTRAL_DIRECTORY_BYTES + 1})
        self.refused(archive, "central directory is 33,554,433 bytes; automatic review reads at most 32 MiB")
        zip64 = edit(addon_zip(self.root / "huge-cd64.zip", zip64=True), {"cd_size": 2**40}, record="zip64")
        self.refused(zip64, "central directory is 1,099,511,627,776 bytes")
        honest = addon_zip(self.root / "honest.zip")
        with patch("size_policy.MAX_CENTRAL_DIRECTORY_BYTES", 64):
            self.refused(honest, "automatic review reads at most 64 bytes")

    def test_central_directory_too_small_for_its_entries(self):
        archive = edit(addon_zip(self.root / "small-cd.zip"), {"disk_entries": 5000, "entries": 5000})
        self.refused(archive, "too small for the entries it declares")

    def test_central_directory_past_the_end_record(self):
        archive = addon_zip(self.root / "past.zip")
        data = archive.read_bytes()
        cd_offset = struct.unpack_from("<I", data, data.rfind(EOCD) + 16)[0]
        self.refused(edit(archive, {"cd_offset": cd_offset + 1}), "extends past its end record")
        zip64 = addon_zip(self.root / "past64.zip", zip64=True)
        self.refused(edit(zip64, {"cd_offset": 10**6}, record="zip64"), "extends past its end record")

    def test_multi_disk_archives(self):
        self.refused(edit(addon_zip(self.root / "disk.zip"), {"disk": 1}), "split across several disks")
        self.refused(edit(addon_zip(self.root / "cd-disk.zip"), {"cd_disk": 2}), "split across several disks")
        self.refused(edit(addon_zip(self.root / "disks64.zip", zip64=True), {"disks": 3}, record="locator"),
                     "split across several disks")
        self.refused(edit(addon_zip(self.root / "disk64.zip", zip64=True), {"disk": 1}, record="zip64"),
                     "split across several disks")

    def test_entries_on_this_disk_differ_from_the_total(self):
        self.refused(edit(addon_zip(self.root / "split.zip"), {"disk_entries": 1}), "inconsistent entry counts")
        self.refused(edit(addon_zip(self.root / "split64.zip", zip64=True), {"disk_entries": 1}, record="zip64"),
                     "inconsistent entry counts")

    def test_a_directory_that_understates_its_count_is_refused_once_opened(self):
        archive = addon_zip(self.root / "understated.zip", files=3)
        edit(archive, {"disk_entries": 2, "entries": 2})
        self.assertEqual(zip_index_bounds(archive).entries, 2)
        with self.assertRaisesRegex(StewardError, "different number of entries") as caught:
            audit_archive(archive)
        self.assertEqual(caught.exception.issue_kind, "invalid_archive")


class MalformedAndTruncated(Fixture):
    def test_shorter_than_an_end_record(self):
        for size in (0, 1, 21):
            path = self.root / f"short{size}.zip"
            path.write_bytes(EOCD[:size] + bytes(max(0, size - 4)))
            with self.subTest(size=size):
                if size:
                    self.refused(path, "not a ZIP archive", NotZipArchive)
                else:  # The audit's own size rule refuses an empty file first.
                    self.assertRaisesRegex(NotZipArchive, "not a ZIP archive", zip_index_bounds, path)
                    self.assertRaisesRegex(StewardError, "empty", audit_archive, path)

    def test_no_end_record(self):
        path = self.root / "noise.zip"
        path.write_bytes(random.Random(7).randbytes(200_000).replace(EOCD, b"PK\x00\x00"))
        self.refused(path, "not a ZIP archive", NotZipArchive)
        # An end record further back than the longest comment allows is never searched for.
        archive = addon_zip(self.root / "buried.zip")
        archive.write_bytes(archive.read_bytes() + bytes(0xFFFF + 1))
        self.refused(archive, "not a ZIP archive", NotZipArchive)

    def test_end_record_signature_inside_the_comment(self):
        # A fake end record inside the comment is the last signature, so zipfile would read it; its own
        # comment length does not reach the end of the file, so it is refused instead.
        fake = EOCD + struct.pack("<4H2LH", 0, 0, 1, 1, 46, 0, 0) + b"tail"
        self.refused(addon_zip(self.root / "fake.zip", comment=b"release notes " + fake), "does not reach the end of the file")
        # The real record's own comment length is wrong.
        archive = addon_zip(self.root / "length.zip", comment=b"twelve bytes")
        self.refused(edit(archive, {"comment": 5}), "does not reach the end of the file")
        self.refused(edit(archive, {"comment": 500}), "does not reach the end of the file")
        # A signature inside the last 22 bytes leaves too little for a whole record.
        clipped = self.root / "clipped.zip"
        clipped.write_bytes(addon_zip(self.root / "base.zip").read_bytes()[:-22] + b"x" * 10 + EOCD + b"abcd")
        self.refused(clipped, "end record is truncated")

    def test_missing_or_truncated_zip64_records(self):
        # Saturated classic fields need a ZIP64 locator right before the end record.
        self.refused(edit(addon_zip(self.root / "nolocator.zip"), {"cd_offset": 0xFFFFFFFF}), "ZIP64 record that is missing")
        bare = self.root / "bare.zip"
        bare.write_bytes(b"0123456789" + EOCD + struct.pack("<4H2LH", 0, 0, 0xFFFF, 0xFFFF, 0, 0, 0))
        self.refused(bare, "ZIP64 record that is missing")
        # The locator points at a record that would overlap the locator, or outside the file.
        archive = addon_zip(self.root / "z64.zip", zip64=True)
        data = archive.read_bytes()
        locator = data.rfind(EOCD) - 20
        self.refused(edit(archive, {"record": locator - 55}, record="locator"), "outside the file or past itself")
        self.refused(edit(archive, {"record": 2**63}, record="locator"), "outside the file or past itself")
        # A wrong signature, or a record size that does not end at the locator.
        archive.write_bytes(data)
        self.refused(edit(archive, {"sig": b"PK\x09\x09"}, record="zip64"), "ZIP64 end record is missing")
        archive.write_bytes(data)
        self.refused(edit(archive, {"size": 2**62}, record="zip64"), "impossible size")
        archive.write_bytes(data)
        self.refused(edit(archive, {"size": 10}, record="zip64"), "impossible size")
        # The file cut short just after a locator: the record it names is gone.
        record = struct.unpack_from("<Q", data, locator + 8)[0]
        truncated = self.root / "truncated64.zip"
        truncated.write_bytes(data[:record] + data[locator:])
        self.refused(truncated, "ZIP64")

    def test_an_unreadable_file(self):
        archive = addon_zip(self.root / "locked.zip")
        with patch.object(addon_files, "open", side_effect=PermissionError(13, "Permission denied"), create=True):
            with self.assertRaisesRegex(StewardError, "could not be read") as caught:
                zip_index_bounds(archive)
        self.assertEqual(caught.exception.issue_kind, "invalid_archive")

    def test_every_truncation_and_tail_corruption_is_a_typed_refusal(self):
        data = addon_zip(self.root / "fuzz-base.zip", zip64=True, comment=b"note").read_bytes()
        path = self.root / "fuzz.zip"
        rng = random.Random(11)
        cases = [data[:cut] for cut in range(len(data))]
        for _ in range(400):
            mutated = bytearray(data)
            for _ in range(rng.randint(1, 4)):
                mutated[len(data) - rng.randint(1, 120)] = rng.randrange(256)
            cases.append(bytes(mutated))
        for case in cases:
            path.write_bytes(case)
            try:
                zip_index_bounds(path)
            except StewardError as error:
                self.assertEqual(error.issue_kind, "invalid_archive")


class HonestArchives(Fixture):
    def passes(self, path, zip64=False):
        index = zip_index_bounds(path)
        with zipfile.ZipFile(path) as bundle:
            self.assertEqual(index.entries, len(bundle.infolist()))
        self.assertEqual(index.zip64, zip64)
        self.assertEqual(audit_archive(path)["status"], "archive_structure_passed")
        return index

    def test_ordinary_empty_and_longest_comment(self):
        self.passes(addon_zip(self.root / "plain.zip"))
        self.passes(addon_zip(self.root / "comment.zip", comment=b"x" * 0xFFFF))
        # File data before the end record may contain the signature; only the last one counts.
        inner = self.root / "inner.zip"
        with zipfile.ZipFile(inner, "w", zipfile.ZIP_STORED) as bundle:
            bundle.writestr("Example/Example.toc", TOC)
            bundle.writestr("Example/data.bin", EOCD + bytes(18) + b"\xff\xff")
        self.passes(inner)
        empty = self.root / "empty.zip"
        zipfile.ZipFile(empty, "w").close()
        self.assertEqual(zip_index_bounds(empty).entries, 0)

    def test_zip64_end_records_and_zip64_local_headers(self):
        index = self.passes(addon_zip(self.root / "z64.zip", zip64=True, comment=b"with a comment"), zip64=True)
        self.assertEqual(index.entries, 2)
        self.passes(addon_zip(self.root / "forced.zip", force_zip64=True))
        self.passes(addon_zip(self.root / "both.zip", zip64=True, force_zip64=True, files=4), zip64=True)

    def test_many_entries_take_zipfiles_own_zip64_path(self):
        archive = self.root / "many.zip"
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_STORED) as bundle:
            bundle.writestr("Example/Example.toc", TOC)
            for index in range(0xFFFF):
                bundle.writestr(zipfile.ZipInfo(f"Example/d/{index}.lua"), b"")
        index = self.passes(archive, zip64=True)
        self.assertEqual(index.entries, 0x10000)

    def test_existing_test_fixture_archives(self):
        fixtures = sorted(Path(__file__).parent.glob("fixtures/**/*.zip"))
        for path in fixtures:
            with self.subTest(path=path.name), zipfile.ZipFile(path) as bundle:
                self.assertEqual(zip_index_bounds(path).entries, len(bundle.infolist()))


class BoundedReads(Fixture):
    def reads(self, path):
        log, real_open = [], builtins.open
        with patch.object(addon_files, "open", lambda *a, **k: Counting(real_open(*a, **k), log), create=True):
            index = zip_index_bounds(path)
        return index, log

    def assert_bounded(self, log):
        self.assertTrue(all(0 < size <= 22 + 0xFFFF for size, _ in log), log)  # Never an unbounded read().
        self.assertLessEqual(sum(got for _, got in log), READ_BUDGET)
        self.assertLessEqual(len(log), 4)

    def test_reads_only_the_end_records_however_large_the_file(self):
        zip64 = addon_zip(self.root / "z64.zip", comment=b"c" * 0xFFFF, zip64=True)
        index, log = self.reads(zip64)
        self.assertEqual((index.entries, index.zip64), (2, True))
        self.assert_bounded(log)
        # The same classic end records after a 256 MiB hole: still only the end of the file is read.
        sparse = self.root / "sparse.zip"
        with sparse.open("wb") as sink:
            sink.truncate(256 * 1024**2)
            sink.seek(0, 2)
            sink.write(addon_zip(self.root / "classic.zip", comment=b"c" * 0xFFFF).read_bytes())
        index, log = self.reads(sparse)
        self.assertEqual((index.entries, index.zip64), (2, False))
        self.assert_bounded(log)


class OtherOpeners(Fixture):
    def test_library_inspect_refuses_before_zipfile(self):
        from portable_steward.library import Game, Library
        game = Game(self.root / "game/_forever_", "1.60.1.70938")
        game.addons.mkdir(parents=True)
        library = Library(self.root / "manager", game)
        archive = edit(addon_zip(self.root / "inspect.zip"), {"cd_size": size_policy.MAX_CENTRAL_DIRECTORY_BYTES + 1})
        with patch.object(Game, "find", return_value=game), patch("zipfile.ZipFile", side_effect=AssertionError("opened")):
            with self.assertRaisesRegex(StewardError, "automatic review reads at most") as caught:
                library.inspect(archive, name="Example", source="Local ZIP")
        self.assertEqual(caught.exception.issue_kind, "invalid_archive")


class DownloadsPickup(unittest.TestCase):
    """The Downloads pickup's ZIP check is the bounded pre-parser, not zipfile."""

    def test_a_crafted_central_directory_is_refused_and_nothing_is_staged(self):
        import test_cf_s1_downloads_pickup as pickup

        class Case(pickup.PickupFixture):
            def runTest(inner):
                edit(inner.download, {"cd_size": size_policy.MAX_CENTRAL_DIRECTORY_BYTES + 1})
                with patch("zipfile.ZipFile", side_effect=AssertionError("opened")), \
                        patch("zipfile.is_zipfile", side_effect=AssertionError("parsed")):
                    inner.refused("cannot be reviewed: The ZIP central directory is 33,554,433 bytes")
                inner.download.write_bytes(b"PK but not really a zip archive")
                inner.refused("not a ZIP")
                inner.download.write_bytes(inner.archive.read_bytes())
                inner.assertEqual(inner.pick().path.read_bytes(), inner.archive.read_bytes())

        result = unittest.TestResult()
        Case().run(result)
        self.assertEqual((result.failures, result.errors), ([], []))


if __name__ == "__main__":
    unittest.main()
