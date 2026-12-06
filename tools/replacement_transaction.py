"""Recoverable folder replacement for disposable Steward fixtures."""

from __future__ import annotations

from contextlib import closing, contextmanager
import hashlib
import json
import ntpath
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sqlite3
import time
from uuid import uuid4
from zipfile import ZipFile

from harness_state import ROOT, assert_local_path, canonical_json, file_lock, read_json, write_json_atomic
from steward import RESERVED, audit_archive, digest, walk_files
from addon_files import StewardError, copy_entry, is_link
from portable_steward.library import refuse_links
from portable_steward.storage import reserve


FIXTURES = ROOT / "staging-during-play" / "replacement-fixtures"
PROFILE_NAME = "replacement-fixture"
PROFILE = Path("manager/config/profiles") / PROFILE_NAME
DATABASE = "db.sqlite"
SQLITE_FILES = {DATABASE, f"{DATABASE}-wal", f"{DATABASE}-shm", f"{DATABASE}-journal"}
JOURNAL = "transaction.json"
WORK = "transaction-work"
# AW-11: every work folder (run/transaction-work/<32 hex>) gets this ownership marker before any content,
# and loses it last, so a leftover proves that this harness made it for this run (see _sweep_work).
WORK_MARKER = "addonwell-replacement-work.json"
WORK_NAME = re.compile(r"[0-9a-f]{32}")
CANDIDATE = "candidate"


def _layout(run_dir):
    run = Path(run_dir).absolute()
    assert_local_path(run)
    if run.parent != FIXTURES or not re.fullmatch(r"run-[a-f0-9]{32}", run.name) or not run.is_dir():
        raise ValueError("Replacement requires an owned disposable run directory.")
    addons = run / "AddOns"
    assert_local_path(addons)
    if not addons.is_dir():
        raise ValueError("Fixture AddOns directory is missing.")
    return run, addons


def _folders(folders):
    if isinstance(folders, (str, bytes)):
        raise ValueError("Replacement requires a folder list.")
    result = tuple(folders)
    for folder in result:
        if not isinstance(folder, str) or not re.fullmatch(r"[A-Za-z0-9_!][A-Za-z0-9_.!-]{0,127}", folder):
            raise ValueError(f"Unsafe replacement folder: {folder!r}")
        folded = folder.casefold()
        if (folder.endswith(".") or folded.split(".", 1)[0] in RESERVED or
                any(name in folded for name in ("emberkeep", "wayfarer"))):
            raise ValueError(f"Protected or reserved replacement folder: {folder!r}")
    if len({name.casefold() for name in result}) != len(result):
        raise ValueError("Replacement folders contain a duplicate.")
    return result


def _fingerprint(value):
    return hashlib.sha256(canonical_json(value)).hexdigest()


def _file(path):
    assert_local_path(path)
    if not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError(f"Expected an ordinary unlinked fixture file: {path}")


def _tree(root, *, ignore=()):
    assert_local_path(root)
    files = {}
    for path in walk_files(root):
        relative = path.relative_to(root).as_posix()
        info = path.stat()
        if info.st_nlink != 1:
            raise ValueError(f"Fixture contains a hard-linked file: {path}")
        if relative not in ignore:
            files[relative] = {"size": info.st_size, "sha256": digest(path)}
    return files


def move_directory(source, target):
    """Tolerate brief Windows scanner locks; never replace an unexpected target."""
    for attempt in range(7):
        if target.exists():
            raise ValueError("A replacement destination unexpectedly exists.")
        try:
            source.rename(target)
            return
        except PermissionError as error:
            if getattr(error, "winerror", None) not in (5, 32, 33) or attempt == 6:
                raise
            if not source.is_dir() or target.exists():
                raise
            time.sleep(min(0.1 * 2**attempt, 1.0))


def _optional_tree_fingerprint(path):
    assert_local_path(path)
    return _fingerprint(_tree(path)) if path.exists() else None


def _sqlite_fingerprint(path):
    _file(path)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as database:
        if database.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise sqlite3.DatabaseError("Fixture manager database failed integrity_check.")
        if database.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise sqlite3.DatabaseError("Fixture manager database failed foreign_key_check.")
        version = database.execute("PRAGMA user_version").fetchone()[0]
        return _fingerprint([version, sorted(database.iterdump())])


def _profile_state(profile, addons, *, recovering=False):
    files = _tree(profile, ignore=SQLITE_FILES)
    try:
        config = read_json(profile / "config.json")
    except (FileNotFoundError, json.JSONDecodeError):
        if recovering:
            return None
        raise
    if (not isinstance(config, dict) or config.get("profile") != PROFILE_NAME or
            config.get("addon_dir") != str(addons)):
        raise ValueError("Manager profile does not belong to this replacement fixture.")
    try:
        if recovering and not (profile / DATABASE).exists():
            return None
        database = _sqlite_fingerprint(profile / DATABASE)
    except sqlite3.DatabaseError:
        if recovering:
            return None
        raise
    return {"files_sha256": _fingerprint(files), "database_sha256": database}


def _profile_backup(profile, destination, addons):
    before = _profile_state(profile, addons)
    shutil.copytree(profile, destination, symlinks=True,
                    ignore=lambda path, names: SQLITE_FILES & set(names) if Path(path) == profile else ())
    source = profile / DATABASE
    target = destination / DATABASE
    with (closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as reader,
          closing(sqlite3.connect(target)) as writer):
        reader.backup(writer)
    if _profile_state(destination, addons) != before or _profile_state(profile, addons) != before:
        raise ValueError("Manager profile changed or its backup failed verification.")
    return before


def _state(run):
    _file(run / JOURNAL)
    journal = read_json(run / JOURNAL)
    if (not isinstance(journal, dict) or journal.get("schema_version") != 1 or journal.get("run") != run.name or
            journal.get("state") not in {"prepared", "committed", "recovering", "rolled_back"} or
            not isinstance(journal.get("folders"), dict) or not journal["folders"] or "profile" not in journal):
        raise ValueError("Invalid replacement journal.")
    _folders(journal["folders"])
    return journal


def _set_state(run, journal, state):
    journal = journal | {"state": state}
    write_json_atomic(run / JOURNAL, journal)
    return journal


def _lock(run):
    path = run / "transaction.lock"
    assert_local_path(path)
    if path.exists():
        _file(path)
    return file_lock(path, timeout_seconds=0)


def begin(run_dir, folders, *, managed=False):
    """Verify a rollback snapshot before permitting any replacement."""
    run, addons = _layout(run_dir)
    folders = _folders(folders)
    if not folders:
        raise ValueError("Replacement requires at least one existing folder.")
    with _lock(run):
        rollback = run / "rollback"
        assert_local_path(rollback)
        assert_local_path(run / JOURNAL)
        if rollback.exists() or (run / JOURNAL).exists():
            raise ValueError("A replacement transaction already exists for this run.")
        notices = _sweep_work(run)
        baseline = {folder: _optional_tree_fingerprint(addons / folder) for folder in folders}
        rollback.mkdir()
        (rollback / "addons").mkdir()
        for folder, expected in baseline.items():
            if expected is None:
                continue
            target = rollback / "addons" / folder
            shutil.copytree(addons / folder, target, symlinks=True)
            if _fingerprint(_tree(target)) != expected or _fingerprint(_tree(addons / folder)) != expected:
                raise ValueError(f"Fixture folder changed or its backup failed verification: {folder}")
        profile = _profile_backup(run / PROFILE, rollback / "profile", addons) if managed else None
        return _with_notices(_set_state(run, {"schema_version": 1, "run": run.name,
                                              "folders": baseline, "profile": profile}, "prepared"), notices)


@contextmanager
def _reviewed_zip(archive, folders, omitted, archive_sha256, large_tocs):
    archive = Path(archive).absolute()
    if not folders or not any(archive.is_relative_to(ROOT / stage) for stage in ("staging", "staging-during-play")):
        raise ValueError("Replacement requires selected folders and a workspace staging archive.")
    _file(archive)
    if not isinstance(archive_sha256, str) or not re.fullmatch(r"[a-f0-9]{64}", archive_sha256):
        raise ValueError("Expected an exact archive SHA-256.")
    # AW-11: compressed, expanded, entry and ratio caps are the declared size_policy (audit_archive defaults).
    audit = audit_archive(archive, large_tocs=large_tocs)
    if audit["sha256"] != archive_sha256:
        raise ValueError("Replacement archive SHA-256 differs from the reviewed release.")
    if set(audit["addon_folders"]) != set(_folders((*folders, *omitted))):
        raise ValueError("Replacement archive folders differ from the reviewed scope.")
    # Check the open handle too so the validated paths belong to the bytes we use.
    with archive.open("rb") as stream:
        digest = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
        if digest.hexdigest() != archive_sha256:
            raise ValueError("Replacement archive changed after the audit.")
        with ZipFile(stream) as bundle:
            yield bundle, audit["wrapper_to_strip"]


def _selected_members(bundle, wrapper, folders):
    """(member, parts) for every file member inside the selected folders, wrapper stripped."""
    for member in bundle.infolist():
        if member.is_dir():
            continue
        parts = PurePosixPath(member.filename.replace("\\", "/")).parts
        if wrapper:
            parts = parts[1:]
        root, *_ = parts  # An empty path raises here, as before.
        if root in folders:
            yield member, parts


def _member_tree(bundle, wrapper, folders, destination=None, reserved=None):
    expected = {folder: {} for folder in folders}
    written = 0
    for member, parts in _selected_members(bundle, wrapper, expected):
        root, *relative = parts
        path = PurePosixPath(*relative).as_posix()
        digest = hashlib.sha256()
        # AW-11: copy_entry counts the bytes each member really yields against its declared size.
        try:
            if destination is None:
                copy_entry(bundle, member, digest.update)
            else:
                target = destination.joinpath(*parts)
                if not target.is_relative_to(destination):
                    raise ValueError("Replacement archive member escaped its fixture staging directory.")
                assert_local_path(target)
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("xb") as writer:
                    written += copy_entry(bundle, member, lambda chunk: (digest.update(chunk), writer.write(chunk)))
                if reserved is not None:
                    reserved.wrote(written)
        except StewardError as error:
            raise ValueError(str(error)) from error
        expected[root][path] = {"size": member.file_size, "sha256": digest.hexdigest()}
    return expected


def _work_owner(run, name):
    # Persisted in WORK_MARKER: the owner text stays as earlier builds wrote it, so their leftover work is still owned.
    return {"schema_version": 1, "owner": "Addonwell replacement harness", "run": str(run), "work": name}


def _same_path(recorded, actual):
    """Windows paths name the same folder in any letter case (ntpath); elsewhere they compare exactly."""
    if os.name == "nt":
        return ntpath.normcase(recorded) == ntpath.normcase(actual)
    return recorded == actual


def _owned(work, run):
    """True only when `work` carries this run's ownership marker for its own name (read bounded)."""
    marker = work / WORK_MARKER
    if is_link(marker) or not marker.is_file():
        return False
    with marker.open("rb") as stream:
        recorded = stream.read(4097)
    try:
        value = json.loads(recorded) if len(recorded) <= 4096 else None
    except ValueError:
        return False
    expected = _work_owner(run, work.name)
    return (isinstance(value, dict) and value.keys() == expected.keys() and isinstance(value["run"], str)
            and all(value[key] == expected[key] for key in ("schema_version", "owner", "work"))
            and _same_path(value["run"], expected["run"]))


def _work(run):
    directory = run / WORK / uuid4().hex
    assert_local_path(directory)
    directory.mkdir(parents=True)
    try:
        # The ownership marker comes before any content.
        with (directory / WORK_MARKER).open("x", encoding="utf-8") as marker:
            json.dump(_work_owner(run, directory.name), marker)
            marker.flush()
            os.fsync(marker.fileno())
    except BaseException:
        (directory / WORK_MARKER).unlink(missing_ok=True)
        directory.rmdir()
        raise
    return directory


def _discard_work(run, work):
    """Delete one marker-proven work folder: no link at it or anywhere inside it; the marker last."""
    work = Path(work)
    assert_local_path(work)
    if work.parent != run / WORK or not WORK_NAME.fullmatch(work.name) or is_link(work) or not work.is_dir():
        raise ValueError(f"Not a replacement work folder: {work}")
    if not _owned(work, run):
        raise ValueError(f"{work.name} has no ownership marker of this run")
    refuse_links(work)
    for item in sorted(work.iterdir()):
        if item.name != WORK_MARKER:
            if item.is_dir():
                shutil.rmtree(item)
            else:
                item.unlink()
    (work / WORK_MARKER).unlink()
    work.rmdir()


def _sweep_work(run, *, settled=False):
    """AW-11: remove leftover work folders of this run; the caller holds the run lock.

    Only direct children of run/transaction-work named by WORK_NAME, real folders (no link or reparse
    point at them or anywhere inside), carrying this run's ownership marker for their own name, are ever
    deleted, and only when no journal can still need them: a folder holding nothing but a staged
    candidate (a stage cut short) is never needed, so it is removed at every begin, stage and recover;
    any other (manual_replace's `prior`, recover's `restored`/`quarantined`) only once recover has
    verified the rolled-back state (`settled`). Anything else is kept and returned as a typed
    `workspace_kept` notice; nothing outside run/transaction-work (AddOns, the profile, the rollback
    snapshot) is touched, and an error keeps the folder rather than deleting part of something unproven.
    """
    notices = []
    root = run / WORK
    try:
        assert_local_path(root)
        if not root.exists():
            return notices
        if is_link(root) or not root.is_dir():
            raise ValueError("the work folder is a link or not a folder")
        names = sorted(entry.name for entry in os.scandir(root))
    except (OSError, ValueError, StewardError) as error:
        return [{"issue_kind": "workspace_kept", "workspace": WORK, "reason": f"Kitguide left {WORK} in place: {error}."}]
    for name in names:
        work = root / name
        try:
            if not WORK_NAME.fullmatch(name):
                raise ValueError("its name is not a replacement work folder's")
            if is_link(work) or not work.is_dir():
                raise ValueError("it is a link or not a folder")
            if not _owned(work, run):
                raise ValueError("it has no ownership marker of this run")
            if not settled and {item.name for item in work.iterdir()} - {WORK_MARKER, CANDIDATE}:
                continue  # Holds a transaction's folders: kept until recover has verified the rollback.
            _discard_work(run, work)
        except (OSError, ValueError, StewardError) as error:
            notices.append({"issue_kind": "workspace_kept", "workspace": f"{WORK}/{name}",
                            "reason": f"Kitguide left {WORK}/{name} in place: {error}."})
    return notices


def _with_notices(result, notices):
    return result | {"work_kept": notices} if notices else result


def _compare(root, expected):
    for folder, files in expected.items():
        if _tree(root / folder) != files:
            raise ValueError(f"Installed files differ from the exact replacement archive: {folder}")


def _require_absent(addons, folders):
    if folders:
        present = {folder.name.casefold() for folder in addons.iterdir()}
        if any(folder.casefold() in present for folder in folders):
            raise ValueError("An excluded or unused replacement folder already exists.")


def verify_archive_tree(run_dir, archive, folders, *, archive_sha256, omitted_folders=(), large_tocs=(), patches=()):
    """Read back the requested trees against the publisher ZIP without extraction."""
    _, addons = _layout(run_dir)
    folders = _folders(folders)
    omitted = _folders(omitted_folders)
    _require_absent(addons, omitted)
    with _reviewed_zip(archive, folders, omitted, archive_sha256, large_tocs) as (bundle, wrapper):
        expected = _member_tree(bundle, wrapper, folders)
        if patches:
            from package_patches import patched_tree
            patched_tree(bundle, wrapper, expected, patches)
    _compare(addons, expected)
    return expected


def _stage(run, archive, folders, omitted, archive_sha256, large_tocs):
    # AW-11: a candidate an earlier stage left (cut short before its own cleanup) frees its bytes first.
    _sweep_work(run)
    with _reviewed_zip(archive, folders, omitted, archive_sha256, large_tocs) as (bundle, wrapper):
        # AW-11: the reviewed members' expanded bytes must fit on the work volume (the shared space ledger,
        # a typed `low_space` StewardError) before the candidate work directory is created; the bytes are
        # held in the ledger while they are written and released afterwards, however staging ends.
        expanded = sum(member.file_size for member, _ in _selected_members(bundle, wrapper, set(folders)))
        with reserve(run / WORK, expanded, "replacement fixture staging") as held:
            work = _work(run)
            candidate = work / CANDIDATE
            try:
                expected = _member_tree(bundle, wrapper, folders, candidate, held)
                _compare(candidate, expected)
            except BaseException:
                # A lying size, low space, an interrupted copy or any other failure: the partial candidate
                # is removed before the error propagates (still reserved while it is deleted).
                try:
                    _discard_work(run, work)
                except (OSError, ValueError, StewardError):
                    pass  # Marked: the next begin, stage or recover removes it.
                raise
    return work, candidate, expected


def seed_manual(run_dir, archive, folders, *, archive_sha256, omitted_folders=(), large_tocs=()):
    """Create baseline fixture folders from an exact prior publisher ZIP."""
    run, addons = _layout(run_dir)
    folders = _folders(folders)
    omitted = _folders(omitted_folders)
    with _lock(run):
        assert_local_path(run / JOURNAL)
        if (run / JOURNAL).exists():
            raise ValueError("Baseline seeding requires no transaction.")
        _require_absent(addons, (*folders, *omitted))
        work, candidate, expected = _stage(run, archive, folders, omitted, archive_sha256, large_tocs)
        for folder in folders:
            move_directory(candidate / folder, addons / folder)
        _compare(addons, expected)
        _discard_work(run, work)  # Only its marker and the emptied candidate are left.
        return expected


def manual_replace(run_dir, archive, folders, *, archive_sha256, omitted_folders=(), large_tocs=(), checkpoint=None):
    """Replace one manually owned package inside a prepared fixture transaction."""
    run, addons = _layout(run_dir)
    folders = _folders(folders)
    omitted = _folders(omitted_folders)
    with _lock(run):
        journal = _state(run)
        if (not folders or journal["state"] != "prepared" or
                not set(folders) <= journal["folders"].keys() or set(omitted) & journal["folders"].keys()):
            raise ValueError("Manual replacement is outside the prepared folder scope.")
        _require_absent(addons, omitted)
        for folder in folders:
            if _optional_tree_fingerprint(addons / folder) != journal["folders"][folder]:
                raise ValueError(f"Fixture folder changed since the transaction began: {folder}")
        work, candidate, expected = _stage(run, archive, folders, omitted, archive_sha256, large_tocs)
        prior = work / "prior"
        prior.mkdir()
        for index, folder in enumerate(folders):
            if journal["folders"][folder] is not None:
                move_directory(addons / folder, prior / folder)
            if index == 0 and checkpoint:
                checkpoint("after_first_removal")
            move_directory(candidate / folder, addons / folder)
            if index == 0 and checkpoint:
                checkpoint("after_first_placement")
        _compare(addons, expected)
        _require_absent(addons, omitted)
        return expected


def _restore(source, target, work, checkpoint=None):
    assert_local_path(source)
    assert_local_path(target)
    restored = work / "restored" / target.name
    quarantined = work / "quarantined" / target.name
    if source.exists():
        shutil.copytree(source, restored, symlinks=True)
    if target.exists():
        # Reject linked content before moving a directory into quarantine.
        walk_files(target)
        quarantined.parent.mkdir(parents=True, exist_ok=True)
        move_directory(target, quarantined)
        if checkpoint:
            checkpoint("after_restore_removal")
    if restored.exists():
        move_directory(restored, target)


def recover(run_dir, *, checkpoint=None):
    """Restore the checked baseline and resume safely if a prior recovery stopped."""
    run, addons = _layout(run_dir)
    with _lock(run):
        journal = _state(run)
        _sweep_work(run)  # A candidate a cut-short stage left; reported by the settled sweep below if kept.
        rollback = run / "rollback"
        pending = []
        for folder, expected in journal["folders"].items():
            source, target = rollback / "addons" / folder, addons / folder
            if _optional_tree_fingerprint(source) != expected:
                raise ValueError(f"Rollback snapshot changed: {folder}")
            assert_local_path(target)
            if _optional_tree_fingerprint(target) != expected:
                pending.append((source, target))
        profile = run / PROFILE
        expected_profile = journal["profile"]
        restore_profile = False
        if expected_profile is not None:
            if _profile_state(rollback / "profile", addons) != expected_profile:
                raise ValueError("Rollback profile snapshot changed.")
            assert_local_path(profile)
            restore_profile = not profile.exists() or _profile_state(profile, addons, recovering=True) != expected_profile
        if journal["state"] == "rolled_back" and (pending or restore_profile):
            raise ValueError("Verified rolled-back folders or manager profile have since changed.")
        journal = _set_state(run, journal, "recovering") if journal["state"] != "rolled_back" else journal
        if pending:
            work = _work(run)
            for source, target in pending:
                _restore(source, target, work, checkpoint)
        if checkpoint and journal["state"] == "recovering":
            checkpoint("after_addons_restore")
        if expected_profile is not None:
            if restore_profile:
                _restore(rollback / "profile", profile, _work(run), checkpoint)
            if _profile_state(profile, addons) != expected_profile:
                raise ValueError("Manager profile rollback verification failed.")
        for folder, expected in journal["folders"].items():
            if _optional_tree_fingerprint(addons / folder) != expected:
                raise ValueError(f"Rollback verification failed: {folder}")
        journal = journal if journal["state"] == "rolled_back" else _set_state(run, journal, "rolled_back")
        # AW-11: verified, so no work folder is needed any more; marker-proven ones are removed.
        return _with_notices(journal, _sweep_work(run, settled=True))


def commit(run_dir):
    """Record that the coordinator verified the completed fixture replacement."""
    run, _ = _layout(run_dir)
    with _lock(run):
        journal = _state(run)
        if journal["state"] != "prepared":
            raise ValueError("Only a prepared transaction may be committed.")
        return _set_state(run, journal, "committed")
