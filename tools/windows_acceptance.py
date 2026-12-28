"""AW-09: Windows recipient acceptance receipts and the release-claim gate.

Pure, cross-platform, stdlib only. One receipt records one recipient run. The gate is a necessary,
fail-closed consistency check over typed, run-bound evidence; it is not proof of honesty. A case
counts only at the strongest tier its VERIFIED artifacts support (capped by the claimed tier and the
same-run cap), never at its bare claim. Plain text and narrative never satisfy any evidence kind,
and only a receipt whose provenance is recipient_run can pass. This is acceptance evidence for
release claims, not a second product edition policy.

Invariant table (one enforcing function per row):

| Row | Edge cases | Required outcome | Enforced by |
|---|---|---|---|
| (a) tiering, fail-closed gate | claimed tier above what verified kinds support; tier below case minimum; missing required kind; status other than passed; passed without evidence | case is unmet; effective tier = min(claim, supported_tier(verified kinds), same-run cap); native_ui is the floor | case_unmet |
| (a2) typed evidence content | text/narrative as any kind; tiny media; zero-padded or broken media (PNG chunk/CRC/inflate size/blank/trailing bytes, JPEG segments/scan/EOI, WebP RIFF size, MP4 box walk/mvhd/a trak whose mdia/hdlr is vide/mdat, WebM Segment/one Tracks with a video TrackEntry/Cluster); JSON artifact with unknown keys, floats, wrong kind/schema, non-relative, device-named (CON, nul.lua, COM1.txt), control-character or colliding file or folder names, an update_all receipt not starred or a single-addon receipt listing pending updates, non-JSON engine lines; other run_id; wrong installation/subject | evidence_content_invalid / evidence_run_mismatch / evidence_contradicts_receipt / evidence_wrong_subject | check_artifact, media_problem |
| (a3) facts corroborated | versions, bytes_unchanged, retained copy, launches, challenged/helper/imported disagree with the artifact; install/update/recovery with an empty (or, for install/update, unchanged) after listing; an Update All with no pending update, a pending addon left below its expected version, or an updated set other than the pending set (all_updated); listing outside its subject's folders; retained copy outside the folders its transaction wrote; protected/unknown folder that is also managed or written by any transaction | fact_contradicts_evidence / evidence_wrong_subject | derived_facts, all_updated, folder_problems |
| (a5) one transaction per claim | install/update/recovery receipt and folder_hashes (or the cold launch_log and its update_all receipt) about different transactions; folder_hashes about another addon or operation; an installed/recovered listing whose folders differ from those its transaction wrote; a single-addon update receipt on the cold case (evidence_wrong_subject); launch_log updates completed before its receipt did; protected/unknown folder_hashes naming a transaction no verified receipt records; one transaction_id on differing receipts; transaction_id missing | evidence_transaction_mismatch (missing: evidence_content_invalid) | transaction_problems, transaction_index |
| (a4) provenance | fixture or harness_partial receipt | provenance_not_recipient_run | provenance_unmet |
| (b) inherited state, credentials | ANY entry (or the folder itself) in the four app folders, or a leftover Addonwell install folder beside a product folder or old app-ID folder (io.addonwell.desktop) beside an app folder; a leftover Kitguide, Addonwell or geckodriver browser runtime in the recipient's temp folders; unscanned folder; scan roots not exactly the four folders derived from the recorded local/roaming data (aliased, swapped, nested, elsewhere); home not local\\io.kitguide.desktop; env name outside the standard Windows set; credential files; Credential Manager output other than exactly a header and `* NONE *`, or not read; a Windows Vault .vcrd (directly in Vault or in a vault folder); ANY browser profile root (Firefox/LibreWolf/Waterfox/Opera folders, Chrome*/Edge*/Brave-Browser*/Chromium/Vivaldi User Data, derived from the recorded local/roaming data) existing at all as a folder, file, link or junction; a location whose existence cannot be determined, including a scanned folder (or a parent) that is a dangling link/junction (?unreadable) or a file where a folder belongs (?not-a-folder); scan content differs from the receipt | inherited_records / credentials_present / environment_without_evidence | isolation_unmet, record_roots, contradictions, scan_inherited, scan_credentials, scan_browser_roots, scan_vault, _entries, _exists |
| (c) Codex absent | codex as a word in an installed-package inventory: current-user AppX, all-users AppX (unread when not elevated and no elevated inventory was supplied), Uninstall keys (HKLM, WOW6432Node, HKCU), Get-Package, winget list; an inventory not supplied (None), unparseable (an AppX row without a non-blank Name or PackageFamilyName, a Get-Package row without Name, a winget data row with no name/id token, an Uninstall hive or entry that is not a list of (non-blank subkey, values) pairs), or a hive that cannot be opened; an empty AppX inventory; Get-Package/winget that exist but fail or time out (absent commands are recorded in absent_inventories, not findings); codex in any process/user/system PATH entry; unreadable, relative or unexpanded entry; CODEX_*/OPENAI_* env; profile .codex, %CODEX_HOME% or the npm global node_modules\\@openai\\codex existing or undeterminable | codex_present | codex_unmet, scan_codex, read_inventory |
| (d) protected/unknown survival | passed without bytes_unchanged: true; fact as "true"; unknown fact key | receipt invalid | check_facts |
| (e) challenged Chrome/Edge | challenged route claims passed; passed/limited route without a challenged fact; challenge shown only by an artifact; challenged without challenge_observation; supported route without a clean browser_download_receipt | invalid if passed while challenged or unrecorded; challenged = claim OR any verified artifact; limited never blocks or counts as supported | check_route, case_unmet, route_report |
| (f1) different account and path | same SID hash; case, slash, trailing separator, \\\\?\\ and UNC forms; drive-relative; 8.3 names; device names; nesting; installation inside (or containing) a builder or recipient profile/home/data path | unverifiable or overlapping paths count as the same path; every tier capped at engine_test | independence_unmet, installation_unmet |
| (f3) shared game installation | the builder's recorded game_installation_paths ([] = explicitly none) vs installation_path, equal or nested either way or unverifiable = overlap; overlap + shared_game_install true; overlap + false; field missing or not a bool; true + no overlap | overlap + true is allowed, never caps a tier and is reported (shared_game_install, installation_comparison); overlap + false = undeclared_shared_installation; true + no overlap = shared_installation_contradicted; missing/mistyped = receipt invalid | installation_unmet, shared_installations, sharing_report |
| (f2) evidence references | missing root; .., absolute, drive, backslash, UNC, ADS, device names; symlink/junction; non-file; sha256 mismatch | evidence_* unmet code per reference | check_artifact |
| (g) schema strictness | malformed/oversized JSON; NaN/Infinity; floats; duplicate keys; unknown keys/version/tier/status/kind/provenance; wrongly typed ids; "true"; missing or duplicate case | receipt invalid, never "pass with warnings", never an exception | parse_receipt |
| (h) legacy receipt | dist/windows-acceptance.json (different_windows_account: not_run); edited legacy values | same-account engine claim with no artifact (effective fixture); never passes | classify_legacy |
"""

from __future__ import annotations

import argparse
from collections import namedtuple
from datetime import datetime
from fnmatch import fnmatchcase
import hashlib
import io
from itertools import combinations
import json
import ntpath
import os
from pathlib import Path
import re
import stat
import struct
import sys
import zlib

SCHEMA = "addonwell-windows-acceptance/1"
EVIDENCE_SCHEMA = "addonwell-windows-acceptance-evidence/1"
IDENTITY_SCHEMA = "addonwell-windows-builder-identity/1"
VERDICT_SCHEMA = "addonwell-windows-acceptance-verdict/1"
MAX_BYTES = 1 << 20
ARTIFACT_MAX_BYTES = 8 << 20
TIERS = ("fixture", "engine_test", "native_ui", "real_transaction", "runtime")  # weakest -> strongest
STATUSES = ("passed", "failed", "not_run", "limited", "blocked")
PROVENANCE = ("recipient_run", "fixture", "harness_partial")  # only recipient_run can pass the gate
GATE_FLOOR = "native_ui"  # fixture and engine_test can never satisfy the release gate
SAME_RUN_CAP = "engine_test"  # a same-account or same-path run is engine evidence at best

# Evidence kinds: media is checked by structure and size, every other kind is a strict, run-bound JSON artifact.
MEDIA = ("screen_capture", "screen_recording")
RECORDS = ("transaction_receipt", "folder_hashes", "browser_download_receipt", "launch_log")
KINDS = ("environment_scan", "engine_exchange", "transaction_receipt", "folder_hashes", "screen_capture",
         "screen_recording", "launch_log", "browser_download_receipt", "challenge_observation")
# Per tier, every group needs one verified kind. A case's supported tier is the strongest satisfied row.
TIER_SUPPORT = {"fixture": (), "engine_test": (("engine_exchange",) + RECORDS + MEDIA,), "native_ui": (MEDIA,),
                "real_transaction": (MEDIA, RECORDS), "runtime": (("screen_recording",), ("launch_log",))}
SUBJECTS = ("installed_addon", "protected_project", "unknown_content", "recovered_addon")
BROWSER_ROUTES = ("firefox", "chrome", "edge", "manual")
OPERATIONS = ("install", "update", "recover", "update_all")
ALL = "*"  # the addon and versions of an update_all receipt: every addon, each listed in its pending_updates
BOUND = ("transaction_receipt", "folder_hashes", "launch_log")  # kinds that name the transaction they record (row a5)
SUBJECT_FIELD = {"transaction_receipt": "operation", "folder_hashes": "subject",
                 "browser_download_receipt": "route", "challenge_observation": "route"}
CHALLENGED_KINDS = (("challenge_observation",), MEDIA)

Case = namedtuple("Case", "minimum facts evidence required kinds subjects")
# facts: name -> literal a pass must observe, or a type recorded without a pass expectation.
# kinds: groups of evidence kinds a passed (or limited) claim needs; subjects: what a JSON artifact must be about.
TX_FH = (("transaction_receipt",), ("folder_hashes",), MEDIA)
CASES = {
    "first_launch_empty": Case("native_ui", {"selections": 0, "bundled_addons": 0, "preselected_game": False},
                               "Capture of the first window: no selections, no addons, no installation chosen.", True, (MEDIA,), {}),
    "choose_installation": Case("native_ui", {"installation_selected": True},
                                "Capture of the recipient choosing their own installation.", True, (MEDIA,), {}),
    "choose_addon": Case("native_ui", {"addon_selected": True}, "Capture of the recipient choosing an addon.", True, (MEDIA,), {}),
    "install": Case("real_transaction", {"installed_version_matches": True},
                    "Install transaction_receipt, installed folder_hashes of that transaction, and a capture.", True, TX_FH,
                    {"transaction_receipt": "install", "folder_hashes": "installed_addon"}),
    "update": Case("real_transaction", {"updated_version_matches": True, "previous_files_retained": True},
                   "Update transaction_receipt with the retained copy, folder_hashes of that transaction, and a capture.", True, TX_FH,
                   {"transaction_receipt": "update", "folder_hashes": "installed_addon"}),
    "saved_notes_offline_review": Case("native_ui", {"notes_saved_before_update": True, "offline": True},
                                       "Capture of saved notes reviewed with the network disconnected.", True, (MEDIA,), {}),
    "protected_content_survives": Case("real_transaction", {"bytes_unchanged": True},
                                       "folder_hashes of a protected project around a recorded transaction, and a capture.", True,
                                       (("folder_hashes",), MEDIA), {"folder_hashes": "protected_project"}),
    "unknown_content_survives": Case("real_transaction", {"bytes_unchanged": True},
                                     "folder_hashes of unknown addon files and settings around a recorded transaction, and a capture.", True,
                                     (("folder_hashes",), MEDIA), {"folder_hashes": "unknown_content"}),
    "packaged_interruption_recovery": Case("real_transaction", {"interruption_reviewed": True, "files_and_ownership_reconciled": True},
                                           "Capture of the recovery review, the recover transaction_receipt and its folder_hashes.", True,
                                           TX_FH, {"transaction_receipt": "recover", "folder_hashes": "recovered_addon"}),
    "cold_update_all_and_play": Case("runtime", {"cold_start": True, "updates_completed_before_launch": True, "launched_once": True},
                                     "Recording from a cold Battle.net start, its launch_log and the update_all transaction_receipt it waited on.",
                                     True, (("screen_recording",), ("launch_log",), ("transaction_receipt",)),
                                     {"transaction_receipt": "update_all"}),
    "browser_route_firefox": Case("real_transaction", {"challenged": bool, "release_downloaded": True},
                                  "Ordinary Firefox: browser_download_receipt and a capture.", True,
                                  (("browser_download_receipt",), MEDIA), {"browser_download_receipt": "firefox", "challenge_observation": "firefox"}),
    "manual_no_helper_route": Case("real_transaction", {"helper_used": False, "zip_imported": True},
                                   "Manual download, no helper: browser_download_receipt (route manual) and a capture.", True,
                                   (("browser_download_receipt",), MEDIA), {"browser_download_receipt": "manual"}),
    "browser_route_chrome": Case("real_transaction", {"challenged": bool, "release_downloaded": True, "supported_route_observed": True},
                                 "Chrome: challenge_observation and a capture, or the supported route's browser_download_receipt and a capture.",
                                 False, (("browser_download_receipt",), MEDIA), {"browser_download_receipt": "chrome", "challenge_observation": "chrome"}),
    "browser_route_edge": Case("real_transaction", {"challenged": bool, "release_downloaded": True, "supported_route_observed": True},
                               "Edge: challenge_observation and a capture, or the supported route's browser_download_receipt and a capture.",
                               False, (("browser_download_receipt",), MEDIA), {"browser_download_receipt": "edge", "challenge_observation": "edge"}),
}
CASE_IDS = tuple(CASES)
REQUIRED = tuple(name for name, case in CASES.items() if case.required)
ROUTES = ("browser_route_firefox", "browser_route_chrome", "browser_route_edge")
assert all(TIERS.index(case.minimum) >= TIERS.index(GATE_FLOOR) for case in CASES.values())

SHA256 = re.compile(r"[0-9a-f]{64}")
RUN_ID = re.compile(r"[0-9a-f]{32}")
VERSION = re.compile(r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]{1,40})?")
TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})")
EVIDENCE_PATH = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._-]{0,99}(?:/[A-Za-z0-9_-][A-Za-z0-9._-]{0,99}){0,15}")
FINDING = re.compile(r"(?:env|path|file|reg|pkg):[^\x00-\x1f]{1,200}")
# Windows device names, whatever the extension (NUL.lua, "CON .txt"); COM/LPT with 0-9 or a superscript 1-3.
RESERVED = re.compile(r"(?:con|prn|aux|nul|conin\$|conout\$|com[0-9\u00b9\u00b2\u00b3]|lpt[0-9\u00b9\u00b2\u00b3]) *(?:\..*)?",
                      re.IGNORECASE)
LIMITS = {"path": 520, "name": 200, "notes": 4000, "list": 256, "evidence": 64, "hashes": 20000, "line": 1 << 20, "lines": 4096}
IDENTITY = ("account_sha256", "profile_path", "home_path", "local_data_path", "roaming_data_path")
BUILDER = IDENTITY + ("game_installation_paths",)  # the builder also records its game installations ([] = none)
GAME_PATHS_MAX = 32
FINDINGS = ("inherited_records", "credentials", "codex")
ROOT_LABELS = ("app_local", "app_roaming", "local_addonwell", "roaming_addonwell")


# ---------------------------------------------------------------- parsing and schema (row g)

def _reject(value):
    raise ValueError(f"non-finite or non-integer number {value!r}")


def _unique(pairs):
    keys = [key for key, _ in pairs]
    if len(set(keys)) != len(keys):
        raise ValueError("duplicate object key")
    return dict(pairs)


def parse_json(raw, limit=MAX_BYTES):
    """Strict JSON: bounded size, UTF-8, no NaN/Infinity, no floats, no duplicate keys."""
    if len(raw) > limit:
        raise ValueError(f"file exceeds {limit} bytes")
    return json.loads(raw.decode("utf-8"), parse_constant=_reject, parse_float=_reject, object_pairs_hook=_unique)


def read_json(path):
    with open(path, "rb") as stream:
        return parse_json(stream.read(MAX_BYTES + 1))


def _object(value, path, required, optional=()):
    if not isinstance(value, dict):
        return [f"{path}: expected object"]
    return ([f"{path}: missing {key}" for key in required if key not in value] +
            [f"{path}: unknown key {key!r}" for key in value if key not in required and key not in optional])


def _text(value, path, pattern=None, limit=LIMITS["path"]):
    if not isinstance(value, str) or not value or len(value) > limit or any(ord(c) < 32 for c in value):
        return [f"{path}: expected non-empty text up to {limit} characters"]
    return [] if pattern is None or pattern.fullmatch(value) else [f"{path}: malformed {value[:80]!r}"]


def _bool(value, path):
    return [] if isinstance(value, bool) else [f"{path}: expected true or false"]


def _enum(value, path, values):
    return [] if isinstance(value, str) and value in values else [f"{path}: expected one of {', '.join(values)}"]


def _list(value, path, item, limit=LIMITS["list"]):
    if not isinstance(value, list) or len(value) > limit:
        return [f"{path}: expected a list of at most {limit}"]
    return [error for index, entry in enumerate(value) for error in item(entry, f"{path}[{index}]")]


def check_identity(value, path, keys=IDENTITY):
    """A recorded account. The builder (keys=BUILDER) also lists its game installations; [] says it has none, and a
    missing list is never read as none."""
    errors = _object(value, path, keys)
    if not errors:
        errors = _text(value["account_sha256"], f"{path}.account_sha256", SHA256)
        errors += [e for key in IDENTITY[1:] for e in _text(value[key], f"{path}.{key}")]
        if "game_installation_paths" in keys:
            errors += _list(value["game_installation_paths"], f"{path}.game_installation_paths", _text, GAME_PATHS_MAX)
    return errors


def check_ref(value, path):
    errors = _object(value, path, ("path", "sha256", "kind"))
    if not errors:
        errors = (_text(value["sha256"], f"{path}.sha256", SHA256) + _text(value["path"], f"{path}.path", EVIDENCE_PATH, 1700)
                  + _enum(value["kind"], f"{path}.kind", KINDS))
        if not errors and any(RESERVED.fullmatch(part) or part.endswith(".") for part in value["path"].split("/")):
            errors.append(f"{path}.path: reserved or dot-terminated name")
    return errors


def check_facts(case_id, status, facts, path):
    """Facts are typed observations; a passed claim must carry every expected observation (row d)."""
    if not isinstance(facts, dict):
        return [f"{path}: expected object"]
    spec = CASES[case_id].facts
    errors = [f"{path}: unknown fact {key[:80]!r}" for key in facts if key not in spec]
    for key, value in facts.items():
        kind = spec.get(key)
        kind = kind if isinstance(kind, type) else type(kind)
        if key in spec and (type(value) is not kind or (kind is int and value < 0)):
            errors.append(f"{path}.{key}: expected {kind.__name__}")
    if status == "passed" and not errors:
        errors += [f"{path}.{key}: a pass requires {json.dumps(expected)}" for key, expected in spec.items()
                   if not isinstance(expected, type) and facts.get(key, not expected) != expected]
    return errors


def check_route(case, path):
    """A passed or limited browser route records whether it was challenged; it passes only when it records
    challenged: false, so a challenged route is limited at most (row e)."""
    if case["id"] not in ROUTES or case["status"] not in ("passed", "limited"):
        return []
    if not isinstance(case["facts"].get("challenged"), bool):
        return [f"{path}.facts.challenged: a passed or limited browser route must record whether it was challenged"]
    if case["status"] == "passed" and case["facts"]["challenged"]:
        return [f"{path}: a challenged browser route cannot be reported as passed"]
    return []


def check_case(value, path):
    errors = _object(value, path, ("id", "tier", "status", "evidence", "facts"), ("notes",))
    if errors:
        return errors
    if not isinstance(value["id"], str) or value["id"] not in CASES:
        return [f"{path}.id: unknown case {str(value['id'])[:80]!r}"]
    errors += _enum(value["tier"], f"{path}.tier", TIERS) + _enum(value["status"], f"{path}.status", STATUSES)
    if "notes" in value:
        errors += _text(value["notes"], f"{path}.notes", limit=LIMITS["notes"])
    refs = _list(value["evidence"], f"{path}.evidence", check_ref, LIMITS["evidence"])
    if not refs:
        kinds = [ref["kind"] for ref in value["evidence"]]
        refs += [f"{path}.evidence: environment_scan belongs in $.environment.evidence"] if "environment_scan" in kinds else []
        refs += [f"{path}.evidence: more than one {kind} artifact" for kind in ARTIFACTS if kinds.count(kind) > 1]
    errors += refs + check_facts(value["id"], value["status"], value["facts"], f"{path}.facts")
    return errors or check_route(value, path)


def check_timestamp(value, path):
    errors = _text(value, path, TIMESTAMP, 40)
    if not errors:
        try:
            datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            errors.append(f"{path}: not a real date and time")
    return errors


def check_environment(env, path="$.environment"):
    errors = _object(env, path, FINDINGS + ("evidence",))
    if errors:
        return errors
    errors = [e for key in FINDINGS for e in _list(env[key], f"{path}.{key}", lambda v, p: _text(v, p, FINDING, 210))]
    refs = _list(env["evidence"], f"{path}.evidence", check_ref, LIMITS["evidence"])
    return errors + (refs or [f"{path}.evidence[{i}].kind: expected environment_scan"
                              for i, ref in enumerate(env["evidence"]) if ref["kind"] != "environment_scan"])


def validate_receipt(data):
    """Every structural rule of addonwell-windows-acceptance/1. An empty list means valid."""
    top = ("schema", "provenance", "run_id", "recorded_at", "installation_path", "shared_game_install", "build", "builder",
           "recipient", "comparison", "environment", "cases")
    errors = _object(data, "$", top)
    if errors:
        return errors
    if data["schema"] != SCHEMA:
        return [f"$.schema: unsupported version {str(data['schema'])[:80]!r}"]
    errors += _enum(data["provenance"], "$.provenance", PROVENANCE) + _text(data["run_id"], "$.run_id", RUN_ID, 32)
    errors += check_timestamp(data["recorded_at"], "$.recorded_at")
    if data["installation_path"] is not None:
        errors += _text(data["installation_path"], "$.installation_path")
    errors += _bool(data["shared_game_install"], "$.shared_game_install")
    build = data["build"]
    errors += _object(build, "$.build", ("app_version", "engine_sha256")) or (
        _text(build["app_version"], "$.build.app_version", VERSION, 60) + _text(build["engine_sha256"], "$.build.engine_sha256", SHA256))
    errors += check_identity(data["builder"], "$.builder", BUILDER) + check_identity(data["recipient"], "$.recipient")
    comparison = data["comparison"]
    errors += _object(comparison, "$.comparison", ("account_differs", "path_differs")) or (
        _bool(comparison["account_differs"], "$.comparison.account_differs") + _bool(comparison["path_differs"], "$.comparison.path_differs"))
    errors += check_environment(data["environment"])
    if not isinstance(data["cases"], list) or len(data["cases"]) > 2 * len(CASES):
        return errors + ["$.cases: expected a list of cases"]
    for index, case in enumerate(data["cases"]):
        errors += check_case(case, f"$.cases[{index}]")
    ids = [case.get("id") for case in data["cases"] if isinstance(case, dict)]
    errors += [f"$.cases: duplicate case {name!r}" for name in CASE_IDS if ids.count(name) > 1]
    errors += [f"$.cases: missing case {name!r}" for name in CASE_IDS if name not in ids]
    return errors


def parse_receipt(raw):
    """Classify raw bytes as ("receipt" | "legacy" | "invalid", data, errors). Nothing is valid by default (row g)."""
    try:
        data = parse_json(raw)
    except (ValueError, UnicodeDecodeError, RecursionError) as error:
        return "invalid", None, [f"$: malformed JSON ({error})"]
    if isinstance(data, dict) and "schema" not in data and ("different_windows_account" in data or "packaged_engine" in data):
        errors, _ = classify_legacy(data)
        return ("invalid" if errors else "legacy"), data, errors
    errors = validate_receipt(data)
    return ("invalid" if errors else "receipt"), data, errors


# ---------------------------------------------------------------- evidence artifacts (rows a2, f2)

def plain_name(part):
    """One ordinary Windows file or folder name: not empty, . or .., no separator, drive, stream, wildcard or control
    character, no trailing dot or space, and not a device name (CON, nul.lua, COM1.txt...)."""
    return (bool(part) and part not in (".", "..") and part == part.rstrip(" .") and "/" not in part and "\\" not in part
            and not BAD_NAME.search(part) and not CONTROL.search(part) and not RESERVED.fullmatch(part))


def relative_file(name):
    """A plain installation-relative POSIX file name: every /-separated part is a plain_name."""
    return all(plain_name(part) for part in name.split("/"))


def _distinct(values, path):
    """Names Windows would treat as one (case-insensitively) may not repeat."""
    return [] if len({value.casefold() for value in values}) == len(values) else [f"{path}: names collide case-insensitively"]


def _name(value, path):
    return _text(value, path, limit=LIMITS["name"])


def _names(value, path):
    return _list(value, path, _name) or _distinct(value, path)


def _folders(value, path):
    """The Interface/AddOns folder names a transaction wrote (created, replaced or removed): at least one, each one plain
    name, none repeated case-insensitively."""
    errors = _list(value, path, lambda v, p: _name(v, p) or ([] if plain_name(v) else [f"{p}: not a single AddOns folder name"]))
    return errors or ([] if value else [f"{path}: expected at least one folder"]) + _distinct(value, path)


UPDATE_ENTRY = ("addon", "expected_version", "installed_version")


def _updates(value, path):
    """Every managed addon with an update pending before an Update All: its latest (expected) and installed version."""
    entry = lambda v, p: _object(v, p, UPDATE_ENTRY) or [e for k in UPDATE_ENTRY for e in _name(v[k], f"{p}.{k}")]  # noqa: E731
    return _list(value, path, entry) or _distinct([item["addon"] for item in value], path)


def transaction_shape(data):
    """An update_all receipt records its addon and versions as '*' and lists every pending update; any other operation is
    about one named addon and lists none. '*' never names a single addon."""
    whole, starred = data["operation"] == "update_all", [data[key] == ALL for key in UPDATE_ENTRY]
    if whole and not all(starred):
        return ["$: an update_all receipt records addon, expected_version and installed_version as '*'"]
    if not whole and (any(starred) or data["pending_updates"] or data["updated_addons"]):
        return ["$: only an update_all receipt uses '*' or lists pending_updates and updated_addons"]
    if ALL in data["updated_addons"] or any(item["addon"] == ALL for item in data["pending_updates"]):
        return ["$: '*' is not an addon name"]
    return []


def _hashes(value, path):
    """A folder listing: installation-relative file name -> sha256. Names that collide case-insensitively are one file."""
    if not isinstance(value, dict) or len(value) > LIMITS["hashes"]:
        return [f"{path}: expected an object of at most {LIMITS['hashes']} file hashes"]
    errors = [e for name, digest in value.items() for e in _text(name, f"{path} key") + _text(digest, f"{path}[{name[:80]!r}]", SHA256)]
    errors += [f"{path} key {name[:80]!r}: not an installation-relative file name" for name in value
               if isinstance(name, str) and not errors and not relative_file(name)]
    if not errors and len({name.casefold() for name in value}) != len(value):
        errors.append(f"{path}: file names collide case-insensitively")
    return errors[:20]


def _json_line(value, path):
    """One engine JSON-lines message: a JSON object (the engine's own floats are allowed, duplicates are not)."""
    errors = _text(value, path, limit=LIMITS["line"])
    if not errors:
        try:
            line = json.loads(value, parse_constant=_reject, object_pairs_hook=_unique)
        except (ValueError, RecursionError):
            line = None
        errors = [] if isinstance(line, dict) else [f"{path}: not a JSON object line"]
    return errors


def _exchange(value, path):
    lines = lambda v, p: _list(v, p, _json_line, LIMITS["lines"])  # noqa: E731
    errors = _object(value, path, ("requests", "replies", "exit"))
    return errors or (lines(value["requests"], f"{path}.requests") + lines(value["replies"], f"{path}.replies") +
                      ([] if value["requests"] else [f"{path}.requests: expected at least one request"]) +
                      ([] if type(value["exit"]) is int else [f"{path}.exit: expected integer"]))


FIELDS = {  # field type -> checker; tuples are enums
    "sha": lambda v, p: _text(v, p, SHA256),
    "txid": lambda v, p: _text(v, p, RUN_ID, 32),
    "path": lambda v, p: _text(v, p),
    "name": _name,
    "names": _names,
    "folders": _folders,
    "updates": _updates,
    "bool": _bool,
    "true": lambda v, p: [] if v is True else [f"{p}: expected true"],
    "timestamp": check_timestamp,
    "timestamps": lambda v, p: _list(v, p, check_timestamp, 64),
    "hashes": _hashes,
    "findings": lambda v, p: _list(v, p, lambda x, q: _text(x, q, FINDING, 210)),
    "roots": lambda v, p: _object(v, p, ROOT_LABELS) or [e for k in ROOT_LABELS for e in _text(v[k], f"{p}.{k}")],
    "exchanges": lambda v, p: _list(v, p, _exchange) or ([] if v else [f"{p}: expected at least one exchange"]),
    "absent": lambda v, p: _list(v, p, lambda x, q: _enum(x, q, OPTIONAL_INVENTORIES), len(OPTIONAL_INVENTORIES)) or (
        [] if len(set(v)) == len(v) else [f"{p}: repeated inventory"]),
}
ARTIFACTS = {  # every JSON artifact also carries schema, kind and the receipt's run_id
    "environment_scan": {"account_sha256": "sha", "profile_path": "path", "home_path": "path", "local_data_path": "path",
                         "roaming_data_path": "path", "roots": "roots", "inherited_records": "findings", "credentials": "findings",
                         "codex": "findings", "absent_inventories": "absent"},
    "engine_exchange": {"exchanges": "exchanges"},
    # transaction_id names the one engine transaction a transaction_receipt records; folder_hashes (with its addon and
    # operation) and launch_log name the transaction they were taken around or waited on (row a5).
    # folders: the Interface/AddOns folders the transaction wrote. An update_all receipt (addon and versions '*') lists
    # every addon that had an update pending before it ran, and the addons it updated (rows a3, a5).
    "transaction_receipt": {"transaction_id": "txid", "operation": OPERATIONS, "installation_path": "path", "addon": "name",
                            "expected_version": "name", "installed_version": "name", "receipt_id": "name",
                            "outcome": ("completed", "failed"), "completed_at": "timestamp", "retained": "hashes",
                            "folders": "folders", "pending_updates": "updates", "updated_addons": "names"},
    "folder_hashes": {"transaction_id": "txid", "addon": "name", "operation": OPERATIONS, "subject": SUBJECTS,
                      "installation_path": "path", "before": "hashes", "after": "hashes"},
    "launch_log": {"transaction_id": "txid", "installation_path": "path", "battle_net_running_at_start": "bool",
                   "game_running_at_start": "bool", "updates_completed_at": "timestamp", "launches": "timestamps"},
    "browser_download_receipt": {"route": BROWSER_ROUTES, "installation_path": "path", "helper_used": "bool",
                                 "challenged": "bool", "archive_sha256": "sha", "imported": "bool"},
    "challenge_observation": {"route": BROWSER_ROUTES[:3], "challenged": "true", "observed_at": "timestamp"},
}
assert set(ARTIFACTS) | set(MEDIA) == set(KINDS)
MEDIA_MIN_BYTES = {"screen_capture": 4096, "screen_recording": 65536}
PNG = b"\x89PNG\r\n\x1a\n"


def check_artifact_data(data, kind):
    """Structural errors of one JSON artifact of this kind (closed schema, no receipt needed)."""
    fields = ARTIFACTS[kind]
    errors = _object(data, "$", ("schema", "kind", "run_id", *fields))
    if errors:
        return errors
    if data["schema"] != EVIDENCE_SCHEMA or data["kind"] != kind:
        return [f"$: not an {EVIDENCE_SCHEMA} {kind} artifact"]
    errors = _text(data["run_id"], "$.run_id", RUN_ID, 32)
    for key, spec in fields.items():
        errors += _enum(data[key], f"$.{key}", spec) if isinstance(spec, tuple) else FIELDS[spec](data[key], f"$.{key}")
    return errors or (transaction_shape(data) if kind == "transaction_receipt" else [])


# Media is checked by structure, in the same single pass that hashes it, with bounded memory. Structure is not
# meaning: a well-formed capture of the wrong screen passes here, which is why a person reviews every capture.
CAPTURE_MAX_BYTES = 64 << 20  # a capture is parsed in memory; a recording is walked as a stream of any size
MIN_PIXELS = (200, 150)
PNG_RAW_MAX = 256 << 20  # decompressed scanline bytes IHDR may imply
PNG_CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
PNG_DEPTHS = {0: (1, 2, 4, 8, 16), 2: (8, 16), 3: (1, 2, 4, 8), 4: (8, 16), 6: (8, 16)}
ADAM7 = ((0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4), (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2))
JPEG_SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
MOOV_MAX_BYTES = 64 << 20
EBML, EBML_DOCTYPE, SEGMENT, CLUSTER, SIMPLE_BLOCK, BLOCK_GROUP, BLOCK = 0x1A45DFA3, 0x4282, 0x18538067, 0x1F43B675, 0xA3, 0xA0, 0xA1
TRACKS, TRACK_ENTRY, TRACK_TYPE, VIDEO_TRACK = 0x1654AE6B, 0xAE, 0x83, 1
TRACKS_MAX_BYTES = MAX_BYTES  # Tracks is parsed in memory; real track headers are a few KiB
SEGMENT_CHILDREN = frozenset((0x114D9B74, 0x1549A966, TRACKS, CLUSTER, 0x1C53BB6B, 0x1941A469, 0x1043A770, 0x1254C367))


class _Bad(ValueError):
    """A structural defect in a capture or recording; its text is the unmet detail."""


class _Hashed:
    """A sequential reader that hashes every byte it pulls, so the bytes checked are exactly the bytes hashed."""

    def __init__(self, stream):
        self.stream, self.digest, self.pos, self.ahead = stream, hashlib.sha256(), 0, b""

    def _pull(self, count):
        parts = []
        while count > 0:
            block = self.stream.read(min(count, 1 << 20))
            if not block:
                break
            self.digest.update(block)
            parts.append(block)
            count -= len(block)
        return b"".join(parts)

    def peek(self, count):
        if len(self.ahead) < count:
            self.ahead += self._pull(count - len(self.ahead))
        return self.ahead[:count]

    def read(self, count):
        data, self.ahead = self.ahead[:count], self.ahead[count:]
        data += self._pull(count - len(data))
        self.pos += len(data)
        return data

    def tell(self):
        return self.pos


def _exact(reader, count):
    data = reader.read(count)
    if len(data) != count:
        raise _Bad("truncated before the end of a structure")
    return data


def _skip(reader, count):
    """Consume count bytes in blocks (None: to the end); (bytes consumed, whether any was non-zero)."""
    got, nonzero = 0, False
    while count is None or got < count:
        block = reader.read(1 << 20 if count is None else min(count - got, 1 << 20))
        if not block:
            break
        got += len(block)
        nonzero = nonzero or block.count(0) != len(block)
    return got, nonzero


def _skip_exact(reader, count):
    got, nonzero = _skip(reader, count)
    if got != count:
        raise _Bad("an element runs past the end of the file")
    return nonzero


def _pixels(width, height, maximum):
    if not (MIN_PIXELS[0] <= width <= maximum and MIN_PIXELS[1] <= height <= maximum):
        raise _Bad(f"implausible dimensions {width}x{height}")


class _Scanlines:
    """Decompressed PNG scanlines: valid filter types, exactly the size IHDR implies, and not blank."""

    def __init__(self, rows):
        self.rows, self.index, self.left, self.value, self.varied = rows, 0, 0, None, False
        self.remaining = sum(1 + row for row in rows)

    def feed(self, out):
        if len(out) > self.remaining:
            raise _Bad("PNG image data is longer than IHDR implies")
        self.remaining -= len(out)
        pos = 0
        while pos < len(out):
            if not self.left:
                if out[pos] > 4:
                    raise _Bad("PNG scanline has an invalid filter type")
                self.left, self.index, pos = self.rows[self.index], self.index + 1, pos + 1
                continue
            piece = out[pos:pos + self.left]
            pos, self.left = pos + len(piece), self.left - len(piece)
            if not self.varied:
                self.value = piece[0] if self.value is None else self.value
                self.varied = piece.count(self.value) != len(piece)

    def finish(self):
        if self.remaining or self.left:
            raise _Bad("PNG image data is shorter than IHDR implies")
        if not self.varied:
            raise _Bad("PNG image is blank: every pixel byte has one value")


def _png_rows(width, height, depth, color, interlace):
    channels = PNG_CHANNELS[color]
    passes = ADAM7 if interlace else ((0, 0, 1, 1),)
    rows = []
    for x0, y0, dx, dy in passes:
        columns, lines = -(-(width - x0) // dx) if width > x0 else 0, -(-(height - y0) // dy) if height > y0 else 0
        if columns and lines:
            rows += [(columns * channels * depth + 7) // 8] * lines
    return rows


def _png(data):
    """Every chunk's length and CRC; IHDR first; consecutive IDATs inflating to exactly the IHDR size; IEND last."""
    pos, header, palette, idat, scan, inflate = 8, None, False, "none", None, None
    while True:
        if len(data) - pos < 12:
            raise _Bad("PNG ends without IEND")
        length, name = struct.unpack(">I4s", data[pos:pos + 8])
        end = pos + 12 + length
        if length > 0x7FFFFFFF or end > len(data):
            raise _Bad("PNG chunk runs past the end of the file")
        if zlib.crc32(data[pos + 4:end - 4]) != int.from_bytes(data[end - 4:end], "big"):
            raise _Bad(f"PNG {name!r} chunk fails its CRC")
        if not name.isalpha():
            raise _Bad("PNG chunk has an invalid type")
        if header is None and name != b"IHDR":
            raise _Bad("PNG does not start with IHDR")
        body, pos = data[pos + 8:end - 4], end
        if idat == "open" and name != b"IDAT":
            idat = "closed"
        if name == b"IHDR":
            if header is not None or length != 13:
                raise _Bad("PNG has a malformed or repeated IHDR")
            width, height, depth, color, method, filtering, interlace = header = struct.unpack(">IIBBBBB", body)
            if depth not in PNG_DEPTHS.get(color, ()) or method or filtering or interlace > 1:
                raise _Bad("PNG IHDR has an invalid format")
            _pixels(width, height, 16384)
            scan, inflate = _Scanlines(_png_rows(width, height, depth, color, interlace)), zlib.decompressobj()
            if scan.remaining > PNG_RAW_MAX:
                raise _Bad("PNG image is too large to check")
        elif name == b"PLTE":
            palette = True
        elif name == b"IDAT":
            if idat == "closed":
                raise _Bad("PNG IDAT chunks are not consecutive")
            if header[3] == 3 and not palette:
                raise _Bad("PNG palette image has no PLTE before IDAT")
            idat, pending = "open", body
            while True:
                limit = min(scan.remaining + 1, 1 << 20)
                out = inflate.decompress(pending, limit)
                scan.feed(out)
                pending = inflate.unconsumed_tail
                if not pending and len(out) < limit:
                    break
        elif name == b"IEND":
            if length or pos != len(data):
                raise _Bad("PNG has bytes after IEND")
            break
    if idat == "none" or not inflate.eof or inflate.unused_data:
        raise _Bad("PNG image data is missing, truncated or followed by extra data")
    scan.finish()


def _jpeg(data):
    """SOI; every marker segment's length; one frame header with plausible dimensions; non-zero scans; EOI at the end."""
    pos, frame, scans = 2, None, 0
    while True:
        if pos >= len(data) or data[pos] != 0xFF:
            raise _Bad("JPEG marker expected")
        while pos < len(data) and data[pos] == 0xFF:
            pos += 1
        if pos >= len(data):
            raise _Bad("JPEG ends inside a marker")
        marker, pos = data[pos], pos + 1
        if marker == 0xD9:
            if pos != len(data):
                raise _Bad("JPEG has bytes after EOI")
            break
        if marker in (0x00, 0x01, 0xD8) or 0xD0 <= marker <= 0xD7:
            raise _Bad("JPEG has a marker out of place")
        length = int.from_bytes(data[pos:pos + 2], "big")
        if length < 2 or pos + length > len(data):
            raise _Bad("JPEG segment runs past the end of the file")
        segment, pos = data[pos + 2:pos + length], pos + length
        if marker in JPEG_SOF:
            if frame or len(segment) < 6 or not 1 <= segment[5] <= 4 or len(segment) != 6 + 3 * segment[5]:
                raise _Bad("JPEG frame header is malformed or repeated")
            height, width = struct.unpack(">HH", segment[1:5])
            _pixels(width, height, 65535)
            frame = (width, height)
        elif marker == 0xDA:
            if not frame or not segment or len(segment) != 4 + 2 * segment[0]:
                raise _Bad("JPEG scan header is malformed or precedes the frame header")
            start = pos
            while True:
                pos = data.find(b"\xff", pos)
                if pos < 0 or pos + 1 >= len(data):
                    raise _Bad("JPEG scan is not terminated")
                if data[pos + 1] == 0 or 0xD0 <= data[pos + 1] <= 0xD7:
                    pos += 2
                    continue
                break
            if not data[start:pos].strip(b"\x00"):
                raise _Bad("JPEG scan data is empty or all zero")
            scans += 1
    if not scans:
        raise _Bad("JPEG has no scan")


def _webp(data):
    """RIFF size equals the file size; chunks tile it; VP8, VP8L or VP8X first with plausible dimensions; image data."""
    if int.from_bytes(data[4:8], "little") + 8 != len(data):
        raise _Bad("WebP RIFF size does not equal the file size")
    pos, first, image = 12, None, False
    while pos < len(data):
        if len(data) - pos < 8:
            raise _Bad("WebP chunk header is truncated")
        name, length = data[pos:pos + 4], int.from_bytes(data[pos + 4:pos + 8], "little")
        end = pos + 8 + length + (length & 1)
        if end > len(data):
            raise _Bad("WebP chunk runs past the end of the file")
        body, pos = data[pos + 8:pos + 8 + length], end
        if first is None:
            first = name
            if name == b"VP8 " and len(body) >= 10 and body[3:6] == b"\x9d\x01\x2a" and not body[0] & 1:
                size = (int.from_bytes(body[6:8], "little") & 0x3FFF, int.from_bytes(body[8:10], "little") & 0x3FFF)
            elif name == b"VP8L" and len(body) >= 5 and body[0] == 0x2F:
                bits = int.from_bytes(body[1:5], "little")
                size = ((bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1)
            elif name == b"VP8X" and len(body) >= 10:
                size = (int.from_bytes(body[4:7], "little") + 1, int.from_bytes(body[7:10], "little") + 1)
            else:
                raise _Bad("WebP does not start with a valid VP8, VP8L or VP8X chunk")
            _pixels(*size, 16384)
        skip = {b"VP8 ": 10, b"VP8L": 5, b"ANMF": 16}.get(name)
        image = image or (skip is not None and bool(body[skip:].strip(b"\x00")))
    if not image:
        raise _Bad("WebP has no non-zero image data")


def _box(reader):
    """(type, payload size) of the next ISO BMFF box, 32- or 64-bit sized; size 0 (to end of file) is refused."""
    size, name = struct.unpack(">I4s", _exact(reader, 8))
    header = 8
    if size == 1:
        size, header = struct.unpack(">Q", _exact(reader, 8))[0], 16
    if size < header or not all(0x20 <= c < 0x7F for c in name):
        raise _Bad(f"box {name!r} has an invalid size or type")
    return name, size - header


def _children(body):
    """[(type, payload)] of the boxes that must tile body exactly (bytes already in memory, so bounded)."""
    reader, out = io.BytesIO(body), []
    while reader.tell() < len(body):
        name, size = _box(reader)
        out.append((name, _exact(reader, size)))
    return out


def _one(boxes, name, parent):
    found = [body for kind, body in boxes if kind == name]
    if len(found) != 1:
        raise _Bad(f"MP4/MOV {parent} needs exactly one {name.decode()} box")
    return found[0]


def _handler(trak):
    """A trak's media handler type (b'vide', b'soun'...): its one mdia's one hdlr, a full box whose handler_type
    follows version/flags and pre_defined."""
    hdlr = _one(_children(_one(_children(trak), b"mdia", "trak")), b"hdlr", "mdia")
    if len(hdlr) < 12:
        raise _Bad("MP4/MOV hdlr box is truncated")
    return hdlr[8:12]


def _mvhd_duration(moov):
    """The movie duration from the one mvhd box; moov's children must tile it exactly, and at least one trak must be a
    video track (handler vide), so sound alone or no track at all is not a screen recording."""
    duration, video = None, False
    for name, body in _children(moov):
        if name == b"trak":
            video = _handler(body) == b"vide" or video
        elif name == b"mvhd":
            if duration is not None or len(body) < (32 if body[:1] == b"\x01" else 20):
                raise _Bad("moov has a malformed or repeated mvhd")
            scale, duration = struct.unpack(">IQ", body[20:32]) if body[0] == 1 else struct.unpack(">II", body[12:20])
            duration = 0 if not scale or duration in (0xFFFFFFFF, 0xFFFFFFFFFFFFFFFF) else duration
    if duration is None:
        raise _Bad("moov has no mvhd")
    if not video:
        raise _Bad("MP4/MOV has no video track")
    return duration


def _mp4(reader):
    """Top-level boxes tile the whole file: ftyp first, one moov whose mvhd duration is positive, non-zero mdat."""
    seen, duration, data = [], 0, False
    while reader.peek(1):
        name, size = _box(reader)
        if not seen and name != b"ftyp":
            raise _Bad("MP4/MOV does not start with ftyp")
        if name in (b"ftyp", b"moov") and name in seen:
            raise _Bad(f"MP4/MOV has more than one {name.decode()} box")
        if name == b"ftyp":
            if not 8 <= size <= 4096:
                raise _Bad("ftyp box has an implausible size")
            _exact(reader, size)
        elif name == b"moov":
            if size > MOOV_MAX_BYTES:
                raise _Bad("moov box is too large to check")
            duration = _mvhd_duration(_exact(reader, size))
        else:
            nonzero = _skip_exact(reader, size)
            data = data or (name == b"mdat" and size > 0 and nonzero)
        seen.append(name)
    if b"moov" not in seen or b"mdat" not in seen:
        raise _Bad("MP4/MOV needs ftyp, moov and mdat boxes")
    if not duration:
        raise _Bad("MP4/MOV mvhd duration is 0 or unknown")
    if not data:
        raise _Bad("MP4/MOV mdat is empty or all zero")


def _ebml(reader, element_id):
    """An EBML element ID (None at end of file) or data size (None when unknown)."""
    first = reader.read(1)
    if not first:
        if element_id:
            return None
        raise _Bad("WebM/MKV element is truncated")
    length = 9 - first[0].bit_length()
    if length > (4 if element_id else 8):
        raise _Bad("WebM/MKV element has an invalid ID or size")
    value = int.from_bytes(first + _exact(reader, length - 1), "big")
    if element_id:
        return value
    value &= (1 << 7 * length) - 1
    return None if value == (1 << 7 * length) - 1 else value


def _block(reader, element, size):
    """Whether a Cluster child carries non-zero frame data (SimpleBlock, or a BlockGroup's Block); others are skipped."""
    start = reader.tell()
    if element in (SIMPLE_BLOCK, BLOCK):
        if _ebml(reader, False) is None:
            raise _Bad("WebM/MKV block has an invalid track number")
        _exact(reader, 3)
        left = size - (reader.tell() - start)
        if left < 0:
            raise _Bad("WebM/MKV block header overruns the block")
        return _skip_exact(reader, left) and left > 0
    if element != BLOCK_GROUP:
        _skip_exact(reader, size)
        return False
    data = False
    while reader.tell() - start < size:
        child, length = _ebml(reader, True), _ebml(reader, False)
        if child is None or length is None:
            raise _Bad("WebM/MKV BlockGroup is malformed")
        data = _block(reader, child, length) or data
    if reader.tell() - start != size:
        raise _Bad("WebM/MKV BlockGroup child overruns the group")
    return data


def _elements(body, what):
    """[(id, payload)] of the known-size EBML elements that tile body exactly (bytes already in memory)."""
    reader, out = io.BytesIO(body), []
    while reader.tell() < len(body):
        element, size = _ebml(reader, True), _ebml(reader, False)
        if size is None:
            raise _Bad(f"WebM/MKV {what} element has an unknown size")
        out.append((element, _exact(reader, size)))
    return out


def _has_video(tracks):
    """Whether a Tracks body holds a TrackEntry whose one TrackType is 1 (video)."""
    video = False
    for element, entry in _elements(tracks, "Tracks"):
        if element == TRACK_ENTRY:
            types = [body for child, body in _elements(entry, "TrackEntry") if child == TRACK_TYPE]
            if len(types) != 1 or not 1 <= len(types[0]) <= 8:
                raise _Bad("WebM/MKV TrackEntry needs exactly one TrackType")
            video = int.from_bytes(types[0], "big") == VIDEO_TRACK or video
    return video


def _matroska(reader):
    """EBML header with DocType webm or matroska, then one Segment to the end of the file with one Tracks element holding
    a video track, and non-zero Cluster data."""
    if _ebml(reader, True) != EBML:
        raise _Bad("not an EBML file")
    size = _ebml(reader, False)
    if size is None or size > 4096:
        raise _Bad("EBML header has an implausible size")
    header, doctype = io.BytesIO(_exact(reader, size)), None
    while header.tell() < size:
        element, length = _ebml(header, True), _ebml(header, False)
        if length is None:
            raise _Bad("EBML header element has an unknown size")
        value = _exact(header, length)
        doctype = value.rstrip(b"\x00") if element == EBML_DOCTYPE else doctype
    if doctype not in (b"webm", b"matroska"):
        raise _Bad("EBML DocType is not webm or matroska")
    if _ebml(reader, True) != SEGMENT:
        raise _Bad("WebM/MKV has no Segment after its EBML header")
    size = _ebml(reader, False)
    end, data, pending, video = None if size is None else reader.tell() + size, False, None, None
    while end is None or reader.tell() < end:
        element, pending = (pending if pending is not None else _ebml(reader, True)), None
        if element is None:
            if end is None:
                break
            raise _Bad("WebM/MKV Segment runs past the end of the file")
        size = _ebml(reader, False)
        if element == CLUSTER:
            stop = None if size is None else reader.tell() + size
            while stop is None or reader.tell() < stop:
                child = _ebml(reader, True)
                if child is None and stop is None and end is None:
                    break
                if child is None:
                    raise _Bad("WebM/MKV Cluster runs past the end of the file")
                if stop is None and child in SEGMENT_CHILDREN:
                    pending = child
                    break
                length = _ebml(reader, False)
                if length is None:
                    raise _Bad("WebM/MKV Cluster child has an unknown size")
                data = _block(reader, child, length) or data
            if stop is not None and reader.tell() != stop:
                raise _Bad("WebM/MKV Cluster child overruns its Cluster")
        elif size is None:
            raise _Bad("WebM/MKV element other than Segment or Cluster has an unknown size")
        elif element == TRACKS:
            if video is not None or size > TRACKS_MAX_BYTES:
                raise _Bad("WebM/MKV has more than one Tracks element, or one too large to check")
            video = _has_video(_exact(reader, size))
        else:
            _skip_exact(reader, size)
        if end is not None and reader.tell() > end:
            raise _Bad("WebM/MKV element overruns its Segment")
    if reader.peek(1):
        raise _Bad("WebM/MKV has bytes after its Segment")
    if not video:
        raise _Bad("WebM/MKV has no Tracks element with a video track")
    if not data:
        raise _Bad("WebM/MKV has no non-zero Cluster block data")


def media_problem(kind, reader):
    """Why the stream is not a structurally sound capture (PNG, JPEG, WebP) or recording (MP4/MOV, WebM/MKV), or None."""
    try:
        if kind == "screen_capture":
            data = reader.read(CAPTURE_MAX_BYTES + 1)
            if len(data) > CAPTURE_MAX_BYTES:
                raise _Bad(f"capture is larger than {CAPTURE_MAX_BYTES} bytes")
            parse = (_png if data[:8] == PNG else _jpeg if data[:3] == b"\xff\xd8\xff" else
                     _webp if data[:4] == b"RIFF" and data[8:12] == b"WEBP" else None)
            if parse is None:
                raise _Bad("not a PNG, JPEG or WebP image")
            parse(data)
        else:
            head = reader.peek(8)
            parse = _mp4 if head[4:8] == b"ftyp" else _matroska if head[:4] == EBML.to_bytes(4, "big") else None
            if parse is None:
                raise _Bad("not an MP4/MOV or WebM/MKV recording")
            parse(reader)
    except _Bad as error:
        return str(error)
    except (ValueError, IndexError, OverflowError, struct.error, zlib.error) as error:
        return f"malformed {kind} ({type(error).__name__})"
    return None


def same_path(first, second):
    a, b = windows_path_key(first), windows_path_key(second)
    return a is not None and a == b


def contradictions(kind, data, receipt):
    """Where a verified artifact disagrees with the receipt it is attached to; unverifiable paths disagree.

    The scan must name exactly the four app folders the verifier derives from the recorded recipient (row b), and
    the recorded home must be the app folder under the recorded local data path."""
    if kind == "environment_scan":
        recipient, env = receipt["recipient"], receipt["environment"]
        found = ["account_sha256"] if data["account_sha256"] != recipient["account_sha256"] else []
        found += [key for key in IDENTITY[1:] if not same_path(data[key], recipient[key])]
        found += [key for key in FINDINGS if data[key] != env[key]]
        expected = record_roots(recipient)
        if (not expected or not same_path(recipient["home_path"], expected["app_local"])) and "home_path" not in found:
            found.append("home_path")
        if not expected or not all(same_path(data["roots"][label], expected[label]) for label in ROOT_LABELS):
            found.append("roots")
        return found
    if "installation_path" in data and not same_path(data["installation_path"], receipt["installation_path"]):
        return ["installation_path"]
    return []


def _locate(root, ref):
    """(code, node): ref names a regular, unlinked file inside root, or an unmet code (row f2)."""
    if check_ref(ref, "ref"):
        return "evidence_path_invalid", None
    try:
        base = Path(root).resolve(strict=True)
    except (OSError, RuntimeError, TypeError, ValueError):
        return "evidence_root_missing", None
    if not base.is_dir():
        return "evidence_root_missing", None
    node = base
    for part in ref["path"].split("/"):
        node = node / part
        try:
            info = node.lstat()
        except OSError:
            return "evidence_missing", None
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            return "evidence_link", None
    if not stat.S_ISREG(info.st_mode):
        return "evidence_not_file", None
    if not node.resolve(strict=True).is_relative_to(base):
        return "evidence_outside_root", None
    return None, node


def check_artifact(root, ref, receipt=None):
    """(code, data, detail). Integrity, then the content its kind requires, then (with a receipt) its run binding."""
    code, node = _locate(root, ref)
    if code:
        return code, None, ""
    kind = ref["kind"]
    try:  # one pass: the structure checked is in the bytes hashed
        with open(node, "rb") as stream:
            reader = _Hashed(stream)
            problem = media_problem(kind, reader) if kind in MEDIA else None
            body = b"" if kind in MEDIA else reader.read(ARTIFACT_MAX_BYTES + 1)
            _skip(reader, None)
    except OSError:
        return "evidence_missing", None, ""
    if reader.digest.hexdigest() != ref["sha256"]:
        return "evidence_sha256_mismatch", None, ""
    if kind in MEDIA:
        if not problem and reader.pos < MEDIA_MIN_BYTES[kind]:
            problem = f"{kind} is smaller than {MEDIA_MIN_BYTES[kind]} bytes"
        return ("evidence_content_invalid", None, problem) if problem else (None, None, "")
    try:
        data = parse_json(body, ARTIFACT_MAX_BYTES)
    except (ValueError, UnicodeDecodeError, RecursionError) as error:
        return "evidence_content_invalid", None, f"not strict JSON ({str(error)[:120]})"
    errors = check_artifact_data(data, kind)
    if errors:
        return "evidence_content_invalid", None, errors[0][:200]
    if receipt is None:
        return None, data, ""
    if data["run_id"] != receipt["run_id"]:
        return "evidence_run_mismatch", None, "artifact belongs to another run"
    found = contradictions(kind, data, receipt)
    return ("evidence_contradicts_receipt", None, ", ".join(found)) if found else (None, data, "")


def check_evidence(root, ref, receipt=None):
    """The unmet code for one reference, or None when it is verified."""
    return check_artifact(root, ref, receipt)[0]


# ---------------------------------------------------------------- legacy receipts (row h)

LEGACY = {"packaged_engine": str, "empty_first_launch": bool, "python_node_codex_not_on_path": bool,
          "offline_history_on_empty_first_launch": bool, "managed_storage_summary": str,
          "interrupted_journal_review_and_restore": str, "completed_undo_update_and_removal": str,
          "offline_local_zip_lifecycle": dict, "no_bundled_addons": bool, "different_windows_account": str,
          "real_publisher_and_game_acceptance": str}
LEGACY_LIFECYCLE = {"install": str, "update": str, "remove": str, "previous_files_retained": bool, "settings_preserved": bool}


def classify_legacy(data):
    """Map tests/desktop_packaged_acceptance.py output to same-account engine_test claims; it never passes the gate."""
    errors = _object(data, "$", ("packaged_engine", "different_windows_account"), tuple(LEGACY))
    for key, kind in LEGACY.items():
        if key in data and type(data[key]) is not kind:
            errors.append(f"$.{key}: expected {kind.__name__}")
    life = data.get("offline_local_zip_lifecycle", {})
    if isinstance(life, dict):
        errors += _object(life, "$.offline_local_zip_lifecycle", (), tuple(LEGACY_LIFECYCLE))
        errors += [f"$.offline_local_zip_lifecycle.{k}: expected {t.__name__}" for k, t in LEGACY_LIFECYCLE.items()
                   if k in life and type(life[k]) is not t]
    if errors:
        return errors, []
    observed = {
        "first_launch_empty": (data.get("empty_first_launch") is True and data.get("no_bundled_addons") is True,
                               {"selections": 0, "bundled_addons": 0, "preselected_game": False}),
        "install": (life.get("install") == "passed", {"installed_version_matches": True}),
        "update": (life.get("update") == "passed" and life.get("previous_files_retained") is True,
                   {"updated_version_matches": True, "previous_files_retained": True}),
        "packaged_interruption_recovery": (data.get("interrupted_journal_review_and_restore") == "passed",
                                           {"interruption_reviewed": True, "files_and_ownership_reconciled": True}),
    }
    cases = [{"id": name, "tier": "engine_test", "status": "passed" if observed.get(name, (False,))[0] else "not_run",
              "evidence": [], "facts": observed[name][1] if observed.get(name, (False,))[0] else {}} for name in CASE_IDS]
    return [], cases


# ---------------------------------------------------------------- Windows paths and identity (row f1)

SHORT_NAME = re.compile(r"~\d")
BAD_NAME = re.compile(r'[<>:"|?*]')


def windows_path_key(value):
    """A case-insensitive comparison key for an absolute Windows path, or None when equality is unverifiable.

    Uses ntpath semantics whatever the host. \\\\?\\ and \\\\?\\UNC\\ prefixes are removed, / and doubled or
    trailing separators are normalized. Relative and drive-relative paths, device paths, . and .. parts,
    8.3 short names, trailing dots/spaces, device names (CON, NUL.txt...) and alternate streams cannot be proven
    distinct off Windows.
    casefold() may merge names Windows keeps apart (ß/ss); that only errs toward "same path".
    """
    if not isinstance(value, str) or not value or len(value) > 32767 or any(ord(c) < 32 for c in value):
        return None
    path = value.replace("/", "\\")
    if path.upper().startswith("\\\\?\\UNC\\"):
        path = "\\\\" + path[8:]
    elif path.startswith("\\\\?\\"):
        path = path[4:]
    elif path.startswith(("\\\\.\\", "\\??\\")):
        return None
    drive, rest = ntpath.splitdrive(path)
    unc = drive.startswith("\\\\")
    if not (rest.startswith("\\") or (unc and not rest)) or not (re.fullmatch(r"[A-Za-z]:", drive) or
                                         (unc and len(drive[2:].split("\\")) == 2 and all(drive[2:].split("\\")))):
        return None
    parts = [part for part in rest.split("\\") if part]
    drive_parts = drive[2:].split("\\") if unc else [drive]
    if any(part in (".", "..") or SHORT_NAME.search(part) or BAD_NAME.search(part) or part != part.rstrip(" .")
           or RESERVED.fullmatch(part) for part in parts + (drive_parts if unc else [])):
        return None
    return tuple(part.casefold() for part in drive_parts + parts)


def paths_overlap(first, second):
    """True when two Windows paths are equal, nested, or cannot be proven different."""
    a, b = windows_path_key(first), windows_path_key(second)
    if a is None or b is None:
        return True
    shorter, longer = sorted((a, b), key=len)
    return longer[:len(shorter)] == shorter


def path_independent(builder, recipient):
    return not any(paths_overlap(recipient[r], builder[b]) for r in IDENTITY[1:] for b in IDENTITY[1:])


def account_digest(sid):
    """Redacted account identity: sha256 of the upper-cased SID (or DOMAIN\\user)."""
    return hashlib.sha256(sid.strip().upper().encode("utf-8")).hexdigest()


def unmet(code, detail="", case=None):
    return {"code": code, **({"case": case} if case else {}), **({"detail": detail} if detail else {})}


def provenance_unmet(receipt):
    """Fixtures and unfinished harness output never support a release claim (row a4)."""
    value = receipt["provenance"]
    return [] if value == "recipient_run" else [unmet("provenance_not_recipient_run", value)]


def independence_unmet(receipt):
    """Different account AND path, as both recorded and recomputed; any doubt is the same run (row f1)."""
    builder, recipient, claimed = receipt["builder"], receipt["recipient"], receipt["comparison"]
    found = []
    if not claimed["account_differs"] or builder["account_sha256"] == recipient["account_sha256"]:
        found.append(unmet("same_account", "recipient account is the builder account or was not recorded as different"))
    if not claimed["path_differs"] or not path_independent(builder, recipient):
        found.append(unmet("same_path", "recipient profile/home/data paths overlap the builder's or cannot be proven different"))
    return found


def shared_installations(receipt):
    """The builder game installations the recipient's installation equals, is nested in, contains, or cannot be proven
    separate from (row f3); None while no installation is recorded."""
    path = receipt["installation_path"]
    return None if path is None else [game for game in receipt["builder"]["game_installation_paths"] if paths_overlap(path, game)]


def installation_unmet(receipt):
    """The recipient's installation is recorded, provably absolute, outside every builder and recipient profile, home and
    data path, and shared with a builder game installation exactly when the receipt says so (rows f1, f3). A declared,
    computed shared installation is allowed: it neither blocks nor caps a tier, and the verdict reports it."""
    path = receipt["installation_path"]
    if path is None:
        return [unmet("installation_not_recorded", "set installation_path to the installation the recipient chose")]
    if windows_path_key(path) is None:
        return [unmet("installation_path_unverifiable", path[:200])]
    found = [unmet(f"installation_in_{who}_paths", path[:200]) for who in ("builder", "recipient")
             if any(paths_overlap(path, receipt[who][key]) for key in IDENTITY[1:])]
    shared, declared = shared_installations(receipt), receipt["shared_game_install"]
    if shared and not declared:
        found.append(unmet("undeclared_shared_installation", "the installation overlaps the builder's " + ", ".join(shared)[:180]))
    if declared and not shared:
        found.append(unmet("shared_installation_contradicted", "shared_game_install is true but no builder game installation overlaps"))
    return found


def sharing_report(receipt):
    """What the verdict states about the installation: shared only when declared AND computed."""
    shared = shared_installations(receipt)
    return {"shared_game_install": bool(shared) and receipt["shared_game_install"],
            "installation_comparison": {"installation_path": receipt["installation_path"],
                                        "builder_game_installation_paths": receipt["builder"]["game_installation_paths"],
                                        "overlapping": shared or []}}


# ---------------------------------------------------------------- environment scans (rows b, c)

APP_ID = "io.kitguide.desktop"
# Tauri puts the installed app under %LOCALAPPDATA%/<productName> (and the roaming twin). The identifier
# (APP_ID) is the app-data folder; it moved from the old app ID, whose folder beside an app folder is inherited state.
# The productName is now Kitguide; a leftover Addonwell install folder is inherited state too. Both are scanned in
# scan_inherited, never as a fifth schema root.
PRODUCT_INSTALL = "Kitguide"
LEGACY_INSTALLS = ("Addonwell",)
LEGACY_APP_IDS = ("io.addonwell.desktop",)
# Standard Windows (and Windows Terminal/PowerShell) variables. Any other name might hold a credential.
BENIGN_ENV = frozenset("""ALLUSERSPROFILE APPDATA COMMONPROGRAMFILES COMMONPROGRAMFILES(X86) COMMONPROGRAMW6432 COMPUTERNAME
    COMSPEC DRIVERDATA HOMEDRIVE HOMEPATH LOCALAPPDATA LOGONSERVER NUMBER_OF_PROCESSORS ONEDRIVE ONEDRIVECONSUMER OS PATH
    PATHEXT PROCESSOR_ARCHITECTURE PROCESSOR_IDENTIFIER PROCESSOR_LEVEL PROCESSOR_REVISION PROGRAMDATA PROGRAMFILES
    PROGRAMFILES(X86) PROGRAMW6432 PROMPT PSMODULEPATH PUBLIC SESSIONNAME SYSTEMDRIVE SYSTEMROOT TEMP TMP USERDOMAIN
    USERDOMAIN_ROAMINGPROFILE USERNAME USERPROFILE WINDIR WT_SESSION WT_PROFILE_ID POWERSHELL_DISTRIBUTION_CHANNEL USERDNSDOMAIN
    CLIENTNAME ONEDRIVECOMMERCIAL ZES_ENABLE_SYSMAN __PYVENV_LAUNCHER__""".split())
CMD_INTERNAL = re.compile(r"=(?:[A-Z]:|EXITCODE|EXITCODEASCII)")
# Profile-relative and roaming-relative (%APPDATA%) credential files and folders; presence alone is a finding.
CREDENTIAL_FILES = (".git-credentials", ".config/git/credentials", ".netrc", "_netrc", ".npmrc", ".yarnrc", ".yarnrc.yml",
                    ".pypirc", ".docker/config.json", ".aws/credentials", ".ssh", ".config/gh")
ROAMING_CREDENTIAL_FILES = ("GitHub CLI", "GitHub Desktop")
CODEX_NAME = re.compile(r"(?:^|[^a-z0-9])codex(?:[^a-z0-9]|$)", re.IGNORECASE)  # codex, codex.cmd, codex-*, OpenAI.Codex_*
SCAN_SHOWN = 50
CONTROL = re.compile(r"[\x00-\x1f]")


ROOT_FOLDERS = {"app_local": ("local_data_path", APP_ID), "app_roaming": ("roaming_data_path", APP_ID),
                "local_addonwell": ("local_data_path", PRODUCT_INSTALL), "roaming_addonwell": ("roaming_data_path", PRODUCT_INSTALL)}
assert tuple(ROOT_FOLDERS) == ROOT_LABELS
# Browser runtimes Kitguide leaves in the temp folder rather than its own folders: geckodriver's private Firefox profile
# (publisher_browser.Firefox), the update check's PublisherSession home (check_updates.firefox_coverage) and the harness
# (kitguide-recipient-*). addonwell-* is what an earlier Addonwell build or harness left there, so it still matches.
RUNTIME_TEMP = re.compile(r"(?:rust_mozprofile|forever-update-check-|addonwell-|kitguide-)", re.IGNORECASE)


def record_roots(identity):
    """The four app folders of an account, derived from its recorded local and roaming data paths: Tauri app data
    (local, roaming, under APP_ID) and the product install folders (local, roaming, under PRODUCT_INSTALL). {} unless
    the local and roaming data paths are provably absolute and neither equals nor is nested in the other, and all
    four folders are pairwise separate, so aliased (local == roaming), nested or unverifiable locations can never
    stand in for one another."""
    bases = [identity.get(key) for key, _ in ROOT_FOLDERS.values()]
    if not all(isinstance(base, str) and windows_path_key(base) for base in bases):
        return {}
    if paths_overlap(identity["local_data_path"], identity["roaming_data_path"]):
        return {}
    roots = {label: ntpath.join(identity[key], name) for label, (key, name) in ROOT_FOLDERS.items()}
    return {} if any(paths_overlap(a, b) for a, b in combinations(roots.values(), 2)) else roots


def _env(env, name):
    return next((value for key, value in env.items() if key.upper() == name), None)


def _entries(directory, file_ok=False):
    """(names, problem): names in a directory, [] when provably nothing is there, or a problem. A link or junction at the
    path that cannot be listed (dangling, or its target unreachable) is 'unreadable', never absent. Something other than
    a folder at the path is 'not-a-folder', unless file_ok says a file there is expected and holds no entries."""
    try:
        return sorted(os.listdir(directory)), None
    except (FileNotFoundError, NotADirectoryError) as error:
        state = _exists(directory)  # a file further up (NotADirectoryError off Windows) means nothing can be here
        if state is False or (state and isinstance(error, NotADirectoryError) and file_ok and os.path.isfile(directory)
                              and not os.path.islink(directory)):
            return [], None
        return [], "not-a-folder" if state and isinstance(error, NotADirectoryError) else "unreadable"
    except (OSError, ValueError):
        return [], "unreadable"


def _shown(prefix, names):
    """At most SCAN_SHOWN findings for these names, then one '+N more'."""
    found = {f"{prefix}/{name[:150]}" for name in names[:SCAN_SHOWN]}
    return found | ({f"{prefix}/+{len(names) - SCAN_SHOWN} more"} if len(names) > SCAN_SHOWN else set())


def _finish(found):
    """Sorted findings that always fit the receipt and its artifact: control characters replaced, each within FINDING,
    at most LIMITS['list'] in all with the rest summarised. A long or hostile name can never make a scan unrecordable."""
    items = set()
    for item in found:
        kind, _, rest = CONTROL.sub("?", item).partition(":")
        items.add(f"{kind}:{rest[:200]}")
    items = sorted(items)
    if len(items) > LIMITS["list"]:
        keep = LIMITS["list"] - 1
        items = items[:keep] + [f"{items[keep].split(':', 1)[0]}:+{len(items) - keep} more"]
    return items


def scan_inherited(roots, temps=None):
    """Fail closed: the folder existing at all, and every entry in it, is inherited state (names only, never contents).

    temps are the recipient's temp folders (the harness derives local\\Temp from the recorded identity and adds TEMP and
    TMP); a leftover Kitguide (or earlier Addonwell) browser runtime there is inherited too. None means the temp
    folders were not scanned.
    """
    found = set()
    for label in ROOT_LABELS:
        root = roots.get(label)
        if not root:
            found.add(f"file:{label}?unscanned")
            continue
        state = _exists(root)
        if state is None:
            found.add(f"file:{label}?unreadable")
        if not state:
            continue
        found.add(f"file:{label}")
        names, problem = _entries(root) if os.path.isdir(root) and not os.path.islink(root) else ([], None)
        found |= _shown(f"file:{label}", names)
        found |= {f"file:{label}?{problem}"} if problem else set()
    # A prior Addonwell install folder next to the current Kitguide product folder, and the old app ID's data folder
    # next to an app folder, are inherited state (names listed; no file opened or written). Not a fifth schema root: the
    # receipt still names exactly the four derived folders.
    beside = {"app_local": LEGACY_APP_IDS, "app_roaming": LEGACY_APP_IDS,
              "local_addonwell": LEGACY_INSTALLS, "roaming_addonwell": LEGACY_INSTALLS}
    for label, legacies in beside.items():
        root = roots.get(label)
        if not root:
            continue
        # os.path, not ntpath: roots in tests (and a live scan) are real filesystem paths.
        parent = os.path.dirname(root)
        for legacy in legacies:
            if legacy in (APP_ID, PRODUCT_INSTALL):
                continue  # would be the current folder, already scanned as this root
            path = os.path.join(parent, legacy)
            found |= _presence(f"file:legacy_{label}", path)
            if _exists(path):
                names, problem = _entries(path) if os.path.isdir(path) and not os.path.islink(path) else ([], None)
                found |= _shown(f"file:legacy_{label}", names)
                found |= {f"file:legacy_{label}?{problem}"} if problem else set()
    if temps is None:
        found.add("file:temp?unscanned")
    for index, temp in enumerate(temps or ()):
        names, problem = _entries(temp)
        found |= _shown("file:temp", [name for name in names if RUNTIME_TEMP.match(name)])
        found |= {f"file:temp?{problem}-{index}"} if problem else set()
    return _finish(found)


# ---- presence checks (names only; unknown is never clean)

def _exists(path):
    """True when anything (folder, file, link, junction) is at path, False when provably nothing, None when unknown. A
    path below a link or junction that cannot be followed is unknown, not absent (see _below_followable)."""
    try:
        os.lstat(path)
        return True
    except (FileNotFoundError, NotADirectoryError):
        return _below_followable(path)
    except (OSError, ValueError):
        return None


def _below_followable(path):
    """For a path that is not there: False when its nearest existing ancestor (a folder, or a file nothing can lie under)
    can be followed, so nothing can be at path; None when that ancestor is a dangling or unreachable link or junction, or
    cannot be examined. Bounded by the path's depth."""
    node = os.path.normpath(path)
    while (parent := os.path.dirname(node)) != node:
        node = parent
        try:
            os.lstat(node)
        except (FileNotFoundError, NotADirectoryError):
            continue
        except (OSError, ValueError):
            return None
        return False if os.path.exists(node) else None
    return False


def _presence(finding, path):
    state = _exists(path)
    return {finding} if state else {f"{finding}?unreadable"} if state is None else set()


# ---- credentials

# Browser profile roots under the recorded local or roaming data path. '*' matches any channel suffix (Chrome Beta,
# Edge SxS, Brave-Browser-Nightly...). A root existing at all is pre-existing browser data; nothing inside is opened.
BROWSER_ROOTS = (("roaming", "Mozilla\\Firefox"), ("local", "Mozilla\\Firefox"), ("roaming", "LibreWolf"), ("roaming", "Waterfox"),
                 ("roaming", "Opera Software"), ("local", "Google\\Chrome*\\User Data"), ("local", "Microsoft\\Edge*\\User Data"),
                 ("local", "BraveSoftware\\Brave-Browser*\\User Data"), ("local", "Chromium\\User Data"), ("local", "Vivaldi\\User Data"))


def scan_browser_roots(local, roaming):
    """The account has no pre-existing browser profile data: every root in BROWSER_ROOTS, derived from the recorded local
    and roaming data paths, is provably absent. A root that exists is `file:browser/<scope>/<root>`; one whose existence
    (or whose wildcard parent) cannot be read is the same with '?unreadable'."""
    if not (local and roaming):
        return {"file:browser?unscanned"}
    found = set()
    for scope, pattern in BROWSER_ROOTS:
        nodes = [("", local if scope == "local" else roaming)]
        for part in pattern.split("\\"):
            if "*" not in part:
                nodes = [(f"{rel}/{part}", os.path.join(node, part)) for rel, node in nodes]
                continue
            listed = []
            for rel, node in nodes:
                names, problem = _entries(node)
                found |= {f"file:browser/{scope}{rel}?{problem}"} if problem else set()
                listed += [(f"{rel}/{name}", os.path.join(node, name)) for name in names if fnmatchcase(name.casefold(), part.casefold())]
            nodes = listed
        for rel, node in nodes:
            found |= _presence(f"file:browser/{scope}{rel}", node)
    return found


def scan_vault(local, roaming):
    """Windows Vault credentials (web credentials `cmdkey` does not list): any *.vcrd directly in local or roaming
    Microsoft\\Vault or in a vault folder beneath it. Counted, never read; an unreadable vault folder is not clean."""
    if not (local and roaming):
        return {"file:windows_vault?unscanned"}
    found = set()
    for scope, base in (("local", local), ("roaming", roaming)):
        vault = os.path.join(base, "Microsoft", "Vault")
        names, problem = _entries(vault)
        count, problems = sum(name.casefold().endswith(".vcrd") for name in names), {problem} if problem else set()
        for name in names:
            entries, problem = _entries(os.path.join(vault, name), file_ok=True)  # a plain file there holds no entries
            count += sum(entry.casefold().endswith(".vcrd") for entry in entries)
            problems |= {problem} if problem else set()
        found |= {f"file:windows_vault/{scope}={count}"} if count else set()
        found |= {f"file:windows_vault/{scope}?{problem}" for problem in problems}
    return found


def credential_manager(output):
    """`cmdkey /list` proves an empty Credential Manager only as exactly two lines, a header and `* NONE *`
    (the header may be localised). Not run, failed (None) or anything else is a finding."""
    if not isinstance(output, str):
        return {"file:credential_manager?unread"}
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    return set() if len(lines) == 2 and lines[1] == "* NONE *" else {"file:credential_manager"}


def scan_credentials(env, profile, credential_store=None, local=None, roaming=None):
    """Any variable outside the standard Windows set, credential files, a Credential Manager not provably empty, Windows
    Vault credentials and any pre-existing browser profile root.

    credential_store is `cmdkey /list` output. local and roaming are the recorded local and roaming data paths; None means
    the locations under them were not scanned, which is a finding.
    """
    found = {f"env:{name.upper()[:190]}" for name in env if name.upper() not in BENIGN_ENV and not CMD_INTERNAL.fullmatch(name.upper())}
    for rel in CREDENTIAL_FILES if profile else ():
        found |= _presence(f"file:profile/{rel}", os.path.join(profile, *rel.split("/")))
    for rel in ROAMING_CREDENTIAL_FILES if roaming else ():
        found |= _presence(f"file:roaming/{rel}", os.path.join(roaming, rel))
    found |= set() if profile else {"file:profile?unscanned"}
    return _finish(found | credential_manager(credential_store) | scan_vault(local, roaming) | scan_browser_roots(local, roaming))


# ---- Codex: installed-package inventories, PATH and a few cheap presence checks

ABSENT = type("Absent", (), {"__repr__": lambda self: "ABSENT"})()  # an inventory command that does not exist on the machine
# Every inventory is supplied to scan_codex (the harness collects them; tests inject them). Only Get-Package and winget
# may be ABSENT; AppX and the Uninstall keys always exist on Windows, so for them ABSENT is as unknown as None.
INVENTORIES = ("appx-user", "appx-allusers", "uninstall", "get-package", "winget")
OPTIONAL_INVENTORIES = ("get-package", "winget")
INVENTORY_MAX_BYTES = 32 << 20
UNINSTALL_HIVES = ("HKLM", "HKLM-WOW6432Node", "HKCU")
UNINSTALL_VALUES = ("DisplayName", "DisplayIcon", "InstallLocation")
WINGET_RULE = re.compile(r"-{10,}")


# Per JSON inventory: (fields of which every row needs at least one non-blank, fields matched for codex). Only these known
# fields are matched, so a row is an identified package or the inventory is unparseable, never a blank "package".
JSON_INVENTORY_FIELDS = {"appx-user": (("Name", "PackageFamilyName"), ("Name", "PackageFamilyName", "InstallLocation")),
                         "appx-allusers": (("Name", "PackageFamilyName"), ("Name", "PackageFamilyName", "InstallLocation")),
                         "get-package": (("Name",), ("Name", "Source", "FullPath"))}
WINGET_TOKEN = re.compile(r"\w")


def _json_rows(text, label):
    """A ConvertTo-Json array of flat objects whose values are text or null -> [[matched values]]. ValueError when it is not
    one, or when any row lacks a non-blank required identity field (so [{}] or [{"Name": ""}] is never a read inventory)."""
    data = parse_json(text.encode("utf-8"), INVENTORY_MAX_BYTES)
    if not isinstance(data, list) or not all(isinstance(row, dict) and all(v is None or isinstance(v, str) for v in row.values())
                                             for row in data):
        raise ValueError("not an array of flat text objects")
    required, matched = JSON_INVENTORY_FIELDS[label]
    if not all(any((row.get(key) or "").strip() for key in required) for row in data):
        raise ValueError(f"a row has no {' or '.join(required)}")
    return [[row[key] for key in matched if (row.get(key) or "").strip()] for row in data]


def _winget_rows(text):
    """The rows under the dashed rule of `winget list` (after any progress spinner); ValueError without a header and rule,
    or when a data row (any line before the trailing empty lines) has no name or id token. Header + rule alone is a
    legitimately empty table."""
    lines = [line.rsplit("\r", 1)[-1] for line in text.split("\n")]
    while lines and lines[-1] == "":
        lines.pop()
    stripped = [line.strip() for line in lines]
    rule = next((index for index, line in enumerate(stripped) if WINGET_RULE.fullmatch(line)), None)
    if rule is None or rule == 0 or not stripped[rule - 1]:
        raise ValueError("no winget table")
    rows = stripped[rule + 1:]
    if not all(WINGET_TOKEN.search(line) for line in rows):
        raise ValueError("a winget row has no package name or id")
    return [[" ".join(line.split())] for line in rows]


def read_inventory(label, value):
    """(state, rows) for one text inventory. state is read, absent, unread, unparseable (including any row without its
    required identity field) or empty (an AppX inventory with no packages was not really read). A well-formed empty
    Get-Package array or winget table is read with no rows."""
    if value is ABSENT and label in OPTIONAL_INVENTORIES:
        return "absent", []
    if not isinstance(value, str):
        return "unread", []
    try:
        rows = _winget_rows(value) if label == "winget" else _json_rows(value, label)
    except (ValueError, UnicodeError, RecursionError):
        return "unparseable", []
    return ("empty", []) if not rows and label.startswith("appx") else ("read", rows)


def absent_inventories(inventories):
    """The optional inventories whose command does not exist on the machine; the scan artifact records them."""
    return [label for label in OPTIONAL_INVENTORIES if (inventories or {}).get(label) is ABSENT]


def _uninstall_entry(row):
    """(subkey, values): a non-blank subkey name, and None (unreadable) or a map of value names to text."""
    if not isinstance(row, (list, tuple)) or len(row) != 2:
        return False
    name, values = row
    return (isinstance(name, str) and bool(name.strip()) and
            (values is None or isinstance(values, dict) and all(isinstance(k, str) and isinstance(v, str) for k, v in values.items())))


def scan_uninstall(uninstall):
    """Uninstall registry entries naming codex. uninstall maps each hive in UNINSTALL_HIVES to [(subkey, {value: text}
    or None when the subkey is unreadable)], or None when the hive cannot be opened. A missing map or hive is unscanned.
    The subkey name is each entry's identity (DisplayName is optional): a hive that is not such a list, or any entry
    that is not a (non-blank name, values) pair, is unparseable rather than skipped."""
    if not isinstance(uninstall, dict):
        return {"reg:uninstall?unscanned"}
    found = set()
    for hive in UNINSTALL_HIVES:
        rows = uninstall.get(hive, False)
        if rows is False or rows is None:
            found.add(f"reg:{hive}?{'unscanned' if rows is False else 'unreadable'}")
            continue
        if not isinstance(rows, (list, tuple)) or not all(_uninstall_entry(row) for row in rows):
            found.add(f"reg:{hive}?unparseable")
            continue
        for name, values in rows:
            if values is None:
                found.add(f"reg:{hive}/{name[:120]}?unreadable")
            elif CODEX_NAME.search(name) or any(isinstance(values.get(key), str) and CODEX_NAME.search(values[key])
                                                for key in UNINSTALL_VALUES):
                found.add(f"reg:{hive}/{name[:120]}")
    return found


def scan_codex(env, profile, roaming=None, path_values=None, inventories=None, pathsep=os.pathsep):
    """Codex installed anywhere on the machine, by inventory rather than by walking install folders: the current-user and
    all-users AppX packages, the Uninstall keys, Get-Package and winget list, matched case-insensitively as the word
    codex in any recorded field. Also the process/user/system PATH by entry name, CODEX*/OPENAI_* variables, the profile
    .codex, %CODEX_HOME% and the npm global node_modules\\@openai\\codex.

    inventories maps each label in INVENTORIES to its command output (uninstall: the scan_uninstall map); a missing
    or None inventory, ABSENT for a required one, or output that does not parse strictly is a finding. path_values
    defaults to the process PATH; a None value (unreadable registry PATH), a relative entry or one still holding %VAR%
    is a finding.
    """
    inventories = inventories or {}
    found = {f"env:{key.upper()[:190]}" for key in env if key.upper().startswith(("CODEX", "OPENAI_"))}
    for label in INVENTORIES:
        if label == "uninstall":
            found |= scan_uninstall(inventories.get(label))
            continue
        state, rows = read_inventory(label, inventories.get(label))
        found |= {f"pkg:{label}?{state}"} if state not in ("read", "absent") else set()
        found |= {f"pkg:{label}/{next(v for v in row if CODEX_NAME.search(v))[:150]}" for row in rows
                  if any(CODEX_NAME.search(value) for value in row)}
    if path_values is None:
        path_values = [_env(env, "PATH") or ""]
    directories = []
    for scope, value in enumerate(path_values):
        if not isinstance(value, str):
            found.add(f"path:?unreadable-scope-{scope}")
            continue
        directories += [entry for entry in (part.strip().strip('"') for part in value.split(pathsep)) if entry]
    for index, directory in enumerate(directories):
        if "%" in directory or not os.path.isabs(directory):
            found.add(f"path:?{'unexpanded' if '%' in directory else 'relative'}-{index}")
            continue
        names, problem = _entries(directory)
        found |= {f"path:{name[:150]}" for name in names if CODEX_NAME.search(name)}
        found |= {f"path:?{problem}-{index}"} if problem else set()
    found |= _presence("file:profile/.codex", os.path.join(profile, ".codex")) if profile else {"file:profile?unscanned"}
    home = _env(env, "CODEX_HOME")
    found |= _presence("file:codex_home", home) if home else set()
    prefixes = [os.path.join(roaming, "npm")] if roaming else []
    found |= set() if roaming else {"file:npm?unscanned"}
    prefixes += [value for value in [_env(env, "NPM_CONFIG_PREFIX")] if value]
    for prefix in prefixes:
        found |= _presence("file:npm/@openai/codex", os.path.join(prefix, "node_modules", "@openai", "codex"))
    return _finish(found)


def isolation_unmet(environment, scans):
    """No inherited records, no credentials, and a verified scan that says so is attached (row b)."""
    found = []
    if environment["inherited_records"]:
        found.append(unmet("inherited_records", ", ".join(environment["inherited_records"])[:2000]))
    if environment["credentials"]:
        found.append(unmet("credentials_present", ", ".join(environment["credentials"])[:2000]))
    if not scans:
        found.append(unmet("environment_without_evidence", "attach the verified pre-install environment_scan"))
    return found


def codex_unmet(environment):
    """Codex is never an ordinary-use requirement: any trace on PATH, in env or profile fails (row c)."""
    return [unmet("codex_present", ", ".join(environment["codex"])[:2000])] if environment["codex"] else []


# ---------------------------------------------------------------- cases (rows a, a3, e)

def file_sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def supported_tier(kinds):
    """The strongest tier the verified evidence kinds can support."""
    return max((tier for tier, groups in TIER_SUPPORT.items() if all(set(group) & set(kinds) for group in groups)), key=TIERS.index)


def effective_tier(tier, independent, kinds):
    caps = (tier, supported_tier(kinds)) + (() if independent else (SAME_RUN_CAP,))
    return min(caps, key=TIERS.index)


def _instant(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _files(hashes):
    """A file listing keyed as Windows compares names (case-insensitively)."""
    return {name.casefold(): digest for name, digest in hashes.items()}


def subject_folder(name):
    """The installation folder a listed file lies in: 'interface/addons/<folder>' or 'wtf' (casefolded), else None."""
    parts = name.casefold().split("/")
    if len(parts) >= 4 and parts[:2] == ["interface", "addons"]:
        return "/".join(parts[:3])
    return "wtf" if len(parts) >= 2 and parts[0] == "wtf" else None


def written_folders(tx):
    """The installation folders (as subject_folder names them) a transaction_receipt says it wrote."""
    return {f"interface/addons/{name.casefold()}" for name in tx["folders"]}


def subject_folders(receipt, results):
    """{subject: folders} over every verified folder_hashes artifact in the receipt, whichever case attached it, plus
    'written': every folder a verified transaction_receipt wrote."""
    out = {subject: set() for subject in (*SUBJECTS, "written")}
    for case in receipt["cases"]:
        for kind, data in _verified(case["evidence"], results):
            if kind == "folder_hashes" and data is not None:
                out[data["subject"]] |= {subject_folder(name) for name in (*data["before"], *data["after"])}
            elif kind == "transaction_receipt" and data is not None:
                out["written"] |= written_folders(data)
    return out


def folder_problems(kind, data, folders):
    """Where a listing names files outside the folders its subject allows (row a3). A receipt's retained copy lies in
    the AddOns folders it wrote. Managed (installed or recovered) and protected files lie in AddOns folders; unknown
    content is AddOns folders plus WTF settings; protected and unknown folders never coincide with a managed folder or
    a folder any transaction wrote, nor unknown with protected, anywhere in the receipt."""
    if kind == "transaction_receipt":
        where = {subject_folder(name) for name in data["retained"]}
        return [] if where <= written_folders(data) else ["retained files lie outside the Interface/AddOns folders the transaction wrote"]
    if kind != "folder_hashes":
        return []
    subject, where = data["subject"], {subject_folder(name) for name in (*data["before"], *data["after"])}
    addons, managed = where - {None, "wtf"}, folders["installed_addon"] | folders["recovered_addon"] | folders.get("written", set())
    if subject == "unknown_content":
        if None in where or not addons or "wtf" not in where:
            return ["unknown_content needs only an unknown Interface/AddOns/<folder> and WTF settings"]
        clash = addons & (managed | folders["protected_project"])
    else:
        if where != addons:
            return [f"{subject} lists files outside Interface/AddOns/<folder>"]
        clash = addons & managed if subject == "protected_project" else set()
    return [f"{subject} folder {sorted(clash)[0]} is also a managed or protected folder"] if clash else []


def transaction_index(receipt, results):
    """({transaction_id: data}, [clashing ids]) over every verified transaction_receipt in the receipt, whichever case
    attached it. One id recorded by transaction_receipts that differ is a clash (row a5)."""
    index, clashes = {}, set()
    for case in receipt["cases"]:
        for kind, data in _verified(case["evidence"], results):
            if kind == "transaction_receipt" and data is not None and index.setdefault(data["transaction_id"], data) != data:
                clashes.add(data["transaction_id"])
    return index, sorted(clashes)


def transaction_problems(art, transactions):
    """Where a case's records do not describe one transaction (row a5). Every transaction_receipt, folder_hashes and
    launch_log in the case names the same transaction_id. A record without the case's own transaction_receipt (protected
    or unknown content) names one a verified transaction_receipt in this receipt records. folder_hashes names that
    transaction's addon and operation, an installed or recovered listing covers exactly the folders it wrote, and a
    launch_log's updates cannot complete before its transaction did."""
    ids = {kind: art[kind]["transaction_id"] for kind in BOUND if kind in art}
    if len(set(ids.values())) > 1:
        return [", ".join(ids) + " name different transactions"]
    tx = art.get("transaction_receipt") or (transactions.get(next(iter(ids.values()))) if ids else None)
    if ids and tx is None:
        return [f"{', '.join(ids)} names transaction {next(iter(ids.values()))}, which no verified transaction_receipt records"]
    fh, log, found = art.get("folder_hashes"), art.get("launch_log"), []
    if fh and (fh["addon"], fh["operation"]) != (tx["addon"], tx["operation"]):
        found.append(f"folder_hashes is about the {fh['operation']} of {fh['addon'][:60]!r}, its transaction_receipt about "
                     f"the {tx['operation']} of {tx['addon'][:60]!r}")
    if fh and fh["subject"] in ("installed_addon", "recovered_addon"):
        listed, wrote = {subject_folder(name) for name in (*fh["before"], *fh["after"])}, written_folders(tx)
        if listed != wrote:
            found.append(f"folder_hashes lists {', '.join(sorted(map(str, listed)))[:120] or 'no folder'}, its transaction "
                         f"wrote {', '.join(sorted(wrote))[:120]}")
    if log and _instant(log["updates_completed_at"]) < _instant(tx["completed_at"]):
        found.append("launch_log says updates completed before its transaction_receipt did")
    return found


def challenge_seen(art):
    """A route is challenged when any verified artifact about it shows a challenge (row e)."""
    return "challenge_observation" in art or bool(art.get("browser_download_receipt", {}).get("challenged"))


def all_updated(tx):
    """An Update All that did its job: completed, with at least one pending update, every pending addon at its expected
    (latest) version, and exactly the pending addons updated (compared case-insensitively)."""
    pending = tx["pending_updates"]
    return (tx["operation"] == "update_all" and tx["outcome"] == "completed" and bool(pending)
            and all(item["installed_version"] == item["expected_version"] for item in pending)
            and {addon.casefold() for addon in tx["updated_addons"]} == {item["addon"].casefold() for item in pending})


def derived_facts(name, art):
    """(fact, value, kind) observations the verified artifacts make for this case (row a3). A content claim needs
    content: an empty or unchanged listing shows nothing, so it observes false, never vacuously true."""
    tx, fh, log, br = (art.get(kind) for kind in ("transaction_receipt", "folder_hashes", "launch_log", "browser_download_receipt"))
    done = bool(tx) and tx["outcome"] == "completed" and tx["installed_version"] == tx["expected_version"]
    before, after = (_files(fh["before"]), _files(fh["after"])) if fh else ({}, {})
    out = []
    if name in ("install", "update"):
        fact = f"{'installed' if name == 'install' else 'updated'}_version_matches"
        out += [(fact, done, "transaction_receipt")] if tx else []
        out += [(fact, bool(after) and after != before and (name == "install" or bool(before)), "folder_hashes")] if fh else []
    if tx and fh and name == "update":
        out.append(("previous_files_retained", bool(tx["retained"]) and _files(tx["retained"]) == before, "transaction_receipt"))
    if fh and name in ("protected_content_survives", "unknown_content_survives"):
        out.append(("bytes_unchanged", bool(before) and before == after, "folder_hashes"))
    if name == "packaged_interruption_recovery":
        out += [("files_and_ownership_reconciled", done, "transaction_receipt")] if tx else []
        out += [("files_and_ownership_reconciled", bool(after), "folder_hashes")] if fh else []
    if log and name == "cold_update_all_and_play":
        launches = [_instant(value) for value in log["launches"]]
        out += [("cold_start", not (log["battle_net_running_at_start"] or log["game_running_at_start"]), "launch_log"),
                ("launched_once", len(launches) == 1, "launch_log"),
                ("updates_completed_before_launch", bool(tx) and all_updated(tx) and bool(launches)
                 and min(launches) > _instant(log["updates_completed_at"]), "launch_log")]
    if br:
        clean = not br["challenged"] and br["imported"]
        out += [("challenged", br["challenged"], "browser_download_receipt"), ("release_downloaded", br["imported"], "browser_download_receipt"),
                ("supported_route_observed", clean, "browser_download_receipt"), ("helper_used", br["helper_used"], "browser_download_receipt"),
                ("zip_imported", br["imported"], "browser_download_receipt")]
    if "challenge_observation" in art:
        out.append(("challenged", True, "challenge_observation"))
    return [row for row in out if row[0] in CASES[name].facts]


def case_artifacts(name, verified):
    """({kind: data} of the verified JSON artifacts about this case's subject, [(kind, actual, wanted)] about another)."""
    art, wrong = {}, []
    for kind, data in verified:
        want = CASES[name].subjects.get(kind)
        if data is not None and want is not None and data[SUBJECT_FIELD[kind]] != want:
            wrong.append((kind, data[SUBJECT_FIELD[kind]], want))
        elif data is not None:
            art[kind] = data
    return art, wrong


def case_unmet(case, independent, verified, folders=None, transactions=None):
    """A claim (passed, or limited) is backed only by its verified kinds, subjects and corroborated facts; a required
    case additionally counts only as passed at max(its minimum, the gate floor) after the evidence and same-run caps (row a).
    A route's challenged state, and so its evidence requirement, comes from its artifacts as well as its claim (row e).
    transactions is transaction_index() of the receipt; the case's records must describe one transaction (row a5)."""
    name, status, spec = case["id"], case["status"], CASES[case["id"]]
    if spec.required and status != "passed":
        return [unmet("case_not_passed", status, name)]
    if status not in ("passed", "limited"):
        return []
    folders = folders or {subject: set() for subject in SUBJECTS}
    found = [] if case["evidence"] else [unmet("case_without_evidence", "notes never count as evidence", name)]
    kinds = {kind for kind, _ in verified}
    art, wrong = case_artifacts(name, verified)
    challenged = name in ROUTES and (challenge_seen(art) or case["facts"].get("challenged") is True)
    groups = CHALLENGED_KINDS if challenged else spec.kinds
    found += [unmet("case_missing_evidence_kind", "needs a verified " + " or ".join(group), name) for group in groups if not set(group) & kinds]
    found += [unmet("evidence_wrong_subject", f"{kind} is about {actual}, needs {want}", name) for kind, actual, want in wrong]
    found += [unmet("evidence_wrong_subject", detail, name) for kind, data in art.items() for detail in folder_problems(kind, data, folders)]
    found += [unmet("evidence_transaction_mismatch", detail, name) for detail in transaction_problems(art, transactions or {})]
    found += [unmet("fact_contradicts_evidence", f"{fact} is {json.dumps(case['facts'][fact])} but the {kind} shows {json.dumps(value)}", name)
              for fact, value, kind in derived_facts(name, art) if fact in case["facts"] and case["facts"][fact] != value]
    needed = max(TIERS.index(spec.minimum), TIERS.index(GATE_FLOOR))
    tier = effective_tier(case["tier"], independent, kinds)
    if spec.required and TIERS.index(tier) < needed:
        found.append(unmet("case_tier_below_minimum", f"claimed {case['tier']}, evidence supports {supported_tier(kinds)}, "
                           f"counts as {tier}; needs {TIERS[needed]}", name))
    return found


def verify_artifacts(receipt, root):
    """{id(ref): (code, data, detail)} for every reference in the receipt, each file checked once per (path, sha, kind)."""
    refs = list(receipt["environment"]["evidence"]) + [ref for case in receipt["cases"] for ref in case["evidence"]]
    seen, out = {}, {}
    for ref in refs:
        key = (ref["path"], ref["sha256"], ref["kind"])
        if key not in seen:
            seen[key] = check_artifact(root, ref, receipt)
        out[id(ref)] = seen[key]
    return out


def evidence_unmet(receipt, results):
    rows = [(None, ref) for ref in receipt["environment"]["evidence"]] + [(c["id"], ref) for c in receipt["cases"] for ref in c["evidence"]]
    found = []
    for case, ref in rows:
        code, _, detail = results[id(ref)]
        if code:
            found.append(unmet(code, f"{ref['path']} ({ref['kind']})" + (f": {detail}" if detail else ""), case))
    return found


def _verified(refs, results):
    return [(ref["kind"], results[id(ref)][1]) for ref in refs if results[id(ref)][0] is None]


def route_report(receipt, independent, problems, results):
    """Chrome/Edge are optional: limited never blocks. A route is challenged when its claim or any verified artifact
    about it says so, and supported only when unmet-free, passed, at its tier, with a clean verified download receipt."""
    broken = {item.get("case") for item in problems}
    report = {}
    for case in receipt["cases"]:
        if case["id"] in ROUTES:
            verified = _verified(case["evidence"], results)
            kinds, (art, _) = {kind for kind, _ in verified}, case_artifacts(case["id"], verified)
            claimed, download = case["facts"].get("challenged"), art.get("browser_download_receipt")
            challenged = True if challenge_seen(art) or claimed is True else claimed
            supported = (case["status"] == "passed" and case["id"] not in broken and challenged is False and download is not None
                         and download["imported"] and
                         TIERS.index(effective_tier(case["tier"], independent, kinds)) >= TIERS.index(CASES[case["id"]].minimum))
            report[case["id"]] = {"status": case["status"], "challenged": challenged, "supported": bool(supported)}
    return report


# ---------------------------------------------------------------- verdicts

def _verdict(kind, errors, **extra):
    return {"schema": VERDICT_SCHEMA, "kind": kind, "valid": not errors, "errors": errors[:200], **extra}


def verify(raw, evidence_root=None):
    kind, data, errors = parse_receipt(raw)
    checked = kind == "receipt" and evidence_root is not None
    problems = evidence_unmet(data, verify_artifacts(data, evidence_root)) if checked else []
    return _verdict(kind, errors, evidence_checked=checked, evidence=problems)


def gate(raw, evidence_root):
    """The release claim: passed only when no requirement is unmet. Evidence is always checked, by content."""
    kind, data, errors = parse_receipt(raw)
    if kind == "invalid":
        return _verdict(kind, errors, gate="failed", unmet=[unmet("invalid_receipt", f"{len(errors)} schema error(s)")])
    if kind == "legacy":
        _, cases = classify_legacy(data)
        found = [unmet("legacy_engine_receipt", "same-account packaged engine check; different_windows_account is "
                       f"{data['different_windows_account'][:80]!r}"), unmet("same_account", "legacy receipts record no recipient"),
                 unmet("provenance_not_recipient_run", "legacy")]
        found += [item for case in cases if CASES[case["id"]].required for item in case_unmet(case, False, [])]
        return _verdict(kind, [], gate="failed", unmet=found, cases={case["id"]: {
            "status": case["status"], "tier": case["tier"], "supported_tier": "fixture",
            "effective_tier": effective_tier(case["tier"], False, ())} for case in cases})
    found = provenance_unmet(data) + independence_unmet(data)
    independent = not any(item["code"] in ("same_account", "same_path") for item in found)
    found += installation_unmet(data)
    results = verify_artifacts(data, evidence_root)
    scans = [d for _, d in _verified(data["environment"]["evidence"], results)]
    found += isolation_unmet(data["environment"], scans) + codex_unmet(data["environment"])
    problems = evidence_unmet(data, results)
    found += problems
    cases, folders, (transactions, clashes) = {}, subject_folders(data, results), transaction_index(data, results)
    found += [unmet("evidence_transaction_mismatch", f"transaction {txid} is recorded by differing transaction_receipts")
              for txid in clashes]
    for case in data["cases"]:
        verified = _verified(case["evidence"], results)
        case_problems = case_unmet(case, independent, verified, folders, transactions)
        found += case_problems
        problems += case_problems
        kinds = {k for k, _ in verified}
        cases[case["id"]] = {"status": case["status"], "tier": case["tier"], "supported_tier": supported_tier(kinds),
                             "effective_tier": effective_tier(case["tier"], independent, kinds)}
    return _verdict(kind, [], gate="failed" if found else "passed", unmet=found, cases=cases,
                    routes=route_report(data, independent, problems, results), **sharing_report(data))


# ---------------------------------------------------------------- receipt assembly (recipient harness)

def load_identity(path):
    try:
        data = read_json(path)
    except (OSError, ValueError, RecursionError) as error:
        raise ValueError(f"unreadable builder identity ({error})") from None
    errors = _object(data, "$", ("schema",) + BUILDER) or (
        ([] if data["schema"] == IDENTITY_SCHEMA else ["$.schema: unsupported version"]) +
        check_identity({key: data[key] for key in BUILDER}, "$", BUILDER))
    if errors:
        raise ValueError("; ".join(errors))
    return {key: data[key] for key in BUILDER}


def assemble_receipt(recorded_at, run_id, build, builder, recipient, environment, results, installation_path=None,
                     shared_game_install=False):
    """Harness output: provenance harness_partial, which never passes until a person finishes the run. The harness passes
    the installation the operator named and the shared-install flag it confirmed against shared_installations().
    Observed results win; every other case is recorded as not_run at the tier the operator must supply."""
    cases = [{"id": name, "tier": CASES[name].minimum, "status": "not_run", "evidence": [], "facts": {}, **results.get(name, {})}
             for name in CASE_IDS]
    comparison = {"account_differs": builder["account_sha256"] != recipient["account_sha256"],
                  "path_differs": path_independent(builder, recipient)}
    return {"schema": SCHEMA, "provenance": "harness_partial", "run_id": run_id, "recorded_at": recorded_at,
            "installation_path": installation_path, "shared_game_install": shared_game_install, "build": build, "builder": builder, "recipient": recipient,
            "comparison": comparison, "environment": environment, "cases": cases}


def checklist(receipt):
    """Lines telling the operator which cases still need evidence, of what tier and kinds."""
    lines = []
    for case in receipt["cases"]:
        spec = CASES[case["id"]]
        kinds = {ref["kind"] for ref in case["evidence"]}
        if case["status"] != "passed" or TIERS.index(min(case["tier"], supported_tier(kinds), key=TIERS.index)) < TIERS.index(spec.minimum):
            role = "required" if spec.required else "optional route"
            needs = " + ".join("/".join(group) for group in spec.kinds)
            lines.append(f"[ ] {case['id']} ({role}) needs {spec.minimum} with {needs}: {spec.evidence}")
    if receipt["installation_path"] is None:
        lines.append("[ ] installation_path: the installation the recipient chose")
    if receipt["provenance"] != "recipient_run":
        lines.append("[ ] provenance: set recipient_run only after a person finished the run and reviewed every capture")
    return lines


def json_schema():
    """The published receipt JSON Schema, generated from the constants above (docs/acceptance/ keeps a copy)."""
    sha = {"type": "string", "pattern": "^[0-9a-f]{64}$"}
    text = {"type": "string", "minLength": 1, "maxLength": LIMITS["path"], "pattern": "^[^\\u0000-\\u001f]+$"}
    finding = {"type": "array", "maxItems": LIMITS["list"], "items": {"type": "string", "pattern": f"^{FINDING.pattern}$"}}
    refs = {"type": "array", "maxItems": LIMITS["evidence"], "items": {"$ref": "#/$defs/evidence"}}

    def obj(properties):
        return {"type": "object", "required": list(properties), "additionalProperties": False, "properties": properties}

    def fact(value):
        kind = value if isinstance(value, type) else type(value)
        return {"type": "boolean"} if kind is bool else {"type": "integer", "minimum": 0}

    per_case = [{"if": {"properties": {"id": {"const": name}}},
                 "then": {"properties": {"facts": {"type": "object", "additionalProperties": False,
                                                   "properties": {k: fact(v) for k, v in case.facts.items()}}}}}
                for name, case in CASES.items()]
    case = obj({"id": {"enum": list(CASE_IDS)}, "tier": {"enum": list(TIERS)}, "status": {"enum": list(STATUSES)},
                "evidence": {**refs, "items": {"allOf": [{"$ref": "#/$defs/evidence"}, {"properties": {"kind": {"not": {"const": "environment_scan"}}}}]}},
                "facts": {"type": "object"}})
    case["properties"]["notes"] = {"type": "string", "minLength": 1, "maxLength": LIMITS["notes"]}
    case["allOf"] = per_case
    identity = obj({"account_sha256": sha, **{key: text for key in IDENTITY[1:]}})
    builder = obj({**identity["properties"], "game_installation_paths": {"type": "array", "maxItems": GAME_PATHS_MAX, "items": text}})
    environment = obj({**{key: finding for key in FINDINGS}, "evidence": {**refs, "items": {"allOf": [
        {"$ref": "#/$defs/evidence"}, {"properties": {"kind": {"const": "environment_scan"}}}]}}})
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "https://addonwell.invalid/schemas/windows-acceptance-1.json",
        "title": "Kitguide Windows recipient acceptance receipt",
        "description": "Structure only. tools/windows_acceptance.py is authoritative and also enforces the pass facts, challenge "
                       "rules, unique case IDs, evidence paths, typed evidence content and run binding, and the release-claim gate.",
        "$defs": {"identity": identity, "builder": builder, "case": case,
                  "evidence": obj({"path": {"type": "string", "maxLength": 1700, "pattern": f"^{EVIDENCE_PATH.pattern}$"}, "sha256": sha,
                                   "kind": {"enum": list(KINDS)}})},
        **obj({"schema": {"const": SCHEMA}, "provenance": {"enum": list(PROVENANCE)},
               "run_id": {"type": "string", "pattern": f"^{RUN_ID.pattern}$"},
               "recorded_at": {"type": "string", "pattern": f"^{TIMESTAMP.pattern}$"},
               "installation_path": {"anyOf": [{"type": "null"}, text]}, "shared_game_install": {"type": "boolean"},
               "build": obj({"app_version": {"type": "string", "pattern": f"^{VERSION.pattern}$"}, "engine_sha256": sha}),
               "builder": {"$ref": "#/$defs/builder"}, "recipient": {"$ref": "#/$defs/identity"},
               "comparison": obj({"account_differs": {"type": "boolean"}, "path_differs": {"type": "boolean"}}),
               "environment": environment,
               "cases": {"type": "array", "minItems": len(CASE_IDS), "maxItems": len(CASE_IDS), "items": {"$ref": "#/$defs/case"}}}),
    }


def evidence_json_schema():
    """The published JSON Schema for JSON evidence artifacts (captures and recordings are media, checked by structure)."""
    sha = {"type": "string", "pattern": "^[0-9a-f]{64}$"}
    text = {"type": "string", "minLength": 1, "maxLength": LIMITS["path"], "pattern": "^[^\\u0000-\\u001f]+$"}
    stamp = {"type": "string", "pattern": f"^{TIMESTAMP.pattern}$"}
    lines = {"type": "array", "maxItems": LIMITS["lines"], "items": {"type": "string", "minLength": 1, "maxLength": LIMITS["line"]}}

    def obj(properties):
        return {"type": "object", "required": list(properties), "additionalProperties": False, "properties": properties}

    name = {**text, "maxLength": LIMITS["name"]}
    types = {"sha": sha, "txid": {"type": "string", "pattern": f"^{RUN_ID.pattern}$"},
             "path": text, "name": name, "bool": {"type": "boolean"}, "true": {"const": True},
             "names": {"type": "array", "maxItems": LIMITS["list"], "uniqueItems": True, "items": name},
             "folders": {"type": "array", "minItems": 1, "maxItems": LIMITS["list"], "uniqueItems": True,
                         "items": {**name, "pattern": '^[^\\u0000-\\u001f/\\\\<>:"|?*]+$'}},
             "updates": {"type": "array", "maxItems": LIMITS["list"], "items": obj({key: name for key in UPDATE_ENTRY})},
             "timestamp": stamp, "timestamps": {"type": "array", "maxItems": 64, "items": stamp},
             "hashes": {"type": "object", "additionalProperties": sha},
             "findings": {"type": "array", "maxItems": LIMITS["list"], "items": {"type": "string", "pattern": f"^{FINDING.pattern}$"}},
             "roots": obj({label: text for label in ROOT_LABELS}),
             "absent": {"type": "array", "maxItems": len(OPTIONAL_INVENTORIES), "uniqueItems": True,
                        "items": {"enum": list(OPTIONAL_INVENTORIES)}},
             "exchanges": {"type": "array", "minItems": 1, "maxItems": LIMITS["list"],
                           "items": obj({"requests": {**lines, "minItems": 1}, "replies": lines, "exit": {"type": "integer"}})}}
    common = {"schema": {"const": EVIDENCE_SCHEMA}, "run_id": {"type": "string", "pattern": f"^{RUN_ID.pattern}$"}}
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "https://addonwell.invalid/schemas/windows-acceptance-evidence-1.json",
        "title": "Kitguide Windows acceptance JSON evidence artifact",
        "description": "Structure only. tools/windows_acceptance.py is authoritative and also binds each artifact to its receipt "
                       "(run_id, recipient identity, the four derived app folders, environment findings, installation path, "
                       "case subject, installation-relative folder_hashes names, the folders each transaction wrote, the shape of an "
                       "update_all receipt, device and case-colliding names, and facts) and checks engine lines are JSON objects.",
        "oneOf": [obj({**common, "kind": {"const": kind}, **{key: {"enum": list(spec)} if isinstance(spec, tuple) else types[spec]
                                                             for key, spec in fields.items()}}) for kind, fields in ARTIFACTS.items()],
    }


# ---------------------------------------------------------------- CLI

def main(argv=None):
    parser = argparse.ArgumentParser(description="Verify Kitguide Windows acceptance receipts and the release-claim gate.")
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("verify", help="validate a receipt (and its evidence when --evidence-root is given)")
    check.add_argument("receipt")
    check.add_argument("--evidence-root")
    claim = commands.add_parser("gate", help="exit 0 only when the release claim passes")
    claim.add_argument("receipt")
    claim.add_argument("--evidence-root", help="defaults to the receipt's folder")
    ref = commands.add_parser("ref", help="print a typed evidence reference for a file inside an evidence root")
    ref.add_argument("evidence_root")
    ref.add_argument("file")
    ref.add_argument("kind", choices=KINDS)
    args = parser.parse_args(argv)
    if args.command == "ref":
        try:
            relative = Path(os.path.relpath(Path(args.file).resolve(), Path(args.evidence_root).resolve())).as_posix()
            reference = {"path": relative, "sha256": file_sha256(args.file), "kind": args.kind}
        except (OSError, ValueError):
            reference = None
        problem, _, detail = check_artifact(args.evidence_root, reference) if reference else ("evidence_missing", None, "")
        print(json.dumps({"error": problem, **({"detail": detail} if detail else {})} if problem else reference, indent=2))
        return 1 if problem else 0
    try:
        with open(args.receipt, "rb") as stream:
            raw = stream.read(MAX_BYTES + 1)
    except OSError as error:
        print(json.dumps({"schema": VERDICT_SCHEMA, "valid": False, "errors": [f"$: unreadable ({error.strerror})"]}, indent=2))
        return 1
    if args.command == "verify":
        verdict = verify(raw, args.evidence_root)
        ok = verdict["valid"] and not verdict["evidence"]
    else:
        verdict = gate(raw, args.evidence_root or str(Path(args.receipt).resolve().parent))
        ok = verdict["gate"] == "passed"
    print(json.dumps(verdict, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
