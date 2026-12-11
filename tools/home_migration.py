"""Copy the App's data folder from the old app ID's folder to the new one (KITGUIDE D-019, the app ID migration).

Tauri names the data folder after the app ID, so changing the ID would make the App look empty. This module is the
tested mover; the engine bridge calls it before it starts (desktop_bridge.move_old_home). The rules, each pinned by tests/test_home_migration.py:

- Copy, never move: the old folder is only read, so it stays whole for rollback. Nothing is deleted anywhere.
- Crash-safe: a "started" marker goes in first, every file is copied beside its final name and renamed into place,
  and the "done" marker is written last, after every file is read back and compared by SHA-256. A crash leaves the
  old folder untouched and a started marker; running again carries on and skips files already identical.
- Idempotent: once the done marker (a plain file, never a link) is there and the new folder still holds every old
  file unchanged, nothing is written; if it does not, HomeMismatch is raised and nothing is touched. An old folder
  with no file to copy is nothing_to_migrate, done marker or not. A new folder (or a plain file at its place) that
  holds data of its own but no started marker is never merged into (conflict). A link or reparse point in either
  folder (a skipped name or inside EBWebView too), or above either one, refuses the whole copy, even on a rerun. A folder that cannot be listed raises OSError before anything is written, never a short copy.
- Not copied: the lock files (they belong to a running process), the web view's profile (EBWebView), the caches
  and scratch folders the engine rebuilds (CACHES) and the two markers, all at the top of the folder only. Empty
  folders are not copied.
Outcomes are returned, not raised, except an OSError from the disk, which the caller reports (the old folder is intact).
"""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import stat

from addon_files import StewardError, digest, is_link, safe_path, write_json

OLD_APP_ID = "io.addonwell.desktop"
STARTED, DONE = "home-migration-started.json", "home-migration-done.json"
CACHES = ("staging", "workflow", "ai-scratch", "publisher-scratch", "summary-scratch")  # downloads and scratch, all rebuilt
SKIPPED = frozenset({"writer.lock", "update-job.lock", "guild-sharing.lock", "EBWebView", *CACHES, STARTED, DONE})


@dataclass(frozen=True)
class Outcome:
    """status: migrated, already_migrated, nothing_to_migrate, conflict, same_folder, refused_link or verify_failed.
    files (migrated, verify_failed): the old folder's file count, each copied now or already identical."""
    status: str
    files: int = 0


class HomeMismatch(StewardError):
    """The done marker is there, but the new folder no longer holds the old folder's files. Nothing was changed."""


def _unlisted(error: OSError):
    """os.walk's onerror: a folder that cannot be listed stops the run instead of being left out of the copy."""
    raise OSError(error.errno, "A folder in the data folder could not be listed.") from error


def _files(root: Path) -> list[Path]:
    """Every file under root, relative and sorted, minus SKIPPED at the top. A link anywhere, a skipped name
    or anything inside a skipped folder included, raises StewardError; a folder that cannot be listed raises OSError."""
    found = []
    for base, folders, names in os.walk(root, onerror=_unlisted):
        base = Path(base)
        if any(is_link(base / name) for name in folders + names):  # before SKIPPED is left out
            raise StewardError("A link in the data folder.")
        rel = base.relative_to(root)
        if not rel.parts:
            found += [Path(name) for name in names if name not in SKIPPED]
        elif rel.parts[0] not in SKIPPED:  # a skipped folder (EBWebView, CACHES) is walked for links only, never copied
            found += [rel / name for name in names]
    return sorted(found)


def _marker(path: Path) -> bool:
    """A marker counts only as a regular file of its own: never through a link or reparse point."""
    try:
        return stat.S_ISREG(path.lstat().st_mode) and not is_link(path)
    except (FileNotFoundError, NotADirectoryError):
        return False


def _same(old: Path, new: Path, rel: Path) -> bool:
    target = new / rel
    return target.is_file() and digest(target) == digest(old / rel)


def _overlap(old: Path, new: Path) -> bool:
    """One folder, or one inside the other. Links are already refused, so resolve() only respells (8.3 names)."""
    old, new = old.resolve(), new.resolve()
    return old == new or old in new.parents or new in old.parents


def precheck(old: str | Path, new: str | Path) -> Outcome | None:
    """migrate_home's refusals, writing and comparing nothing, for a caller that trusts a plain done marker over the
    content (the engine edits its own files): same_folder, then refused_link (a link in or above either folder, skipped
    names included), then conflict for a done marker that is not a plain file, already_migrated for a plain one, else
    None. OSError for a folder that cannot be listed."""
    try:
        old, new = safe_path(old), safe_path(new)
        if _overlap(old, new):
            return Outcome("same_folder")
        for root in (old, new):
            if root.is_dir():
                _files(root)
    except StewardError:
        return Outcome("refused_link")
    if _marker(new / DONE):
        return Outcome("already_migrated")
    return Outcome("conflict") if os.path.lexists(new / DONE) else None


def migrate_home(old: str | Path, new: str | Path, copy=shutil.copy2) -> Outcome:
    """Copy `old` into `new` as described above. `copy` is only a seam for the crash tests."""
    # 1. Decide, writing nothing.
    try:
        old, new = safe_path(old), safe_path(new)
        if _overlap(old, new):
            return Outcome("same_folder")
        done = _marker(new / DONE)
        sources = _files(old) if old.is_dir() else []
        own = _files(new) if new.is_dir() else []  # every run: catches a link planted after a crash or done
    except StewardError:
        return Outcome("refused_link")
    if not sources:  # before the done marker: no old files is never "already migrated" (all() of nothing is True)
        return Outcome("nothing_to_migrate")
    if done:  # only over a copy that still holds every old file; anything else is loud and touches nothing
        if all(_same(old, new, rel) for rel in sources):
            return Outcome("already_migrated")
        raise HomeMismatch("The done marker is there, but the new data folder does not match the old one.")
    started = _marker(new / STARTED)
    if (new.exists() and not new.is_dir()) or (own and not started):
        return Outcome("conflict")
    record = {"schema": 1, "from": OLD_APP_ID, "files": len(sources)}
    # 2. Mark the new folder as ours.
    if not started:
        write_json(new / STARTED, record)
    # 3. Copy what is missing or different, through `<name>.part`, so a final name never holds a half file.
    for rel in sources:
        if _same(old, new, rel):
            continue
        target = new / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        part = target.with_name(target.name + ".part")
        copy(old / rel, part)
        os.replace(part, target)
    # 4. Read every file back.
    if not all(_same(old, new, rel) for rel in sources):
        return Outcome("verify_failed", len(sources))
    # 5. Done, last.
    write_json(new / DONE, record)
    return Outcome("migrated", len(sources))
