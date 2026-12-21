"""AW-CF-S0: CurseForge browser-session and lifecycle hardening, driven through fakes only.

No real browser, geckodriver, websocket or network: `subprocess.Popen`, the `websocket` module, the
geckodriver HTTP client and the clock are replaced. One shared fixture job (three CurseForge files,
one whose file ID ends below 100 and one whose file name has a space and a plus) runs through the
Chromium and Firefox routes, BrowserPublisher, the desktop update job and the manual resume.
"""
from contextlib import ExitStack
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import types
import unicodedata
import unittest
from unittest.mock import patch
from urllib.parse import quote
from urllib.request import urlopen as real_urlopen
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from addon_files import StewardError, digest, write_json
from addon_workflow import PublisherDownloadRequired, Workflow, manual_file_name_accepted, manual_verification
from portable_steward import publisher_browser as pb
from portable_steward.curseforge import BrowserPublisher

import test_desktop_updates as base

ROOT = Path(__file__).resolve().parents[1]
CF = "https://www.curseforge.com/wow/addons/"
EDGE = {"name": "Microsoft Edge", "family": "chromium", "path": Path("msedge.exe")}
FIREFOX = {"name": "Firefox", "family": "firefox", "path": Path("firefox.exe")}
# The shared fixture job: slug -> (project ID, file ID, released file name).
FILES = {"alpha": (101, 4321005, "Alpha-1.2.zip"),
         "bravo": (102, 6000123, "Bravo Addon+Extras 2.0.zip"),
         "charlie": (103, 7000456, "Charlie-3.0.zip")}
CASES = json.loads((ROOT / "tests" / "cdn-download-cases.json").read_text(encoding="utf-8"))
KILLERS = ("taskkill", "pkill", "killall")


def cdn(slug, host="mediafilez.forgecdn.net"):
    _, file_id, name = FILES[slug]
    return f"https://{host}/files/{file_id // 1000}/{file_id % 1000}/{quote(name)}"


def file_text(project_id, file_id, name, channel="R\nRelease"):
    return (f"Project ID\n{project_id}\nBack to Files\nFile name\n{name}\nFlavors\nWoW Forever\nFile ID\n{file_id}\n"
            f"Type\n{channel}\nSupported game versions\n1.60.1\nNotes")


def addon_zip(path, folder, version):
    with ZipFile(path, "w") as bundle:
        bundle.writestr(f"{folder}/{folder}.toc", f"## Interface: 16001\n## Version: {version}\n")
    return path


class Clock:
    """Instant time for the module's own deadlines (`time.monotonic` / `time.sleep`)."""

    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class FakeProcess:
    """A process handle we "spawned". `slow` ignores terminate (and Browser.close) until killed."""

    def __init__(self, args, slow=False, code=None):
        self.args, self.slow, self.code = list(args), slow, code
        self.terminated = self.killed = False
        self.waits = []

    def poll(self):
        return self.code

    def exit(self, code=0):
        if self.code is None and not self.slow:
            self.code = code

    def terminate(self):
        self.terminated = True
        self.exit(0)

    def kill(self):
        self.killed = True
        self.code = -9

    def wait(self, timeout=None):
        self.waits.append(timeout)
        if self.code is None:
            raise subprocess.TimeoutExpired(self.args, timeout)
        return self.code


class CdpWorld:
    """A fake Chromium: spawned processes, their DevToolsActivePort files and their CDP sockets."""

    def __init__(self):
        self.processes, self.sockets, self.connected, self.cancelled, self.other_calls = [], [], [], [], []
        self.headers, self.texts, self.cdn_urls, self.crash = {}, {}, {}, set()
        self.slow = False
        self.exit_code = None      # A browser that exits as soon as it starts.
        self.port_text = None      # Override what the browser writes to DevToolsActivePort.
        self.connect_error = None  # Raised by websocket.create_connection.
        self.attach_error = False  # Target.attachToTarget answers with a protocol error.
        self.payloads = {slug: b"zip-" + slug.encode() for slug in FILES}

    # Process and endpoint ---------------------------------------------------------------------
    def popen(self, args, **_):
        args = list(args)
        if any(word in " ".join(map(str, args)).casefold() for word in KILLERS):
            self.other_calls.append(args)
        process = FakeProcess(args, slow=self.slow, code=self.exit_code)
        self.processes.append(process)
        profile = next((Path(a.split("=", 1)[1]) for a in args if str(a).startswith("--user-data-dir=")), None)
        if profile is not None:
            port = 9200 + len(self.processes)
            (profile / "DevToolsActivePort").write_text(self.port_text or f"{port}\n/devtools/browser/fake-{port}\n")
        return process

    def connect(self, url, **_):
        self.connected.append(url)
        if self.connect_error:
            raise self.connect_error
        socket = FakeSocket(self, self.processes[-1])
        self.sockets.append(socket)
        return socket

    @property
    def spawned(self):
        return [p for p in self.processes if "--headless=new" in p.args]

    # Publisher pages --------------------------------------------------------------------------
    def page(self, url):
        if url in self.texts:
            return {"url": url, "text": self.texts[url]}
        for slug, (project_id, file_id, name) in FILES.items():
            if url == f"{CF}{slug}/files/all?version=1.60.1":
                return {"url": url, "text": f"Project ID {project_id}",
                        "foreverGroups": [[[f"/wow/addons/{slug}/files/{file_id}", True, True, False]]]}
            if url == f"{CF}{slug}/files/{file_id}":
                return {"url": url, "text": file_text(project_id, file_id, name), "notes": "", "foreverGroups": []}
        return {"url": url, "text": ""}


class FakeSocket:
    def __init__(self, world, process):
        self.world, self.process, self.queue, self.closed = world, process, [], False
        self.current = self.directory = None
        self.methods = []

    def send(self, data):
        packet = json.loads(data)
        method, params, result = packet["method"], packet.get("params") or {}, {}
        self.methods.append(method)
        world = self.world
        if self.current and (self.current, method) in world.crash:
            self.process.code = 1
            raise ConnectionResetError("browser crashed")
        if method == "Target.createTarget":
            result = {"targetId": "T1"}
        elif method == "Target.attachToTarget":
            if world.attach_error:
                self.queue.append({"id": packet["id"], "error": {"message": "No target"}})
                return
            result = {"sessionId": "S1"}
        elif method == "Page.getFrameTree":
            result = {"frameTree": {"frame": {"id": "F1"}}}
        elif method == "Page.navigate":
            self.current = params["url"]
            self.emitted = False
            self.queue.append({"method": "Network.responseReceived", "sessionId": "S1", "params": {
                "type": "Document", "frameId": "F1",
                "response": {"url": self.current, "status": 200, "headers": world.headers.get(self.current, {})}}})
        elif method == "Runtime.evaluate":
            result = {"result": {"value": world.page(self.current)}}
        elif method == "Browser.setDownloadBehavior":
            self.directory = Path(params["downloadPath"])
        elif method == "Browser.getVersion" and "/download/" in (self.current or "") and not self.emitted:
            slug = self.current.split("/wow/addons/")[1].split("/")[0]
            if self.current not in world.headers:  # A challenged download page starts no transfer.
                self.emitted = True
                guid = f"0123456{len(world.processes) % 10}-1234-1234-1234-0123456789{len(self.methods) % 100:02d}"
                (self.directory / guid).write_bytes(world.payloads[slug])
                size = len(world.payloads[slug])
                self.queue += [
                    {"method": "Browser.downloadWillBegin", "params": {"guid": guid, "frameId": "F1",
                     "url": world.cdn_urls.get(slug, cdn(slug)), "suggestedFilename": FILES[slug][2]}},
                    {"method": "Browser.downloadProgress", "params": {"guid": guid, "receivedBytes": size,
                     "totalBytes": size, "state": "completed"}}]
        elif method == "Browser.cancelDownload":
            world.cancelled.append(params["guid"])
        elif method == "Browser.close":
            self.process.exit(0)
        self.queue.append({"id": packet["id"], "result": result})

    def recv(self):
        if self.process.code is not None and not self.queue:
            raise ConnectionResetError("closed")
        return json.dumps(self.queue.pop(0))

    def close(self):
        self.closed = True


class Fakes(unittest.TestCase):
    """Patches every process, socket, clock and kill path the publisher route could reach."""

    browsers = [EDGE]

    def setUp(self):
        owner = patch("portable_steward.curseforge.SHARED_BUILD", False)  # The owner build: CurseForge browser route on.
        owner.start()
        self.addCleanup(owner.stop)
        if not hasattr(self, "root"):  # The update fixture already made one.
            scratch = tempfile.TemporaryDirectory(dir=ROOT / "tests")
            self.addCleanup(scratch.cleanup)
            self.root = Path(scratch.name)
        self.world = CdpWorld()
        self.killers = []
        websocket = types.ModuleType("websocket")
        websocket.create_connection = self.world.connect
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(sys.modules, {"websocket": websocket}))
        stack.enter_context(patch("portable_steward.publisher_browser.time", Clock()))
        stack.enter_context(patch("portable_steward.publisher_browser.detect", side_effect=lambda: list(self.browsers)))
        stack.enter_context(patch("portable_steward.publisher_browser.subprocess.Popen", side_effect=self.world.popen))
        for name in ("run", "call", "check_call", "check_output"):
            stack.enter_context(patch(f"subprocess.{name}", side_effect=lambda *a, **k: self.killers.append(a)))
        stack.enter_context(patch("os.system", side_effect=lambda *a, **k: self.killers.append(a)))

    def tearDown(self):
        # No global or by-name kill was ever issued, and every spawned browser was reaped.
        self.assertEqual((self.killers, self.world.other_calls), ([], []))

    def job(self, slug, **extra):
        project_id, file_id, name = FILES[slug]
        return {"key": slug, "slug": slug, "project_id": project_id, "file_id": file_id, "name": name,
                "file_page": f"{CF}{slug}/files/{file_id}"} | extra

    def asset(self, slug):
        project_id, file_id, name = FILES[slug]
        return {"id": file_id, "project_id": project_id, "version": name.removesuffix(".zip").rsplit("-", 1)[-1],
                "name": name, "url": f"{CF}{slug}/files/{file_id}", "changelog_url": f"{CF}{slug}/files/{file_id}",
                "notes": "", "beta": False, "provider": "curseforge", "flavour": "Forever", "game_version": "1.60.1"}

    def assert_stopped(self, process):
        self.assertIsNotNone(process.poll(), "a spawned browser outlived its session")


class SessionLifetimeTests(Fakes):
    """Matrix row 1: one isolated browser per job, lazily opened, closed exactly once in `finally`."""

    def publisher(self):
        return BrowserPublisher(self.root / "home")

    def packages(self):
        return {slug: {"source": CF + slug} for slug in FILES}

    def run_job(self, publisher):
        publisher.prime(self.packages())
        for slug in FILES:
            rows = publisher.resolve({"source": CF + slug, "file_id": FILES[slug][1]})
            self.assertEqual((rows[0]["id"], rows[0]["name"]), FILES[slug][1:])
        results = {}
        for slug in FILES:
            destination = self.root / f"{slug}.zip"
            try:
                publisher.download({"source": CF + slug, "file_id": None}, self.asset(slug), destination, lambda *a, **k: None)
                results[slug] = destination.read_bytes()
            except PublisherDownloadRequired as error:
                results[slug] = str(error)
        return results

    def test_prime_lookups_and_downloads_of_one_job_share_one_browser_closed_once(self):
        publisher = self.publisher()
        self.assertEqual(self.world.processes, [])  # Lazy: constructing the job's route launches nothing.
        with Workflow.__new__(Workflow) as flow:
            flow.curseforge = publisher
            results = self.run_job(publisher)
        self.assertEqual(results, {slug: self.world.payloads[slug] for slug in FILES})
        browser, = self.world.spawned
        socket, = self.world.sockets
        self.assertEqual(socket.methods.count("Browser.close"), 1)
        self.assertTrue(socket.closed)
        self.assert_stopped(browser)
        flow.close()  # Idempotent: a second close sends nothing more.
        self.assertEqual(socket.methods.count("Browser.close"), 1)
        with self.assertRaisesRegex(StewardError, "already ended"):
            publisher.lookup("alpha", FILES["alpha"][1])  # A closed session is never reused.
        self.assertEqual(len(self.world.spawned), 1)

    def test_a_failed_file_stays_its_own_row_and_the_next_file_uses_the_same_session(self):
        self.world.cdn_urls["bravo"] = cdn("alpha")  # File 2's download names another file's CDN path.
        publisher = self.publisher()
        try:
            results = self.run_job(publisher)
        finally:
            publisher.close()
        self.assertEqual(results["bravo"], pb.CDN_MISMATCH)
        self.assertEqual((results["alpha"], results["charlie"]), (self.world.payloads["alpha"], self.world.payloads["charlie"]))
        self.assertEqual(len(self.world.cancelled), 1)  # The mismatched transfer was cancelled.
        self.assertEqual(len(self.world.spawned), 1)
        self.assertEqual(self.world.sockets[0].methods.count("Browser.close"), 1)
        self.assert_stopped(self.world.spawned[0])

    def test_an_exception_escaping_the_job_still_closes_its_browser(self):
        publisher = self.publisher()
        with self.assertRaises(KeyboardInterrupt):
            with Workflow.__new__(Workflow) as flow:
                flow.curseforge = publisher
                publisher.prime(self.packages())
                raise KeyboardInterrupt
        self.assert_stopped(self.world.spawned[0])
        self.assertEqual(self.world.sockets[0].methods.count("Browser.close"), 1)

    def test_a_second_job_gets_a_new_session(self):
        for _ in range(2):
            publisher = self.publisher()
            try:
                publisher.prime(self.packages())
            finally:
                publisher.close()
        first, second = self.world.spawned
        self.assertIsNot(first, second)
        self.assertNotEqual(*self.world.connected)
        for process in (first, second):
            self.assert_stopped(process)

    def test_a_browser_that_dies_mid_job_answers_the_rest_without_relaunching(self):
        self.world.crash.add((f"{CF}bravo/files/all?version=1.60.1", "Runtime.evaluate"))
        publisher = self.publisher()
        try:
            publisher.prime(self.packages())
            later = publisher.lookup("charlie", FILES["charlie"][1])
        finally:
            publisher.close()
        rows = publisher.rows
        self.assertEqual(rows["alpha"]["file_id"], FILES["alpha"][1])
        self.assertIn("stopped responding", rows["bravo"]["reason"])
        self.assertIn("not restarted", rows["charlie"]["reason"])
        self.assertIn("not restarted", later["reason"])
        self.assertEqual(len(self.world.spawned), 1)
        self.assert_stopped(self.world.spawned[0])

    def test_partial_start_kills_the_spawned_browser_and_never_retries_in_the_job(self):
        for setup in ({"connect_error": ConnectionRefusedError("refused")}, {"attach_error": True}):
            with self.subTest(setup=setup):
                self.world = CdpWorld()
                for key, value in setup.items():
                    setattr(self.world, key, value)
                with patch("portable_steward.publisher_browser.subprocess.Popen", side_effect=self.world.popen), \
                        patch.dict(sys.modules, {"websocket": types.SimpleNamespace(create_connection=self.world.connect)}):
                    publisher = self.publisher()
                    publisher.prime(self.packages())
                    again = publisher.lookup("alpha", FILES["alpha"][1])
                    publisher.close()
                browser, = self.world.spawned
                self.assert_stopped(browser)
                self.assertTrue(all("reason" in row for row in publisher.rows.values()))
                self.assertIn("not restarted", again["reason"])
                for socket in self.world.sockets:
                    self.assertTrue(socket.closed)


class UpdateJobSessionTests(Fakes, base.UpdateFixture):
    """Matrix row 1 through the desktop update job: one session per job, closed before any commit."""

    def setUp(self):
        base.UpdateFixture.setUp(self)
        Fakes.setUp(self)

    def candidates(self):
        keys = {}
        for slug, (project_id, file_id, name) in FILES.items():
            folder = slug.capitalize()
            source = CF + slug
            self.library.change(self.library.inspect(addon_zip(self.root / f"{slug}-old.zip", folder, "1.0"),
                                                     name=folder, source=source, version="1.0"))
            key = next(k for k, row in self.library.read()["packages"].items() if row["name"] == folder)
            self.world.payloads[slug] = addon_zip(self.root / f"{slug}-new.zip", folder, "2.0").read_bytes()
            cache = self.desktop.cache()
            cache["items"][key] = {"state": "Available", "candidate": self.asset(slug) | {"version": "2.0"},
                                   "installed": base.identity(self.library.read()["packages"][key])}
            write_json(self.desktop.cache_file(), cache)
            keys[slug] = key
        return keys

    def test_three_curseforge_releases_download_on_one_browser_that_closes_before_installing(self):
        keys = self.candidates()
        self.world.cdn_urls["bravo"] = cdn("bravo").replace("/123/", "/0123/")  # Padded: refused for file 2 only.
        change = self.library.change

        def checked_change(*args, **kwargs):
            self.assert_stopped(self.world.spawned[0])  # The browser ended with preparation.
            return change(*args, **kwargs)

        with patch.object(self.library, "change", side_effect=checked_change):
            result = self.update(list(keys.values()))
        states = {item["id"]: item["state"] for item in result["items"]}
        self.assertEqual(states, {keys["alpha"]: "installed", keys["bravo"]: "manual_required", keys["charlie"]: "installed"})
        bravo = next(item for item in result["items"] if item["id"] == keys["bravo"])
        self.assertIn(pb.CDN_MISMATCH, bravo["message"])
        self.assertEqual(bravo["manual_verification"], "user_selected_zip")
        self.assertEqual(len(self.world.spawned), 1)
        self.assertEqual(self.world.sockets[0].methods.count("Browser.close"), 1)

    def test_a_job_that_fails_before_preparing_still_closes_nothing_it_never_opened(self):
        keys = self.candidates()
        with self.assertRaises(StewardError):
            self.update(list(keys.values()), manual_files={"other": "x.zip"})
        self.assertEqual(self.world.processes, [])


class ManualCurseForgeResumeTests(base.UpdateFixture):
    """Matrix row 2: a hand-downloaded CurseForge ZIP resumes exactly the waiting item, labelled honestly."""

    def setUp(self):
        super().setUp()
        self.source = CF + "charlie"
        self.library.change(self.library.inspect(self.create_zip("Charlie", "1.0"), name="Charlie", source=self.source, version="1.0"))
        self.key = next(k for k, row in self.library.read()["packages"].items() if row["name"] == "Charlie")
        self.archive = self.create_zip("Charlie", "2.0")
        self.candidate = {"id": 22, "project_id": 12, "version": "2.0", "name": self.archive.name, "url": self.source + "/files/22",
                          "changelog_url": self.source + "/files/22", "notes": "", "beta": False, "provider": "curseforge",
                          "flavour": "Forever", "game_version": "1.60.1"}
        self.cache(self.candidate)
        challenged = patch("portable_steward.curseforge.run", return_value={"charlie": {"key": "charlie", "reason": pb.CHALLENGE}})
        challenged.start()
        self.addCleanup(challenged.stop)
        self.waiting = self.update([self.key])
        self.item, = self.waiting["items"]
        self.before = self.library.read()["packages"][self.key]
        self.before_bytes = self.library.file.read_bytes()

    def cache(self, candidate):
        cache = self.desktop.cache()
        cache["items"][self.key] = {"state": "Available", "candidate": candidate,
                                    "installed": base.identity(self.library.read()["packages"][self.key])}
        write_json(self.desktop.cache_file(), cache)

    def resume(self, path, key=None, prior=None):
        return self.update([self.key], manual_files={key or self.key: str(path)}, prior_items=prior or self.waiting["items"])

    def copy(self, name, data=None):
        # Each copy gets its own folder, so names that differ only by case never meet on a Windows disk.
        self.copies = getattr(self, "copies", 0) + 1
        path = self.root / "downloads" / str(self.copies) / name
        path.parent.mkdir(parents=True)
        path.write_bytes(self.archive.read_bytes() if data is None else data)
        return path

    def assert_unchanged(self, result=None):
        self.assertEqual(self.library.read()["packages"][self.key], self.before)
        self.assertEqual(self.library.file.read_bytes(), self.before_bytes)
        if result is not None:
            self.assertEqual((result["installed"], result["items"][0]["state"]), (0, "manual_required"))

    def test_the_waiting_item_offers_a_user_selected_resume_and_no_publisher_hash(self):
        self.assertEqual((self.item["state"], self.item["issue"]["action"]), ("manual_required", "open_publisher"))
        self.assertEqual((self.item["manual_verification"], self.item["manual_import_available"]), ("user_selected_zip", True))
        self.assertIsNone(self.item["release_sha256"])
        self.assertIn("not verified against a publisher checksum", self.item["message"])

    def test_the_exact_name_resumes_with_local_digest_and_user_selected_provenance(self):
        chosen = self.copy(self.archive.name)  # The released name, exactly as the publisher released it.
        result = self.resume(chosen)
        item, = result["items"]
        self.assertEqual(item["state"], "installed")
        self.assertEqual(item["manual_zip"], {"verification": "user_selected_zip", "file_name": chosen.name,
                                              "local_sha256": digest(self.archive)})
        self.assertIsNone(item["release_sha256"])
        self.assertNotIn("publisher SHA-256", item["message"])
        self.assertIn("not verified against a publisher checksum", item["message"])
        row = self.library.read()["packages"][self.key]
        self.assertEqual((row["version"], row["archive_sha256"]), ("2.0", digest(self.archive)))
        self.assertIsNone((row.get("asset") or {}).get("sha256"))

    def test_any_variant_of_the_released_name_is_refused_and_the_library_is_unchanged(self):
        name = self.archive.name  # Charlie-2.0.zip
        stem = name.removesuffix(".zip")
        variants = (name.upper().replace(".ZIP", ".zip"), name.lower(), name.swapcase(), stem + ".ZIP",
                    stem + " (1).zip", stem + "(1).zip", " " + name, stem + " .zip", "Charlie\u00a0-2.0.zip")
        for variant in variants:
            with self.subTest(variant=variant):
                self.assertNotEqual(variant, name)
                refused = self.resume(self.copy(variant))
                self.assertIn(f"Choose the ZIP named {name}, as the publisher released it",
                              refused["items"][0]["message"])
                self.assertEqual(refused["items"][0]["issue"]["kind"], "invalid_archive")
                self.assertNotIn("manual_zip", refused["items"][0])
                self.assert_unchanged(refused)
        # After every refusal, the exact name still resumes the same waiting release.
        self.assertEqual(self.resume(self.copy(name))["items"][0]["state"], "installed")

    def test_a_unicode_normalization_variant_is_refused_and_the_exact_form_resumes(self):
        released = unicodedata.normalize("NFC", "Charli\u00e9-2.0.zip")
        variant = unicodedata.normalize("NFD", released)
        self.assertNotEqual(variant, released)
        self.cache(self.candidate | {"name": released})
        waiting = self.update([self.key])
        self.assertEqual((waiting["items"][0]["state"], waiting["items"][0]["release_file"]), ("manual_required", released))
        refused = self.resume(self.copy(variant), prior=waiting["items"])
        self.assertIn(f"Choose the ZIP named {released}", refused["items"][0]["message"])
        self.assert_unchanged(refused)
        done = self.resume(self.copy(released), prior=waiting["items"])
        self.assertEqual((done["items"][0]["state"], done["items"][0]["manual_zip"]["file_name"]), ("installed", released))

    def test_wrong_name_non_zip_bad_content_other_key_and_stale_resumes_are_refused(self):
        refused = self.resume(self.copy("Charlie-2.0 (1).zip"))
        self.assertIn(f"Choose the ZIP named {self.archive.name}", refused["items"][0]["message"])
        self.assert_unchanged(refused)
        refused = self.resume(self.copy(self.archive.name + ".txt"))
        self.assertIn("Choose a downloaded addon ZIP", refused["items"][0]["message"])
        self.assert_unchanged(refused)
        other = self.root / "other" / self.archive.name
        other.parent.mkdir()
        addon_zip(other, "SomethingElse", "2.0")
        refused = self.resume(other)
        self.assertIn("does not contain any folder", refused["items"][0]["message"])
        self.assert_unchanged(refused)
        with self.assertRaisesRegex(StewardError, "exact waiting release"):
            self.resume(self.copy(self.archive.name), key="another-package")
        # A prior item that is not this waiting step (another job's or an installed record) is refused.
        for prior in ({**self.item, "state": "installed"}, {**self.item, "candidate_identity": "0" * 64},
                      {**self.item, "manual_verification": "publisher_sha256"}):
            with self.subTest(prior=prior.get("state")), self.assertRaisesRegex(StewardError, "exact waiting release"):
                self.resume(self.copy(self.archive.name), prior=[prior])
        # The release changed on the publisher while the step waited: the old ZIP no longer applies.
        self.cache(self.candidate | {"id": 23, "url": self.source + "/files/23"})
        with self.assertRaisesRegex(StewardError, "exact waiting release"):
            self.resume(self.copy(self.archive.name))
        self.assert_unchanged()

    def test_the_bridge_refuses_another_job_and_a_stale_job(self):
        self.desktop.job = {"id": "latest", "action": "update", "state": "manual_required", "items": self.waiting["items"],
                            "target": base.identity(str(self.library.game.root))}
        self.desktop._save_job()
        with self.assertRaisesRegex(StewardError, "latest update results"):
            self.desktop.request("resume_update", {"job_id": "older", "package_id": self.key, "path": str(self.archive)})
        self.assert_unchanged()


class PublisherChecksumResumeTests(base.UpdateFixture):
    """Matrix row 2, unchanged half: a row with a publisher SHA-256 keeps byte equality."""

    def test_a_hashed_row_refuses_a_different_zip_and_records_publisher_verification_for_the_exact_one(self):
        key, archive = self.candidate("Delta")
        with patch("portable_steward.publishers.download", side_effect=OSError("Publisher needs interaction")):
            waiting = self.update([key])
        self.assertEqual(waiting["items"][0]["manual_verification"], "publisher_sha256")
        self.assertEqual(waiting["items"][0]["release_sha256"], digest(archive))
        same_name = self.root / "elsewhere" / archive.name
        same_name.parent.mkdir()
        same_name.write_bytes(self.create_zip("Delta", "2.0-repacked").read_bytes())
        refused = self.update([key], manual_files={key: str(same_name)}, prior_items=waiting["items"])
        self.assertIn("does not match", refused["items"][0]["message"])
        self.assertEqual(self.library.read()["packages"][key]["version"], "1.0")
        # The digest decides a hashed row: a renamed, recapitalised, browser-numbered copy is accepted.
        renamed = self.root / "delta-2.0 (1).zip"
        renamed.write_bytes(archive.read_bytes())
        done = self.update([key], manual_files={key: str(renamed)}, prior_items=refused["items"])
        self.assertEqual(done["items"][0]["state"], "installed")
        self.assertEqual(done["items"][0]["manual_zip"]["verification"], "publisher_sha256")
        self.assertEqual(done["items"][0]["message"], "Installed successfully")


class ManualVerificationRuleTests(unittest.TestCase):
    def test_one_rule_decides_every_asset(self):
        page = CF + "charlie/files/22"
        curseforge = {"provider": "curseforge", "id": 22, "url": page, "name": "Charlie-2.0.zip"}
        github = {"name": "Delta-2.0.zip", "sha256": "a" * 64, "url": "https://github.com/x/y/releases/download/2.0/Delta-2.0.zip"}
        for asset, expected in ((curseforge, "user_selected_zip"), (github, "publisher_sha256"),
                                (curseforge | {"sha256": "a" * 64}, None),  # CurseForge never has one: claimed is refused.
                                (curseforge | {"id": 23}, None), (curseforge | {"url": page + "/x"}, None),
                                (curseforge | {"name": "Charlie-2.0.rar"}, None), (curseforge | {"name": "../x.zip"}, None),
                                (curseforge | {"id": True}, None), (github | {"sha256": "A" * 64}, None),
                                ({k: v for k, v in github.items() if k != "sha256"}, None), (None, None), ({}, None)):
            with self.subTest(asset=asset):
                self.assertEqual(manual_verification(asset), expected)

    def test_one_name_rule_for_a_hand_downloaded_zip(self):
        released = {"name": "Charlie-2.0.zip"}
        self.assertTrue(manual_file_name_accepted("user_selected_zip", released, "Charlie-2.0.zip"))
        # Byte-for-byte string equality: no case folding, normalization, trimming or duplicate suffix.
        for name in ("charlie-2.0.zip", "CHARLIE-2.0.ZIP", "Charlie-2.0.ZIP", "Charlie-2.0 (1).zip", " Charlie-2.0.zip",
                     "Charlie-2.0.zip ", "Charlie-2.0.zip\n", "Charlie-2.0 .zip", b"Charlie-2.0.zip", None, ""):
            with self.subTest(name=name):
                self.assertFalse(manual_file_name_accepted("user_selected_zip", released, name))
        accented = {"name": unicodedata.normalize("NFC", "Charli\u00e9-2.0.zip")}
        self.assertTrue(manual_file_name_accepted("user_selected_zip", accented, accented["name"]))
        self.assertFalse(manual_file_name_accepted("user_selected_zip", accented, unicodedata.normalize("NFD", accented["name"])))
        for asset in ({}, None, {"name": None}):
            self.assertFalse(manual_file_name_accepted("user_selected_zip", asset, "Charlie-2.0.zip"))
        # A publisher SHA-256 decides a hashed release, so any name is accepted there.
        for name in ("Charlie-2.0.zip", "charlie-2.0 (1).zip", "download.zip"):
            self.assertTrue(manual_file_name_accepted("publisher_sha256", released, name))
        for verification in (None, "anything", "USER_SELECTED_ZIP"):
            self.assertFalse(manual_file_name_accepted(verification, released, "Charlie-2.0.zip"))


class RecordedResumeTests(unittest.TestCase):
    def test_a_recorded_item_is_read_back_fail_closed_and_older_records_mean_only_their_hash(self):
        from portable_steward.desktop_updates import manual_resume
        waiting = {"state": "manual_required", "manual_import_available": True, "manual_verification": "user_selected_zip"}
        older = {"state": "manual_required", "manual_import_available": True, "release_sha256": "b" * 64}
        for item, expected in ((waiting, "user_selected_zip"), (older, "publisher_sha256"),
                               (waiting | {"manual_verification": "anything"}, None), (waiting | {"manual_verification": None}, None),
                               (waiting | {"state": "installed"}, None), (waiting | {"manual_import_available": "yes"}, None),
                               ({**older, "release_sha256": None}, None), (None, None)):
            with self.subTest(item=item):
                self.assertEqual(manual_resume(item), expected)


class PatchNotesChallengeTests(Fakes):
    def test_the_linked_notes_reader_uses_the_shared_classifier_on_chromium_headers(self):
        import public_changelogs
        self.world.headers[public_changelogs.ELLESMERE] = {"Cf-Mitigated": "challenge"}
        with self.assertRaisesRegex(StewardError, "requires browser verification"):
            public_changelogs.read_ellesmere(self.root / "home", "1.0", "2.0")
        browser, = self.world.spawned
        self.assert_stopped(browser)


class CdnBindingTests(Fakes):
    """Matrix row 3: one fail-closed CDN rule, applied to Chromium events and Firefox receipts alike."""

    def cases(self):
        for slug, url, allowed, why in CASES["cases"]:
            target = CASES["files"][slug]
            yield target["file_id"], target["filename"], url, allowed, why

    def test_the_shared_table(self):
        for file_id, filename, url, allowed, why in self.cases():
            with self.subTest(why=why, url=url):
                self.assertIs(pb.cdn_download_matches(url, file_id, filename), allowed)
        for bad in ((None, 22, "a.zip"), ("https://edge.forgecdn.net/files/0/22/a.zip", "22", "a.zip"),
                    ("https://edge.forgecdn.net/files/0/22/a.zip", 22, None), ("https://edge.forgecdn.net/files/0/0/a.zip", 0, "a.zip")):
            self.assertFalse(pb.cdn_download_matches(*bad))

    def test_chromium_download_events_use_the_rule_on_one_session(self):
        session = pb.PublisherSession(self.root / "home")
        try:
            for file_id, filename, url, allowed, why in self.cases():
                if file_id != FILES["alpha"][1]:
                    continue
                with self.subTest(why=why), tempfile.TemporaryDirectory(dir=self.root) as directory:
                    self.world.cdn_urls["alpha"] = url
                    row = session.run([self.job("alpha")], Path(directory))["alpha"]
                    self.assertEqual(not row.get("reason"), allowed, row)
                    self.assertEqual((Path(directory) / FILES["alpha"][2]).is_file(), allowed)
        finally:
            session.close()
        self.assertEqual(len(self.world.spawned), 1)  # Rejections are per file; the session survives.

    def test_firefox_receipts_are_rechecked_by_python(self):
        for file_id, filename, url, allowed, why in self.cases():
            with self.subTest(why=why), tempfile.TemporaryDirectory(dir=self.root) as work:
                staging, directory = Path(work) / "staging", Path(work) / "out"
                staging.mkdir(), directory.mkdir()
                (staging / filename).write_bytes(b"zip")
                job = {"key": "k", "file_id": file_id, "name": filename}
                row = pb.firefox_receipt({"key": "k", "file_id": file_id, "filename": filename, "source": url}, job, directory, staging)
                self.assertEqual(not row.get("reason"), allowed, row)
                self.assertEqual((directory / filename).is_file(), allowed)
                self.assertFalse((staging / filename).exists())  # Moved when accepted, removed when refused.


class ChallengeTests(Fakes):
    """Matrix row 4: `cf-mitigated: challenge` first, English text second, one typed outcome."""

    def test_the_classifier(self):
        for headers, text, title, expected in (
                ({"cf-mitigated": "challenge"}, "", "", True), ({"CF-Mitigated": "Challenge"}, "Bitte warten", "", True),
                ([("Cf-Mitigated", " CHALLENGE ")], "Un instant…", "", True), ({"cf-mitigated": "other, challenge"}, "", "", True),
                ({}, "Performing security verification", "", True), (None, "Verify you are human", "", True),
                ({"cf-mitigated": "block"}, "Project ID 12", "", False), ({"server": "cloudflare"}, "", "", False),
                (None, "", "Just a moment...", True), (None, "", "Access denied | site", True),
                (None, "", "SecurityCheck - World of Warcraft Addons", False), ("garbage", 7, None, False)):
            with self.subTest(headers=headers, text=text, title=title):
                self.assertIs(pb.is_challenge(headers, text, title), expected)

    def check_job(self, url, headers, text=None):
        self.world.headers[url] = headers
        self.world.texts.pop(url, None)
        if text is not None:
            self.world.texts[url] = text
        session = pb.PublisherSession(self.root / "home")
        try:
            return session.run([{"key": "alpha", "slug": "alpha", "project_id": None}])["alpha"]
        finally:
            session.close()

    def test_chromium_reads_the_main_frame_header_in_any_language(self):
        listing = f"{CF}alpha/files/all?version=1.60.1"
        start = pb.time.now
        row = self.check_job(listing, {"CF-MITIGATED": "challenge"}, "Bitte bestätigen Sie, dass Sie ein Mensch sind")
        self.assertEqual(row["reason"], pb.CHALLENGE)
        self.assertLess(pb.time.now - start, 2)  # Stopped on the first poll, not after the 18-second loop.
        self.assertEqual(self.check_job(listing, {}, "Performing security verification")["reason"], pb.CHALLENGE)
        self.assertEqual(self.check_job(listing, {"server": "cloudflare"})["file_id"], FILES["alpha"][1])

    def test_chromium_stops_a_challenged_download_page(self):
        self.world.headers[f"{CF}alpha/download/{FILES['alpha'][1]}"] = {"cf-mitigated": "challenge"}
        session = pb.PublisherSession(self.root / "home")
        try:
            row = session.run([self.job("alpha")], self.root)["alpha"]
        finally:
            session.close()
        self.assertEqual(row["reason"], pb.CHALLENGE)

    def test_firefox_reports_evidence_and_python_decides(self):
        job = {"key": "k"}
        for evidence, expected in (({"headers": {"cf-mitigated": "challenge"}, "text": ""}, pb.CHALLENGE),
                                   ({"headers": {}, "text": "Verify you are human"}, pb.CHALLENGE),
                                   ({"headers": {}, "text": "Seite nicht gefunden"}, "Publisher page did not expose its project ID in Firefox"),
                                   (None, "Publisher page did not expose its project ID in Firefox")):
            row = {"key": "k", "reason": "Publisher page did not expose its project ID in Firefox"}
            if evidence is not None:
                row["evidence"] = evidence
            self.assertEqual(pb.firefox_receipt(row, job, None, None), {"key": "k", "reason": expected})


class GeckoWorld:
    """geckodriver's HTTP API, with the temporary helper replaced by a script that posts its receipts."""

    def __init__(self, test):
        self.test, self.requests, self.installed = test, [], 0
        self.delete_error = None

    def urlopen(self, request, timeout=None):
        path, method = request.full_url.split(":", 2)[2].split("/", 1)[1], request.get_method()
        self.requests.append((method, "/" + path))
        body = json.loads(request.data) if request.data else None
        value = None
        if path == "status":
            value = {"ready": True}
        elif path == "session":
            value = {"sessionId": "G1", "capabilities": {}}
            self.prefs = body["capabilities"]["alwaysMatch"]["moz:firefoxOptions"]["prefs"]
        elif path.endswith("moz/addon/install"):
            self.installed += 1
            self.helper(Path(body["path"]))
            value = "addonwell-publisher@local.invalid"
        elif method == "DELETE" and self.delete_error:
            raise self.delete_error
        return BytesIO(json.dumps({"value": value}).encode())

    def helper(self, xpi):
        with ZipFile(xpi) as bundle:
            job = json.loads(bundle.read("job.json"))
            self.manifest = json.loads(bundle.read("manifest.json"))
        post = lambda row: real_urlopen(job["receipt"], data=json.dumps(row).encode(), timeout=5).close()
        for item in job["queue"]:
            slug = item["slug"]
            project_id, file_id, name = FILES[slug]
            if job["downloadDir"]:
                (Path(job["downloadDir"]) / name).write_bytes(b"zip-" + slug.encode())
                post({"key": item["key"], "project_id": project_id, "file_id": file_id, "file_page": item["file_page"],
                      "filename": name, "download_page": f"{CF}{slug}/download/{file_id}",
                      "source": self.test.world.cdn_urls.get(slug, cdn(slug))})
            elif slug == "bravo":
                post({"key": item["key"], "reason": "CurseForge requires browser verification",
                      "evidence": {"headers": {"cf-mitigated": "challenge"}, "text": ""}})
            else:
                post({"key": item["key"], "project_id": project_id, "file_id": file_id, "file_name": name,
                      "url": f"{CF}{slug}/files/{file_id}", "flavour": "Forever", "game_version": "1.60.1", "release_type": "release"})
        post({"done": True})


class FirefoxSessionTests(Fakes):
    browsers = [FIREFOX]

    def setUp(self):
        super().setUp()
        self.gecko = GeckoWorld(self)
        driver = self.root / "geckodriver.exe"
        driver.write_bytes(b"")
        real = pb.resource
        for target, effect in (("portable_steward.publisher_browser.urlopen", self.gecko.urlopen),
                               ("portable_steward.publisher_browser.resource",
                                lambda name: driver if name == "geckodriver.exe" else real(name))):
            mocked = patch(target, side_effect=effect)
            mocked.start()
            self.addCleanup(mocked.stop)

    def test_prime_lookup_and_downloads_share_one_geckodriver_with_python_checks(self):
        self.world.cdn_urls["charlie"] = cdn("charlie").replace("/456/", "/457/")
        publisher = BrowserPublisher(self.root / "home")
        try:
            publisher.prime({slug: {"source": CF + slug} for slug in FILES})
            found = publisher.lookup("alpha", FILES["alpha"][1])
            outcomes = {}
            for slug in ("alpha", "bravo", "charlie"):
                destination = self.root / f"{slug}.zip"
                try:
                    publisher.download({"source": CF + slug, "file_id": None}, self.asset(slug), destination, lambda *a, **k: None)
                    outcomes[slug] = destination.read_bytes()
                except PublisherDownloadRequired as error:
                    outcomes[slug] = str(error)
        finally:
            publisher.close()
        driver, = self.world.processes
        self.assert_stopped(driver)
        self.assertEqual(self.gecko.installed, 5)  # prime, lookup and three downloads: one helper each, one session.
        self.assertEqual([r for r in self.gecko.requests if r[1] == "/session"], [("POST", "/session")])
        self.assertIn(("DELETE", "/session/G1"), self.gecko.requests)
        self.assertEqual(publisher.rows["bravo"]["reason"], pb.CHALLENGE)
        self.assertEqual(found["file_id"], FILES["alpha"][1])
        self.assertEqual(outcomes, {"alpha": b"zip-alpha", "bravo": b"zip-bravo", "charlie": pb.CDN_MISMATCH})
        self.assertIn("webRequest", self.gecko.manifest["permissions"])

    def test_failed_session_delete_and_slow_geckodriver_are_killed_by_handle_without_raising(self):
        self.gecko.delete_error = OSError("geckodriver hung")
        self.world.slow = True
        session = pb.PublisherSession(self.root / "home")
        session.run([{"key": "alpha", "slug": "alpha", "project_id": None}])
        session.close()  # Never raises.
        driver, = self.world.processes
        self.assertTrue((driver.terminated, driver.killed) == (True, True))
        self.assertEqual(session.driver.shutdown, "killed")


class ProcessLifecycleTests(Fakes):
    """Matrix row 5: stale endpoints, dead browsers and slow shutdowns."""

    def chromium(self, profile):
        return pb.Chromium(EDGE, profile)

    def test_a_stale_port_file_is_removed_before_launch_and_never_attached_to(self):
        profile = self.root / "profile"
        profile.mkdir()
        (profile / "DevToolsActivePort").write_text("9999\n/devtools/browser/stale\n")
        browser = self.chromium(profile)
        try:
            self.assertNotIn("9999", self.world.connected[0])
            self.assertIn(f"{9200 + len(self.world.processes)}", self.world.connected[0])
        finally:
            browser.close()

    def test_a_port_file_from_a_browser_that_already_exited_fails_clearly_and_is_reaped(self):
        self.world.exit_code = 3
        with self.assertRaisesRegex(StewardError, r"closed before its isolated publisher session started \(exit code 3\)"):
            self.chromium(self.root / "profile")
        self.assertEqual(self.world.connected, [])

    def test_an_invalid_or_out_of_range_endpoint_is_refused_and_our_process_stopped(self):
        for text in ("80\n/devtools/browser/x\n", "99999\n/devtools/browser/x\n", "9222\n/json/version\n"):
            with self.subTest(text=text):
                self.world.port_text = text
                with self.assertRaisesRegex(StewardError, "Invalid browser endpoint"):
                    self.chromium(self.root / f"profile-{len(self.world.processes)}")
                self.assert_stopped(self.world.processes[-1])
        self.assertEqual(self.world.connected, [])

    def test_a_slow_browser_is_killed_through_its_own_handle_and_close_never_raises(self):
        self.world.slow = True
        browser = self.chromium(self.root / "profile")
        self.assertEqual(browser.close(), "killed")
        process, = self.world.processes
        self.assertEqual((process.killed, process.waits), (True, [15, 5]))
        self.assertEqual(browser.close(), "killed")  # Idempotent.

    def test_stop_process_outcomes(self):
        quick, slow, gone = FakeProcess(["a"]), FakeProcess(["b"], slow=True), FakeProcess(["c"], code=0)
        self.assertEqual([pb.stop_process(quick), pb.stop_process(slow), pb.stop_process(gone), pb.stop_process(None)],
                         ["terminated", "killed", "exited", "exited"])
        stuck = FakeProcess(["d"], slow=True)
        stuck.kill = lambda: None  # The kill is not observed in time: reported, never raised.
        self.assertEqual(pb.stop_process(stuck), "unconfirmed")


class RunnerReferenceTests(unittest.TestCase):
    """Matrix row 5: no code path names a runner file that is not in the tree."""

    def test_every_firefox_runner_file_named_by_tools_exists(self):
        import re
        named = set()
        for path in (ROOT / "tools").rglob("*"):
            if path.suffix in (".py", ".js", ".ps1", ".mjs") and "__pycache__" not in path.parts:
                named |= set(re.findall(r"firefox-runner/([A-Za-z0-9_.-]+\.(?:mjs|js|exe|md))", path.read_text(encoding="utf-8", errors="replace")))
        for name in named - {"geckodriver.exe"}:  # geckodriver is fetched and verified by the Windows build.
            self.assertTrue((ROOT / "tools" / "firefox-runner" / name).is_file(), name)
        import harness_state
        self.assertFalse([p for p in harness_state.REVISION_INPUTS if "firefox-runner" in p and not (ROOT / p).is_file()])

    def test_the_harness_cli_paths_run_on_the_current_runner_or_fail_clearly(self):
        import check_updates
        import prepare_updates
        with patch("portable_steward.publisher_browser.detect", return_value=[]):
            self.assertIn("not installed", check_updates.firefox_coverage([{"key": "a", "slug": "a", "project_id": None}])["a"]["reason"])
            with tempfile.TemporaryDirectory(dir=ROOT / "tests") as work:
                rows = prepare_updates.firefox_stage([{"key": "a"}], Path(work) / "out")
            self.assertIn("requires an installed Firefox", rows["a"]["reason"])
        calls = []

        class Session:
            def __init__(self, home, preferred, progress=None):
                calls.append(preferred)
            def __enter__(self):
                return self
            def __exit__(self, *_):
                calls.append("closed")
            def run(self, queue, directory=None, progress=None):
                return {job["key"]: {"key": job["key"], "file_id": 1} for job in queue}

        queue = [{"key": f"k{i}", "slug": f"k{i}", "project_id": None} for i in range(61)]
        with patch("portable_steward.publisher_browser.detect", return_value=[EDGE, FIREFOX]), \
                patch("portable_steward.publisher_browser.PublisherSession", Session):
            rows = check_updates.firefox_coverage(queue)
        self.assertEqual((len(rows), calls), (61, ["Firefox", "closed"]))  # One Firefox session, closed.


if __name__ == "__main__":
    unittest.main()
