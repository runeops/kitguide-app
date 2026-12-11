"""Copy the App's data folder from the old app ID's folder to the new one (KITGUIDE D-019, the app ID migration).

Tauri names the data folder after the app ID, so changing the ID would make the App look empty. This module is the
tested mover; nothing calls it yet. The rules, each pinned by tests/test_home_migration.py:

- Copy, never move: the old folder is only read, so it stays whole for rollback. Nothing is deleted anywhere.
- Crash-safe: a "started" marker goes in first, every file is copied beside its final name and renamed into place,
  and the "done" marker is written last, after every file is read back and compared by SHA-256. A crash leaves the
  old folder untouched and a started marker; running again carries on and skips files already identical.
- Idempotent: once the done marker is there, nothing happens. A new folder (or a plain file at its place) that holds
  data of its own but no started marker is never merged into (conflict). A link or reparse point in either folder,
  or above either one, refuses the whole copy, even on a rerun.
- Not copied: the lock files (they belong to a running process), the web view's profile (EBWebView) and the two
  markers, all at the top of the folder only. Empty folders are not copied.
Outcomes are returned, not raised, except an OSError from the disk, which the caller reports (the old folder is intact).
"""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import shutil

from addon_files import StewardError, digest, is_link, safe_path, write_json

OLD_APP_ID = "io.addonwell.desktop"
STARTED, DONE = "home-migration-started.json", "home-migration-done.json"
SKIPPED = frozenset({"writer.lock", "update-job.lock", "guild-sharing.lock", "EBWebView", STARTED, DONE})


@dataclass(frozen=True)
class Outcome:
    """status: migrated, already_migrated, nothing_to_migrate, conflict, same_folder, refused_link or verify_failed.
    files (migrated, verify_failed): the old folder's file count, each copied now or already identical."""
    status: str
    files: int = 0


def _files(root: Path) -> list[Path]:
    """Every file under root, relative and sorted, minus SKIPPED at the top. A link anywhere raises StewardError."""
    found = []
    for base, folders, names in os.walk(root):
        top = Path(base) == root
        if top:
            folders[:] = [name for name in folders if name not in SKIPPED]
        for name in folders + names:
            if is_link(Path(base) / name):
                raise StewardError("A link in the data folder.")
        found += [Path(base).relative_to(root) / name for name in names if not (top and name in SKIPPED)]
    return sorted(found)


def _overlap(old: Path, new: Path) -> bool:
    """One folder, or one inside the other. Links are already refused, so resolve() only respells (8.3 names)."""
    old, new = old.resolve(), new.resolve()
    return old == new or old in new.parents or new in old.parents


def migrate_home(old: str | Path, new: str | Path, copy=shutil.copy2) -> Outcome:
    """Copy `old` into `new` as described above. `copy` is only a seam for the crash tests."""
    # 1. Decide, writing nothing.
    try:
        old, new = safe_path(old), safe_path(new)
        if _overlap(old, new):
            return Outcome("same_folder")
        if (new / DONE).is_file():
            return Outcome("already_migrated")
        sources = _files(old) if old.is_dir() else []
        own = _files(new) if sources and new.is_dir() else []  # every run: catches a link planted after a crash
    except StewardError:
        return Outcome("refused_link")
    if not sources:
        return Outcome("nothing_to_migrate")
    started = (new / STARTED).is_file()
    if (new.exists() and not new.is_dir()) or (own and not started):
        return Outcome("conflict")
    record = {"schema": 1, "from": OLD_APP_ID, "files": len(sources)}
    # 2. Mark the new folder as ours.
    if not started:
        write_json(new / STARTED, record)
    # 3. Copy what is missing or different, through `<name>.part`, so a final name never holds a half file.
    for rel in sources:
        target = new / rel
        if target.is_file() and digest(target) == digest(old / rel):
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        part = target.with_name(target.name + ".part")
        copy(old / rel, part)
        os.replace(part, target)
    # 4. Read every file back.
    if any(not (new / rel).is_file() or digest(new / rel) != digest(old / rel) for rel in sources):
        return Outcome("verify_failed", len(sources))
    # 5. Done, last.
    write_json(new / DONE, record)
    return Outcome("migrated", len(sources))
