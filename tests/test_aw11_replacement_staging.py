"""AW-11 fixup 2: replacement_transaction._stage preflights the shared space ledger before any write.

The candidate work directory needs the expanded bytes of the reviewed (selected) members free on its
volume, counted against every other outstanding reservation; low space is a typed `low_space` refusal
with nothing written, and the reservation is held while staging writes and released afterwards.
Free space is stubbed through `portable_steward.storage.shutil.disk_usage`.
"""

from collections import namedtuple
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZIP_STORED, ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from addon_files import StewardError  # noqa: E402
import harness_state  # noqa: E402
from portable_steward import storage  # noqa: E402
from portable_steward.storage import RESERVE_BYTES, Reservation, require_space  # noqa: E402
import replacement_transaction as rt  # noqa: E402

Usage = namedtuple("Usage", "free")
KiB = 1024


class ReplacementStagingSpaceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        for target in (harness_state, rt):
            stub = patch.object(target, "ROOT", self.root)
            stub.start()
            self.addCleanup(stub.stop)
        (self.root / "staging").mkdir()
        self.run_dir = self.root / "run"
        self.run_dir.mkdir()
        self.archive = self.root / "staging" / "Pack.zip"
        with ZipFile(self.archive, "w", ZIP_STORED) as bundle:
            bundle.writestr("Pack/Pack.toc", "## Interface: 16001\n## Version: 2\n")
            bundle.writestr("Pack/voice.ogg", b"v" * (40 * KiB))
            bundle.writestr("PackExtra/PackExtra.toc", "## Interface: 16001\n")
            bundle.writestr("PackExtra/big.ogg", b"e" * (200 * KiB))  # omitted: not staged, not counted
        self.sha = hashlib.sha256(self.archive.read_bytes()).hexdigest()
        self.expanded = 40 * KiB + len("## Interface: 16001\n## Version: 2\n")
        self.addCleanup(lambda: self.assertEqual(storage._LEDGER, {}, "a reservation outlived staging"))

    def stage(self, free):
        with patch("portable_steward.storage.shutil.disk_usage", return_value=Usage(free)):
            return rt._stage(self.run_dir, self.archive, ("Pack",), ("PackExtra",), self.sha, ())

    def test_low_space_is_refused_before_anything_is_written(self):
        with self.assertRaises(StewardError) as caught:
            self.stage(RESERVE_BYTES + self.expanded - 1)
        self.assertEqual(caught.exception.issue_kind, "low_space")
        self.assertIn("replacement fixture staging", str(caught.exception))
        self.assertFalse((self.run_dir / rt.WORK).exists())  # not even the work directory

    def test_enough_space_stages_the_reviewed_members(self):
        seen = []
        real = rt._member_tree

        def watched(bundle, wrapper, folders, destination=None, reserved=None):
            seen.append(storage.outstanding(storage.volume_for(self.root)))
            result = real(bundle, wrapper, folders, destination, reserved)
            seen.append(storage.outstanding(storage.volume_for(self.root)))
            return result
        with patch.object(rt, "_member_tree", side_effect=watched):
            work, candidate, expected = self.stage(RESERVE_BYTES + self.expanded)  # exactly enough
        self.assertEqual(seen, [self.expanded, 0])  # held while writing, nothing counted twice
        self.assertEqual(sorted(expected), ["Pack"])
        self.assertEqual((candidate / "Pack" / "voice.ogg").stat().st_size, 40 * KiB)
        self.assertFalse((candidate / "PackExtra").exists())
        self.assertTrue(work.is_relative_to(self.run_dir / rt.WORK))

    def test_another_writer_on_the_volume_counts(self):
        with Reservation() as other:
            with patch("portable_steward.storage.shutil.disk_usage", return_value=Usage(10**12)):
                require_space((self.root, 1, "publisher ZIP download"), hold=other)
            with self.assertRaises(StewardError) as caught:
                self.stage(RESERVE_BYTES + self.expanded)
            self.assertEqual(caught.exception.issue_kind, "low_space")
        self.assertFalse((self.run_dir / rt.WORK).exists())

    def test_a_failure_while_staging_releases_the_reservation(self):
        with patch.object(rt, "copy_entry", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.stage(RESERVE_BYTES + self.expanded)


if __name__ == "__main__":
    unittest.main()
