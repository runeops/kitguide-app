"""Prepare exact replacements in a disposable copy of the verified originals."""

from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
import shutil
import sqlite3
from uuid import uuid4

from harness_state import ROOT, assert_local_path, file_lock, write_json_atomic
from live_replacement_transaction import database_fingerprint
from replace_updates import archive_options, child, replace_manual, run_path, verify_managed
from replacement_plan import plan_digest
from replacement_transaction import DATABASE, PROFILE, PROFILE_NAME, _file, _fingerprint, _folders, _tree, begin, commit, verify_archive_tree


MANAGER_TABLES = ("pkg", "pkg_dep", "pkg_folder", "pkg_options", "pkg_version_log")


@dataclass(frozen=True)
class Candidate:
    run: Path
    addons: Path
    database: Path | None
    database_sha256: str | None
    packages: dict


def _selected(plan, operations):
    if (plan.get("schema_version") != 1 or plan.get("scope") != "isolated_replacement"
            or plan.get("replacement_id") != plan_digest(plan)):
        raise ValueError("Candidate preparation requires an exact replacement plan.")
    planned = plan["operations"]
    keys = {row["key"] for row in planned}
    selected = {row["key"] for row in operations}
    if (not operations or len(selected) != len(operations)
            or list(operations) != [row for row in planned if row["key"] in selected]):
        raise ValueError("Candidate operations differ from the reviewed plan or order.")
    if any(set(row["requires"]) & (keys - selected) for row in operations):
        raise ValueError("Candidate operations omit a reviewed dependency.")
    if any(row["route"] not in {"manual", "instawow"} for row in operations):
        raise ValueError("Candidate operations include an unknown ownership route.")
    return _folders(folder for row in operations for folder in row["folders"])


def _sealed_database_uri(path):
    _file(path)
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = path.with_name(path.name + suffix)
        assert_local_path(sidecar)
        if sidecar.exists():
            raise ValueError("A cloned manager database is not checkpointed and closed.")
    return path.as_uri() + "?mode=ro&immutable=1"


def _manager_state(path):
    # A regular read-only SQLite connection can still create WAL/SHM files.
    with closing(sqlite3.connect(_sealed_database_uri(path), uri=True)) as db:
        db.execute("PRAGMA trusted_schema = OFF")
        if (db.execute("PRAGMA user_version").fetchone() != (1,)
                or db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]
                or db.execute("PRAGMA foreign_key_check").fetchone() is not None):
            raise ValueError("The cloned manager database failed schema version or integrity verification.")
        schema = db.execute("SELECT type, name, tbl_name, sql FROM sqlite_schema "
                            "WHERE name NOT GLOB 'sqlite_*' ORDER BY type, name").fetchall()
        if (tuple(row[1] for row in schema if row[0] == "table") != MANAGER_TABLES
                or any(row[0] not in {"table", "index"} or row[2] not in MANAGER_TABLES for row in schema)):
            raise ValueError("Unexpected schema objects in the cloned manager database.")
        return schema, {table: set(db.execute(f'SELECT * FROM "{table}"')) for table in MANAGER_TABLES}


def _clone_database(source, target):
    before = _manager_state(source)
    with (closing(sqlite3.connect(_sealed_database_uri(source), uri=True)) as original,
          closing(sqlite3.connect(target)) as clone):
        original.backup(clone)
    if _manager_state(target) != before or _manager_state(source) != before:
        raise ValueError("The manager snapshot changed or its clone differs.")
    return before


def _verify_manager_delta(before, after, updated):
    old_schema, old = before
    new_schema, new = after
    if new_schema != old_schema:
        raise ValueError("Native update changed the manager database schema.")
    moves = {tuple(result.get("previous_identity", identity)): identity
             for identity, result in updated.items()}
    if len(moves) != len(updated) or len(set(moves.values())) != len(moves):
        raise ValueError("Manager publisher replacement identities overlap.")
    def remap(row):
        return (*row[:-2], *moves.get(tuple(row[-2:]), tuple(row[-2:])))
    for table in ("pkg_dep", "pkg_folder", "pkg_options"):
        if {remap(row) for row in old[table]} != new[table]:
            raise ValueError(f"Native update changed manager ownership, dependencies or options in {table}.")
    old_packages = {row[:2]: row for row in old["pkg"]}
    new_packages = {row[:2]: row for row in new["pkg"]}
    if ({moves.get(identity, identity) for identity in old_packages} != new_packages.keys()
        or any(identity not in old_packages for identity in moves) or any(
        row != new_packages[identity] for identity, row in old_packages.items() if identity not in moves
    )):
        raise ValueError("Native update changed packages outside the selected manager scope.")
    for identity, result in updated.items():
        row = new_packages.get(identity)
        if not row or (row[2], row[6], row[8]) != (result["slug"], result["download_url"], result["version"]):
            raise ValueError("The selected manager package changed after native readback.")
    old_history, new_history = old["pkg_version_log"], new["pkg_version_log"]
    existing = {(row[2], row[3]): set() for row in old_history}
    for version, _, source, identity in old_history:
        existing[source, identity].add(version)
    wanted = {(source, identity, result["version"]) for (source, identity), result in updated.items()
              if result["version"] not in existing.get((source, identity), ())}
    actual = {(row[2], row[3], row[0]) for row in new_history - old_history}
    if not old_history <= new_history or wanted != actual:
        raise ValueError("Native update changed prior install history or added an unexpected version.")


def _verified_database(path, before, updated):
    fingerprint = database_fingerprint(path)
    _verify_manager_delta(before, _manager_state(path), updated)
    if database_fingerprint(path) != fingerprint:
        raise ValueError("The candidate database changed during verification.")
    return fingerprint


def prepare_candidate(plan, operations, backup_addons: Path, backup_database: Path | None,
                      interpreter: Path | None, progress=None) -> Candidate:
    """Clone scoped recovery material and return a verified local payload for Apply."""
    folders = _selected(plan, operations)
    managed = [row for row in operations if row["route"] == "instawow"]
    assert_local_path(backup_addons)
    if bool(managed) != (backup_database is not None) or (managed and interpreter is None):
        raise ValueError("Managed candidates need a cloned SQLite baseline and the instawow interpreter.")
    run = run_path(f"run-{uuid4().hex}")
    addons = run / "AddOns"
    addons.mkdir(parents=True)
    write_json_atomic(run / "plan.json", plan)
    database = None
    database_sha256 = None
    packages = {}
    with file_lock(run / "run.lock", timeout_seconds=0):
        additions = {folder for row in operations for folder in row["folders"]
                     if folder not in row.get("baseline_folders", row["folders"])}
        if any((backup_addons / folder).exists() for folder in additions):
            raise ValueError("A new bundled module collides with an existing unowned folder.")
        for folder in folders:
            original = backup_addons / folder
            if not original.exists():
                continue
            expected = _tree(original)
            shutil.copytree(original, addons / folder, symlinks=True)
            if _tree(addons / folder) != expected:
                raise ValueError(f"Candidate folder copy changed: {folder}.")
        for row in operations:
            verify_archive_tree(run, ROOT / row["baseline_archive"], row.get("baseline_folders", row["folders"]),
                                **archive_options(row, baseline=True))
        before, native_before = None, {}
        if managed:
            profile = run / PROFILE
            write_json_atomic(profile / "config.json", {
                "profile": PROFILE_NAME, "addon_dir": str(addons), "flavour_override": "forever_classic",
            })
            database = profile / DATABASE
            before = _clone_database(backup_database, database)
            native_before = {row["key"]: verify_managed(run, row, interpreter, baseline=True) for row in managed}

        begin(run, folders, managed=bool(managed))
        updated = {}
        for row in operations:
            key = row["key"]
            if progress:
                progress("building", key, "Preparing the verified replacement outside WoW")
            if row["route"] == "manual":
                files = replace_manual(run, row)
                native_after = None
            else:
                child(run, row, "update", interpreter)
                from package_patches import apply_patches
                apply_patches(addons, row.get("patches", []))
                native_after = verify_managed(run, row, interpreter, baseline=False)
                files = verify_archive_tree(run, ROOT / row["archive"], row["folders"], **archive_options(row))
                updated[native_after["source"], native_after["id"]] = native_after
            packages[key] = {
                "key": key, "route": row["route"], "installed_version": row["installed_version"],
                "version": row["version"], "file_id": row["file_id"], "archive_sha256": row["archive_sha256"],
                "folders": row["folders"], "omitted_folders": row["omitted_folders"],
                "installed_tree_sha256": _fingerprint(files),
                "file_count": sum(map(len, files.values())), "manager_before": native_before.get(key),
                "manager_after": native_after,
            }
            if progress:
                progress("built", key, "Replacement prepared; waiting for installation")
        if database is not None:
            database_sha256 = _verified_database(database, before, updated)
        commit(run)
    return Candidate(run, addons, database, database_sha256, packages)
