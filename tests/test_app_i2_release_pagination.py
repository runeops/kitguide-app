"""APP-I2: the legacy GitHub checker and collection import read the complete release list.

GitHub lists releases by creation date, a page at a time. A higher version can sit on any later page, and
the newest-created release is not always the highest version. These tests answer every request from a
fake GitHub (no network) that honours `per_page`/`page` like the real API.
"""
from contextlib import contextmanager
import http.client
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, unquote, urlsplit
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from addon_files import StewardError
from collection_recipe import FORMAT
import test_addon_workflow as fixtures

DEEP = b"[" * 200_000 + b"]" * 200_000  # Valid JSON nested far beyond the parser's recursion limit.


def legacy_release(repo, tag, name, asset_id):
    return {"draft": False, "prerelease": False, "tag_name": tag, "published_at": "2026-01-01T00:00:00Z",
            "body": "", "html_url": f"https://github.com/{repo}/releases/tag/{tag}",
            "assets": [{"id": asset_id, "name": name, "state": "uploaded", "size": 1,
                        "browser_download_url": f"https://github.com/{repo}/releases/download/{tag}/{name}"}]}


def page_of(rows, url):
    """The slice GitHub returns for `url` (`per_page` defaults to 30, at most 100; `page` from 1)."""
    query = parse_qs(urlsplit(url).query)
    size = min(int(query.get("per_page", ["30"])[0]), 100)
    page = int(query.get("page", ["1"])[0])
    return rows[(page - 1) * size:page * size]


class FakeOpener:
    """`check_updates.build_opener()` stand-in: `answer(url)` returns the body bytes or raises."""

    def __init__(self, answer):
        self.answer, self.urls = answer, []

    def __call__(self, *handlers):
        return self

    def open(self, request, timeout=None):
        self.urls.append(request.full_url)
        body = self.answer(request.full_url)

        class Response(io.BytesIO):
            pass
        return Response(body)


class LegacyCheckerPaginationTests(unittest.TestCase):
    def package(self, repo, key="app-i2-example"):
        # A key outside the harness's fixed asset table: the recorded workflow asset names the family.
        return {"key": key, "version": "v1.0", "source_url": f"https://github.com/{repo}", "folders": ["Example"],
                "file_id": 10, "workflow_asset": {"name": "Example-1.0.zip", "version": "v1.0"}}

    def poll(self, packages, catalogues, broken=None):
        """Run `check_updates.poll` against fake GitHub release lists (`catalogues[repo]`)."""
        import check_updates
        broken = broken or {}

        def answer(url):
            path = urlsplit(url).path.removeprefix("/repos/")
            repo = path.removesuffix("/releases")
            if url in broken or (repo, "releases" if path.endswith("/releases") else "repo") in broken:
                failure = broken.get(url) or broken[repo, "releases" if path.endswith("/releases") else "repo"]
                if isinstance(failure, bytes):
                    return failure
                raise failure
            if path.endswith("/releases"):
                return json.dumps(page_of(catalogues[repo], url)).encode()
            return json.dumps({"id": 1000 + sorted(catalogues).index(path), "html_url": f"https://github.com/{path}"}).encode()

        opener = FakeOpener(answer)
        with patch("check_updates.build_opener", opener):
            result = check_updates.poll(packages)
        return result, opener.urls

    def test_a_higher_version_on_page_two_is_seen(self):
        repo = "owner/example"
        # Page 1 is full: the installed release (re-created last) and other families' releases; page 2 has v2.1.
        rows = [legacy_release(repo, "v1.0", "Example-1.0.zip", 10)]
        rows += [legacy_release(repo, f"tools/v{n}", f"Tools-{n}.zip", 100 + n) for n in range(99)]
        rows += [legacy_release(repo, "v2.1", "Example-2.1.zip", 21)]
        result, urls = self.poll([self.package(repo)], {repo: rows})
        row = result["rows"][0]
        self.assertEqual((row["status"], row["available_version"], row["available_file_id"]),
                         ("newer_candidate", "v2.1", 21), row)
        pages = [int(parse_qs(urlsplit(url).query)["page"][0]) for url in urls if url.split("?")[0].endswith("/releases")]
        self.assertEqual(pages, [1, 2])
        self.assertTrue(all(parse_qs(urlsplit(url).query)["per_page"] == ["100"]
                            for url in urls if url.split("?")[0].endswith("/releases")))

    def test_a_short_first_page_is_one_request(self):
        repo = "owner/example"
        rows = [legacy_release(repo, "v1.0", "Example-1.0.zip", 10)]
        result, urls = self.poll([self.package(repo)], {repo: rows})
        self.assertEqual(result["rows"][0]["status"], "checked")
        self.assertEqual(len([url for url in urls if url.split("?")[0].endswith("/releases")]), 1)

    def test_a_full_last_allowed_page_gives_no_verdict(self):
        repo = "owner/example"
        rows = [legacy_release(repo, "v1.0", "Example-1.0.zip", 10)]
        rows += [legacy_release(repo, f"tools/v{n}", f"Tools-{n}.zip", 100 + n) for n in range(999)]
        result, urls = self.poll([self.package(repo)], {repo: rows})
        row = result["rows"][0]
        self.assertEqual(row["status"], "unresolved", row)
        self.assertNotIn("available_version", row)
        self.assertRegex(row["reason"], "more releases than can be checked")
        release_requests = [url for url in urls if url.split("?")[0].endswith("/releases")]
        # The metadata says how many releases a source may list before it has no verdict.
        self.assertEqual(result["github_release_window"], 100 * len(release_requests))
        self.assertEqual(len(release_requests), 5)
        # One fewer release than the window is read completely and gets its verdict.
        result, _ = self.poll([self.package(repo)], {repo: rows[:result["github_release_window"] - 1]})
        self.assertEqual(result["rows"][0]["status"], "checked")

    def test_one_broken_repository_leaves_the_others_checked(self):
        good = "owner/good"
        failures = {
            ("owner/deep", "releases"): DEEP,
            ("owner/deep-identity", "repo"): DEEP,
            ("owner/torn", "releases"): http.client.IncompleteRead(b"[", 100),
            ("owner/status", "releases"): http.client.BadStatusLine("garbage"),
            ("owner/shape", "releases"): b'[1, "two", null]',
            ("owner/object", "releases"): b'{"message": "API rate limit exceeded"}',
            ("owner/later-page", "releases"): None,  # Page 2 only, set below.
        }
        catalogues = {repo: [legacy_release(repo, "v1.0", "Example-1.0.zip", 10)]
                      for repo, _ in failures} | {good: [legacy_release(good, "v1.0", "Example-1.0.zip", 10)]}
        later = "owner/later-page"
        catalogues[later] = [legacy_release(later, f"tools/v{n}", f"Tools-{n}.zip", 100 + n) for n in range(100)]
        del failures[later, "releases"]
        failures[f"https://api.github.com/repos/{later}/releases?per_page=100&page=2"] = DEEP
        packages = [self.package(repo, key=f"app-i2-{repo.split('/')[1]}") for repo in sorted(catalogues)]
        result, _ = self.poll(packages, catalogues, failures)
        rows = {row["source_url"].removeprefix("https://github.com/"): row for row in result["rows"]}
        self.assertEqual(rows[good]["status"], "checked", rows[good])
        for repo in sorted(set(catalogues) - {good}):
            with self.subTest(repo):
                self.assertEqual(rows[repo]["status"], "unresolved", rows[repo])
                self.assertTrue(rows[repo]["reason"])
                self.assertNotIn("available_version", rows[repo])


GITHUB = "https://github.com/owner/example"


def release(tag, name=None, *, prerelease=False):
    name = name or f"Example-{tag.rsplit('/', 1)[-1].removeprefix('v')}.zip"
    return {"draft": False, "prerelease": prerelease, "tag_name": tag, "body": "", "published_at": None,
            "html_url": f"{GITHUB}/releases/tag/{tag}",
            "assets": [{"id": zlib.crc32(f"{tag}/{name}".encode()) + 1, "name": name, "size": 1, "state": "uploaded",
                        "digest": "", "browser_download_url": f"{GITHUB}/releases/download/{tag}/{name}"}]}


def notes(n):
    """A release of another kind (no ZIP): it fills a page but offers nothing."""
    return release(f"notes/{n}", "notes.txt")


class CollectionImportPaginationTests(unittest.TestCase):
    setUp = fixtures.WorkflowTests.setUp
    archive = fixtures.WorkflowTests.archive

    def run_import(self, rows, recipe=GITHUB, shared_versions=False):
        """`prepare_collection` for one missing addon; returns (result, prepared asset or None, release URLs)."""
        from portable_steward import publishers
        requested = []

        @contextmanager
        def fetch(url, hosts, **headers):
            path = urlsplit(url).path
            if path == "/repos/owner/example":
                yield io.BytesIO(json.dumps({"id": 4242, "html_url": GITHUB}).encode())
                return
            requested.append(url)
            if "/releases/tags/" in path:
                tag = path.split("/releases/tags/", 1)[1]
                found = [row for row in rows if row["tag_name"] == unquote(tag)]
                yield io.BytesIO(json.dumps(found[0] if found else {}).encode())
                return
            yield io.BytesIO(json.dumps(page_of(rows, url)).encode())

        plan = self.flow.prepare(GITHUB, path=self.archive("1"))
        with patch.object(publishers, "fetch", side_effect=fetch), \
                patch.object(self.flow, "prepare", return_value=plan) as prepare:
            result = self.flow.prepare_collection(recipe, [0], shared_versions=shared_versions)
        self.assertFalse(self.library.read()["packages"], "collection preparation never installs")
        asset = prepare.call_args.kwargs["asset"] if prepare.called else None
        return result, asset, requested

    def test_a_higher_version_on_page_two_is_prepared(self):
        rows = [release("v1.9")] + [notes(n) for n in range(99)] + [release("v2.1")]
        result, asset, requested = self.run_import(rows)
        self.assertEqual(asset and asset["version"], "v2.1", result)
        self.assertEqual(len(result["plans"]), 1)
        self.assertEqual([parse_qs(urlsplit(url).query)["page"] for url in requested], [["1"], ["2"]])

    def test_the_highest_version_wins_over_the_newest_created(self):
        result, asset, requested = self.run_import([release("v1.9.9"), release("v2.1.0")])
        self.assertEqual(asset and asset["version"], "v2.1.0", result)
        self.assertEqual(len(requested), 1)
        # Bundle tags rank part by part; one row above the others in every part is chosen.
        result, asset, _ = self.run_import([release("bundle/1.2+3.4"), release("bundle/1.3+3.4"), release("bundle/1.1+3.3")])
        self.assertEqual(asset and asset["version"], "bundle/1.3+3.4", result)

    def test_an_order_that_cannot_be_established_adds_nothing(self):
        for rows in ([release("nightly"), release("v2.1.0")],  # The newest-created row has no version number.
                     [release("bundle/1.2+3.4"), release("bundle/1.3+3.3")]):  # Each is higher in one part.
            with self.subTest(rows[0]["tag_name"]):
                result, asset, _ = self.run_import(rows)
                self.assertIsNone(asset, result)
                self.assertEqual(result["plans"], [])
                self.assertRegex(result["attention"][0]["reason"], "Choose the release")

    def test_the_order_rule_refuses_with_ambiguous_identity(self):
        from portable_steward.publishers import highest_version
        # APP-I2 fixup 1: any row with no rank leaves the order unknown too (test_app_i2_release_order).
        for versions in (["nightly", "v2.1.0"], ["bundle/1.2+3.4", "bundle/1.3+3.3"],
                         ["v2.0", "nightly-9999", "v1.0"], ["nightly-2", "nightly-1"]):
            with self.subTest(versions), self.assertRaises(StewardError) as refused:
                highest_version([{"version": version} for version in versions])
            self.assertEqual(refused.exception.issue_kind, "ambiguous_identity")

    def test_a_full_last_page_refuses(self):
        rows = [release("v1.9")] + [notes(n) for n in range(600)]
        result, asset, requested = self.run_import(rows)
        self.assertIsNone(asset, result)
        self.assertEqual(result["plans"], [])
        self.assertRegex(result["attention"][0]["reason"], "import its ZIP")
        self.assertEqual(len(requested), 5)

    def test_exact_requests_are_unchanged(self):
        rows = [release("v1.9.0")] + [notes(n) for n in range(99)] + [release("v2.1.0")]
        recipe = {"format": FORMAT, "schema_version": 2, "name": "Shared", "game": "wow-forever",
                  "addons": [{"name": "example", "url": f"{GITHUB}/releases/tag/v1.9.0", "channel": "stable"}]}
        # An exact tag link: one tag lookup, that release, never the higher one.
        result, asset, requested = self.run_import(rows, json.dumps(recipe))
        self.assertEqual((asset and asset["version"], len(requested)), ("v1.9.0", 1), result)
        self.assertIn("/releases/tags/v1.9.0", requested[0])
        # An exact ZIP link.
        exact_zip = dict(recipe, addons=[dict(recipe["addons"][0], url=f"{GITHUB}/releases/download/v1.9.0/Example-1.9.0.zip")])
        result, asset, requested = self.run_import(rows, json.dumps(exact_zip))
        self.assertEqual((asset and asset["name"], len(requested)), ("Example-1.9.0.zip", 1), result)
        # A shared exact release of the recorded family, with and without its release link: one request.
        shared = dict(recipe, addons=[{"name": "example", "url": GITHUB, "channel": "stable", "shared_version": "v1.9.0",
                                       "family": "example-{version}.zip",
                                       "release_url": f"{GITHUB}/releases/tag/v1.9.0"}])
        result, asset, requested = self.run_import(rows, json.dumps(shared), shared_versions=True)
        self.assertEqual((asset and asset["version"], len(requested)), ("v1.9.0", 1), result)
        by_version = dict(recipe, addons=[{"name": "example", "url": GITHUB, "channel": "stable",
                                           "shared_version": "v1.9.0", "family": "example-{version}.zip"}])
        result, asset, requested = self.run_import(rows, json.dumps(by_version), shared_versions=True)
        self.assertEqual((asset and asset["version"], len(requested)), ("v1.9.0", 1), result)

    def test_a_pasted_link_list_is_still_one_page(self):
        from portable_steward import publishers
        rows = [release("v1.9")] + [notes(n) for n in range(99)] + [release("v2.1")]
        requested = []

        @contextmanager
        def fetch(url, hosts, **headers):
            if urlsplit(url).path != "/repos/owner/example":
                requested.append(url)
            yield io.BytesIO(json.dumps(page_of(rows, url) if "/releases" in url
                                        else {"id": 4242, "html_url": GITHUB}).encode())

        with patch.object(publishers, "fetch", side_effect=fetch):
            result = self.flow.resolve(GITHUB)
        self.assertEqual(len(requested), 1)
        self.assertEqual([row["version"] for row in result["releases"]], ["v1.9"])


if __name__ == "__main__":
    unittest.main()
