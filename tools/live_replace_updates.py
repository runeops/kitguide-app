"""Review and execute an explicitly selected, rehearsed Forever replacement."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
from uuid import uuid4

from harness_state import REPORTS, ROOT, assert_local_path, canonical_json, file_lock, read_json, sha256_file, write_json_atomic
from live_preflight import check as live_preflight
from prepare_updates import BATCH_DIR
from replacement_plan import ENGLISH_GEARQUEST, archived_file, build_replacement_plan, plan_digest, verify_omission
from replacement_transaction import _tree
from addon_files import canonical_path, same_path
from steward import StewardError, digest, walk_files


STATE = REPORTS / "session-state.json"
LOCK = REPORTS / "addon-lock.json"
LIVE_LOCK = REPORTS / "live-writer.lock"
RUNS = ROOT / "backups/live-replacement"
RUN_ID = re.compile(r"run-[a-f0-9]{32}")
JOURNAL = "live-transaction.json"
ACTIVE = REPORTS / "live-replacements/active.json"


class RehearsalRequired(ValueError):
    pass


def same_target(recorded, current):
    """KG-01c: a journal path (resolved when written) and a session-state path (as recorded) name the same
    location in any spelling. None matches only None; missing, linked or traversing paths never match."""
    if recorded is None or current is None:
        return recorded is None and current is None
    try:
        return same_path(recorded, current)
    except StewardError:
        return False


def now():
    return datetime.now(timezone.utc).isoformat()


def rehearsed_trees(plan, operations):
    keys = {op["key"] for op in operations}
    for path in sorted((REPORTS / "replacement-tests").glob("*.json"), reverse=True):
        record = read_json(path)
        prior = record.get("plan", {})
        scenarios = record.get("scenarios", {})
        batch = scenarios.get("batch", {})
        prior_operations = prior.get("operations", [])
        required_cases = ([("manual_interruption", "after_first_placement")]
                          if any(op.get("route") == "manual" for op in prior_operations) else [])
        prior_keys = {op.get("key") for op in prior.get("operations", []) if isinstance(op, dict)}
        if "dbm-core" in prior_keys:
            required_cases.append(("instawow_before_commit", "before_sqlite_commit"))
        if "ellesmereui" in prior_keys:
            required_cases.append(("instawow_after_commit", "after_sqlite_commit"))
        if ("dbm-core" not in prior_keys and "ellesmereui" not in prior_keys
                and any(op.get("route") == "instawow" for op in prior_operations)):
            required_cases.append(("instawow_before_commit", "before_sqlite_commit"))
        if (record.get("scope") != "isolated_replacement" or record.get("status") != "passed"
                or prior.get("target_build") != plan["target_build"] or prior.get("replacement_id") != plan_digest(prior)
                or batch.get("rolled_back") != len(prior.get("operations", []))
                or any(scenarios.get(case, {}).get("interruption", {}).get("phase") != phase
                       for case, phase in required_cases)):
            continue
        if operations != [op for op in prior["operations"] if op["key"] in keys]:
            continue
        replaced = {row["key"]: row for row in batch.get("replaced", [])}
        if all(replaced.get(op["key"], {}).get("version") == op["version"] for op in operations):
            return path.relative_to(ROOT).as_posix(), {key: replaced[key]["verified_tree_sha256"] for key in keys}
    raise RehearsalRequired("This selection needs a passing exact replacement and interruption rehearsal.")


def continuation_plan(plan_id, *, english_only):
    """Carry forward unchanged, rehearsed rows from the committed pilot's review."""
    import ui_evidence

    state = read_json(STATE)
    pilot = state["latest_prepared_update_pilot"]
    proof = next(row for row in read_json(REPORTS / "smoke-tests.json")["cases"]
                 if row["id"] == "prepared-update-pilot")
    if ui_evidence.evaluate(ROOT, "smoke_test:prepared-update-pilot", proof["runtime_event_ids"],
                            proof["mode"])["status"] != "satisfied":
        raise ValueError("The live pilot panel check needs current, bound evidence.")
    receipt = read_json(ROOT / pilot["receipt"])
    if (receipt["review_plan_id"] != plan_id or receipt["target_build"] != state["target"]["build"]
            or receipt["status"] != "installed_files_verified_runtime_pending"):
        raise ValueError("Continue only the committed pilot's exact reviewed batch.")
    run = RUNS / receipt["run_id"]
    intent = read_json(run / "apply-intent.json")
    journal = read_json(run / JOURNAL)
    prior_lock = run / "addon-lock.before.json"
    if journal["state"] != "committed" or not same_target(journal["addons"], state["target"]["addons_path"]) or (
            sha256_file(prior_lock) != intent["installed_lock_sha256"]):
        raise ValueError("The original pilot's live target or installed baseline changed.")
    prior = {row["key"]: row for row in read_json(prior_lock)["packages"]}
    current_rows = read_json(LOCK)["packages"]
    current = {row["key"]: row for row in current_rows}
    if len(current) != len(current_rows) or current.keys() != prior.keys():
        raise ValueError("Installed package identities changed since the pilot review.")
    rehearsal = read_json(ROOT / receipt["rehearsal_receipt"])["plan"]
    prepared_path = BATCH_DIR / f"{plan_id}.json"
    prepared_sha = sha256_file(prepared_path)
    prepared = read_json(prepared_path)
    optional = ENGLISH_GEARQUEST["key"]
    plan = {"schema_version": 1, "scope": "isolated_replacement", "review_plan_id": plan_id,
            "target_build": receipt["target_build"], "prepared_sha256": prepared_sha, "english_only": False,
            "operations": [op for op in rehearsal["operations"] if op["key"] != optional],
            "excluded_preparation_holds": [optional]}
    if not prepared.get("finished") or plan_digest(plan) != intent["replacement_id"]:
        raise ValueError("Historical prepared receipt or rehearsal differs from the committed pilot.")
    rows = {row["key"]: row for row in prepared["rows"]}
    reviewed = {op["key"]: op for op in rehearsal["operations"]}
    remaining = []
    for op in rehearsal["operations"]:
        key = op["key"]
        if current[key] != prior[key] or (key == optional and not english_only):
            continue
        row = rows[key]
        if any(op[field] != row[field] for field in ("version", "file_id", "archive", "archive_sha256")):
            raise ValueError(f"Retained preparation differs for {key}.")
        verify_omission(op)
        remaining.append(op)
    for key, current_row in current.items():
        if current_row == prior[key]:
            continue
        op = reviewed.get(key)
        if (op is None or not current_row.get("latest_replacement_receipt")
                or any(current_row.get(field) != op[field] for field in ("version", "file_id", "archive_sha256", "folders"))):
            raise ValueError(f"Installed lock drift needs a fresh review for {key}.")
        applied = read_json(ROOT / current_row["latest_replacement_receipt"])
        if (applied["review_plan_id"] != plan_id or applied["status"] != "installed_files_verified_runtime_pending"
                or applied["packages"][key]["installed_tree_sha256"] != current_row["installed_tree_sha256"]):
            raise ValueError(f"The current replacement receipt is incomplete for {key}.")
    if sha256_file(prepared_path) != prepared_sha:
        raise ValueError("Historical preparation changed during continuation review.")
    plan.update(operations=remaining, english_only=english_only,
                excluded_preparation_holds=[] if english_only else [optional])
    return plan | {"replacement_id": plan_digest(plan)}


def batch_allowed(routes, *, file_only_batch=False, continue_pilot=False, update_batch=False):
    if update_batch:
        return bool(routes) and all(route in {"manual", "instawow"} for route in routes)
    if file_only_batch:
        return 0 < len(routes) <= 9 and all(route == "manual" for route in routes)
    return (0 < len(routes) <= 3 and routes.count("instawow") <= 1 if continue_pilot
            else len(routes) == len(set(routes)) and bool(routes))


def preview(plan_id, keys, *, english_only=False, continue_pilot=False, file_only_batch=False,
            rehearse_missing=False, interpreter=None, update_batch=False, progress=None):
    if update_batch and (continue_pilot or file_only_batch or not keys):
        raise ValueError("An update batch requires an exact named selection and cannot continue a pilot.")
    if file_only_batch and (continue_pilot or not keys):
        raise ValueError("The file-only batch requires named addons and cannot continue a prior pilot.")
    fingerprints = {"session_sha256": sha256_file(STATE), "installed_lock_sha256": sha256_file(LOCK)}
    plan = (continuation_plan(plan_id, english_only=english_only) if continue_pilot
            else build_replacement_plan(plan_id, english_only=english_only))
    operations = [op for op in plan["operations"] if not keys or op["key"] in keys]
    selected = {op["key"] for op in operations}
    if keys and (set(keys) != selected or len(keys) != len(selected)):
        missing = sorted(set(keys) - selected)
        raise ValueError(("Some selected addons could not be prepared: " + ", ".join(missing))
                         if missing else "The selected addon list contains duplicates.")
    if any(set(op["requires"]) & ({row["key"] for row in plan["operations"]} - selected) for op in operations):
        raise ValueError("Select the reviewed dependency before or with its dependent addon.")
    routes = [op["route"] for op in operations]
    size_allowed = batch_allowed(routes, file_only_batch=file_only_batch, continue_pilot=continue_pilot,
                                 update_batch=update_batch)
    try:
        rehearsal, expected_trees = rehearsed_trees(plan, operations)
    except RehearsalRequired:
        if not rehearse_missing or not size_allowed:
            raise
        from replace_updates import test_plan

        isolated = plan | {"operations": operations}
        isolated["replacement_id"] = plan_digest(isolated)
        if progress:
            test_plan(isolated, interpreter, progress=progress)
        else:
            test_plan(isolated, interpreter)
        rehearsal, expected_trees = rehearsed_trees(plan, operations)
    if continue_pilot:
        for operation in operations:
            archived_file(operation["archive"], operation["archive_sha256"])
            archived_file(operation["baseline_archive"], operation["baseline_sha256"])
    state = read_json(STATE)
    if fingerprints != {"session_sha256": sha256_file(STATE), "installed_lock_sha256": sha256_file(LOCK)}:
        raise ValueError("Local evidence changed while reviewing the exact selection.")
    result = {
        "review_plan_id": plan_id, "replacement_id": plan["replacement_id"], "target_build": plan["target_build"],
        "english_only": english_only, "operations": operations, "manager_profile": state["manager_profile"] if "instawow" in routes else None,
        "storage_blocked": state.get("hard_no_z_writes") is not False, "live_writes_paused": state.get("live_writes_paused") is True,
        "pilot_size_allowed": size_allowed,
        "continuing_verified_pilot": continue_pilot,
        "file_only_batch": file_only_batch,
        "update_batch": update_batch,
        "rehearsal_receipt": rehearsal, "verified_trees": expected_trees, **fingerprints,
    }
    result["apply_id"] = hashlib.sha256(canonical_json(result)).hexdigest()
    return plan, result


def scoped_preflight(state):
    if state.get("hard_no_z_writes") is not False or state.get("live_writes_paused") is not True:
        raise RuntimeError("The pilot requires a cleared storage gate and the standing live-write pause.")
    # An explicit exact apply command authorizes this preflight and pilot only.
    return live_preflight(state | {"live_writes_paused": False})


def verify_protected(state):
    folder = state["target"]["protected_folder"]
    # KG-01c: the receipt is canonicalized (links refused on the recorded spelling first) before read_json's
    # assert_local_path, which then still checks containment in the resolved workspace and walks for links.
    baseline = read_json(canonical_path(state["backup_receipt"]))
    expected = {path.split("/", 1)[1]: value for path, value in baseline["files"]["AddOns"].items()
                if path.startswith(folder + "/")}
    protected = Path(state["target"]["addons_path"]) / folder
    actual = {path.relative_to(protected).as_posix(): {"size": path.stat().st_size, "sha256": digest(path)}
              for path in walk_files(protected)}
    if not expected or actual != expected:
        raise RuntimeError("Protected Emberkeep files differ from the verified baseline.")
    return len(actual)


def apply_record(lock, plan, selection, candidate, receipt, run):
    path = BATCH_DIR / f"{plan['review_plan_id']}.json"
    assert_local_path(path)
    prepared_bytes = path.read_bytes()
    if hashlib.sha256(prepared_bytes).hexdigest() != plan["prepared_sha256"]:
        raise RuntimeError("The prepared receipt changed after review.")
    prepared = {row["key"]: row for row in json.loads(prepared_bytes)["rows"]}
    updates = {op["key"]: op for op in selection["operations"]}
    for row in lock["packages"]:
        key = row["key"]
        if key not in updates:
            continue
        operation, archive, result = updates[key], prepared[key], candidate.packages[key]
        row.update(version=operation["version"], file_id=operation["file_id"], folders=operation["folders"],
                   archive_sha256=operation["archive_sha256"], archive_path=operation["archive"],
                   archive_bytes=archive["archive_bytes"], archive_roots=archive["archive_folders"],
                   installed_tree_sha256=result["installed_tree_sha256"],
                   installed_tree_hash_method="SHA-256 of canonical JSON mapping addon roots to relative file sizes and hashes",
                   omitted_optional_folders=operation["omitted_folders"],
                   activation_status="pending_native_configuration", runtime_status="pending",
                   configuration_gate="source_review_pending_native_and_runtime_evidence",
                   latest_replacement_receipt=receipt.relative_to(ROOT).as_posix(),
                   rollback_run=run.name)
        for obsolete in ("top_level_toc_interfaces", "top_level_toc_dependencies", "top_level_toc_versions",
                         "asset_receipt_path", "archive_audit_at_utc", "publisher_sha256", "publisher_file_url",
                         "source_checked_at_utc", "observed_publisher_version", "last_checked_evidence"):
            row.pop(obsolete, None)
        if operation.get("patches"):
            row["local_patches"] = [patch | {"receipt": receipt.relative_to(ROOT).as_posix()} for patch in operation["patches"]]
        row.pop("repair_baseline", None)
        if operation.get("changelog"):
            row["installed_changelog"] = operation["changelog"]
        row["source_check_status"] = "exact_prepared_publisher_archive_verified"
        row["publisher_file_url"] = archive["identity"]["file_page"]
        if row.get("update_source"):
            row["source_url"] = row["update_source"]["url"]
            if row["update_source"].get("provider") == "CurseForge":
                row["project_id"] = row["update_source"]["project_id"]
        # AW-13: a record that persists a provider identity moves to another publisher only with the
        # identity `exact_job` verified for it there; never keep the old one at the new address. A recorded
        # alias is not that evidence (the earlier address may have been reused): only the identity's exact
        # current address keeps it.
        from portable_steward.publishers import same_address, valid_identity
        if archive["identity"].get("provider_identity"):
            row["provider_identity"] = archive["identity"]["provider_identity"]
        elif row.get("provider_identity") is not None and not (
                valid_identity(row["provider_identity"])
                and same_address(row["provider_identity"]["url"], row.get("source_url"))):
            raise RuntimeError(f"{key} records its publisher project ID; its new publisher's ID was not verified.")
        if operation["route"] == "manual" and archive["provider"] == "GitHub":
            row["source_url"] = archive["identity"]["asset_url"]
        if archive["identity"].get("publisher_sha256"):
            row["publisher_sha256"] = archive["identity"]["publisher_sha256"]
        row["evidence"] = [*row.get("evidence", []), f"Scoped replacement installed and verified {row['version']}. See {row['latest_replacement_receipt']}."]
    return lock


def check_pending():
    assert_local_path(ACTIVE)
    if (REPORTS / "addon-library/active.json").exists():
        raise RuntimeError("Recover the interrupted library action before updating.")
    if ACTIVE.exists():
        raise RuntimeError(f"Recover the interrupted live transaction {read_json(ACTIVE)['run_id']} first.")


def verify_authority(selection):
    if (sha256_file(STATE) != selection["session_sha256"] or sha256_file(LOCK) != selection["installed_lock_sha256"]):
        raise RuntimeError("The session or installed lock changed after this selection was reviewed.")


def restore_lock(run, intent):
    before = run / "addon-lock.before.json"
    before_hash = sha256_file(before)
    if before_hash != intent["installed_lock_sha256"]:
        raise RuntimeError("The saved installed lock changed.")
    current = sha256_file(LOCK)
    if current != before_hash:
        if current != intent.get("next_lock_sha256"):
            raise RuntimeError("The installed lock changed outside this transaction.")
        pending = REPORTS / f".{run.name}-addon-lock-restore.tmp"
        assert_local_path(pending)
        if pending.exists():
            if sha256_file(pending) != before_hash:
                raise RuntimeError("The staged installed-lock recovery copy is invalid.")
        else:
            with pending.open("xb") as stream:
                stream.write(before.read_bytes())
                stream.flush()
                os.fsync(stream.fileno())
        os.replace(pending, LOCK)


def recover_run(run, *, allow_committed=False):
    from live_replacement_transaction import commit, recover

    state_digest = sha256_file(STATE)
    state = read_json(STATE)
    if sha256_file(STATE) != state_digest:
        raise RuntimeError("The session changed while reading the recovery target.")
    scoped_preflight(state)
    intent = read_json(run / "apply-intent.json")
    journal = read_json(run / JOURNAL)
    profile = Path(state["manager_profile_path"]) if intent["manager_profile"] else None
    if intent["target_build"] != state["target"]["build"] or (profile and intent["manager_profile"] != state["manager_profile"]):
        raise RuntimeError("The recovery target differs from the recorded client or profile.")
    if sha256_file(LOCK) not in {intent["installed_lock_sha256"], intent.get("next_lock_sha256")}:
        raise RuntimeError("The installed lock changed outside this transaction.")
    protected_count = verify_protected(state)

    def before_restore(point):
        if point == "before_recovery_mutation":
            scoped_preflight(read_json(STATE))
            if sha256_file(STATE) != state_digest or sha256_file(LOCK) not in {
                    intent["installed_lock_sha256"], intent.get("next_lock_sha256")}:
                raise RuntimeError("Session or installed lock changed during recovery staging.")

    path = REPORTS / "live-replacements" / f"{run.name}.json"
    if ACTIVE.exists() and read_json(ACTIVE)["run_id"] != run.name:
        raise RuntimeError("A different live replacement needs recovery first.")
    if journal["state"] == "committed" and not allow_committed:
        if not ACTIVE.exists() or sha256_file(LOCK) != intent.get("next_lock_sha256"):
            raise RuntimeError("A committed pilot requires the explicit rollback command.")
        if (not same_target(journal["addons"], state["target"]["addons_path"])
                or not same_target(journal["profile"], str(profile) if profile else None)):
            raise RuntimeError("The committed transaction does not match the current client.")
        commit(run)
        result = {"state": "installed_files_verified_runtime_pending"}
    else:
        write_json_atomic(ACTIVE, {"run_id": run.name})
        result = recover(run, Path(state["target"]["addons_path"]), profile,
                         allow_committed=allow_committed, checkpoint=before_restore)
        restore_lock(run, intent)
    if verify_protected(state) != protected_count:
        raise RuntimeError("Protected Emberkeep verification failed after recovery.")
    previous = read_json(path) if path.is_file() else {}
    write_json_atomic(path, previous | {"run_id": run.name, "status": result["state"], "recovered_at_utc": now()})
    if ACTIVE.exists():
        ACTIVE.unlink()
    return {"run_id": run.name, "status": result["state"], "receipt": path.relative_to(ROOT).as_posix()}


def execute(plan, selection, interpreter, progress=None):
    from live_replacement_candidate import prepare_candidate
    from live_replacement_transaction import apply, begin, commit, inspect_targets
    from replace_updates import run_path

    verify_authority(selection)
    check_pending()
    if progress:
        progress("preflight", message="Checking that WoW and updaters are closed and recovery is available")
    state = read_json(STATE)
    preflight = scoped_preflight(state)
    protected_count = verify_protected(state)
    addons = Path(state["target"]["addons_path"])
    profile = Path(state["manager_profile_path"]) if selection["manager_profile"] else None
    operations = selection["operations"]
    folders = [folder for row in operations for folder in row["folders"]]
    omitted = [folder for row in operations for folder in row["omitted_folders"]]
    from replacement_transaction import _require_absent
    _require_absent(addons, [folder for row in operations for folder in row["folders"]
                            if folder not in row.get("baseline_folders", row["folders"])])
    before_folders, before_profile = inspect_targets(addons, folders, profile)
    run = RUNS / f"run-{uuid4().hex}"
    assert_local_path(run)
    run.mkdir(parents=True)
    receipt = REPORTS / "live-replacements" / f"{run.name}.json"
    intent = selection | {"recorded_at_utc": now(), "run_id": run.name, "receipt": receipt.relative_to(ROOT).as_posix()}
    write_json_atomic(run / "apply-intent.json", intent)
    shutil.copyfile(LOCK, run / "addon-lock.before.json")
    verify_authority(selection)
    if sha256_file(run / "addon-lock.before.json") != selection["installed_lock_sha256"]:
        raise RuntimeError("The installed lock changed during backup.")
    evidence = {"run_id": run.name, "apply_id": selection["apply_id"], "review_plan_id": plan["review_plan_id"],
                "status": "preparing_candidate", "target_build": plan["target_build"], "started_at_utc": now(),
                "preflight": preflight, "rehearsal_receipt": selection["rehearsal_receipt"]}
    write_json_atomic(receipt, evidence)
    candidate = None
    try:
        if progress:
            progress("backup", message="Saving and verifying recovery copies")
        begin(run, addons, folders, profile, before_folders, before_profile, omitted_folders=omitted)
        candidate = prepare_candidate(plan, operations, run / "rollback/addons",
                                      run / "rollback/profile/db.sqlite" if profile else None, interpreter,
                                      **({"progress": progress} if progress else {}))
        candidate_files = {folder: _tree(candidate.addons / folder) for folder in folders}
        computed_trees = {op["key"]: hashlib.sha256(canonical_json({folder: candidate_files[folder]
                          for folder in op["folders"]})).hexdigest() for op in operations}
        if computed_trees != selection["verified_trees"]:
            raise RuntimeError("The prepared candidate differs from the isolated rehearsal.")
        staged_lock = run / "addon-lock.after.json"
        write_json_atomic(staged_lock, apply_record(read_json(LOCK), plan, selection, candidate, receipt, run))
        intent["next_lock_sha256"] = sha256_file(staged_lock)
        write_json_atomic(run / "apply-intent.json", intent)
        evidence.update(status="ready_to_apply", packages=candidate.packages, protected_files_verified=protected_count)
        write_json_atomic(receipt, evidence)
        verify_authority(selection)
        scoped_preflight(state)
        if verify_protected(state) != protected_count:
            raise RuntimeError("Protected Emberkeep files changed during candidate preparation.")

        def before_swap(point):
            if point == "before_mutation":
                verify_authority(selection)
                scoped_preflight(read_json(STATE))
                if sha256_file(BATCH_DIR / f"{plan['review_plan_id']}.json") != plan["prepared_sha256"]:
                    raise RuntimeError("The prepared receipt changed during destination staging.")
                verify_authority(selection)

        folder_owners = {folder: op["key"] for op in operations for folder in op["folders"]}
        remaining_folders = {op["key"]: set(op["folders"]) for op in operations}

        def placed(folder):
            key = folder_owners[folder]
            remaining_folders[key].discard(folder)
            if progress:
                progress("placed" if not remaining_folders[key] else "installing", key,
                         "Files placed; final verification remains" if not remaining_folders[key] else "Installing addon files")

        write_json_atomic(ACTIVE, {"run_id": run.name})
        if progress:
            progress("installing", message="Installing the selected addons in dependency order")
        apply(run, addons, folders, profile, candidate.addons, candidate.database.parent if profile else None,
              expected_candidate_addons={folder: hashlib.sha256(canonical_json(files)).hexdigest()
                                         for folder, files in candidate_files.items()},
              expected_candidate_database=candidate.database_sha256 if profile else None,
              checkpoint=before_swap, on_folder=placed)
        if progress:
            progress("verifying_install", message="Verifying installed files, manager state and protected data")
        if verify_protected(state) != protected_count:
            raise RuntimeError("Protected Emberkeep files changed during the pilot.")
        verify_authority(selection)
        staged_bytes = staged_lock.read_bytes()
        if hashlib.sha256(staged_bytes).hexdigest() != intent["next_lock_sha256"]:
            raise RuntimeError("The staged installed lock changed before publication.")
        write_json_atomic(LOCK, json.loads(staged_bytes))
        if sha256_file(LOCK) != intent["next_lock_sha256"]:
            raise RuntimeError("The installed lock could not be verified after replacement.")
        committed = commit(run)
        if progress:
            for op in operations:
                progress("installed", op["key"], "Installed files verified")
        evidence.update(status="installed_files_verified_runtime_pending", completed_at_utc=now())
        if committed.get("scratch_cleanup_pending"):
            evidence["scratch_cleanup_pending"] = committed["scratch_cleanup_pending"]
    except BaseException as error:
        evidence.update(status="failed_before_live_mutation", error=f"{type(error).__name__}: {error}")
        if ACTIVE.is_file():
            evidence["status"] = "recovery_required"
            if progress:
                progress("recovering", message="Installation interrupted; restoring the verified baseline")
            try:
                recovered = recover_run(run)
            except Exception as recovery_error:
                evidence["recovery_error"] = f"{type(recovery_error).__name__}: {recovery_error}"
            else:
                evidence["status"] = recovered["status"]
        raise
    finally:
        write_json_atomic(receipt, evidence)
    ACTIVE.unlink(missing_ok=True)
    if candidate:
        try:
            if candidate.run != run_path(candidate.run.name) or candidate.run.resolve(strict=True) != candidate.run:
                raise ValueError("The candidate scratch path changed.")
            shutil.rmtree(candidate.run)
        except (OSError, ValueError) as error:
            evidence["scratch_cleanup_error"] = str(error)
            write_json_atomic(receipt, evidence)
    return evidence | {"receipt": receipt.relative_to(ROOT).as_posix()}


def apply_confirmed(plan, selection, keys, confirmation, interpreter=None, progress=None):
    if (not keys or len(keys) != len(set(keys))
            or set(keys) != {row["key"] for row in selection["operations"]}
            or not selection["pilot_size_allowed"] or confirmation != selection["apply_id"]):
        raise ValueError("The selected addons must match the exact reviewed replacement plan.")
    if selection["manager_profile"] and (not interpreter or not interpreter.is_file()):
        raise ValueError("Provide the verified instawow 7.3.0 Python executable for this managed update.")
    with file_lock(LIVE_LOCK, timeout_seconds=0):
        return execute(plan, selection, interpreter, **({"progress": progress} if progress else {}))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    for action in ("live-preview", "live-apply"):
        command = actions.add_parser(action)
        command.add_argument("--plan", required=True)
        command.add_argument("--addon", action="append", default=[])
        command.add_argument("--english-only", action="store_true")
        command.add_argument("--continue-pilot", action="store_true", help="Resume the exact committed batch after the in-world pilot check")
        command.add_argument("--file-only-batch", action="store_true", help="Apply up to nine named manual packages after exact rehearsal without an in-game check")
        command.add_argument("--update-batch", action="store_true", help="Process any exact named selection in dependency order with shared recovery")
        if action == "live-apply":
            command.add_argument("--confirm", required=True, help="Exact apply ID from live-preview")
            command.add_argument("--instawow-python", type=Path)
    for action in ("live-recover", "live-rollback"):
        actions.add_parser(action).add_argument("--run-id", required=True)
    args = parser.parse_args(argv)
    if args.action in ("live-recover", "live-rollback"):
        if not RUN_ID.fullmatch(args.run_id):
            raise ValueError("Use an exact live replacement run ID.")
        run = RUNS / args.run_id
        assert_local_path(run)
        with file_lock(LIVE_LOCK, timeout_seconds=0):
            result = recover_run(run, allow_committed=args.action == "live-rollback")
    else:
        plan, selection = preview(args.plan, args.addon, english_only=args.english_only,
                                  continue_pilot=args.continue_pilot, file_only_batch=args.file_only_batch,
                                  update_batch=args.update_batch)
        if args.action == "live-preview":
            result = selection
        else:
            result = apply_confirmed(plan, selection, args.addon, args.confirm, args.instawow_python)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, StewardError) as error:
        raise SystemExit(str(error))
