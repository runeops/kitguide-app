"""AW-09: typed, run-bound evidence. Narrative never satisfies a kind, artifacts must match their receipt and corroborate
its facts, no committed receipt passes the gate, and no malformed value can crash or pass it."""
import copy
import json
from pathlib import Path
import struct
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_aw09_gate import (FIXTURES, INSTALL, RunTest, artifact, codes, dump, jpeg, mp4, noise, png,  # noqa: E402
                            recipient_run, temporary, wa, webm, webp)


def changed(name, kind, **fields):
    """A plan change that edits the JSON artifact of one kind in one case."""
    def change(steps):
        for index, (item_kind, payload) in enumerate(steps[name]):
            if item_kind == kind:
                steps[name][index] = (kind, {**copy.deepcopy(payload), **fields})
    return change


class ContentTests(RunTest):  # row (a2)
    def check(self, kind, data, receipt=None):
        root = temporary(self)
        (root / "evidence").mkdir()
        (root / "evidence/item").write_bytes(data)
        ref = {"path": "evidence/item", "sha256": wa.hashlib.sha256(data).hexdigest(), "kind": kind}
        return wa.check_artifact(root, ref, receipt)[0]

    def test_narrative_text_never_satisfies_any_kind(self):
        texts = [b"AW-09 evidence: install passed, verified by hand.\n" * 200, b'{"note": "passed"}',
                 json.dumps({"schema": wa.EVIDENCE_SCHEMA, "run_id": "0" * 32, "note": "passed"}).encode()]
        texts += [path.read_bytes() for path in sorted((FIXTURES / "evidence").iterdir())]
        for kind in wa.KINDS:
            for text in texts:
                with self.subTest(kind=kind, text=text[:30]):
                    self.assertEqual(self.check(kind, text), "evidence_content_invalid")

    def test_media_needs_a_real_structure_and_a_plausible_size(self):  # structural detail: test_aw09_media.py
        for kind, data in (("screen_capture", png()), ("screen_capture", jpeg()), ("screen_capture", webp()),
                           ("screen_recording", mp4()), ("screen_recording", webm())):
            with self.subTest(kind=kind, head=data[:12]):
                self.assertIsNone(self.check(kind, data))
        padded_png = (wa.PNG + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", 1280, 720) + b"\x08\x02\x00\x00\x00").ljust(8192, b"\0")
        for kind, data in (("screen_capture", padded_png), ("screen_capture", b"\xff\xd8\xff\xe0".ljust(5000, b"\0")),
                           ("screen_capture", (b"RIFF" + struct.pack("<I", 4992) + b"WEBPVP8 ").ljust(5000, b"\0")),
                           ("screen_capture", png()[:3000]), ("screen_capture", b"GIF89a".ljust(8192, b"\0")), ("screen_capture", mp4()),
                           ("screen_recording", (struct.pack(">I", 24) + b"ftypisom" + b"\x00" * 12).ljust(70000, b"\0")),
                           ("screen_recording", b"\x1a\x45\xdf\xa3".ljust(70000, b"\0")), ("screen_recording", png()),
                           ("screen_recording", mp4(payload=noise(1000))), ("screen_recording", b"\0" * 70000)):
            with self.subTest(kind=kind, head=data[:12]):
                self.assertEqual(self.check(kind, data), "evidence_content_invalid")

    def test_engine_transcripts_are_non_empty_json_lines(self):
        def transcript(*exchanges):
            return json.dumps(artifact("engine_exchange", exchanges=list(exchanges))).encode()
        good = {"requests": ['{"id": 1, "action": "snapshot", "payload": {}}'], "replies": ['{"id": 1, "ok": true, "fraction": 0.5}'], "exit": 0}
        self.assertIsNone(self.check("engine_exchange", transcript(good)))
        self.assertIsNone(self.check("engine_exchange", transcript({**good, "replies": [], "exit": 1})))  # a crash is still a record
        for broken in ((), ({**good, "requests": []},), ({**good, "requests": ["snapshot please"]},), ({**good, "replies": ["[1]"]},),
                       ({**good, "replies": ['{"id": 1, "id": 2}']},), ({**good, "requests": ['{"x": NaN}']},)):
            with self.subTest(broken=broken):
                self.assertEqual(self.check("engine_exchange", transcript(*broken)), "evidence_content_invalid")

    def test_json_artifacts_are_strict_closed_and_typed(self):
        good = artifact("transaction_receipt", transaction_id="1" * 32, operation="install", installation_path=INSTALL, addon="Fixture",
                        expected_version="1", installed_version="1", receipt_id="r", outcome="completed",
                        completed_at="2026-11-27T10:19:00Z", retained={}, folders=["Fixture"], pending_updates=[], updated_addons=[])
        self.assertIsNone(self.check("transaction_receipt", json.dumps(good).encode()))
        text = json.dumps(good)
        broken = [{**good, "extra": True}, {k: v for k, v in good.items() if k != "receipt_id"}, {**good, "kind": "folder_hashes"},
                  {**good, "schema": "other/1"}, {**good, "run_id": "0123"}, {**good, "run_id": []}, {**good, "outcome": "ok"},
                  {**good, "operation": ["install"]}, {**good, "retained": []}, {**good, "retained": {"a": "A" * 64}},
                  {**good, "retained": {"": "a" * 64}}, {**good, "installation_path": None}, [good], None,
                  {k: v for k, v in good.items() if k != "folders"}, {**good, "folders": None}, {**good, "pending_updates": {}},
                  {**good, "updated_addons": [1]}]
        raws = [json.dumps(item).encode() for item in broken] + [
            text.replace('"retained": {}', '"retained": {}, "retained": {}').encode(), text.replace('"1"', "1.0", 1).encode(),
            text.replace('"1"', "NaN", 1).encode(), b"\xff" + text.encode(), b"[" * 100000]
        for raw in raws:
            with self.subTest(raw=raw[:60]):
                self.assertEqual(self.check("transaction_receipt", raw), "evidence_content_invalid")

    def test_artifacts_are_bound_to_this_run(self):
        root = temporary(self)
        receipt = recipient_run(root, changed("install", "transaction_receipt", run_id="f" * 32))
        verdict = self.gate(receipt, root)
        self.assertEqual(codes(verdict), {"evidence_run_mismatch", "case_missing_evidence_kind", "evidence_transaction_mismatch"})
        other_run = self.mutated(lambda r: r.update(run_id="e" * 32))
        self.assertTrue({"evidence_run_mismatch", "environment_without_evidence"} <= codes(self.gate(other_run)))

    def test_every_record_names_the_recorded_installation(self):
        for name, kind in (("install", "transaction_receipt"), ("protected_content_survives", "folder_hashes"),
                           ("cold_update_all_and_play", "launch_log"), ("browser_route_firefox", "browser_download_receipt")):
            for path in ("E:\\Other\\_retail_", "D:\\Games\\WORLDO~1\\_retail_"):
                with self.subTest(name=name, path=path):
                    root = temporary(self)
                    verdict = self.gate(recipient_run(root, changed(name, kind, installation_path=path)), root)
                    self.assertIn("evidence_contradicts_receipt", codes(verdict, name))

    def test_the_environment_scan_must_describe_this_recipient(self):
        from test_aw09_gate import BUILDER, ROOTS, scan_artifact
        for change in ({"account_sha256": BUILDER["account_sha256"]}, {"profile_path": BUILDER["profile_path"]},
                       {"home_path": "C:\\Users\\friend\\AppData\\Local\\Elsewhere"}, {"local_data_path": "C:\\Users\\FRIEND~1"},
                       {"roots": {**ROOTS, "app_local": "C:\\Users\\friend\\AppData\\Local\\Other"}},
                       {"roots": {**ROOTS, "roaming_addonwell": "C:\\Users\\builder\\AppData\\Roaming\\Kitguide"}}):
            with self.subTest(change=change):
                root = temporary(self)
                verdict = self.gate(recipient_run(root, scan=scan_artifact(**change)), root)
                self.assertEqual(codes(verdict), {"evidence_contradicts_receipt", "environment_without_evidence"})

    def test_artifacts_must_be_about_their_case(self):
        single = {"operation": "install", "addon": "Fixture", "expected_version": "2.0.0", "installed_version": "2.0.0",
                  "pending_updates": [], "updated_addons": []}  # a well-formed single-addon receipt on the cold case
        for name, kind, fields in (("protected_content_survives", "folder_hashes", {"subject": "unknown_content"}),
                                   ("install", "transaction_receipt", {"operation": "update"}),
                                   ("cold_update_all_and_play", "transaction_receipt", single),
                                   ("browser_route_firefox", "browser_download_receipt", {"route": "chrome"}),
                                   ("manual_no_helper_route", "browser_download_receipt", {"route": "firefox"})):
            with self.subTest(name=name, fields=fields):
                root = temporary(self)
                verdict = self.gate(recipient_run(root, changed(name, kind, **fields)), root)
                self.assertIn("evidence_wrong_subject", codes(verdict, name))
                self.assertEqual(verdict["gate"], "failed")


class CorroborationTests(RunTest):  # row (a3)
    def test_facts_must_agree_with_their_artifacts(self):
        rows = {
            "install": [changed("install", "transaction_receipt", installed_version="0.9.0"),
                        changed("install", "transaction_receipt", outcome="failed")],
            "update": [changed("update", "transaction_receipt", retained={}),
                       changed("update", "transaction_receipt", retained={"Interface/AddOns/Fixture/main.lua": "b" * 64}),
                       changed("update", "transaction_receipt", expected_version="2.0.1")],
            "protected_content_survives": [changed("protected_content_survives", "folder_hashes", after={"Interface/AddOns/MyProject/MyProject.toc": "c" * 64}),
                                           changed("protected_content_survives", "folder_hashes", before={}, after={})],
            "unknown_content_survives": [changed("unknown_content_survives", "folder_hashes", after={})],
            "packaged_interruption_recovery": [changed("packaged_interruption_recovery", "folder_hashes", after={}),  # no folder either
                                               changed("packaged_interruption_recovery", "transaction_receipt", outcome="failed")],
            "cold_update_all_and_play": [
                changed("cold_update_all_and_play", "launch_log", launches=["2026-11-27T10:21:00Z", "2026-11-27T10:22:00Z"]),
                changed("cold_update_all_and_play", "launch_log", launches=[]),
                changed("cold_update_all_and_play", "launch_log", launches=["2026-11-27T05:19:00-05:00"]),
                changed("cold_update_all_and_play", "launch_log", battle_net_running_at_start=True),
                changed("cold_update_all_and_play", "launch_log", game_running_at_start=True),
                changed("cold_update_all_and_play", "transaction_receipt", outcome="failed")],
            "browser_route_firefox": [changed("browser_route_firefox", "browser_download_receipt", challenged=True),
                                      changed("browser_route_firefox", "browser_download_receipt", imported=False)],
            "manual_no_helper_route": [changed("manual_no_helper_route", "browser_download_receipt", helper_used=True),
                                       changed("manual_no_helper_route", "browser_download_receipt", imported=False)],
            "browser_route_chrome": [changed("browser_route_chrome", "browser_download_receipt", imported=False)],
        }
        for name, changes in rows.items():
            for index, change in enumerate(changes):
                with self.subTest(name=name, index=index):
                    root = temporary(self)
                    verdict = self.gate(recipient_run(root, change), root)
                    self.assertEqual(verdict["gate"], "failed")
                    # a challenge shown by the download receipt also makes the route need its challenge_observation
                    extra = {"case_missing_evidence_kind"} if (name, index) == ("browser_route_firefox", 0) else set()
                    # an empty recovered listing also covers none of the folders its transaction wrote
                    extra |= {"evidence_transaction_mismatch"} if (name, index) == ("packaged_interruption_recovery", 0) else set()
                    self.assertEqual(codes(verdict, name), {"fact_contradicts_evidence"} | extra)
                    self.assertFalse(verdict["routes"].get(name, {}).get("supported"))


class FixtureTests(unittest.TestCase):  # rows (a4), (g)
    def test_no_committed_receipt_passes_the_gate(self):
        paths = sorted(FIXTURES.glob("*.json"))
        self.assertEqual({path.name for path in paths}, {"complete.json", "chrome-challenged-claims-passed.json", "legacy-desktop-packaged.json"})
        for path in paths:
            with self.subTest(path.name):
                kind, data, _ = wa.parse_receipt(path.read_bytes())
                self.assertEqual(wa.gate(path.read_bytes(), str(FIXTURES))["gate"], "failed")
                if kind == "receipt":
                    self.assertEqual(data["provenance"], "fixture")
                if isinstance(data, dict) and "provenance" in data:
                    self.assertEqual(data["provenance"], "fixture")

    def test_a_fixture_relabelled_as_a_recipient_run_still_fails_on_its_narrative_evidence(self):
        data = json.loads((FIXTURES / "complete.json").read_text(encoding="utf-8"))
        verdict = wa.gate(dump({**data, "provenance": "recipient_run"}), str(FIXTURES))
        self.assertEqual(verdict["gate"], "failed")
        refs = len(data["environment"]["evidence"]) + sum(len(c["evidence"]) for c in data["cases"])
        self.assertEqual(sum(item["code"] == "evidence_content_invalid" for item in verdict["unmet"]), refs)
        self.assertTrue({"environment_without_evidence", "case_tier_below_minimum", "case_missing_evidence_kind"} <= codes(verdict))
        self.assertEqual({row["effective_tier"] for row in verdict["cases"].values()}, {"fixture"})


JUNK = (None, [], {}, 0, -1, True, "", "x" * 5000, "1.5")


def leaves(value, path=()):
    """Every path into a JSON value, containers included."""
    yield path
    items = value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else ()
    for key, child in items:
        yield from leaves(child, path + (key,))


def replaced(value, path, new):
    value = copy.deepcopy(value)
    node = value
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = new
    return value


def get(value, path):
    for key in path:
        value = value[key]
    return value


class FuzzTests(RunTest):  # rows (g), finding: no JSON value may crash or pass the gate
    def test_every_field_mutated_to_every_junk_value_never_raises_or_passes(self):
        failures, runs = [], 0
        for path in list(leaves(self.complete))[1:]:
            original = get(self.complete, path)
            for junk in JUNK:
                if type(junk) is type(original) and junk == original:
                    continue
                if path == ("builder", "game_installation_paths") and junk == []:
                    continue  # a builder that explicitly has no game installation shares none: a valid passing receipt
                runs += 1
                raw = dump(replaced(self.complete, path, junk))
                try:
                    verdict = wa.gate(raw, str(self.root))
                    checked = wa.verify(raw, str(self.root))
                except Exception as error:  # noqa: BLE001 - the test is that nothing escapes
                    failures.append((path, junk if junk != "x" * 5000 else "x*5000", repr(error)))
                    continue
                if verdict["gate"] != "failed" or not isinstance(checked["valid"], bool):
                    failures.append((path, junk if junk != "x" * 5000 else "x*5000", verdict["gate"]))
        self.assertGreater(runs, 1500)
        self.assertEqual(failures, [])

    def test_legacy_fields_mutated_to_junk_never_raise_or_pass(self):
        legacy = json.loads((FIXTURES / "legacy-desktop-packaged.json").read_text(encoding="utf-8"))
        for path in list(leaves(legacy))[1:]:
            for junk in JUNK:
                with self.subTest(path=path, junk=str(junk)[:10]):
                    raw = dump(replaced(legacy, path, junk))
                    self.assertEqual(wa.gate(raw, str(FIXTURES))["gate"], "failed")
                    wa.verify(raw, str(FIXTURES))


if __name__ == "__main__":
    unittest.main()
