"""Official browser protocols, isolated profiles, ordinary publisher downloads.

No personal profiles, stealth switches, disabled TLS, or direct CDN guessing.
Firefox uses Mozilla's temporary-addon endpoint and the established parser.
Chrome and Edge use their shared DevTools protocol and the same page evidence.

AW-CF-S0 lifecycle invariant. Each concern has exactly one authority here:

* `PublisherSession` owns the one isolated browser of one job. It is opened lazily by the job's
  first publisher operation; prime, every file-ID lookup and every download of that job run on it;
  `close()` (the job's `finally`, through `Workflow.close`) ends it exactly once. A closed session
  refuses work, a session whose browser died answers every later file with that reason (no silent
  relaunch), and a new job always gets a new session. A per-file failure stays that file's row.
* `stop_process` is the only shutdown path for a process this module started (Chromium, geckodriver):
  terminate, bounded wait, then kill that one handle, bounded wait. It never raises for a slow
  process and never names an executable, so no personal Edge, Chrome or Firefox is ever touched.
* `cdn_download_matches` is the only rule binding an observed CDN URL to the reviewed file. The
  Firefox helper mirrors it to stop early; Python re-checks every Firefox receipt with it.
* `is_challenge` is the only Cloudflare-challenge classifier: the `cf-mitigated: challenge` response
  header first, English page text second. Chromium, the Firefox helper's reports and the linked
  patch-notes reader all go through it.
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from contextlib import contextmanager, nullcontext
from pathlib import Path
from urllib.parse import unquote
from urllib.request import Request, urlopen
from zipfile import ZipFile
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time

from addon_files import DownloadStalled, StewardError, require_archive_size, safe_path
import size_policy
from portable_steward.library import require
from portable_steward import storage
from portable_steward.storage import BrowserReservation, reserve

ORIGIN = "https://www.curseforge.com"
CDN = {"mediafilez.forgecdn.net", "edge.forgecdn.net", "media.forgecdn.net"}
CHALLENGE = ("CurseForge requires browser verification. Open the exact release page and import its downloaded ZIP; "
             "your selection is kept.")
CDN_MISMATCH = "The browser download does not match the selected publisher file."
CHALLENGE_TEXT = ("Performing security verification", "Verify you are human")
# Cloudflare's own interstitial titles, anchored so an addon or page merely named "Security..." is not one.
CHALLENGE_TITLE = re.compile(r"\s*(?:just a moment|attention required|access denied|one more step|"
                             r"verify(?:ing)? you are human|security (?:check|verification))\b", re.I)
PAGE = r"""({url:location.href,text:document.body?.innerText.slice(0,60000)||'',
 notes:(document.querySelector('.file-details-changelog .changelog, .file-changelog, [class*=changelog-content]')?.innerText||'').slice(0,12000),
 foreverGroups:[...document.querySelectorAll('#recent-files > h4')].filter(h=>h.innerText.trim()==='WoW Forever').map(h=>{
 const cards=[];for(let c=h.nextElementSibling;c&&c.tagName!=='H4';c=c.nextElementSibling){if(c.matches('a.file-card[href]'))
 cards.push([c.getAttribute('href'),!!c.querySelector('.channel-tag.release'),c.querySelector('.tag')?.textContent.trim()==='Latest release',!!c.querySelector('.channel-tag.beta')]);}return cards;})})"""


class BrowserVerificationRequired(StewardError):
    """The publisher served a browser-verification (challenge) page. A manual step, never a bypass."""

    def __init__(self, message=CHALLENGE):
        super().__init__(message, issue_kind="publisher_interaction")


class DownloadNameRefused(StewardError):
    """KG-UX-manual-zip: the background download refuses the publisher's file name. Still a manual-download step
    (the publisher page has the file; the Import downloaded ZIP routes take it), but not a missing-checksum case,
    so `checksum_tail` False keeps the "no publisher SHA-256" guidance (desktop_updates) off it."""

    manual_download = True
    checksum_tail = False

    def __init__(self, message=None):
        super().__init__(message or DOWNLOAD_NAME_REFUSED, issue_kind="publisher_interaction")


class SessionLost(StewardError):
    """The job's publisher browser itself stopped (protocol, process or helper failure), not one file."""


def is_challenge(headers=None, text="", title=""):
    """True when a publisher response is a Cloudflare challenge.

    `headers` (a mapping or name/value pairs, any casing) is the primary evidence: `cf-mitigated`
    naming `challenge`. The English page text and Cloudflare's interstitial title are secondary, for
    routes that cannot see headers. Anything unreadable is simply not evidence.
    """
    pairs = headers.items() if isinstance(headers, dict) else headers if isinstance(headers, (list, tuple)) else ()
    for pair in pairs:
        try:
            name, value = pair
        except (TypeError, ValueError):
            continue
        if (isinstance(name, str) and name.strip().casefold() == "cf-mitigated" and isinstance(value, str)
                and "challenge" in {part.strip().casefold() for part in re.split(r"[,\n]", value)}):
            return True
    if isinstance(text, str) and any(marker in text for marker in CHALLENGE_TEXT):
        return True
    return isinstance(title, str) and bool(CHALLENGE_TITLE.match(title))


CDN_URL = re.compile(r"https://([a-z0-9.-]+)(/[^?#\\\s]*)")


def cdn_download_matches(url, file_id, filename):
    """True only for the CurseForge CDN URL of exactly this file.

    `https://<host in CDN>/files/<file_id // 1000>/<file_id % 1000>/<filename>`, both numbers plain
    decimal (file 4321005 is `/files/4321/5/`, never `/005/`). The last segment may be the URL-encoded
    form of the filename (`%20`, `%2B`); it must decode to the filename exactly. Fails closed on any
    other scheme or host, userinfo, an explicit port (`:443` too: CurseForge never names one), a query
    or fragment, a backslash or space, a missing or extra segment, and undecodable escapes.
    """
    if not (isinstance(url, str) and type(file_id) is int and file_id > 0 and isinstance(filename, str)
            and filename and not re.search(r"[/\\\x00-\x1f]", filename)):
        return False
    match = CDN_URL.fullmatch(url)
    if not match or match[1] not in CDN:
        return False
    segments = match[2].split("/")
    if len(segments) != 5 or segments[:4] != ["", "files", str(file_id // 1000), str(file_id % 1000)]:
        return False
    try:
        return unquote(segments[4], errors="strict") == filename
    except UnicodeDecodeError:
        return False


def stop_process(process, grace=10.0, ask=True):
    """Stop one process this module started, by its own handle only. Never raises for a slow process.

    `ask` terminates first (Chromium skips it after a protocol `Browser.close`). A process still alive
    after `grace` seconds is killed through the same handle and waited for briefly. Returns how it
    ended: `exited`, `terminated`, `killed` or `unconfirmed` (the kill was not observed in time).
    """
    if process is None:
        return "exited"
    try:
        if process.poll() is not None:
            return "exited"
        if ask:
            process.terminate()
        process.wait(timeout=grace)
        return "terminated"
    except subprocess.TimeoutExpired:
        pass
    except OSError:
        if process.poll() is not None:
            return "exited"
    try:
        process.kill()
        process.wait(timeout=5)
        return "killed"
    except (subprocess.TimeoutExpired, OSError):
        return "unconfirmed"


def detect():
    found = []
    for name, family, relative in (
        ("Firefox", "firefox", "Mozilla Firefox/firefox.exe"),
        ("Firefox Developer Edition", "firefox", "Firefox Developer Edition/firefox.exe"),
        ("Microsoft Edge", "chromium", "Microsoft/Edge/Application/msedge.exe"),
        ("Google Chrome", "chromium", "Google/Chrome/Application/chrome.exe"),
    ):
        candidates = [Path(os.environ[k]) / relative for k in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA") if os.environ.get(k)]
        if os.name == "nt":
            import winreg
            for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
                try:
                    with winreg.OpenKey(hive, "SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\App Paths\\" + Path(relative).name) as key:
                        candidates.append(Path(winreg.QueryValueEx(key, None)[0]))
                except OSError:
                    pass
        path = next((p for p in candidates if p.is_file()), None)
        if path and family == "firefox" and "developer edition" in str(path).casefold():
            name = "Firefox Developer Edition"
        if path and not any(str(path).casefold() == str(row["path"]).casefold() for row in found):
            found.append({"name": name, "family": family, "path": safe_path(path)})
    return found


def resource(name):
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
    return base / "firefox-runner" / name


# The file name a publisher download is saved under (in our own staging folder, then the job's folder).
# KG-UX-manual-zip: one optional leading `!` (CurseForge's `!BugGrabber-v12.1.3.zip`; a safe Windows file
# name); otherwise the earlier rule unchanged: no second `!`, path separator, leading dot or space, control
# or other character.
# Always used with `fullmatch` (never `match` with `$`, which would accept a trailing newline).
DOWNLOAD_NAME = re.compile(r"!?[a-z0-9][a-z0-9_+.() -]{0,150}\.zip", re.I)
DOWNLOAD_NAME_REFUSED = ("Kitguide cannot download this file automatically because of its file name. "
                         "Download it from the release page and import it.")


def validate(queue, downloads=False):
    require(isinstance(queue, list) and 0 < len(queue) <= (4 if downloads else 60), "Invalid publisher batch.")
    require(len({r.get("key") for r in queue}) == len(queue), "Duplicate publisher jobs.")
    if downloads:
        require(len({r.get("name", "").casefold() for r in queue}) == len(queue), "Duplicate download filenames.")
    for row in queue:
        require(all(isinstance(row.get(k), str) and re.fullmatch(r"[a-z0-9-]+", row[k]) for k in ("key", "slug")), "Invalid publisher identity.")
        require(row.get("project_id") is None or type(row["project_id"]) is int and row["project_id"] > 0, "Invalid publisher project.")
        if row.get("file_id") is not None:
            require(type(row["file_id"]) is int and row["file_id"] > 0, "Invalid publisher file.")
        if downloads:
            require(row.get("project_id") and row.get("file_id"), "Invalid ZIP selection.")
            # KG-UX-manual-zip: a manual-download step of its own (DownloadNameRefused), passed through unchanged
            # by PublisherDownloadRequired.unless_typed, so it keeps its import routes without the checksum tail.
            if not (isinstance(row.get("name"), str) and DOWNLOAD_NAME.fullmatch(row["name"])):
                raise DownloadNameRefused()
            require(row.get("file_page") == f"{ORIGIN}/wow/addons/{row['slug']}/files/{row['file_id']}", "Unexpected download page.")


def file_record(page, job, project_id, file_id, channel="release"):
    text = page["text"]
    details = re.search(r"(?:^|\n)Back to Files\s+([\s\S]{1,3500})", text, re.I)
    details = details[1] if details else ""
    def number(pattern, value):
        match = re.search(pattern, value, re.I)
        return int(match[1]) if match else None
    filename = re.search(r"(?:^|\n)File name\s*([^\r\n]+\.zip)\s*\n", details, re.I)
    flavor = re.search(r"\bFlavors?\s+([\s\S]{1,240}?)\s+File ID\s", details, re.I)
    marker = r"B\s+Beta" if channel == "beta" else r"R\s+Release"
    versions = re.search(r"\bType\s+" + marker + r"\s+Supported game versions\s+((?:\d+(?:\.\d+)+\s*)+)", details, re.I)
    require(number(r"Project ID\s+(\d+)", text) == project_id and number(r"File ID\s+(\d+)", details) == file_id
            and filename and flavor and re.search(r"\bForever\b", flavor[1], re.I) and versions and "1.60.1" in versions[1].split(),
            "The exact file page lacks matching ID, channel or Forever compatibility evidence.")
    return {"key": job["key"], "project_id": project_id, "file_id": file_id, "file_name": filename[1].strip(),
            "url": f"{ORIGIN}/wow/addons/{job['slug']}/files/{file_id}", "flavour": "Forever", "game_version": "1.60.1",
            "release_type": channel, "notes": page.get("notes", "")}


def _endpoint(port_file, process, name, deadline):
    """The DevTools endpoint our own still-running browser wrote after it started, or a clear failure."""
    while True:
        exited = process.poll()
        require(exited is None, f"{name} closed before its isolated publisher session started (exit code {exited}).")
        try:
            lines = port_file.read_text().splitlines() if port_file.is_file() else []
        except OSError:
            lines = []
        if len(lines) >= 2:
            port, endpoint = lines[0].strip(), lines[1].strip()
            require(port.isdigit() and 1024 <= int(port) <= 65535 and re.fullmatch(r"/devtools/browser/[A-Za-z0-9-]+", endpoint),
                    "Invalid browser endpoint.")
            return int(port), endpoint
        require(time.monotonic() < deadline, f"{name} did not start its isolated publisher session.")
        time.sleep(.1)


class Chromium:
    def __init__(self, browser, profile):
        import websocket
        self.events, self.documents, self.serial = [], [], 0
        self.held = []  # Reservations of downloads not confirmed stopped; released once the process is.
        self.session = self.frame = self.socket = self.process = None
        self.name, self.closed, self.shutdown = browser["name"], False, None
        profile = Path(profile)
        profile.mkdir(parents=True, exist_ok=True)
        port_file = profile / "DevToolsActivePort"
        # A port file from before this launch belongs to some other (possibly dead) browser: never attach to it.
        port_file.unlink(missing_ok=True)
        require(not port_file.exists(), "The isolated browser profile is still in use. Retry after it closes.")
        self.process = subprocess.Popen([str(browser["path"]), "--headless=new", "--remote-debugging-port=0",
            "--no-first-run", "--no-default-browser-check", "--user-data-dir=" + str(profile), "about:blank"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            port, endpoint = _endpoint(port_file, self.process, self.name, time.monotonic() + 20)
            self.socket = websocket.create_connection(f"ws://127.0.0.1:{port}{endpoint}", timeout=15, suppress_origin=True)
            target = self.call("Target.createTarget", {"url": "about:blank"})["targetId"]
            self.session = self.call("Target.attachToTarget", {"targetId": target, "flatten": True})["sessionId"]
            self.call("Page.enable", page=True)
            self.frame = self.call("Page.getFrameTree", page=True)["frameTree"]["frame"]["id"]
            # Main-frame document responses carry the challenge header (`cf-mitigated`).
            self.call("Network.enable", page=True)
        except BaseException:
            self.close()  # Partial start: our process is stopped and the socket closed before the error propagates.
            raise

    def alive(self):
        return not self.closed and self.process is not None and self.process.poll() is None

    def call(self, method, params=None, page=False):
        self.serial += 1
        packet = {"id": self.serial, "method": method, "params": params or {}}
        if page:
            packet["sessionId"] = self.session
        try:
            self.socket.send(json.dumps(packet))
            while True:
                result = json.loads(self.socket.recv())
                if result.get("id") == self.serial:
                    break
                event = result.get("method", "")
                if event.startswith("Browser.download"):
                    self.events.append(result)
                elif event == "Network.responseReceived" and result.get("sessionId") == self.session:
                    value = result.get("params") or {}
                    if value.get("type") == "Document" and value.get("frameId") == self.frame:
                        response = value.get("response") or {}
                        self.documents.append({"url": response.get("url"), "status": response.get("status"),
                                               "headers": response.get("headers") or {}})
        except StewardError:
            raise
        except Exception as error:  # The protocol connection itself failed: the session, not one file.
            raise SessionLost(f"{self.name} stopped responding ({type(error).__name__}).") from error
        require("error" not in result, "Browser operation failed: " + str(result.get("error", {}).get("message", "")))
        return result.get("result", {})

    def challenged(self, value=None):
        headers = self.documents[-1]["headers"] if self.documents else None
        return is_challenge(headers, (value or {}).get("text", ""))

    def page(self, url):
        self.documents.clear()
        self.call("Page.navigate", {"url": url}, page=True)
        deadline = time.monotonic() + 18
        value = {}
        while time.monotonic() < deadline:
            time.sleep(.4)
            result = self.call("Runtime.evaluate", {"expression": PAGE, "returnByValue": True}, page=True)
            value = result.get("result", {}).get("value") or {}
            if self.challenged(value):
                self.last_page = value
                raise BrowserVerificationRequired()
            moved = re.match(r"https://www\.curseforge\.com/wow/addons/[a-z0-9-]+", value.get("url", ""))
            original = re.match(r"https://www\.curseforge\.com/wow/addons/[a-z0-9-]+", url)
            if moved and original and moved[0] != original[0]:
                raise StewardError("Publisher address changed to " + moved[0] + ". Edit the publisher URL and retry.")
            if value.get("url") == url and re.search(r"Project ID\s+\d+", value.get("text", ""), re.I):
                return value
        self.last_page = value
        raise StewardError("Publisher needs interaction or did not provide its project identity. Open its page and import the ZIP.")

    def check(self, job):
        source = f"{ORIGIN}/wow/addons/{job['slug']}"
        page = self.page(source + "/files/all?version=1.60.1")
        project_id = int(re.search(r"Project ID\s+(\d+)", page["text"], re.I)[1])
        require(job.get("project_id") in (None, project_id), "Publisher project ID mismatch.")
        cards = [c for group in page["foreverGroups"] for c in group if re.fullmatch(r"/wow/addons/" + job["slug"] + r"/files/\d+", c[0])]
        stable = {int(c[0].rsplit("/", 1)[-1]) for c in cards if c[1] and c[2]}
        require(job.get("file_id") or len(stable) == 1, "The publisher did not identify one latest Forever release.")
        file_id = job.get("file_id") or stable.pop()
        details = self.page(source + f"/files/{file_id}")
        try:
            result = file_record(details, job, project_id, file_id)
        except StewardError:
            require(job.get("file_id"), "The latest file is not a stable Forever release.")
            result = file_record(details, job, project_id, file_id, "beta")
        betas = [int(c[0].rsplit("/", 1)[-1]) for c in cards if c[3]]
        if betas and not job.get("file_id"):
            file_id = max(betas)
            try:
                result["beta"] = file_record(self.page(source + f"/files/{file_id}"), job, project_id, file_id, "beta")
            except SessionLost:
                raise
            except StewardError:
                pass  # The optional beta stays unread; the stable release above is still exact.
        return result

    def download(self, job, directory, progress):
        exact = file_record(self.page(job["file_page"]), job, job["project_id"], job["file_id"], job.get("release_type", "release"))
        require(exact["file_name"] == job["name"], "Publisher filename changed after review.")
        # AW-11 redesign: CurseForge names no size before the browser starts, so the whole policy cap is
        # reserved in the one per-volume ledger before the download page is opened, i.e. before the browser
        # can write a byte (BrowserReservation; not admitted => low_space, nothing downloaded). Progress
        # never frees any of it. A total the browser announces may only lower it; more bytes than the
        # reservation or the announced total (its report or the bytes on disk, whichever is larger) is an
        # overrun that cancels the download at once. On completion the size is verified, then the
        # reservation released; on any other ending the browser is stopped, the partial removed, and only
        # then the reservation released (or, when the browser could not confirm it stopped, at close()).
        before = set(os.listdir(directory))  # Earlier files of this job; never the browser's partial.
        space = BrowserReservation(directory, "publisher ZIP download")
        guid, source, complete, stopped = None, None, False, True
        try:
            self.call("Browser.setDownloadBehavior", {"behavior": "allowAndName", "downloadPath": str(directory), "eventsEnabled": True})
            frame = self.call("Page.getFrameTree", page=True)["frameTree"]["frame"]["id"]
            self.events.clear()
            self.documents.clear()
            self.call("Page.navigate", {"url": f"{ORIGIN}/wow/addons/{job['slug']}/download/{job['file_id']}"}, page=True)
            # AW-11: no fixed 90-second deadline. The download stops when it makes almost no progress for the
            # policy's stall window (also before it starts) or passes the ceiling for its announced size.
            watch = size_policy.ProgressWatch(time.monotonic)
            while True:
                stalled = watch.problem()
                if stalled:
                    raise DownloadStalled(f"The publisher download {stalled}. Open the exact file page and import its ZIP.")
                self.call("Browser.getVersion")  # Drain measured download events without fabricating progress.
                if guid is None and self.challenged():
                    raise BrowserVerificationRequired()
                for event in self.events:
                    value = event["params"]
                    if event["method"] == "Browser.downloadWillBegin":
                        if not (value.get("frameId") == frame and value.get("suggestedFilename") == job["name"]
                                and cdn_download_matches(value.get("url"), job["file_id"], job["name"])):
                            if isinstance(value.get("guid"), str):
                                self.call("Browser.cancelDownload", {"guid": value["guid"]})
                            raise StewardError(CDN_MISMATCH)
                        require(guid is None, "Unexpected second publisher download.")
                        guid, source = value["guid"], value["url"]
                        require(re.fullmatch(r"[a-f0-9-]{36}", guid), "Invalid download identity.")
                    if event["method"] == "Browser.downloadProgress" and value["guid"] == guid:
                        received, total = value.get("receivedBytes", 0), value.get("totalBytes", 0)
                        space.announce(total)
                        # The bytes really on disk count too, so a report that understates them cannot
                        # hide an overrun of the reservation or the announced size.
                        space.observe(max(received if type(received) is int else 0,
                                          browser_bytes(directory, before, guid)))
                        watch.observe(received, total)
                        progress("downloading", job["key"], "Downloading through the publisher", bytes_done=value.get("receivedBytes"), bytes_total=value.get("totalBytes") or None)
                        require(value["state"] != "canceled", "Publisher download was canceled.")
                        if value["state"] == "completed":
                            archive = safe_path(directory / guid)
                            require(archive.is_file(), "Publisher download is incomplete.")
                            space.complete(archive)  # File complete -> size verified -> reservation released.
                            archive.rename(directory / job["name"])
                            complete = True
                            return {"key": job["key"], "project_id": job["project_id"], "file_id": job["file_id"], "source": source, "filename": job["name"], "file_page": job["file_page"]}
                if guid is not None:
                    space.observe(browser_bytes(directory, before, guid))  # Between reports too.
                self.events.clear()
                time.sleep(.3)
        finally:
            if not complete:
                stopped = self.stop_downloads(guid)
                try:
                    partial = set(os.listdir(directory)) - before | ({guid} if guid else set())
                except OSError:
                    partial = {guid} if guid else set()
                for name in partial:
                    try:
                        (directory / name).unlink(missing_ok=True)  # The partial file is never trusted.
                    except OSError:
                        pass  # Still held by the browser; the caller's temporary directory removes it.
            if stopped:
                space.release()
            else:
                self.held.append(space)  # Released by close(), once the browser process is stopped.

    def stop_downloads(self, guid):
        """Stop every download of the page this route opened. True when nothing can write any more.

        Denies further downloads (one the page may still start) and cancels ours and any other the
        browser announced. False when the browser is running but did not confirm it.
        """
        if not self.alive():
            return True  # The process is gone: nothing writes.
        guids = {guid} | {event["params"].get("guid") for event in self.events
                          if event.get("method") == "Browser.downloadWillBegin"}
        try:
            self.call("Browser.setDownloadBehavior", {"behavior": "deny"})
            for each in sorted(item for item in guids if isinstance(item, str)):
                self.call("Browser.cancelDownload", {"guid": each})
            return True
        except StewardError:
            return False  # A lost session is reported by the error already propagating.

    def close(self):
        """End this browser. Idempotent, bounded, and it never raises for a slow or broken browser."""
        if self.closed:
            return self.shutdown
        self.closed = asked = False
        try:
            if self.socket is not None and self.process is not None and self.process.poll() is None:
                try:
                    self.call("Browser.close")
                    asked = True
                except Exception:
                    pass  # Closing the browser may close its protocol before the reply.
        finally:
            self.closed = True
            try:
                if self.socket is not None:
                    self.socket.close()
            except Exception:
                pass
            finally:
                self.shutdown = stop_process(self.process, grace=15, ask=not asked)
                release_held(self.held)
        return self.shutdown


class Firefox:
    """Our geckodriver and the headless Firefox session it drives, in a private profile.

    `close()` deletes the WebDriver session, then stops geckodriver through `stop_process`. Residual: if
    the session delete fails, the headless Firefox geckodriver launched may outlive a killed geckodriver
    until it notices the closed Marionette connection. It is never killed by name or by a guessed PID;
    it runs in geckodriver's own temporary profile, so no personal browser data is involved.
    """

    def __init__(self, browser, directory=None):
        driver = resource("geckodriver.exe")
        require(driver.is_file(), "The packaged Firefox helper is unavailable. Open the publisher page or use Import ZIP.")
        self.process, self.session, self.closed, self.shutdown = None, None, False, None
        self.name, self.lost, self.operations = browser["name"], None, 0
        self.held = []  # Reservations of downloads a helper may still write; released once geckodriver stops.
        with socket.socket() as reserved:
            reserved.bind(("127.0.0.1", 0)); self.port = reserved.getsockname()[1]
        self.process = subprocess.Popen([str(driver), "--host", "127.0.0.1", "--port", str(self.port)], stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            deadline = time.monotonic() + 10
            while True:
                require(self.process.poll() is None, "The Firefox helper closed before it started.")
                try: self.command("GET", "/status"); break
                except OSError:
                    require(time.monotonic() < deadline, "Firefox helper did not start."); time.sleep(.1)
            prefs = {"browser.download.folderList": 2, "browser.download.useDownloadDir": True}
            if directory: prefs["browser.download.dir"] = str(directory)
            self.session = self.command("POST", "/session", {"capabilities": {"alwaysMatch": {"browserName": "firefox", "acceptInsecureCerts": False,
                "moz:firefoxOptions": {"binary": str(browser["path"]), "args": ["-headless"], "prefs": prefs}}}})["sessionId"]
        except BaseException:
            self.close()
            raise

    def alive(self):
        return not self.closed and self.process is not None and self.process.poll() is None

    def command(self, method, path, payload=None, timeout=40):
        request = Request(f"http://127.0.0.1:{self.port}" + path, data=json.dumps(payload).encode() if payload is not None else None,
                          headers={"Content-Type": "application/json"}, method=method)
        with urlopen(request, timeout=timeout) as response:
            value = json.load(response)["value"]
        require(not isinstance(value, dict) or "error" not in value, "Firefox helper operation failed.")
        return value

    def close(self):
        if self.closed:
            return self.shutdown
        self.closed = True
        try:
            if self.session and self.process is not None and self.process.poll() is None:
                self.command("DELETE", f"/session/{self.session}", timeout=15)
        except Exception:
            pass  # geckodriver is still stopped below; see the class note for the residual.
        finally:
            self.shutdown = stop_process(self.process, grace=10)  # Only our protocol server, never a personal browser.
            release_held(self.held)
        return self.shutdown


@contextmanager
def firefox_session(browser, directory=None):
    """One private Firefox session for a single bounded read (the linked patch notes)."""
    driver = Firefox(browser, directory)
    try:
        yield driver.command, driver.session
    finally:
        driver.close()


def release_held(held):
    """Release the reservations a browser kept while it might still write (its process is stopped now)."""
    while held:
        held.pop().release()


def browser_bytes(directory, before, guid):
    """Bytes Chromium has written for this download: its `guid` file and any file it created in
    `directory` since the download began (`before` names what was there already); never follows a link."""
    total = 0
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                if (entry.name == guid or entry.name not in before) and entry.is_file(follow_symlinks=False):
                    total += entry.stat(follow_symlinks=False).st_size
    except OSError:
        return on_disk(directory / guid)
    return total


def on_disk(path):
    """Bytes a browser has written to `path` so far (0 when it has not created it or it is not a file)."""
    try:
        return path.stat().st_size if path.is_file() else 0
    except OSError:
        return 0


def failed_row(key, error):
    """A per-file failure row; a typed blocker (e.g. `low_space`) keeps its issue kind for the caller."""
    kind = getattr(error, "issue_kind", None)
    return {"key": key, "reason": str(error), **({"issue_kind": kind} if kind else {})}


def firefox_receipt(row, job, directory, staging, stopped=None, announced=None):
    """Python's decision on one Firefox helper receipt. The helper only reports evidence.

    A file Python stopped (`stopped`, by key: low space at admission, an overrun, a failed size check
    at the hand-off) is refused with its typed error whatever the helper reports. A staged file whose
    size differs from the total Firefox `announced` is refused as `invalid_archive`. Every refused or
    failed file's staged and partial files are removed. When the staging folder and `directory` are on
    different volumes, the move copies the file, and that copy holds its size in the ledger first.
    """
    key = job["key"]
    leftovers = (staging / job["name"], staging / (job["name"] + ".part")) if directory else ()

    def refused(result):
        for leftover in leftovers:
            try:
                leftover.unlink(missing_ok=True)
            except OSError:
                pass  # Our own scratch folder; the session removes it when the job ends.
        return result
    if directory and stopped and key in stopped:
        return refused(failed_row(key, stopped[key]))
    if not isinstance(row, dict):
        return refused({"key": key, "reason": "Publisher returned no result. Open its page or retry."})
    if row.get("reason"):
        evidence = row.get("evidence") if isinstance(row.get("evidence"), dict) else {}
        challenged = is_challenge(evidence.get("headers"), evidence.get("text", ""))
        return refused({"key": key, "reason": CHALLENGE if challenged else str(row["reason"])})
    if not directory:
        return row
    staged = staging / job["name"]
    try:
        require(row.get("file_id") == job["file_id"] and row.get("filename") == job["name"]
                and cdn_download_matches(row.get("source"), job["file_id"], job["name"]), CDN_MISMATCH)
        require(staged.is_file(), "Publisher download is incomplete.")
        size = staged.stat().st_size
        require_archive_size(size)
        require(not announced or size == announced,
                "The publisher download differs from the size Firefox announced.", issue_kind="invalid_archive")
        destination = Path(directory) / job["name"]
        crossing = storage.volume_for(safe_path(staging)) != storage.volume_for(safe_path(Path(directory)))
        with reserve(directory, size, "publisher ZIP download") if crossing else nullcontext():
            try:
                shutil.move(str(staged), str(destination))
            except BaseException:
                destination.unlink(missing_ok=True)  # A copy cut short is never handed to review.
                raise
    except (StewardError, OSError) as error:
        return refused(failed_row(key, error))
    return {k: row[k] for k in ("key", "project_id", "file_id", "file_page", "filename", "download_page", "source") if k in row}


def firefox_budget(files):
    """The Firefox helper's download timing, from the declared size policy (AW-11).

    Per file: the policy stall window and the overall ceiling for a ZIP of the policy cap (CurseForge
    states no size in advance). One tab downloads the files in turn, so the batch has one ceiling each.
    """
    ceiling_ms = int(size_policy.download_ceiling_seconds() * 1000)
    return {"downloadStallMs": size_policy.STALL_SECONDS * 1000, "downloadTimeoutMs": ceiling_ms,
            "downloadBatchBudgetMs": ceiling_ms * max(files, 1)}


def wait_for_helper(complete, activity, files, *, clock=time.monotonic, poll=1.0):
    """Wait for every receipt while the helper keeps reporting, within the batch ceiling (AW-11)."""
    budget = firefox_budget(files)
    quiet = 2 * size_policy.STALL_SECONDS + 30  # Longer than the helper's own stall rule plus page loads.
    end = clock() + budget["downloadBatchBudgetMs"] / 1000 + 30
    while not complete.wait(poll):
        now = clock()
        if now > end or now - activity["at"] > quiet:
            return False
    return True


def firefox_batch(driver, queue, directory, workspace, progress):
    """One publisher operation on the job's Firefox session: a fresh temporary helper and receipt."""
    token, rows, complete, finished = "/" + secrets.token_hex(24), {}, threading.Event(), threading.Event()
    keys = {r["key"] for r in queue}
    # AW-11: the helper's own per-file rule stops a stalled download; this watchdog only ends a helper
    # that stops reporting at all. Any new phase, more bytes or a receipt counts as activity.
    activity = {"at": time.monotonic(), "last": {}}
    # AW-11 redesign: CurseForge names no size in advance and Firefox writes before it reports, so each
    # file's whole download (BrowserReservation: the policy cap) is reserved in the one per-volume ledger
    # when the helper asks to start it ({phase: "reserve"}), before it opens the download page; the
    # helper starts a download only on a 204. Not admitted is answered 409 with the typed reason and that
    # file is never downloaded. No progress report frees anything: a lower announced total may shrink
    # the reservation, and more bytes than it or than the announced total (the report or the bytes on
    # disk, whichever is larger) is answered 409, so the helper cancels at once; that file's receipt is
    # then refused (`firefox_receipt`) even if it finished anyway. At a file's receipt (posted after the
    # helper's download ended) its size is verified, then its reservation released. A reservation whose
    # file Firefox may still be writing (no receipt, a receipt marked `active` because the helper could
    # not stop it) is handed to the session and released once geckodriver is stopped (Firefox.close).
    staging = workspace / "firefox-downloads"
    names = {r["key"]: r.get("name") for r in queue}  # A read-only batch (no directory) names no file.
    reservations, stopped, ledger = {}, {}, threading.Lock()

    def admit(key):
        with ledger:
            if not directory or key in stopped:
                return stopped.get(key)
            require(key not in reservations and key not in rows, "Duplicate publisher download.")
            try:
                reservations[key] = BrowserReservation(staging, "publisher ZIP download")
            except StewardError as error:  # low_space, storage_unavailable: this file is never downloaded.
                stopped[key] = error
            return stopped.get(key)

    def watch(key, done, total):
        with ledger:
            if not directory or key in stopped:
                return stopped.get(key)
            seen = max(done if type(done) is int and done > 0 else 0,
                       *(on_disk(staging / (names[key] + suffix)) for suffix in (".part", "")))
            held = reservations.get(key)
            if held is None or held.released:
                if seen or (type(total) is int and total > 0):
                    stopped[key] = StewardError("Firefox started a publisher download Kitguide had not reserved space for.")
                return stopped.get(key)
            try:
                held.announce(total)
                held.observe(seen)
            except StewardError as error:  # An overrun: the file stops; its reservation stays held.
                stopped[key] = error
            return stopped.get(key)

    def received(key, row):
        with ledger:
            held = reservations.get(key)
            if held is None or held.released:
                return
            if key not in stopped and not row.get("reason"):
                try:
                    held.complete(staging / names[key])  # File complete -> size verified -> released.
                except StewardError as error:
                    stopped[key] = error
                except OSError:
                    pass  # No staged file: firefox_receipt refuses it as incomplete.
            if row.get("active") is not True:
                held.release()  # The helper ended this download before posting its receipt.

    def active(key, mark):
        # One remembered value per file (bounded by the batch, not by the download's length).
        if activity["last"].get(key) != mark:
            activity["last"][key] = mark
            activity["at"] = time.monotonic()
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_): pass
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            if self.path != token or not 0 < length <= 16000:
                self.send_error(404); return
            try:
                row = json.loads(self.rfile.read(length))
                if row.get("done") is True:
                    finished.set()
                else:
                    require(row.get("key") in keys, "Unexpected result.")
                    if row.get("progress"):
                        done = row.get("bytes_done")
                        active(row["key"], (row.get("phase"), done if type(done) is int else None))
                        if row.get("phase") == "reserve":
                            stop = admit(row["key"])
                        else:
                            progress("downloading", row["key"], "Downloading through Firefox", bytes_done=row.get("bytes_done"), bytes_total=row.get("bytes_total"))
                            stop = watch(row["key"], done, row.get("bytes_total"))
                        if stop is not None:
                            body = json.dumps({"stop": str(stop), "issue_kind": stop.issue_kind}).encode()
                            self.send_response(409)
                            self.send_header("Content-Type", "application/json")
                            self.send_header("Content-Length", str(len(body)))
                            self.end_headers()
                            self.wfile.write(body)
                            return
                    else:
                        require(row["key"] not in rows, "Duplicate publisher receipt.")
                        rows[row["key"]] = row
                        received(row["key"], row)
                        active(row["key"], "receipt")
                        if len(rows) == len(keys): complete.set()
                self.send_response(204); self.end_headers()
            except (ValueError, TypeError, AttributeError, StewardError):
                self.send_error(400)
    if directory:
        for leftover in staging.iterdir():
            if leftover.is_file():
                leftover.unlink()  # Our own staging only; a stale same-named file would be renamed by Firefox.
        # Before the helper starts: room for one whole download (each file is then admitted on its own).
        storage.require_space((staging, size_policy.MAX_ARCHIVE_BYTES, "publisher ZIP download"))
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
    try:
        driver.operations += 1
        addon = workspace / f"publisher-{driver.operations}.xpi"
        with ZipFile(addon, "w") as archive:
            archive.writestr("manifest.json", json.dumps({"manifest_version": 2, "name": "Kitguide publisher helper", "version": "1.0",
                # webRequest on www.curseforge.com reads main-frame response headers for the challenge signal.
                "permissions": ["https://www.curseforge.com/*", "http://127.0.0.1/*", "webRequest"] + (["downloads", "https://*.forgecdn.net/*"] if directory else []),
                "background": {"scripts": ["background.js"]}, "browser_specific_settings": {"gecko": {"id": "addonwell-publisher@local.invalid", "data_collection_permissions": {"required": ["none"]}}}}))
            archive.writestr("job.json", json.dumps({"queue": queue, "receipt": f"http://127.0.0.1:{server.server_port}{token}",
                "downloadDir": str(staging) if directory else None, **firefox_budget(len(queue))}))
            archive.write(resource("catalogue-extension.js"), "background.js")
        try:
            installed = driver.command("POST", f"/session/{driver.session}/moz/addon/install", {"path": str(addon), "temporary": True})
        except (OSError, ValueError, StewardError) as error:
            raise SessionLost(f"{driver.name} could not load the publisher helper ({type(error).__name__}).") from error
        answered = unloaded = False
        try:
            answered = complete.wait(180) if not directory else wait_for_helper(complete, activity, len(queue))
            if answered:
                finished.wait(5)  # The helper closes its tabs, then says it is done.
        finally:
            try:
                driver.command("POST", f"/session/{driver.session}/moz/addon/uninstall",
                               {"id": installed if isinstance(installed, str) else "addonwell-publisher@local.invalid"}, timeout=15)
                unloaded = True
            except (OSError, ValueError, StewardError):
                pass
        # A helper that never answered, or that could not be unloaded, may still be driving the session:
        # the receipts already in are kept, and the session is not reused for the rest of the job.
        if not answered:
            driver.lost = f"{driver.name} did not finish the publisher pages in time."
        elif not unloaded:
            driver.lost = f"{driver.name} could not unload the publisher helper."
    finally:
        server.shutdown(); server.server_close(); thread.join(timeout=2)
        with ledger:
            # Every file the helper ended was released at its receipt. Any other (no receipt, `active`, an
            # interruption) Firefox may still be writing: held until the session stops geckodriver.
            driver.held.extend(held for held in reservations.values() if not held.released)
    announced = {key: held.total for key, held in reservations.items()}
    return {job["key"]: firefox_receipt(rows.get(job["key"]), job, directory, staging, stopped, announced.get(job["key"]))
            for job in queue if job["key"] in rows or job["key"] in stopped}


def _noop(*_, **__):
    return None


class PublisherSession:
    """The one isolated publisher browser of one job. See the module note for the invariant.

    Use it as a context manager, or call `close()` in the job's `finally`. Nothing starts until the
    first `run`; a session that never ran closes without launching anything.
    """

    def __init__(self, home, preferred=None, progress=None):
        self.home, self.preferred, self.progress = Path(home), preferred, progress
        self.browser = self.driver = self.lost = None
        self.closed = False
        self.launches = 0
        self._scratch = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def _reason(self):
        return (f"{self.lost} The rest of this job was not sent to the publisher browser, and it was not "
                "restarted. Open the publisher page or retry.")

    def _lose(self, error):
        self.lost = str(error)
        try:
            self.driver.close()
        except Exception:
            pass

    def _open(self, progress):
        if self.browser is None:
            available = detect()
            if self.preferred:
                available = [r for r in available if r["name"] == self.preferred]
            require(available, "No supported browser was found. Install Firefox, Edge or Chrome, or use Import ZIP.")
            self.browser = available[0]
        progress("checking_publishers", message=f"Using {self.browser['name']} in the background")
        if self.driver is not None:
            return
        scope = safe_path(self.home / "publisher-scratch"); scope.mkdir(parents=True, exist_ok=True)
        self._scratch = tempfile.TemporaryDirectory(prefix="browser-", dir=scope, ignore_cleanup_errors=True)
        workspace = Path(self._scratch.name)
        self.launches += 1
        try:
            if self.browser["family"] == "firefox":
                (workspace / "firefox-downloads").mkdir()
                self.driver = Firefox(self.browser, workspace / "firefox-downloads")
            else:
                self.driver = Chromium(self.browser, workspace / "profile")
        except Exception as error:
            # Partial start already stopped its own process. This job never launches another browser.
            self.lost = str(error) if isinstance(error, StewardError) else (
                f"{self.browser['name']} could not start its isolated publisher session ({type(error).__name__}).")
            raise StewardError(self.lost) from error
        self.workspace = workspace

    def run(self, queue, directory=None, progress=None):
        validate(queue, bool(directory))
        require(not self.closed, "This publisher browser session already ended with its job. Start the action again.")
        progress = progress or self.progress or _noop
        if self.lost is None:
            self._open(progress)
        rows = {}
        if self.lost is None and self.browser["family"] == "firefox":
            try:
                rows = firefox_batch(self.driver, queue, directory, self.workspace, progress)
                if isinstance(self.driver.lost, str):
                    self._lose(self.driver.lost)
            except SessionLost as error:
                self._lose(error)
        elif self.lost is None:
            for job in queue:
                if self.lost is not None:
                    break
                try:
                    rows[job["key"]] = self.driver.download(job, directory, progress) if directory else self.driver.check(job)
                except SessionLost as error:
                    self._lose(error)
                except (StewardError, OSError, ValueError, KeyError) as error:
                    rows[job["key"]] = failed_row(job["key"], error)
                if self.lost is None and not self.driver.alive():
                    self._lose(StewardError(f"{self.browser['name']} closed during this job."))
        missing = self._reason() if self.lost is not None else "Publisher returned no result. Open its page or retry."
        browser = {"browser": self.browser["name"]} if self.browser else {}
        return {job["key"]: rows.get(job["key"], {"key": job["key"], "reason": missing}) | browser for job in queue}

    def close(self):
        """End the job's browser exactly once. Bounded; never raises for a slow browser."""
        if self.closed:
            return
        self.closed = True
        try:
            if self.driver is not None:
                self.driver.close()
        finally:
            if self._scratch is not None:
                self._scratch.cleanup()


def run(queue, home, directory=None, progress=None, preferred=None, session=None):
    """One publisher operation. Inside a job, pass the job's `session`; without one, this call is its own
    one-operation job: a session opened for it and closed before returning (the harness CLIs)."""
    if session is not None:
        return session.run(queue, directory, progress)
    with PublisherSession(home, preferred, progress) as own:
        return own.run(queue, directory, progress)
