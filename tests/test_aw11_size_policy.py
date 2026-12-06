"""AW-11 C1: one declared size policy, read by every route, with its boundaries on each route.

The policy cap is patched down to the size of a small real ZIP so `== cap`, `cap + 1` and `0` run on
every route without writing gigabytes. Every route reads `size_policy.MAX_ARCHIVE_BYTES` at call time.
"""

from http.client import HTTPConnection
from pathlib import Path
import re
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools"
sys.path.insert(0, str(TOOLS))

from addon_files import StewardError, audit_archive, require_archive_size  # noqa: E402
from addon_workflow import Workflow  # noqa: E402
from portable_steward import publishers  # noqa: E402
from portable_steward.library import Game, Library  # noqa: E402
from portable_steward.publisher_browser import firefox_receipt  # noqa: E402
import size_policy  # noqa: E402

# Every route file the AW-11 slice names; no size check in them keeps a private number.
ROUTES = ["tools/addon_files.py", "tools/addon_workflow.py", "tools/prepare_updates.py",
          "tools/replacement_transaction.py", "tools/steward.py", "tools/steward_gui.py",
          "tools/portable_steward/library.py", "tools/portable_steward/publishers.py",
          "tools/portable_steward/publisher_browser.py", "tools/portable_steward/downloads_pickup.py",
          "tools/portable_steward/storage.py", "tools/portable_steward/curseforge.py",
          "tools/portable_steward/desktop_updates.py", "tools/firefox-runner/catalogue-extension.js"]


def small_addon(path, version="1"):
    with ZipFile(path, "w") as bundle:
        bundle.writestr("Example/Example.toc", f"## Interface: 16001\n## Version: {version}\n")
        bundle.writestr("Example/Main.lua", f"-- {version}\n")
    return path


class PolicyTests(unittest.TestCase):
    def test_declared_values_and_messages_come_from_the_policy(self):
        self.assertEqual(size_policy.MAX_ARCHIVE_BYTES, 2 * 1024**3)
        self.assertEqual(size_policy.MAX_EXPANDED_BYTES, 4 * 1024**3)
        self.assertLessEqual(size_policy.CHUNK_BYTES, 1024**2)
        self.assertLess(size_policy.MAX_ENTRY_BYTES, size_policy.MAX_EXPANDED_BYTES)
        self.assertEqual(size_policy.archive_limit(), "2 GiB (2,147,483,648 bytes)")
        self.assertIn("2 GiB", size_policy.download_blocker())
        # A finite ceiling that grows with the declared size and is never below the stall window.
        self.assertGreater(size_policy.download_ceiling_seconds(640 * 1024**2), 50)
        self.assertLess(size_policy.download_ceiling_seconds(), float("inf"))
        self.assertEqual(size_policy.download_ceiling_seconds(10**15), size_policy.download_ceiling_seconds())

    def test_firefox_extension_constant_equals_the_python_policy(self):
        script = (TOOLS / "firefox-runner/catalogue-extension.js").read_text(encoding="utf-8")
        constants = re.findall(r"^const MAX_ZIP_BYTES = (\d+);$", script, re.M)
        self.assertEqual(constants, [str(size_policy.MAX_ARCHIVE_BYTES)])
        policy = (TOOLS / "size_policy.py").read_text(encoding="utf-8")
        declared = re.search(r"^MAX_ARCHIVE_BYTES = (\d+) \* GiB$", policy, re.M)
        self.assertEqual(int(declared[1]) * 1024**3, int(constants[0]))

    def test_no_route_keeps_a_private_archive_size_number(self):
        stray = [
            re.compile(r"\b(?:200|512)\s*\*\s*1024\s*\*\*\s*2\b"),       # the old 200 / 512 MiB caps
            re.compile(r"\b\d+\s*\*\s*1024\s*\*\*\s*3\b"),               # any GiB literal (1/2/8 GiB)
            re.compile(r"\b(?:200|512)\s*(?:MB|MiB)\b"),                 # hard-coded limit messages
            re.compile(r"\bMAX_(?:ARCHIVE|DOWNLOAD|ZIP)\s*=\s*\d"),      # private cap constants
            re.compile(r"max_bytes\s*=\s*\d"),                           # a route's own expanded cap
            re.compile(r"\b150000\b"),                                   # the entry-count cap
        ]
        found = [f"{route}:{number}: {line.strip()}"
                 for route in ROUTES
                 for number, line in enumerate((ROOT / route).read_text(encoding="utf-8").splitlines(), 1)
                 if any(pattern.search(line) for pattern in stray)]
        self.assertEqual(found, [])
        # Every route that checks an archive size reads the policy, directly or through the shared rule.
        readers = [route for route in ROUTES[:-1] if not route.endswith(("storage.py", "desktop_updates.py", "curseforge.py"))]
        missing = [route for route in readers
                   if not re.search(r"size_policy|require_archive_size", (ROOT / route).read_text(encoding="utf-8"))]
        self.assertEqual(missing, [])


    def test_the_policy_module_is_a_revision_input(self):
        """The Windows build and the harness revision fingerprint read REVISION_INPUTS: a change to the
        one size policy must change the revision like the routes that import it (addon_files, storage,
        publishers, publisher_browser, prepare_updates, ...)."""
        import harness_state
        self.assertIn("tools/size_policy.py", harness_state.REVISION_INPUTS)
        self.assertTrue((ROOT / "tools/size_policy.py").is_file())
        importers = [route for route in harness_state.REVISION_INPUTS if route.endswith(".py")
                     and (ROOT / route).is_file() and re.search(r"^\s*import size_policy\b|^\s*from size_policy\b",
                                                                 (ROOT / route).read_text(encoding="utf-8"), re.M)]
        self.assertIn("tools/addon_files.py", importers)  # the policy is consumed by listed inputs


class BoundaryTests(unittest.TestCase):
    """size == cap accepted, cap + 1 rejected, 0 bytes rejected, route by route."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.archive = small_addon(self.root / "Example-1.zip")
        self.size = self.archive.stat().st_size
        self.empty = self.root / "Empty.zip"
        self.empty.write_bytes(b"")

    def cap(self, value):
        return patch("size_policy.MAX_ARCHIVE_BYTES", value)

    def assert_invalid(self, call):
        with self.assertRaises(StewardError) as caught:
            call()
        self.assertEqual(caught.exception.issue_kind, "invalid_archive")
        return caught.exception

    def test_shared_rule(self):
        with self.cap(10):
            require_archive_size(10)
            self.assertIn("no larger than 10 bytes", str(self.assert_invalid(lambda: require_archive_size(11))))
            self.assert_invalid(lambda: require_archive_size(0))
            self.assert_invalid(lambda: require_archive_size(-1))
            self.assert_invalid(lambda: require_archive_size(None))

    def test_github_release_metadata(self):
        source = "https://github.com/example/addon"

        def release(size):
            return {"tag_name": "v1", "draft": False, "prerelease": False, "assets": [{
                "id": 1, "name": "Example-1.zip", "size": size, "state": "uploaded", "digest": None,
                "browser_download_url": source + "/releases/download/v1/Example-1.zip"}]}
        with self.cap(100):
            at_cap = publishers.release_assets(source, [release(100)], False)[0]
            self.assertNotIn("download_blocker", at_cap)
            self.assertTrue(publishers.publisher_asset(source, at_cap))
            over = publishers.release_assets(source, [release(101)], False)[0]
            self.assertEqual(over["download_blocker"], size_policy.download_blocker())
            self.assertFalse(publishers.publisher_asset(source, over))
            self.assertEqual(publishers.release_assets(source, [release(0)], False), [])

    def test_library_inspect_and_audit(self):
        library = Library(self.root / "manager", Game(self.root / "Forever", "1.60.1.70938"))
        with self.cap(self.size):
            self.assertEqual(library.inspect(self.archive, name="Example", source="Local ZIP")["audit"]["files"], 2)
        with self.cap(self.size - 1):
            self.assert_invalid(lambda: library.inspect(self.archive, name="Example", source="Local ZIP"))
            self.assert_invalid(lambda: audit_archive(self.archive))
        self.assert_invalid(lambda: library.inspect(self.empty, name="Example", source="Local ZIP"))

    def test_expanded_cap_can_only_be_lowered(self):
        expanded = audit_archive(self.archive)["expanded_bytes"]
        with patch("size_policy.MAX_EXPANDED_BYTES", expanded):
            audit_archive(self.archive, max_bytes=8 * 1024 * 1024 * 1024)  # a larger request is clamped
        with patch("size_policy.MAX_EXPANDED_BYTES", expanded - 1):
            with self.assertRaisesRegex(StewardError, "review limit"):
                audit_archive(self.archive, max_bytes=8 * 1024 * 1024 * 1024)
        with self.assertRaisesRegex(StewardError, "review limit"):
            audit_archive(self.archive, max_bytes=expanded - 1)

    def test_manual_import_copy(self):
        with self.cap(self.size):
            publishers.import_zip(self.archive, self.root / "copy.zip")
            self.assertEqual((self.root / "copy.zip").read_bytes(), self.archive.read_bytes())
        with self.cap(self.size - 1):
            self.assert_invalid(lambda: publishers.import_zip(self.archive, self.root / "over.zip"))
        self.assert_invalid(lambda: publishers.import_zip(self.empty, self.root / "empty-copy.zip"))
        self.assertFalse((self.root / "over.zip").exists())
        self.assertFalse((self.root / "empty-copy.zip").exists())

    def test_manual_import_workflow(self):
        game = Game(self.root / "game/_forever_", "1.60.1.70938")
        game.addons.mkdir(parents=True)
        flow = Workflow(Library(self.root / "private", game))
        with patch.object(Game, "find", return_value=game), patch.object(Game, "require_closed"):
            with self.cap(self.size):
                self.assertEqual(flow.prepare("Local ZIP", path=self.archive)["action"], "add")
            with self.cap(self.size - 1):
                self.assert_invalid(lambda: flow.prepare("Local ZIP", path=self.archive))
            self.assert_invalid(lambda: flow.prepare("Local ZIP", path=self.empty))
        self.assertEqual(list(game.addons.iterdir()), [])

    def test_browser_helper_receipt(self):
        job = {"key": "example", "file_id": 22, "name": "Example-1.zip"}
        row = {"key": "example", "file_id": 22, "filename": "Example-1.zip",
               "source": "https://mediafilez.forgecdn.net/files/0/22/Example-1.zip"}
        staging, directory = self.root / "staging", self.root / "out"
        staging.mkdir()
        directory.mkdir()
        for cap, content, accepted in ((self.size, self.archive.read_bytes(), True),
                                       (self.size - 1, self.archive.read_bytes(), False), (self.size, b"", False)):
            with self.subTest(cap=cap, size=len(content)), self.cap(cap):
                (staging / job["name"]).write_bytes(content)
                result = firefox_receipt(dict(row), job, directory, staging)
                self.assertEqual("reason" not in result, accepted, result)
                self.assertFalse((staging / job["name"]).exists())
                (directory / job["name"]).unlink(missing_ok=True)

    def test_downloads_pickup_size(self):
        from portable_steward import downloads_pickup
        item = {"release_size": None}
        target = self.root / "Example-1.zip"
        with self.cap(self.size):
            self.assertEqual(downloads_pickup._checked_stat(target, item).st_size, self.size)
        with self.cap(self.size - 1):
            with self.assertRaisesRegex(StewardError, "larger than"):
                downloads_pickup._checked_stat(target, item)
        with self.assertRaisesRegex(StewardError, "empty"):
            downloads_pickup._checked_stat(self.empty, item)

    def test_dashboard_upload_content_length(self):
        import steward_gui
        started = []
        server, url = steward_gui.make_server(root=self.root / "workspace")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close(), thread.join(timeout=5)))
        port, path = server.server_port, url.split(str(server.server_port), 1)[1] + "api/import-addon"

        def upload(body):
            connection = HTTPConnection("127.0.0.1", port, timeout=10)
            try:
                connection.request("POST", path, body=body, headers={
                    "Host": f"127.0.0.1:{port}", "Origin": f"http://127.0.0.1:{port}",
                    "Content-Type": "application/zip", "X-Addonwell-Source": "https://github.com/example/addon"})
                response = connection.getresponse()
                return response.status, response.read().decode("utf-8")
            finally:
                connection.close()

        body = self.archive.read_bytes()
        with patch.object(steward_gui.Jobs, "start", lambda self, *args, **kwargs: started.append(args) or {"id": "t"}):
            with self.cap(len(body)):
                self.assertEqual(upload(body)[0], 202)
            with self.cap(len(body) - 1):
                status, text = upload(body)
                self.assertEqual(status, 400)
                self.assertIn(f"no larger than {len(body) - 1:,} bytes", text)
            self.assertEqual(upload(b"")[0], 400)
        self.assertEqual(len(started), 1)


if __name__ == "__main__":
    unittest.main()
