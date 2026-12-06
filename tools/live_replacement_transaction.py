"""Scoped, recoverable replacement of verified AddOns and instawow payloads."""

from contextlib import closing
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
from uuid import uuid4

from harness_state import ROOT, assert_local_path, read_json, write_json_atomic
from replacement_transaction import DATABASE, _fingerprint, _folders, _lock, _require_absent, move_directory
from addon_files import canonical_path
from steward import StewardError, digest, safe_path


LIVE_RUNS = ROOT / "backups/live-replacement"
JOURNAL = "live-transaction.json"
STATES = {"prepared", "applying", "applied", "committed", "recovering", "rolled_back"}
DB_SIDECARS = ("-wal", "-shm", "-journal")


def _run(run):
    run = Path(run)
    assert_local_path(run)
    if (run.parent != LIVE_RUNS or not re.fullmatch(r"run-[0-9a-f]{32}", run.name)
            or not run.is_dir()):
        raise ValueError("Expected an owned live replacement run under backups/live-replacement.")
    return run


def _ordinary_file(path):
    path = safe_path(path)
    if not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError(f"Expected an ordinary unlinked file: {path}")
    return path


def _directory(path):
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError(f"Expected an absolute target without traversal: {path}")
    path = safe_path(path)
    if not path.is_dir():
        raise ValueError(f"Expected an ordinary directory: {path}")
    return canonical_path(path)  # KG-01c: resolve(strict=True), then the canonical spelling is checked for links too.


def _disjoint(paths):
    for index, path in enumerate(paths):
        if any(path.is_relative_to(other) or other.is_relative_to(path) for other in paths[:index]):
            raise ValueError("Replacement, manager, recovery and candidate locations must be disjoint.")


def _same_directory(recorded, directory):
    """KG-01c: whether a path another writer recorded (instawow's addon_dir) is `directory` (already _directory())
    in any spelling. A missing, relative, traversing or linked record never matches."""
    if not isinstance(recorded, str) or not recorded:
        return False
    try:
        return _directory(recorded) == directory
    except (ValueError, StewardError):
        return False


def _targets(addons, profile):
    addons = _directory(addons)
    if addons.name.casefold() != "addons" or addons.parent.name.casefold() != "interface":
        raise ValueError("Replacement requires a verified Interface/AddOns directory.")
    if profile is None:
        return addons, None
    profile = _directory(profile)
    _disjoint([addons, profile])
    config = json.loads(_ordinary_file(profile / "config.json").read_text(encoding="utf-8"))
    if config.get("profile") != profile.name or not _same_directory(config.get("addon_dir"), addons):
        raise ValueError("Manager profile does not target these AddOns.")
    return addons, profile


def _raise_walk_error(error):
    raise error


def _tree_fingerprint(root):
    root = _directory(root)
    files = {}
    for current, directories, names in os.walk(root, followlinks=False, onerror=_raise_walk_error):
        parent = Path(current)
        for name in directories:
            safe_path(parent / name)
        for name in names:
            path = _ordinary_file(parent / name)
            files[path.relative_to(root).as_posix()] = {"size": path.stat().st_size, "sha256": digest(path)}
    return _fingerprint(files)


def tree_fingerprints(addons, folders):
    addons = _directory(addons)
    return {folder: (_tree_fingerprint(addons / folder) if safe_path(addons / folder).exists() else None)
            for folder in _folders(folders)}


def _db_without_sidecars(path):
    path = _ordinary_file(path)
    if any(safe_path(path.with_name(path.name + suffix)).exists() for suffix in DB_SIDECARS):
        raise ValueError("Close the instawow profile and resolve its SQLite sidecars before replacement.")
    return path


def database_fingerprint(path):
    """Read the complete logical SQLite state without creating WAL or SHM files."""
    path = _db_without_sidecars(path)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as connection:
        if connection.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("Manager database integrity check failed.")
        if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise ValueError("Manager database has invalid foreign keys.")
        metadata = [connection.execute(f"PRAGMA {key}").fetchone()[0]
                    for key in ("application_id", "user_version")]
        result = _fingerprint([metadata, sorted(connection.iterdump())])
    _db_without_sidecars(path)
    return result


def _profile_fingerprint(profile):
    return {"config_sha256": digest(_ordinary_file(profile / "config.json")),
            "database_sha256": database_fingerprint(profile / DATABASE)}


def inspect_targets(addons, folders, profile=None):
    addons, profile = _targets(addons, profile)
    return tree_fingerprints(addons, folders), _profile_fingerprint(profile) if profile else None


def _copy_folder(source, destination, expected):
    safe_path(destination)
    if _tree_fingerprint(source) != expected:
        raise ValueError(f"Replacement folder changed before copying: {source.name}")
    shutil.copytree(source, destination, symlinks=True)
    if _tree_fingerprint(destination) != expected:
        raise ValueError(f"Copied folder differs from its verified source: {source.name}")


def _backup_database(source, target, expected):
    source = _db_without_sidecars(source)
    if database_fingerprint(source) != expected:
        raise ValueError("Manager database changed before backup.")
    with safe_path(target).open("xb"):
        pass
    with (closing(sqlite3.connect(source.as_uri() + "?mode=ro&immutable=1", uri=True)) as reader,
          closing(sqlite3.connect(target)) as writer):
        reader.backup(writer)
        writer.execute("PRAGMA journal_mode=DELETE")
    if database_fingerprint(target) != expected or database_fingerprint(source) != expected:
        raise ValueError("Manager database backup failed verification.")


def _save(run, journal, state):
    updated = journal | {"state": state}
    write_json_atomic(run / JOURNAL, updated)
    return updated


def _journal(run, addons, profile):
    _ordinary_file(run / JOURNAL)
    journal = read_json(run / JOURNAL)
    if (journal.get("schema_version") != 1 or journal.get("run") != run.name
            or journal.get("state") not in STATES or journal.get("addons") != str(addons)
            or journal.get("profile") != (str(profile) if profile else None)
            or not isinstance(journal.get("folders"), dict) or not _folders(journal["folders"])):
        raise ValueError("Replacement journal does not match its target or scope.")
    _folders((*journal["folders"], *journal["omitted_folders"]))
    return journal


def _scratch(parent, run, *, create=False):
    path = safe_path(parent / f".steward-{run.name}")
    marker = path / "owner"
    if not path.exists():
        if not create:
            return None
        path.mkdir()
        with marker.open("x", encoding="ascii") as writer:
            writer.write(run.name)
            writer.flush()
            os.fsync(writer.fileno())
    if _ordinary_file(marker).read_text(encoding="ascii") != run.name:
        raise ValueError("Replacement scratch does not belong to this run.")
    return path


def _clean_scratch(run, journal, addons, profile):
    pending = []
    for parent in (addons.parent, profile):
        if parent is None:
            continue
        try:
            path = _scratch(parent, run)
            if path is not None:
                if path.resolve(strict=True) != parent / f".steward-{run.name}":
                    raise ValueError("Replacement scratch escaped its target directory.")
                _tree_fingerprint(path)
                shutil.rmtree(path)
        except (OSError, ValueError, StewardError) as error:
            pending.append(str(error))
    if pending or "scratch_cleanup_pending" in journal:
        return _save(run, journal | {"scratch_cleanup_pending": pending}, journal["state"])
    return journal


def begin(run, addons, folders, profile, expected_addons, expected_profile, *, omitted_folders=()):
    """Prepare verified rollback copies without writing to the target paths."""
    run = _run(run)
    addons, profile = _targets(addons, profile)
    _disjoint([run, addons, *([profile] if profile else [])])
    folders = _folders(folders)
    omitted = _folders(omitted_folders)
    _folders((*folders, *omitted))
    if not folders or set(folders) != expected_addons.keys() or bool(profile) != bool(expected_profile):
        raise ValueError("Baseline evidence must cover exactly the requested replacement scope.")
    with _lock(run):
        rollback = run / "rollback"
        assert_local_path(rollback)
        if (run / JOURNAL).exists() or rollback.exists():
            raise ValueError("This run already has replacement or recovery evidence.")
        for parent in (addons.parent, profile):
            if parent is not None and safe_path(parent / f".steward-{run.name}").exists():
                raise ValueError("Replacement scratch path already exists.")
        _require_absent(addons, omitted)
        if inspect_targets(addons, folders, profile) != (expected_addons, expected_profile):
            raise ValueError("Installed files or manager state differ from the verified baseline.")
        rollback.mkdir()
        (rollback / "addons").mkdir()
        for folder in folders:
            if expected_addons[folder] is not None:
                _copy_folder(addons / folder, rollback / "addons" / folder, expected_addons[folder])
        if profile:
            saved = rollback / "profile"
            saved.mkdir()
            shutil.copy2(_ordinary_file(profile / "config.json"), saved / "config.json")
            _backup_database(profile / DATABASE, saved / DATABASE, expected_profile["database_sha256"])
            if _profile_fingerprint(saved) != expected_profile:
                raise ValueError("Verified manager backup differs from the expected baseline.")
        if inspect_targets(addons, folders, profile) != (expected_addons, expected_profile):
            raise ValueError("Installed files or manager state changed during backup.")
        return _save(run, {"schema_version": 1, "run": run.name, "addons": str(addons),
                           "profile": str(profile) if profile else None, "folders": expected_addons,
                           "profile_before": expected_profile, "omitted_folders": list(omitted),
                           "candidate_folders": {}, "candidate_database": None}, "prepared")


def _checkpoint(callback, name):
    if callback is not None:
        callback(name)


def _verify_after(journal, addons, profile):
    _require_absent(addons, journal["omitted_folders"])
    expected_profile = (journal["profile_before"] | {"database_sha256": journal["candidate_database"]}
                        if profile else None)
    if inspect_targets(addons, journal["folders"], profile) != (journal["candidate_folders"], expected_profile):
        raise ValueError("Applied folders or manager state differ from the prepared candidate.")


def _verify_rollback(run, journal):
    rollback = run / "rollback"
    if tree_fingerprints(rollback / "addons", journal["folders"]) != journal["folders"]:
        raise ValueError("AddOns rollback copies failed verification.")
    if journal["profile_before"] is not None and _profile_fingerprint(rollback / "profile") != journal["profile_before"]:
        raise ValueError("Manager rollback copy failed verification.")
    return rollback


def apply(run, addons, folders, profile, candidate_addons, candidate_profile, *,
          expected_candidate_addons, expected_candidate_database, checkpoint=None, on_folder=None):
    """Stage verified bytes on their destination volumes before moving any live folder."""
    run = _run(run)
    addons, profile = _targets(addons, profile)
    candidate_addons = _directory(candidate_addons)
    assert_local_path(candidate_addons)
    candidate_profile = _directory(candidate_profile) if candidate_profile is not None else None
    candidates = [candidate_addons, *([candidate_profile] if candidate_profile else [])]
    for candidate in candidates:
        assert_local_path(candidate)
    targets = [addons, *([profile] if profile else [])]
    _disjoint([run, *targets])
    _disjoint([run / "rollback", *targets, *candidates])
    folders = _folders(folders)
    if bool(profile) != bool(candidate_profile) or bool(profile) != bool(expected_candidate_database):
        raise ValueError("Managed replacements need a verified candidate manager database.")
    with _lock(run):
        journal = _journal(run, addons, profile)
        if (journal["state"] != "prepared" or set(folders) != journal["folders"].keys()
                or set(folders) != expected_candidate_addons.keys()):
            raise ValueError("Replacement differs from the prepared transaction scope.")
        if inspect_targets(addons, folders, profile) != (journal["folders"], journal["profile_before"]):
            raise ValueError("Installed files or manager state changed before replacement.")
        _verify_rollback(run, journal)
        omitted = journal["omitted_folders"]
        _require_absent(addons, omitted)
        _require_absent(candidate_addons, omitted)
        scratch = _scratch(addons.parent, run, create=True)
        prior = scratch / "prior"
        prior.mkdir()
        for folder in folders:
            if expected_candidate_addons[folder] is None:
                if (candidate_addons / folder).exists():
                    raise ValueError("A removed folder unexpectedly has a candidate.")
                continue
            _copy_folder(candidate_addons / folder, scratch / "candidate" / folder, expected_candidate_addons[folder])
        staged_db = None
        if profile:
            staged_db = _scratch(profile, run, create=True) / DATABASE
            _backup_database(candidate_profile / DATABASE, staged_db, expected_candidate_database)
        _checkpoint(checkpoint, "before_mutation")
        if inspect_targets(addons, folders, profile) != (journal["folders"], journal["profile_before"]):
            raise ValueError("Installed files or manager state changed while staging replacement.")
        journal = _save(run, journal | {"candidate_folders": expected_candidate_addons,
                                       "candidate_database": expected_candidate_database}, "applying")
        for index, folder in enumerate(folders):
            source = addons / folder
            if tree_fingerprints(addons, [folder])[folder] != journal["folders"][folder]:
                raise ValueError(f"Installed folder changed before swap: {folder}")
            if journal["folders"][folder] is not None:
                move_directory(source, prior / folder)
            if index == 0:
                _checkpoint(checkpoint, "after_first_removal")
            if expected_candidate_addons[folder] is not None:
                move_directory(scratch / "candidate" / folder, source)
            if index == 0:
                _checkpoint(checkpoint, "after_first_placement")
            if on_folder:
                on_folder(folder)
        if profile:
            _checkpoint(checkpoint, "before_database_replace")
            if _profile_fingerprint(profile) != journal["profile_before"]:
                raise ValueError("Manager state changed before the database swap.")
            os.replace(staged_db, profile / DATABASE)
            _checkpoint(checkpoint, "after_database_replace")
        _verify_after(journal, addons, profile)
        return _save(run, journal, "applied")


def recover(run, addons, profile, *, checkpoint=None, allow_committed=False):
    """Restore the prepared baseline, refusing any unrecognized live state."""
    run = _run(run)
    addons, profile = _targets(addons, profile)
    _disjoint([run, addons, *([profile] if profile else [])])
    with _lock(run):
        journal = _journal(run, addons, profile)
        if journal["state"] == "committed" and not allow_committed:
            raise ValueError("This replacement is committed. Committed rollback needs explicit authorization.")
        _require_absent(addons, journal["omitted_folders"])
        rollback = _verify_rollback(run, journal)
        folders = journal["folders"]
        scratch = _scratch(addons.parent, run) if journal["candidate_folders"] else None
        pending = []
        for folder, expected in folders.items():
            target = safe_path(addons / folder)
            candidate = journal["candidate_folders"].get(folder)
            if target.exists():
                current = _tree_fingerprint(target)
                if current == expected:
                    continue
                if current != candidate:
                    raise ValueError(f"Recovery would overwrite an unrecognized addon tree: {folder}")
            else:
                if expected is None:
                    continue
                known = (("prior", expected), ("displaced", candidate))
                if scratch is None or not any(fingerprint and (scratch / name / folder).exists()
                                              and _tree_fingerprint(scratch / name / folder) == fingerprint
                                              for name, fingerprint in known):
                    raise ValueError(f"Recovery cannot account for a missing addon folder: {folder}")
            pending.append(folder)
        restore_database = False
        if profile:
            expected = journal["profile_before"]
            current = _profile_fingerprint(profile)
            if (current["config_sha256"] != expected["config_sha256"]
                    or current["database_sha256"] not in (expected["database_sha256"], journal["candidate_database"])):
                raise ValueError("Recovery would overwrite unrecognized manager state.")
            restore_database = current != expected
        if journal["state"] == "rolled_back" and (pending or restore_database):
            raise ValueError("Verified rolled-back state has since changed.")
        if pending:
            scratch = scratch or _scratch(addons.parent, run, create=True)
            work = scratch / f"restore-{uuid4().hex}"
            for folder in pending:
                if folders[folder] is not None:
                    _copy_folder(rollback / "addons" / folder, work / folder, folders[folder])
        if restore_database:
            restored_db = _scratch(profile, run, create=True) / f"restore-{uuid4().hex}.sqlite"
            _backup_database(rollback / "profile" / DATABASE, restored_db, journal["profile_before"]["database_sha256"])
        _checkpoint(checkpoint, "before_recovery_mutation")
        if pending or restore_database:
            journal = _save(run, journal, "recovering")
        for folder in pending:
            target = safe_path(addons / folder)
            if target.exists():
                if _tree_fingerprint(target) != journal["candidate_folders"].get(folder):
                    raise ValueError(f"Addon tree changed during recovery: {folder}")
                displaced = scratch / "displaced"
                displaced.mkdir(exist_ok=True)
                move_directory(target, displaced / folder)
                _checkpoint(checkpoint, "after_restore_removal")
            if folders[folder] is not None:
                move_directory(work / folder, target)
        _checkpoint(checkpoint, "after_addons_restore")
        if restore_database:
            if _profile_fingerprint(profile) != current:
                raise ValueError("Manager state changed during recovery.")
            os.replace(restored_db, profile / DATABASE)
        if inspect_targets(addons, folders, profile) != (folders, journal["profile_before"]):
            raise ValueError("Replacement rollback verification failed.")
        return _clean_scratch(run, _save(run, journal, "rolled_back"), addons, profile)


def commit(run):
    """Commit only after the caller's postflight and our target readback pass."""
    run = _run(run)
    with _lock(run):
        record = read_json(run / JOURNAL)
        addons, profile = _targets(record["addons"], record["profile"])
        _disjoint([run, addons, *([profile] if profile else [])])
        journal = _journal(run, addons, profile)
        if journal["state"] not in {"applied", "committed"}:
            raise ValueError("Only a verified applied replacement may be committed.")
        _verify_after(journal, addons, profile)
        return _clean_scratch(run, _save(run, journal, "committed"), addons, profile)
