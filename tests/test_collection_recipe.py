"""Sharing describes publisher choices; importing never copies personal state."""
import json
import re
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from addon_files import StewardError
from collection_recipe import export, validate, preview
import test_addon_workflow as fixtures


class RecipeTests(unittest.TestCase):
    def setUp(self):
        self.packages = {
            "one": {"name": "Example", "version": "1", "source": "https://github.com/owner/example",
                    "asset": {"beta": True, "changelog_url": "https://github.com/owner/example/releases/tag/v1"},
                    "secret": "private", "folders": {"Personal": "hash"}},
            "local": {"name": "Private addon", "version": "1", "source": "Local ZIP"},
        }

    def test_export_is_public_reference_only(self):
        result = export(self.packages)
        text = json.dumps(result["recipe"])
        self.assertNotIn("private", text.lower())
        self.assertNotIn("Personal", text)
        self.assertNotIn("folders", text)
        self.assertEqual(result["omitted"], ["Private addon"])
        row, = result["recipe"]["addons"]
        self.assertEqual(row["channel"], "beta")
        self.assertTrue(row["release_url"].endswith("/v1"))

    def test_plain_links_match_installed_exact_release_sources(self):
        self.packages["one"]["source"] += "/releases/download/v1/a.zip"
        self.packages["bad"] = {"source": "https://github.com/bad", "version": "?"}
        result = preview("https://github.com/owner/example\nhttps://curseforge.com/wow/addons/other/files/123", self.packages)
        self.assertEqual((result["already_installed"], result["missing"]), (1, 1))

    def test_untrusted_recipe_cannot_supply_paths_or_other_release_owner(self):
        for field, value in (("archive", "C:/private.zip"), ("release_url", "https://github.com/other/package/releases/tag/1")):
            recipe = export(self.packages)["recipe"]
            recipe["addons"][0][field] = value
            with self.assertRaises(StewardError):
                validate(recipe)
        with self.assertRaises(StewardError):
            validate("https://github.com/owner/example\nhttps://github.com/owner/example")
        with self.assertRaises(StewardError):
            validate({"format": "addonwell-collection", "schema_version": 1, "game": "wow-forever", "addons": []})

    def test_shared_repository_keeps_independently_released_packages(self):
        source = "https://github.com/example/spoken"
        core = {"name": "Spoken", "source": source, "version": "v3.12.0", "folders": ["Spoken", "SpokenContributions"],
                "asset": {"name": "Spoken-v3.12.0.zip", "version": "v3.12.0"}}
        audio = {"name": "Spoken English Audio", "source": source, "version": "english/v1.2.0", "folders": ["SpokenAudioEnglish"],
                 "asset": {"name": "SpokenAudioEnglish-1.2.0.zip", "version": "english/v1.2.0"}}
        packages = {"core": core, "audio": audio}
        result = export(packages)
        self.assertEqual(result["recipe"]["schema_version"], 2)
        self.assertEqual([row["family"] for row in result["recipe"]["addons"]],
                         ["spoken-v{version}.zip", "spokenaudioenglish-{version}.zip"])
        self.assertNotIn("SpokenContributions", result["text"])
        self.assertEqual([row["status"] for row in preview(result["text"], {"core": core})["rows"]],
                         ["already_installed", "missing"])
        self.assertEqual(preview(result["text"], packages)["already_installed"], 2)
        self.assertEqual(preview(source, packages)["needs_review"], 1)
        self.assertEqual(preview(result["text"], {"core": core | {"asset": None}})["needs_review"], 2)

    def test_family_validation_rejects_paths_and_legacy_schema_mismatch(self):
        package = self.packages["one"]
        package["asset"].update(name="Example-1.zip", version="1")
        recipe = export(self.packages)["recipe"]
        with self.assertRaises(StewardError):
            validate(recipe | {"schema_version": 1})
        recipe["addons"][0]["family"] = "C:/private.zip"
        with self.assertRaises(StewardError):
            validate(recipe)


    def test_aw13_project_ids_are_exported_only_when_verified_for_the_exported_address(self):
        """AW-13: a recipe carries the public numeric project ID (schema 3) and keys projects by it."""
        identity = {"provider": "github", "project_id": 4242, "url": "https://github.com/owner/example", "aliases": []}
        self.packages["one"]["provider_identity"] = identity
        result = export(self.packages)
        self.assertEqual((result["recipe"]["schema_version"], result["recipe"]["addons"][0]["project_id"]), (3, 4242))
        # A record whose identity names another address (or is malformed) exports no ID.
        for broken in (identity | {"url": "https://github.com/owner/renamed"}, identity | {"project_id": "4242"}):
            self.packages["one"]["provider_identity"] = broken
            self.assertNotIn("project_id", export(self.packages)["recipe"]["addons"][0])
        # An older record at the exact current address of a known project counts as that one project.
        self.packages["one"]["provider_identity"] = identity | {"url": "https://github.com/owner/renamed",
                                                               "aliases": ["https://github.com/owner/example"]}
        self.packages["one"]["source"] = "https://github.com/owner/renamed"
        self.packages["two"] = {"name": "Example Audio", "version": "1", "source": "https://github.com/owner/renamed",
                                "folders": {"ExampleAudio": "hash"}}
        from collection_recipe import counts
        self.assertEqual(counts(self.packages.values())["projects"], 1)
        # A recorded alias is not evidence: the earlier address may have been reused, so an older record
        # still there is its own project until the publisher confirms otherwise.
        self.packages["two"]["source"] = "https://github.com/owner/example"
        self.assertEqual(export(self.packages)["counts"]["projects"], 2)

class CollectionFlowTests(unittest.TestCase):
    setUp = fixtures.WorkflowTests.setUp
    archive = fixtures.WorkflowTests.archive
    def test_import_selected_additions_and_preserve_existing(self):
        source = "https://github.com/owner/new"
        plan = self.flow.prepare(source, path=self.archive("1"))
        with patch.object(self.flow, "resolve", return_value={"intent": {"source": source}, "releases": [{"version": "1"}], "manual": False}), \
                patch.object(self.flow, "prepare", return_value=plan):
            result = self.flow.prepare_collection(source, [0])
        self.assertFalse(result["attention"])
        self.assertFalse(self.library.read()["packages"])
        done = self.flow.apply_collection([result["plans"][0]["plan"]])
        self.assertEqual(done["installed"], 1)
        unchanged = self.flow.prepare_collection(source, [0])
        self.assertFalse(unchanged["plans"])
        self.assertEqual(len(self.library.read()["packages"]), 1)

    def test_import_ambiguous_assets_and_manual_route_need_choice(self):
        source = "https://github.com/owner/new"
        with patch.object(self.flow, "resolve", return_value={"intent": {"source": source}, "releases": [{"version": "1"}, {"version": "1"}], "manual": False}), \
                patch.object(self.flow, "prepare") as prepare:
            result = self.flow.prepare_collection(source, [0])
        self.assertEqual(len(result["attention"]), 1)
        prepare.assert_not_called()
        result = self.flow.prepare_collection("https://www.curseforge.com/wow/addons/example", [0])
        self.assertIn("Import ZIP", result["attention"][0]["reason"])


SPOKEN = "https://github.com/example/spoken"


def spoken_asset(identifier, tag, name, size=1):
    """Public GitHub release metadata for one ZIP of the Spoken fixture project."""
    return {"id": identifier, "version": tag, "name": name, "size": size, "beta": False, "notes": "",
            "url": f"{SPOKEN}/releases/download/{tag}/{name}", "changelog_url": f"{SPOKEN}/releases/tag/{tag}"}


class FamilyIdentityTests(unittest.TestCase):
    """AW-10: project, family, selected release and owned folders are separate concepts."""

    def setUp(self):
        self.core = {"name": "Spoken", "source": SPOKEN, "version": "v3.12.0",
                     "folders": {"Spoken": "a", "SpokenContributions": "b"},
                     "asset": spoken_asset(1, "v3.12.0", "Spoken-v3.12.0.zip")}
        self.audio = {"name": "Spoken English Audio", "source": SPOKEN, "version": "english/v1.2.0",
                      "folders": {"SpokenAudioEnglish": "c"},
                      "asset": spoken_asset(2, "english/v1.2.0", "SpokenAudioEnglish-1.2.0.zip")}
        self.german = {"name": "Spoken German Audio", "source": SPOKEN, "version": "german/v1.0.0",
                       "folders": {"SpokenAudioGerman": "d"},
                       "asset": spoken_asset(3, "german/v1.0.0", "SpokenAudioGerman-1.0.0.zip")}

    def test_spoken_fixture_counts_projects_packages_and_folders_distinctly(self):
        from collection_recipe import counts, family_layout
        layout, totals = family_layout({"core": self.core, "audio": self.audio})
        self.assertEqual(totals, {"projects": 1, "packages": 2, "folders": 3})
        core, audio = layout["core"], layout["audio"]
        self.assertEqual(core["project"], audio["project"])
        self.assertEqual((core["family"], audio["family"]), ("spoken-v{version}.zip", "spokenaudioenglish-{version}.zip"))
        self.assertEqual((core["primary_folder"], core["bundled_folders"]), ("Spoken", ["SpokenContributions"]))
        self.assertEqual((audio["primary_folder"], audio["bundled_folders"]), ("SpokenAudioEnglish", []))
        # Siblings at one project are separately managed, never one another's bundled modules.
        self.assertEqual((core["separately_managed"], audio["separately_managed"]), (["audio"], ["core"]))
        self.assertEqual(core["release"]["tag"], "v3.12.0")
        self.assertEqual(audio["release"]["tag"], "english/v1.2.0")
        local = {"name": "Mine", "source": "Local ZIP", "version": "1", "folders": {"Mine": "e"}}
        self.assertEqual(counts([self.core, self.audio, local]), {"projects": 1, "packages": 3, "folders": 4})

    def test_spoken_round_trip_has_no_omission_duplication_or_collision(self):
        packages = {"core": self.core, "audio": self.audio}
        result = export(packages)
        self.assertEqual(result["omitted"], [])
        self.assertEqual(result["counts"], {"projects": 1, "packages": 2, "folders": 3})
        rows = result["recipe"]["addons"]
        self.assertEqual([row["name"] for row in rows], ["Spoken", "Spoken English Audio"])
        self.assertEqual([row["release_url"] for row in rows], [self.core["asset"]["url"], self.audio["asset"]["url"]])
        # Owned folders stay in the library; the recipe is publisher references only.
        self.assertNotIn("SpokenContributions", result["text"])
        self.assertNotIn("folders", result["text"])
        with_core = preview(result["text"], {"core": self.core})
        self.assertEqual([row["status"] for row in with_core["rows"]], ["already_installed", "missing"])
        self.assertEqual(with_core["rows"][1]["installed_version"], None)
        self.assertEqual(with_core["counts"], {"projects": 1, "packages": 2, "installed_folders": 2})
        both = preview(result["text"], packages)
        self.assertEqual((both["already_installed"], both["missing"], both["needs_review"]), (2, 0, 0))
        self.assertEqual([row["installed_version"] for row in both["rows"]], ["v3.12.0", "english/v1.2.0"])
        self.assertEqual(both["counts"]["installed_folders"], 3)
        # An optional non-English package at the same project is neither a match nor an import.
        german = preview(result["text"], {"core": self.core, "german": self.german})
        self.assertEqual([row["status"] for row in german["rows"]], ["already_installed", "missing"])
        self.assertEqual(len(german["rows"]), 2)

    def test_renamed_family_zip_stays_installed_in_recipe_preview(self):
        exported = export({"core": self.core})
        self.assertEqual(exported["recipe"]["addons"][0]["family"], "spoken-v{version}.zip")
        renamed = self.core | {"version": "v3.13.0", "asset": spoken_asset(4, "v3.13.0", "Spoken-Forever-v3.13.0.zip")}
        result = preview(exported["text"], {"core": renamed, "audio": self.audio})
        self.assertEqual((result["already_installed"], result["missing"], result["needs_review"]), (1, 0, 0))
        self.assertEqual((result["rows"][0]["status"], result["rows"][0]["installed_version"]), ("already_installed", "v3.13.0"))
        # A genuinely different family at the same project stays separate in both directions.
        both = export({"core": self.core, "audio": self.audio})["text"]
        self.assertEqual([row["status"] for row in preview(both, {"core": renamed})["rows"]], ["already_installed", "missing"])
        self.assertEqual([row["status"] for row in preview(both, {"audio": self.audio})["rows"]], ["missing", "already_installed"])
        self.assertEqual(preview(exported["text"], {"audio": self.audio})["missing"], 1)

    def test_indistinguishable_packages_at_one_project_need_review(self):
        unknown = {"core": self.core | {"asset": None}, "audio": self.audio | {"asset": None}}
        with self.assertRaisesRegex(StewardError, "indistinguishable"):
            export(unknown)
        recipe = export({"core": self.core, "audio": self.audio})["text"]
        self.assertEqual(preview(recipe, unknown)["needs_review"], 2)
        self.assertEqual(preview(recipe, {"core": self.core, "audio": self.audio | {"asset": None}})["rows"][1]["status"],
                         "needs_review")
        # A plain project link never picks one of two installed families.
        plain = preview(SPOKEN, {"core": self.core, "audio": self.audio})
        self.assertEqual((plain["needs_review"], plain["already_installed"]), (1, 0))

    def test_plain_project_link_against_one_known_family_needs_review(self):
        # Only core is installed, but the URL could equally mean the English audio family beside it.
        plain = preview(SPOKEN, {"core": self.core})
        self.assertEqual((plain["needs_review"], plain["already_installed"], plain["missing"]), (1, 0, 0))
        self.assertEqual(plain["rows"][0]["installed_version"], None)
        self.assertEqual(plain["counts"]["installed_folders"], 0)
        # A schema-2 recipe naming the core family still matches core and invents no audio package.
        named = export({"core": self.core})["text"]
        result = preview(named, {"core": self.core})
        self.assertEqual([row["status"] for row in result["rows"]], ["already_installed"])
        self.assertEqual((result["counts"]["packages"], result["counts"]["installed_folders"]), (1, 2))
        # The legacy case stays: one installed package with no known family matches its project link.
        legacy = preview(SPOKEN, {"core": self.core | {"asset": None}})
        self.assertEqual((legacy["already_installed"], legacy["needs_review"]), (1, 0))

    def test_primary_folder_follows_the_packages_own_folder_without_an_asset(self):
        from collection_recipe import family_layout, package_identity
        from portable_steward.publishers import own_folder
        package = {"name": "Spoken", "source": SPOKEN, "version": "1", "asset": None, "folders": {"Spoken": "a", "Lib": "b"}}
        identity = package_identity(package)
        self.assertEqual(own_folder(package), "Spoken")
        self.assertEqual((identity["primary_folder"], identity["bundled_folders"]), ("Spoken", ["Lib"]))
        self.assertEqual(family_layout({"core": package})[0]["core"]["primary_folder"], "Spoken")
        # An unknown own folder is never guessed from name length; nothing is labelled bundled.
        unknown = package_identity(package | {"name": "Voice pack"})
        self.assertEqual((unknown["primary_folder"], unknown["bundled_folders"]), (None, []))

    def test_project_inventory_keeps_bundled_rows_under_their_owner(self):
        import tempfile
        from addon_files import write_json
        from workflow_project import ProjectLibrary
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as temporary:
            library = object.__new__(ProjectLibrary)
            library.lock = Path(temporary) / "addon-lock.json"
            write_json(library.lock, {"packages": [
                {"key": "spoken", "name": "Spoken", "version": "v3.12.0", "source_url": SPOKEN, "folders": ["Spoken"],
                 "package_status": "installed", "workflow_asset": self.core["asset"]},
                {"key": "spoken-contributions", "name": "Spoken Contributions", "version": "v3.12.0", "source_url": SPOKEN,
                 "folders": ["SpokenContributions"], "package_status": "installed", "bundled_by": "spoken"},
                {"key": "spoken-audio", "name": "Spoken English Audio", "version": "english/v1.2.0", "source_url": SPOKEN,
                 "folders": ["SpokenAudioEnglish"], "package_status": "installed", "workflow_asset": self.audio["asset"]},
                {"key": "old-german", "name": "Spoken German Audio", "version": "german/v0.9", "source_url": SPOKEN,
                 "folders": ["SpokenAudioGerman"], "package_status": "removed"}]})
            inventory = library.recipe_inventory()
        self.assertEqual(sorted(inventory), ["spoken", "spoken-audio"])
        self.assertEqual(inventory["spoken"]["folders"], ["Spoken", "SpokenContributions"])
        result = export(inventory)
        self.assertEqual(len(result["recipe"]["addons"]), 2)
        self.assertEqual(result["counts"], {"projects": 1, "packages": 2, "folders": 3})
        self.assertEqual(preview(result["text"], inventory)["already_installed"], 2)


class FamilyUpdateTests(unittest.TestCase):
    """Publisher checks keep each family to its own ZIPs; a shared library never becomes a package."""

    def check(self, packages, rows):
        from portable_steward import publishers
        with patch.object(publishers, "releases", return_value=rows):
            return publishers.check_updates(packages)

    def test_sibling_families_and_shared_library_zip_stay_separate(self):
        core = {"name": "Spoken", "source": SPOKEN, "version": "v3.12.0",
                "folders": {"Spoken": "a", "SpokenContributions": "b", "LibSpokenShared": "c"},
                "asset": spoken_asset(1, "v3.12.0", "Spoken-v3.12.0.zip")}
        audio = {"name": "Spoken English Audio", "source": SPOKEN, "version": "english/v1.2.0",
                 "folders": {"SpokenAudioEnglish": "d"}, "asset": spoken_asset(2, "english/v1.2.0", "SpokenAudioEnglish-1.2.0.zip")}
        rows = [spoken_asset(9, "lib/v1.0", "LibSpokenShared-1.0.zip"), spoken_asset(8, "german/v1.0.0", "SpokenAudioGerman-1.0.0.zip"),
                spoken_asset(7, "v4.0.0", "Spoken-v4.0.0.zip"), audio["asset"], core["asset"]]
        result = self.check({"core": core, "audio": audio}, rows)
        self.assertEqual((result["core"]["state"], result["core"]["candidate"]["name"]), ("Available", "Spoken-v4.0.0.zip"))
        self.assertEqual((result["audio"]["state"], result["audio"]["candidate"]), ("Current", None))
        # Without a recorded asset, ZIPs naming different owned folders are not chosen by recency.
        adopted = self.check({"core": core | {"asset": None}}, rows)["core"]
        self.assertEqual((adopted["state"], adopted["candidate"], adopted["issue_kind"]),
                         ("Choose manually", None, "ambiguous_identity"))
        # A layout change inside the family (renamed bundled folder) is still the same family.
        renamed = core | {"folders": {"Spoken": "a", "SpokenVoices": "e"}, "asset": None}
        layout = self.check({"core": renamed}, [spoken_asset(7, "v4.0.0", "Spoken-v4.0.0.zip"), core["asset"]])["core"]
        self.assertEqual(layout["candidate"]["name"], "Spoken-v4.0.0.zip")

    def test_library_only_catalogue_is_not_an_update_of_the_family_that_ships_it(self):
        core = {"name": "Spoken", "source": SPOKEN, "version": "v3.12.0", "asset": None,
                "folders": {"Spoken": "a", "LibSpokenShared": "c"}}
        only_library = [spoken_asset(9, "lib/v1.0.0", "LibSpokenShared-1.0.0.zip")]
        for package in (core, core | {"folders": {"Spoken": "a", "SpokenContributions": "b", "LibSpokenShared": "c"}},
                        core | {"name": "Spoken voice-over"}):
            result = self.check({"core": package}, only_library)["core"]
            self.assertEqual((result["state"], result["candidate"], result["issue_kind"]),
                             ("Choose manually", None, "ambiguous_identity"), package)
        # With a recorded core asset, a library-only catalogue is a changed family, never an update.
        recorded = self.check({"core": core | {"asset": spoken_asset(1, "v3.12.0", "Spoken-v3.12.0.zip")}}, only_library)["core"]
        self.assertEqual((recorded["state"], recorded["candidate"]), ("Choose manually", None))
        # The family's own ZIP is still found when it is published.
        own = self.check({"core": core}, [spoken_asset(7, "v4.0.0", "Spoken-v4.0.0.zip")])["core"]
        self.assertEqual((own["state"], own["candidate"]["name"]), ("Available", "Spoken-v4.0.0.zip"))

    def test_recorded_manual_family_selects_its_own_zips_without_an_asset(self):
        # Core was installed from a manually imported ZIP: no asset, only its recorded public family.
        core = {"name": "Spoken", "source": SPOKEN, "version": "v3.12.0", "asset": None,
                "family": "spoken-v{version}.zip", "folders": {"Spoken": "a", "SpokenContributions": "b"}}
        contributions = spoken_asset(9, "contributions/v1.0", "SpokenContributions-1.0.zip")
        rows = [contributions, spoken_asset(7, "v4.0.0", "Spoken-v4.0.0.zip")]
        result = self.check({"core": core}, rows)["core"]
        self.assertEqual((result["state"], result["candidate"]["name"]), ("Available", "Spoken-v4.0.0.zip"))
        # A renamed later ZIP of the same family is still its update, even beside the old name.
        forever = spoken_asset(8, "v4", "Spoken-Forever-v4.zip")
        result = self.check({"core": core}, [contributions, forever, rows[1]])["core"]
        self.assertEqual((result["state"], result["candidate"]["name"]), ("Available", "Spoken-Forever-v4.zip"))
        # One release shipping both names keeps the recorded one.
        both = [spoken_asset(11, "v4.1.0", "Spoken-Forever-v4.1.0.zip"), spoken_asset(10, "v4.1.0", "Spoken-v4.1.0.zip")]
        self.assertEqual(self.check({"core": core}, both + rows)["core"]["candidate"]["name"], "Spoken-v4.1.0.zip")
        # The installed release of the family is current.
        current = self.check({"core": core | {"version": "v4.0.0"}}, rows)["core"]
        self.assertEqual((current["state"], current["candidate"]), ("Current", None))
        # Without an asset or a recorded family, ZIPs naming different owned folders still need a choice,
        # and a malformed or path-like recorded family is no evidence either.
        for package in (core | {"family": None}, core | {"family": "C:/Users/me/Spoken-v{version}.zip"},
                        core | {"family": "spoken-v4.zip"}):
            adopted = self.check({"core": package}, rows)["core"]
            self.assertEqual((adopted["state"], adopted["candidate"], adopted["issue_kind"]),
                             ("Choose manually", None, "ambiguous_identity"), package["family"])
        # A catalogue of only another owned folder's ZIP, or only a shipped library, is never its update.
        library = spoken_asset(12, "lib/v1.0.0", "LibSpokenShared-1.0.0.zip")
        shipping = core | {"folders": {"Spoken": "a", "SpokenContributions": "b", "LibSpokenShared": "c"}}
        for catalogue in ([contributions], [library], [library, contributions]):
            other = self.check({"core": shipping}, catalogue)["core"]
            self.assertEqual((other["state"], other["candidate"], other["issue_kind"]),
                             ("Choose manually", None, "ambiguous_identity"), catalogue)

    def test_renamed_family_zip_is_an_update_while_the_old_name_stays_published(self):
        old = spoken_asset(1, "v3.12.0", "Spoken-v3.12.0.zip")
        renamed = spoken_asset(8, "v3.15.0", "Spoken-Forever-v3.15.0.zip")
        core = {"name": "Spoken", "source": SPOKEN, "version": "v3.12.0",
                "folders": {"Spoken": "a", "SpokenContributions": "b"}, "asset": old}
        audio = {"name": "Spoken English Audio", "source": SPOKEN, "version": "english/v1.2.0",
                 "folders": {"SpokenAudioEnglish": "c"}, "asset": spoken_asset(2, "english/v1.2.0", "SpokenAudioEnglish-1.2.0.zip")}
        # Publisher order (newest first); the pre-rename ZIP is still published.
        result = self.check({"core": core}, [renamed, old])["core"]
        self.assertEqual((result["state"], result["candidate"]["name"]), ("Available", "Spoken-Forever-v3.15.0.zip"))
        # A release that ships both names keeps the installed one.
        both = spoken_asset(9, "v3.15.0", "Spoken-v3.15.0.zip")
        self.assertEqual(self.check({"core": core}, [renamed, both, old])["core"]["candidate"]["name"], "Spoken-v3.15.0.zip")
        # English audio stays its own family in both directions.
        newer_audio = spoken_asset(10, "english/v1.3.0", "SpokenAudioEnglish-1.3.0.zip")
        rows = [newer_audio, renamed, old, audio["asset"]]
        result = self.check({"core": core, "audio": audio}, rows)
        self.assertEqual(result["core"]["candidate"]["name"], "Spoken-Forever-v3.15.0.zip")
        self.assertEqual(result["audio"]["candidate"]["name"], "SpokenAudioEnglish-1.3.0.zip")
        only_core = self.check({"audio": audio}, [renamed, old])["audio"]
        self.assertEqual((only_core["state"], only_core["candidate"]), ("Choose manually", None))

    def test_release_pagination_does_not_stop_on_a_shared_library_zip(self):
        import io
        from contextlib import contextmanager
        from portable_steward import publishers

        def release(identifier, tag, *names, digests=()):
            return {"draft": False, "prerelease": False, "tag_name": tag, "body": "",
                    "html_url": f"{SPOKEN}/releases/tag/{tag}",
                    "assets": [{"id": identifier * 10 + index, "name": name, "size": 1, "state": "uploaded",
                                "digest": dict(digests).get(name, ""),
                                "browser_download_url": f"{SPOKEN}/releases/download/{tag}/{name}"}
                               for index, name in enumerate(names)]}

        old_digest = "ab" * 32
        # Page 1 is a full GitHub page (100 releases): only the shared library and other families' ZIPs.
        first = [release(9, "lib/v1.0.0", "LibSpokenShared-1.0.0.zip"),
                 release(8, "english/v1.3.0", "SpokenAudioEnglish-1.3.0.zip")]
        first += [release(1000 + n, f"notes/{n}", "notes.txt") for n in range(100 - len(first))]
        second = [release(7, "v4.0.0", "Spoken-v4.0.0.zip"),
                  release(1, "v3.12.0", "Spoken-v3.12.0.zip", digests={"Spoken-v3.12.0.zip": f"sha256:{old_digest}"})]
        pages = {1: first, 2: second}

        def run(packages):
            fetched = []

            @contextmanager
            def fetch(url, hosts, **headers):
                page = int(url.rsplit("page=", 1)[1])
                fetched.append(page)
                yield io.BytesIO(json.dumps(pages.get(page, [])).encode())

            with patch.object(publishers, "fetch", side_effect=fetch):
                return publishers.check_updates(packages), fetched

        core = {"name": "Spoken", "source": SPOKEN, "version": "v3.12.0", "asset": None,
                "folders": {"Spoken": "a", "LibSpokenShared": "c"}}
        # No recorded asset; the installed ZIP is known by its publisher digest on page 2.
        by_digest, fetched = run({"core": core | {"archive_sha256": old_digest}})
        self.assertEqual(fetched, [1, 2])
        self.assertEqual((by_digest["core"]["state"], by_digest["core"]["candidate"]["name"]),
                         ("Available", "Spoken-v4.0.0.zip"))
        recorded, fetched = run({"core": core | {"asset": spoken_asset(1, "v3.12.0", "Spoken-v3.12.0.zip")}})
        self.assertEqual((fetched, recorded["core"]["state"], recorded["core"]["candidate"]["name"]),
                         ([1, 2], "Available", "Spoken-v4.0.0.zip"))
        # No history at all: the Spoken ZIP on page 2 is still fetched rather than stopping at the library.
        with patch.object(publishers, "fetch", side_effect=lambda url, hosts, **h: io.BytesIO(
                json.dumps(pages.get(int(url.rsplit("page=", 1)[1]), [])).encode())):
            rows = publishers.releases(SPOKEN, packages=[core])
        self.assertIn("Spoken-v4.0.0.zip", [row["name"] for row in rows])
        # English audio is its own family: the library and Spoken ZIPs are not its update.
        audio = {"name": "Spoken English Audio", "source": SPOKEN, "version": "english/v1.2.0", "asset": None,
                 "folders": {"SpokenAudioEnglish": "d"}}
        result, fetched = run({"audio": audio})
        self.assertEqual((fetched, result["audio"]["candidate"]["name"]), ([1, 2], "SpokenAudioEnglish-1.3.0.zip"))
        # APP-I1: a full page is read on even once the own-family ZIP is in hand (a later page may list a
        # higher version); here page 2 lists only lower ones.
        pages[1] = [release(6, "v4.1.0", "Spoken-v4.1.0.zip")] + first[:-1]
        early, fetched = run({"core": core | {"asset": spoken_asset(1, "v3.12.0", "Spoken-v3.12.0.zip")}})
        self.assertEqual((fetched, early["core"]["candidate"]["name"]), ([1, 2], "Spoken-v4.1.0.zip"))
        # Only the library published: review is still required, never the library ZIP.
        pages.update({1: first, 2: []})
        library_only, fetched = run({"core": core})
        self.assertEqual((fetched, library_only["core"]["state"], library_only["core"]["candidate"]),
                         ([1, 2], "Choose manually", None))


class SpokenLibraryFlowTests(unittest.TestCase):
    """Round trips through the real library writer with disposable game folders."""
    setUp = fixtures.WorkflowTests.setUp

    def release(self, identifier, tag, name, folders):
        from zipfile import ZipFile
        path = self.root / name
        with ZipFile(path, "w") as z:
            for folder in folders:
                z.writestr(f"{folder}/{folder}.toc", f"## Interface: 16001\n## Title: {folder}\n## Version: {tag}\n")
                z.writestr(f"{folder}/code.lua", f"-- {tag}")
        self.archives[f"{SPOKEN}/releases/download/{tag}/{name}"] = path
        return spoken_asset(identifier, tag, name, path.stat().st_size)

    def download(self, asset, target, progress):
        target.write_bytes(self.archives[asset["url"]].read_bytes())

    def flows(self, rows):
        return (patch("addon_workflow.publishers.download", side_effect=self.download),
                patch("addon_workflow.publishers.releases", return_value=rows))

    def install(self, asset):
        plan = self.flow.prepare(SPOKEN, asset=asset)
        self.flow.apply(plan["id"])
        return plan

    def owners(self):
        return {row["name"]: sorted(row["folders"]) for row in self.library.read()["packages"].values()}

    def fixture(self, core_folders=("Spoken", "SpokenContributions")):
        self.archives = {}
        self.core = self.release(1, "v3.12.0", "Spoken-v3.12.0.zip", core_folders)
        self.english = self.release(2, "english/v1.2.0", "SpokenAudioEnglish-1.2.0.zip", ["SpokenAudioEnglish"])
        self.german = self.release(3, "german/v1.0.0", "SpokenAudioGerman-1.0.0.zip", ["SpokenAudioGerman"])

    def test_spoken_round_trip_through_the_library(self):
        self.fixture()
        rows = [self.german, self.english, self.core]
        download, releases = self.flows(rows)
        with download, releases:
            self.assertEqual(self.install(self.core)["action"], "add")
            # A different known family from the same repository is a new package, not an update of core.
            self.assertEqual(self.install(self.english)["action"], "add")
            self.assertEqual(self.owners(), {"Spoken": ["Spoken", "SpokenContributions"],
                                             "SpokenAudioEnglish": ["SpokenAudioEnglish"]})
            exported = self.flow.export_collection()
            self.assertEqual(exported["counts"], {"projects": 1, "packages": 2, "folders": 3})
            self.assertEqual(self.flow.import_collection(exported["text"])["already_installed"], 2)
            self.assertEqual(self.flow.prepare_collection(exported["text"], [0, 1]), {
                "plans": [], "attention": [], "counts": {"projects": 0, "packages": 0, "folders": 0}})
            self.assertEqual(self.flow.import_collection(SPOKEN)["needs_review"], 1)
            # Remove English audio, then re-import: only it is added; core and its bundled folder stay.
            audio_key, = [key for key, row in self.library.read()["packages"].items() if row["name"] == "SpokenAudioEnglish"]
            self.flow.apply(self.flow.remove_plan([audio_key])["id"])
            before = (self.game.addons / "SpokenContributions/code.lua").read_bytes()
            statuses = [row["status"] for row in self.flow.import_collection(exported["text"])["rows"]]
            self.assertEqual(statuses, ["already_installed", "missing"])
            prepared = self.flow.prepare_collection(exported["text"], [0, 1])
            self.assertEqual(prepared["attention"], [])
            self.assertEqual([plan["folders"] for plan in prepared["plans"]], [["SpokenAudioEnglish"]])
            self.assertEqual(prepared["counts"], {"projects": 1, "packages": 1, "folders": 1})
            self.assertEqual(self.flow.apply_collection([plan["plan"] for plan in prepared["plans"]])["installed"], 1)
        self.assertEqual(sorted(self.owners().values()), [["Spoken", "SpokenContributions"], ["SpokenAudioEnglish"]])
        self.assertEqual((self.game.addons / "SpokenContributions/code.lua").read_bytes(), before)
        # Optional non-English audio released at the same project was never imported.
        self.assertFalse((self.game.addons / "SpokenAudioGerman").exists())

    def test_plain_project_link_does_not_pick_one_of_several_released_packages(self):
        self.fixture()
        download, releases = self.flows([self.german, self.english, self.core])
        with download, releases:
            result = self.flow.prepare_collection(SPOKEN, [0])
        self.assertEqual(result["plans"], [])
        self.assertIn("several separate packages", result["attention"][0]["reason"])
        self.assertEqual(self.library.read()["packages"], {})
        self.assertEqual(list(self.game.addons.iterdir()), [])

    def test_plain_project_link_does_not_import_a_lone_sibling_zip_as_the_named_package(self):
        self.fixture()
        named = {"format": "addonwell-collection", "schema_version": 1, "name": "Spoken", "game": "wow-forever",
                 "addons": [{"name": "Spoken", "url": SPOKEN, "channel": "stable"}]}
        # Only optional German audio is visible at the project: it is never prepared as "Spoken".
        download, releases = self.flows([self.german])
        with download, releases:
            for recipe in (SPOKEN, named):
                self.assertEqual(self.flow.import_collection(recipe)["missing"], 1)
                result = self.flow.prepare_collection(recipe, [0])
                self.assertEqual(result["plans"], [], recipe)
                attention, = result["attention"]
                self.assertEqual(attention["name"], "spoken" if recipe == SPOKEN else "Spoken")
                self.assertIn("not clearly", attention["reason"])
                self.assertIn("SpokenAudioGerman-1.0.0.zip", attention["reason"])
        self.assertEqual(self.library.read()["packages"], {})
        self.assertEqual(list(self.game.addons.iterdir()), [])
        # A project whose only ZIP family names the package is still added from its plain URL.
        download, releases = self.flows([self.core])
        with download, releases:
            prepared = self.flow.prepare_collection(named, [0])
            self.assertEqual(prepared["attention"], [])
            plan, = prepared["plans"]
            self.assertEqual((plan["name"], plan["folders"]), ("Spoken", ["Spoken", "SpokenContributions"]))
            self.assertEqual(self.flow.apply_collection([plan["plan"]])["installed"], 1)
        self.assertEqual(self.owners(), {"Spoken": ["Spoken", "SpokenContributions"]})
        self.assertFalse((self.game.addons / "SpokenAudioGerman").exists())

    def test_exact_import_of_a_recorded_family_without_its_zip_link_does_not_substitute_a_renamed_zip(self):
        self.fixture()
        # The package records its family but not its exact ZIP link, so export keeps the tag page.
        asset = {key: value for key, value in self.core.items() if key != "url"}
        exported = export({"core": {"name": "Spoken", "version": "v3.12.0", "source": SPOKEN, "asset": asset}})
        row, = exported["recipe"]["addons"]
        self.assertEqual((row["family"], row["release_url"]), ("spoken-v{version}.zip", f"{SPOKEN}/releases/tag/v3.12.0"))
        # The recorded ZIP was removed; only a same-stem, differently named ZIP remains at that tag.
        substitute = self.release(9, "v3.12.0", "Spoken-Forever-v3.12.0.zip", ["Spoken", "SpokenContributions"])
        download, releases = self.flows([substitute, self.english])
        with download, releases:
            exact = self.flow.prepare_collection(exported["text"], [0], shared_versions=True)
            self.assertEqual(exact["plans"], [])
            attention, = exact["attention"]
            self.assertEqual((attention["name"], attention["family"]), ("Spoken", "spoken-v{version}.zip"))
            self.assertIn("requested release or ZIP family is unavailable", attention["reason"])
            self.assertEqual(self.library.read()["packages"], {})
            self.assertEqual(list(self.game.addons.iterdir()), [])
            # An ordinary (non-exact) import still follows the family to its renamed ZIP.
            ordinary = self.flow.prepare_collection(exported["text"], [0])
            self.assertEqual(self.flow.load(ordinary["plans"][0]["plan"])["preview"]["asset"]["name"],
                             "Spoken-Forever-v3.12.0.zip")
        # While the recorded family's ZIP is still published at the tag, it is the one selected.
        download, releases = self.flows([substitute, self.core])
        with download, releases:
            plan, = self.flow.prepare_collection(exported["text"], [0], shared_versions=True)["plans"]
            self.assertEqual(self.flow.load(plan["plan"])["preview"]["asset"]["name"], "Spoken-v3.12.0.zip")
        self.assertEqual(self.library.read()["packages"], {})
        self.assertFalse((self.game.addons / "SpokenAudioEnglish").exists())

    def test_family_layout_change_stays_with_its_family(self):
        self.fixture()
        renamed = self.release(4, "v3.13.0", "Spoken-v3.13.0.zip", ["Spoken", "SpokenVoices"])
        grabbing = self.release(5, "v3.14.0", "Spoken-v3.14.0.zip", ["Spoken", "SpokenAudioEnglish"])
        download, releases = self.flows([grabbing, renamed, self.english, self.core])
        with download, releases:
            self.install(self.core)
            self.install(self.english)
            audio_before = (self.game.addons / "SpokenAudioEnglish/code.lua").read_bytes()
            update = self.install(renamed)
            self.assertEqual(update["action"], "update")
            self.assertEqual(self.owners(), {"Spoken": ["Spoken", "SpokenVoices"], "SpokenAudioEnglish": ["SpokenAudioEnglish"]})
            self.assertFalse((self.game.addons / "SpokenContributions").exists())
            # A later core release that ships the sibling's folder cannot take it over.
            with self.assertRaisesRegex(StewardError, "owned by SpokenAudioEnglish"):
                self.flow.prepare(SPOKEN, asset=grabbing)
        self.assertEqual(self.owners(), {"Spoken": ["Spoken", "SpokenVoices"], "SpokenAudioEnglish": ["SpokenAudioEnglish"]})
        self.assertEqual((self.game.addons / "SpokenAudioEnglish/code.lua").read_bytes(), audio_before)

    def test_missing_sibling_folder_keeps_its_owner(self):
        import shutil
        self.fixture()
        grabbing = self.release(5, "v3.14.0", "Spoken-v3.14.0.zip", ["Spoken", "SpokenContributions", "SpokenAudioEnglish"])
        download, releases = self.flows([grabbing, self.english, self.core])
        with download, releases:
            self.install(self.core)
            self.install(self.english)
            records = self.library.read()["packages"]
            # The audio folder vanishes from disk; its ownership record stays.
            shutil.rmtree(self.game.addons / "SpokenAudioEnglish")
            tree = {path.relative_to(self.game.addons): path.read_bytes() for path in self.game.addons.rglob("*") if path.is_file()}
            with self.assertRaisesRegex(StewardError, "owned by SpokenAudioEnglish") as raised:
                self.flow.prepare(SPOKEN, asset=grabbing)
            self.assertEqual(raised.exception.issue_kind, "ownership")
        self.assertEqual(self.library.read()["packages"], records)
        self.assertEqual([row["name"] for row in records.values() if "SpokenAudioEnglish" in row["folders"]],
                         ["SpokenAudioEnglish"])
        self.assertEqual({path.relative_to(self.game.addons): path.read_bytes()
                          for path in self.game.addons.rglob("*") if path.is_file()}, tree)
        self.assertFalse((self.game.addons / "SpokenAudioEnglish").exists())

    def test_renamed_zip_of_the_same_family_updates_that_package_only(self):
        self.fixture()
        renamed = self.release(8, "v3.15.0", "Spoken-Forever-v3.15.0.zip", ["Spoken", "SpokenContributions"])
        download, releases = self.flows([renamed, self.english, self.core])
        with download, releases:
            core = self.install(self.core)
            self.install(self.english)
            update = self.flow.prepare(SPOKEN, asset=renamed)
        self.assertEqual((update["action"], update["package_id"]), ("update", next(
            key for key, row in self.library.read()["packages"].items() if row["name"] == core["preview"]["name"])))

    def test_selected_package_is_not_updated_by_a_different_family_zip(self):
        from addon_files import write_json
        from addon_workflow import identity
        self.fixture()
        # English audio's ZIP also ships a `Spoken` folder; English audio is not installed.
        mixed = self.release(10, "english/v1.3.0", "SpokenAudioEnglish-1.3.0.zip", ["SpokenAudioEnglish", "Spoken"])
        patch_release = self.release(11, "v3.12.1", "Spoken-v3.12.1.zip", ["Spoken", "SpokenContributions"])
        renamed = self.release(8, "v3.15.0", "Spoken-Forever-v3.15.0.zip", ["Spoken", "SpokenContributions"])
        download, releases = self.flows([mixed, renamed, patch_release, self.core])
        with download, releases:
            self.install(self.core)
            key, = self.library.read()["packages"]
            records = self.library.read()["packages"]
            tree = {path.relative_to(self.game.addons): path.read_bytes() for path in self.game.addons.rglob("*") if path.is_file()}
            with self.assertRaisesRegex(StewardError, "different package") as raised:
                self.flow.prepare(SPOKEN, asset=mixed, package_id=key)
            self.assertEqual(raised.exception.issue_kind, "ambiguous_identity")
            # Apply re-checks a plan that swaps in the other family's ZIP.
            plan = self.flow.prepare(SPOKEN, asset=patch_release, package_id=key)
            forged = {name: value for name, value in plan.items() if name != "id"}
            forged["preview"]["asset"] = mixed
            forged["preview"]["audit"]["addon_folders"] = ["SpokenAudioEnglish", "Spoken"]
            forged_id = identity(forged)
            write_json(self.flow.home / f"{forged_id}.json", forged | {"id": forged_id})
            with self.assertRaisesRegex(StewardError, "different package"):
                self.flow.apply(forged_id)
            self.assertEqual(self.library.read()["packages"], records)
            self.assertEqual({path.relative_to(self.game.addons): path.read_bytes()
                              for path in self.game.addons.rglob("*") if path.is_file()}, tree)
            self.assertFalse((self.game.addons / "SpokenAudioEnglish").exists())
            # Not targeting core, the same ZIP is reviewed as its own package, never core's update; as an
            # addition it still cannot take core's owned `Spoken` folder.
            with self.assertRaisesRegex(StewardError, "owned by Spoken") as raised:
                self.flow.prepare(SPOKEN, asset=mixed)
            self.assertEqual(raised.exception.issue_kind, "ownership")
            self.assertEqual(self.library.read()["packages"], records)
            # A same-family Forever rename still updates the selected core package.
            update = self.flow.prepare(SPOKEN, asset=renamed, package_id=key)
            self.assertEqual((update["action"], update["package_id"]), ("update", key))
            self.flow.apply(update["id"])
            # English audio's family is added beside core as its own package.
            added = self.install(self.english)
            self.assertEqual((added["action"], added["package_id"]), ("add", None))
        self.assertEqual(self.owners(), {"Spoken": ["Spoken", "SpokenContributions"], "SpokenAudioEnglish": ["SpokenAudioEnglish"]})
        self.assertEqual(self.library.read()["packages"][key]["asset"]["name"], "Spoken-Forever-v3.15.0.zip")

    def test_recipe_round_trip_follows_a_renamed_family_zip(self):
        self.fixture()
        renamed = self.release(8, "v3.15.0", "Spoken-Forever-v3.15.0.zip", ["Spoken", "SpokenContributions"])
        download, releases = self.flows([self.core])
        with download, releases:
            self.install(self.core)
            exported = self.flow.export_collection()["text"]
        with download, patch("addon_workflow.publishers.releases", return_value=[renamed, self.english]):
            self.install(renamed)
            self.assertEqual(self.flow.import_collection(exported)["already_installed"], 1)
            key, = self.library.read()["packages"]
            self.flow.apply(self.flow.remove_plan([key])["id"])
            # The missing family is re-added from its renamed ZIP; the English package is never substituted.
            prepared = self.flow.prepare_collection(exported, [0])
        self.assertEqual(prepared["attention"], [])
        self.assertEqual([plan["folders"] for plan in prepared["plans"]], [["Spoken", "SpokenContributions"]])
        self.assertEqual(prepared["plans"][0]["version"], "v3.15.0")

    def test_recipe_prepares_the_current_renamed_release_while_the_old_name_stays_published(self):
        self.fixture()
        renamed = self.release(8, "v3.15.0", "Spoken-Forever-v3.15.0.zip", ["Spoken", "SpokenContributions"])
        newer_audio = self.release(7, "english/v1.4.0", "SpokenAudioEnglish-1.4.0.zip", ["SpokenAudioEnglish"])
        download, releases = self.flows([self.english, self.core])
        with download, releases:
            self.install(self.core)
            self.install(self.english)
            exported = self.flow.export_collection()["text"]
        self.assertEqual([row["family"] for row in json.loads(exported)["addons"]],
                         ["spoken-v{version}.zip", "spokenaudioenglish-{version}.zip"])
        self.flow.apply(self.flow.remove_plan(list(self.library.read()["packages"]))["id"])
        # Newest first: the renamed core ZIP, newer English audio, then the pre-rename core ZIP.
        download, releases = self.flows([renamed, newer_audio, self.english, self.core])
        with download, releases:
            prepared = self.flow.prepare_collection(exported, [0, 1])
            self.assertEqual(prepared["attention"], [])
            self.assertEqual([(plan["name"], plan["version"], plan["folders"]) for plan in prepared["plans"]],
                             [("Spoken", "v3.15.0", ["Spoken", "SpokenContributions"]),
                              ("SpokenAudioEnglish", "english/v1.4.0", ["SpokenAudioEnglish"])])
            # An exact shared release is still that release, not a substitute.
            exact = self.flow.prepare_collection(exported, [0], shared_versions=True)
            self.assertEqual([plan["version"] for plan in exact["plans"]], ["v3.12.0"])
            self.assertEqual(self.flow.apply_collection([prepared["plans"][0]["plan"]])["installed"], 1)
        core, = self.library.read()["packages"].values()
        self.assertEqual((core["asset"]["name"], sorted(core["folders"])), ("Spoken-Forever-v3.15.0.zip", ["Spoken", "SpokenContributions"]))
        self.assertFalse((self.game.addons / "SpokenAudioEnglish").exists())

    def test_different_family_zip_cannot_update_a_package_without_a_recorded_asset(self):
        from addon_files import read_json, write_json
        from addon_workflow import identity
        self.fixture()
        # English audio's ZIP also ships a `Spoken` folder.
        mixed = self.release(10, "english/v1.3.0", "SpokenAudioEnglish-1.3.0.zip", ["SpokenAudioEnglish", "Spoken"])
        patch_release = self.release(11, "v3.12.1", "Spoken-v3.12.1.zip", ["Spoken", "SpokenContributions"])
        download, releases = self.flows([mixed, patch_release, self.core])
        with download, releases:
            self.install(self.core)
            key, = self.library.read()["packages"]
            # Core has no recorded asset (adopted or written by an older build).
            state = read_json(self.library.file)
            state["packages"][key]["asset"] = None
            write_json(self.library.file, state)
            records = self.library.read()["packages"]
            tree = {path.relative_to(self.game.addons): path.read_bytes() for path in self.game.addons.rglob("*") if path.is_file()}
            with self.assertRaisesRegex(StewardError, "different package") as raised:
                self.flow.prepare(SPOKEN, asset=mixed, package_id=key)
            self.assertEqual(raised.exception.issue_kind, "ambiguous_identity")
            # Not selecting core, the ZIP is reviewed as its own addition and cannot take core's `Spoken`.
            with self.assertRaisesRegex(StewardError, "owned by Spoken") as raised:
                self.flow.prepare(SPOKEN, asset=mixed)
            self.assertEqual(raised.exception.issue_kind, "ownership")
            # Apply re-checks a plan that swaps in the other family's ZIP.
            plan = self.flow.prepare(SPOKEN, asset=patch_release)
            self.assertEqual((plan["action"], plan["package_id"]), ("update", key))
            forged = {name: value for name, value in plan.items() if name != "id"}
            forged["preview"]["asset"] = mixed
            forged["preview"]["audit"]["addon_folders"] = ["SpokenAudioEnglish", "Spoken"]
            forged_id = identity(forged)
            write_json(self.flow.home / f"{forged_id}.json", forged | {"id": forged_id})
            with self.assertRaisesRegex(StewardError, "different package"):
                self.flow.apply(forged_id)
        self.assertEqual(self.library.read()["packages"], records)
        self.assertEqual(self.owners(), {"Spoken": ["Spoken", "SpokenContributions"]})
        self.assertEqual({path.relative_to(self.game.addons): path.read_bytes()
                          for path in self.game.addons.rglob("*") if path.is_file()}, tree)
        self.assertFalse((self.game.addons / "SpokenAudioEnglish").exists())

    def test_manual_zip_of_a_different_family_cannot_update_a_package(self):
        from addon_files import read_json, write_json
        from addon_workflow import identity
        self.fixture()
        # Manually imported ZIPs (asset=None) prepared against the same GitHub project URL.
        self.release(10, "english/v1.3.0", "SpokenAudioEnglish-1.3.0.zip", ["SpokenAudioEnglish", "Spoken"])
        mixed = self.root / "SpokenAudioEnglish-1.3.0.zip"
        self.release(12, "english/v1.4.0", "SpokenAudioEnglish-1.4.0.zip", ["SpokenAudioEnglish"])
        audio_only = self.root / "SpokenAudioEnglish-1.4.0.zip"
        self.release(11, "v4", "Spoken-v4.zip", ["Spoken", "SpokenContributions"])
        self.release(8, "v4.1", "Spoken-Forever-v4.1.zip", ["Spoken", "SpokenContributions"])
        download, releases = self.flows([self.core])
        with download, releases:
            self.install(self.core)
        key, = self.library.read()["packages"]
        tree = lambda: {path.relative_to(self.game.addons): path.read_bytes()
                        for path in self.game.addons.rglob("*") if path.is_file()}
        for recorded in (True, False):
            with self.subTest(recorded_asset=recorded):
                if not recorded:  # Core adopted or written by an older build: no recorded asset.
                    state = read_json(self.library.file)
                    state["packages"][key]["asset"] = None
                    write_json(self.library.file, state)
                records, files = self.library.read()["packages"], tree()
                with self.assertRaisesRegex(StewardError, "different package") as raised:
                    self.flow.prepare(SPOKEN, path=mixed, package_id=key)
                self.assertEqual(raised.exception.issue_kind, "ambiguous_identity")
                # Not targeting core, the shared URL does not select it: as its own addition the ZIP
                # still cannot take core's owned `Spoken` folder.
                with self.assertRaisesRegex(StewardError, "owned by Spoken") as raised:
                    self.flow.prepare(SPOKEN, path=mixed)
                self.assertEqual(raised.exception.issue_kind, "ownership")
                # Audio without core's folder would be a separate addition, never core's update.
                addition = self.flow.prepare(SPOKEN, path=audio_only)
                self.assertEqual((addition["action"], addition["package_id"], addition["before"]), ("add", None, None))
                # Apply re-checks a reviewed core plan that swaps in the audio ZIP's name and folders.
                plan = self.flow.prepare(SPOKEN, path=self.root / "Spoken-v4.zip", package_id=key)
                self.assertEqual((plan["action"], plan["package_id"]), ("update", key))
                forged = {name: value for name, value in plan.items() if name != "id"}
                forged["imported"] = mixed.name
                forged["preview"]["audit"]["addon_folders"] = ["SpokenAudioEnglish", "Spoken"]
                forged_id = identity(forged)
                write_json(self.flow.home / f"{forged_id}.json", forged | {"id": forged_id})
                with self.assertRaisesRegex(StewardError, "different package"):
                    self.flow.apply(forged_id)
                self.assertEqual(self.library.read()["packages"], records)
                self.assertEqual(tree(), files)
                self.assertEqual(self.owners(), {"Spoken": ["Spoken", "SpokenContributions"]})
                self.assertFalse((self.game.addons / "SpokenAudioEnglish").exists())
        # Same-family manual ZIPs, including a Forever rename, still update core in place.
        for archive, package_id in (("Spoken-v4.zip", key), ("Spoken-Forever-v4.1.zip", None)):
            update = self.flow.prepare(SPOKEN, path=self.root / archive, package_id=package_id)
            self.assertEqual((update["action"], update["package_id"]), ("update", key))
            self.flow.apply(update["id"])
        self.assertEqual(self.owners(), {"Spoken": ["Spoken", "SpokenContributions"]})
        self.assertEqual((self.game.addons / "SpokenContributions/code.lua").read_text(), "-- v4.1")

    def import_manual(self, file_name, expected_action="add"):
        plan = self.flow.prepare(SPOKEN, path=self.root / file_name)
        self.assertEqual((plan["action"], plan["imported"]), (expected_action, file_name))
        self.flow.apply(plan["id"])
        return plan

    def package_named(self, name):
        key, = [key for key, row in self.library.read()["packages"].items() if row["name"] == name]
        return key, self.library.read()["packages"][key]

    def assert_spoken_recipe_round_trips(self, core_release_url):
        exported = self.flow.export_collection()
        self.assertEqual(exported["omitted"], [])
        self.assertEqual(exported["counts"], {"projects": 1, "packages": 2, "folders": 3})
        rows = sorted(exported["recipe"]["addons"], key=lambda row: row["name"])
        self.assertEqual(exported["recipe"]["schema_version"], 2)
        self.assertEqual([row["family"] for row in rows], ["spoken-v{version}.zip", "spokenaudioenglish-{version}.zip"])
        self.assertEqual([row.get("release_url") for row in rows], [core_release_url, None])
        # Public publisher references only: no imported file name, local path or owned folder list.
        for private in (str(self.root), "SpokenAudioEnglish-1.4.0.zip", "addon.zip", "folders", "SpokenContributions"):
            self.assertNotIn(private, exported["text"])
        result = self.flow.import_collection(exported["text"])
        self.assertEqual([row["status"] for row in result["rows"]], ["already_installed", "already_installed"])
        self.assertEqual((result["already_installed"], result["missing"], result["needs_review"]), (2, 0, 0))
        self.assertEqual(result["counts"], {"projects": 1, "packages": 2, "installed_folders": 3})
        self.assertEqual(self.flow.prepare_collection(exported["text"], [0, 1]), {
            "plans": [], "attention": [], "counts": {"projects": 0, "packages": 0, "folders": 0}})
        return exported

    def test_manual_audio_beside_a_publisher_core_keeps_its_family_in_the_recipe(self):
        from collection_recipe import known_family
        self.fixture()
        self.release(12, "english/v1.4.0", "SpokenAudioEnglish-1.4.0.zip", ["SpokenAudioEnglish"])
        download, releases = self.flows([self.core])
        with download, releases:
            self.install(self.core)
        self.import_manual("SpokenAudioEnglish-1.4.0.zip")
        self.assertEqual(self.owners(), {"Spoken": ["Spoken", "SpokenContributions"],
                                         "SpokenAudioEnglish": ["SpokenAudioEnglish"]})
        audio_key, audio = self.package_named("SpokenAudioEnglish")
        # The file name's public family pattern, never a path, download link or changelog link.
        self.assertEqual((audio["asset"] or None, audio["family"]), (None, "spokenaudioenglish-{version}.zip"))
        self.assertEqual(audio["version"], "english/v1.4.0")
        self.assert_spoken_recipe_round_trips(self.core["url"])
        # A later official release of the same package replaces the recorded identity with its asset.
        official = self.release(13, "english/v1.5.0", "SpokenAudioEnglish-1.5.0.zip", ["SpokenAudioEnglish"])
        download, releases = self.flows([official, self.core])
        with download, releases:
            self.assertEqual((self.install(official)["action"]), "update")
        key, audio = self.package_named("SpokenAudioEnglish")
        self.assertEqual(key, audio_key)
        self.assertEqual((audio["asset"]["name"], audio.get("family")), ("SpokenAudioEnglish-1.5.0.zip", None))
        self.assertEqual(known_family(audio), "spokenaudioenglish-{version}.zip")
        self.assertEqual(self.flow.import_collection(self.flow.export_collection()["text"])["already_installed"], 2)

    def test_manually_imported_core_and_audio_export_two_families(self):
        import shutil
        self.fixture()
        self.release(12, "english/v1.4.0", "SpokenAudioEnglish-1.4.0.zip", ["SpokenAudioEnglish"])
        # A browser copy name keeps the family by `file_stem`'s cleanup.
        shutil.copy(self.root / "Spoken-v3.12.0.zip", self.root / "Spoken-v3.12.0 (1).zip")
        self.import_manual("Spoken-v3.12.0 (1).zip")
        self.import_manual("SpokenAudioEnglish-1.4.0.zip")
        self.assertEqual(self.owners(), {"Spoken": ["Spoken", "SpokenContributions"],
                                         "SpokenAudioEnglish": ["SpokenAudioEnglish"]})
        _, core = self.package_named("Spoken")
        self.assertEqual((core["asset"] or None, core["family"]), (None, "spoken-v{version}.zip"))
        # No publisher file link is invented for an exact import of a manual ZIP.
        self.assert_spoken_recipe_round_trips(None)

    def test_manual_zips_at_a_shared_project_select_by_their_family(self):
        import shutil
        self.fixture()
        self.release(12, "english/v1.4.0", "SpokenAudioEnglish-1.4.0.zip", ["SpokenAudioEnglish"])
        self.release(11, "v4", "Spoken-v4.zip", ["Spoken", "SpokenContributions"])
        self.release(8, "v4.1", "Spoken-Forever-v4.1.zip", ["Spoken", "SpokenContributions"])
        self.release(13, "german/v1.0", "SpokenAudioGerman-1.0.zip", ["SpokenAudioGerman"])
        self.release(14, "contributions/v1.0", "SpokenContributions-1.0.zip", ["SpokenContributions"])
        shutil.copy(self.root / "Spoken-v4.zip", self.root / "download.zip")
        shutil.copy(self.root / "SpokenAudioGerman-1.0.zip", self.root / "download-2.zip")
        self.import_manual("Spoken-v3.12.0.zip")
        self.import_manual("SpokenAudioEnglish-1.4.0.zip")
        core_key, core = self.package_named("Spoken")
        audio_key, audio = self.package_named("SpokenAudioEnglish")
        self.assertEqual([(row["asset"] or None, row["family"]) for row in (core, audio)],
                         [(None, "spoken-v{version}.zip"), (None, "spokenaudioenglish-{version}.zip")])
        records = self.library.read()["packages"]
        # A name that identifies nothing never picks one of the two packages at the project.
        for name in ("download.zip", "download-2.zip"):
            with self.assertRaisesRegex(StewardError, "Several installed packages share this publisher") as raised:
                self.flow.prepare(SPOKEN, path=self.root / name)
            self.assertEqual(raised.exception.issue_kind, "ambiguous_identity")
        # A family no package releases that names a folder core owns is still refused by ownership.
        with self.assertRaisesRegex(StewardError, "owned by Spoken") as raised:
            self.flow.prepare(SPOKEN, path=self.root / "SpokenContributions-1.0.zip")
        self.assertEqual(raised.exception.issue_kind, "ownership")
        self.assertEqual(self.library.read()["packages"], records)
        # Choosing core explicitly still works.
        chosen = self.flow.prepare(SPOKEN, path=self.root / "Spoken-v4.zip", package_id=core_key)
        self.assertEqual((chosen["action"], chosen["package_id"]), ("update", core_key))
        # Without a package choice, core's family ZIP (and its Forever rename) updates core.
        for archive in ("Spoken-v4.zip", "Spoken-Forever-v4.1.zip"):
            update = self.flow.prepare(SPOKEN, path=self.root / archive)
            self.assertEqual((update["action"], update["package_id"], update["before"]["name"]),
                             ("update", core_key, "Spoken"))
            self.flow.apply(update["id"])
        self.assertEqual((self.game.addons / "SpokenContributions/code.lua").read_text(), "-- v4.1")
        # A family no installed package releases is its own new package.
        german = self.import_manual("SpokenAudioGerman-1.0.zip")
        self.assertEqual((german["package_id"], german["before"]), (None, None))
        self.assertEqual(self.owners(), {"Spoken": ["Spoken", "SpokenContributions"],
                                         "SpokenAudioEnglish": ["SpokenAudioEnglish"],
                                         "SpokenAudioGerman": ["SpokenAudioGerman"]})
        self.assertEqual(self.package_named("Spoken")[1]["family"], "spoken-forever-v{version}.zip")
        self.assertEqual(self.package_named("SpokenAudioEnglish"), (audio_key, audio))
        self.assertEqual(self.package_named("SpokenAudioGerman")[1]["family"], "spokenaudiogerman-{version}.zip")

    def test_manual_zip_name_that_identifies_nothing_records_no_family(self):
        from collection_recipe import known_family
        from portable_steward.publishers import file_family
        import shutil
        self.fixture()
        shutil.copy(self.root / "Spoken-v3.12.0.zip", self.root / "download.zip")
        self.import_manual("download.zip")
        _, core = self.package_named("Spoken")
        self.assertEqual((core["asset"] or None, core.get("family"), known_family(core)), (None, None, None))
        self.assertNotIn("family", self.flow.export_collection()["recipe"]["addons"][0])
        # The name must carry a version and name a folder the ZIP ships; folders never invent one.
        self.assertIsNone(file_family("download.zip", ["Spoken"]))
        self.assertIsNone(file_family("download-2.zip", ["Spoken"]))
        self.assertIsNone(file_family("Spoken.zip", ["Spoken"]))
        self.assertIsNone(file_family("SpokenAudioEnglish-1.4.0.zip", ["Spoken"]))
        self.assertEqual(file_family("Spoken-Forever-v4.0.0-beta (2).zip", ["Spoken"]), "spoken-forever-v{version}.zip")
        # A malformed or path-like recorded family is never exported.
        self.assertIsNone(known_family(core | {"family": "C:/Users/me/Spoken-v{version}.zip"}))

    def test_unidentified_refresh_of_a_chosen_package_keeps_its_known_family(self):
        from collection_recipe import known_family
        self.fixture()
        self.import_manual("Spoken-v3.12.0.zip")
        core_key, core = self.package_named("Spoken")
        self.assertEqual(core["family"], "spoken-v{version}.zip")

        def assert_family(family, recorded, release_url=None):
            key, core = self.package_named("Spoken")
            self.assertEqual((key, core.get("family"), known_family(core)), (core_key, recorded, family))
            exported = self.flow.export_collection()
            row, = exported["recipe"]["addons"]
            self.assertEqual((row["family"], exported["recipe"]["schema_version"]), (family, 2))
            # No local file name or invented publisher link is exported for a manual ZIP.
            self.assertEqual(row.get("release_url"), release_url)
            self.assertNotRegex(exported["text"], r"download(\.zip| \(1\)|-2)|" + re.escape(str(self.root)))
            result = self.flow.import_collection(exported["text"])
            self.assertEqual([(row["status"], row["family"]) for row in result["rows"]], [("already_installed", family)])

        # An explicitly chosen refresh whose name identifies no family keeps the one already recorded.
        for number, name in enumerate(("download.zip", "download (1).zip", "download-2.zip")):
            self.release(20 + number, f"v4.{number}", name, ["Spoken", "SpokenContributions"])
            plan = self.flow.prepare(SPOKEN, path=self.root / name, package_id=core_key)
            self.assertEqual((plan["action"], plan["package_id"]), ("update", core_key))
            self.flow.apply(plan["id"])
            self.assertEqual((self.game.addons / "SpokenContributions/code.lua").read_text(), f"-- v4.{number}")
            assert_family("spoken-v{version}.zip", "spoken-v{version}.zip")
        # A named same-family ZIP still records its own pattern.
        self.release(11, "v5", "Spoken-Forever-v5.zip", ["Spoken", "SpokenContributions"])
        self.flow.apply(self.flow.prepare(SPOKEN, path=self.root / "Spoken-Forever-v5.zip", package_id=core_key)["id"])
        assert_family("spoken-forever-v{version}.zip", "spoken-forever-v{version}.zip")
        # An official publisher asset replaces the recorded pattern; a later unidentified refresh keeps the asset's.
        official = self.release(12, "v6", "Spoken-v6.zip", ["Spoken", "SpokenContributions"])
        download, releases = self.flows([official])
        with download, releases:
            self.assertEqual(self.install(official)["action"], "update")
        self.assertEqual(self.package_named("Spoken")[1]["asset"]["name"], "Spoken-v6.zip")
        assert_family("spoken-v{version}.zip", None, f"{SPOKEN}/releases/download/v6/Spoken-v6.zip")
        self.release(23, "v7", "download.zip", ["Spoken", "SpokenContributions"])
        self.flow.apply(self.flow.prepare(SPOKEN, path=self.root / "download.zip", package_id=core_key)["id"])
        self.assertIsNone(self.package_named("Spoken")[1]["asset"] or None)
        assert_family("spoken-v{version}.zip", "spoken-v{version}.zip")
        self.assertEqual(self.owners(), {"Spoken": ["Spoken", "SpokenContributions"]})

    def assert_recorded_family(self, key, family):
        """The library record, and for the project writer its lock row, carry exactly this family."""
        self.assertEqual(self.library.read()["packages"][key].get("family"), family)
        if hasattr(self, "locked"):
            row, = [row for row in self.locked() if row["key"] == key]
            self.assertEqual(row.get("workflow_family"), family)

    def test_library_writer_keeps_a_known_family_when_a_change_names_none(self):
        # AW-10: the writer itself keeps a known family; it does not rely on `apply()` filling the preview.
        from collection_recipe import known_family
        self.fixture()
        self.import_manual("Spoken-v3.12.0.zip")
        core_key, _ = self.package_named("Spoken")

        def direct(name, tag, key=core_key, source=SPOKEN, folders=("Spoken", "SpokenContributions"), **extra):
            self.release(40, tag, name, list(folders))
            preview = self.library.inspect(self.root / name, name=folders[0], source=source, version=tag) | extra
            self.library.change(preview, key)
            return preview

        # A preview with no family field, an empty one or a malformed one keeps the recorded manual family.
        for number, extra in enumerate(({}, {"family": None}, {"family": "C:/Users/me/Spoken-v{version}.zip"})):
            preview = direct("download.zip" if not number else f"download ({number}).zip", f"v4.{number}", **extra)
            self.assertIsNone(preview.get("asset"))
            self.assert_recorded_family(core_key, "spoken-v{version}.zip")
            self.assertEqual((self.game.addons / "SpokenContributions/code.lua").read_text(), f"-- v4.{number}")
        exported = self.flow.export_collection()
        row, = exported["recipe"]["addons"]
        self.assertEqual((row["family"], row.get("release_url")), ("spoken-v{version}.zip", None))
        self.assertEqual([(row["status"], row["family"]) for row in self.flow.import_collection(exported["text"])["rows"]],
                         [("already_installed", "spoken-v{version}.zip")])
        # A family the change names is recorded; a publisher asset still replaces it.
        direct("Spoken-Forever-v5.zip", "v5", family="spoken-forever-v{version}.zip")
        self.assert_recorded_family(core_key, "spoken-forever-v{version}.zip")
        official = self.release(12, "v6", "Spoken-v6.zip", ["Spoken", "SpokenContributions"])
        download, releases = self.flows([official])
        with download, releases:
            self.assertEqual(self.install(official)["action"], "update")
        self.assert_recorded_family(core_key, None)
        self.assertEqual(known_family(self.package_named("Spoken")[1]), "spoken-v{version}.zip")
        # Once the asset is cleared by an asset-less change, the asset's family is kept as the record's.
        direct("download-2.zip", "v7")
        self.assertIsNone(self.package_named("Spoken")[1]["asset"] or None)
        self.assert_recorded_family(core_key, "spoken-v{version}.zip")
        # A new addition names nothing to keep: no family is made from its folders.
        direct("download-3.zip", "english/v1", key=None, folders=("SpokenAudioEnglish",))
        audio_key, audio = self.package_named("SpokenAudioEnglish")
        self.assertEqual((audio.get("family"), known_family(audio)), (None, None))
        self.assertEqual(self.owners(), {"Spoken": ["Spoken", "SpokenContributions"],
                                         "SpokenAudioEnglish": ["SpokenAudioEnglish"]})
        # Another project's family is never carried to it: a switched publisher's change records none.
        other = "https://github.com/example/spoken-fork"
        self.library.save_source(core_key, other)
        direct("download-4.zip", "v8", source=other)
        _, core = self.package_named("Spoken")
        self.assertEqual((core["source"], core.get("family"), known_family(core)), (other, None, None))

    def test_undo_of_a_generic_refresh_restores_the_record_with_its_family(self):
        self.fixture()
        self.import_manual("Spoken-v3.12.0.zip")
        core_key, before = self.package_named("Spoken")
        self.release(20, "v4", "download.zip", ["Spoken", "SpokenContributions"])
        self.flow.apply(self.flow.prepare(SPOKEN, path=self.root / "download.zip", package_id=core_key)["id"])
        self.assert_recorded_family(core_key, "spoken-v{version}.zip")
        entry, = self.library.undo_history()["entries"]
        self.library.undo_apply(entry["receipt"], self.library.undo_preview(entry["receipt"])["id"])
        self.assertEqual(self.package_named("Spoken"), (core_key, before))
        self.assertEqual((self.game.addons / "SpokenContributions/code.lua").read_text(), "-- v3.12.0")

    def test_generic_refresh_beside_a_sibling_family_keeps_name_family_and_update_match(self):
        from portable_steward.publishers import check_updates
        self.fixture(("LibSpokenShared", "Spoken"))
        self.import_manual("Spoken-v3.12.0.zip")
        self.import_manual("SpokenAudioEnglish-1.2.0.zip")
        core_key, _ = self.package_named("Spoken")
        audio_key, audio = self.package_named("SpokenAudioEnglish")
        # The shared project URL never assigns the generic ZIP; choosing core does.
        self.release(20, "v4", "download.zip", ["LibSpokenShared", "Spoken"])
        with self.assertRaisesRegex(StewardError, "Several installed packages share this publisher"):
            self.flow.prepare(SPOKEN, path=self.root / "download.zip")
        plan = self.flow.prepare(SPOKEN, path=self.root / "download.zip", package_id=core_key)
        # The review already names core and its kept family, never the shipped `LibSpokenShared` first folder.
        self.assertEqual((plan["action"], plan["preview"]["name"], plan["preview"]["family"]),
                         ("update", "Spoken", "spoken-v{version}.zip"))
        self.flow.apply(plan["id"])
        self.assertEqual(self.package_named("Spoken")[0], core_key)
        self.assert_recorded_family(core_key, "spoken-v{version}.zip")
        self.assertEqual(self.package_named("SpokenAudioEnglish"), (audio_key, audio))
        exported = self.flow.export_collection()
        self.assertEqual(sorted((row["name"], row["family"]) for row in exported["recipe"]["addons"]),
                         [("Spoken", "spoken-v{version}.zip"), ("SpokenAudioEnglish", "spokenaudioenglish-{version}.zip")])
        result = self.flow.import_collection(exported["text"])
        self.assertEqual([row["status"] for row in result["rows"]], ["already_installed"] * 2)
        # Update checks still find core's own family, not the shipped library's or the audio's ZIP.
        rows = [spoken_asset(30, "lib/v5", "LibSpokenShared-v5.zip"), spoken_asset(31, "english/v1.3.0", "SpokenAudioEnglish-1.3.0.zip"),
                spoken_asset(32, "v5", "Spoken-Forever-v5.zip")]
        packages = self.library.read()["packages"]
        with patch("addon_workflow.publishers.releases", return_value=rows):
            checked = check_updates(packages)
            # Without the kept family the same package could only be chosen manually.
            unkept = check_updates({core_key: {k: v for k, v in packages[core_key].items() if k != "family"}})
        self.assertEqual((checked[core_key]["state"], checked[core_key]["candidate"]["name"]), ("Available", "Spoken-Forever-v5.zip"))
        self.assertEqual((checked[audio_key]["state"], checked[audio_key]["candidate"]["name"]),
                         ("Available", "SpokenAudioEnglish-1.3.0.zip"))
        self.assertEqual(unkept[core_key]["state"], "Choose manually")
        # A mixed generic ZIP (audio plus core) is still refused as core's update.
        self.release(21, "v4.1", "download (1).zip", ["LibSpokenShared", "Spoken", "SpokenAudioGerman"])
        with self.assertRaisesRegex(StewardError, "cannot drop one of its folders or add a folder named like another"):
            self.flow.prepare(SPOKEN, path=self.root / "download (1).zip", package_id=core_key)

    def test_unidentified_manual_zip_is_not_assigned_to_the_only_package_at_the_project(self):
        from addon_files import write_json
        from addon_workflow import identity
        self.fixture()
        self.import_manual("Spoken-v3.12.0.zip")
        core_key, core = self.package_named("Spoken")
        self.assertEqual(core["family"], "spoken-v{version}.zip")
        # Unidentified names for a ZIP that ships English audio's folder beside core's own `Spoken`.
        mixed = ["download.zip", "download (1).zip", "download-2.zip"]
        for name in mixed:
            self.release(20, "english/v1.3.0", name, ["SpokenAudioEnglish", "Spoken"])
        # Also every core folder plus English audio: core still cannot take the audio folder.
        mixed.append("addon-main.zip")
        self.release(22, "english/v1.3.0", "addon-main.zip", ["Spoken", "SpokenContributions", "SpokenAudioEnglish"])
        self.release(21, "v3.12.1", "refresh.zip", ["Spoken", "SpokenContributions"])
        self.release(11, "v4", "Spoken-v4.zip", ["Spoken", "SpokenContributions"])
        self.release(8, "v4.1", "Spoken-Forever-v4.1.zip", ["Spoken", "SpokenContributions"])
        self.release(10, "english/v1.3.0", "SpokenAudioEnglish-1.3.0.zip", ["SpokenAudioEnglish", "Spoken"])
        records = self.library.read()["packages"]
        tree = lambda: {path.relative_to(self.game.addons): path.read_bytes()
                        for path in self.game.addons.rglob("*") if path.is_file()}
        files = tree()

        def unchanged():
            self.assertEqual(self.library.read()["packages"], records)
            self.assertEqual(tree(), files)
            self.assertEqual(self.owners(), {"Spoken": ["Spoken", "SpokenContributions"]})
            self.assertEqual(self.package_named("Spoken")[1]["family"], "spoken-v{version}.zip")
            self.assertFalse((self.game.addons / "SpokenAudioEnglish").exists())

        for name in mixed:
            with self.subTest(name=name):
                # The shared URL does not pick core: as its own addition the ZIP cannot take `Spoken`.
                with self.assertRaisesRegex(StewardError, "owned by Spoken") as raised:
                    self.flow.prepare(SPOKEN, path=self.root / name)
                self.assertEqual(raised.exception.issue_kind, "ownership")
                # Choosing core, the unidentified ZIP still cannot add audio or drop Contributions.
                with self.assertRaisesRegex(StewardError, "does not name Spoken's release family") as raised:
                    self.flow.prepare(SPOKEN, path=self.root / name, package_id=core_key)
                self.assertEqual(raised.exception.issue_kind, "ambiguous_identity")
                unchanged()
        # An unidentified copy of core's own layout is not assigned by the URL either.
        with self.assertRaisesRegex(StewardError, "owned by Spoken"):
            self.flow.prepare(SPOKEN, path=self.root / "refresh.zip")
        # Chosen explicitly, it refreshes core's own folders; apply re-checks a plan that swaps them.
        plan = self.flow.prepare(SPOKEN, path=self.root / "refresh.zip", package_id=core_key)
        self.assertEqual((plan["action"], plan["package_id"]), ("update", core_key))
        self.assertEqual(plan["before"], records[core_key])
        forged = {key: value for key, value in plan.items() if key != "id"}
        forged["imported"] = "download.zip"
        forged["preview"]["audit"]["addon_folders"] = ["SpokenAudioEnglish", "Spoken"]
        forged_id = identity(forged)
        write_json(self.flow.home / f"{forged_id}.json", forged | {"id": forged_id})
        with self.assertRaisesRegex(StewardError, "does not name Spoken's release family"):
            self.flow.apply(forged_id)
        unchanged()
        # A named sibling ZIP is still not core's update.
        with self.assertRaisesRegex(StewardError, "different package"):
            self.flow.prepare(SPOKEN, path=self.root / "SpokenAudioEnglish-1.3.0.zip", package_id=core_key)
        with self.assertRaisesRegex(StewardError, "owned by Spoken"):
            self.flow.prepare(SPOKEN, path=self.root / "SpokenAudioEnglish-1.3.0.zip")
        unchanged()
        # Named same-family ZIPs still update core, with or without a package choice.
        for archive, package_id in (("Spoken-v4.zip", None), ("Spoken-Forever-v4.1.zip", core_key)):
            update = self.flow.prepare(SPOKEN, path=self.root / archive, package_id=package_id)
            self.assertEqual((update["action"], update["package_id"]), ("update", core_key))
            self.flow.apply(update["id"])
        self.assertEqual(self.owners(), {"Spoken": ["Spoken", "SpokenContributions"]})
        self.assertEqual((self.game.addons / "SpokenContributions/code.lua").read_text(), "-- v4.1")
        self.assertFalse((self.game.addons / "SpokenAudioEnglish").exists())

    def test_manual_core_zip_shipping_a_library_is_named_after_its_family_folder(self):
        from collection_recipe import family_layout, package_identity
        from portable_steward.publishers import check_updates, own_folder
        # Audit folders sort the shipped library first; the file name's family designates `Spoken`.
        self.fixture(("LibSpokenShared", "Spoken"))
        publisher_v4 = self.release(11, "v4.0.0", "Spoken-v4.0.0.zip", ["LibSpokenShared", "Spoken"])
        self.release(8, "v4.1", "Spoken-Forever-v4.1.zip", ["LibSpokenShared", "Spoken"])
        library = self.release(9, "lib/v4", "LibSpokenShared-v4.zip", ["LibSpokenShared"])
        self.release(7, "lib/v1.0", "LibSpokenShared-1.0.zip", ["LibSpokenShared"])
        self.import_manual("Spoken-v3.12.0.zip")
        key, core = self.package_named("Spoken")
        self.assertEqual(self.owners(), {"Spoken": ["LibSpokenShared", "Spoken"]})
        self.assertEqual((core["asset"] or None, core["family"], own_folder(core)), (None, "spoken-v{version}.zip", "Spoken"))
        row = package_identity(core)
        self.assertEqual((row["family"], row["primary_folder"], row["bundled_folders"]),
                         ("spoken-v{version}.zip", "Spoken", ["LibSpokenShared"]))
        self.assertEqual(family_layout({key: core})[0][key]["primary_folder"], "Spoken")
        # A record an earlier build named after the library still follows its recorded family.
        misnamed = core | {"name": "LibSpokenShared"}
        self.assertEqual((own_folder(misnamed), package_identity(misnamed)["bundled_folders"]), ("Spoken", ["LibSpokenShared"]))
        records = self.library.read()["packages"]
        tree = lambda: {path.relative_to(self.game.addons): path.read_bytes()
                        for path in self.game.addons.rglob("*") if path.is_file()}
        files = tree()
        download, releases = self.flows([library, publisher_v4, self.core])
        with download, releases:
            # The library's own ZIP, manual or from the catalogue, is a different package, not core's update.
            for name in ("LibSpokenShared-v4.zip", "LibSpokenShared-1.0.zip"):
                with self.subTest(name=name):
                    with self.assertRaisesRegex(StewardError, "different package") as raised:
                        self.flow.prepare(SPOKEN, path=self.root / name, package_id=key)
                    self.assertEqual(raised.exception.issue_kind, "ambiguous_identity")
                    with self.assertRaisesRegex(StewardError, "owned by Spoken") as raised:
                        self.flow.prepare(SPOKEN, path=self.root / name)
                    self.assertEqual(raised.exception.issue_kind, "ownership")
            with self.assertRaisesRegex(StewardError, "different package") as raised:
                self.flow.prepare(SPOKEN, asset=library, package_id=key)
            self.assertEqual(raised.exception.issue_kind, "ambiguous_identity")
            with self.assertRaisesRegex(StewardError, "owned by Spoken"):
                self.flow.prepare(SPOKEN, asset=library)
            self.assertEqual(self.library.read()["packages"], records)
            self.assertEqual(tree(), files)
            available = check_updates({key: core})[key]
            self.assertEqual((available["state"], available["candidate"]["name"]), ("Available", "Spoken-v4.0.0.zip"))
            with patch("addon_workflow.publishers.releases", return_value=[library]):
                only_library = check_updates({key: core})[key]
            self.assertEqual((only_library["state"], only_library["candidate"], only_library.get("issue_kind")),
                             ("Choose manually", None, "ambiguous_identity"))
            # Core's family, manual or from the publisher, updates core and keeps `Spoken`.
            manual = self.flow.prepare(SPOKEN, path=self.root / "Spoken-v4.0.0.zip")
            self.assertEqual((manual["action"], manual["package_id"], manual["preview"]["name"]), ("update", key, "Spoken"))
            update = self.flow.prepare(SPOKEN, asset=publisher_v4)
            self.assertEqual((update["action"], update["package_id"], update["preview"]["name"]), ("update", key, "Spoken"))
            self.flow.apply(update["id"])
            forever = self.flow.prepare(SPOKEN, path=self.root / "Spoken-Forever-v4.1.zip", package_id=key)
            self.assertEqual((forever["action"], forever["package_id"]), ("update", key))
            self.flow.apply(forever["id"])
        self.assertEqual(self.owners(), {"Spoken": ["LibSpokenShared", "Spoken"]})
        self.assertEqual((self.game.addons / "Spoken/code.lua").read_text(), "-- v4.1")
        _, core = self.package_named("Spoken")
        self.assertEqual((core["family"], own_folder(core), package_identity(core)["bundled_folders"]),
                         ("spoken-forever-v{version}.zip", "Spoken", ["LibSpokenShared"]))
        # Still no library-only ZIP can take core's place or drop `Spoken`.
        with self.assertRaisesRegex(StewardError, "different package"):
            self.flow.prepare(SPOKEN, path=self.root / "LibSpokenShared-v4.zip", package_id=key)
        self.assertTrue((self.game.addons / "Spoken/Spoken.toc").is_file())

    def test_shared_library_stays_with_the_family_that_ships_it(self):
        from collection_recipe import family_layout
        self.fixture(("Spoken", "SpokenContributions", "LibSpokenShared"))
        english = self.release(6, "english/v1.3.0", "SpokenAudioEnglish-1.3.0.zip", ["SpokenAudioEnglish", "LibSpokenShared"])
        recipe = {"format": "addonwell-collection", "schema_version": 2, "name": "Spoken", "game": "wow-forever", "addons": [
            {"name": "Spoken", "url": SPOKEN, "channel": "stable", "family": "spoken-v{version}.zip"},
            {"name": "Spoken English Audio", "url": SPOKEN, "channel": "stable", "family": "spokenaudioenglish-{version}.zip"}]}
        download, releases = self.flows([english, self.german, self.core])
        with download, releases:
            # Two additions shipping one library: only one may own it, so the second needs review.
            batch = self.flow.prepare_collection(recipe, [0, 1])
            self.assertEqual(len(batch["plans"]), 1)
            self.assertIn("LibSpokenShared", batch["attention"][0]["reason"])
            self.install(self.core)
            later = self.flow.prepare_collection(recipe, [1])
        self.assertEqual(later["plans"], [])
        self.assertIn("owned by Spoken", later["attention"][0]["reason"])
        self.assertEqual(self.owners(), {"Spoken": ["LibSpokenShared", "Spoken", "SpokenContributions"]})
        layout, totals = family_layout(self.library.read()["packages"])
        row, = layout.values()
        self.assertEqual((row["primary_folder"], sorted(row["bundled_folders"])), ("Spoken", ["LibSpokenShared", "SpokenContributions"]))
        self.assertEqual(totals, {"projects": 1, "packages": 1, "folders": 3})

    def test_shared_library_zip_cannot_replace_the_family_that_ships_it(self):
        from addon_files import read_json, write_json
        from addon_workflow import identity
        self.fixture(("Spoken", "SpokenContributions", "LibSpokenShared"))
        library = self.release(9, "lib/v1.0.0", "LibSpokenShared-1.0.0.zip", ["LibSpokenShared"])
        patch_release = self.release(4, "v3.12.1", "Spoken-v3.12.1.zip", ["Spoken", "SpokenContributions", "LibSpokenShared"])
        download, releases = self.flows([library, patch_release, self.core])
        with download, releases:
            self.install(self.core)
            key, = self.library.read()["packages"]
            # The package has no recorded asset (adopted or written by an older build).
            state = read_json(self.library.file)
            state["packages"][key]["asset"] = None
            write_json(self.library.file, state)
            tree = {path.relative_to(self.game.addons): path.read_bytes() for path in self.game.addons.rglob("*") if path.is_file()}
            # Its family does not name core's own folder: never core's update, and as an addition it
            # cannot take the library folder core owns.
            for package_id, refusal in ((None, "owned by Spoken"), (key, "different package")):
                with self.assertRaisesRegex(StewardError, refusal):
                    self.flow.prepare(SPOKEN, asset=library, package_id=package_id)
            # Apply re-checks a plan whose ZIP no longer contains the family's own folder.
            plan = self.flow.prepare(SPOKEN, asset=patch_release, package_id=key)
            self.assertEqual(plan["action"], "update")
            forged = {name: value for name, value in plan.items() if name != "id"}
            forged["preview"]["audit"]["addon_folders"] = ["LibSpokenShared"]
            forged_id = identity(forged)
            write_json(self.flow.home / f"{forged_id}.json", forged | {"id": forged_id})
            with self.assertRaisesRegex(StewardError, "does not contain Spoken"):
                self.flow.apply(forged_id)
        self.assertEqual(self.owners(), {"Spoken": ["LibSpokenShared", "Spoken", "SpokenContributions"]})
        self.assertEqual({path.relative_to(self.game.addons): path.read_bytes()
                          for path in self.game.addons.rglob("*") if path.is_file()}, tree)

    def test_removed_exact_release_or_family_needs_review(self):
        self.fixture()
        download, releases = self.flows([self.german, self.core])
        with download, releases:
            self.install(self.core)
            self.install(self.english)
            exported = self.flow.export_collection()["text"]
        audio_key, = [key for key, row in self.library.read()["packages"].items() if row["name"] == "SpokenAudioEnglish"]
        self.flow.apply(self.flow.remove_plan([audio_key])["id"])
        # The English family is gone from the publisher: no German or core ZIP is substituted.
        with download, releases:
            for shared in (False, True):
                result = self.flow.prepare_collection(exported, [1], shared_versions=shared)
                self.assertEqual(result["plans"], [], shared)
                self.assertEqual(len(result["attention"]), 1, shared)
        # The exact shared release was removed, though a newer English release exists.
        newer = self.release(7, "english/v1.4.0", "SpokenAudioEnglish-1.4.0.zip", ["SpokenAudioEnglish"])
        with patch("addon_workflow.publishers.releases", side_effect=lambda source, beta, tag=None: [] if tag else [newer]):
            exact = self.flow.prepare_collection(exported, [1], shared_versions=True)
        self.assertEqual(exact["plans"], [])
        self.assertIn("No matching public ZIP", exact["attention"][0]["reason"])
        self.assertEqual(self.owners(), {"Spoken": ["Spoken", "SpokenContributions"]})
        self.assertFalse((self.game.addons / "SpokenAudioGerman").exists())


class ProjectSpokenFlowTests(unittest.TestCase):
    """AW-10 through the project receipt-store writer (ProjectLibrary) with disposable game folders."""
    release, download, flows, install, owners, fixture = (
        SpokenLibraryFlowTests.release, SpokenLibraryFlowTests.download, SpokenLibraryFlowTests.flows,
        SpokenLibraryFlowTests.install, SpokenLibraryFlowTests.owners, SpokenLibraryFlowTests.fixture)
    test_missing_sibling_folder_keeps_its_owner = SpokenLibraryFlowTests.test_missing_sibling_folder_keeps_its_owner
    import_manual, package_named, assert_spoken_recipe_round_trips = (
        SpokenLibraryFlowTests.import_manual, SpokenLibraryFlowTests.package_named,
        SpokenLibraryFlowTests.assert_spoken_recipe_round_trips)
    test_manual_audio_beside_a_publisher_core_keeps_its_family_in_the_recipe = (
        SpokenLibraryFlowTests.test_manual_audio_beside_a_publisher_core_keeps_its_family_in_the_recipe)
    test_manually_imported_core_and_audio_export_two_families = (
        SpokenLibraryFlowTests.test_manually_imported_core_and_audio_export_two_families)
    test_manual_zips_at_a_shared_project_select_by_their_family = (
        SpokenLibraryFlowTests.test_manual_zips_at_a_shared_project_select_by_their_family)
    test_unidentified_refresh_of_a_chosen_package_keeps_its_known_family = (
        SpokenLibraryFlowTests.test_unidentified_refresh_of_a_chosen_package_keeps_its_known_family)
    assert_recorded_family = SpokenLibraryFlowTests.assert_recorded_family
    test_library_writer_keeps_a_known_family_when_a_change_names_none = (
        SpokenLibraryFlowTests.test_library_writer_keeps_a_known_family_when_a_change_names_none)
    test_generic_refresh_beside_a_sibling_family_keeps_name_family_and_update_match = (
        SpokenLibraryFlowTests.test_generic_refresh_beside_a_sibling_family_keeps_name_family_and_update_match)

    def setUp(self):
        import tempfile
        import live_replacement_transaction
        import workflow_project
        from addon_files import write_json
        from addon_workflow import Workflow
        temp = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        game_root = self.root / "other-user/_forever_"
        (game_root / "Interface/AddOns").mkdir(parents=True)
        write_json(self.root / "reports/session-state.json",
                   {"target": {"game_root": str(game_root), "build": "1.60.1.10000", "protected_folder": "ProtectedProject"}})
        write_json(self.root / "reports/addon-lock.json", {"packages": []})
        # Live-game gates (storage preflight, protected-project baseline) are out of scope here.
        for stub in (patch.object(live_replacement_transaction, "LIVE_RUNS", self.root / "backups/live-replacement"),
                     patch.object(workflow_project, "check_pending"),
                     patch.object(workflow_project.ProjectLibrary, "_closed"),
                     patch.object(workflow_project, "verify_protected")):
            stub.start()
            self.addCleanup(stub.stop)
        self.library = workflow_project.ProjectLibrary(self.root)
        self.assertIs(type(self.library), workflow_project.ProjectLibrary)
        self.game = self.library.game
        self.flow = Workflow(self.library)

    def locked(self):
        from harness_state import read_json
        return read_json(self.root / "reports/addon-lock.json")["packages"]

    def test_second_family_at_one_project_gets_its_own_package_record(self):
        self.fixture()
        download, releases = self.flows([self.german, self.english, self.core])
        with download, releases:
            self.assertEqual(self.install(self.core)["action"], "add")
            core_row, = self.locked()
            # Independently released English audio at the same project is a new package, not core.
            self.assertEqual(self.install(self.english)["action"], "add")
        rows = {row["key"]: row for row in self.locked() if row["package_status"] == "installed"}
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[core_row["key"]], core_row)  # key, name, folders and ownership intact
        audio_key, = set(rows) - {core_row["key"]}
        self.assertNotEqual(audio_key, core_row["key"])
        self.assertEqual(rows[audio_key]["folders"], ["SpokenAudioEnglish"])
        packages = self.library.read()["packages"]
        self.assertEqual(sorted(packages), sorted(rows))
        self.assertEqual(self.owners(), {"Spoken": ["Spoken", "SpokenContributions"],
                                         "SpokenAudioEnglish": ["SpokenAudioEnglish"]})
        inventory = self.library.recipe_inventory()
        self.assertEqual(sorted(inventory[core_row["key"]]["folders"]), ["Spoken", "SpokenContributions"])
        self.assertEqual(inventory[audio_key]["folders"], ["SpokenAudioEnglish"])
        exported = self.flow.export_collection()
        self.assertEqual(exported["counts"], {"projects": 1, "packages": 2, "folders": 3})
        self.assertEqual([row["name"] for row in exported["recipe"]["addons"]], ["Spoken", "SpokenAudioEnglish"])
        self.assertEqual(self.flow.import_collection(exported["text"])["already_installed"], 2)
        for folder in ("Spoken", "SpokenContributions", "SpokenAudioEnglish"):
            self.assertTrue((self.game.addons / folder / f"{folder}.toc").is_file(), folder)
        # Optional non-English audio released at the same project was never imported.
        self.assertFalse((self.game.addons / "SpokenAudioGerman").exists())

    def test_recipe_keeps_the_exact_selected_zip_for_an_exact_version_import(self):
        self.fixture()
        download, releases = self.flows([self.core])
        with download, releases:
            self.install(self.core)
        core, = self.locked()
        # The project store records the release tag page; the recipe still names the exact installed ZIP.
        self.assertEqual(core["publisher_file_url"], f"{SPOKEN}/releases/tag/v3.12.0")
        self.assertEqual(self.library.recipe_inventory()[core["key"]]["release_url"], core["publisher_file_url"])
        exported = self.flow.export_collection()
        row, = exported["recipe"]["addons"]
        self.assertEqual(row["release_url"], f"{SPOKEN}/releases/download/v3.12.0/Spoken-v3.12.0.zip")
        self.assertEqual(row["family"], "spoken-v{version}.zip")
        self.assertNotIn(str(self.root), exported["text"])
        self.flow.apply(self.flow.remove_plan([core["key"]])["id"])
        # The exact ZIP was removed; only a same-stem, differently named ZIP remains at that tag.
        substitute = self.release(9, "v3.12.0", "Spoken-Forever-v3.12.0.zip", ["Spoken", "SpokenContributions"])
        download, releases = self.flows([substitute, self.english])
        with download, releases:
            exact = self.flow.prepare_collection(exported["text"], [0], shared_versions=True)
            self.assertEqual(exact["plans"], [])
            self.assertEqual(len(exact["attention"]), 1)
            self.assertIn("No matching public ZIP", exact["attention"][0]["reason"])
            # An ordinary (non-exact) import still follows the family to its renamed ZIP.
            ordinary = self.flow.prepare_collection(exported["text"], [0])
            self.assertEqual([plan["version"] for plan in ordinary["plans"]], ["v3.12.0"])
            self.assertEqual(self.flow.load(ordinary["plans"][0]["plan"])["preview"]["asset"]["name"],
                             "Spoken-Forever-v3.12.0.zip")
        self.assertEqual(self.locked()[0]["package_status"], "removed")
        self.assertFalse((self.game.addons / "Spoken").exists())
        # While the exact ZIP is still published beside the substitute, it is the one selected.
        download, releases = self.flows([substitute, self.core])
        with download, releases:
            exact = self.flow.prepare_collection(exported["text"], [0], shared_versions=True)
            self.assertEqual(exact["attention"], [])
            plan, = exact["plans"]
            self.assertEqual(self.flow.load(plan["plan"])["preview"]["asset"]["name"], "Spoken-v3.12.0.zip")
            self.assertEqual(self.flow.apply_collection([plan["plan"]])["installed"], 1)
        installed, = [row for row in self.locked() if row["package_status"] == "installed"]
        self.assertEqual(installed["workflow_asset"]["name"], "Spoken-v3.12.0.zip")
        self.assertFalse((self.game.addons / "SpokenAudioEnglish").exists())

    def test_exact_import_without_a_recorded_asset_does_not_substitute_a_sibling_zip(self):
        from addon_files import write_json
        from harness_state import read_json
        self.fixture()
        download, releases = self.flows([self.core])
        with download, releases:
            self.install(self.core)
            with_asset = self.flow.export_collection()["text"]
        # Core has no recorded asset (adopted or written by an older build): export keeps the tag
        # page, but neither a family nor the exact ZIP link.
        lock = read_json(self.root / "reports/addon-lock.json")
        core, = lock["packages"]
        core["workflow_asset"] = None
        write_json(self.root / "reports/addon-lock.json", lock)
        exported = self.flow.export_collection()
        row, = exported["recipe"]["addons"]
        self.assertEqual(row["release_url"], f"{SPOKEN}/releases/tag/v3.12.0")
        self.assertNotIn("family", row)
        self.flow.apply(self.flow.remove_plan([core["key"]])["id"])
        # The exact ZIP was removed; only a sibling family's ZIP remains at that tag.
        sibling = self.release(9, "v3.12.0", "SpokenAudioEnglish-v3.12.0.zip", ["SpokenAudioEnglish"])
        download, releases = self.flows([sibling, self.english])
        with download, releases:
            exact = self.flow.prepare_collection(exported["text"], [0], shared_versions=True)
        self.assertEqual(exact["plans"], [])
        attention, = exact["attention"]
        self.assertEqual((attention["name"], attention["family"]), ("Spoken", None))
        self.assertIn("does not record which ZIP", attention["reason"])
        self.assertEqual([row["package_status"] for row in self.locked()], ["removed"])
        self.assertFalse((self.game.addons / "SpokenAudioEnglish").exists())
        self.assertFalse((self.game.addons / "Spoken").exists())
        # A recipe that recorded the exact ZIP still selects it beside the sibling at that tag.
        download, releases = self.flows([sibling, self.core])
        with download, releases:
            exact = self.flow.prepare_collection(with_asset, [0], shared_versions=True)
            self.assertEqual(exact["attention"], [])
            plan, = exact["plans"]
            self.assertEqual(self.flow.load(plan["plan"])["preview"]["asset"]["name"], "Spoken-v3.12.0.zip")
            self.assertEqual(self.flow.apply_collection([plan["plan"]])["installed"], 1)
        self.assertEqual(self.owners(), {"Spoken": ["Spoken", "SpokenContributions"]})
        self.assertFalse((self.game.addons / "SpokenAudioEnglish").exists())

    def test_family_layout_change_removes_a_dropped_bundled_folder(self):
        from addon_files import write_json
        self.fixture()
        patch_release = self.release(4, "v3.12.1", "Spoken-v3.12.1.zip", ["Spoken", "SpokenContributions"])
        renamed = self.release(5, "v3.13.0", "Spoken-v3.13.0.zip", ["Spoken", "SpokenVoices"])
        download, releases = self.flows([renamed, patch_release, self.core])
        with download, releases:
            self.install(self.core)
            # A receipt store that records the bundled component as its own `bundled_by` row.
            core, = self.locked()
            child = {"key": "spoken-contributions", "name": "Spoken Contributions", "version": core["version"],
                     "source_url": SPOKEN, "folders": ["SpokenContributions"], "package_status": "installed",
                     "outcome": "installed", "bundled_by": core["key"]}
            write_json(self.root / "reports/addon-lock.json", {"packages": [core | {"folders": ["Spoken"]}, child]})
            self.assertEqual(self.owners(), {"Spoken": ["Spoken", "SpokenContributions"]})
            self.assertEqual({key: row["folders"] for key, row in self.library.recipe_inventory().items()},
                             {key: list(row["folders"]) for key, row in self.library.read()["packages"].items()})
            # A release that still ships the bundled folder updates its owner and keeps the bundled row.
            self.assertEqual(self.install(patch_release)["action"], "update")
            self.assertEqual([row["package_status"] for row in self.locked()], ["installed", "installed"])
            self.assertEqual((self.game.addons / "SpokenContributions/code.lua").read_text(), "-- v3.12.1")
            # A later release of the same family no longer ships the bundled folder.
            update = self.install(renamed)
        self.assertEqual((update["action"], update["package_id"]), ("update", core["key"]))
        self.assertFalse((self.game.addons / "SpokenContributions").exists())
        self.assertTrue((self.game.addons / "SpokenVoices/SpokenVoices.toc").is_file())
        rows = {row["key"]: row for row in self.locked()}
        self.assertEqual(rows["spoken-contributions"]["package_status"], "removed")
        self.assertEqual(rows[core["key"]]["folders"], ["Spoken", "SpokenVoices"])
        inventory = self.library.recipe_inventory()
        read = self.library.read()["packages"]
        self.assertEqual({key: row["folders"] for key, row in inventory.items()},
                         {key: list(row["folders"]) for key, row in read.items()})
        self.assertEqual(self.owners(), {"Spoken": ["Spoken", "SpokenVoices"]})
        self.assertEqual(self.flow.export_collection()["counts"], {"projects": 1, "packages": 1, "folders": 2})
