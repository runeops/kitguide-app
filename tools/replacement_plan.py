"""Bind replacement operations to prepared releases and the installed lock."""

from collections import defaultdict
from pathlib import Path
from gui.changelogs import release_notes
from package_patches import carry_forward
from manager_binding import bind as bind_manager
from graphlib import TopologicalSorter

from harness_state import REPORTS, ROOT, assert_local_path, read_json, sha256_file
from prepare_updates import BATCH_DIR, HEX, exact_job, reviewed
from replacement_policy import (
    ENGLISH_GEARQUEST, ENGLISH_GEARQUEST_BASELINE, SPOKEN_383_SHA256, SPOKEN_EXISTING_SCOPE,
    gearquest_omission, plan_digest, spoken_omission, verify_omission, bundled_additions, ENGLISH_GEARQUEST_RELEASES,
)


def archived_file(value, sha):
    if not isinstance(value, str) or not isinstance(sha, str) or not HEX.fullmatch(sha):
        raise ValueError("An exact local archive path and SHA-256 are required.")
    path = ROOT / value
    assert_local_path(path)
    if (path.suffix.casefold() != ".zip"
            or not any(path.is_relative_to(ROOT / name) for name in ("staging", "staging-during-play"))
            or not path.is_file() or sha256_file(path) != sha):
        raise ValueError("A retained archive is missing or differs from its reviewed hash.")
    return path.relative_to(ROOT).as_posix()


def local_baseline(record, route, target_build):
    """An explicitly authorized repair can preserve a mixed manual install exactly."""
    snapshot = record.get("repair_baseline")
    if not snapshot:
        return None
    path = ROOT / snapshot["receipt"]
    assert_local_path(path)
    if (route != "manual" or not path.is_relative_to(REPORTS / "addon-repairs")
            or sha256_file(path) != snapshot["receipt_sha256"]):
        raise ValueError("The authorized repair baseline receipt changed.")
    evidence = read_json(path)
    if (evidence.get("kind") != "authorized_local_repair_baseline"
            or evidence.get("key") != record["key"]
            or evidence.get("target_build") != target_build
            or evidence.get("version") != record["version"]
            or evidence.get("folders") != record["folders"]
            or evidence.get("installed_tree_sha256") != record["installed_tree_sha256"]
            or evidence.get("user_authorized_clean_replacement") is not True):
        raise ValueError("The repair baseline does not match the selected installed addon.")
    return evidence


def build_replacement_plan(plan_id, *, english_only=False):
    plan, lock, _, checks = reviewed(plan_id)
    receipt_path = BATCH_DIR / f"{plan_id}.json"
    receipt_sha = sha256_file(receipt_path)
    receipt = read_json(receipt_path)
    if (receipt.get("plan_id") != plan_id or receipt.get("schema_version") != 1 or receipt.get("finished") is not True
            or receipt.get("target_build") != plan["target_build"] or not isinstance(receipt.get("rows"), list)):
        raise ValueError("Finish preparation for this exact reviewed batch first.")
    receipts = {row["key"]: row for row in receipt["rows"]}
    if len(receipts) != len(receipt["rows"]) or receipts.keys() != set(plan["proposed"]):
        raise ValueError("Preparation receipt keys differ from the reviewed batch.")

    installed = {p["key"]: p for p in lock["packages"] if p.get("package_status") == p.get("outcome") == "installed"}
    owners = defaultdict(set)
    for record in installed.values():
        for folder in record.get("folders", []):
            owners[folder.casefold()].add(record["key"])
    manual_baselines = {row["key"]: row for row in read_json(REPORTS / "manual-install-receipts.json")["packages"]}
    managed_baselines = {}
    operations, excluded = {}, []
    for row in plan["rows"]:
        key = row["key"]
        if key not in receipts:
            continue
        result, record = receipts[key], installed[key]
        allow_gearquest = english_only and key == ENGLISH_GEARQUEST["key"] and result["status"] == "audited_with_holds"
        if result["status"] != "audited" and not allow_gearquest:
            excluded.append(key)
            continue
        job = exact_job(row, checks[key], record)
        omitted = (gearquest_omission(result, record, job) if allow_gearquest
                   else result.get("omitted_folders", []) or spoken_omission(result, record, job))
        if result["status"] != "audited" and not omitted:
            excluded.append(key)
            continue
        if (result["identity"] != job or result["file_id"] != job["file_id"] or result["version"] != job["version"]
                or result["provider"] != job["provider"] or (result["holds"] and not omitted)):
            raise ValueError(f"Prepared identity or audit differs for {key}.")
        route = {"instawow:forever-live": "instawow", "Manual publisher archive": "manual"}.get(row["route"])
        if not route or (omitted and route != "manual"):
            raise ValueError(f"Unresolved replacement ownership for {key}.")
        baseline_folders = record["folders"]
        additions = bundled_additions(result, record, job)
        folders = [*baseline_folders, *additions]
        if (sorted(result["archive_folders"]) != sorted([*folders, *omitted])
                or any(owners[folder.casefold()] != {key} for folder in baseline_folders)
                or any(owners[folder.casefold()] for folder in additions)):
            raise ValueError(f"Folder ownership changed for {key}.")
        dependencies = set()
        for folder in result["required_toc_dependencies"]:
            if folder.casefold() in {name.casefold() for name in folders}:
                continue
            if len(owners[folder.casefold()]) != 1:
                raise ValueError(f"Unresolved required addon folder for {key}: {folder}.")
            dependencies.update(owners[folder.casefold()] - {key})

        archive_sha = result["archive_sha256"]
        archive = archived_file(result["archive"], archive_sha)
        if job.get("publisher_sha256") and archive_sha != job["publisher_sha256"]:
            raise ValueError(f"Archive does not match the exact publisher digest for {key}.")
        baseline_sha = record["archive_sha256"]
        baseline = record.get("archive_path")
        recovery = local_baseline(record, route, plan["target_build"])
        if recovery:
            baseline, baseline_sha = recovery["archive"], recovery["archive_sha256"]
        saved = manual_baselines.get(key, {})
        if not baseline and route == "manual":
            if saved.get("archive_sha256") == baseline_sha:
                baseline = saved.get("archive_path")
        if not baseline and route == "instawow":
            if not managed_baselines:
                for path in sorted((ROOT / "staging/archives").glob("*.zip")):
                    managed_baselines[sha256_file(path)] = str(path)
            baseline = managed_baselines.get(baseline_sha)
        baseline_omitted = []
        if key == ENGLISH_GEARQUEST["key"] and omitted:
            previous = next((rule for rule in (ENGLISH_GEARQUEST_BASELINE, *ENGLISH_GEARQUEST_RELEASES)
                             if baseline_sha == rule["archive_sha256"]), None)
            if (previous is None
                    or record.get("omitted_optional_folders") != [previous["folder"]]):
                raise ValueError("The installed English-only GearQuest baseline differs from its exact review.")
            baseline_omitted = [previous["folder"]]
        if key == SPOKEN_EXISTING_SCOPE["key"] and not recovery:
            folder = SPOKEN_EXISTING_SCOPE["folder"]
            older_receipt = (baseline_sha == SPOKEN_383_SHA256 == saved.get("archive_sha256")
                             and saved.get("folders") == baseline_folders and saved.get("omitted_optional_folders") == [folder])
            updated_receipt = (baseline_sha == SPOKEN_EXISTING_SCOPE["archive_sha256"]
                               and record.get("omitted_optional_folders") == [folder])
            if folder not in baseline_folders and (older_receipt or updated_receipt):
                baseline_omitted = [folder]
        operations[key] = {
            "key": key, "route": route, "source_url": record.get("update_source", {}).get("url") or record["source_url"], "file_id": job["file_id"],
            "version": job["version"], "installed_version": record["version"], "folders": folders,
            "archive": archive, "archive_sha256": archive_sha, "omitted_folders": omitted,
            "baseline_archive": archived_file(baseline, baseline_sha), "baseline_sha256": baseline_sha,
            "baseline_omitted_folders": baseline_omitted,
            "baseline_folders": baseline_folders,
            "requires": sorted(dependencies),
            "changelog": release_notes(record, checks[key]),
        }
        if recovery:
            operations[key]["baseline_provenance"] = {
                "kind": "local_recovery_snapshot_not_publisher_archive", **record["repair_baseline"]}
        if record.get("local_patches"):
            operations[key]["baseline_patches"] = record["local_patches"]
            operations[key]["patches"] = carry_forward(ROOT / archive, record["local_patches"])
        if route == "instawow":
            state = read_json(REPORTS / "session-state.json")
            operations[key]["manager_binding"] = bind_manager(
                Path(state["manager_profile_path"]) / "db.sqlite", record, job, checks[key])
        verify_omission(operations[key])

    if english_only and not operations.get(ENGLISH_GEARQUEST["key"], {}).get("omitted_folders"):
        raise ValueError("The reviewed English-only GearQuest artifact is unavailable.")
    if not operations:
        raise ValueError("There are no audited updates in this batch.")
    ordered = TopologicalSorter({key: [dep for dep in op["requires"] if dep in operations]
                                for key, op in operations.items()}).static_order()
    result = {
        "schema_version": 1, "scope": "isolated_replacement", "review_plan_id": plan_id,
        "target_build": plan["target_build"], "prepared_sha256": receipt_sha, "english_only": english_only,
        "operations": [operations[key] for key in ordered], "excluded_preparation_holds": excluded,
    }
    if sha256_file(receipt_path) != receipt_sha or reviewed(plan_id)[0]["id"] != plan_id:
        raise ValueError("Reviewed inputs changed while building the replacement plan.")
    return result | {"replacement_id": plan_digest(result)}
