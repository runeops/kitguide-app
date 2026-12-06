"""Shared contract exercised without publishers, Codex, or a real game."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from addon_files import StewardError, digest
from addon_workflow import Workflow, link
from portable_steward.library import Game, Library


class WorkflowTests(unittest.TestCase):
    def test_questie_database_toc_requires_exact_publisher_and_digest(self):
        path = self.root / 'questie.zip'
        with ZipFile(path, 'w') as z:
            z.writestr('QuestieDB/QuestieDB_Forever.toc', '## Interface: 16001\n' + '# data\n' * 160000)
        args = dict(name='Questie', source='https://github.com/Questie/Questie', asset={'sha256':digest(path)})
        self.assertEqual(self.library.inspect(path, **args)['audit']['addon_folders'], ['QuestieDB'])
        with self.assertRaisesRegex(StewardError, 'QuestieDB_Forever.toc'):
            self.library.inspect(path, **(args | {'source':'https://github.com/other/addon'}))
        with self.assertRaisesRegex(StewardError, 'publisher digest'):
            self.library.inspect(path, **(args | {'asset':{'sha256':'0'*64}}))

    def test_github_release_tags_with_slashes(self):
        selected = link("https://github.com/owner/repo/releases/download/spoken/v3.9.0/Spoken-3.9.0.zip")
        self.assertEqual(selected["tag"], "spoken/v3.9.0")
        self.assertEqual(link("https://github.com/owner/repo/releases/tag/bundle/v12.9.0%2Bv1.1.1")["tag"], "bundle/v12.9.0+v1.1.1")

    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=ROOT / "tests")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.game = Game(self.root / "other-user/_forever_", "1.60.1.10000")
        self.game.addons.mkdir(parents=True)
        self.library = Library(self.root / "private", self.game)
        self.flow = Workflow(self.library)
        self.find = patch.object(Game, "find", return_value=self.game)
        self.closed = patch.object(Game, "require_closed")
        self.find.start()
        self.close_check = self.closed.start()
        self.addCleanup(self.find.stop)
        self.addCleanup(self.closed.stop)

    def archive(self, version, folder="Example", dependency=""):
        path = self.root / f"{folder}-{version}.zip"
        with ZipFile(path, "w") as z:
            z.writestr(f"{folder}/{folder}.toc", f"## Interface: 16001\n## Version: {version}\n## Dependencies: {dependency}\n")
            z.writestr(f"{folder}/code.lua", "-- " + version)
        return path

    def install(self, version, folder="Example", dependency="", key=None):
        plan = self.flow.prepare("Local ZIP", path=self.archive(version, folder, dependency), package_id=key)
        self.flow.apply(plan["id"])
        return next(k for k,v in self.library.read()["packages"].items() if folder in v["folders"])

    def publisher_release(self, path):
        source = "https://github.com/example/addon"
        return source, {"id": 8, "version": "v2", "name": path.name, "size": path.stat().st_size,
                        "url": f"{source}/releases/download/v2/{path.name}", "sha256": digest(path), "notes": ""}

    def test_exact_publisher_archive_can_be_prepared_offline_but_apply_checks_game(self):
        key = self.install("1")
        archive = self.archive("2")
        source, asset = self.publisher_release(archive)
        # Associate the initial local ZIP with this exact publisher through the approved path.
        self.flow.switch_source(key, source)
        cached = self.flow.cache / (asset["sha256"] + ".zip")
        cached.write_bytes(archive.read_bytes())
        with patch("addon_workflow.publishers.download", side_effect=OSError("offline")) as download:
            plan = self.flow.prepare(source, asset=asset, package_id=key)
        download.assert_not_called()
        self.assertEqual(plan["preview"]["archive"], str(cached))
        self.close_check.side_effect = StewardError("WoW is open")
        with self.assertRaisesRegex(StewardError, "WoW is open"):
            self.flow.apply(plan["id"])

    def test_cache_corruption_replaced_only_after_successful_download_and_review(self):
        archive = self.archive("2")
        source, asset = self.publisher_release(archive)
        cached = self.flow.cache / (asset["sha256"] + ".zip")
        corrupt = b"x" * asset["size"]
        cached.write_bytes(corrupt)
        with patch("addon_workflow.publishers.download", side_effect=OSError("offline")):
            with self.assertRaisesRegex(StewardError, "offline"):
                self.flow.prepare(source, asset=asset)
        self.assertEqual(cached.read_bytes(), corrupt)

        def download(_, target, __):
            target.write_bytes(archive.read_bytes())

        with patch("addon_workflow.publishers.download", side_effect=download) as transfer:
            with patch.object(self.library, "review", side_effect=StewardError("review failed")):
                with self.assertRaisesRegex(StewardError, "review failed"):
                    self.flow.prepare(source, asset=asset)
            self.assertEqual(cached.read_bytes(), corrupt)
            self.flow.prepare(source, asset=asset)
        self.assertEqual(transfer.call_count, 2)
        self.assertEqual(cached.read_bytes(), archive.read_bytes())

    def test_cache_misses_without_exact_publisher_evidence(self):
        archive = self.archive("2")
        source, asset = self.publisher_release(archive)
        (self.flow.cache / (asset["sha256"] + ".zip")).write_bytes(archive.read_bytes())
        with patch("addon_workflow.publishers.download", side_effect=OSError("offline")) as download:
            with self.assertRaisesRegex(StewardError, "offline"):
                self.flow.prepare(source, asset=asset | {"sha256": None})
            with self.assertRaisesRegex(StewardError, "published ZIP"):
                self.flow.prepare("https://github.com/other/addon", asset=asset)
        download.assert_called_once()
        self.assertIsNone(self.flow.cached_publisher_archive(link(source + "/releases/tag/v3"), asset))
        self.assertIsNone(self.flow.cached_publisher_archive(link(source), asset | {"size": asset["size"] + 1}))
        self.assertIsNone(self.flow.cached_publisher_archive(link("https://curseforge.com/wow/addons/example"), asset))

    def test_exact_manual_zip_choice_is_checked_even_with_cached_publisher_release(self):
        archive = self.archive("2")
        source, asset = self.publisher_release(archive)
        (self.flow.cache / (asset["sha256"] + ".zip")).write_bytes(archive.read_bytes())
        with self.assertRaisesRegex(StewardError, "does not match the selected publisher release"):
            self.flow.prepare(source, asset=asset, path=self.archive("1"))

    def test_transfer_space_checked_before_download_or_import_but_not_cache_hit(self):
        archive = self.archive("2")
        source, asset = self.publisher_release(archive)
        error = StewardError("low space", issue_kind="low_space")
        with patch("addon_workflow.require_space", side_effect=error) as space, \
             patch("addon_workflow.publishers.download") as download, \
             patch("addon_workflow.publishers.import_zip") as import_zip:
            with self.assertRaisesRegex(StewardError, "low space"):
                self.flow.prepare(source, asset=asset)
            with self.assertRaisesRegex(StewardError, "low space"):
                self.flow.prepare("Local ZIP", path=archive)
            cached = self.flow.cache / (asset["sha256"] + ".zip")
            cached.write_bytes(archive.read_bytes())
            self.flow.prepare(source, asset=asset)
        self.assertEqual([call.args[0][1] for call in space.call_args_list], [asset["size"], asset["size"]])
        download.assert_not_called()
        import_zip.assert_not_called()

    def test_add_update_remove_reinstall_and_preserve_settings(self):
        settings = self.game.root / "WTF/data.lua"
        settings.parent.mkdir()
        settings.write_text("keep me")
        key = self.install("1")
        self.install("2", key=key)
        self.assertEqual(self.library.read()["packages"][key]["version"], "2")
        plan = self.flow.remove_plan([key])
        self.assertGreater(plan["bytes"], 0)
        self.flow.apply(plan["id"])
        self.assertFalse((self.game.addons / "Example").exists())
        self.assertEqual(settings.read_text(), "keep me")
        self.install("3")
        self.assertFalse(self.library.read()["pending"])

    def test_collection_adds_shared_publisher_family_without_replacing_core(self):
        source = "https://github.com/example/spoken"
        archives = {}

        def release(identifier, folder, version):
            archive = self.archive(version, folder)
            tag = f"v{version}"
            url = f"{source}/releases/download/{tag}/{archive.name}"
            archives[url] = archive
            return {"id": identifier, "name": archive.name, "size": archive.stat().st_size, "version": tag,
                    "url": url, "changelog_url": f"{source}/releases/tag/{tag}", "notes": "", "beta": False}

        def download(asset, target, progress):
            target.write_bytes(archives[asset["url"]].read_bytes())

        core, latest, shared = release(1, "Spoken", "1.0"), release(3, "SpokenAudio", "3.0"), release(2, "SpokenAudio", "2.0")
        recipe = {"format": "addonwell-collection", "schema_version": 2, "name": "Spoken",
                  "game": "wow-forever", "addons": [{"name": "English audio", "url": source, "channel": "stable",
                                  "family": "spokenaudio-{version}.zip", "shared_version": "v2.0"}]}
        with patch("addon_workflow.publishers.download", side_effect=download), \
             patch("addon_workflow.publishers.releases", return_value=[latest, shared, core]):
            self.flow.apply(self.flow.prepare(source, asset=core)["id"])
            before = (self.game.addons / "Spoken/code.lua").read_bytes()
            with patch("addon_workflow.publishers.releases", return_value=[latest, core]):
                unavailable = self.flow.prepare_collection(recipe, [0], shared_versions=True)
            self.assertEqual(unavailable["plans"], [])
            self.assertIn("requested release", unavailable["attention"][0]["reason"])
            prepared = self.flow.prepare_collection(recipe, [0], shared_versions=True)
            self.assertEqual(prepared["attention"], [])
            self.assertEqual(prepared["plans"][0]["version"], "v2.0")
            select, = [row["plan"] for row in prepared["plans"]]
            self.assertEqual(self.flow.apply_collection([select])["installed"], 1)
            self.assertEqual(self.flow.import_collection(recipe)["rows"][0]["status"], "already_installed")
            self.assertTrue(self.flow.apply_collection([select])["failed"])
            self.assertEqual((self.game.addons / "Spoken/code.lua").read_bytes(), before)
            self.assertEqual((self.game.addons / "SpokenAudio/code.lua").read_bytes(), b"-- 2.0")

    def test_exact_import_does_not_resolve_a_plain_project_without_a_shared_release(self):
        with patch.object(self.flow, "resolve") as resolve:
            result = self.flow.prepare_collection("https://github.com/example/addon", [0], shared_versions=True)
        resolve.assert_not_called()
        self.assertEqual(result["plans"], [])
        self.assertIn("no exact shared release or version", result["attention"][0]["reason"])

    def test_stale_or_tampered_plan_does_not_mutate(self):
        key = self.install("1")
        plan = self.flow.remove_plan([key])
        self.install("2", key=key)
        with self.assertRaisesRegex(StewardError, "changed after review"):
            self.flow.apply(plan["id"])
        plan = self.flow.remove_plan([key])
        path = self.flow.home / f"{plan['id']}.json"
        record = json.loads(path.read_text())
        record["folders"] = ["Unrelated"]
        path.write_text(json.dumps(record))
        with self.assertRaisesRegex(StewardError, "plan changed"):
            self.flow.apply(plan["id"])
        self.assertTrue((self.game.addons / "Example").exists())

    def test_open_game_blocks_all_writes_but_preparation_works(self):
        self.close_check.side_effect = StewardError("WoW is open")
        plan = self.flow.prepare("Local ZIP", path=self.archive("1"))
        before = sorted(str(p) for p in self.game.root.rglob("*"))
        with self.assertRaisesRegex(StewardError, "WoW is open"):
            self.flow.apply(plan["id"])
        self.assertEqual(before, sorted(str(p) for p in self.game.root.rglob("*")))

    def test_shared_dependency_removal_and_bulk_removal(self):
        framework = self.install("1", "Framework")
        dependent = self.install("1", "Dependent", "Framework")
        with self.assertRaisesRegex(StewardError, "depends"):
            self.flow.remove_plan([framework])
        plan = self.flow.remove_plan([framework, dependent])
        self.flow.apply(plan["id"])
        self.assertEqual(self.library.read()["packages"], {})

    def test_recovery_restores_files_and_ownership_after_interruption(self):
        key = self.install("1")
        plan = self.flow.prepare("Local ZIP", path=self.archive("2"), package_id=key)
        import portable_steward.library as module
        original = module.write_json
        def interrupt(path, data):
            if path == self.library.file and not data["pending"]:
                raise OSError("interruption before ownership commit")
            original(path, data)
        with patch.object(module, "write_json", side_effect=interrupt):
            with self.assertRaises(OSError):
                self.flow.apply(plan["id"])
        self.assertEqual((self.game.addons / "Example/code.lua").read_text(), "-- 2")
        Workflow(self.library).recover()
        self.assertEqual((self.game.addons / "Example/code.lua").read_text(), "-- 1")
        self.assertEqual(self.library.read()["packages"][key]["version"], "1")

    def test_exact_publisher_links_and_rejected_hosts(self):
        self.assertEqual(link("https://github.com/owner/addon/releases/tag/v1.2")['tag'], "v1.2")
        self.assertEqual(link("https://www.curseforge.com/wow/addons/example/files/123")['file_id'], 123)
        self.assertTrue(link("https://github.com/owner/addon/releases/download/v1/a.zip")["asset_url"].endswith("a.zip"))
        for url in ("https://localhost/a", "http://github.com/a/b", "https://github.com@evil.test/a/b",
                    "https://github.com/a/../b", "https://github.com:443/a/b", "https://github.com/a/b?x=y"):
            with self.assertRaises((StewardError, ValueError), msg=url):
                link(url)

    def test_exact_release_lookup_not_latest(self):
        with patch("portable_steward.publishers.releases", return_value=[{"id": 7}]) as lookup:
            result = self.flow.resolve("https://github.com/owner/addon/releases/tag/v1")
        lookup.assert_called_once_with("https://github.com/owner/addon", True, tag="v1")
        self.assertEqual(result["releases"], [{"id": 7}])

    def test_aw13_pasted_link_addition_records_the_repository_id(self):
        archive = self.archive("2")
        source, asset = self.publisher_release(archive)
        with patch("addon_workflow.publishers.download", side_effect=lambda _, target, __: target.write_bytes(archive.read_bytes())):
            plan = self.flow.prepare(source, asset=asset | {"project_id": 31})
            self.assertEqual(plan["preview"]["provider_identity"],
                             {"provider": "github", "project_id": 31, "url": source, "aliases": []})
            self.flow.apply(plan["id"])
        row, = self.library.read()["packages"].values()
        self.assertEqual(row["provider_identity"]["project_id"], 31)
        # An asset whose link names another repository is not this address's release, ID or not.
        with self.assertRaisesRegex(StewardError, "publisher"):
            self.flow.prepare("https://github.com/other/addon", asset=asset | {"project_id": 31})

    def test_curseforge_normal_manual_fallback_preserves_file_link(self):
        result = self.flow.resolve("https://curseforge.com/wow/addons/example/files/123")
        self.assertTrue(result["manual"])
        self.assertTrue(result["url"].endswith("/files/123"))
