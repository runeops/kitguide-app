"""AW-11 C4: one representative artifact above the former 512 MiB cap, end to end. Opt-in: AW11_SCALE=1.

A 640 MiB multi-folder addon (each file repeats a random 1 MiB block, which deflate's 32 KiB window
cannot shrink, so the ZIP stays above 512 MiB) goes through the supported GitHub route: a local
127.0.0.1 server -> streamed download -> audit -> review staging -> an interrupted placement over an
installed version -> the existing Recover -> a completed placement. Python heap growth (tracemalloc)
and the peak bytes on disk under the test folder are measured for every phase, asserted against
budgets and printed. Everything is written under one temporary folder that is removed afterwards.
Max RSS growth (the Unix-only `resource` module, imported only when this opt-in test runs) is printed
where it exists; tracemalloc runs everywhere, so plain discovery on Windows imports this file cleanly.
"""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import time
import tracemalloc
import unittest
from unittest.mock import patch
from urllib.request import ProxyHandler, build_opener
from zipfile import ZIP_DEFLATED, ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from addon_files import digest  # noqa: E402
from addon_workflow import Workflow  # noqa: E402
from portable_steward import publishers  # noqa: E402
from portable_steward.library import Game, Library, ordinary_tree  # noqa: E402
import size_policy  # noqa: E402

MiB = 1024**2
FOLDERS = ("QuestAudio", "QuestAudioAlliance", "QuestAudioHorde")
SOURCE = "https://github.com/example/questaudio"
TARGET_BYTES = 640 * MiB
FILE_BYTES = 4 * MiB
HEAP_BUDGET = 64 * MiB


def max_rss():
    """Peak resident memory in KiB (Linux ru_maxrss), or None where `resource` (Unix only) is missing."""
    try:
        import resource
    except ImportError:
        return None
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss


def write_artifact(path, version, total):
    block = os.urandom(MiB)
    per_folder = total // len(FOLDERS) // FILE_BYTES
    with ZipFile(path, "w", ZIP_DEFLATED, compresslevel=1) as bundle:
        for folder in FOLDERS:
            bundle.writestr(f"{folder}/{folder}.toc", f"## Interface: 16001\n## Version: {version}\n")
            for index in range(max(per_folder, 1)):
                with bundle.open(f"{folder}/voice/{index:04}.ogg", "w") as sink:
                    sink.write(f"{folder}-{index}".encode().ljust(64))
                    for _ in range(FILE_BYTES // MiB):
                        sink.write(block)
    return path


class DiskSampler(threading.Thread):
    """Peak bytes held under `root` (every regular file, sampled every 0.2 s)."""

    def __init__(self, root):
        super().__init__(daemon=True)
        self.root, self.peak, self.stop = root, 0, threading.Event()

    def measure(self):
        total = 0
        for current, _, files in os.walk(self.root):
            for name in files:
                try:
                    total += os.lstat(os.path.join(current, name)).st_size
                except OSError:
                    pass
        self.peak = max(self.peak, total)
        return total

    def run(self):
        while not self.stop.wait(0.2):
            self.measure()


@unittest.skipUnless(os.environ.get("AW11_SCALE") == "1", "opt-in scale test: set AW11_SCALE=1")
class LargeArtifactTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="tmp-aw11-scale-", dir=Path(__file__).parent)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.game = Game(self.root / "game/_forever_", "1.60.1.70938")
        self.game.addons.mkdir(parents=True)
        self.library = Library(self.root / "manager", self.game)
        self.flow = Workflow(self.library)
        for method, value in (("find", self.game), ("require_closed", None)):
            mocked = patch.object(Game, method, return_value=value)
            mocked.start()
            self.addCleanup(mocked.stop)
        served = self.root / "served"
        served.mkdir()
        self.artifact = write_artifact(served / "QuestAudio-2.0.zip", "2.0", TARGET_BYTES)
        artifact = self.artifact

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", str(artifact.stat().st_size))
                self.end_headers()
                with artifact.open("rb") as source:
                    shutil.copyfileobj(source, self.wfile, MiB)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (self.server.shutdown(), self.server.server_close(), thread.join(timeout=10)))

    def test_download_audit_review_interrupted_placement_recover_and_placement(self):
        size = self.artifact.stat().st_size
        self.assertGreater(size, 512 * MiB)
        self.assertLessEqual(size, size_policy.MAX_ARCHIVE_BYTES)
        # The installed earlier version: same three folders, small.
        old = write_artifact(self.root / "QuestAudio-1.0.zip", "1.0", 3 * FILE_BYTES)
        self.flow.apply(self.flow.prepare("Local ZIP", path=old)["id"])
        key, = self.library.read()["packages"]
        self.flow.switch_source(key, SOURCE)
        old.unlink()
        installed = ordinary_tree(self.game.addons)
        packages = self.library.read()["packages"]
        asset = {"id": 8, "version": "v2.0", "name": self.artifact.name, "size": size,
                 "url": f"{SOURCE}/releases/download/v2.0/{self.artifact.name}", "sha256": digest(self.artifact),
                 "notes": ""}
        local = f"http://127.0.0.1:{self.server.server_port}/{self.artifact.name}"
        opener = build_opener(ProxyHandler({}))

        sampler = DiskSampler(self.root)
        baseline_disk = sampler.measure()
        sampler.peak = 0
        sampler.start()
        rss_before = max_rss()
        report = {}
        tracemalloc.start()

        def phase(name, call):
            tracemalloc.reset_peak()
            current = tracemalloc.get_traced_memory()[0]
            sampler.peak = sampler.measure()
            started = time.monotonic()
            result = call()
            report[name] = {"seconds": time.monotonic() - started,
                            "heap_growth_mib": (tracemalloc.get_traced_memory()[1] - current) / MiB,
                            "disk_peak_mib": max(sampler.peak, sampler.measure()) / MiB}
            return result
        try:
            with patch.object(publishers, "fetch",
                              side_effect=lambda url, hosts, timeout=25, **h: opener.open(local, timeout=timeout)):
                plan = phase("download + audit + review", lambda: self.flow.prepare(SOURCE, asset=asset, package_id=key))
            self.assertEqual(plan["preview"]["audit"]["addon_folders"], list(FOLDERS))
            expanded = plan["preview"]["audit"]["expanded_bytes"]

            def interrupted():
                seen = []

                def interrupt(point):
                    seen.append(point)
                    if point == "new_folder_placed" and seen.count(point) == 2:
                        raise OSError("simulated power loss between folder placements")
                with patch.object(Library, "checkpoint", side_effect=interrupt):
                    with self.assertRaisesRegex(OSError, "simulated power loss"):
                        self.flow.apply(plan["id"])
            phase("interrupted placement", interrupted)
            status = self.library.recovery_status()["pending"]
            self.assertTrue(status["can_recover"])
            phase("recover", lambda: self.library.recover(expected=status["id"]))
            self.assertEqual(ordinary_tree(self.game.addons), installed)
            self.assertEqual(self.library.read()["packages"], packages)
            self.assertIsNone(self.library.read()["pending"])

            phase("placement", lambda: self.flow.apply(plan["id"]))
            placed = self.library.read()["packages"][key]
            self.assertEqual(placed["version"], "v2.0")
            self.assertEqual(Library.folder_bytes(self.game.addons, FOLDERS), expanded)
        finally:
            tracemalloc.stop()
            sampler.stop.set()
            sampler.join(timeout=5)
        rss_after = max_rss()
        rss = (f"max RSS growth {(rss_after - rss_before) / 1024:,.1f} MiB" if rss_before is not None
               else "max RSS not measured (no `resource` module here)")
        print(f"\nAW-11 scale: archive {size / MiB:,.1f} MiB, expanded {expanded / MiB:,.1f} MiB, "
              f"files {plan['preview']['audit']['files']}, disk before {baseline_disk / MiB:,.1f} MiB "
              f"(the served artifact), {rss}", file=sys.stderr)
        for name, row in report.items():
            print(f"  {name:<28} {row['seconds']:7.1f} s  heap growth {row['heap_growth_mib']:6.2f} MiB  "
                  f"disk peak {row['disk_peak_mib']:9,.1f} MiB", file=sys.stderr)
        for name, row in report.items():
            self.assertLess(row["heap_growth_mib"] * MiB, HEAP_BUDGET, name)
            # Served artifact + downloaded/cached archive + one expanded copy + the installed version.
            self.assertLess(row["disk_peak_mib"] * MiB, baseline_disk + size + 1.25 * expanded + 64 * MiB, name)


if __name__ == "__main__":
    unittest.main()
