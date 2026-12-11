"""Copy the App's data folder from the old app ID's folder to the new one (KITGUIDE D-019, the app ID migration).

Tauri names the data folder after the app ID, so changing the ID would make the App look empty. This module is the
tested mover; nothing calls it yet. The rules, each pinned by tests/test_home_migration.py:

- Copy, never move: the old folder is only read, so it stays whole for rollback. Nothing is deleted anywhere.
- Crash-safe: a "started" marker goes in first, every file is copied beside its final name and renamed into place,
  and the "done" marker is written last, after every file is read back and compared by SHA-256. A crash leaves the
  old folder untouched and a started marker; running again carries on and skips files already identical.
- Idempotent and closed: every start decides, writing nothing, by one fixed order (_decide, shared with plan), and the
  first refusal that fires is the outcome: a blank, relative, non-path or under-a-file argument is failed; a link or reparse point
  above either folder is refused_link; one folder (resolved paths, one inside the other too) is same_folder; a link
  in either folder, skipped names and caches included, is refused_link, even on a rerun and even after done; else a
  special file there (pipe, device, socket) is conflict, new first; old not a folder is failed; no old file is nothing_to_migrate;
  then the two markers (each missing, a plain file, a folder or other): both plain files is already_migrated and the
  files' content is NOT compared (the engine edits its own files after done); a marker that is not a plain file, a
  done marker without a plain started marker, a plain file at the new folder's place, or data of the new folder's
  own without a started marker is conflict; otherwise the copy runs or resumes. A folder that cannot be listed raises
  OSError before anything is written, never a short copy. The table is pinned row by row in tests/test_home_migration.py.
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
    """status: migrated, already_migrated, nothing_to_migrate, conflict, same_folder, refused_link, verify_failed or failed (a bad path).
    files (migrated, verify_failed): the old folder's file count, each copied now or already identical."""
    status: str
    files: int = 0


def _unlisted(error: OSError):
    """os.walk's onerror: a folder that cannot be listed stops the run instead of being left out of the copy."""
    raise OSError(error.errno, "A folder in the data folder could not be listed.") from error


class _Special(Exception):
    """A named pipe, device or socket in a data folder (rows P1-P4): a state the player has to look at, never copied."""


def _files(root: Path) -> list[Path]:
    """Every file under root, relative and sorted, minus SKIPPED at the top. A link anywhere, a skipped name
    or anything inside a skipped folder included, raises StewardError; else a special file anywhere raises _Special;
    a folder that cannot be listed raises OSError."""
    found, special = [], False
    for base, folders, names in os.walk(root, onerror=_unlisted):
        base = Path(base)
        if any(is_link(base / name) for name in folders + names):  # before SKIPPED is left out
            raise StewardError("A link in the data folder.")
        special = special or any(_kind(base / name) != "file" for name in names)  # raised after the walk: a link wins (P5)
        rel = base.relative_to(root)
        if not rel.parts:
            found += [Path(name) for name in names if name not in SKIPPED]
        elif rel.parts[0] not in SKIPPED:  # a skipped folder (EBWebView, CACHES) is walked for links only, never copied
            found += [rel / name for name in names]
    if special:
        raise _Special("A special file in the data folder.")
    return sorted(found)


def _kind(path: Path) -> str:
    """What sits at a marker's place: missing, file (a plain file), dir, or other (a link, a reparse point, anything else)."""
    try:
        mode = path.lstat().st_mode
    except (FileNotFoundError, NotADirectoryError):
        return "missing"
    if is_link(path):
        return "other"
    return "file" if stat.S_ISREG(mode) else "dir" if stat.S_ISDIR(mode) else "other"


def _valid(path) -> bool:
    """A real absolute path: a str or path object, not blank, no NUL, never "" (the current folder), and the nearest
    ancestor that exists is a folder (or a link, which step 2 refuses): under a file, or no ancestor at all, Windows
    would report the folder missing, so a misconfigured old would pass as nothing_to_migrate (rows X1, X1b)."""
    try:
        text = os.fspath(path)
    except TypeError:
        return False
    if not (isinstance(text, str) and text.strip() and "\0" not in text and Path(text).is_absolute()):
        return False
    above = next((p for p in Path(os.path.abspath(text)).parents if _kind(p) != "missing"), None)
    return above is not None and (_kind(above) == "dir" or is_link(above))


def _same(old: Path, new: Path, rel: Path) -> bool:
    target = new / rel
    return target.is_file() and digest(target) == digest(old / rel)


def _overlap(old: Path, new: Path) -> bool:
    """One folder, or one inside the other. Links are already refused, so resolve() only respells (8.3 names)."""
    old, new = old.resolve(), new.resolve()
    return old == new or old in new.parents or new in old.parents


def _decide(old, new):
    """Step 1 of the mover, writing nothing: (outcome, old, new, sources, started). outcome is the first refusal that
    fires, in this order (the closed table is pinned row by row in tests/test_home_migration.py), or None when a copy
    would run or resume."""
    if not (_valid(old) and _valid(new)):
        return Outcome("failed"), old, new, [], "missing"
    try:
        old, new = safe_path(old), safe_path(new)
        if _overlap(old, new):
            return Outcome("same_folder"), old, new, [], "missing"
        own = _files(new) if new.is_dir() else []  # every run: catches a link planted after a crash or after done
        sources = _files(old) if old.is_dir() else []
        if old.exists() and not old.is_dir():  # a file (or pipe) where the old data folder should be: a misconfigured path
            return Outcome("failed"), old, new, [], "missing"
    except StewardError:
        return Outcome("refused_link"), old, new, [], "missing"
    except _Special:  # rows P1-P4, even over a done marker
        return Outcome("conflict"), old, new, [], "missing"
    done, started = _kind(new / DONE), _kind(new / STARTED)
    if not sources:  # no old files is nothing to move, whatever the markers say
        return Outcome("nothing_to_migrate"), old, new, sources, started
    if done == started == "file":  # the engine edits its own files after done, so their content is never compared
        return Outcome("already_migrated"), old, new, sources, started
    if done != "missing" or started in ("dir", "other") or (new.exists() and not new.is_dir()) or (own and started == "missing"):
        return Outcome("conflict"), old, new, sources, started  # a marker that is not a plain file, done without started, or the new folder's own data
    return None, old, new, sources, started


def plan(old: str | Path, new: str | Path) -> Outcome | None:
    """The outcome migrate_home would return without copying, or None when it would copy. Writes nothing and takes no
    lock: a caller that must hold the old folder's lock for the copy asks this first, so a refusal never waits on a lock."""
    return _decide(old, new)[0]


def migrate_home(old: str | Path, new: str | Path, copy=shutil.copy2) -> Outcome:
    """Copy `old` into `new` as described above. `copy` is only a seam for the crash tests."""
    outcome, old, new, sources, started = _decide(old, new)
    if outcome:
        return outcome
    record = {"schema": 1, "from": OLD_APP_ID, "files": len(sources)}
    # 2. Mark the new folder as ours.
    if started == "missing":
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
