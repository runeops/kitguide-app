"""Build a bounded, read-only view from the project's authoritative JSON records.

Never inspect a recorded game/archive/profile path. Never import installer helpers.
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import urlsplit
from feature_preferences import project as feature_preferences
from gui.changelogs import release_notes, history as changelog_history
from gui.update_plan import build_update_plan, release_link
from launch_brief import binds_install, update_view
from replacement_policy import ENGLISH_GEARQUEST, gearquest_omission, plan_digest, spoken_omission, verify_omission
from ui_evidence import PROMOTED, claim_issues
from publisher_sources import choices as publisher_choices, effective, source_url

INPUTS = {
    "manifest": "config/addon-plan.json",
    "lock": "reports/addon-lock.json",
    "session": "reports/session-state.json",
    "updates": "reports/update-watch.json",
    "features": "reports/feature-owners.json",
    "tests": "reports/smoke-tests.json",
    "profiles": "config/profiles.json",
    "revision": "reports/harness-revision.json",
}
MAX_INPUT_BYTES = 4 * 1024 * 1024
PACKAGE_KEY = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
SAFE_VERSION = re.compile(r"(?:bundle/)?[vVrR]?\d[A-Za-z0-9._+-]{0,95}")
SAFE_FOLDER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}")
GITHUB_REPO = re.compile(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}")
SHA256 = re.compile(r"[a-f0-9]{64}")


def text(value, default=""):
    return value if isinstance(value, str) else default


def records(value):
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def strings(value):
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def public_link(value):
    """Only explicit HTTPS publisher links from the evidence, never local/file URLs."""
    if not isinstance(value, str) or "\\" in value or any(ord(c) <= 32 for c in value):
        return None
    try:
        parsed = urlsplit(value)
        if (parsed.scheme == "https" and parsed.hostname and not parsed.username
                and not parsed.password and parsed.port in (None, 443)):
            return value
    except ValueError:
        pass
    return None


def read_inputs(root):
    root = Path(root).resolve()
    documents, sources, warnings = {}, [], []
    for _ in range(3):
        documents, sources, warnings, signatures = {}, [], [], {}
        for label, relative in INPUTS.items():
            path = root / relative
            try:
                if not path.resolve().is_relative_to(root):
                    raise ValueError("linked input leaves project")
                before = path.stat()
                if before.st_size > MAX_INPUT_BYTES:
                    raise ValueError("input exceeds the 4 MB preview limit")
                raw = path.read_bytes()
                data = json.loads(raw.decode("utf-8-sig"))
                if not isinstance(data, dict):
                    raise ValueError("expected a JSON object")
                documents[label] = data
                signatures[relative] = (before.st_mtime_ns, before.st_size)
                sources.append({"path": relative, "sha256": hashlib.sha256(raw).hexdigest(),
                                "modified_at": datetime.fromtimestamp(before.st_mtime, timezone.utc).isoformat()})
            except (OSError, ValueError, UnicodeError) as error:
                documents[label] = {}
                # Do not disclose exception paths or arbitrary raw report content.
                warnings.append(f"{relative}: unavailable or invalid ({type(error).__name__}).")
        changed = False
        for relative, signature in signatures.items():
            try:
                after = (root / relative).stat()
                changed |= (after.st_mtime_ns, after.st_size) != signature
            except OSError:
                changed = True
        if not changed:
            return documents, sources, warnings, True
    warnings.append("Records changed while being read. Refresh after the evidence writer finishes.")
    return documents, sources, warnings, False


def lifecycle(package):
    status = text(package.get("package_status"))
    outcome = text(package.get("outcome"))
    # Physical package status has precedence over outcome/projection summaries.
    if status == "installed":
        return "installed"
    if status == "staged_not_installed":
        return "staged"
    if outcome == "deferred":
        return "deferred"
    if outcome == "pending_resolution":
        return "pending_resolution"
    return "unknown"


def check_timing(checked_at, now):
    try:
        stamp = datetime.fromisoformat(checked_at.replace("Z", "+00:00"))
        age = (now - stamp).total_seconds() / 3600
    except (ValueError, TypeError):
        return {"checked_at": "", "age_hours": None, "freshness": "unknown"}
    freshness = "future" if age < 0 else "stale" if age > 24 else "recent"
    return {"checked_at": stamp.isoformat(), "age_hours": round(age, 1), "freshness": freshness}


def publisher_check(row, now):
    row = row or {}
    timing = check_timing(text(row.get("checked_at_utc")), now)
    return timing | {"status": "not_checked" if row.get("missing") else text(row.get("status"), "not_checked"),
                     "reason": text(row.get("reason")), "provider": text(row.get("provider"))}


def package_attention(state, activation, runtime, update, check):
    cues = []
    if state in {"pending_resolution", "unknown"}:
        cues.append("resolve")
    if state == "staged":
        cues.append("stage")
    if state == "installed":
        if activation in {"failed", "blocked"}:
            cues.append("setup")
        if runtime in {"failed", "blocked"}:
            cues.append("runtime")
        if check["status"] in {"unresolved", "not_checked"} or check["freshness"] != "recent":
            cues.append("publisher")
    if update:
        cues.append("update")
    return cues


def local_receipt(path):
    try:
        if path.resolve() != path or path.stat().st_size > MAX_INPUT_BYTES:
            return {}
        saved = json.loads(path.read_bytes())
    except (OSError, RuntimeError, ValueError):
        return {}
    return saved if isinstance(saved, dict) else {}


def preparation(root, plan):
    saved = local_receipt(root / "reports/prepared-updates" / f"{plan['id']}.json")
    if saved.get("schema_version") != 1 or saved.get("plan_id") != plan["id"]:
        return {}, False
    expected = {row["key"]: (row["candidate_file_id"], row["candidate_version"]) for row in plan["rows"]
                if row["decision"] == "proposed"}
    rows = records(saved.get("rows"))
    if len(rows) != len(expected) or any(not isinstance(row.get("key"), str) for row in rows) or (
        {row["key"]: (row.get("file_id"), row.get("version")) for row in rows} != expected
    ):
        return {}, False
    return {row["key"]: row for row in rows}, saved.get("finished") is True and saved.get("target_build") == plan["target_build"]


def apply_operation(row, package, receipt, check):
    identity = receipt.get("identity")
    archive_hash = text(receipt.get("archive_sha256"))
    version, file_id = row["candidate_version"], row["candidate_file_id"]
    exact = {"key": row["key"], "version": version, "file_id": file_id,
             "provider": row["provider"], "file_page": row["release_url"]}
    if (not isinstance(identity, dict) or not SHA256.fullmatch(archive_hash)
            or receipt.get("provider") != row["provider"]
            or any(identity.get(field) != value for field, value in exact.items())):
        return None
    if row["provider"] == "GitHub" and not archive_hash == identity.get("publisher_sha256") == check.get("publisher_sha256"):
        return None
    if row["provider"] == "CurseForge" and identity.get("project_id") != row["project_id"]:
        return None
    folders = package["folders"]
    if not folders or any(not SAFE_FOLDER.fullmatch(name) or any(part in name.casefold() for part in ("wayfarer", "emberkeep"))
                          for name in folders):
        return None
    route = {"instawow:forever-live": "instawow", "Manual publisher archive": "manual"}.get(row["route"])
    if not route:
        return None
    operation = {"key": row["key"], "route": route, "source_url": package["source_url"], "file_id": file_id,
                 "installed_version": row["installed_version"], "version": version, "folders": folders,
                 "archive_sha256": archive_hash, "baseline_sha256": package["archive_sha256"], "omitted_folders": []}
    try:
        if receipt.get("status") == "audited" and receipt.get("holds") == []:
            omitted = spoken_omission(receipt, package, identity)
            if sorted(strings(receipt.get("archive_folders"))) != sorted([*folders, *omitted]):
                return None
        elif row["key"] == ENGLISH_GEARQUEST["key"] and receipt.get("status") == "audited_with_holds":
            omitted = gearquest_omission(receipt, package, identity)
            if not omitted:
                return None
        else:
            return None
        operation["omitted_folders"] = omitted
        verify_omission(operation)
        return operation
    except (KeyError, TypeError, ValueError):
        return None


def rehearsed_operations(root, build, expected):
    if not expected:
        return set()
    directory = root / "reports/replacement-tests"
    try:
        paths = sorted(directory.glob("*.json")) if directory.resolve() == directory else []
    except (OSError, RuntimeError):
        return set()
    matched = set()
    for path in paths:
        if not re.fullmatch(r"[a-f0-9]{32}", path.stem):
            continue
        saved = local_receipt(path)
        plan = saved.get("plan")
        if (saved.get("schema_version") != 1 or saved.get("scope") != "isolated_replacement"
                or saved.get("status") != "passed" or not isinstance(plan, dict)
                or plan.get("schema_version") != 1 or plan.get("scope") != "isolated_replacement"
                or plan.get("target_build") != build or plan.get("replacement_id") != plan_digest(plan)):
            continue
        operations = records(plan.get("operations"))
        scenarios = saved.get("scenarios")
        batch = scenarios.get("batch") if isinstance(scenarios, dict) else None
        if (not isinstance(batch, dict) or batch.get("status") != "passed"
                or batch.get("rolled_back") != len(operations) or batch.get("unmanaged_addon_preserved") is not True):
            continue
        rows = records(batch.get("replaced"))
        results = {text(row.get("key")): row for row in rows}
        if len(operations) != len(rows) or len(results) != len(rows) or (
            results.keys() != {text(op.get("key")) for op in operations}
        ):
            continue
        for operation in operations:
            key = text(operation.get("key"))
            if key not in expected or any(
                operation.get(field) != value for field, value in expected[key].items()
            ):
                continue
            row = results[key]
            if (all(row.get(field) == operation[field] for field in ("version", "route", "omitted_folders"))
                    and SHA256.fullmatch(text(row.get("verified_tree_sha256")))
                    and type(row.get("file_count")) is int and row["file_count"] > 0):
                matched.add(key)
        if matched == expected.keys():
            break
    return matched


def apply_preview(root, plan, packages, receipts, complete, checks, session):
    by_key = {package["key"]: package for package in packages}
    operations = {}
    if complete:
        for row in plan["rows"]:
            key = row["key"]
            if key in receipts:
                operation = apply_operation(row, by_key[key], receipts[key], checks.get(key, {}))
                if operation:
                    operations[key] = operation
    rehearsed = rehearsed_operations(root, plan["target_build"], operations)
    displayed = [{field: op[field] for field in ("key", "route", "installed_version", "version", "folders", "omitted_folders")}
                 | {"rehearsed": key in rehearsed} for key, op in operations.items()]
    storage = session.get("hard_no_z_writes")
    clearance = session.get("storage_gate_clearance")
    cleared_by_user = isinstance(clearance, dict) and clearance.get("status") == "cleared_by_user"
    english = next((item for item in displayed if item["key"] == ENGLISH_GEARQUEST["key"] and item["omitted_folders"]), None)
    return {"preparation_complete": complete,
            "operations": [item for item in displayed if item is not english],
            "english_only": english,
            "storage_gate": ("blocked" if storage is True else "unknown" if storage is not False
                             else "cleared_by_user" if cleared_by_user else "clear")}


def diagnostic_available(row):
    key = row["key"]
    return (len(key) <= 64 and bool(PACKAGE_KEY.fullmatch(key))
            and all(name not in key for name in ("wayfarer", "emberkeep"))
            and row["provider"] in ("GitHub", "CurseForge"))


def diagnostic_summary(snapshot, key):
    """Project only shareable structured facts from one selected package."""
    package = next((item for item in snapshot["packages"] if item["key"] == key), None)
    row = next((item for item in snapshot["update_plan"]["rows"] if item["key"] == key), None)
    if not package or not row or not diagnostic_available(row):
        return None
    lines = ["Forever Steward addon diagnostic", f"Addon {key}", f"Publisher {row['provider']}"]
    repo = row.get("repository")
    if repo and GITHUB_REPO.fullmatch(repo):
        lines.append(f"GitHub repository {repo}")
    if row["provider"] == "CurseForge" and type(row.get("project_id")) is int:
        lines.append(f"CurseForge project ID {row['project_id']}")
    build = snapshot["session"]["build"]
    if re.fullmatch(r"\d{1,5}(?:\.\d{1,8}){2,3}", build):
        lines.append(f"Recorded WoW Forever build {build}")
    versions = [
        ("Installed", row["installed_version"], row["installed_file_id"]),
        ("Candidate", row["candidate_version"], row["candidate_file_id"]),
    ]
    versions.extend((channel.capitalize(), item["version"], item["file_id"])
                    for channel, item in package["release_channels"].items())
    for label, version, file_id in versions:
        if isinstance(version, str) and SAFE_VERSION.fullmatch(version):
            asset = f" (publisher file ID {file_id})" if type(file_id) is int else ""
            lines.append(f"{label} version {version}{asset}")
    decisions = {"proposed": "Proposed for preparation", "held": "Verification required",
                 "matched": "Matched the installed release at the last check", "outside_batch": "Outside the update batch"}
    lines.append(decisions[row["decision"]])
    receipt = snapshot["preparation"].get(key, {})
    if receipt.get("status") in ("audited", "audited_with_holds"):
        lines.append("Archive audited" if receipt["status"] == "audited" else "Archive audited with verification issues")
        installed = {name.casefold(): name for name in package["folders"]}
        archive = {name.casefold(): name for name in receipt["folders"]}
        for label, group, other in (("Folders added", archive, installed), ("Folders removed", installed, archive)):
            names = [group[name] for name in sorted(group.keys() - other.keys()) if SAFE_FOLDER.fullmatch(group[name])
                     and not any(part in name.casefold() for part in ("wayfarer", "emberkeep"))][:12]
            if names:
                lines.append(f"{label} {', '.join(names)}")
    return "\n".join(lines + ["Check the publisher's exact release and identify evidence that would resolve any verification issue."])


def channel_comparison(record, check):
    channels = check.get("channels")
    if not isinstance(channels, dict):
        return {}
    result = {}
    for key in ("stable", "beta"):
        row = channels.get(key)
        if not isinstance(row, dict):
            continue
        link = release_link(record, {"provider": check.get("provider"), "available_file_id": row.get("file_id"),
                                     "publisher_file_url": row.get("url"), "release_tag": row.get("release_tag")})
        if link and text(row.get("version")):
            result[key] = {"version": text(row.get("version")), "file_id": row["file_id"], "url": link,
                           "notes": text(row.get("notes"))[:1600], "published_at": text(row.get("published_at")),
                           "compatibility": text(row.get("compatibility"))}
    return result


def build_snapshot(root, now=None):
    root = Path(root).resolve()
    now = now or datetime.now(timezone.utc)
    docs, sources, warnings, coherent = read_inputs(root)
    promotion_issues = claim_issues(root, docs)
    invalid = {(item["kind"], item["subject"]) for item in promotion_issues}
    for item in promotion_issues:
        warnings.append(f"{item['kind']}:{item['subject']}: recorded pass is unverified ({item['reason']}).")
    manifest, lock = docs["manifest"], docs["lock"]
    selected = {text(x.get("key")): x for x in records(manifest.get("addons")) if x.get("key")}
    locked = {}
    for item in records(lock.get("packages")):
        key = text(item.get("key"))
        if key in locked:
            warnings.append(f"Duplicate package record: {key}. Last record displayed; inspect the source.")
        if key:
            locked[key] = item
    updates, catalogue = update_view(docs["updates"], lock)
    checks = catalogue["checks"] if catalogue else {}
    for row in records(docs["updates"].get("items")):
        key = text(row.get("key"))
        current = publisher_check(checks.get(key), now)
        reconciled = current["status"] in ("checked", "newer_candidate") and current["freshness"] == "recent"
        if key in locked and not reconciled and not binds_install(row, locked[key]):
            warnings.append(f"{key}: update receipt and installed package identity disagree. Recheck before acting.")
    feature_rows = []
    for item in records(docs["features"].get("features")):
        feature_rows.append({key: text(item.get(key)) for key in
                             ("feature", "owner", "target_owner", "scope", "status", "reason")}
                            | {"settings": strings(item.get("actual_settings")),
                               "evidence": strings(item.get("runtime_evidence"))})
        if ("feature_owner", item.get("feature")) in invalid:
            feature_rows[-1]["status"] = "unverified_claim"
    feature_rows, feature_revision = feature_preferences(root, feature_rows)
    test_rows = []
    for item in records(docs["tests"].get("cases")):
        test_rows.append({key: text(item.get(key)) for key in
                          ("id", "action", "pass_condition", "status", "unreachable_reason")}
                         | {"addons": strings(item.get("addons")), "evidence": strings(item.get("evidence"))})
        if ("smoke_test", item.get("id")) in invalid:
            test_rows[-1]["status"] = "unverified_claim"
    packages = []
    collection_keys = selected.keys() | locked.keys()
    if docs["updates"].get("canonical_store"):
        # Old pack targets remain in evidence; the connected collection is native.
        collection_keys = {key for key, row in locked.items() if row.get("native_package_id")}
    for key in sorted(collection_keys):
        definition, record = selected.get(key, {}), locked.get(key, {})
        if record.get("user_removed") is True:
            continue
        update = updates.get(key, {})
        state = lifecycle(record)
        version = text(record.get("version"), "Unresolved")
        activation = "unverified_claim" if ("package_config", key) in invalid else text(record.get("activation_status"), "not_recorded")
        runtime = "unverified_claim" if ("package_runtime", key) in invalid else text(record.get("runtime_status"), "not_recorded")
        check = publisher_check(checks.get(key), now)
        displayed_update = None
        if update:
            displayed_update = {field: text(update.get(field)) for field in
                                ("available_version", "installed_version", "status", "next_action",
                                 "archive_audit_limit", "archive_sha256", "publisher_flavor",
                                 "publisher_game_version", "publisher_release_type")}
            displayed_update["stage_receipt_recorded"] = bool(update.get("archive_receipt"))
            displayed_update["file_id"] = update.get("available_file_id")
            displayed_update["url"] = public_link(update.get("publisher_file_url"))
            displayed_update["version_conflict"] = bool(state == "installed" and update.get("installed_version")
                                                       and version != update["installed_version"])
            if displayed_update["version_conflict"]:
                warnings.append(f"{key}: update receipt and installed-version record disagree. Recheck before acting.")
        packages.append({
            "key": key, "name": text(definition.get("name"), record.get("name") or key.replace("-", " ").title()),
            "group": text(definition.get("group"), "dependencies"),
            "selection": text(definition.get("selection"), "dependency"),
            "description": text(definition.get("capability"), "Required technical component"),
            "publisher": text(definition.get("publisher_identity"), "See official source"),
            "state": state, "package_status": text(record.get("package_status"), "not_recorded"),
            "version": version, "installed_version": version if state == "installed" else None,
            "staged_version": version if state == "staged" else None,
            "activation": activation, "runtime": runtime,
            "reason": text(record.get("reason"), "No package evidence has been recorded."),
            "source_url": public_link(source_url(record)) or public_link(definition.get("source_url")),
            "publisher_sources": publisher_choices(record, definition),
            "installed_source_url": public_link(record.get("source_url")),
            "project_url": public_link(definition.get("source_url")),
            "project_id": effective(record).get("project_id") or definition.get("curseforge_project_id"),
            "file_id": record.get("file_id"), "manager": text(record.get("managed_by"), "Not recorded"),
            "folders": strings(record.get("folders")), "bundled_folders": strings(record.get("bundled_folders")),
            "bundled_by": text(record.get("bundled_by")),
            "dependencies": strings(definition.get("depends_on")),
            "rules": strings(definition.get("feature_rules")), "evidence": strings(record.get("evidence")),
            "archive_sha256": text(record.get("archive_sha256")),
            "installed_sha256": text(record.get("installed_tree_sha256")),
            "features": [x["feature"] for x in feature_rows if not x["hidden"] and
                         (key == x["preferred_owner"] or any(s["addon"] == key for s in x["supports"]))],
            "tests": [x["id"] for x in test_rows if key in x["addons"]], "update": displayed_update,
            "publisher_check": check,
            "changelog": release_notes(record, checks.get(key, {})),
            "release_channels": channel_comparison(record, checks.get(key, {})),
            "attention": package_attention(state, activation, runtime, displayed_update, check),
        })
    counts = {key: 0 for key in ("installed", "staged", "deferred", "pending_resolution", "unknown")}
    counts.update(Counter(p["state"] for p in packages))
    source_map = {x["path"]: x["sha256"] for x in sources}
    revision_inputs = docs["revision"].get("inputs", {})
    if not isinstance(revision_inputs, dict):
        revision_inputs = {}
    stale = [path for path, digest in source_map.items()
             if path != INPUTS["revision"] and revision_inputs.get(path) != digest]
    manifest_digest = source_map.get(INPUTS["manifest"])
    manifest_match = bool(manifest_digest and manifest_digest == docs["session"].get("manifest_sha256"))
    if not manifest_match:
        warnings.append("Session manifest fingerprint does not match the current plan. Reconciliation is required.")
    update_timing = check_timing(text((catalogue or docs["updates"]).get("checked_at_utc")), now)
    coverage = None
    if catalogue:
        unchecked = sum(bool(row.get("missing")) for row in checks.values())
        coverage = {key: catalogue[key] for key in ("total", "current", "newer")}
        coverage.update(unresolved=catalogue["unresolved"] - unchecked, not_checked=unchecked)
    if update_timing["freshness"] == "future":
        warnings.append("Update-check timestamp is in the future. Verify the local clock and receipt.")
    session = docs["session"]
    plan_inputs = {INPUTS[key]: source_map.get(INPUTS[key]) for key in ("manifest", "lock", "updates", "session")}
    update_plan = build_update_plan(packages, records(lock.get("packages")), checks, docs["updates"],
                                    session, plan_inputs, manifest_match, coherent)
    for row in update_plan["rows"]:
        row["diagnostic_available"] = diagnostic_available(row)
    preparation_rows, preparation_complete = preparation(root, update_plan)
    target = session.get("target") if isinstance(session.get("target"), dict) else {}
    profile_rows = []
    for item in records(docs["profiles"].get("profiles")):
        settings = item.get("settings") if isinstance(item.get("settings"), dict) else {}
        profile_rows.append({"key": text(item.get("key")), "name": text(item.get("name")),
                             "description": text(item.get("description")), "default": item.get("default") is True,
                             "settings": {str(k): v for k, v in settings.items() if isinstance(v, (str, bool, int))}})
    return {
        "generated_at": now.isoformat(), "counts": counts, "packages": packages,
        "attention_counts": dict(Counter(cue for package in packages for cue in package["attention"])),
        "feature_preferences_revision": feature_revision,
        "features": feature_rows, "tests": test_rows, "profiles": profile_rows,
        "update_plan": update_plan,
        "changelog_history": changelog_history(root),
        "preparation": {key: {"status": text(row.get("status")), "holds": strings(row.get("holds")),
                              "notes": strings(row.get("notes")),
                               "sha256": text(row.get("archive_sha256")), "folders": strings(row.get("archive_folders"))}
                        for key, row in preparation_rows.items()},
        "apply_preview": apply_preview(root, update_plan, packages, preparation_rows, preparation_complete, checks, session),
        "test_counts": {"total": len(test_rows), "passed": sum(t["status"] == "passed" for t in test_rows),
                        "with_evidence": sum(bool(t["evidence"]) for t in test_rows)},
        "feature_counts": {"total": len(feature_rows), "verified": sum(f["status"] == "verified" for f in feature_rows)},
        "updates": update_timing | {"stale": update_timing["freshness"] != "recent",
                    "coverage": coverage,
                    "recorded": len(updates), "policy": text(docs["updates"].get("policy"))},
        "session": {"phase": text(session.get("phase")), "build": text(target.get("build"), "Unverified"),
                    "product": text(target.get("product"), "Forever"),
                    "next_action": text(session.get("next_live_step")),
                    "blockers": strings(session.get("blockers")),
                    "live_writes_paused": session.get("live_writes_paused"),
                    "protected_verification": text(session.get("protected_verification"), "Not recorded")},
        "native_controls": [{field: item.get(field) for field in
                             ("addon", "route", "control", "observed_default", "target", "status")}
                            for item in records(docs["features"].get("native_controls_pending"))],
        "sources": sources, "warnings": warnings,
        "freshness": {"manifest_matches": manifest_match, "revision_stale_inputs": stale,
                      "revision_at": text(docs["revision"].get("synced_at_utc")),
                      "scope": "Compared displayed JSON inputs only; SQLite and live game files are not checked."},
    }
