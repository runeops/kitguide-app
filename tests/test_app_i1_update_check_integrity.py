"""APP-I1: the update check fails closed on unordered or malformed GitHub release lists.

Hard rule 10: unknown is never shown as fine. GitHub lists releases by creation date, not by version,
so a maintenance release cut after a higher one comes first; the check must never call the addon
"Current" (or offer a lower version) because of that order. A release list that parses but has the
wrong shape makes only that publisher "Check unavailable"; every other addon is still checked.

Publisher HTTP is mocked at the transport (`publishers.fetch`): no network.
"""
import http.client
import io
import itertools
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, unquote, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from portable_steward.publishers import check_updates, ranks_above, release_rank, releases

SPOKEN, OTHER = "https://github.com/example/Spoken", "https://github.com/example/Other"


def release(source, tag, name, asset_id, *, prerelease=False):
    return {"tag_name": tag, "draft": False, "prerelease": prerelease, "html_url": f"{source}/releases/tag/{tag}",
            "body": "", "published_at": "2026-11-01T00:00:00Z",
            "assets": [{"id": asset_id, "name": name, "size": 1024, "state": "uploaded",
                        "digest": "sha256:" + "ab" * 32,
                        "browser_download_url": f"{source}/releases/download/{tag}/{name}"}]}


def spoken(tag, asset_id, **options):
    return release(SPOKEN, tag, f"Spoken-{tag}.zip", asset_id, **options)


def other(tag, asset_id):
    return release(OTHER, tag, f"Other-{tag}.zip", asset_id)


def recorded(version, asset_id):
    """A package installed from a publisher release, with that asset recorded."""
    return {"source": SPOKEN, "version": version.removeprefix("v"), "folders": {"Spoken": "x"},
            "asset": {"id": asset_id, "name": f"Spoken-{version}.zip", "version": version, "beta": False}}


def adopted(version):
    """Files adopted unchanged: only the installed metadata version and the owned folder are known."""
    return {"source": SPOKEN, "version": version, "folders": {"Spoken": "x"}}


class Pages(tuple):
    """A release list GitHub serves page by page: page N is item N - 1; every later page is empty."""


class GitHub:
    """api.github.com release lists (and repository metadata and tag lookups), answered in exactly the
    order and shape given. A plain list is page 1 (later pages are empty); `Pages` serves each page.
    A `bytes` answer is sent as is. Every request is recorded in `requests`."""

    def __init__(self, lists, repos=None, tags=None):
        self.lists, self.repos, self.tags, self.requests = lists, repos or {}, tags or {}, []

    def fetch(self, url, hosts, **headers):
        parts = urlsplit(url)
        assert parts.netloc == "api.github.com" and parts.netloc in hosts, url
        self.requests.append(url)
        path = parts.path.split("/")
        address = f"https://github.com/{path[2]}/{path[3]}"
        if path[4:] == []:
            body = self.repos[address]
        elif path[4:6] == ["releases", "tags"]:
            body = self.tags[address][unquote(path[6])]
        else:
            assert path[4:] == ["releases"], url
            query = parse_qs(parts.query)
            assert query["per_page"] == ["100"], url
            page, pages = int(query["page"][0]), self.lists[address]
            pages = pages if isinstance(pages, Pages) else Pages([pages])
            body = pages[page - 1] if page <= len(pages) else []
        return io.BytesIO(body if isinstance(body, bytes) else json.dumps(body).encode())

    def pages(self, address):
        """The release-list pages requested for `address`, in request order."""
        repo = address.removeprefix("https://github.com/")
        return [int(parse_qs(urlsplit(url).query)["page"][0]) for url in self.requests
                if url.startswith(f"https://api.github.com/repos/{repo}/releases?")]


def check(packages, lists, repos=None):
    return paged(packages, lists, repos)[0]


def paged(packages, lists, repos=None):
    """The check's results and the mock GitHub that answered it (for its request log)."""
    github = GitHub(lists, repos)
    with patch("portable_steward.publishers.fetch", side_effect=github.fetch):
        return check_updates(packages), github


class UnorderedReleaseList(unittest.TestCase):
    """A maintenance release listed before a higher one is never read as the newest version."""

    MAINTENANCE_FIRST = [spoken("v1.9.9", 199), spoken("v2.1.0", 210), spoken("v2.0.0", 200)]

    def assert_needs_choice(self, result):
        self.assertNotEqual(result["state"], "Current")
        self.assertEqual((result["state"], result["candidate"]), ("Choose manually", None))
        self.assertEqual(result["issue_kind"], "ambiguous_identity")
        self.assertIn("choose", result["reason"].casefold())

    def test_recorded_asset_is_not_current_while_a_higher_version_is_listed(self):
        result = check({"spoken": recorded("v2.0.0", 200)}, {SPOKEN: self.MAINTENANCE_FIRST})["spoken"]
        self.assert_needs_choice(result)

    def test_recorded_asset_id_on_the_first_row_is_not_current_while_a_higher_version_is_listed(self):
        rows = [spoken("v1.9.9", 199), spoken("v2.1.0", 210)]
        result = check({"spoken": recorded("v1.9.9", 199)}, {SPOKEN: rows})["spoken"]
        self.assert_needs_choice(result)

    def test_adopted_files_are_not_current_while_a_higher_version_is_listed(self):
        result = check({"spoken": adopted("2.0.0")}, {SPOKEN: self.MAINTENANCE_FIRST})["spoken"]
        self.assert_needs_choice(result)

    def test_adopted_metadata_matching_the_first_row_is_not_current_while_a_higher_version_is_listed(self):
        result = check({"spoken": adopted("1.9.9")}, {SPOKEN: self.MAINTENANCE_FIRST})["spoken"]
        self.assert_needs_choice(result)

    def test_a_lower_version_is_never_offered_while_a_higher_one_is_listed(self):
        result = check({"spoken": recorded("v1.0.0", 100)}, {SPOKEN: self.MAINTENANCE_FIRST})["spoken"]
        self.assert_needs_choice(result)


class OrderedOrUnparseableReleaseList(unittest.TestCase):
    """Existing verdicts stay as they were when the order is right or cannot be judged."""

    ORDERED = [spoken("v2.1.0", 210), spoken("v2.0.0", 200), spoken("v1.9.9", 199)]

    def test_an_ordered_list_still_offers_the_newest_release(self):
        result = check({"spoken": recorded("v2.0.0", 200)}, {SPOKEN: self.ORDERED})["spoken"]
        self.assertEqual((result["state"], result["candidate"]["id"]), ("Available", 210))

    def test_an_ordered_list_still_reports_current(self):
        for package in (recorded("v2.1.0", 210), adopted("2.1.0")):
            with self.subTest(package=package):
                result = check({"spoken": package}, {SPOKEN: self.ORDERED})["spoken"]
                self.assertEqual((result["state"], result["candidate"]), ("Current", None))

    def test_a_row_whose_version_does_not_parse_does_not_refuse_the_check(self):
        rows = [spoken("v2.1.0", 210), spoken("nightly-9999", 999), spoken("v2.0.0", 200)]
        result = check({"spoken": recorded("v2.0.0", 200)}, {SPOKEN: rows})["spoken"]
        self.assertEqual((result["state"], result["candidate"]["id"]), ("Available", 210))
        result = check({"spoken": recorded("v2.1.0", 210)}, {SPOKEN: rows})["spoken"]
        self.assertEqual((result["state"], result["candidate"]), ("Current", None))

    def test_a_higher_version_of_another_family_does_not_refuse_the_check(self):
        rows = [spoken("v2.0.0", 200), release(SPOKEN, "v3.0.0", "SpokenAudioEnglish-v3.0.0.zip", 300)]
        result = check({"spoken": recorded("v2.0.0", 200)}, {SPOKEN: rows})["spoken"]
        self.assertEqual((result["state"], result["candidate"]), ("Current", None))

    def test_a_higher_prerelease_outside_the_channel_does_not_refuse_the_check(self):
        rows = [spoken("v2.0.0", 200), spoken("v3.0.0", 300, prerelease=True)]
        result = check({"spoken": recorded("v2.0.0", 200)}, {SPOKEN: rows})["spoken"]
        self.assertEqual((result["state"], result["candidate"]), ("Current", None))


def tagged(tag, asset_id, *, prerelease=False):
    """A Spoken release under any tag form (`spoken/v2.1.0`, `v2.1.0-forever`, `1.2+3.4`, `nightly`)."""
    return release(SPOKEN, tag, f"Spoken-{tag.rsplit('/', 1)[-1]}.zip", asset_id, prerelease=prerelease)


def recorded_tag(tag, asset_id, *, beta=False):
    """A package installed from the release `tag`, with its asset recorded (and its channel)."""
    return {"source": SPOKEN, "version": tag.rsplit("/", 1)[-1].removeprefix("v"), "folders": {"Spoken": "x"},
            "include_beta": beta, "asset": {"id": asset_id, "name": f"Spoken-{tag.rsplit('/', 1)[-1]}.zip",
                                            "version": tag, "beta": beta}}


def adopted_tag(tag):
    """Files adopted unchanged whose metadata reports `tag`'s version; a bundle reports each module's."""
    version = tag.rsplit("/", 1)[-1].removeprefix("v")
    package = adopted(version)
    if "+" in version:
        package.update(version=version.split("+")[0],
                       module_versions=dict(zip(("Spoken", "SpokenDB"), version.split("+"))))
    return package


class RankedReleaseList(unittest.TestCase):
    """The order check also covers tags that are not a bare version: a path prefix (`spoken/v2.1.0`), a
    suffix (`v2.1.0-forever`, `v2.2.0-beta1`), a bundle (`1.2+3.4`) and a tag with no number (`nightly`).
    Each tag's leading numbers rank it, only to refuse a verdict: a listed row of the family that ranks
    higher than the first row, or a first row with no rank among ranked rows, means the user chooses."""

    def assert_needs_choice(self, result):
        self.assertEqual((result["state"], result["candidate"]), ("Choose manually", None), result["reason"])
        self.assertEqual(result["issue_kind"], "ambiguous_identity")
        self.assertIn("choose", result["reason"].casefold())

    def assert_verdict(self, result, state, candidate=None):
        self.assertEqual((result["state"], result["candidate"] and result["candidate"]["id"]), (state, candidate),
                         result["reason"])

    def test_a_first_tag_without_a_number_is_not_current_while_numbered_releases_are_listed(self):
        rows = [tagged("nightly", 900), tagged("v2.1.0", 210), tagged("v2.0.0", 200)]
        for package in (recorded_tag("nightly", 900), adopted("nightly")):
            with self.subTest(package=package):
                self.assert_needs_choice(check({"spoken": package}, {SPOKEN: rows})["spoken"])

    def test_suffixed_tags_are_ranked_by_their_numbers(self):
        rows = [tagged("v1.9.9-forever", 199), tagged("v2.1.0-forever", 210), tagged("v2.0.0-forever", 200)]
        # The first row is not Current, and the highest is never offered the lower first row.
        for package in (recorded_tag("v1.9.9-forever", 199), recorded_tag("v2.1.0-forever", 210)):
            with self.subTest(package=package):
                self.assert_needs_choice(check({"spoken": package}, {SPOKEN: rows})["spoken"])

    def test_prefixed_tags_are_ranked_by_their_last_path_segment(self):
        rows = [tagged("spoken/v1.9.9", 199), tagged("spoken/v2.1.0", 210), tagged("spoken/v2.0.0", 200)]
        for package in (recorded_tag("spoken/v1.9.9", 199), adopted("1.9.9"), recorded_tag("spoken/v2.1.0", 210)):
            with self.subTest(package=package):
                self.assert_needs_choice(check({"spoken": package}, {SPOKEN: rows})["spoken"])

    def test_a_higher_beta_listed_after_a_hotfix_is_not_missed_on_the_beta_channel(self):
        rows = [tagged("v2.1.1", 211), tagged("v2.2.0-beta1", 220, prerelease=True), tagged("v2.1.0", 210)]
        result = check({"spoken": recorded_tag("v2.1.1", 211, beta=True)}, {SPOKEN: rows})["spoken"]
        self.assert_needs_choice(result)
        self.assertIn("v2.2.0-beta1", result["reason"])

    def test_a_bundle_with_a_higher_part_listed_later_is_not_current(self):
        rows = [tagged("1.2+3.4", 12), tagged("1.3+3.5", 13)]
        self.assert_needs_choice(check({"spoken": adopted_tag("1.2+3.4")}, {SPOKEN: rows})["spoken"])

    def test_the_newest_beta_on_the_beta_channel_stays_current(self):
        rows = [tagged("v2.2.0-beta1", 220, prerelease=True), tagged("v2.1.0", 210), tagged("v2.0.0", 200)]
        self.assert_verdict(check({"spoken": recorded_tag("v2.2.0-beta1", 220, beta=True)}, {SPOKEN: rows})["spoken"],
                            "Current")
        self.assert_verdict(check({"spoken": recorded_tag("v2.1.0", 210, beta=True)}, {SPOKEN: rows})["spoken"],
                            "Available", 220)

    def test_ordered_prefixed_suffixed_and_bundle_lists_keep_their_verdicts(self):
        for top, lower in (("spoken/v2.1.0", "spoken/v2.0.0"), ("v2.1.0-forever", "v2.0.0-forever"), ("1.3+3.5", "1.2+3.4")):
            rows = [tagged(top, 2), tagged(lower, 1)]
            with self.subTest(rows=[top, lower]):
                for package, verdict in ((recorded_tag(top, 2), ("Current",)), (adopted_tag(top), ("Current",)),
                                         (recorded_tag(lower, 1), ("Available", 2)), (adopted_tag(lower), ("Available", 2))):
                    if "+" in top and "asset" in package:
                        continue  # A bundle is checked by its adopted module versions.
                    with self.subTest(package=package):
                        self.assert_verdict(check({"spoken": package}, {SPOKEN: rows})["spoken"], *verdict)

    def test_every_order_of_a_family_gives_the_ordered_verdict_or_a_choice(self):
        # Ordered highest first. Installed anything but the highest, no order reads Current; installed the
        # highest, an order reads Current or asks; no order ever offers a row other than the highest.
        families = [["v2.1.0", "v2.0.0", "v1.9.9", "v1.0.0"], ["spoken/v2.1.0", "spoken/v2.0.0", "spoken/v1.9.9"],
                    ["v2.1.0-forever", "v2.0.0-forever", "v1.9.9-forever"], ["v2.1.0", "v2.0.0", "nightly"],
                    ["1.3+3.5", "1.2+3.5", "1.2+3.4"], ["v2026120201", "v2026120101", "v2026110101"]]
        for tags in families:
            ordered = [tagged(tag, 10 + n) for n, tag in enumerate(tags)]
            packages = [(adopted_tag(tag), n == 0) for n, tag in enumerate(tags)]
            if "+" not in tags[0]:  # A bundle is checked by its adopted module versions.
                packages += [(recorded_tag(tag, 10 + n), n == 0) for n, tag in enumerate(tags)]
            for package, highest in packages:
                expected = ("Current", None) if highest else ("Available", 10)
                with self.subTest(tags=tags, package=package):
                    result = check({"spoken": package}, {SPOKEN: ordered})["spoken"]
                    self.assertEqual((result["state"], result["candidate"] and result["candidate"]["id"]), expected)
                for order in itertools.permutations(ordered):
                    with self.subTest(tags=[row["tag_name"] for row in order], package=package):
                        result = check({"spoken": package}, {SPOKEN: list(order)})["spoken"]
                        outcome = (result["state"], result["candidate"] and result["candidate"]["id"])
                        self.assertIn(outcome, (expected, ("Choose manually", None)), result["reason"])


class LongNumberReleaseList(unittest.TestCase):
    """review-4: a date-style tag (`v2026120101`) has a number of more than nine digits. Every digit run
    in a tag within the length bound ranks, so a higher date tag listed later is not missed."""

    def assert_verdict(self, result, state, candidate=None):
        self.assertEqual((result["state"], result["candidate"] and result["candidate"]["id"]), (state, candidate),
                         result["reason"])

    def test_a_higher_date_tag_listed_after_the_installed_one_is_not_current(self):
        rows = [tagged("v2026120101", 1), tagged("v2026120201", 2)]
        for package in (recorded_tag("v2026120101", 1), adopted_tag("v2026120101")):
            with self.subTest(package=package):
                result = check({"spoken": package}, {SPOKEN: rows})["spoken"]
                self.assert_verdict(result, "Choose manually")
                self.assertEqual(result["issue_kind"], "ambiguous_identity")
                self.assertIn("v2026120201", result["reason"])

    def test_the_highest_date_tag_listed_second_is_not_offered_the_lower_first_row(self):
        rows = [tagged("v2026120101", 1), tagged("v2026120201", 2)]
        for package in (recorded_tag("v2026120201", 2), adopted_tag("v2026120201")):
            with self.subTest(package=package):
                result = check({"spoken": package}, {SPOKEN: rows})["spoken"]
                self.assertNotEqual(result["state"], "Current")
                self.assert_verdict(result, "Choose manually")

    def test_an_ordered_date_tag_list_keeps_its_verdicts(self):
        rows = [tagged("v2026120201", 2), tagged("v2026120101", 1)]
        for package, verdict in ((recorded_tag("v2026120201", 2), ("Current",)), (adopted_tag("v2026120201"), ("Current",)),
                                 (recorded_tag("v2026120101", 1), ("Available", 2))):
            with self.subTest(package=package):
                self.assert_verdict(check({"spoken": package}, {SPOKEN: rows})["spoken"], *verdict)

    def test_a_tag_of_the_longest_readable_length_ranks(self):
        for tag in ("9" * 200, "v" + "9" * 199, "v" + "1" * 99 + "." + "2" * 99):
            with self.subTest(tag=tag[:8]):
                self.assertEqual(len(tag), 200)
                rank = release_rank(tag)
                self.assertIsNotNone(rank)
                self.assertEqual(rank[0][0], int(tag.removeprefix("v").split(".")[0]))
        rows = [tagged("v" + "9" * 199, 2), tagged("v" + "9" * 198, 1)]
        self.assert_verdict(check({"spoken": recorded_tag("v" + "9" * 199, 2)}, {SPOKEN: rows})["spoken"], "Current")
        self.assert_verdict(check({"spoken": recorded_tag("v" + "9" * 199, 2)}, {SPOKEN: rows[::-1]})["spoken"],
                            "Choose manually")

    def test_equal_long_numbers_rank_equal(self):
        tag = "v" + "7" * 150 + ".1"
        self.assertEqual(release_rank(tag), release_rank(tag + "-forever"))
        self.assertFalse(ranks_above(release_rank(tag), release_rank(tag + "-forever")))
        self.assertTrue(ranks_above(release_rank("v" + "7" * 150 + ".2"), release_rank(tag)))

    def test_any_string_is_ranked_without_raising(self):
        # Callers bound tags, but the rank itself never hands int() thousands of digits.
        for tag in ("v" + "9" * 5000, "9" * 100_000, "v1." + "2" * 5000, "spoken/v" + "9" * 5000 + "+1.0"):
            with self.subTest(tag=tag[:10]):
                self.assertIsNone(release_rank(tag))


# Every field the GitHub release-list path reads, with the JSON types GitHub sends for it. Written out
# here from GitHub's release schema, not imported, so the table checks the code rather than restating it.
RELEASE_FIELDS = {"draft": {"boolean"}, "prerelease": {"boolean"}, "tag_name": {"string"}, "assets": {"list"},
                  "html_url": {"string", "null"}, "published_at": {"string", "null"}, "body": {"string", "null"}}
ASSET_FIELDS = {"id": {"integer"}, "name": {"string"}, "browser_download_url": {"string"}, "size": {"integer"},
                "state": {"string"}, "digest": {"string", "null"}}
# One or more values of every JSON type, falsy ones included (`0`, `""`, `false`, `[]`, `{}`).
JSON_VALUES = [("null", None), ("integer", 0), ("integer", 7), ("float", 1.5), ("string", ""), ("string", "x"),
               ("boolean", True), ("boolean", False), ("list", []), ("list", ["x"]), ("object", {}), ("object", {"x": 1})]
MISSING = object()


def wrong_values(allowed):
    """Every JSON value whose type is not allowed (a float is not an integer), and absence when the field is required."""
    values = [(f"{kind} {json.dumps(value)}", value) for kind, value in JSON_VALUES if kind not in allowed]
    return values + ([("missing", MISSING)] if "null" not in allowed else [])


def with_field(row, field, value, *, asset=False):
    row = json.loads(json.dumps(row))
    target = row["assets"][0] if asset else row
    if value is MISSING:
        del target[field]
    else:
        target[field] = value
    return row


def malformed():
    """Release lists that parse as JSON but are not GitHub's release shape, by label.

    Each wrong field is placed on the release the check reads (alone in the list) and on a draft release
    listed beside a valid one, since every release is checked before any is used or skipped.
    """
    good, draft = spoken("v2.1.0", 210), spoken("v2.2.0", 220)
    draft["draft"] = True
    cases = {f"release list is {label}": value for label, value in wrong_values({"list"}) if value is not MISSING}
    cases.update({f"release is {label}": [value] for label, value in wrong_values({"object"}) if value is not MISSING})
    cases.update({f"asset is {label}": [with_field(good, "assets", [value])]
                  for label, value in wrong_values({"object"}) if value is not MISSING})
    for fields, asset in ((RELEASE_FIELDS, False), (ASSET_FIELDS, True)):
        for field, allowed in fields.items():
            for label, value in wrong_values(allowed):
                name = f"{'asset' if asset else 'release'} {field} is {label}"
                cases[f"{name} (read release)"] = [with_field(good, field, value, asset=asset)]
                cases[f"{name} (skipped draft)"] = [good, with_field(draft, field, value, asset=asset)]
    return cases


OTHERS = [other("v1.1.0", 11), other("v1.0.0", 10)]
PACKAGES = {"spoken": recorded("v2.0.0", 200),
            "other": {"source": OTHER, "version": "1.0.0", "folders": {"Other": "x"},
                      "asset": {"id": 10, "name": "Other-v1.0.0.zip", "version": "v1.0.0", "beta": False}}}


class MalformedReleaseList(unittest.TestCase):
    """One publisher's malformed list makes only that source unavailable; other addons are still checked."""

    def assert_only_spoken_unavailable(self, lists, repos=None, packages=PACKAGES):
        try:
            results = check(packages, lists, repos)
        except Exception as error:
            self.fail(f"one malformed publisher answer aborted the whole check: {error!r}")
        spoken_result = results["spoken"]
        self.assertEqual((spoken_result["state"], spoken_result["candidate"]), ("Check unavailable", None))
        self.assertTrue(spoken_result["reason"])
        self.assertEqual((results["other"]["state"], results["other"]["candidate"]["id"]), ("Available", 11))

    def test_every_malformed_list_is_check_unavailable_and_other_sources_still_get_verdicts(self):
        cases = malformed()
        for field in [*RELEASE_FIELDS, *ASSET_FIELDS]:
            self.assertTrue(any(f" {field} is " in label for label in cases), field)
        self.assertIn("release body is integer 7 (read release)", cases)  # review-1: a numeric body
        for label, rows in cases.items():
            with self.subTest(label):
                self.assert_only_spoken_unavailable({SPOKEN: rows, OTHER: OTHERS})

    def test_a_release_list_nested_too_deeply_to_parse_is_check_unavailable(self):
        deep = b"[" * 100_000 + b"]" * 100_000
        self.assert_only_spoken_unavailable({SPOKEN: deep, OTHER: OTHERS})

    def test_repository_metadata_nested_too_deeply_to_parse_is_check_unavailable(self):
        identity = {"provider": "github", "project_id": 42, "url": SPOKEN, "aliases": []}
        packages = {**PACKAGES, "spoken": {**PACKAGES["spoken"], "provider_identity": identity}}
        deep = b"[" * 100_000 + b"]" * 100_000
        self.assert_only_spoken_unavailable({SPOKEN: [spoken("v2.1.0", 210)], OTHER: OTHERS},
                                            {SPOKEN: deep}, packages)

    def test_a_family_tag_too_long_to_be_a_version_is_check_unavailable(self):
        # Fable: thousands of digits make int() raise outside the per-source handler.
        huge = spoken("v" + "9" * 5000, 999)
        for rows in ([spoken("v2.1.0", 210), huge], [huge, spoken("v2.1.0", 210)]):
            with self.subTest(first=rows[0]["tag_name"][:8]):
                self.assert_only_spoken_unavailable({SPOKEN: rows, OTHER: OTHERS})

    def test_a_long_tag_within_the_bound_is_read(self):
        tag = "v2.1.0-" + "x" * 193
        self.assertEqual(len(tag), 200)
        results = check(PACKAGES, {SPOKEN: [spoken(tag, 210), spoken("v2.0.0", 200)], OTHER: OTHERS})
        self.assertEqual((results["spoken"]["state"], results["spoken"]["candidate"]["id"]), ("Available", 210))

    def test_a_broken_http_answer_is_check_unavailable(self):
        # http.client errors (a body cut short, an unreadable status line) are not OSError.
        class CutShort(io.BytesIO):
            def read(self, *size):
                raise http.client.IncompleteRead(b"[", 100)

        def cut_short(url, hosts, **headers):
            return CutShort()

        def bad_status(url, hosts, **headers):
            raise http.client.BadStatusLine("HTTP/9 ???")

        for label, broken in (("IncompleteRead", cut_short), ("BadStatusLine", bad_status)):
            github = GitHub({OTHER: OTHERS})
            fetch = lambda url, hosts, **headers: (broken if "/Spoken/" in url else github.fetch)(url, hosts, **headers)
            with self.subTest(label), patch("portable_steward.publishers.fetch", side_effect=fetch):
                try:
                    results = check_updates(PACKAGES)
                except Exception as error:
                    self.fail(f"one broken publisher answer aborted the whole check: {error!r}")
                self.assertEqual((results["spoken"]["state"], results["spoken"]["candidate"]), ("Check unavailable", None))
                self.assertTrue(results["spoken"]["reason"])
                self.assertEqual((results["other"]["state"], results["other"]["candidate"]["id"]), ("Available", 11))


class ValidReleaseListWithOptionalFields(unittest.TestCase):
    """Optional fields (html_url, published_at, body, digest) may be null or missing; the check is normal."""

    def test_optional_fields_null_or_missing_still_check_normally(self):
        def without_optional(row, value):
            for field, asset in (("html_url", False), ("published_at", False), ("body", False), ("digest", True)):
                row = with_field(row, field, value, asset=asset)
            return row

        for value in (None, MISSING):
            rows = [without_optional(spoken("v2.1.0", 210), value), without_optional(spoken("v2.0.0", 200), value)]
            with self.subTest("null" if value is None else "missing"):
                results = check(PACKAGES, {SPOKEN: rows, OTHER: OTHERS})
                candidate = results["spoken"]["candidate"]
                self.assertEqual((results["spoken"]["state"], candidate["id"]), ("Available", 210))
                self.assertEqual((candidate["notes"], candidate["sha256"], candidate["published"]), ("", None, None))
                self.assertEqual(candidate["changelog_url"], None if value is None else SPOKEN + "/releases")
                self.assertEqual((results["other"]["state"], results["other"]["candidate"]["id"]), ("Available", 11))
                current = check({"spoken": recorded("v2.1.0", 210)}, {SPOKEN: rows})["spoken"]
                self.assertEqual((current["state"], current["candidate"]), ("Current", None))


def extras(count, start=0, *, draft=False, prerelease=False):
    """`count` releases of another family (`Extras-*.zip`) in the Spoken repository."""
    rows = [release(SPOKEN, f"v0.0.{n}", f"Extras-v0.0.{n}.zip", 5000 + n, prerelease=prerelease)
            for n in range(start, start + count)]
    for row in rows:
        row["draft"] = draft
    return rows


TOO_MANY = "more releases than can be checked automatically"


class PagedReleaseList(unittest.TestCase):
    """GitHub lists releases by creation date, 100 per page. The update check reads every page until a
    short one (drafts and prereleases count toward a full page), so a higher version created earlier
    and listed on a later page is never missed. Finding the addon's family on a full page does not end
    the search. A fifth page that is still full means the check cannot rule out a newer release."""

    def assert_listed(self, github, pages):
        self.assertEqual(github.pages(SPOKEN), pages)

    def assert_needs_choice_naming(self, result, version):
        self.assertNotEqual(result["state"], "Current")
        self.assertEqual((result["state"], result["candidate"]), ("Choose manually", None))
        self.assertEqual(result["issue_kind"], "ambiguous_identity")
        self.assertIn(version, result["reason"])

    def test_a_higher_version_on_page_two_is_not_missed_behind_a_newer_lower_one(self):
        # (a) Page 1: v1.9.9 (created after v2.1.0) and 99 releases of another family. Page 2: v2.1.0.
        pages = Pages([[spoken("v1.9.9", 199)] + extras(99), [spoken("v2.1.0", 210), spoken("v2.0.0", 200)]])
        for package in (recorded("v2.0.0", 200), adopted("2.0.0")):
            with self.subTest(package=package):
                results, github = paged({"spoken": package}, {SPOKEN: pages})
                self.assert_listed(github, [1, 2])
                self.assert_needs_choice_naming(results["spoken"], "v2.1.0")

    def test_a_higher_version_on_page_two_is_seen_when_page_one_lists_the_installed_one(self):
        # (b) The installed version is the family's only row on page 1; v2.1.0 was created earlier.
        pages = Pages([[spoken("v2.0.0", 200)] + extras(99), [spoken("v2.1.0", 210)]])
        for package in (recorded("v2.0.0", 200), adopted("2.0.0")):
            with self.subTest(package=package):
                results, github = paged({"spoken": package}, {SPOKEN: pages})
                self.assert_listed(github, [1, 2])
                self.assert_needs_choice_naming(results["spoken"], "v2.1.0")

    def test_a_full_page_then_an_empty_page_gives_the_normal_verdict(self):
        # (c) Drafts and prereleases count toward a full page even though they are skipped.
        family = [spoken("v2.1.0", 210), spoken("v2.0.0", 200)]
        for label, filler in (("releases", extras(98)),
                              ("drafts and prereleases", extras(49, draft=True) + extras(49, 49, prerelease=True))):
            with self.subTest(label):
                pages = Pages([family + filler, []])
                results, github = paged({"spoken": recorded("v2.0.0", 200)}, {SPOKEN: pages})
                self.assert_listed(github, [1, 2])
                self.assertEqual((results["spoken"]["state"], results["spoken"]["candidate"]["id"]), ("Available", 210))
                results, github = paged({"spoken": recorded("v2.1.0", 210)}, {SPOKEN: pages})
                self.assert_listed(github, [1, 2])
                self.assertEqual((results["spoken"]["state"], results["spoken"]["candidate"]), ("Current", None))

    def test_a_short_page_is_the_last_one_requested(self):
        # (d) 99 rows: GitHub has nothing more, so page 2 (which would offer v9.0.0) is never requested.
        pages = Pages([[spoken("v2.1.0", 210), spoken("v2.0.0", 200)] + extras(97), [spoken("v9.0.0", 900)]])
        results, github = paged({"spoken": recorded("v2.0.0", 200)}, {SPOKEN: pages})
        self.assert_listed(github, [1])
        self.assertEqual((results["spoken"]["state"], results["spoken"]["candidate"]["id"]), ("Available", 210))

    def test_a_fifth_full_page_makes_only_that_source_check_unavailable(self):
        # (e) Five full pages: a sixth could hold a higher version, so this source has no verdict.
        pages = Pages([[spoken("v2.1.0", 210)] + extras(99)] + [extras(100, 100 * n) for n in range(1, 5)])
        for package in (recorded("v2.1.0", 210), adopted("2.1.0"), recorded("v2.0.0", 200)):
            with self.subTest(package=package):
                results, github = paged({"spoken": package, "other": PACKAGES["other"]}, {SPOKEN: pages, OTHER: OTHERS})
                self.assert_listed(github, [1, 2, 3, 4, 5])
                self.assertEqual((results["spoken"]["state"], results["spoken"]["candidate"]), ("Check unavailable", None))
                self.assertIn(TOO_MANY, results["spoken"]["reason"])
                self.assertEqual((results["other"]["state"], results["other"]["candidate"]["id"]), ("Available", 11))

    def test_a_malformed_release_on_page_two_is_check_unavailable(self):
        # (f) Every page has the same shape check as page 1.
        pages = Pages([[spoken("v2.1.0", 210)] + extras(99), [with_field(spoken("v1.0.0", 100), "tag_name", 7)]])
        results, github = paged({"spoken": recorded("v2.1.0", 210), "other": PACKAGES["other"]},
                                {SPOKEN: pages, OTHER: OTHERS})
        self.assert_listed(github, [1, 2])
        self.assertEqual((results["spoken"]["state"], results["spoken"]["candidate"]), ("Check unavailable", None))
        self.assertEqual(results["spoken"]["reason"], "GitHub returned an unexpected release list.")
        self.assertEqual((results["other"]["state"], results["other"]["candidate"]["id"]), ("Available", 11))

    def test_a_tag_lookup_and_a_pasted_link_list_make_one_request(self):
        # (g) Choice lists, not verdicts: one release, or GitHub's newest page to choose from.
        repos = {SPOKEN: {"id": 42, "html_url": SPOKEN}}
        github = GitHub({SPOKEN: Pages([[spoken("v2.1.0", 210)] + extras(99), [spoken("v1.0.0", 100)]])},
                        repos, {SPOKEN: {"v2.1.0": spoken("v2.1.0", 210)}})
        with patch("portable_steward.publishers.fetch", side_effect=github.fetch):
            tagged = releases(SPOKEN, True, tag="v2.1.0")
            self.assertEqual(github.requests[1:], ["https://api.github.com/repos/example/Spoken/releases/tags/v2.1.0"])
            self.assertEqual([(row["id"], row["project_id"]) for row in tagged], [(210, 42)])
            github.requests.clear()
            listed = releases(SPOKEN)
        self.assert_listed(github, [1])
        self.assertEqual(len(github.requests), 2)  # Repository identity, then page 1 only.
        self.assertEqual([row["version"] for row in listed if row["name"].startswith("Spoken")], ["v2.1.0"])


if __name__ == "__main__":
    unittest.main()
