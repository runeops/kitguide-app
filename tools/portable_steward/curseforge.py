"""Exact CurseForge releases through a detected ordinary browser."""
from pathlib import Path
import re
import tempfile
from addon_files import read_json, StewardError
from addon_workflow import PublisherDownloadRequired
from portable_steward.library import require
from portable_steward.publisher_browser import PublisherSession, run
from portable_steward.publishers import IDENTITY, known_addresses

# Fail closed: a shared build (any build given to someone other than the owner) keeps CurseForge browser
# automation off and uses the manual ZIP and Downloads pickup routes. Only a committed owner build sets False.
SHARED_BUILD = True
OFF = "CurseForge browser automation is off in this build."
MOVED = re.compile(r"Publisher address changed to https://www\.curseforge\.com/wow/addons/([a-z0-9-]+)\b")


class BrowserPublisher:
    """The CurseForge route of one job (one Workflow). Its prime, file-ID lookups and downloads share
    the job's one isolated browser session; `close()` (from `Workflow.close`) ends it."""

    def __init__(self, home, progress=None):
        self.home = Path(home)
        self.progress = progress or (lambda *a, **k: None)
        self.rows = {}
        self.recorded = set()
        options = self.home / "browser-preference.json"
        # A shared build never starts a browser, so it reads no browser preference (not even a corrupt one).
        self.preferred = None if SHARED_BUILD else (read_json(options).get("browser") if options.exists() else None)
        self.session = PublisherSession(self.home, self.preferred)

    def close(self):
        self.session.close()

    def run(self, queue, directory=None, progress=None):
        require(not SHARED_BUILD, OFF)
        return run(queue, self.home, directory, progress or self.progress, self.preferred, session=self.session)

    def prime(self, packages):
        if SHARED_BUILD:
            return
        sources = {row.get("update_source") or row["source"] for row in packages.values()}
        # AW-13: slugs whose package records an authoritative project ID. Only those may be looked up at
        # the address CurseForge moved them to; the resolver then compares the ID found there.
        self.recorded = {address.rsplit("/", 1)[-1] for row in packages.values()
                         for address in known_addresses(row.get(IDENTITY)) if address.startswith("https://www.curseforge.com/")}
        # Jobs only observe the project ID at each address (`project_id: None`); deciding is the resolver's.
        queue = [{"key": source.rsplit("/", 1)[-1], "slug": source.rsplit("/", 1)[-1], "project_id": None}
                 for source in sorted(sources) if source.startswith("https://www.curseforge.com/wow/addons/")]
        if queue:
            try: self.rows.update(self.run(queue))
            except (StewardError, OSError, ValueError) as error:
                self.rows.update({row["key"]: {"reason": str(error)} for row in queue})

    def lookup(self, slug, file_id=None):
        require(not SHARED_BUILD, OFF)
        if slug not in self.rows or file_id:
            job = {"key": slug, "slug": slug, "project_id": None}
            if file_id: job["file_id"] = file_id
            return self.run([job])[slug]
        return self.rows[slug]

    def resolve(self, intent, beta=False):
        require(not SHARED_BUILD, OFF)
        slug = intent["source"].rsplit("/", 1)[-1]
        row = self.lookup(slug, intent.get("file_id"))
        moved = MOVED.match(row.get("reason") or "")
        if moved and slug in self.recorded and not intent.get("file_id"):
            # AW-13: a redirect alone transfers nothing. For a package with a recorded project ID, read the
            # project ID at the new address; rows then name that address and `resolve_identity` decides.
            row = self.lookup(moved[1])
        require(not row.get("reason"), row.get("reason", "Publisher needs interaction."))
        rows = [row] + ([row["beta"]] if beta and row.get("beta") and not intent.get("file_id") else [])
        result = []
        for record in rows:
            name = record["file_name"]
            match = re.search(r"([vVrR]?\d[\dA-Za-z._+-]*)$", name.removesuffix(".zip"))
            result.append({"id": record["file_id"], "project_id": record["project_id"],
                "version": match[1] if match else name.removesuffix(".zip"), "name": name,
                "url": record["url"], "changelog_url": record["url"], "notes": record.get("notes", ""),
                "beta": record["release_type"] == "beta", "provider": "curseforge",
                "flavour": record["flavour"], "game_version": record["game_version"], "browser": record.get("browser")})
        return result

    def download(self, intent, asset, destination, progress):
        if SHARED_BUILD:
            raise PublisherDownloadRequired("Publisher browser support is unavailable. Open the release page for the selected file.")
        slug = intent["source"].rsplit("/", 1)[-1]
        require(isinstance(asset, dict) and type(asset.get("id")) is int, "Choose a verified publisher release.")
        expected = intent["source"] + f"/files/{asset['id']}"
        require(asset.get("url") == expected and intent.get("file_id") in (None, asset["id"]), "Selected file differs from publisher link.")
        with tempfile.TemporaryDirectory(prefix="download-", dir=destination.parent) as temporary:
            directory = Path(temporary)
            job = {"key": slug, "slug": slug, "project_id": asset["project_id"], "file_id": asset["id"],
                   "name": asset["name"], "file_page": expected, "release_type": "beta" if asset.get("beta") else "release"}
            try:
                row = self.run([job], directory, progress)[slug]
                require(not row.get("reason"), row.get("reason", "Publisher download did not complete."),
                        issue_kind=row.get("issue_kind"))
                archive = directory / asset["name"]
                require(archive.is_file(), "The publisher ZIP was not saved. Import it manually or retry.")
            except (StewardError, OSError) as error:
                # AW-11: low_space (no room to reserve the whole browser download), storage_unavailable and
                # invalid_archive (a size the browser did not announce) keep their kind; only a failure the
                # publisher page can fix offers the manual route.
                replacement = PublisherDownloadRequired.unless_typed(error)
                if replacement is error:
                    raise
                raise replacement from error
            archive.replace(destination)
