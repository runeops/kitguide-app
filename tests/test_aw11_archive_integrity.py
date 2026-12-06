"""AW-11 C2: lying ZIP headers and archive bombs never reach the game folder.

The audit refuses impossible or oversized declarations before anything is staged. Unpack counts the
bytes every entry really yields, so a central directory that understates or overstates an entry (with
a CRC crafted to match what zipfile would return) aborts with `invalid_archive`, the staged output is
removed, and the game folder, library record and recovery workspace are byte-identical afterwards.
"""

from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from addon_files import StewardError, audit_archive, copy_entry  # noqa: E402
from portable_steward.library import Game, Library, ordinary_tree, unpack  # noqa: E402

CENTRAL, LOCAL = b"PK\x01\x02", b"PK\x03\x04"
TOC = "## Interface: 16001\n## Version: 2\n"


def write_addon(path, payload, *, method=zipfile.ZIP_DEFLATED):
    with zipfile.ZipFile(path, "w", method) as bundle:
        bundle.writestr("Example/Example.toc", TOC)
        bundle.writestr("Example/Main.lua", payload)
    return path


def central_records(data):
    """(offset, name) of every central-directory record."""
    records, at = [], data.find(CENTRAL)
    while at != -1:
        length = struct.unpack_from("<H", data, at + 28)[0]
        records.append((at, bytes(data[at + 46:at + 46 + length]).decode()))
        at = data.find(CENTRAL, at + 46 + length)
    return records


def rewrite(path, name, *, crc=None, compressed=None, size=None):
    """Rewrite one entry's CRC / sizes in both its central and local header (the archive then lies)."""
    data = bytearray(path.read_bytes())
    at = next(offset for offset, entry in central_records(data) if entry == name)
    local = struct.unpack_from("<I", data, at + 42)[0]
    for field, central_at, local_at in ((crc, 16, 14), (compressed, 20, 18), (size, 24, 22)):
        if field is not None:
            struct.pack_into("<I", data, at + central_at, field)
            struct.pack_into("<I", data, local + local_at, field)
    path.write_bytes(bytes(data))


def duplicate_record(path, name, new_name):
    """Add a second central record pointing at the same stored data (an overlapping-entry bomb)."""
    data = bytearray(path.read_bytes())
    at = next(offset for offset, entry in central_records(data) if entry == name)
    n, e, c = struct.unpack_from("<HHH", data, at + 28)
    record = bytearray(data[at:at + 46 + n + e + c])
    record[46:46 + n] = new_name.encode()
    end = data.rfind(b"PK\x05\x06")
    disk_entries, total, cd_size, cd_offset = struct.unpack_from("<HHII", data, end + 8)
    data[end:end] = record
    struct.pack_into("<HHI", data, end + len(record) + 8, disk_entries + 1, total + 1, cd_size + len(record))
    path.write_bytes(bytes(data))


class Fixture(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.game = Game(self.root / "game/_forever_", "1.60.1.70938")
        self.game.addons.mkdir(parents=True)
        (self.game.addons / "Unrelated").mkdir()
        (self.game.addons / "Unrelated/Unrelated.toc").write_text("## Interface: 16001\n", encoding="utf-8")
        self.library = Library(self.root / "manager", self.game)
        for method, value in (("find", self.game), ("require_closed", None)):
            mocked = patch.object(Game, method, return_value=value)
            mocked.start()
            self.addCleanup(mocked.stop)
        self.payload = bytes(range(256)) * 400  # 102,400 bytes

    def snapshot(self):
        library = self.library.file.read_bytes() if self.library.file.exists() else None
        workspaces = sorted(path.name for path in self.game.addons.parent.glob(".steward-*"))
        staged = sorted(path.name for path in self.library.home.glob("inspect-*")) if self.library.home.exists() else []
        return ordinary_tree(self.game.root), library, workspaces, staged

    def assert_refused_without_change(self, archive, pattern):
        """inspect may pass (the headers look plausible); review and placement both abort cleanly."""
        before = self.snapshot()
        preview = self.library.inspect(archive, name="Example", source="Local ZIP")
        for attempt in (lambda: self.library.review(preview), lambda: self.library.change(preview)):
            with self.assertRaisesRegex(StewardError, pattern) as caught:
                attempt()
            self.assertEqual(caught.exception.issue_kind, "invalid_archive")
            self.assertEqual(self.snapshot(), before)
        self.assertIsNone(self.library.read()["pending"])


class LyingHeaderTests(Fixture):
    def test_honest_archive_still_installs(self):
        archive = write_addon(self.root / "honest.zip", self.payload)
        preview = self.library.inspect(archive, name="Example", source="Local ZIP")
        self.library.review(preview)
        self.library.change(preview)
        self.assertEqual((self.game.addons / "Example/Main.lua").read_bytes(), self.payload)

    def test_declared_small_actual_large_aborts_during_unpack(self):
        archive = write_addon(self.root / "small-claim.zip", self.payload)
        declared = 1000
        rewrite(archive, "Example/Main.lua", size=declared, crc=zlib.crc32(self.payload[:declared]))
        # Plain zipfile silently returns the declared 1,000 bytes; the audit sees a plausible entry.
        with zipfile.ZipFile(archive) as bundle:
            self.assertEqual(len(bundle.read("Example/Main.lua")), declared)
        audit_archive(archive)
        self.assert_refused_without_change(archive, "Main.lua")

    def test_declared_large_actual_small_aborts_during_unpack(self):
        archive = write_addon(self.root / "large-claim.zip", self.payload)
        rewrite(archive, "Example/Main.lua", size=len(self.payload) * 3)
        with zipfile.ZipFile(archive) as bundle:
            self.assertEqual(len(bundle.read("Example/Main.lua")), len(self.payload))
        self.assert_refused_without_change(archive, "yields 102,400 bytes, not its declared 307,200")

    def test_stored_entry_with_inconsistent_sizes_is_refused_at_audit(self):
        archive = write_addon(self.root / "stored.zip", self.payload, method=zipfile.ZIP_STORED)
        rewrite(archive, "Example/Main.lua", size=len(self.payload) - 1)
        with self.assertRaisesRegex(StewardError, "inconsistent stored sizes") as caught:
            audit_archive(archive)
        self.assertEqual(caught.exception.issue_kind, "invalid_archive")

    def test_compressed_size_beyond_the_file_is_refused_at_audit(self):
        archive = write_addon(self.root / "beyond.zip", self.payload)
        rewrite(archive, "Example/Main.lua", compressed=archive.stat().st_size * 2)
        with self.assertRaisesRegex(StewardError, "more data than the ZIP contains"):
            audit_archive(archive)

    def test_unpack_stops_at_the_reviewed_total_and_removes_its_output(self):
        archive = write_addon(self.root / "total.zip", self.payload)
        audit = audit_archive(archive)
        destination = self.root / "staged"
        with self.assertRaisesRegex(StewardError, "beyond the size that was reviewed") as caught:
            unpack(archive, audit | {"expanded_bytes": audit["expanded_bytes"] - 1}, destination)
        self.assertEqual(caught.exception.issue_kind, "invalid_archive")
        self.assertFalse(destination.exists())

    def test_copy_entry_counts_in_bounded_chunks(self):
        archive = write_addon(self.root / "chunks.zip", self.payload * 20)
        sizes = []
        with zipfile.ZipFile(archive) as bundle:
            self.assertEqual(copy_entry(bundle, bundle.getinfo("Example/Main.lua"), lambda b: sizes.append(len(b))),
                             len(self.payload) * 20)
        self.assertLessEqual(max(sizes), 1024**2)


class BombTests(Fixture):
    def audit_refuses(self, archive, pattern):
        before = self.snapshot()
        with self.assertRaisesRegex(StewardError, pattern):
            self.library.inspect(archive, name="Example", source="Local ZIP")
        self.assertEqual(self.snapshot(), before)  # Refused before any staging.

    def test_high_ratio_entry(self):
        archive = self.root / "ratio.zip"
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as bundle:
            bundle.writestr("Example/Example.toc", TOC)
            with bundle.open("Example/zeros.bin", "w") as sink:
                for _ in range(64):
                    sink.write(bytes(1024**2))
        self.audit_refuses(archive, "Suspicious compression ratio")

    def test_entry_count(self):
        archive = write_addon(self.root / "count.zip", b"x")
        with patch("size_policy.MAX_ENTRIES", 1):
            self.audit_refuses(archive, "more than 1 entries")

    def test_one_entry_declaring_more_than_the_per_file_cap(self):
        archive = write_addon(self.root / "entry.zip", self.payload)
        rewrite(archive, "Example/Main.lua", size=0xFFFFFFF0)
        self.audit_refuses(archive, "one file may be at most 512 MiB")

    def test_summed_declared_sizes_over_the_expanded_cap(self):
        archive = self.root / "sum.zip"
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as bundle:
            bundle.writestr("Example/Example.toc", TOC)
            for index in range(8):
                bundle.writestr(f"Example/part{index}.bin", self.payload)
        with patch("size_policy.MAX_EXPANDED_BYTES", len(self.payload) * 7):
            self.audit_refuses(archive, "review limit")

    def test_overlapping_entries_sharing_stored_data(self):
        archive = write_addon(self.root / "overlap.zip", self.payload)
        duplicate_record(archive, "Example/Main.lua", "Example/Mbin.lua")
        with zipfile.ZipFile(archive) as bundle:
            self.assertEqual(len(bundle.infolist()), 3)
        self.audit_refuses(archive, "share stored data|more compressed data")


if __name__ == "__main__":
    unittest.main()
