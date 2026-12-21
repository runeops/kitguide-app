"""AW-13: stable provider IDs and verified moved-address repair, across the whole package lifecycle.

One shared fixture (a GitHub repository and a CurseForge project) is driven through every producer,
store, consumer and recovery path: library writers and loaders, publisher checks, the shared
workflow's prepare/apply, discovery/adoption, the desktop update job, collection export/import/preview,
the project receipt store, the instawow manager binding, the harness checks, and recovery/undo.

All publisher HTTP is mocked at the transport (`publishers.fetch`, the CurseForge browser helper
`curseforge.run`, `check_updates.get_json`). A "world" decides what each requested address answers:

* renamed slug: the old address now serves the SAME authoritative project ID at a new address;
* reused slug: the old address now serves a DIFFERENT project ID;
* redirect: an older record without an ID meets a redirect to another address;
* display-name/folder collision: another project ships the same name and folders.
"""
from contextlib import closing
from copy import deepcopy
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from addon_files import StewardError, digest, read_json, write_json
from addon_workflow import Workflow, identity
from portable_steward import publishers
from portable_steward.curseforge import BrowserPublisher
from portable_steward.library import Game, Library, ordinary_tree
from portable_steward.publishers import IDENTITY, check_updates, resolve_identity

GH_OLD, GH_NEW, GH_NEWER = ("https://github.com/example/Spoken", "https://github.com/renamed/Spoken",
                            "https://github.com/moved-again/Spoken")
GH_ID, GH_OTHER_ID = 4242, 9999
CF_ORIGIN = "https://www.curseforge.com/wow/addons/"
CF_OLD, CF_NEW = CF_ORIGIN + "spoken", CF_ORIGIN + "spoken-renamed"
CF_ID, CF_OTHER_ID = 777, 888


def repo(url):
    return url.removeprefix("https://github.com/")


class GitHubWorld:
    """api.github.com as seen through `publishers.fetch`, including GitHub's rename redirects."""

    def __init__(self):
        self.names, self.projects, self.requests = {}, {}, []

    def project(self, project_id, url, releases=()):
        self.projects[project_id] = {"url": url, "releases": list(releases)}
        self.names[repo(url).casefold()] = project_id

    def rename(self, project_id, url):
        """GitHub keeps redirecting every earlier name to the renamed repository."""
        self.projects[project_id]["url"] = url
        self.names[repo(url).casefold()] = project_id

    def fetch(self, url, hosts, **headers):
        parts = urlsplit(url)
        assert parts.scheme == "https" and parts.netloc in hosts and parts.netloc == "api.github.com", url
        self.requests.append(url)
        path = parts.path.split("/")
        project_id = self.names.get(f"{path[2]}/{path[3]}".casefold())
        if project_id is None:
            raise StewardError("GitHub returned HTTP 404. Check that the repository and release are public.")
        project = self.projects[project_id]
        if len(path) == 4:
            body = {"id": project_id, "full_name": repo(project["url"]), "html_url": project["url"]}
        else:
            page = int(parse_qs(parts.query).get("page", ["1"])[0])
            body = [self.release(project["url"], *row) for row in project["releases"]] if page == 1 else []
        return io.BytesIO(json.dumps(body).encode())

    @staticmethod
    def release(url, tag, archive, asset_id):
        return {"tag_name": tag, "draft": False, "prerelease": False, "html_url": f"{url}/releases/tag/{tag}",
                "body": "", "published_at": "2026-11-01T00:00:00Z",
                "assets": [{"id": asset_id, "name": archive.name, "size": archive.stat().st_size, "state": "uploaded",
                            "digest": "sha256:" + digest(archive),
                            "browser_download_url": f"{url}/releases/download/{tag}/{archive.name}"}]}


class CurseForgeWorld:
    """The CurseForge browser helper (`publisher_browser.run`) as `curseforge.BrowserPublisher` sees it."""

    def __init__(self):
        self.slugs, self.moved, self.archives, self.jobs = {}, {}, {}, []

    def project(self, slug, project_id, file_id, archive):
        self.slugs[slug] = (project_id, file_id, archive)
        self.archives[file_id] = archive

    def run(self, queue, home, directory=None, progress=None, preferred=None, session=None):
        rows = {}
        for job in queue:
            self.jobs.append(dict(job))
            slug = job["slug"]
            if slug in self.moved:
                # The real helper refuses to read a page that moved to another slug.
                rows[job["key"]] = {"key": job["key"], "reason": f"Publisher address changed to {CF_ORIGIN}{self.moved[slug]}. "
                                                                  "Edit the publisher URL and retry."}
                continue
            project_id, file_id, archive = self.slugs[slug]
            if directory:
                assert job["project_id"] == project_id and job["file_id"] in self.archives
                (Path(directory) / job["name"]).write_bytes(self.archives[job["file_id"]].read_bytes())
                rows[job["key"]] = {"key": job["key"], "project_id": project_id, "file_id": job["file_id"]}
                continue
            file_id = job.get("file_id") or file_id
            rows[job["key"]] = {"key": job["key"], "project_id": project_id, "file_id": file_id,
                                "file_name": self.archives[file_id].name, "url": f"{CF_ORIGIN}{slug}/files/{file_id}",
                                "flavour": "Forever", "game_version": "1.60.1", "release_type": "release", "notes": ""}
        return rows


class LifecycleFixture(unittest.TestCase):
    def setUp(self):
        owner = patch("portable_steward.curseforge.SHARED_BUILD", False)  # The owner build: CurseForge browser route on.
        owner.start()
        self.addCleanup(owner.stop)
        scratch = tempfile.TemporaryDirectory(dir=ROOT / "tests")
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.game = Game(self.root / "game/_forever_", "1.60.1.70938")
        self.game.addons.mkdir(parents=True)
        self.library = Library(self.root / "private", self.game)
        for name, value in (("find", self.game), ("require_closed", None)):
            mocked = patch.object(Game, name, return_value=value)
            mocked.start()
            self.addCleanup(mocked.stop)
        self.github, self.curseforge = GitHubWorld(), CurseForgeWorld()
        for target, effect in (("portable_steward.publishers.fetch", self.github.fetch),
                               ("portable_steward.curseforge.run", self.curseforge.run),
                               ("portable_steward.publishers.download", self.download)):
            mocked = patch(target, side_effect=effect)
            mocked.start()
            self.addCleanup(mocked.stop)
        self.browser = BrowserPublisher(self.root / "browser-home")
        self.flow = Workflow(self.library, curseforge=self.browser)
        self.archives = {}

    # Fixture data -------------------------------------------------------------------------------
    def zip(self, version, folders=("Spoken", "SpokenOptions"), name="Spoken"):
        path = self.root / f"{name}-{version}.zip"
        with ZipFile(path, "w") as bundle:
            for folder in folders:
                bundle.writestr(f"{folder}/{folder}.toc", f"## Interface: 16001\n## Version: {version}\n")
                bundle.writestr(f"{folder}/code.lua", f"-- {folder} {version}")
        return path

    def download(self, asset, destination, progress=None):
        destination.write_bytes(self.archives[asset["id"]].read_bytes())
        return destination

    def gh_asset(self, url, tag, archive, asset_id, project_id=GH_ID):
        self.archives[asset_id] = archive
        row = {"id": asset_id, "version": tag, "name": archive.name, "beta": False, "size": archive.stat().st_size,
               "url": f"{url}/releases/download/{tag}/{archive.name}", "sha256": digest(archive),
               "changelog_url": f"{url}/releases/tag/{tag}", "notes": ""}
        return row | ({"project_id": project_id} if project_id else {})

    def cf_asset(self, url, file_id, archive, project_id=CF_ID):
        self.archives[file_id] = archive
        return {"id": file_id, "project_id": project_id, "version": archive.stem.rsplit("-", 1)[-1], "name": archive.name,
                "url": f"{url}/files/{file_id}", "changelog_url": f"{url}/files/{file_id}", "notes": "", "beta": False,
                "provider": "curseforge", "flavour": "Forever", "game_version": "1.60.1"}

    def install(self, source, asset, archive, key=None):
        preview = self.library.inspect(archive, name="Spoken", source=source, version=asset["version"] if asset else "1.0",
                                       asset=asset)
        token = self.library.change(preview, key)
        packages = self.library.read()["packages"]
        return key or token, packages[key or token]

    def install_github(self, with_id=True):
        archive = self.zip("1.0")
        self.github.project(GH_ID, GH_OLD, [("v1.0", archive, 10)])
        return self.install(GH_OLD, self.gh_asset(GH_OLD, "v1.0", archive, 10, GH_ID if with_id else None), archive)

    def install_curseforge(self, with_id=True):
        archive = self.zip("1.0")
        self.curseforge.project("spoken", CF_ID, 100, archive)
        asset = self.cf_asset(CF_OLD, 100, archive)
        if not with_id:
            asset.pop("project_id")
        return self.install(CF_OLD, asset, archive)

    def legacy(self, key, **changes):
        """Rewrite a record as an older build left it: no provider identity, no aliases."""
        state = self.library.read()
        state["packages"][key].pop(IDENTITY, None)
        state["packages"][key].update(changes)
        write_json(self.library.file, state)
        return state["packages"][key]

    def release_github(self, version, asset_id, url=None):
        archive = self.zip(version)
        project = self.github.projects[GH_ID]
        project["releases"].insert(0, (f"v{version}", archive, asset_id))
        self.archives[asset_id] = archive
        return archive

    def release_curseforge(self, slug, project_id, version, file_id):
        archive = self.zip(version)
        self.curseforge.project(slug, project_id, file_id, archive)
        return archive

    def check(self):
        packages = self.library.read()["packages"]
        self.browser.prime(packages)
        return check_updates(packages, resolver=self.flow.resolve)

    def snapshot(self):
        return self.library.file.read_bytes(), ordinary_tree(self.game.addons)

    def assert_unchanged(self, before):
        self.assertEqual(self.snapshot(), before, "the library record and addon files must be unchanged byte for byte")

    def update(self, key, result):
        """Prepare and apply the exact candidate a check found, from the address the record tracks."""
        package = self.library.read()["packages"][key]
        plan = self.flow.prepare(package.get("update_source") or package["source"], asset=result["candidate"],
                                 name=package["name"], package_id=key)
        self.flow.apply(plan["id"])
        return plan, self.library.read()["packages"][key]


class ResolverMatrixTests(unittest.TestCase):
    """The one decision function over every evidence state (matrix columns A-H)."""

    RECORDED = {"provider": "github", "project_id": GH_ID, "url": GH_OLD, "aliases": []}

    def observed(self, url, project_id):
        return {"provider": "github", "url": url, "project_id": project_id, "conflict": False}

    def test_every_evidence_state(self):
        cases = [
            # (label, recorded, address, observed, chosen, state, code)
            ("A same", self.RECORDED, GH_OLD, self.observed(GH_OLD, GH_ID), False, "same", "same"),
            ("A manual ZIP, no publisher consulted", self.RECORDED, GH_OLD, None, False, "same", "same"),
            ("B legacy without ID", None, GH_OLD, self.observed(GH_OLD, None), False, "same", "unverified"),
            ("B legacy gains ID at the same address", None, GH_OLD, self.observed(GH_OLD, GH_ID), False, "same", "gained"),
            ("C renamed, same ID", self.RECORDED, GH_OLD, self.observed(GH_NEW, GH_ID), False, "repaired", "repaired"),
            ("D reused slug", self.RECORDED, GH_OLD, self.observed(GH_OLD, GH_OTHER_ID), False, "needs_choice", "different_project"),
            ("E redirect, legacy", None, GH_OLD, self.observed(GH_NEW, GH_OTHER_ID), False, "needs_choice", "redirect"),
            ("E redirect, other ID", self.RECORDED, GH_OLD, self.observed(GH_NEW, GH_OTHER_ID), False, "needs_choice", "different_project"),
            ("E asset at another address, no ID", None, GH_OLD, self.observed(GH_NEW, None), False, "needs_choice", "other_address"),
            ("H missing ID", self.RECORDED, GH_OLD, self.observed(GH_OLD, None), False, "needs_choice", "missing_id"),
            ("H malformed observed ID", self.RECORDED, GH_OLD, self.observed(GH_OLD, "4242"), False, "needs_choice", "malformed"),
            ("H boolean ID", None, GH_OLD, self.observed(GH_OLD, True), False, "needs_choice", "malformed"),
            ("H malformed record", self.RECORDED | {"project_id": "4242"}, GH_OLD, self.observed(GH_OLD, GH_ID), False,
             "needs_choice", "malformed"),
            ("H conflicting rows", self.RECORDED, GH_OLD, self.observed(GH_OLD, GH_ID) | {"conflict": True}, False,
             "needs_choice", "conflict"),
            ("H unverified address", self.RECORDED, GH_NEW, self.observed(GH_NEW, GH_ID), False, "needs_choice", "unknown_address"),
            ("explicit switch, other project", self.RECORDED, GH_NEW, self.observed(GH_NEW, GH_OTHER_ID), True, "switched", "switched"),
            ("explicit switch, same project", self.RECORDED, GH_NEW, self.observed(GH_NEW, GH_ID), True, "repaired", "repaired"),
            ("explicit switch never follows a redirect", self.RECORDED, GH_NEW, self.observed(GH_NEWER, GH_OTHER_ID), True,
             "needs_choice", "different_project"),
        ]
        for label, recorded, address, observed, chosen, state, code in cases:
            with self.subTest(label):
                before = deepcopy(recorded)
                decision = resolve_identity(recorded, address, observed, chosen=chosen)
                self.assertEqual((decision["state"], decision["code"]), (state, code))
                self.assertEqual(recorded, before, "the resolver never mutates the recorded identity")
                if state == "needs_choice":
                    self.assertTrue(decision["reason"])

    def test_repair_keeps_every_verified_alias_and_gained_identity_has_none(self):
        first = resolve_identity(self.RECORDED, GH_OLD, self.observed(GH_NEW, GH_ID))["identity"]
        self.assertEqual(first, {"provider": "github", "project_id": GH_ID, "url": GH_NEW, "aliases": [GH_OLD]})
        second = resolve_identity(first, GH_NEW, self.observed(GH_NEWER, GH_ID))["identity"]
        self.assertEqual(second["aliases"], [GH_OLD, GH_NEW])
        # An old alias still resolves to the current project, and a move back drops it from the aliases.
        self.assertEqual(resolve_identity(second, GH_OLD, self.observed(GH_NEWER, GH_ID))["state"], "same")
        back = resolve_identity(second, GH_NEWER, self.observed(GH_OLD, GH_ID))["identity"]
        self.assertEqual((back["url"], back["aliases"]), (GH_OLD, [GH_NEW, GH_NEWER]))
        gained = resolve_identity(None, CF_OLD, {"provider": "curseforge", "url": CF_OLD, "project_id": CF_ID})
        self.assertEqual(gained["identity"], {"provider": "curseforge", "project_id": CF_ID, "url": CF_OLD, "aliases": []})

    def test_evidence_comes_from_publisher_links_never_names(self):
        rows = [{"id": 1, "name": "Spoken-1.zip", "url": f"{GH_NEW}/releases/download/v1/Spoken-1.zip", "project_id": GH_ID}]
        self.assertEqual(publishers.evidence(rows), {"provider": "github", "url": GH_NEW, "project_id": GH_ID, "conflict": False})
        # A title or folder that matches proves nothing: rows without links or IDs carry no identity.
        self.assertEqual(publishers.evidence([{"name": "Spoken.zip", "title": "Spoken"}])["project_id"], None)
        mixed = rows + [{"url": f"{GH_OLD}/releases/download/v1/Spoken-1.zip", "project_id": GH_OTHER_ID}]
        self.assertTrue(publishers.evidence(mixed)["conflict"])


class LibraryStoreTests(LifecycleFixture):
    def test_writer_persists_identity_and_loader_round_trips_it(self):
        for install, expected in ((self.install_github, ("github", GH_ID, GH_OLD)),
                                  (self.install_curseforge, ("curseforge", CF_ID, CF_OLD))):
            with self.subTest(expected[0]):
                key, row = install()
                self.assertEqual(row[IDENTITY], {"provider": expected[0], "project_id": expected[1], "url": expected[2], "aliases": []})
                reloaded = Library(self.library.home, self.game).read()["packages"][key]
                self.assertEqual(reloaded, row)
                self.library.change(package_id=[key])

    def test_legacy_record_loads_unchanged_and_gains_no_identity_without_publisher_evidence(self):
        key, _ = self.install_github()
        legacy = self.legacy(key)
        raw = self.library.file.read_bytes()
        self.assertEqual(Library(self.library.home, self.game).read()["packages"][key], legacy)
        self.assertEqual(self.library.file.read_bytes(), raw)
        # A manual ZIP refresh at the exact recorded address keeps working and invents no ID.
        archive = self.zip("1.1")
        self.library.change(self.library.inspect(archive, name="Spoken", source=GH_OLD, version="1.1"), key)
        self.assertNotIn(IDENTITY, self.library.read()["packages"][key])

    def test_writer_refuses_a_different_project_or_unverified_move_even_without_prepare(self):
        key, _ = self.install_github()
        before = self.snapshot()
        archive = self.zip("2.0")
        for asset, source in ((self.gh_asset(GH_OLD, "v2.0", archive, 20, GH_OTHER_ID), GH_OLD),
                              (self.gh_asset(GH_NEW, "v2.0", archive, 21, GH_OTHER_ID), GH_NEW),
                              (self.gh_asset(GH_NEW, "v2.0", archive, 22, None), GH_NEW),
                              (self.gh_asset(GH_OLD, "v2.0", archive, 23, None), GH_OLD)):
            with self.subTest(asset=asset["url"], project=asset.get("project_id")):
                preview = self.library.inspect(archive, name="Spoken", source=source, version="2.0", asset=asset)
                with self.assertRaises(StewardError) as raised:
                    self.library.change(preview, key)
                self.assertEqual(raised.exception.issue_kind, "ambiguous_identity")
                self.assert_unchanged(before)


class GitHubLifecycleTests(LifecycleFixture):
    def test_renamed_repository_is_repaired_with_aliases_and_ownership_unchanged(self):
        key, before = self.install_github()
        self.github.rename(GH_ID, GH_NEW)
        self.release_github("2.0", 20)
        requests = len(self.github.requests)
        result = self.check()[key]
        self.assertEqual((result["state"], result["identity"], result["address"]), ("Available", "repaired", GH_NEW))
        self.assertIn(f"https://api.github.com/repos/{repo(GH_OLD)}", self.github.requests[requests:])
        self.assertEqual(self.library.read()["packages"][key], before, "a check never writes the library")
        plan, after = self.update(key, result)
        self.assertEqual(plan["preview"]["source"], GH_NEW)
        self.assertEqual(after["source"], GH_NEW)
        self.assertEqual(after[IDENTITY], {"provider": "github", "project_id": GH_ID, "url": GH_NEW, "aliases": [GH_OLD]})
        self.assertEqual(set(after["folders"]), set(before["folders"]))
        self.assertEqual(list(self.library.read()["packages"]), [key])
        # A second rename keeps both earlier addresses as verified aliases.
        self.github.rename(GH_ID, GH_NEWER)
        self.release_github("3.0", 30)
        _, again = self.update(key, self.check()[key])
        self.assertEqual(again[IDENTITY]["aliases"], [GH_OLD, GH_NEW])
        self.assertEqual(again["source"], GH_NEWER)
        # The oldest address still names this package and, by the same ID, prepares it in place.
        plan = self.flow.prepare(GH_OLD, asset=self.flow.resolve(GH_OLD)["releases"][0], package_id=key)
        self.assertEqual((plan["action"], plan["preview"]["source"]), ("update", GH_NEWER))

    def test_reused_repository_name_needs_an_explicit_choice(self):
        key, _ = self.install_github()
        before = self.snapshot()
        self.github.rename(GH_ID, GH_NEW)
        stranger = self.zip("9.0")
        self.github.project(GH_OTHER_ID, GH_OLD, [("v9.0", stranger, 90)])  # Someone recreated the old name.
        self.archives[90] = stranger
        result = self.check()[key]
        self.assertEqual((result["state"], result["issue_kind"], result["identity"]),
                         ("Choose manually", "ambiguous_identity", "different_project"))
        self.assertIsNone(result["candidate"])
        asset = self.flow.resolve(GH_OLD)["releases"][0]
        with self.assertRaisesRegex(StewardError, "different publisher project"):
            self.flow.prepare(GH_OLD, asset=asset, package_id=key)
        with self.assertRaisesRegex(StewardError, "different publisher project"):
            self.flow.prepare(GH_OLD, asset=asset)  # Not silently a new owner of the address either.
        self.assert_unchanged(before)
        self.assertEqual(self.library.read()["packages"][key][IDENTITY]["project_id"], GH_ID)

    def test_explicit_publisher_switch_is_the_only_way_to_another_project(self):
        key, _ = self.install_github()
        other = self.zip("5.0")
        self.github.project(GH_OTHER_ID, "https://github.com/fork/Spoken", [("v5.0", other, 50)])
        self.archives[50] = other
        with self.assertRaisesRegex(StewardError, "Save the new publisher"):
            self.flow.prepare("https://github.com/fork/Spoken",
                              asset=self.flow.resolve("https://github.com/fork/Spoken")["releases"][0], package_id=key)
        self.flow.switch_source(key, "https://github.com/fork/Spoken")
        result = self.check()[key]
        self.assertEqual((result["state"], result["identity"]), ("Available", "switched"))
        _, after = self.update(key, result)
        self.assertEqual(after[IDENTITY], {"provider": "github", "project_id": GH_OTHER_ID,
                                           "url": "https://github.com/fork/Spoken", "aliases": []})

    def test_legacy_record_keeps_working_at_its_exact_address_and_never_follows_a_redirect(self):
        key, _ = self.install_github()
        self.legacy(key)
        self.release_github("2.0", 20)
        requests = len(self.github.requests)
        result = self.check()[key]
        self.assertEqual((result["state"], result["identity"]), ("Available", "unverified"))
        # As before AW-13: only the release list is read for an older record at an unmoved address.
        self.assertEqual([url for url in self.github.requests[requests:] if "/releases" not in url], [])
        # A rename redirect is not evidence that the moved project is this addon.
        self.github.rename(GH_ID, GH_NEW)
        before = self.snapshot()
        result = self.check()[key]
        self.assertEqual((result["state"], result["issue_kind"], result["identity"]),
                         ("Choose manually", "ambiguous_identity", "redirect"))
        with self.assertRaisesRegex(StewardError, "No recorded project ID"):
            self.flow.prepare(GH_OLD, asset=self.flow.resolve(GH_OLD)["releases"][0], package_id=key)
        self.assert_unchanged(before)

    def test_legacy_record_gains_an_identity_only_from_publisher_evidence_for_the_same_address(self):
        key, _ = self.install_github()
        self.legacy(key)
        self.release_github("2.0", 20)
        rows = self.flow.resolve(GH_OLD)["releases"]  # A pasted link reads the repository's ID.
        self.assertEqual(rows[0]["project_id"], GH_ID)
        plan = self.flow.prepare(GH_OLD, asset=rows[0], package_id=key)
        self.assertEqual(plan["preview"][IDENTITY]["project_id"], GH_ID)
        self.flow.apply(plan["id"])
        self.assertEqual(self.library.read()["packages"][key][IDENTITY],
                         {"provider": "github", "project_id": GH_ID, "url": GH_OLD, "aliases": []})

    def test_changed_release_id_is_a_new_release_only_within_the_same_project(self):
        key, before = self.install_github()
        self.release_github("2.0", 20)
        result = self.check()[key]
        self.assertEqual((result["state"], result["candidate"]["id"], result["candidate"]["project_id"]), ("Available", 20, GH_ID))
        _, after = self.update(key, result)
        self.assertEqual((after["asset"]["id"], after[IDENTITY]), (20, before[IDENTITY]))
        # A changed asset ID under another project ID is refused.
        state = self.snapshot()
        stranger = self.zip("3.0")
        with self.assertRaises(StewardError):
            self.flow.prepare(GH_OLD, asset=self.gh_asset(GH_OLD, "v3.0", stranger, 30, GH_OTHER_ID), package_id=key)
        self.assert_unchanged(state)

    def test_missing_malformed_or_conflicting_ids_fail_closed(self):
        key, _ = self.install_github()
        self.release_github("2.0", 20)
        packages = self.library.read()["packages"]
        unidentified = [{k: v for k, v in self.gh_asset(GH_OLD, "v2.0", self.archives[20], 20).items() if k != "project_id"}]
        with patch("portable_steward.publishers.releases", return_value=unidentified):
            self.assertEqual(check_updates(packages)[key]["identity"], "missing_id")
        conflicting = [self.gh_asset(GH_OLD, "v2.0", self.archives[20], 20),
                       self.gh_asset(GH_OLD, "v1.5", self.archives[20], 15, GH_OTHER_ID)]
        with patch("portable_steward.publishers.releases", return_value=conflicting):
            self.assertEqual(check_updates(packages)[key]["identity"], "conflict")
        broken = deepcopy(packages)
        broken[key][IDENTITY]["project_id"] = str(GH_ID)
        result = check_updates(broken)[key]
        self.assertEqual((result["state"], result["identity"]), ("Choose manually", "malformed"))


class CurseForgeLifecycleTests(LifecycleFixture):
    def test_renamed_slug_is_repaired_only_by_the_same_project_id(self):
        key, before = self.install_curseforge()
        self.release_curseforge("spoken-renamed", CF_ID, "2.0", 200)
        self.curseforge.moved["spoken"] = "spoken-renamed"
        result = self.check()[key]
        self.assertEqual((result["state"], result["identity"], result["address"]), ("Available", "repaired", CF_NEW))
        self.assertTrue(all(job["project_id"] is None for job in self.curseforge.jobs),
                        "checks only observe the project ID; the resolver decides")
        plan, after = self.update(key, result)
        self.assertEqual((plan["preview"]["source"], after["source"]), (CF_NEW, CF_NEW))
        self.assertEqual(after[IDENTITY], {"provider": "curseforge", "project_id": CF_ID, "url": CF_NEW, "aliases": [CF_OLD]})
        self.assertEqual(set(after["folders"]), set(before["folders"]))
        self.assertEqual(self.curseforge.jobs[-1]["file_page"], f"{CF_NEW}/files/200")
        # A second rename keeps both aliases.
        self.release_curseforge("spoken-third", CF_ID, "3.0", 300)
        self.curseforge.moved["spoken-renamed"] = "spoken-third"
        self.browser.rows.clear()
        _, again = self.update(key, self.check()[key])
        self.assertEqual(again[IDENTITY]["aliases"], [CF_OLD, CF_NEW])

    def test_reused_slug_is_refused_and_the_record_is_unchanged(self):
        key, _ = self.install_curseforge()
        before = self.snapshot()
        self.release_curseforge("spoken", CF_OTHER_ID, "9.0", 900)  # Another project now holds the slug.
        result = self.check()[key]
        self.assertEqual((result["state"], result["issue_kind"], result["identity"]),
                         ("Choose manually", "ambiguous_identity", "different_project"))
        asset = self.cf_asset(CF_OLD, 900, self.curseforge.archives[900], CF_OTHER_ID)
        with self.assertRaisesRegex(StewardError, "different publisher project"):
            self.flow.prepare(CF_OLD, asset=asset, package_id=key)
        self.assert_unchanged(before)

    def test_slug_redirect_without_a_recorded_id_is_not_followed(self):
        key, _ = self.install_curseforge()
        self.legacy(key)
        self.release_curseforge("spoken-renamed", CF_ID, "2.0", 200)
        self.curseforge.moved["spoken"] = "spoken-renamed"
        before = self.snapshot()
        result = self.check()[key]
        self.assertNotEqual(result["state"], "Available")
        self.assertIn("address changed", result["reason"])
        self.assertEqual({job["slug"] for job in self.curseforge.jobs}, {"spoken"}, "the moved address was never read")
        self.assert_unchanged(before)

    def test_legacy_record_gains_its_id_from_the_same_address_and_file_id_changes_are_releases(self):
        key, _ = self.install_curseforge()
        self.legacy(key)
        self.release_curseforge("spoken", CF_ID, "2.0", 200)
        result = self.check()[key]
        self.assertEqual((result["state"], result["identity"], result["candidate"]["id"]), ("Available", "gained", 200))
        _, after = self.update(key, result)
        self.assertEqual(after[IDENTITY], {"provider": "curseforge", "project_id": CF_ID, "url": CF_OLD, "aliases": []})
        self.assertEqual(after["asset"]["id"], 200)
        self.assertEqual(self.check()[key]["state"], "Current")

    def test_unidentified_curseforge_rows_fail_closed_for_a_recorded_project(self):
        key, _ = self.install_curseforge()
        packages = self.library.read()["packages"]
        resolver = lambda *_: {"manual": False, "releases": [{"id": 200, "version": "2.0", "url": f"{CF_OLD}/files/200"}]}
        self.assertEqual(check_updates(packages, resolver)[key]["identity"], "missing_id")


class NameCollisionTests(LifecycleFixture):
    def test_display_and_folder_names_never_establish_identity(self):
        key, _ = self.install_github()
        before = self.snapshot()
        # Another project publishes a ZIP with the same display name and the same folders.
        lookalike = self.zip("7.0")
        self.github.project(GH_OTHER_ID, "https://github.com/lookalike/Spoken", [("v7.0", lookalike, 70)])
        self.archives[70] = lookalike
        asset = self.flow.resolve("https://github.com/lookalike/Spoken")["releases"][0]
        with self.assertRaisesRegex(StewardError, "Save the new publisher"):
            self.flow.prepare("https://github.com/lookalike/Spoken", asset=asset, package_id=key, name="Spoken")
        with self.assertRaises(StewardError) as raised:
            self.flow.prepare("https://github.com/lookalike/Spoken", asset=asset, name="Spoken")
        self.assertEqual(raised.exception.issue_kind, "ownership")
        # A recipe entry with the same name at that address is not the installed addon.
        rows = self.flow.import_collection({"format": "addonwell-collection", "schema_version": 3, "name": "Shared",
                                            "game": "wow-forever", "addons": [
                                                {"name": "Spoken", "url": "https://github.com/lookalike/Spoken",
                                                 "channel": "stable", "project_id": GH_OTHER_ID}]})["rows"]
        self.assertEqual(rows[0]["status"], "missing")
        self.assert_unchanged(before)

    def test_adoption_never_records_an_identity_from_folders(self):
        folder = self.game.addons / "Spoken"
        folder.mkdir()
        (folder / "Spoken.toc").write_text("## Interface: 16001\n## Version: 1.0\n## Title: Spoken\n")
        plan = self.flow.adoption_plan([{"folder": "Spoken", "source": GH_OLD}])
        self.flow.apply(plan["id"])
        key, row = next(iter(self.library.read()["packages"].items()))
        self.assertNotIn(IDENTITY, row)
        # The adopted record is an older-style record: a moved repository is not followed for it.
        self.github.project(GH_ID, GH_NEW, [("v2.0", self.zip("2.0"), 20)])
        self.github.names[repo(GH_OLD).casefold()] = GH_ID
        result = self.check()[key]
        self.assertEqual((result["state"], result["identity"]), ("Choose manually", "redirect"))


class CollectionRecipeTests(LifecycleFixture):
    def test_recipe_round_trip_carries_public_project_ids_and_matches_renamed_packages(self):
        key, _ = self.install_github()
        exported = self.flow.export_collection()
        self.assertEqual(exported["recipe"]["schema_version"], 3)
        row = exported["recipe"]["addons"][0]
        self.assertEqual((row["url"], row["project_id"]), (GH_OLD, GH_ID))
        self.assertNotIn(str(self.root), exported["text"])
        self.assertEqual(self.flow.import_collection(exported["text"])["rows"][0]["status"], "already_installed")
        # After a verified rename, the earlier recipe names the old address, now only a recorded alias. The
        # alias and the recipe's ID are not publisher evidence (the old address may be reused): review it.
        self.github.rename(GH_ID, GH_NEW)
        self.release_github("2.0", 20)
        self.update(key, self.check()[key])
        old_row = self.flow.import_collection(exported["text"])["rows"][0]
        self.assertEqual((old_row["status"], old_row["review"]), ("needs_review", "unverified_alias"))
        legacy_recipe = json.loads(exported["text"])
        legacy_recipe["schema_version"] = 2  # An AW-10 recipe: family, but no project ID.
        del legacy_recipe["addons"][0]["project_id"]
        self.assertEqual(self.flow.import_collection(legacy_recipe)["rows"][0]["status"], "needs_review",
                         "an old alias alone never matches")
        # A fresh export names the exact current address, which matches.
        self.assertEqual(self.flow.import_collection(self.flow.export_collection()["text"])["rows"][0]["status"],
                         "already_installed")
        # A recipe naming another project ID at this package's address is not this package.
        reused = json.loads(exported["text"])
        reused["addons"][0].update(url=GH_NEW, project_id=GH_OTHER_ID)
        reused["addons"][0].pop("release_url", None)
        preview = self.flow.import_collection(reused)["rows"][0]
        self.assertEqual(preview["status"], "needs_review")
        self.assertIn("different publisher project", preview["reason"])

    def test_recipe_validation_accepts_only_public_numeric_ids_in_schema_3(self):
        row = {"name": "Spoken", "url": GH_OLD, "channel": "stable", "project_id": GH_ID}
        recipe = {"format": "addonwell-collection", "schema_version": 3, "name": "x", "game": "wow-forever", "addons": [row]}
        self.assertEqual(self.flow.import_collection(recipe)["rows"][0]["status"], "missing")
        for broken in (recipe | {"schema_version": 2}, recipe | {"addons": [row | {"project_id": "4242"}]},
                       recipe | {"addons": [row | {"project_id": True}]}, recipe | {"addons": [row | {"project_id": -1}]},
                       recipe | {"addons": [row | {"aliases": [GH_NEW]}]}):
            with self.subTest(broken=broken), self.assertRaises(StewardError):
                self.flow.import_collection(broken)

    def test_collection_additions_follow_a_verified_rename_and_refuse_a_reused_address(self):
        archive = self.zip("2.0")
        self.github.project(GH_ID, GH_NEW, [("v2.0", archive, 20)])
        self.archives[20] = archive
        self.github.names[repo(GH_OLD).casefold()] = GH_ID  # The recipe's address redirects to the same ID.
        recipe = {"format": "addonwell-collection", "schema_version": 3, "name": "x", "game": "wow-forever",
                  "addons": [{"name": "Spoken", "url": GH_OLD, "channel": "stable", "project_id": GH_ID}]}
        prepared = self.flow.prepare_collection(recipe, [0])
        self.assertEqual(prepared["attention"], [])
        plan = self.flow.load(prepared["plans"][0]["plan"])
        self.assertEqual(plan["preview"]["source"], GH_NEW)
        self.flow.apply_collection([prepared["plans"][0]["plan"]])
        row = next(iter(self.library.read()["packages"].values()))
        self.assertEqual(row[IDENTITY], {"provider": "github", "project_id": GH_ID, "url": GH_NEW, "aliases": []})
        # Another recipe expects project GH_OTHER_ID at an address that now serves a different project.
        reused = deepcopy(recipe)
        reused["addons"][0].update(url="https://github.com/elsewhere/Spoken", project_id=GH_OTHER_ID)
        elsewhere = self.zip("4.0", folders=("SpokenElsewhere",), name="Spoken")
        self.github.project(GH_OTHER_ID + 1, "https://github.com/elsewhere/Spoken", [("v4.0", elsewhere, 40)])
        self.archives[40] = elsewhere
        before = self.snapshot()
        attention = self.flow.prepare_collection(reused, [0])
        self.assertEqual(attention["plans"], [])
        self.assertIn("different publisher project", attention["attention"][0]["reason"])
        self.assert_unchanged(before)


class CollectionClaimTests(LifecycleFixture):
    """AW-13 fixup, class 3: a recipe's project ID or a recorded alias is a claim, never a match.

    Only the exact current recorded address, or live publisher evidence of the same verified project ID,
    may say an installed package IS a recipe entry. A claim pointing at an installed package needs review:
    never `already_installed`, never `missing` (a duplicate owner), and never added or skipped by
    `prepare_collection`.
    """

    STRANGER = "https://github.com/stranger/Spoken"

    @staticmethod
    def recipe(*rows):
        version = 3 if any("project_id" in row for row in rows) else 2 if any("family" in row for row in rows) else 1
        return {"format": "addonwell-collection", "schema_version": version, "name": "Shared", "game": "wow-forever",
                "addons": [{"name": "Spoken", "channel": "stable"} | row for row in rows]}

    def renamed(self):
        """A GitHub package repaired from GH_OLD to GH_NEW: GH_OLD is now only a recorded alias."""
        key, _ = self.install_github()
        self.github.rename(GH_ID, GH_NEW)
        self.release_github("2.0", 20)
        _, after = self.update(key, self.check()[key])
        self.assertEqual((after["source"], after[IDENTITY]["aliases"]), (GH_NEW, [GH_OLD]))
        return key, after

    def assert_reviewed_not_prepared(self, recipe, review):
        """Preview says needs_review; prepare_collection neither skips nor adds it, and nothing is fetched."""
        preview = self.flow.import_collection(recipe)
        row = preview["rows"][0]
        self.assertEqual((row["status"], row["review"], row["installed_version"]), ("needs_review", review, None))
        self.assertIn("Spoken", row["reason"])
        self.assertEqual((preview["missing"], preview["already_installed"], preview["needs_review"],
                          preview["counts"]["installed_folders"]), (0, 0, 1, 0))
        before, requests = self.snapshot(), len(self.github.requests)
        prepared = self.flow.prepare_collection(recipe, [0])
        self.assertEqual(prepared["plans"], [])
        self.assertEqual([(item["review"], item["reason"]) for item in prepared["attention"]], [(review, row["reason"])])
        self.assertEqual(len(self.github.requests), requests, "a reviewed entry is never resolved or downloaded")
        self.assert_unchanged(before)
        return row

    def test_an_unrelated_url_claiming_the_installed_id_needs_review(self):
        self.install_github()
        # The stranger's address really is another project; the recipe just claims the installed ID for it.
        self.github.project(GH_OTHER_ID, self.STRANGER, [("v1.0", self.zip("1.0", folders=("Stranger",)), 90)])
        row = self.assert_reviewed_not_prepared(self.recipe({"url": self.STRANGER, "project_id": GH_ID}),
                                                "unverified_project_id")
        self.assertIn("not verified against the publisher", row["reason"])
        self.assertIn(GH_OLD, row["reason"])

    def test_an_old_alias_without_an_id_needs_review(self):
        self.renamed()
        # The old address has since been reused by another project; the alias alone says nothing.
        self.github.project(GH_OTHER_ID, GH_OLD, [("v9.0", self.zip("9.0", folders=("Reused",)), 99)])
        row = self.assert_reviewed_not_prepared(self.recipe({"url": GH_OLD}), "unverified_alias")
        self.assertIn(GH_NEW, row["reason"])
        self.assertIn("not confirmed", row["reason"])

    def test_an_old_alias_claiming_the_installed_id_still_needs_review(self):
        self.renamed()
        family = self.flow.export_collection()["recipe"]["addons"][0]["family"]
        for row in ({"url": GH_OLD, "project_id": GH_ID}, {"url": GH_OLD, "project_id": GH_ID, "family": family}):
            with self.subTest(row=row):
                self.assert_reviewed_not_prepared(self.recipe(row), "unverified_alias")

    def test_an_old_curseforge_alias_claiming_the_installed_id_still_needs_review(self):
        key, _ = self.install_curseforge()
        renamed = self.library.read()
        renamed["packages"][key]["source"] = CF_NEW
        renamed["packages"][key][IDENTITY] = {"provider": "curseforge", "project_id": CF_ID, "url": CF_NEW, "aliases": [CF_OLD]}
        write_json(self.library.file, renamed)
        self.assert_reviewed_not_prepared(self.recipe({"url": CF_OLD, "project_id": CF_ID}), "unverified_alias")

    def test_the_exact_current_address_still_matches(self):
        key, _ = self.renamed()
        family = self.flow.export_collection()["recipe"]["addons"][0]["family"]
        for row in ({"url": GH_NEW, "family": family}, {"url": GH_NEW, "project_id": GH_ID, "family": family}):
            with self.subTest(row=row):
                preview = self.flow.import_collection(self.recipe(row))
                self.assertEqual((preview["rows"][0]["status"], preview["already_installed"]), ("already_installed", 1))
                self.assertEqual(self.flow.prepare_collection(self.recipe(row), [0]),
                                 {"plans": [], "attention": [], "counts": {"projects": 0, "packages": 0, "folders": 0}})
        # An older record without an identity keeps matching at its exact address, whatever the recipe claims.
        self.legacy(key)
        for row in ({"url": GH_NEW, "family": family}, {"url": GH_NEW, "project_id": GH_ID, "family": family},
                    {"url": GH_NEW, "project_id": GH_OTHER_ID, "family": family}):
            with self.subTest(legacy=row):
                self.assertEqual(self.flow.import_collection(self.recipe(row))["rows"][0]["status"], "already_installed")
        # And with the identity gone, GH_OLD is no longer recorded at all: it is simply missing.
        self.assertEqual(self.flow.import_collection(self.recipe({"url": GH_OLD}))["rows"][0]["status"], "missing")

    def test_export_import_round_trip_of_an_aliased_package_keeps_public_references_only(self):
        self.renamed()
        exported = self.flow.export_collection()
        row = exported["recipe"]["addons"][0]
        self.assertEqual((row["url"], row["project_id"]), (GH_NEW, GH_ID))
        self.assertNotIn(GH_OLD, exported["text"], "a recorded alias is never exported")
        self.assertNotIn("aliases", exported["text"])
        self.assertNotIn(str(self.root), exported["text"])
        self.assertTrue(set(row) <= {"name", "url", "channel", "shared_version", "release_url", "family", "project_id"})
        preview = self.flow.import_collection(exported["text"])
        self.assertEqual((preview["rows"][0]["status"], preview["already_installed"], preview["needs_review"]),
                         ("already_installed", 1, 0))
        self.assertEqual(self.flow.prepare_collection(exported["text"], [0])["plans"], [])

    def test_live_evidence_naming_an_installed_project_is_never_added_as_a_second_owner(self):
        # Spoken is installed at GH_OLD (ID GH_ID). The publisher has since moved that project to GH_NEW,
        # and Spoken was not checked yet, so a recipe naming GH_NEW is "missing" by address.
        self.install_github()
        self.github.rename(GH_ID, GH_NEW)
        self.github.names.pop(repo(GH_OLD).casefold())
        archive = self.zip("2.0", folders=("SpokenNext",))  # No shared folder for the single-owner rule to catch.
        self.github.projects[GH_ID]["releases"] = [("v2.0", archive, 20)]
        self.archives[20] = archive
        recipe = self.recipe({"url": GH_NEW})
        self.assertEqual(self.flow.import_collection(recipe)["rows"][0]["status"], "missing")
        before = self.snapshot()
        prepared = self.flow.prepare_collection(recipe, [0])
        self.assertEqual(prepared["plans"], [])
        self.assertIn(f"The publisher reports this entry at {GH_NEW} (project ID {GH_ID})", prepared["attention"][0]["reason"])
        self.assertIn("not verified against the publisher", prepared["attention"][0]["reason"])
        self.assert_unchanged(before)

    def test_apply_rechecks_the_publisher_reported_project_against_the_library(self):
        archive = self.zip("2.0", folders=("SpokenNext",))
        self.github.project(GH_ID, GH_NEW, [("v2.0", archive, 20)])
        self.archives[20] = archive
        prepared = self.flow.prepare_collection(self.recipe({"url": GH_NEW}), [0])
        self.assertEqual(prepared["attention"], [])
        # Before apply, the same project is installed from its earlier address with its verified ID.
        older = self.zip("1.0")
        self.install(GH_OLD, self.gh_asset(GH_OLD, "v1.0", older, 10), older)
        before = self.snapshot()
        result = self.flow.apply_collection([prepared["plans"][0]["plan"]])
        self.assertEqual((result["installed"], result["failed"]), (0, True))
        self.assertIn("It was not added", result["message"])
        self.assert_unchanged(before)


class RecoveryAndUndoTests(LifecycleFixture):
    def repaired_preview(self, key):
        self.github.rename(GH_ID, GH_NEW)
        self.release_github("2.0", 20)
        return self.flow.prepare(GH_OLD, asset=self.check()[key]["candidate"], package_id=key)

    def test_interrupted_repair_recovers_the_previous_identity_exactly(self):
        key, _ = self.install_github()
        self.github.rename(GH_ID, GH_NEW)
        self.release_github("2.0", 20)
        self.flow.apply(self.flow.prepare(GH_OLD, asset=self.check()[key]["candidate"], package_id=key)["id"])
        repaired = self.library.read()["packages"][key]
        self.github.rename(GH_ID, GH_NEWER)
        self.release_github("3.0", 30)
        plan = self.flow.prepare(GH_NEW, asset=self.check()[key]["candidate"], package_id=key)

        def interrupt(point):
            if point == "new_folder_placed":
                raise OSError("simulated interruption")
        with patch.object(self.library, "checkpoint", side_effect=interrupt), self.assertRaises(OSError):
            self.flow.apply(plan["id"])
        self.assertEqual(self.library.read()["pending"]["packages_before"][key], repaired)
        Library(self.library.home, self.game).recover()
        restored = Library(self.library.home, self.game).read()["packages"][key]
        self.assertEqual(restored, repaired)
        self.assertEqual(restored[IDENTITY]["aliases"], [GH_OLD])

    def test_undo_restores_the_previous_record_and_its_aliases(self):
        key, _ = self.install_github()
        self.github.rename(GH_ID, GH_NEW)
        self.release_github("2.0", 20)
        self.update(key, self.check()[key])
        once = self.library.read()["packages"][key]
        self.github.rename(GH_ID, GH_NEWER)
        self.release_github("3.0", 30)
        self.update(key, self.check()[key])
        twice = self.library.read()["packages"][key]
        self.assertEqual(twice[IDENTITY]["aliases"], [GH_OLD, GH_NEW])
        receipt = self.library.read()["last_recovery"]
        self.flow.undo(receipt, self.library.undo_preview(receipt)["id"])
        restored = Library(self.library.home, self.game).read()["packages"][key]
        self.assertEqual(restored, once)
        self.assertEqual((restored["source"], restored[IDENTITY]["aliases"]), (GH_NEW, [GH_OLD]))
        receipt_record = read_json(self.library.home / "recovery" / receipt / "receipt.json")
        self.assertEqual(receipt_record["packages_after"][key][IDENTITY], twice[IDENTITY])


class DesktopJobTests(LifecycleFixture):
    def test_desktop_check_and_update_repair_a_renamed_repository(self):
        from desktop_bridge import Desktop
        from portable_steward import desktop_updates
        desktop = Desktop(self.root / "manager")
        self.library = desktop.library = Library(desktop.home, self.game)
        key, before = self.install_github()
        self.github.rename(GH_ID, GH_NEW)
        self.release_github("2.0", 20)
        with patch("portable_steward.curseforge.run", side_effect=self.curseforge.run):
            desktop.check()
        cached = desktop.cache()["items"][key]
        self.assertEqual((cached["state"], cached["identity"], cached["address"]), ("Available", "repaired", GH_NEW))
        desktop.job = {"id": "aw13", "action": "update", "state": "running"}
        _, _, fingerprint = desktop_updates.selection(desktop)
        result = desktop_updates.update(desktop, [key], fingerprint)
        self.assertEqual(result["items"][0]["state"], "installed")
        after = desktop.library.read()["packages"][key]
        self.assertEqual((after["source"], after[IDENTITY]["aliases"]), (GH_NEW, [GH_OLD]))
        self.assertEqual(set(after["folders"]), set(before["folders"]))
        family = next(row for row in desktop.snapshot()["packages"] if row["id"] == key)["family"]
        self.assertEqual((family["project"], family["project_id"]), (GH_NEW, GH_ID))

    def test_desktop_check_refuses_a_reused_repository_name(self):
        from desktop_bridge import Desktop
        desktop = Desktop(self.root / "manager")
        self.library = desktop.library = Library(desktop.home, self.game)
        key, _ = self.install_github()
        self.github.rename(GH_ID, GH_NEW)
        stranger = self.zip("9.0")
        self.github.project(GH_OTHER_ID, GH_OLD, [("v9.0", stranger, 90)])
        before = self.library.file.read_bytes()
        desktop.check()
        cached = desktop.cache()["items"][key]
        self.assertEqual((cached["state"], cached["issue_kind"]), ("Choose manually", "ambiguous_identity"))
        self.assertEqual(self.library.file.read_bytes(), before)


class ProjectStoreAndHarnessTests(LifecycleFixture):
    def test_project_receipt_store_projects_identity_and_reads_it_back(self):
        from project_store import project
        from workflow_project import ProjectLibrary
        key, row = self.install_github()
        root = self.root / "dashboard"
        write_json(root / "reports/session-state.json", {"target": {"game_root": str(self.game.root), "build": self.game.version}})
        write_json(root / "reports/addon-lock.json", {"packages": []})
        write_json(root / "reports/shared-store.json", {"schema": 1, "home": str(self.library.home), "game": str(self.game.root)})
        project(root)
        record = read_json(root / "reports/addon-lock.json")["packages"][0]
        self.assertEqual(record[IDENTITY], row[IDENTITY])
        # The legacy project-store reader (no shared store) passes the persisted identity through.
        (root / "reports/shared-store.json").unlink()
        record["package_status"] = "installed"
        write_json(root / "reports/addon-lock.json", {"packages": [record]})
        packages = ProjectLibrary(root).read()["packages"]
        self.assertEqual(packages[record["key"]][IDENTITY], row[IDENTITY])

    def test_harness_curseforge_check_routes_project_ids_through_the_resolver(self):
        from check_updates import curseforge_coverage
        package = {"key": "spoken", "version": "1.0", "file_id": 100, "project_id": CF_ID, "source_changed": False}
        result = {"file_id": 200, "file_name": "Spoken-2.0.zip", "project_id": CF_ID, "url": f"{CF_OLD}/files/200",
                  "flavour": "Forever", "game_version": "1.60.1", "release_type": "release"}
        self.assertEqual(curseforge_coverage(package, CF_OLD, result)["status"], "newer_candidate")
        with self.assertRaisesRegex(ValueError, "different publisher project"):
            curseforge_coverage(package, CF_OLD, result | {"project_id": CF_OTHER_ID})
        renamed = package | {IDENTITY: {"provider": "curseforge", "project_id": CF_ID, "url": CF_NEW, "aliases": [CF_OLD]}}
        self.assertEqual(curseforge_coverage(renamed, CF_NEW, result | {"url": f"{CF_NEW}/files/200"})["status"],
                         "newer_candidate")
        # An older lock row without any ID keeps working at its exact address.
        self.assertEqual(curseforge_coverage(package | {"project_id": None}, CF_OLD, result)["publisher_project_id"], CF_ID)

    def test_harness_prepared_curseforge_job_refuses_a_reused_slug(self):
        try:
            from prepare_updates import exact_job
        except Exception as error:  # pragma: no cover - the harness needs its GUI model to import
            self.skipTest(f"harness preparation is unavailable here: {error}")
        row = {"key": "spoken", "candidate_file_id": 200, "release_url": f"{CF_OLD}/files/200",
               "candidate_version": "2.0", "provider": "CurseForge"}
        check = {"asset_name": "Spoken-2.0.zip", "available_file_id": 200, "publisher_file_url": f"{CF_OLD}/files/200",
                 "publisher_project_id": CF_ID}
        record = {"source_url": CF_OLD, "project_id": CF_ID}
        self.assertEqual(exact_job(row, check, record)["project_id"], CF_ID)
        self.assertEqual(exact_job(row, check, record | {"project_id": None})["project_id"], CF_ID)
        with self.assertRaisesRegex(ValueError, "different publisher project"):
            exact_job(row, check | {"publisher_project_id": CF_OTHER_ID}, record)

    def test_harness_github_check_verifies_a_recorded_repository_id(self):
        import check_updates
        archive = self.zip("2.0")
        release = GitHubWorld.release(GH_OLD, "v2.0", archive, 20)
        # A key outside the harness's fixed GITHUB_ASSETS table, so the recorded asset family is used.
        record = {"key": "aw13-spoken", "version": "v1.0", "source_url": GH_OLD, "folders": ["Spoken"], "file_id": 10,
                  "workflow_asset": {"name": "Spoken-1.0.zip", "version": "v1.0"},
                  IDENTITY: {"provider": "github", "project_id": GH_ID, "url": GH_OLD, "aliases": []}}

        def answers(project_id, html_url):
            def get_json(url):
                if url == f"https://api.github.com/repos/{repo(GH_OLD)}":
                    return {"id": project_id, "html_url": html_url}
                self.assertIn("/releases?", url)
                return [release]
            return get_json
        with patch("check_updates.get_json", side_effect=answers(GH_ID, GH_OLD)):
            row = check_updates.poll([record])["rows"][0]
        self.assertEqual((row["status"], row["publisher_project_id"]), ("newer_candidate", GH_ID))
        for project_id, html_url, reason in ((GH_OTHER_ID, GH_OLD, "different publisher project"),
                                             (GH_ID, GH_NEW, "moved"), (None, GH_OLD, "did not confirm")):
            with self.subTest(reason), patch("check_updates.get_json", side_effect=answers(project_id, html_url)):
                row = check_updates.poll([record])["rows"][0]
            self.assertEqual(row["status"], "unresolved")
            self.assertIn(reason, row["reason"])
        # An older lock row still needs the live repository ID: its stored IDs are never the observed side.
        legacy = {key: value for key, value in record.items() if key != IDENTITY}
        with patch("check_updates.get_json", side_effect=answers(GH_ID, GH_OLD)) as fetched:
            row = check_updates.poll([legacy])["rows"][0]
        self.assertEqual((row["status"], row["publisher_project_id"]), ("newer_candidate", GH_ID))
        self.assertIn(f"https://api.github.com/repos/{repo(GH_OLD)}", [call.args[0] for call in fetched.call_args_list])

    def test_harness_prepared_github_job_carries_the_verified_repository_id(self):
        try:
            from prepare_updates import exact_job
        except Exception as error:  # pragma: no cover
            self.skipTest(f"harness preparation is unavailable here: {error}")
        tag, name = "v2.0", "Spoken-2.0.zip"
        row = {"key": "spoken", "candidate_file_id": 20, "release_url": f"{GH_OLD}/releases/tag/{tag}",
               "candidate_version": tag, "provider": "GitHub"}
        check = {"asset_name": name, "available_file_id": 20, "publisher_file_url": row["release_url"], "release_tag": tag,
                 "asset_url": f"{GH_OLD}/releases/download/{tag}/{name}", "publisher_sha256": "a" * 64,
                 "publisher_project_id": GH_ID}
        record = {"source_url": GH_OLD, IDENTITY: {"provider": "github", "project_id": GH_ID, "url": GH_OLD, "aliases": []}}
        self.assertEqual(exact_job(row, check, record)["project_id"], GH_ID)
        # An older record carries the live ID too, and gains it as its identity at this exact address.
        legacy = exact_job(row, check, {"source_url": GH_OLD})
        self.assertEqual((legacy["project_id"], legacy[IDENTITY]),
                         (GH_ID, {"provider": "github", "project_id": GH_ID, "url": GH_OLD, "aliases": []}))
        for broken in ({"publisher_project_id": GH_OTHER_ID}, {"publisher_project_id": None}):
            with self.subTest(broken), self.assertRaises(ValueError):
                exact_job(row, check | broken, record)

    def instawow(self, source, project_id, url):
        database = self.root / "instawow.sqlite"
        database.unlink(missing_ok=True)
        with closing(sqlite3.connect(database)) as db, db:
            db.executescript("""
                CREATE TABLE pkg (source TEXT, id TEXT, slug TEXT, name TEXT, description TEXT, url TEXT, version TEXT);
                CREATE TABLE pkg_folder (name TEXT, pkg_source TEXT, pkg_id TEXT);
                CREATE TABLE pkg_options (pkg_source TEXT, pkg_id TEXT, any_flavour INT, any_release_type INT, version_eq INT);
                CREATE TABLE pkg_dep (id TEXT, pkg_source TEXT, pkg_id TEXT);""")
            db.execute("INSERT INTO pkg VALUES (?, ?, 'spoken', 'Spoken', '', ?, '1.0')", (source, str(project_id), url))
            db.execute("INSERT INTO pkg_folder VALUES ('Spoken', ?, ?)", (source, str(project_id)))
            db.execute("INSERT INTO pkg_options VALUES (?, ?, 0, 0, 0)", (source, str(project_id)))
        return database

    def test_manager_binding_moves_ownership_only_through_an_explicit_switch(self):
        from manager_binding import bind
        record = {"source_url": CF_OLD, "version": "1.0", "folders": ["Spoken"]}
        job = {"provider": "CurseForge", "project_id": CF_ID, "file_page": f"{CF_OLD}/files/200", "version": "2.0"}
        check = {"checked_at_utc": "2026-11-27T00:00:00+00:00"}
        database = self.instawow("curse", CF_ID, CF_OLD)
        self.assertFalse(bind(database, record, job, check)["migration"])
        with self.assertRaisesRegex(ValueError, "different publisher project"):
            bind(database, record, job | {"project_id": CF_OTHER_ID}, check)  # Reused slug: never a silent migration.
        switched = record | {"update_source": {"url": CF_NEW, "provider": "CurseForge", "project_id": CF_OTHER_ID}}
        moved = bind(database, switched, job | {"project_id": CF_OTHER_ID, "file_page": f"{CF_NEW}/files/200"}, check)
        self.assertTrue(moved["migration"])
        # GitHub: a switch to the renamed address keeps the same repository ID, so nothing migrates.
        database = self.instawow("github", GH_ID, GH_OLD)
        record = {"source_url": GH_OLD, "version": "1.0", "folders": ["Spoken"],
                  "update_source": {"url": GH_NEW, "provider": "GitHub"}}
        job = {"provider": "GitHub", "file_id": 20, "file_page": f"{GH_NEW}/releases/tag/v2.0", "version": "v2.0",
               "project_id": GH_ID}
        with patch("manager_binding.get_json", return_value={"id": GH_ID, "html_url": GH_NEW}):
            bound = bind(database, record, job, check)
        self.assertEqual((bound["migration"], bound["new"]["id"], bound["new"]["url"]), (False, str(GH_ID), GH_NEW))
        with patch("manager_binding.get_json", return_value={"id": GH_OTHER_ID, "html_url": GH_NEWER}), \
                self.assertRaisesRegex(ValueError, "different publisher project"):
            bind(database, record, job, check)  # The chosen address redirects elsewhere: not followed.
        # The switched job must carry the reviewed check's live ID, and bind-time GitHub must still report it.
        for broken in ({"project_id": None}, {"project_id": str(GH_ID)}):
            with self.subTest(broken), patch("manager_binding.get_json", return_value={"id": GH_ID, "html_url": GH_NEW}), \
                    self.assertRaisesRegex(ValueError, "live numeric ID"):
                bind(database, record, job | broken, check)
        switched = record | {"update_source": {"url": FORK, "provider": "GitHub"}}
        fork_job = job | {"project_id": GH_OTHER_ID, "file_page": f"{FORK}/releases/tag/v2.0"}
        with patch("manager_binding.get_json", return_value={"id": 5555, "html_url": FORK}), \
                self.assertRaisesRegex(ValueError, "changed since the reviewed check"):
            bind(database, switched, fork_job, check)
        with patch("manager_binding.get_json", return_value={"id": GH_OTHER_ID, "html_url": FORK}):
            self.assertTrue(bind(database, switched, fork_job, check)["migration"])


FORK = "https://github.com/fork/Spoken"
CF_SWITCH = CF_ORIGIN + "spoken-elsewhere"


class UnverifiedSwitchResolverTests(unittest.TestCase):
    """AW-13 fixup, class 1: no branch may drop, replace or downgrade a recorded identity without a verified ID."""

    GH = {"provider": "github", "project_id": GH_ID, "url": GH_OLD, "aliases": []}
    CF = {"provider": "curseforge", "project_id": CF_ID, "url": CF_OLD, "aliases": []}

    def test_every_branch_that_could_replace_a_recorded_identity_without_evidence_needs_a_choice(self):
        gh = lambda url, project_id: {"provider": "github", "url": url, "project_id": project_id, "conflict": False}
        cf = lambda url, project_id: {"provider": "curseforge", "url": url, "project_id": project_id, "conflict": False}
        cases = [
            # (label, recorded, address, observed, chosen) -> must be needs_choice with the record kept
            ("switch to another address, manual ZIP", self.GH, FORK, None, True),
            ("switch to another provider, manual ZIP", self.GH, CF_SWITCH, None, True),
            ("switch to another provider, no project ID", self.GH, CF_SWITCH, cf(CF_SWITCH, None), True),
            ("switch CurseForge -> GitHub, manual ZIP", self.CF, FORK, None, True),
            ("switch CurseForge -> GitHub, no project ID", self.CF, FORK, gh(FORK, None), True),
            ("switch to another address, no project ID", self.GH, FORK, gh(FORK, None), True),
            ("switch, malformed project ID", self.GH, FORK, gh(FORK, "9999"), True),
            ("earlier alias, manual ZIP", self.GH | {"url": GH_NEW, "aliases": [GH_OLD]}, GH_OLD, None, False),
            ("local ZIP over a recorded identity", self.GH, "Local ZIP", None, False),
        ]
        for label, recorded, address, observed, chosen in cases:
            with self.subTest(label):
                before = deepcopy(recorded)
                decision = resolve_identity(recorded, address, observed, chosen=chosen)
                self.assertEqual(decision["state"], "needs_choice")
                self.assertEqual(decision["identity"], before, "the recorded identity is reported, never replaced")
                self.assertTrue(decision["reason"])
                self.assertEqual(recorded, before)

    def test_a_recorded_identity_is_replaced_only_by_an_explicit_switch_with_a_verified_id(self):
        to_cf = resolve_identity(self.GH, CF_SWITCH, {"provider": "curseforge", "url": f"{CF_SWITCH}/files/5",
                                                     "project_id": CF_OTHER_ID, "conflict": False}, chosen=True)
        self.assertEqual((to_cf["state"], to_cf["identity"]),
                         ("switched", {"provider": "curseforge", "project_id": CF_OTHER_ID, "url": CF_SWITCH, "aliases": []}))
        to_gh = resolve_identity(self.CF, FORK, {"provider": "github", "url": FORK, "project_id": GH_OTHER_ID,
                                                 "conflict": False}, chosen=True)
        self.assertEqual((to_gh["state"], to_gh["identity"]["project_id"]), ("switched", GH_OTHER_ID))
        # The same evidence without the explicit switch is never a replacement.
        self.assertEqual(resolve_identity(self.CF, FORK, {"provider": "github", "url": FORK, "project_id": GH_OTHER_ID,
                                                          "conflict": False})["state"], "needs_choice")

    def test_records_without_an_identity_keep_their_earlier_behaviour(self):
        for address, observed in ((FORK, None), (CF_SWITCH, None),
                                  (CF_SWITCH, {"provider": "curseforge", "url": CF_SWITCH, "project_id": None, "conflict": False})):
            with self.subTest(address=address, observed=observed):
                decision = resolve_identity(None, address, observed, chosen=True)
                self.assertEqual((decision["state"], decision["code"], decision["identity"]), ("switched", "unverified", None))
        self.assertEqual(resolve_identity(None, "Local ZIP", None)["state"], "same")

    def test_the_writer_chokepoint_never_writes_an_identified_package_without_its_identity(self):
        previous = {"name": "Spoken", "source": GH_OLD, "update_source": FORK, IDENTITY: deepcopy(self.GH),
                    "folders": {"Spoken": {}}, "version": "1.0"}
        for preview in ({"source": FORK}, {"source": CF_SWITCH}, {"source": "Local ZIP"},
                        {"source": FORK, "asset": {"id": 5, "url": f"{FORK}/releases/download/v2/Spoken-2.zip"}}):
            with self.subTest(preview), self.assertRaises(StewardError) as raised:
                publishers.kept_identity(preview, previous | {"update_source": preview["source"]})
            self.assertEqual(raised.exception.issue_kind, "ambiguous_identity")
        # The recorded address itself (a manual ZIP refresh) keeps the identity exactly.
        self.assertEqual(publishers.kept_identity({"source": GH_OLD}, previous), self.GH)


class UnverifiedSwitchLifecycleTests(LifecycleFixture):
    """AW-13 fixup, class 1, through every writer: refused, record and files byte-identical."""

    def manual_zip(self, version="2.0"):
        return self.zip(version)  # `Spoken-2.0.zip`: named for the installed family.

    def assert_refused(self, call, before):
        with self.assertRaises(StewardError) as raised:
            call()
        self.assert_unchanged(before)
        return raised.exception

    def test_manual_zip_at_a_saved_publisher_never_replaces_a_recorded_identity(self):
        key, installed = self.install_github()
        self.flow.switch_source(key, FORK)
        before = self.snapshot()
        archive = self.manual_zip()
        error = self.assert_refused(lambda: self.flow.prepare(FORK, path=archive, package_id=key), before)
        self.assertEqual(error.issue_kind, "ambiguous_identity")
        self.assertIn("not confirmed", str(error))
        # Picked only by its file name (no package chosen), the ZIP is not an update of this package either.
        self.assert_refused(lambda: self.flow.prepare(FORK, path=archive), before)
        # The library writer, called without preparation, refuses the same change.
        preview = self.library.inspect(archive, name="Spoken", source=FORK, version="2.0")
        self.assertEqual(self.assert_refused(lambda: self.library.change(preview, key), before).issue_kind, "ambiguous_identity")
        # A Local ZIP over the identified package is refused before any copy.
        self.assert_refused(lambda: self.flow.prepare("Local ZIP", path=archive, package_id=key), before)
        self.assertEqual(self.library.read()["packages"][key][IDENTITY], installed[IDENTITY])
        # A check whose rows report no project ID for the saved publisher holds the package as well.
        rows = [{key_: value for key_, value in self.gh_asset(FORK, "v2.0", archive, 20).items() if key_ != "project_id"}]
        with patch("portable_steward.publishers.releases", return_value=rows):
            result = check_updates(self.library.read()["packages"])[key]
        self.assertEqual((result["state"], result["issue_kind"]), ("Choose manually", "ambiguous_identity"))
        self.assert_unchanged(before)

    def test_an_untrusted_plan_is_refused_at_apply_and_recovery_and_undo_restore_the_identity(self):
        key, _ = self.install_github()
        self.flow.switch_source(key, FORK)
        # A legitimate manual refresh at the recorded address is allowed and keeps the identity.
        plan = self.flow.prepare(GH_OLD, path=self.manual_zip("1.1"), package_id=key)
        self.assertEqual(plan["preview"][IDENTITY]["project_id"], GH_ID)
        # The same plan rewritten to install from the unverified saved publisher is refused at apply.
        forged = deepcopy(plan)
        forged.pop("id")
        forged["preview"]["source"] = FORK
        forged["preview"].pop(IDENTITY)
        forged["id"] = identity(forged)
        write_json(self.flow.home / f"{forged['id']}.json", forged)
        before = self.snapshot()
        self.assertEqual(self.assert_refused(lambda: self.flow.apply(forged["id"]), before).issue_kind, "ambiguous_identity")
        # Interrupted and recovered, then completed and undone: the identity and saved publisher come back exactly.
        recorded = self.library.read()["packages"][key]

        def interrupt(point):
            if point == "new_folder_placed":
                raise OSError("simulated interruption")
        with patch.object(self.library, "checkpoint", side_effect=interrupt), self.assertRaises(OSError):
            self.flow.apply(plan["id"])
        Library(self.library.home, self.game).recover()
        self.assertEqual(Library(self.library.home, self.game).read()["packages"][key], recorded)
        plan = self.flow.prepare(GH_OLD, path=self.manual_zip("1.1"), package_id=key)
        self.flow.apply(plan["id"])
        self.assertEqual(self.library.read()["packages"][key][IDENTITY], recorded[IDENTITY])
        receipt = self.library.read()["last_recovery"]
        self.flow.undo(receipt, self.library.undo_preview(receipt)["id"])
        self.assertEqual(Library(self.library.home, self.game).read()["packages"][key], recorded)

    def test_cross_provider_switches_need_a_verified_project_id_both_ways(self):
        key, _ = self.install_github()
        # GitHub -> CurseForge.
        self.flow.switch_source(key, CF_OLD)
        before = self.snapshot()
        self.assert_refused(lambda: self.flow.prepare(CF_OLD, path=self.manual_zip(), package_id=key), before)
        unidentified = lambda *_: {"manual": False, "releases": [{"id": 200, "version": "2.0", "url": f"{CF_OLD}/files/200"}]}
        result = check_updates(self.library.read()["packages"], unidentified)[key]
        self.assertEqual((result["state"], result["identity"]), ("Choose manually", "unverified_switch"))
        asset = self.cf_asset(CF_OLD, 200, self.manual_zip())
        asset.pop("project_id")
        preview = self.library.inspect(self.archives[200], name="Spoken", source=CF_OLD, version="2.0", asset=asset)
        self.assert_refused(lambda: self.library.change(preview, key), before)
        # With the publisher's verified project ID, the explicit switch records the new identity.
        self.release_curseforge("spoken", CF_ID, "2.0", 200)
        result = self.check()[key]
        self.assertEqual((result["state"], result["identity"]), ("Available", "switched"))
        _, after = self.update(key, result)
        self.assertEqual((after["source"], after[IDENTITY]),
                         (CF_OLD, {"provider": "curseforge", "project_id": CF_ID, "url": CF_OLD, "aliases": []}))
        # CurseForge -> GitHub.
        self.flow.switch_source(key, GH_OLD)
        before = self.snapshot()
        self.assert_refused(lambda: self.flow.prepare(GH_OLD, path=self.manual_zip("3.0"), package_id=key), before)
        rows = [{k: v for k, v in self.gh_asset(GH_OLD, "v3.0", self.archives[200], 30).items() if k != "project_id"}]
        with patch("portable_steward.publishers.releases", return_value=rows):
            result = check_updates(self.library.read()["packages"])[key]
        self.assertEqual((result["state"], result["identity"]), ("Choose manually", "unverified_switch"))
        self.assert_unchanged(before)
        self.release_github("3.0", 30)
        result = self.check()[key]
        self.assertEqual((result["state"], result["identity"]), ("Available", "switched"))
        _, after = self.update(key, result)
        self.assertEqual(after[IDENTITY], {"provider": "github", "project_id": GH_ID, "url": GH_OLD, "aliases": []})

    def test_legacy_package_with_a_saved_publisher_and_manual_zip_keeps_its_behaviour(self):
        key, _ = self.install_github()
        self.legacy(key)
        self.flow.switch_source(key, FORK)
        plan = self.flow.prepare(FORK, path=self.manual_zip(), package_id=key)
        self.assertNotIn(IDENTITY, plan["preview"])
        self.flow.apply(plan["id"])
        after = self.library.read()["packages"][key]
        self.assertEqual(after["source"], FORK)
        self.assertNotIn(IDENTITY, after)


class ReusedAliasSwitchTests(LifecycleFixture):
    """AW-13 fixup: a saved `update_source` is an explicit choice even when it is also a recorded alias.

    After a verified rename the old address is kept as an alias; when another project reuses it, the
    user may still explicitly save it as the publisher. Alias recognition never shadows that choice,
    and the switch still needs the project ID the publisher reports there.
    """

    def renamed_then_reused(self):
        key, _ = self.install_github()
        self.github.rename(GH_ID, GH_NEW)
        self.release_github("2.0", 20)
        _, repaired = self.update(key, self.check()[key])
        self.assertEqual((repaired["source"], repaired[IDENTITY]["aliases"]), (GH_NEW, [GH_OLD]))
        stranger = self.zip("9.0")
        self.github.project(GH_OTHER_ID, GH_OLD, [("v9.0", stranger, 90)])  # Another project reuses the old name.
        self.archives[90] = stranger
        return key, repaired, stranger

    @staticmethod
    def observed(url, project_id):
        return {"provider": "github" if url.startswith("https://github.com/") else "curseforge",
                "url": url, "project_id": project_id, "conflict": False}

    def test_package_decision_treats_a_saved_alias_as_the_explicit_choice(self):
        for provider, old, new, own_id, other_id in (("github", GH_OLD, GH_NEW, GH_ID, GH_OTHER_ID),
                                                     ("curseforge", CF_OLD, CF_NEW, CF_ID, CF_OTHER_ID)):
            recorded = {"provider": provider, "project_id": own_id, "url": new, "aliases": [old]}
            package = {"name": "Spoken", "source": new, IDENTITY: recorded}
            saved = package | {"update_source": old}
            with self.subTest(provider):
                decision = publishers.package_decision(saved, old, self.observed(old, other_id))
                self.assertEqual((decision["state"], decision["identity"]),
                                 ("switched", {"provider": provider, "project_id": other_id, "url": old, "aliases": []}))
                for observed, code in ((None, "unverified_switch"), (self.observed(old, None), "missing_id"),
                                       (self.observed(old, str(other_id)), "malformed")):
                    refused = publishers.package_decision(saved, old, observed)
                    self.assertEqual((refused["state"], refused["code"], refused["identity"]), ("needs_choice", code, recorded))
                # Without the saved choice, or with it equal to the current address, the reused alias still needs one.
                for unchosen in (package, package | {"update_source": new}):
                    decision = publishers.package_decision(unchosen, old, self.observed(old, other_id))
                    self.assertEqual((decision["state"], decision["code"]), ("needs_choice", "different_project"))
                self.assertEqual(publishers.package_decision(package | {"update_source": new}, new,
                                                             self.observed(new, own_id))["state"], "same")
                self.assertEqual(saved[IDENTITY], recorded)

    def test_saved_reused_alias_switches_with_its_verified_id_through_prepare_apply_recovery_and_undo(self):
        key, _, _ = self.renamed_then_reused()
        self.flow.switch_source(key, GH_OLD)
        saved = self.library.read()["packages"][key]
        self.assertEqual(saved["update_source"], GH_OLD)
        result = self.check()[key]
        self.assertEqual((result["state"], result["identity"]), ("Available", "switched"))
        switched = {"provider": "github", "project_id": GH_OTHER_ID, "url": GH_OLD, "aliases": []}
        plan = self.flow.prepare(GH_OLD, asset=result["candidate"], name=saved["name"], package_id=key)
        self.assertEqual((plan["action"], plan["preview"]["source"], plan["preview"][IDENTITY]), ("update", GH_OLD, switched))

        def interrupt(point):
            if point == "new_folder_placed":
                raise OSError("simulated interruption")
        with patch.object(self.library, "checkpoint", side_effect=interrupt), self.assertRaises(OSError):
            self.flow.apply(plan["id"])
        self.assertEqual(self.library.read()["pending"]["packages_before"][key], saved)
        Library(self.library.home, self.game).recover()
        self.assertEqual(Library(self.library.home, self.game).read()["packages"][key], saved)

        _, after = self.update(key, self.check()[key])
        self.assertEqual((after["source"], after["version"], after[IDENTITY]), (GH_OLD, "v9.0", switched))
        self.assertEqual(set(after["folders"]), set(saved["folders"]))
        self.assertEqual(list(self.library.read()["packages"]), [key])
        receipt = self.library.read()["last_recovery"]
        self.flow.undo(receipt, self.library.undo_preview(receipt)["id"])
        self.assertEqual(Library(self.library.home, self.game).read()["packages"][key], saved)

    def test_saved_reused_alias_without_a_verified_id_is_refused_byte_identical(self):
        key, saved, stranger = self.renamed_then_reused()
        self.flow.switch_source(key, GH_OLD)
        saved = self.library.read()["packages"][key]
        before = self.snapshot()

        def refused(call):
            with self.assertRaises(StewardError) as raised:
                call()
            self.assertEqual(raised.exception.issue_kind, "ambiguous_identity")
            self.assert_unchanged(before)
        # A manual ZIP (no publisher evidence), through the workflow and the writer alone.
        refused(lambda: self.flow.prepare(GH_OLD, path=stranger, package_id=key))
        refused(lambda: self.library.change(self.library.inspect(stranger, name="Spoken", source=GH_OLD, version="9.0"), key))
        # A publisher asset with a missing or malformed project ID, and checks whose rows report one.
        for project_id in (None, str(GH_OTHER_ID)):
            with self.subTest(project_id=project_id):
                asset = self.gh_asset(GH_OLD, "v9.0", stranger, 91, None)
                if project_id is not None:
                    asset["project_id"] = project_id
                refused(lambda: self.flow.prepare(GH_OLD, asset=asset, package_id=key))
                preview = self.library.inspect(stranger, name="Spoken", source=GH_OLD, version="9.0", asset=asset)
                refused(lambda: self.library.change(preview, key))
                with patch("portable_steward.publishers.releases", return_value=[asset]):
                    result = check_updates(self.library.read()["packages"])[key]
                self.assertEqual((result["state"], result["issue_kind"]), ("Choose manually", "ambiguous_identity"))
                self.assertIsNone(result["candidate"])
                self.assert_unchanged(before)
        self.assertEqual(self.library.read()["packages"][key], saved)

    def test_reused_alias_without_a_saved_update_source_still_needs_a_choice(self):
        key, repaired, _ = self.renamed_then_reused()
        before = self.snapshot()
        asset = self.flow.resolve(GH_OLD)["releases"][0]
        self.assertEqual(asset["project_id"], GH_OTHER_ID)
        decision = publishers.package_decision(repaired, GH_OLD, publishers.evidence([asset]))
        self.assertEqual((decision["state"], decision["code"]), ("needs_choice", "different_project"))
        for package_id in (key, None):
            with self.subTest(package_id=package_id), self.assertRaisesRegex(StewardError, "different publisher project"):
                self.flow.prepare(GH_OLD, asset=asset, package_id=package_id)
        self.assert_unchanged(before)

    def test_saved_update_source_equal_to_the_current_source_keeps_its_behaviour(self):
        key, _, _ = self.renamed_then_reused()
        self.flow.switch_source(key, GH_NEW)
        saved = self.library.read()["packages"][key]
        before = self.snapshot()
        asset = self.flow.resolve(GH_OLD)["releases"][0]
        with self.assertRaisesRegex(StewardError, "different publisher project"):
            self.flow.prepare(GH_OLD, asset=asset, package_id=key)
        self.assert_unchanged(before)
        self.release_github("3.0", 30)
        result = self.check()[key]
        self.assertEqual((result["state"], result["identity"]), ("Available", "same"))
        _, after = self.update(key, result)
        self.assertEqual((after["source"], after[IDENTITY]), (GH_NEW, saved[IDENTITY]))


class HarnessSwitchTests(LifecycleFixture):
    """AW-13 fixup, class 1, in the harness: a switched lock row replaces its identity only with a verified ID."""

    def setUp(self):
        super().setUp()
        try:
            import prepare_updates  # noqa: F401
        except Exception as error:  # pragma: no cover - the harness needs its GUI model to import
            self.skipTest(f"harness preparation is unavailable here: {error}")

    def test_prepared_jobs_carry_the_verified_switched_identity_or_are_held(self):
        from prepare_updates import exact_job
        recorded = {"provider": "github", "project_id": GH_ID, "url": GH_OLD, "aliases": []}
        tag, name = "v2.0", "Spoken-2.0.zip"
        row = {"key": "spoken", "candidate_file_id": 20, "release_url": f"{FORK}/releases/tag/{tag}",
               "candidate_version": tag, "provider": "GitHub"}
        check = {"asset_name": name, "available_file_id": 20, "publisher_file_url": row["release_url"], "release_tag": tag,
                 "asset_url": f"{FORK}/releases/download/{tag}/{name}", "publisher_sha256": "a" * 64}
        record = {"source_url": GH_OLD, "update_source": {"url": FORK, "provider": "GitHub"}, IDENTITY: recorded}
        for broken in ({}, {"publisher_project_id": None}, {"publisher_project_id": "9999"}):
            with self.subTest(broken), self.assertRaises(ValueError):
                exact_job(row, check | broken, record)
        job = exact_job(row, check | {"publisher_project_id": GH_OTHER_ID}, record)
        self.assertEqual(job[IDENTITY], {"provider": "github", "project_id": GH_OTHER_ID, "url": FORK, "aliases": []})
        # GitHub identity -> CurseForge publisher: the new project's verified ID, never the old one.
        cf_row = {"key": "spoken", "candidate_file_id": 200, "release_url": f"{CF_SWITCH}/files/200",
                  "candidate_version": "2.0", "provider": "CurseForge"}
        cf_check = {"asset_name": "Spoken-2.0.zip", "available_file_id": 200, "publisher_file_url": cf_row["release_url"]}
        cf_record = {"source_url": GH_OLD, IDENTITY: recorded,
                     "update_source": {"url": CF_SWITCH, "provider": "CurseForge", "project_id": None}}
        with self.assertRaises(ValueError):
            exact_job(cf_row, cf_check | {"publisher_project_id": None}, cf_record)
        job = exact_job(cf_row, cf_check | {"publisher_project_id": CF_OTHER_ID}, cf_record)
        self.assertEqual(job[IDENTITY]["project_id"], CF_OTHER_ID)
        # A switched record without an identity still needs the chosen repository's live ID, and gains it there.
        legacy = {key: value for key, value in record.items() if key != IDENTITY}
        with self.assertRaises(ValueError):
            exact_job(row, check, legacy)
        job = exact_job(row, check | {"publisher_project_id": GH_OTHER_ID}, legacy)
        self.assertEqual((job["project_id"], job[IDENTITY]),
                         (GH_OTHER_ID, {"provider": "github", "project_id": GH_OTHER_ID, "url": FORK, "aliases": []}))

    def test_poll_reads_the_switched_repository_id_and_holds_an_unverified_switch(self):
        import check_updates
        archive = self.zip("2.0")
        release = GitHubWorld.release(FORK, "v2.0", archive, 20)
        record = {"key": "aw13-spoken", "version": "v1.0", "source_url": GH_OLD, "folders": ["Spoken"], "file_id": 10,
                  "workflow_asset": {"name": "Spoken-1.0.zip", "version": "v1.0"},
                  "update_source": {"url": FORK, "provider": "GitHub"},
                  IDENTITY: {"provider": "github", "project_id": GH_ID, "url": GH_OLD, "aliases": []}}

        def answers(project_id):
            def get_json(url):
                if url == f"https://api.github.com/repos/{repo(FORK)}":
                    return {"id": project_id, "html_url": FORK}
                self.assertIn("/releases?", url)
                return [release]
            return get_json
        with patch("check_updates.get_json", side_effect=answers(GH_OTHER_ID)):
            row = check_updates.poll([record])["rows"][0]
        self.assertEqual((row["status"], row["publisher_project_id"]), ("newer_candidate", GH_OTHER_ID))
        with patch("check_updates.get_json", side_effect=answers(None)):
            row = check_updates.poll([record])["rows"][0]
        self.assertEqual(row["status"], "unresolved")
        self.assertIn("did not confirm", row["reason"])

    def test_live_record_writer_records_the_verified_identity_and_never_keeps_a_stale_one(self):
        import hashlib
        import live_replace_updates
        batch = self.root / "batch"
        batch.mkdir()
        identity_row = {"file_page": f"{FORK}/releases/tag/v2.0", "asset_url": f"{FORK}/releases/download/v2.0/Spoken-2.0.zip"}
        switched = {"provider": "github", "project_id": GH_OTHER_ID, "url": FORK, "aliases": []}

        def lock_after(job, recorded=None):
            prepared = json.dumps({"rows": [{"key": "spoken", "archive_bytes": 1, "archive_folders": ["Spoken"],
                                             "identity": job, "provider": "GitHub"}]}).encode()
            (batch / "plan.json").write_bytes(prepared)
            plan = {"review_plan_id": "plan", "prepared_sha256": hashlib.sha256(prepared).hexdigest()}
            selection = {"operations": [{"key": "spoken", "version": "v2.0", "file_id": 20, "folders": ["Spoken"],
                                         "archive_sha256": "b" * 64, "archive": "x.zip", "omitted_folders": [],
                                         "route": "manual"}]}
            candidate = type("Candidate", (), {"packages": {"spoken": {"installed_tree_sha256": "c" * 64}}})()
            lock = {"packages": [{"key": "spoken", "version": "v1.0", "source_url": GH_OLD,
                                  "update_source": {"url": FORK, "provider": "GitHub"},
                                  IDENTITY: recorded or {"provider": "github", "project_id": GH_ID, "url": GH_OLD,
                                                         "aliases": []}}]}
            with patch.object(live_replace_updates, "BATCH_DIR", batch):
                return live_replace_updates.apply_record(lock, plan, selection, candidate, self.root / "receipt.json",
                                                         self.root / "run")["packages"][0]
        self.assertEqual(lock_after(identity_row | {IDENTITY: switched})[IDENTITY], switched)
        # A stale or malformed identity is never kept at the new address, nor one that only lists it as an alias.
        for recorded in (None, {"provider": "github"},
                         {"provider": "github", "project_id": GH_ID, "url": GH_OLD, "aliases": [FORK]}):
            with self.subTest(recorded=recorded), self.assertRaisesRegex(RuntimeError, "not verified"):
                lock_after(identity_row, recorded)


class RepublishedReleaseTests(LifecycleFixture):
    """AW-13 fixup, class 2: within one verified project and family, a new file/asset ID is a new release."""

    def republished(self, version, marker="republished"):
        """A ZIP with the same file name and version but different content (the publisher re-uploaded it)."""
        path = self.root / "republished" / f"Spoken-{version}.zip"
        path.parent.mkdir(exist_ok=True)
        with ZipFile(path, "w") as bundle:
            for folder in ("Spoken", "SpokenOptions"):
                bundle.writestr(f"{folder}/{folder}.toc", f"## Interface: 16001\n## Version: {version}\n")
                bundle.writestr(f"{folder}/code.lua", f"-- {folder} {version} {marker}")
        return path

    def test_github_same_version_with_a_new_asset_id_is_available_and_keeps_the_identity(self):
        key, before = self.install_github()
        archive = self.republished("1.0")
        self.github.projects[GH_ID]["releases"] = [("v1.0", archive, 11)]
        self.archives[11] = archive
        result = self.check()[key]
        self.assertEqual((result["state"], result["candidate"]["id"], result["reason"]), ("Available", 11, publishers.REPUBLISHED))
        _, after = self.update(key, result)
        self.assertEqual((after["asset"]["id"], after["version"], after[IDENTITY]), (11, "v1.0", before[IDENTITY]))
        self.assertEqual(self.check()[key]["state"], "Current")

    def test_curseforge_same_version_with_a_new_file_id_is_available_and_keeps_the_identity(self):
        key, before = self.install_curseforge()
        self.curseforge.project("spoken", CF_ID, 200, self.republished("1.0"))
        result = self.check()[key]
        self.assertEqual((result["state"], result["candidate"]["id"], result["reason"]), ("Available", 200, publishers.REPUBLISHED))
        _, after = self.update(key, result)
        self.assertEqual((after["asset"]["id"], after[IDENTITY]), (200, before[IDENTITY]))
        self.assertEqual(self.check()[key]["state"], "Current")

    def test_a_new_id_under_another_project_id_is_still_refused(self):
        key, _ = self.install_github()
        before = self.snapshot()
        archive = self.republished("1.0")
        stranger = [self.gh_asset(GH_OLD, "v1.0", archive, 11, GH_OTHER_ID)]
        with patch("portable_steward.publishers.releases", return_value=stranger):
            result = check_updates(self.library.read()["packages"])[key]
        self.assertEqual((result["state"], result["identity"]), ("Choose manually", "different_project"))
        with self.assertRaises(StewardError):
            self.flow.prepare(GH_OLD, asset=stranger[0], package_id=key)
        self.assert_unchanged(before)

    def test_a_new_curseforge_file_id_under_another_project_id_is_still_refused(self):
        key, _ = self.install_curseforge()
        before = self.snapshot()
        self.curseforge.project("spoken", CF_OTHER_ID, 200, self.republished("1.0"))
        result = self.check()[key]
        self.assertEqual((result["state"], result["identity"]), ("Choose manually", "different_project"))
        with self.assertRaises(StewardError):
            self.flow.prepare(CF_OLD, asset=self.cf_asset(CF_OLD, 200, self.curseforge.archives[200], CF_OTHER_ID), package_id=key)
        self.assert_unchanged(before)

    def test_records_without_a_file_id_keep_the_version_comparison(self):
        key, _ = self.install_github()
        state = self.library.read()
        state["packages"][key]["asset"] = None  # As a manual ZIP or adopted record: no publisher asset ID.
        write_json(self.library.file, state)
        archive = self.republished("1.0")
        self.github.projects[GH_ID]["releases"] = [("v1.0", archive, 11)]
        self.archives[11] = archive
        state["packages"][key]["version"] = "v1.0"
        write_json(self.library.file, state)
        self.assertEqual(self.check()[key]["state"], "Current")

    def test_curseforge_records_without_a_file_id_keep_the_version_comparison(self):
        key, _ = self.install_curseforge()
        state = self.library.read()
        state["packages"][key]["asset"] = None
        write_json(self.library.file, state)
        self.curseforge.project("spoken", CF_ID, 200, self.republished("1.0"))
        self.assertEqual(self.check()[key]["state"], "Current")

    def test_a_sibling_family_asset_with_a_new_id_is_still_not_a_candidate(self):
        key, before = self.install_github()
        sibling = self.zip("1.0", folders=("SpokenAudioEnglish",), name="SpokenAudioEnglish")
        self.github.projects[GH_ID]["releases"].insert(0, ("v1.0", sibling, 12))
        self.archives[12] = sibling
        result = self.check()[key]
        self.assertEqual((result["state"], result["candidate"]), ("Current", None))
        asset = next(row for row in self.flow.resolve(GH_OLD)["releases"] if row["id"] == 12)
        with self.assertRaises(StewardError):
            self.flow.prepare(GH_OLD, asset=asset, package_id=key)
        self.assertEqual(self.library.read()["packages"][key], before)

    def test_harness_never_reports_a_new_file_id_at_the_same_version_as_current(self):
        from check_updates import curseforge_coverage
        package = {"key": "spoken", "version": "1.0", "file_id": 100, "project_id": CF_ID, "source_changed": False}
        result = {"file_id": 200, "file_name": "Spoken-1.0.zip", "project_id": CF_ID, "url": f"{CF_OLD}/files/200",
                  "flavour": "Forever", "game_version": "1.60.1", "release_type": "release"}
        self.assertNotEqual(curseforge_coverage(package, CF_OLD, result)["status"], "checked")
        self.assertEqual(curseforge_coverage(package | {"file_id": None}, CF_OLD, result)["status"], "checked")


MALFORMED_IDS = ("4242", 0, True)


class PerRowIdentityTests(LifecycleFixture):
    """AW-13 fixup, class 4: identity is decided per release row, never pooled across a release list.

    A row is only offered (Available, a candidate, or Current by its file ID) when THAT row's own
    publisher evidence resolves to the package's project; a sibling row's ID never vouches for it.
    """

    def gh_row(self, version, asset_id, project_id=GH_ID, archive=None):
        row = self.gh_asset(GH_OLD, f"v{version}", archive or self.zip(version), asset_id, None)
        return row if project_id is None else row | {"project_id": project_id}

    def cf_row(self, version, file_id, project_id=CF_ID, archive=None):
        row = self.cf_asset(CF_OLD, file_id, archive or self.zip(version))
        row.pop("project_id")
        return row if project_id is None else row | {"project_id": project_id}

    def check_gh(self, rows):
        with patch("portable_steward.publishers.releases", return_value=rows):
            return check_updates(self.library.read()["packages"])

    def check_cf(self, rows):
        return check_updates(self.library.read()["packages"], lambda *_: {"manual": False, "releases": rows})

    def mixed(self, github):
        """Each release list where a row lacks, conflicts with or malforms the recorded project ID."""
        row = self.gh_row if github else self.cf_row
        recorded_id, other_id = (GH_ID, GH_OTHER_ID) if github else (CF_ID, CF_OTHER_ID)
        lists = {"id-less first": [row("2.0", 20, None), row("1.5", 15)],
                 "id-less last": [row("2.0", 20), row("1.5", 15, None)],
                 "conflicting first": [row("2.0", 20, other_id), row("1.5", 15)],
                 "conflicting last": [row("2.0", 20), row("1.5", 15, other_id)]}
        for value in MALFORMED_IDS:
            lists[f"malformed {value!r} first"] = [row("2.0", 20, value), row("1.5", 15)]
            lists[f"malformed {value!r} last"] = [row("2.0", 20), row("1.5", 15, value)]
        # The ID-less row is the installed file itself: it must not be called Current by that file ID.
        installed_id = 10 if github else 100
        lists["id-less installed file"] = [row("1.0", installed_id, None, self.archives[installed_id]), row("0.9", 9)]
        self.assertEqual(recorded_id, lists["id-less first"][1]["project_id"])
        return lists

    def assert_held(self, result):
        self.assertEqual((result["state"], result["candidate"], result["issue_kind"]),
                         ("Choose manually", None, "ambiguous_identity"))
        self.assertNotIn("address", result)

    def assert_prepare_refused(self, source, key, rows, recorded_id):
        before = self.snapshot()
        for row in rows:
            if row.get("project_id") == recorded_id and type(row["project_id"]) is int:
                continue  # Only rows that do not carry the recorded project themselves.
            with self.subTest(row=row["id"], project_id=row.get("project_id")), self.assertRaises(StewardError) as raised:
                self.flow.prepare(source, asset=row, package_id=key)
            self.assertEqual(raised.exception.issue_kind, "ambiguous_identity")
            self.assert_unchanged(before)

    def test_evidence_never_pools_a_sibling_rows_project_id(self):
        with_id = {"url": f"{GH_OLD}/releases/download/v1/a.zip", "project_id": GH_ID}
        without = {"url": f"{GH_OLD}/releases/download/v2/b.zip"}
        for rows in ([without, with_id], [with_id, without], *([with_id, with_id | {"project_id": value}] for value in MALFORMED_IDS),
                     [with_id, with_id | {"project_id": GH_OTHER_ID}]):
            with self.subTest(rows=rows):
                self.assertEqual((publishers.evidence(rows)["project_id"], publishers.evidence(rows)["conflict"]), (None, True))
        # Uniform lists and a single asset keep their evidence.
        self.assertEqual(publishers.evidence([with_id, with_id])["project_id"], GH_ID)
        self.assertEqual(publishers.evidence([without, without]), publishers.evidence(without))
        self.assertEqual((publishers.evidence(with_id)["project_id"], publishers.evidence(without)["project_id"]), (GH_ID, None))

    def test_github_mixed_release_lists_fail_closed_in_check_and_prepare(self):
        key, _ = self.install_github()
        for name, rows in self.mixed(True).items():
            with self.subTest(name):
                self.assert_held(self.check_gh(rows)[key])
                self.assert_prepare_refused(GH_OLD, key, rows, GH_ID)

    def test_curseforge_mixed_release_lists_fail_closed_in_check_and_prepare(self):
        key, _ = self.install_curseforge()
        for name, rows in self.mixed(False).items():
            with self.subTest(name):
                self.assert_held(self.check_cf(rows)[key])
                self.assert_prepare_refused(CF_OLD, key, rows, CF_ID)

    def test_github_release_lists_that_all_carry_the_recorded_id_are_unchanged(self):
        key, _ = self.install_github()
        result = self.check_gh([self.gh_row("2.0", 20), self.gh_row("1.5", 15)])[key]
        self.assertEqual((result["state"], result["candidate"]["id"], result["identity"]), ("Available", 20, "same"))
        result = self.check_gh([self.gh_row("1.0", 11, archive=self.archives[10])])[key]
        self.assertEqual((result["state"], result["candidate"]["id"], result["reason"]), ("Available", 11, publishers.REPUBLISHED))
        self.assertEqual(self.check_gh([self.gh_row("1.0", 10, archive=self.archives[10])])[key]["state"], "Current")

    def test_curseforge_release_lists_that_all_carry_the_recorded_id_are_unchanged(self):
        key, _ = self.install_curseforge()
        result = self.check_cf([self.cf_row("2.0", 200), self.cf_row("1.5", 150)])[key]
        self.assertEqual((result["state"], result["candidate"]["id"], result["identity"]), ("Available", 200, "same"))
        result = self.check_cf([self.cf_row("1.0", 101, archive=self.archives[100])])[key]
        self.assertEqual((result["state"], result["candidate"]["id"], result["reason"]), ("Available", 101, publishers.REPUBLISHED))
        self.assertEqual(self.check_cf([self.cf_row("1.0", 100, archive=self.archives[100])])[key]["state"], "Current")

    def test_legacy_github_package_keeps_its_behaviour_where_no_id_is_compared(self):
        key, _ = self.install_github(with_id=False)
        self.assertNotIn(IDENTITY, self.library.read()["packages"][key])
        result = self.check_gh([self.gh_row("2.0", 20, None), self.gh_row("1.5", 15, None)])[key]
        self.assertEqual((result["state"], result["candidate"]["id"], result["identity"]), ("Available", 20, "unverified"))
        result = self.check_gh([self.gh_row("2.0", 20), self.gh_row("1.5", 15)])[key]
        self.assertEqual((result["state"], result["candidate"]["id"], result["identity"]), ("Available", 20, "gained"))
        # Where a list does report IDs to compare, a partial one gains nothing for a legacy record either.
        self.assert_held(self.check_gh([self.gh_row("2.0", 20, None), self.gh_row("1.5", 15)])[key])

    def test_legacy_curseforge_package_keeps_its_behaviour_where_no_id_is_compared(self):
        key, _ = self.install_curseforge()
        self.legacy(key)
        result = self.check_cf([self.cf_row("2.0", 200, None), self.cf_row("1.5", 150, None)])[key]
        self.assertEqual((result["state"], result["candidate"]["id"], result["identity"]), ("Available", 200, "unverified"))
        result = self.check_cf([self.cf_row("2.0", 200), self.cf_row("1.5", 150)])[key]
        self.assertEqual((result["state"], result["candidate"]["id"], result["identity"]), ("Available", 200, "gained"))
        self.assert_held(self.check_cf([self.cf_row("2.0", 200, None), self.cf_row("1.5", 150)])[key])

    def pooled(self):
        """List evidence pooled as before this fixup (missing IDs ignored); a single asset is unchanged."""
        real = publishers.evidence

        def pooled(rows):
            if isinstance(rows, dict):
                return real(rows)
            return real([row for row in rows if row.get("project_id") is not None] or rows)
        return patch("portable_steward.publishers.evidence", side_effect=pooled)

    def test_the_offered_github_row_is_decided_by_its_own_evidence_even_if_a_list_were_pooled(self):
        key, _ = self.install_github()
        with self.pooled():
            self.assert_held(self.check_gh([self.gh_row("2.0", 20, None), self.gh_row("1.5", 15)])[key])
            self.assert_held(self.check_gh([self.gh_row("1.0", 10, None, self.archives[10]), self.gh_row("0.9", 9)])[key])

    def test_the_offered_curseforge_row_is_decided_by_its_own_evidence_even_if_a_list_were_pooled(self):
        key, _ = self.install_curseforge()
        with self.pooled():
            self.assert_held(self.check_cf([self.cf_row("2.0", 200, None), self.cf_row("1.5", 150)])[key])
            self.assert_held(self.check_cf([self.cf_row("1.0", 100, None, self.archives[100]), self.cf_row("1.5", 150)])[key])
            result = self.check_cf([self.cf_row("2.0", 200), self.cf_row("1.5", 150, None)])[key]
            self.assertEqual((result["state"], result["candidate"]["id"]), ("Available", 200),
                             "a row that carries the recorded ID itself is still offered")


LEGACY_ID, REUSED_ID = 101, 202


class LiveRepositoryIdTests(LifecycleFixture):
    """AW-13 fixup, class 5: a stored ID is the recorded side of an identity decision, never the observed side.

    The harness/instawow path for a legacy lock row (no provider identity) whose manager database row holds
    repository ID 101 at its address: every GitHub update carries the live repository ID the check observed,
    and the binding decides with the manager's ID as the recorded side. A reused address is refused.
    """

    KEY = "aw13-spoken"

    def setUp(self):
        super().setUp()
        try:
            import prepare_updates  # noqa: F401
        except Exception as error:  # pragma: no cover - the harness needs its GUI model to import
            self.skipTest(f"harness preparation is unavailable here: {error}")
        self.install_github(with_id=False)  # A legacy library record and its addon files, which must not change.
        self.release = GitHubWorld.release(GH_OLD, "v2.0", self.zip("2.0"), 20)
        self.record = {"key": self.KEY, "version": "v1.0", "source_url": GH_OLD, "folders": ["Spoken"], "file_id": 10,
                       "workflow_asset": {"name": "Spoken-1.0.zip", "version": "v1.0"}, "managed_by": "instawow"}
        self.database = ProjectStoreAndHarnessTests.instawow(self, "github", LEGACY_ID, GH_OLD)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE pkg SET version = 'v1.0'")
        self.lock = self.root / "addon-lock.json"
        write_json(self.lock, {"packages": [self.record]})

    def poll(self, project_id, html_url=GH_OLD, record=None):
        import check_updates

        def get_json(url):
            if url == f"https://api.github.com/repos/{repo(GH_OLD)}":
                if project_id is OSError:
                    raise OSError("GitHub is unreachable")
                return {"id": project_id, "html_url": html_url}
            self.assertIn("/releases?", url)
            return [self.release]
        with patch("check_updates.get_json", side_effect=get_json):
            return check_updates.poll([record or self.record])["rows"][0]

    def job(self, check, record=None):
        from prepare_updates import exact_job
        row = {"key": self.KEY, "candidate_file_id": check["available_file_id"], "release_url": check["publisher_file_url"],
               "candidate_version": check["available_version"], "provider": "GitHub"}
        return exact_job(row, check, record or self.record)

    def bind(self, job, check, record=None):
        from manager_binding import bind
        return bind(self.database, record or self.record, job, check)

    def replace(self, job):
        import hashlib
        import live_replace_updates
        batch = self.root / "batch"
        batch.mkdir(exist_ok=True)
        prepared = json.dumps({"rows": [{"key": self.KEY, "archive_bytes": 1, "archive_folders": ["Spoken"],
                                         "identity": job, "provider": "GitHub"}]}).encode()
        (batch / "plan.json").write_bytes(prepared)
        plan = {"review_plan_id": "plan", "prepared_sha256": hashlib.sha256(prepared).hexdigest()}
        selection = {"operations": [{"key": self.KEY, "version": job["version"], "file_id": job["file_id"],
                                     "folders": ["Spoken"], "archive_sha256": "b" * 64, "archive": "x.zip",
                                     "omitted_folders": [], "route": "instawow"}]}
        candidate = type("Candidate", (), {"packages": {self.KEY: {"installed_tree_sha256": "c" * 64}}})()
        with patch.object(live_replace_updates, "BATCH_DIR", batch):
            return live_replace_updates.apply_record(read_json(self.lock), plan, selection, candidate,
                                                     self.root / "receipt.json", self.root / "run")["packages"][0]

    def written(self):
        return self.database.read_bytes(), self.lock.read_bytes(), self.snapshot()

    def test_the_same_live_id_flows_through_check_job_binding_and_replacement(self):
        check = self.poll(LEGACY_ID)
        self.assertEqual((check["status"], check["publisher_project_id"]), ("newer_candidate", LEGACY_ID))
        job = self.job(check)
        gained = {"provider": "github", "project_id": LEGACY_ID, "url": GH_OLD, "aliases": []}
        self.assertEqual((job["project_id"], job[IDENTITY]), (LEGACY_ID, gained))
        bound = self.bind(job, check)
        self.assertEqual((bound["new"]["id"], bound["new"]["url"], bound["migration"]), (str(LEGACY_ID), GH_OLD, False))
        self.assertEqual(self.replace(job)[IDENTITY], gained)

    def test_a_reused_address_is_refused_and_nothing_is_written(self):
        before = self.written()
        check = self.poll(REUSED_ID)
        # The lock row records no ID, so the check observes 202 and carries it; the manager's 101 decides.
        self.assertEqual(check["publisher_project_id"], REUSED_ID)
        job = self.job(check)
        self.assertEqual(job["project_id"], REUSED_ID)
        with self.assertRaisesRegex(ValueError, "different publisher project"):
            self.bind(job, check)
        # A job without the live ID (as built before this fixup) is never completed from the manager's own ID.
        stale = {key: value for key, value in job.items() if key not in ("project_id", IDENTITY)}
        for broken in (stale, job | {"project_id": str(LEGACY_ID)}, job | {"project_id": True}, job | {"project_id": 0}):
            with self.subTest(project_id=broken.get("project_id")), self.assertRaisesRegex(ValueError, "live numeric ID"):
                self.bind(broken, check)
        self.assertEqual(self.written(), before)

    def test_an_unavailable_malformed_or_redirected_live_id_is_held(self):
        before = self.written()
        good = self.poll(LEGACY_ID)
        for project_id, html_url in ((OSError, GH_OLD), (None, GH_OLD), (str(LEGACY_ID), GH_OLD), (0, GH_OLD),
                                     (True, GH_OLD), (LEGACY_ID, GH_NEW)):
            with self.subTest(project_id=project_id, html_url=html_url):
                check = self.poll(project_id, html_url)
                self.assertEqual(check["status"], "unresolved")
                self.assertNotIn("publisher_project_id", check)
                # Nor can a reviewed row that lacks or malforms the live ID become a job.
                live = {} if project_id in (OSError, None) else {"publisher_project_id": project_id}
                held = {key: value for key, value in good.items() if key != "publisher_project_id"} | live
                if html_url == GH_OLD:
                    with self.assertRaises(ValueError):
                        self.job(held)
        self.assertEqual(self.written(), before)

    def test_a_record_with_a_provider_identity_keeps_its_behaviour(self):
        record = self.record | {IDENTITY: {"provider": "github", "project_id": LEGACY_ID, "url": GH_OLD, "aliases": []}}
        check = self.poll(LEGACY_ID, record=record)
        job = self.job(check, record)
        self.assertEqual((check["status"], job["project_id"]), ("newer_candidate", LEGACY_ID))
        self.assertNotIn(IDENTITY, job)
        self.assertEqual(self.bind(job, check, record)["new"]["id"], str(LEGACY_ID))
        held = self.poll(REUSED_ID, record=record)
        self.assertEqual(held["status"], "unresolved")
        self.assertIn("different publisher project", held["reason"])
        with self.assertRaisesRegex(ValueError, "different publisher project"):
            self.job(check | {"publisher_project_id": REUSED_ID}, record)

    def test_the_curseforge_harness_path_is_unchanged_and_spends_no_repository_request(self):
        import check_updates
        record = {"key": "aw13-cf", "version": "1.0", "source_url": CF_OLD, "folders": ["Spoken"], "file_id": 100,
                  "project_id": CF_ID}
        result = {"file_id": 200, "file_name": "Spoken-2.0.zip", "project_id": CF_ID, "url": f"{CF_OLD}/files/200",
                  "flavour": "Forever", "game_version": "1.60.1", "release_type": "release"}
        with patch("check_updates.firefox_coverage", return_value={"aw13-cf": result}), \
                patch("check_updates.get_json", side_effect=AssertionError("no GitHub request for a CurseForge row")):
            row = check_updates.poll([record])["rows"][0]
        self.assertEqual((row["status"], row["publisher_project_id"]), ("newer_candidate", CF_ID))


if __name__ == "__main__":
    unittest.main()
