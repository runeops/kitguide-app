"""Copy the App's data folder from the old app ID's folder to the new one (KITGUIDE D-019, the app ID migration).

Tauri names the data folder after the app ID, so changing the ID would make the App look empty. This module is the
tested mover; nothing calls it yet. The rules, each pinned by tests/test_home_migration.py:

- Copy, never move: the old folder is only read, so it stays whole for rollback. Nothing is deleted anywhere.
- Crash-safe: a "started" marker goes in first, every file is copied beside its final name and renamed into place,
  and the "done" marker is written last, after every file is read back and compared by SHA-256. A crash leaves the
  old folder untouched and a started marker; running again carries on and skips files already identical.
- Idempotent and closed: every start decides, writing nothing, by one fixed order (_decide, shared with plan); the
  first rule that fires is the outcome. The disk is read through one classifier (_kind: missing, dir, file, link or
  other) and each step passes only what it names; the rest is that step's catch-all: 1 an argument that is not an
  absolute path below a root is failed; 2 root-down, the first thing on either path that is not a real folder: a
  link is refused_link, anything else above the folder, or no root, is failed; 3 one folder, or one inside the
  other, is same_folder; 4 in new, then old (skipped names and caches too, and even after done), a link is
  refused_link, else anything but a plain file or folder is conflict; 5 old not a folder is failed, new not a folder
  is conflict; 6 no old file is nothing_to_migrate; 7 the markers (MARKERS): both plain files is already_migrated
  and content is NOT compared (the engine edits its own files), a plain started marker alone resumes, none copies
  unless new holds data of its own, and everything else is conflict. A disk error (OSError) is raised before
  anything is written. Each row is pinned in tests/test_home_migration.py. Accepted limit: a UNC path to a local
  folder, or a bind mount, is not seen as the same folder (resolve() cannot unify them); the host passes two
  siblings of one parent, so it cannot produce one.
- Not copied: the lock files (they belong to a running process), the web view's profile (EBWebView), CACHES and the two
  markers, all at the top of the folder only. Empty folders are not copied.
Outcomes are returned, not raised, except an OSError from the disk, which the caller reports (the old folder is intact).
"""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import stat

from addon_files import StewardError, digest, write_json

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


# Step 7, (done, started) -> outcome (None: copy or resume). Every pair that is not listed is conflict.
MARKERS = {("missing", "missing"): None, ("missing", "file"): None, ("file", "file"): Outcome("already_migrated")}


def _unlisted(error: OSError):
    """os.walk's onerror: a folder that cannot be listed stops the run instead of being left out of the copy."""
    raise OSError(error.errno, "A folder in the data folder could not be listed.") from error


class _Special(Exception):
    """Something in a data folder that is not a plain file, a real folder or a link: for the player to look at, never copied."""


def _files(root: Path) -> list[Path]:
    """Every file under root, relative and sorted, minus SKIPPED at the top. A link anywhere, a skipped name
    or anything inside a skipped folder included, raises StewardError; else anything that is not a plain file or a
    real folder raises _Special (the catch-all); a folder that cannot be listed raises OSError."""
    found, special = [], False
    for base, folders, names in os.walk(root, onerror=_unlisted):
        base = Path(base)
        kinds = {_kind(base / name) for name in folders + names}  # every entry, before SKIPPED is left out
        if "link" in kinds:
            raise StewardError("A link in the data folder.")
        special = special or not kinds <= {"file", "dir"}  # raised after the walk: a link in a later folder wins
        rel = base.relative_to(root)
        if not rel.parts:
            found += [Path(name) for name in names if name not in SKIPPED]
        elif rel.parts[0] not in SKIPPED:  # a skipped folder (EBWebView, CACHES) is walked for links only, never copied
            found += [rel / name for name in names]
    if special:
        raise _Special("A special file in the data folder.")
    return sorted(found)


def _kind(path: Path) -> str:
    """The one classifier: missing, dir (a real folder), file (a plain file), link (a link or reparse point) or other
    (the catch-all: a pipe, device, socket, anything else). Only "not found" is missing; any other error is raised."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return "missing"
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return "link"
    return "dir" if stat.S_ISDIR(info.st_mode) else "file" if stat.S_ISREG(info.st_mode) else "other"


def _path(arg) -> Path | None:
    """Step 1: the argument as an absolute path below a root, or None (not a str or path object, blank, a NUL,
    relative (blank text is too), a root itself, or a \\\\?\\ path, which resolve() would not respell)."""
    try:
        text = os.fspath(arg)
    except TypeError:
        return None
    if not (isinstance(text, str) and "\0" not in text and Path(text).is_absolute() and "?" not in Path(text).anchor):
        return None
    path = Path(os.path.abspath(text))
    return None if path == path.parent else path


def _chain(path: Path) -> tuple[str, Path]:
    """Step 2, root-down: the kind of the first component that is not a real folder, and that component ("dir" and the
    path when all are). A component is looked at only below real folders: nothing is read through a link or a file."""
    for part in (*reversed(path.parents), path):
        if (kind := _kind(part)) != "dir":
            return kind, part
    return "dir", path


def _same(old: Path, new: Path, rel: Path) -> bool:
    target = new / rel
    return target.is_file() and digest(target) == digest(old / rel)


def _overlap(old: Path, new: Path) -> bool:
    """One folder, or one inside the other. Links are already refused, so resolve() only respells (8.3 names)."""
    old, new = old.resolve(), new.resolve()
    return old == new or old in new.parents or new in old.parents


def _decide(old, new):
    """The closed table, writing nothing: (the first rule that fires, or None to copy or resume, old, new, sources, started)."""
    stop = lambda status: (Outcome(status), old, new, [], "")
    old, new = _path(old), _path(new)
    if not (old and new):  # step 1
        return stop("failed")
    leaf, files = {}, {}
    for path in (old, new):  # step 2
        leaf[path], part = _chain(path)
        if leaf[path] == "link":
            return stop("refused_link")
        if part != path and (leaf[path] != "missing" or part == part.parent):  # under a non-folder, or no root at all
            return stop("failed")
    if _overlap(old, new):  # step 3
        return stop("same_folder")
    try:
        for path in (new, old):  # step 4, on every run: catches a link planted after a crash or after done
            files[path] = _files(path) if leaf[path] == "dir" else []
    except StewardError:
        return stop("refused_link")
    except _Special:
        return stop("conflict")
    if leaf[old] not in ("dir", "missing"):  # step 5: a misconfigured path must not hide as nothing_to_migrate
        return stop("failed")
    if leaf[new] not in ("dir", "missing"):
        return stop("conflict")
    if not files[old]:  # step 6, whatever the markers say
        return stop("nothing_to_migrate")
    done, started = _kind(new / DONE), _kind(new / STARTED)  # step 7, the only place a marker is read; new is a real folder or missing
    outcome = MARKERS.get((done, started), Outcome("conflict"))
    if files[new] and started == "missing":  # the new folder's own data is never merged into
        outcome = Outcome("conflict")
    return outcome, old, new, files[old], started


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
