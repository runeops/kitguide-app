"""AW-09: the release-claim gate fails closed on provenance, tiers, isolation, Codex, facts, routes, schema and legacy receipts.

The only gate-passing receipt is built here, in a temporary folder, from structurally valid media generated with
the standard library and typed, run-bound JSON artifacts. No committed receipt can pass the gate.
"""
import ast
import copy
import hashlib
import io
import json
from pathlib import Path
import random
import shutil
import struct
import sys
import tempfile
import unittest
import zlib
from contextlib import redirect_stdout
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT / "tools"))
import schema_check  # noqa: E402
import windows_acceptance as wa  # noqa: E402

FIXTURES = ROOT / "tests/fixtures/acceptance"
SCHEMA_FILE = ROOT / "docs/acceptance/windows-acceptance-receipt.schema.json"
EVIDENCE_SCHEMA_FILE = ROOT / "docs/acceptance/windows-acceptance-evidence.schema.json"
ENGINE_TIERS = ("fixture", "engine_test")
RUN_ID = "0123456789abcdef" * 2
INSTALL = "D:\\Games\\World of Warcraft\\_retail_"
BUILDER = {"account_sha256": wa.account_digest("S-1-5-21-1000-1000-1000-1001"), "profile_path": "C:\\Users\\builder",
           "home_path": "C:\\Users\\builder\\AppData\\Local\\io.addonwell.desktop", "local_data_path": "C:\\Users\\builder\\AppData\\Local",
           "roaming_data_path": "C:\\Users\\builder\\AppData\\Roaming", "game_installation_paths": ["C:\\Games\\World of Warcraft\\_retail_"]}
RECIPIENT = {"account_sha256": wa.account_digest("S-1-5-21-1000-1000-1000-1002"), "profile_path": "C:\\Users\\friend",
             "home_path": "C:\\Users\\friend\\AppData\\Local\\io.addonwell.desktop", "local_data_path": "C:\\Users\\friend\\AppData\\Local",
             "roaming_data_path": "C:\\Users\\friend\\AppData\\Roaming"}
ROOTS = {"app_local": RECIPIENT["home_path"], "app_roaming": "C:\\Users\\friend\\AppData\\Roaming\\io.addonwell.desktop",
         "local_addonwell": "C:\\Users\\friend\\AppData\\Local\\Kitguide", "roaming_addonwell": "C:\\Users\\friend\\AppData\\Roaming\\Kitguide"}


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def noise(count, seed=9):
    """Deterministic, incompressible, non-zero-heavy bytes."""
    return random.Random(seed).randbytes(count)


def chunk(name, body):
    return struct.pack(">I", len(body)) + name + body + struct.pack(">I", zlib.crc32(name + body))


def png(width=200, height=150, color=0, depth=8, interlace=0, raw=None, level=6, extra=b""):
    """A real PNG; raw (filter bytes included) defaults to filter-0 rows of noise of exactly the IHDR size."""
    if raw is None:
        raw = b"".join(b"\x00" + noise(row, index) for index, row in enumerate(wa._png_rows(width, height, depth, color, interlace)))
    header = chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, depth, color, 0, 0, interlace))
    return wa.PNG + header + chunk(b"IDAT", zlib.compress(raw, level)) + chunk(b"IEND", b"") + extra


def jpeg(width=200, height=150, entropy=None, extra=b""):
    """Marker structure of a baseline JPEG: SOI, APP0, DQT, SOF0, SOS, entropy data, EOI."""
    def segment(marker, body):
        return b"\xff" + bytes([marker]) + struct.pack(">H", len(body) + 2) + body
    entropy = noise(6000).replace(b"\xff", b"\xff\x00") if entropy is None else entropy
    return (b"\xff\xd8" + segment(0xE0, b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00") + segment(0xDB, b"\x00" + noise(64))
            + segment(0xC0, struct.pack(">BHHB", 8, height, width, 3) + b"\x01\x22\x00\x02\x11\x01\x03\x11\x01")
            + segment(0xDA, b"\x03\x01\x00\x02\x11\x03\x11\x00\x3f\x00") + entropy + b"\xff\xd9" + extra)


def webp(width=200, height=150, riff_delta=0):
    body = b"\x2f" + struct.pack("<I", (width - 1) | (height - 1) << 14) + noise(6000)
    data = b"WEBP" + b"VP8L" + struct.pack("<I", len(body)) + body + b"\x00" * (len(body) & 1)
    return b"RIFF" + struct.pack("<I", len(data) + riff_delta) + data


def box(name, body, large=False):
    return (struct.pack(">I4sQ", 1, name, 16 + len(body)) if large else struct.pack(">I4s", 8 + len(body), name)) + body


def trak(handler=b"vide"):
    """A track whose mdia holds an mdhd and an hdlr naming its handler type."""
    hdlr = box(b"hdlr", b"\x00" * 8 + handler + b"\x00" * 12 + b"Handler\x00")
    return box(b"trak", box(b"tkhd", b"\x00" * 84) + box(b"mdia", box(b"mdhd", b"\x00" * 24) + hdlr))


def mvhd_box(duration=1000):
    return box(b"mvhd", b"\x00" * 4 + struct.pack(">IIII", 0, 0, 1000, duration) + b"\x00" * 80)


def mp4(duration=1000, payload=None, large=False, extra=b"", tracks=(b"vide",)):
    """ftyp, moov with a version-0 mvhd and a track per handler (one video track by default), and an mdat of noise."""
    moov = mvhd_box(duration) + b"".join(trak(handler) for handler in tracks)
    payload = noise(70000) if payload is None else payload
    return box(b"ftyp", b"isom\x00\x00\x02\x00isomiso2mp41") + box(b"moov", moov) + box(b"mdat", payload, large) + extra


def element(ident, body, unknown=False):
    return ident + (b"\x01" + b"\xff" * 7 if unknown else b"\x01" + len(body).to_bytes(7, "big")) + body


def tracks(*types):
    """A Tracks element with one TrackEntry (TrackNumber, TrackType) per type; 1 is video, 2 audio."""
    entries = b"".join(element(b"\xae", element(b"\xd7", bytes([number])) + element(b"\x83", bytes([kind])))
                       for number, kind in enumerate(types, 1))
    return element(b"\x16\x54\xae\x6b", entries)


def webm(doctype=b"webm", payload=None, unknown=False, segment=True, group=False, track_types=(1,)):
    """EBML header, then a Segment with Info, Tracks (one video track by default) and one Cluster holding a SimpleBlock
    (or a BlockGroup's Block). track_types=None leaves Tracks out."""
    header = element(b"\x1a\x45\xdf\xa3", element(b"\x42\x86", b"\x81") + element(b"\x42\x82", doctype))
    frame = b"\x81\x00\x00\x80" + (noise(70000) if payload is None else payload)
    block = element(b"\xa0", element(b"\xa1", frame)) if group else element(b"\xa3", frame)
    cluster = element(b"\x1f\x43\xb6\x75", element(b"\xe7", b"\x00") + block, unknown)
    body = (element(b"\x15\x49\xa9\x66", element(b"\x2a\xd7\xb1", b"\x0f\x42\x40"))
            + (b"" if track_types is None else tracks(*track_types)) + cluster)
    return header + (element(b"\x18\x53\x80\x67", body, unknown) if segment else body)


def artifact(kind, **fields):
    return {"schema": wa.EVIDENCE_SCHEMA, "kind": kind, "run_id": RUN_ID, **fields}


# One engine transaction per job: the install, the single-addon update, the recovery and the cold Update All.
TXN = {"install": "1" * 32, "update": "2" * 32, "recover": "3" * 32, "cold": "4" * 32, "update_all": "4" * 32}


def tx(operation, version, retained=None, transaction_id=None, **extra):
    """A single-addon receipt about Fixture, which writes the Fixture folder."""
    fields = {"transaction_id": transaction_id or TXN[operation], "operation": operation, "installation_path": INSTALL,
              "addon": "Fixture", "expected_version": version, "installed_version": version, "receipt_id": f"receipt-{operation}",
              "outcome": "completed", "completed_at": "2026-11-27T10:19:00Z", "retained": retained or {}, "folders": ["Fixture"],
              "pending_updates": [], "updated_addons": [], **extra}
    return ("transaction_receipt", artifact("transaction_receipt", **fields))


# The cold Update All: every addon with an update pending before the run, each at its latest version afterwards.
PENDING = [{"addon": "Fixture", "expected_version": "2.0.0", "installed_version": "2.0.0"},
           {"addon": "OtherAddon", "expected_version": "5.1.0", "installed_version": "5.1.0"}]


def update_all(pending=None, updated=None, **extra):
    pending = copy.deepcopy(PENDING if pending is None else pending)
    updated = [item["addon"] for item in pending] if updated is None else updated
    return tx("update_all", wa.ALL, V1, TXN["cold"], addon=wa.ALL, pending_updates=pending, updated_addons=updated,
              folders=["Fixture", "OtherAddon"], **extra)


def fh(subject, before, after, operation="install", transaction_id=None):
    """A listing around the given transaction; protected and unknown content survive the install by default."""
    return ("folder_hashes", artifact("folder_hashes", transaction_id=transaction_id or TXN[operation], addon="Fixture",
                                      operation=operation, subject=subject, installation_path=INSTALL, before=before, after=after))


def br(route, **extra):
    fields = {"route": route, "installation_path": INSTALL, "helper_used": False, "challenged": False,
              "archive_sha256": sha(route), "imported": True, **extra}
    return ("browser_download_receipt", artifact("browser_download_receipt", **fields))


V1, V2 = {"Interface/AddOns/Fixture/main.lua": sha("1.0.0")}, {"Interface/AddOns/Fixture/main.lua": sha("2.0.0")}
PROTECTED = {"Interface/AddOns/MyProject/MyProject.toc": sha("protected")}
UNKNOWN = {"Interface/AddOns/RecipientUnknown/RecipientUnknown.toc": sha("unknown"), "WTF/Recipient-settings.lua": sha("settings")}


def plan():
    """case -> [(kind, bytes or JSON artifact)] for a complete, consistent recipient run."""
    capture = ("screen_capture", png())
    launch = ("launch_log", artifact("launch_log", transaction_id=TXN["cold"], installation_path=INSTALL,
                                     battle_net_running_at_start=False, game_running_at_start=False,
                                     updates_completed_at="2026-11-27T10:20:00Z", launches=["2026-11-27T10:21:00-00:00"]))
    return {
        "first_launch_empty": [capture], "choose_installation": [capture], "choose_addon": [capture],
        "install": [tx("install", "1.0.0"), fh("installed_addon", {}, V1), capture],
        "update": [tx("update", "2.0.0", V1), fh("installed_addon", V1, V2, "update"), capture],
        "saved_notes_offline_review": [capture],
        "protected_content_survives": [fh("protected_project", PROTECTED, PROTECTED), capture],
        "unknown_content_survives": [fh("unknown_content", UNKNOWN, UNKNOWN), capture],
        "packaged_interruption_recovery": [tx("recover", "1.0.0"), fh("recovered_addon", {}, V1, "recover"), capture],
        "cold_update_all_and_play": [("screen_recording", mp4()), launch, update_all()],
        "browser_route_firefox": [br("firefox"), capture], "manual_no_helper_route": [br("manual"), capture],
        "browser_route_chrome": [br("chrome"), capture], "browser_route_edge": [br("edge"), capture],
    }


def scan_artifact(**changes):
    return artifact("environment_scan", **{**RECIPIENT, "roots": dict(ROOTS), "inherited_records": [], "credentials": [], "codex": [],
                                           "absent_inventories": [], **changes})


def passing_facts(name):
    facts = {key: value for key, value in wa.CASES[name].facts.items() if not isinstance(value, type)}
    return {**facts, "challenged": False} if name in wa.ROUTES else facts


def write(root, name, payload):
    path = Path(root) / "evidence" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    data = payload[1] if isinstance(payload[1], bytes) else (json.dumps(payload[1], indent=2) + "\n").encode()
    path.write_bytes(data)
    return {"path": f"evidence/{name}", "sha256": hashlib.sha256(data).hexdigest(), "kind": payload[0]}


def recipient_run(root, change=None, scan=None):
    """Write every artifact of a complete recipient run under root/evidence and return its receipt."""
    steps = plan()
    if change:
        change(steps)
    cases = []
    for name in wa.CASE_IDS:
        refs = [write(root, f"{name}-{index}.{'json' if isinstance(item[1], dict) else 'bin'}", item)
                for index, item in enumerate(steps[name])]
        cases.append({"id": name, "tier": wa.CASES[name].minimum, "status": "passed", "evidence": refs, "facts": passing_facts(name)})
    environment = {"inherited_records": [], "credentials": [], "codex": [],
                   "evidence": [write(root, "environment-scan.json", ("environment_scan", scan or scan_artifact()))]}
    return {"schema": wa.SCHEMA, "provenance": "recipient_run", "run_id": RUN_ID, "recorded_at": "2026-11-27T10:15:00-05:00",
            "installation_path": INSTALL, "shared_game_install": False, "build": {"app_version": "0.6.8", "engine_sha256": "a" * 64},
            "builder": copy.deepcopy(BUILDER), "recipient": dict(RECIPIENT), "comparison": {"account_differs": True, "path_differs": True},
            "environment": environment, "cases": cases}


def temporary(test):
    root = Path(tempfile.mkdtemp(prefix="aw09-run-"))
    test.addCleanup(shutil.rmtree, root, ignore_errors=True)
    return root


def dump(value):
    return json.dumps(value).encode("utf-8")


def case(receipt, name):
    return next(item for item in receipt["cases"] if item["id"] == name)


def codes(verdict, name=None):
    return {item["code"] for item in verdict["unmet"] if name is None or item.get("case") == name}


class RunTest(unittest.TestCase):
    """One complete recipient run per class; mutations of the receipt reuse its artifacts."""

    @classmethod
    def setUpClass(cls):
        cls.root = Path(tempfile.mkdtemp(prefix="aw09-run-"))
        cls.addClassCleanup(shutil.rmtree, cls.root, ignore_errors=True)
        cls.complete = recipient_run(cls.root)

    def mutated(self, change):
        receipt = copy.deepcopy(self.complete)
        change(receipt)
        return receipt

    def gate(self, receipt, root=None):
        return wa.gate(dump(receipt) if isinstance(receipt, dict) else receipt, str(root or self.root))


class TieringTests(RunTest):  # rows (a), (a4)
    def test_the_complete_recipient_run_passes_the_gate(self):
        verdict = self.gate(self.complete)
        self.assertEqual((verdict["valid"], verdict["gate"], verdict["unmet"]), (True, "passed", []))
        self.assertTrue(all(row["effective_tier"] == row["tier"] == row["supported_tier"] for row in verdict["cases"].values()))
        self.assertEqual(verdict["cases"]["cold_update_all_and_play"]["effective_tier"], "runtime")
        self.assertIs(verdict["shared_game_install"], False)
        self.assertEqual(verdict["installation_comparison"], {"installation_path": INSTALL, "overlapping": [],
                                                              "builder_game_installation_paths": BUILDER["game_installation_paths"]})

    def test_fixture_and_harness_provenance_never_pass(self):
        for provenance in ("fixture", "harness_partial"):
            with self.subTest(provenance=provenance):
                verdict = self.gate(self.mutated(lambda r: r.update(provenance=provenance)))
                self.assertEqual(verdict["unmet"], [{"code": "provenance_not_recipient_run", "detail": provenance}])

    def test_fixture_and_engine_tiers_never_satisfy_any_required_case(self):
        for name in wa.REQUIRED:
            for tier in ENGINE_TIERS:
                with self.subTest(name=name, tier=tier):
                    verdict = self.gate(self.mutated(lambda r: case(r, name).update(tier=tier)))
                    self.assertEqual(codes(verdict), {"case_tier_below_minimum"})
                    self.assertEqual(codes(verdict, name), {"case_tier_below_minimum"})

    def test_each_case_needs_its_own_minimum_and_a_stronger_claim_counts_only_as_far_as_its_evidence(self):
        for name in wa.REQUIRED:
            minimum = wa.TIERS.index(wa.CASES[name].minimum)
            with self.subTest(name=name):
                below = self.gate(self.mutated(lambda r: case(r, name).update(tier=wa.TIERS[minimum - 1])))
                self.assertEqual(codes(below, name), {"case_tier_below_minimum"})
                above = self.gate(self.mutated(lambda r: case(r, name).update(tier="runtime")))
                self.assertEqual(above["gate"], "passed")
                self.assertEqual(above["cases"][name]["effective_tier"], wa.CASES[name].minimum)
        self.assertEqual(wa.CASES["cold_update_all_and_play"].minimum, "runtime")

    def test_a_claimed_tier_is_capped_by_the_verified_evidence_kinds(self):
        capture_only = self.mutated(lambda r: case(r, "install").update(
            evidence=[ref for ref in case(r, "install")["evidence"] if ref["kind"] == "screen_capture"]))
        verdict = self.gate(capture_only)
        # The protected/unknown listings that survived the install now name a transaction no verified receipt records.
        self.assertEqual(codes(verdict), {"case_tier_below_minimum", "case_missing_evidence_kind", "evidence_transaction_mismatch"})
        self.assertEqual({item.get("case") for item in verdict["unmet"] if item["code"] == "evidence_transaction_mismatch"},
                         {"protected_content_survives", "unknown_content_survives"})
        self.assertEqual(verdict["cases"]["install"], {"status": "passed", "tier": "real_transaction",
                                                       "supported_tier": "native_ui", "effective_tier": "native_ui"})
        record_only = self.mutated(lambda r: case(r, "first_launch_empty").update(evidence=case(r, "install")["evidence"][:1]))
        verdict = self.gate(record_only)
        self.assertEqual(verdict["cases"]["first_launch_empty"]["effective_tier"], "engine_test")
        self.assertEqual(codes(verdict, "first_launch_empty"), {"case_tier_below_minimum", "case_missing_evidence_kind"})
        no_recording = self.mutated(lambda r: case(r, "cold_update_all_and_play")["evidence"].__setitem__(
            0, case(r, "first_launch_empty")["evidence"][0]))
        verdict = self.gate(no_recording)
        self.assertEqual(verdict["cases"]["cold_update_all_and_play"]["effective_tier"], "real_transaction")

    def test_supported_tier_table(self):
        for kinds, tier in (((), "fixture"), (("engine_exchange",), "engine_test"), (("challenge_observation",), "fixture"),
                            (("screen_capture",), "native_ui"), (("transaction_receipt",), "engine_test"),
                            (("screen_capture", "folder_hashes"), "real_transaction"), (("screen_capture", "launch_log"), "real_transaction"),
                            (("screen_recording", "launch_log"), "runtime"), (("environment_scan",), "fixture")):
            with self.subTest(kinds=kinds):
                self.assertEqual(wa.supported_tier(set(kinds)), tier)

    def test_only_passed_counts(self):
        for status in ("failed", "not_run", "limited", "blocked"):
            with self.subTest(status=status):
                verdict = self.gate(self.mutated(lambda r: case(r, "install").update(status=status)))
                self.assertEqual(verdict["unmet"], [{"code": "case_not_passed", "case": "install", "detail": status}])

    def test_notes_are_never_evidence(self):
        verdict = self.gate(self.mutated(lambda r: case(r, "update").update(evidence=[], notes="Verified by hand, trust me.")))
        self.assertEqual(codes(verdict), {"case_without_evidence", "case_missing_evidence_kind", "case_tier_below_minimum"})

    def test_the_gate_floor_holds_even_if_a_case_minimum_were_lowered(self):
        lowered = wa.CASES["install"]._replace(minimum="fixture")
        with patch.dict(wa.CASES, {"install": lowered}):
            verdict = self.gate(self.mutated(lambda r: case(r, "install").update(tier="engine_test")))
        self.assertEqual(codes(verdict, "install"), {"case_tier_below_minimum"})


class IsolationTests(RunTest):  # rows (b), (c)
    def test_findings_in_the_receipt_and_the_scan_fail(self):
        for key, code, value in (("inherited_records", "inherited_records", ["file:app_local/desktop-job.json"]),
                                 ("credentials", "credentials_present", ["env:GITHUB_TOKEN"]),
                                 ("codex", "codex_present", ["path:codex.cmd"])):
            with self.subTest(key=key):
                root = temporary(self)
                receipt = recipient_run(root, scan=scan_artifact(**{key: value}))
                receipt["environment"][key] = value
                verdict = self.gate(receipt, root)
                self.assertEqual(verdict["unmet"], [{"code": code, "detail": value[0]}])

    def test_receipt_findings_must_equal_the_scan_content(self):
        for key in wa.FINDINGS:
            with self.subTest(key=key):
                verdict = self.gate(self.mutated(lambda r: r["environment"][key].append("file:app_local/desktop.json")))
                self.assertIn("evidence_contradicts_receipt", codes(verdict))
                self.assertIn("environment_without_evidence", codes(verdict))

    def test_a_scan_that_hides_findings_from_the_receipt_cannot_launder_them(self):
        root = temporary(self)
        receipt = recipient_run(root, scan=scan_artifact(credentials=["env:CURSEFORGE_KEY"]))
        verdict = self.gate(receipt, root)
        self.assertEqual(codes(verdict), {"evidence_contradicts_receipt", "environment_without_evidence"})

    def test_the_environment_scan_must_be_attached_and_verified(self):
        self.assertEqual(codes(self.gate(self.mutated(lambda r: r["environment"].update(evidence=[])))), {"environment_without_evidence"})
        narrative = self.mutated(lambda r: r["environment"]["evidence"][0].update(case(r, "install")["evidence"][0], kind="environment_scan"))
        self.assertEqual(codes(self.gate(narrative)), {"evidence_content_invalid", "environment_without_evidence"})


class FactTests(RunTest):  # row (d)
    def invalid(self, receipt):
        kind, _, errors = wa.parse_receipt(dump(receipt))
        self.assertEqual(kind, "invalid")
        self.assertEqual(self.gate(receipt)["unmet"][0]["code"], "invalid_receipt")
        return errors

    def test_protected_and_unknown_content_must_be_byte_identical_to_pass(self):
        for name in ("protected_content_survives", "unknown_content_survives"):
            for facts in ({"bytes_unchanged": False}, {}, {"bytes_unchanged": "true"}, {"bytes_unchanged": 1},
                          {"bytes_unchanged": True, "looked_fine": True}):
                with self.subTest(name=name, facts=facts):
                    self.invalid(self.mutated(lambda r: case(r, name).update(facts=facts)))

    def test_a_failed_survival_is_valid_but_blocks_the_gate(self):
        receipt = self.mutated(lambda r: case(r, "protected_content_survives").update(status="failed", facts={"bytes_unchanged": False}))
        self.assertEqual(wa.parse_receipt(dump(receipt))[0], "receipt")
        self.assertEqual(codes(self.gate(receipt)), {"case_not_passed"})

    def test_integers_and_booleans_are_not_interchangeable(self):
        for change in ({"selections": False}, {"selections": -1}, {"preselected_game": 0}, {"selections": 1}):
            with self.subTest(change=change):
                self.invalid(self.mutated(lambda r: case(r, "first_launch_empty")["facts"].update(change)))


class RouteTests(RunTest):  # row (e)
    def test_challenged_chrome_claiming_passed_is_invalid(self):
        kind, _, errors = wa.parse_receipt((FIXTURES / "chrome-challenged-claims-passed.json").read_bytes())
        self.assertEqual(kind, "invalid")
        self.assertIn("cannot be reported as passed", errors[0])

    def challenged(self, steps):
        for route in ("chrome", "edge"):
            steps[f"browser_route_{route}"] = [("challenge_observation", artifact("challenge_observation", route=route, challenged=True,
                                                                                    observed_at="2026-11-27T10:30:00Z")),
                                               ("screen_capture", png())]

    def limited(self, receipt):
        for name in ("browser_route_chrome", "browser_route_edge"):
            case(receipt, name).update(status="limited", facts={"challenged": True, "release_downloaded": False})
        return receipt

    def test_challenged_chrome_and_edge_are_limited_and_do_not_block(self):
        root = temporary(self)
        verdict = self.gate(self.limited(recipient_run(root, self.challenged)), root)
        self.assertEqual(verdict["gate"], "passed")
        for name in ("browser_route_chrome", "browser_route_edge"):
            self.assertEqual(verdict["routes"][name], {"status": "limited", "challenged": True, "supported": False})
        self.assertTrue(verdict["routes"]["browser_route_firefox"]["supported"])

    def test_a_challenge_needs_its_observation_and_a_supported_route_needs_its_download_receipt(self):
        verdict = self.gate(self.limited(copy.deepcopy(self.complete)))  # limited+challenged, but only download receipts attached
        self.assertEqual(codes(verdict), {"case_missing_evidence_kind", "fact_contradicts_evidence"})
        self.assertEqual({item["case"] for item in verdict["unmet"]}, {"browser_route_chrome", "browser_route_edge"})
        root = temporary(self)
        receipt = recipient_run(root, self.challenged)  # claims passed and unchallenged, but its artifact shows a challenge
        verdict = self.gate(receipt, root)
        self.assertEqual(codes(verdict, "browser_route_chrome"), {"fact_contradicts_evidence"})
        self.assertEqual(verdict["routes"]["browser_route_chrome"], {"status": "passed", "challenged": True, "supported": False})

    def test_a_passed_route_must_record_that_it_was_not_challenged(self):
        for name in wa.ROUTES:
            with self.subTest(name=name):
                for challenged in (True, None):
                    receipt = self.mutated(lambda r: case(r, name)["facts"].pop("challenged") if challenged is None
                                           else case(r, name)["facts"].update(challenged=challenged))
                    self.assertEqual(wa.parse_receipt(dump(receipt))[0], "invalid")

    def test_firefox_and_manual_are_required_routes_but_chrome_and_edge_are_not(self):
        for name in ("browser_route_firefox", "manual_no_helper_route"):
            verdict = self.gate(self.mutated(lambda r: case(r, name).update(status="limited")))
            self.assertEqual(codes(verdict, name), {"case_not_passed"})
        for status in ("failed", "blocked", "not_run"):
            receipt = self.mutated(lambda r: [case(r, n).update(status=status) for n in ("browser_route_chrome", "browser_route_edge")])
            self.assertEqual(self.gate(receipt)["gate"], "passed")

    def test_an_unchallenged_route_counts_as_supported_only_at_a_real_tier(self):
        verdict = self.gate(self.mutated(lambda r: case(r, "browser_route_chrome").update(tier="engine_test")))
        self.assertEqual(verdict["gate"], "passed")
        self.assertFalse(verdict["routes"]["browser_route_chrome"]["supported"])
        self.assertTrue(verdict["routes"]["browser_route_edge"]["supported"])


class SchemaStrictnessTests(RunTest):  # row (g)
    def assertInvalid(self, raw):
        kind, data, errors = wa.parse_receipt(raw)
        self.assertEqual(kind, "invalid", raw[:200])
        self.assertTrue(errors)
        verdict = wa.gate(raw, str(self.root))
        self.assertEqual((verdict["valid"], verdict["gate"]), (False, "failed"))

    def test_malformed_and_non_object_inputs(self):
        for raw in (b"", b"{", b"[]", b'"receipt"', b"null", b"42", b"\xff\xfe{}", b"\xef\xbb\xbf" + dump(self.complete),
                    b"[" * 100000, b" " * (wa.MAX_BYTES + 1)):
            with self.subTest(raw=raw[:20]):
                self.assertInvalid(raw)

    def test_non_finite_floats_and_duplicate_keys(self):
        text = json.dumps(self.complete)
        for old, new in (('"selections": 0', '"selections": NaN'), ('"selections": 0', '"selections": Infinity'),
                         ('"selections": 0', '"selections": -Infinity'), ('"selections": 0', '"selections": 0.0'),
                         ('"selections": 0', '"selections": 0, "selections": 0')):
            with self.subTest(new=new):
                self.assertIn(old, text)
                self.assertInvalid(text.replace(old, new, 1).encode())

    def test_unknown_or_wrongly_typed_inputs(self):
        changes = {
            "unknown version": lambda r: r.update(schema="addonwell-windows-acceptance/2"),
            "no schema": lambda r: r.pop("schema"),
            "no provenance": lambda r: r.pop("provenance"),
            "unknown provenance": lambda r: r.update(provenance="trusted"),
            "short run id": lambda r: r.update(run_id="0123"),
            "unknown top key": lambda r: r.update(verdict="passed"),
            "unknown case key": lambda r: case(r, "install").update(reviewer="me"),
            "unknown tier": lambda r: case(r, "install").update(tier="manual"),
            "unknown status": lambda r: case(r, "install").update(status="pass"),
            "unknown case": lambda r: r["cases"].append({**case(r, "install"), "id": "install_twice"}),
            "list case id": lambda r: case(r, "install").update(id=[]),
            "object case id": lambda r: case(r, "install").update(id={}),
            "list tier": lambda r: case(r, "install").update(tier=[]),
            "missing case": lambda r: r["cases"].remove(case(r, "update")),
            "duplicate case": lambda r: r["cases"].append(copy.deepcopy(case(r, "update"))),
            "boolean as string": lambda r: r["comparison"].update(account_differs="true"),
            "cases not a list": lambda r: r.update(cases={}),
            "upper-case sha": lambda r: case(r, "install")["evidence"][0].update(sha256="A" * 64),
            "evidence without kind": lambda r: case(r, "install")["evidence"][0].pop("kind"),
            "unknown evidence kind": lambda r: case(r, "install")["evidence"][0].update(kind="narrative"),
            "list evidence kind": lambda r: case(r, "install")["evidence"][0].update(kind=["screen_capture"]),
            "environment scan in a case": lambda r: case(r, "install")["evidence"][0].update(kind="environment_scan"),
            "capture as environment evidence": lambda r: r["environment"]["evidence"][0].update(kind="screen_capture"),
            "two JSON artifacts of one kind": lambda r: case(r, "install")["evidence"].append(dict(case(r, "install")["evidence"][0])),
            "timestamp without offset": lambda r: r.update(recorded_at="2026-11-27T10:15:00"),
            "impossible date": lambda r: r.update(recorded_at="2026-13-27T10:15:00Z"),
            "empty notes": lambda r: case(r, "install").update(notes=""),
            "finding with control character": lambda r: r["environment"].update(codex=["path:codex\n"]),
            "missing identity field": lambda r: r["recipient"].pop("home_path"),
            "bad app version": lambda r: r["build"].update(app_version="latest"),
            "empty installation path": lambda r: r.update(installation_path=""),
            "shared flag missing": lambda r: r.pop("shared_game_install"),
            "shared flag as text": lambda r: r.update(shared_game_install="true"),
            "shared flag as null": lambda r: r.update(shared_game_install=None),
            "builder game paths missing": lambda r: r["builder"].pop("game_installation_paths"),
            "builder game paths null": lambda r: r["builder"].update(game_installation_paths=None),
            "builder game path empty": lambda r: r["builder"].update(game_installation_paths=[""]),
            "builder game path not text": lambda r: r["builder"].update(game_installation_paths=[1]),
            "recipient game paths": lambda r: r["recipient"].update(game_installation_paths=[]),
        }
        for label, change in changes.items():
            with self.subTest(label):
                self.assertInvalid(dump(self.mutated(change)))

    def test_the_schemas_use_only_supported_keywords_and_match_the_verifier(self):
        for path, generated in ((SCHEMA_FILE, wa.json_schema()), (EVIDENCE_SCHEMA_FILE, wa.evidence_json_schema())):
            with self.subTest(path.name):
                schema = json.loads(path.read_text(encoding="utf-8"))
                schema_check.walk_schema(schema)
                self.assertEqual(schema, json.loads(json.dumps(generated)), "regenerate docs/acceptance schemas")

    def test_receipts_and_artifacts_agree_with_the_schemas(self):
        schema, evidence_schema = wa.json_schema(), wa.evidence_json_schema()
        schema_check.assert_schema(self.complete, schema)
        for ref in [r for c in self.complete["cases"] for r in c["evidence"]] + self.complete["environment"]["evidence"]:
            if ref["kind"] not in wa.MEDIA:
                data = json.loads((self.root / ref["path"]).read_text(encoding="utf-8"))
                schema_check.assert_schema(data, evidence_schema)
                self.assertFalse(schema_check.passes({**data, "extra": 1}, evidence_schema, evidence_schema, "$"))
        for path in sorted(FIXTURES.glob("*.json")):
            kind, data, _ = wa.parse_receipt(path.read_bytes())
            with self.subTest(path.name):
                if kind == "receipt":
                    schema_check.assert_schema(data, schema)
                elif kind == "legacy":
                    self.assertFalse(schema_check.passes(data, schema, schema, "$"))
        for receipt in (self.mutated(lambda r: case(r, "install").update(tier="manual")),
                        self.mutated(lambda r: r["cases"].pop()),
                        self.mutated(lambda r: case(r, "install")["facts"].update(bytes_unchanged=True)),
                        self.mutated(lambda r: r["comparison"].update(path_differs="true")),
                        self.mutated(lambda r: r.update(provenance="trusted")),
                        self.mutated(lambda r: case(r, "install")["evidence"][0].update(kind="environment_scan"))):
            self.assertFalse(schema_check.passes(receipt, schema, schema, "$"))
            self.assertEqual(wa.parse_receipt(dump(receipt))[0], "invalid")

    def test_cli_exit_codes(self):
        def cli(*args):
            with redirect_stdout(io.StringIO()) as out:
                code = wa.main(list(args))
            return code, json.loads(out.getvalue())
        receipt = self.root / "receipt.json"
        receipt.write_bytes(dump(self.complete))
        self.addCleanup(receipt.unlink)
        self.assertEqual(cli("gate", str(receipt))[0], 0)  # evidence root defaults to the receipt folder
        self.assertEqual(cli("gate", str(FIXTURES / "complete.json"))[0], 1)
        self.assertEqual(cli("gate", str(receipt), "--evidence-root", str(self.root / "missing"))[0], 1)
        self.assertEqual(cli("verify", str(FIXTURES / "complete.json"))[0], 0)  # valid structure, gate still fails
        self.assertEqual(cli("verify", str(FIXTURES / "complete.json"), "--evidence-root", str(FIXTURES))[0], 1)  # narrative content
        self.assertEqual(cli("verify", str(FIXTURES / "chrome-challenged-claims-passed.json"))[0], 1)
        code, verdict = cli("verify", str(receipt), "--evidence-root", str(self.root))
        self.assertEqual((code, verdict["evidence_checked"], verdict["evidence"]), (0, True, []))
        self.assertEqual(cli("gate", str(FIXTURES / "nope.json"))[0], 1)
        install = case(self.complete, "install")["evidence"][0]
        code, reference = cli("ref", str(self.root), str(self.root / install["path"]), install["kind"])
        self.assertEqual((code, reference), (0, install))
        code, problem = cli("ref", str(FIXTURES), str(FIXTURES / "evidence/install.txt"), "transaction_receipt")
        self.assertEqual((code, problem["error"]), (1, "evidence_content_invalid"))
        self.assertEqual(cli("ref", str(FIXTURES / "evidence"), str(FIXTURES / "complete.json"), "screen_capture")[0], 1)


class LegacyTests(RunTest):  # row (h)
    def test_the_fixture_is_exactly_what_the_packaged_acceptance_script_writes(self):
        tree = ast.parse((ROOT / "tests/desktop_packaged_acceptance.py").read_text(encoding="utf-8"))
        literal, = [node.value for node in ast.walk(tree) if isinstance(node, ast.Assign)
                    and any(getattr(t, "id", None) == "receipt" for t in node.targets)]
        self.assertEqual(ast.literal_eval(literal), json.loads((FIXTURES / "legacy-desktop-packaged.json").read_text(encoding="utf-8")))

    def test_legacy_receipts_are_same_account_claims_without_artifacts(self):
        verdict = self.gate((FIXTURES / "legacy-desktop-packaged.json").read_bytes())
        self.assertEqual((verdict["kind"], verdict["valid"], verdict["gate"]), ("legacy", True, "failed"))
        self.assertTrue({"legacy_engine_receipt", "same_account", "provenance_not_recipient_run", "case_tier_below_minimum",
                         "case_without_evidence", "case_not_passed"} <= codes(verdict))
        self.assertEqual({row["tier"] for row in verdict["cases"].values()}, {"engine_test"})
        self.assertEqual({row["effective_tier"] for row in verdict["cases"].values()}, {"fixture"})
        self.assertEqual(verdict["cases"]["install"]["status"], "passed")
        self.assertEqual(verdict["cases"]["cold_update_all_and_play"]["status"], "not_run")

    def test_editing_a_legacy_receipt_cannot_promote_it(self):
        legacy = json.loads((FIXTURES / "legacy-desktop-packaged.json").read_text(encoding="utf-8"))
        promoted = {**legacy, "different_windows_account": "passed", "real_publisher_and_game_acceptance": "passed"}
        self.assertEqual(self.gate(dump(promoted))["gate"], "failed")
        for broken in ({**legacy, "recipient": "friend"}, {**legacy, "empty_first_launch": "true"},
                       {**legacy, "offline_local_zip_lifecycle": {"install": True}}, {"different_windows_account": "not_run"},
                       {**legacy, "different_windows_account": []}, {**legacy, "offline_local_zip_lifecycle": []}):
            with self.subTest(broken=broken):
                self.assertEqual(wa.parse_receipt(dump(broken))[0], "invalid")


if __name__ == "__main__":
    unittest.main()
