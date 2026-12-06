"""AW-01 Slice 4: the agreed 100-package fixture and engine-ready-to-cached-review timing.

This measures the Python desktop-bridge path only. It is a local engine
measurement, not the packaged Windows observation, and it does not pass AW-01.

Fixture (disposable, under a ``tests/`` temporary folder; never a live game tree)
    * A fake ``_forever_/Interface/AddOns`` with 100 owned addon folders. Each has a
      real selected TOC header (``Interface: 16001``, ``Title``, ``Version``) and a
      small ``Core.lua`` so the tree is a collection, not TOC-only trivia.
    * A schema-1 Library record at ``libraries/{sha256(game.root.casefold())}.json``
      with 100 packages keyed by 32-hex ``TOKEN`` ids. Each has valid ``folders``
      (``ordinary_tree`` hashes) and string ``name``, ``source`` and ``version``.
    * A saved ``.updates.json`` next to that record. Rows bind via
      ``addon_workflow.identity(package)``. The mix is 40 stale ``Available`` rows
      (three hours old, projected as ``Last seen``), 20 fresh ``Available`` rows,
      25 ``Current`` rows and 15 packages with no cache row (``Not checked``).
      ``checked_at`` is the last complete check three hours ago, and ``last_attempt_at``
      is a mixed-source attempt five minutes ago.
    * ``desktop.json`` points at the fake game root.

Timing definitions
    * Engine ready: ``Desktop(home)`` has finished ``__init__``. Config is loaded, the
      library is attached and ``installation_state == "connected"``. ``Game.find`` is
      stubbed to return the fixture ``Game``; the real one (Wow.exe, ``.build.info``,
      PowerShell) is never called. The packaged app pays ``Game.find`` during init,
      before this interval.
    * Usable cached review: ``Desktop.request("snapshot", {})`` has returned 100
      packages with names and versions, ``cache_state == "saved"``, ``Last seen``
      where the cached candidate is stale, and no publisher or network I/O.
    * Interval: ``time.perf_counter`` immediately after engine ready until the
      snapshot is in hand. Fixture construction, ``Desktop.__init__`` and the
      correctness checks on the returned snapshot are outside it. JSON-line encoding
      (what ``main()`` writes to the host) is timed separately and reported for
      information only.
    * Cold: a new ``Desktop`` (so a new ``Library`` and fresh ``TocHeaderCache``) on
      the on-disk fixture, first snapshot. The OS file cache stays warm after the
      first trial, and the first trial in a process also pays the snapshot's lazy
      imports; it is reported separately and excluded from p95.
    * Warm: a second snapshot on the same ``Desktop``. Every TOC header is a cache
      hit. A hit is header metadata only, never file-integrity proof.
    * p95: nearest-rank over at least 20 trials after one warmup trial.

Stubs
    ``desktop_bridge.browsers`` returns ``[]``. The packaged app pays real
    ``browsers()`` inside ``snapshot()``, so that cost is not in these numbers.
    ``publishers.check_updates``, ``portable_steward.publishers.fetch``,
    ``windows_query`` and socket connections fail if called.

The unit test records p95 and fails only above a loose 5-second ceiling (a hang).
The masterlist 1-second target is reported, not asserted. Official numbers come
from the Windows PC. Run ``python tests/test_aw01_startup_timing.py`` for a
human-readable receipt.
"""

from __future__ import annotations

import argparse
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import platform
import socket
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from addon_files import write_json
from addon_workflow import identity
from desktop_bridge import Desktop
import portable_steward.library as library_module
from portable_steward.library import TOKEN, Game, Library, ordinary_tree

PACKAGES = 100
STALE, FRESH, CURRENT = 40, 20, 25  # The remaining 15 have no cache row.
NOT_CHECKED = PACKAGES - STALE - FRESH - CURRENT
GAME_VERSION = "1.60.1.70938"  # Interface 16001.
TARGET_SECONDS = 1.0
CEILING_SECONDS = 5.0
DEFAULT_TRIALS = 20
NETWORK_CONDITION = ("denied: socket connect, publishers.check_updates, publishers.fetch and windows_query fail if "
                     "called; browsers() stubbed to []")


def percentile(samples, p):
    """Nearest-rank percentile: the smallest sample with at least p% of samples at or below it."""
    if not samples:
        raise ValueError("No samples.")
    ordered = sorted(samples)
    return ordered[max(1, math.ceil(p / 100 * len(ordered))) - 1]


def package_key(number):
    return sha256(f"aw01-fixture-{number}".encode()).hexdigest()[:32]


def build_fixture(root):
    """Write the agreed 100-package fixture under ``root`` and return its description."""
    root = Path(root)
    home = root / "manager"
    game = Game(root / "game" / "_forever_", GAME_VERSION)
    game.addons.mkdir(parents=True)
    library = Library(home, game)
    now = datetime.now(timezone.utc)
    stale_at = (now - timedelta(hours=3)).isoformat()
    attempt_at = (now - timedelta(minutes=5)).isoformat()
    packages, items, expected = {}, {}, {}
    for number in range(1, PACKAGES + 1):
        folder = f"AwFixture{number:03d}"
        title = f"Fixture Addon {number:03d}"
        version = f"1.{number // 10}.{number % 10}"
        directory = game.addons / folder
        directory.mkdir()
        (directory / f"{folder}.toc").write_text(
            f"## Interface: 16001\n## Title: {title}\n## Version: {version}\n## Notes: AW-01 timing fixture\n\nCore.lua\n",
            encoding="utf-8")
        (directory / "Core.lua").write_text(f"local addon = {{ name = {title!r}, version = {version!r} }}\n",
                                            encoding="utf-8")
        source = f"https://github.com/example/aw01-fixture-{number:03d}"
        package = {"name": title, "source": source, "version": version,
                   "folders": {folder: ordinary_tree(directory)},
                   "archive_sha256": sha256(f"{folder}-{version}".encode()).hexdigest(),
                   "asset": {"name": f"{folder}-{version}.zip", "version": version,
                             "notes": f"Installed {title} {version}.", "changelog_url": source + "/releases"}}
        key = package_key(number)
        packages[key] = package
        if number <= STALE + FRESH:
            seen_at = stale_at if number <= STALE else attempt_at
            candidate = {"id": number, "version": f"2.0.{number}", "name": f"{folder}-2.0.{number}.zip",
                         "size": 4096, "notes": f"Saved notes for {title} 2.0.{number}",
                         "url": f"{source}/releases/download/2.0.{number}/{folder}.zip",
                         "changelog_url": f"{source}/releases/tag/2.0.{number}", "beta": False}
            items[key] = {"state": "Available", "candidate": candidate, "reason": "Publisher release available",
                          "installed": identity(package), "last_seen_at": seen_at}
            status = "Last seen" if number <= STALE else "Available"
        elif number <= STALE + FRESH + CURRENT:
            items[key] = {"state": "Current", "candidate": None, "reason": "Publisher reports the installed version.",
                          "installed": identity(package)}
            status = "Current"
        else:
            status = "Not checked"
        expected[key] = {"name": title, "version": version, "folder": folder, "status": status}
    write_json(library.file, {"schema": 1, "packages": packages, "pending": None})
    cache_file = library.file.with_suffix(".updates.json")
    write_json(cache_file, {"checked_at": stale_at, "checked_at_confirmed": True,
                            "last_attempt_at": attempt_at, "items": items})
    write_json(home / "desktop.json", {"game": str(game.root)})
    return SimpleNamespace(root=root, home=home, game=game, library_file=library.file, cache_file=cache_file,
                           expected=expected, checked_at=stale_at, last_attempt_at=attempt_at)


@contextmanager
def isolated_engine(game):
    """Fixture game only; any publisher, PowerShell or network entry point fails loudly."""
    def refuse(name):
        def fail(*_args, **_kwargs):
            raise AssertionError(f"{name} ran during cached startup")
        return fail

    with ExitStack() as stack:
        calls = SimpleNamespace(
            check=stack.enter_context(patch("desktop_bridge.publishers.check_updates", side_effect=refuse("Publisher check"))),
            fetch=stack.enter_context(patch("portable_steward.publishers.fetch", side_effect=refuse("Publisher fetch"))),
            query=stack.enter_context(patch.object(library_module, "windows_query", side_effect=refuse("PowerShell"))),
            connect=stack.enter_context(patch.object(socket.socket, "connect", side_effect=refuse("Socket connect"))),
            create=stack.enter_context(patch.object(socket, "create_connection", side_effect=refuse("Network connection"))),
        )
        stack.enter_context(patch.object(Game, "find", return_value=game))
        stack.enter_context(patch.object(Game, "require_closed", side_effect=refuse("Process check")))
        stack.enter_context(patch("desktop_bridge.browsers", return_value=[]))
        yield calls


def engine_ready(home):
    desktop = Desktop(home)
    if desktop.installation_state != "connected" or desktop.library is None:
        raise AssertionError(f"Engine not ready: {desktop.installation_state} {desktop.startup_error}")
    return desktop


def usable_review_problems(snapshot, fixture):
    """Reasons the snapshot is not a usable cached review of the fixture (empty when it is)."""
    problems = []
    if snapshot.get("installation_state") != "connected":
        problems.append(f"installation_state {snapshot.get('installation_state')}")
    if snapshot.get("cache_state") != "saved":
        problems.append(f"cache_state {snapshot.get('cache_state')}")
    rows = {row["id"]: row for row in snapshot.get("packages", [])}
    if len(rows) != PACKAGES or set(rows) != set(fixture.expected):
        problems.append(f"{len(rows)} packages")
    for key, want in fixture.expected.items():
        row = rows.get(key)
        if row is None:
            continue
        if (row["name"], row["version"], row["status"]) != (want["name"], want["version"], want["status"]):
            problems.append(f"{want['folder']}: {row['name']} {row['version']} {row['status']}")
        if want["status"] in ("Last seen", "Available") and not (row.get("candidate") or {}).get("notes"):
            problems.append(f"{want['folder']}: no saved candidate notes")
    if snapshot.get("checked_at") != fixture.checked_at:
        problems.append("checked_at")
    return problems


def measure(fixture, trials=DEFAULT_TRIALS, warmup=1):
    """Cold and warm engine-ready-to-cached-review samples, in seconds."""
    if trials < 20:
        raise ValueError("p95 needs at least 20 trials.")
    cold, warm, encode, first = [], [], [], None
    with isolated_engine(fixture.game) as calls:
        for trial in range(warmup + trials):
            desktop = engine_ready(fixture.home)
            start = time.perf_counter()
            snapshot = desktop.request("snapshot", {})
            cold_seconds = time.perf_counter() - start
            start = time.perf_counter()
            json.dumps({"id": 1, "ok": True, "data": snapshot}, ensure_ascii=False)
            encode_seconds = time.perf_counter() - start
            start = time.perf_counter()
            again = desktop.request("snapshot", {})
            warm_seconds = time.perf_counter() - start
            for value in (snapshot, again):
                problems = usable_review_problems(value, fixture)
                if problems:
                    raise AssertionError("Not a usable cached review: " + "; ".join(problems[:5]))
            if trial == 0:
                first = cold_seconds
            if trial >= warmup:
                cold.append(cold_seconds)
                warm.append(warm_seconds)
                encode.append(encode_seconds)
        for name in ("check", "fetch", "query", "connect", "create"):
            getattr(calls, name).assert_not_called()
    return {"trials": trials, "warmup": warmup, "first_cold": first, "cold": cold, "warm": warm, "encode": encode,
            "cold_p95": percentile(cold, 95), "warm_p95": percentile(warm, 95),
            "encode_p95": percentile(encode, 95)}


def receipt(result):
    met = result["cold_p95"] <= TARGET_SECONDS and result["warm_p95"] <= TARGET_SECONDS
    ms = lambda value: f"{value * 1000:.1f} ms"  # noqa: E731
    lines = [
        "AW-01 Slice 4 engine-ready-to-cached-review timing (Python desktop bridge only)",
        f"  measured:   {datetime.now(timezone.utc).isoformat(timespec='seconds')}",
        f"  host:       {platform.node() or 'unknown'} | {platform.platform()} | Python {platform.python_version()}"
        f" | {os.cpu_count()} CPUs",
        f"  fixture:    {PACKAGES} owned packages ({STALE} Last seen, {FRESH} Available, {CURRENT} Current,"
        f" {NOT_CHECKED} Not checked), saved .updates.json",
        f"  network:    {NETWORK_CONDITION}",
        f"  trials:     {result['trials']} after {result['warmup']} warmup (p95 nearest-rank)",
        f"  first cold: {ms(result['first_cold'])} (new process state; excluded from p95)",
        f"  cold p95:   {ms(result['cold_p95'])}  (max {ms(max(result['cold']))})",
        f"  warm p95:   {ms(result['warm_p95'])}  (max {ms(max(result['warm']))})",
        f"  JSON line encode p95 (information only): {ms(result['encode_p95'])}",
        f"  1 s target: {'met' if met else 'NOT met'} on this engine path",
        "  Not measured: Game.find, real browsers(), Tauri IPC, React paint. Packaged Windows observation is still",
        "  required before AW-01 can pass.",
    ]
    return "\n".join(lines)


class StartupTimingFixtureTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(directory.cleanup)
        self.fixture = build_fixture(directory.name)

    def test_fixture_is_the_agreed_100_package_collection(self):
        fixture = self.fixture
        self.assertEqual(fixture.library_file.name,
                         sha256(str(fixture.game.root).casefold().encode()).hexdigest() + ".json")
        self.assertEqual(fixture.cache_file, fixture.library_file.with_suffix(".updates.json"))
        self.assertEqual(json.loads((fixture.home / "desktop.json").read_text(encoding="utf-8")),
                         {"game": str(fixture.game.root)})
        self.assertEqual(fixture.game.interface, "16001")
        state = Library(fixture.home, fixture.game).read()  # Validates schema, TOKEN keys and folder records.
        self.assertEqual(len(state["packages"]), PACKAGES)
        self.assertTrue(all(TOKEN.fullmatch(key) for key in state["packages"]))
        folders = sorted(path.name for path in fixture.game.addons.iterdir())
        self.assertEqual(len(folders), PACKAGES)
        for key, package in state["packages"].items():
            folder, = package["folders"]
            directory = fixture.game.addons / folder
            self.assertEqual({path.name for path in directory.iterdir()}, {"Core.lua", f"{folder}.toc"})
            fields, compatible = library_module.toc_fields(directory, fixture.game.interface)
            self.assertTrue(compatible)
            self.assertEqual((fields["title"], fields["version"]), (package["name"], package["version"]))
            self.assertEqual(package["folders"][folder], ordinary_tree(directory))
        cache = json.loads(fixture.cache_file.read_text(encoding="utf-8"))
        self.assertEqual(len(cache["items"]), STALE + FRESH + CURRENT)
        for key, row in cache["items"].items():
            self.assertEqual(row["installed"], identity(state["packages"][key]))
        statuses = [row["status"] for row in fixture.expected.values()]
        self.assertEqual({status: statuses.count(status) for status in set(statuses)},
                         {"Last seen": STALE, "Available": FRESH, "Current": CURRENT, "Not checked": NOT_CHECKED})

    def test_cached_review_is_usable_without_network_and_warm_reuses_toc_headers(self):
        real_open_toc = library_module.open_toc
        reads = []

        def counting(toc):
            reads.append(toc.name)
            return real_open_toc(toc)

        saved = (self.fixture.library_file.read_bytes(), self.fixture.cache_file.read_bytes())
        with isolated_engine(self.fixture.game) as calls, patch.object(library_module, "open_toc", counting):
            desktop = engine_ready(self.fixture.home)
            cold = desktop.request("snapshot", {})
            cold_reads = len(reads)
            warm = desktop.request("snapshot", {})
        for name in ("check", "fetch", "query", "connect", "create"):
            getattr(calls, name).assert_not_called()
        self.assertEqual(usable_review_problems(cold, self.fixture), [])
        self.assertEqual(warm["packages"], cold["packages"])
        self.assertEqual(cold_reads, PACKAGES)
        self.assertEqual(len(reads), PACKAGES, "Warm snapshot should reuse every TOC header.")
        self.assertEqual(cold["presence_mismatch_count"], 0)
        self.assertEqual(cold["external"], [])
        self.assertEqual(cold["last_attempt_at"], self.fixture.last_attempt_at)
        rows = {row["id"]: row for row in cold["packages"]}
        for key, want in self.fixture.expected.items():
            row = rows[key]
            self.assertEqual(row["modules"][0]["name"], want["name"])
            self.assertNotIn("integrity", row)
            self.assertNotIn("files_verified", row)
            if want["status"] == "Last seen":
                self.assertEqual(row["last_seen_at"], self.fixture.checked_at)
                self.assertEqual(row["reason"], "Cached publisher release needs a fresh check.")
            elif want["status"] == "Not checked":
                self.assertIsNone(row["candidate"])
        # The cached review writes nothing.
        self.assertEqual((self.fixture.library_file.read_bytes(), self.fixture.cache_file.read_bytes()), saved)

    def test_percentile_is_nearest_rank(self):
        samples = list(range(1, 21))
        self.assertEqual(percentile(samples, 95), 19)
        self.assertEqual(percentile(samples, 100), 20)
        self.assertEqual(percentile([3.0], 95), 3.0)
        self.assertEqual(percentile(list(range(100, 0, -1)), 95), 95)
        with self.assertRaises(ValueError):
            percentile([], 95)

    def test_engine_ready_to_cached_review_p95_is_recorded(self):
        result = measure(self.fixture)
        print("\n" + receipt(result), file=sys.stderr)
        self.assertEqual((len(result["cold"]), len(result["warm"])), (DEFAULT_TRIALS, DEFAULT_TRIALS))
        # A loose hang ceiling only. The 1-second target is reported, never asserted here.
        self.assertLess(result["cold_p95"], CEILING_SECONDS)
        self.assertLess(result["warm_p95"], CEILING_SECONDS)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Print an AW-01 engine-ready-to-cached-review timing receipt.")
    parser.add_argument("--trials", type=int, default=30, help="measured trials (at least 20)")
    parser.add_argument("--warmup", type=int, default=1, help="discarded warmup trials")
    parser.add_argument("--json", action="store_true", help="also print raw samples as JSON")
    args = parser.parse_args(argv)
    with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as directory:
        result = measure(build_fixture(directory), args.trials, args.warmup)
    print(receipt(result))
    if args.json:
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
