"""Fresh, read-only gate for a named Forever filesystem mutation.

This module does not grant permission to install. Every live mutation adapter
must call it while holding the sole live-writer lock immediately before work.
"""

from __future__ import annotations

import json
import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess

from addon_files import StewardError, canonical_path, location_keys, process_matches, process_path_keys


# The game and competing addon managers block live writes. Battle.net, its Agent and Helper
# do not touch Interface\AddOns and may stay open.
PROCESS_NAMES = {"wow.exe", "wow-64.exe", "wowclassic.exe", "wowclassic-64.exe",
                 "instawow.exe", "curseforge.exe", "wowup.exe", "wowup-cf.exe"}
UPDATER_PATH_PARTS = {"instawow", "curseforge", "wowup"}


def gate_keys(root: Path, executable: Path) -> tuple[set[str], set[str]]:
    """KG-01c: every spelling of the recorded executable and game root (as recorded and canonical)."""
    return location_keys(executable), location_keys(root)


def blocks_live_writes(process: dict, root: Path, executable: Path, *, keys=None) -> bool:
    name = (process.get("Name") or "").casefold()
    path = process.get("ExecutablePath")
    if name in PROCESS_NAMES:
        return True
    if not path:
        # Named game and updater processes were blocked above, path or not. An unreported path (other
        # sessions, protected system processes) is not evidence of a process under the game root.
        return False
    # KG-01c: compare in every spelling, so an 8.3 root, executable or ExecutablePath cannot miss a process;
    # an ExecutablePath Windows cannot expand is located by its nearest ancestor that opens, and blocks (fail
    # closed) when it may be a short alias (`~`) or nothing on it opens (addon_files.process_path_keys).
    files, roots = keys or gate_keys(root, executable)
    if process_matches(path, files=files, roots=roots):
        return True
    spellings = process_path_keys(path)
    return spellings is None or any(set(Path(spelling).parts) & UPDATER_PATH_PARTS for spelling in spellings)


def supervised_placement_matches(session: dict, package: dict) -> bool:
    approval = session.get("supervised_placement") or {}
    return bool(
        approval.get("status") == "approved"
        and approval.get("target_build") == session["target"]["build"]
        and package.get("reason")
        and approval.get("activation_gate") == package["reason"]
        and all(package.get(field) and approval.get(field) == package[field]
                for field in ("key", "version", "archive_sha256"))
    )


def _powershell(script: str, *, environment: dict[str, str] | None = None) -> str:
    env = os.environ.copy()
    env.update(environment or {})
    result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                            capture_output=True, text=True, timeout=30, check=False, env=env)
    if result.returncode:
        raise RuntimeError(f"Windows process/build probe failed: {result.stderr.strip()[-500:]}")
    return result.stdout.strip()


def _unlinked(path: Path) -> None:
    cursor = path
    while True:
        if not cursor.exists():
            raise RuntimeError(f"Live path unavailable: {cursor}")
        attributes = getattr(cursor.stat(follow_symlinks=False), "st_file_attributes", 0)
        if cursor.is_symlink() or attributes & 0x400:  # FILE_ATTRIBUTE_REPARSE_POINT
            raise RuntimeError(f"Live path crosses a link or junction: {cursor}")
        if cursor.parent == cursor:
            break
        cursor = cursor.parent


def _live_path(value) -> Path:
    """KG-01c: a recorded live path in its canonical spelling. Links are refused on the recorded spelling first
    (_unlinked, then canonical_path's own walk), never resolved through."""
    _unlinked(Path(value))
    try:
        return canonical_path(value)
    except StewardError as error:
        raise RuntimeError(str(error)) from error


def _same_live_path(recorded, current: Path) -> bool:
    """KG-01c: whether a path recorded by another writer (snapshot sources, instawow addon_dir) is `current` in
    any spelling. Missing, relative, traversing or linked records never match."""
    if not isinstance(recorded, str) or not recorded:
        return False
    try:
        return os.path.normcase(canonical_path(recorded)) == os.path.normcase(canonical_path(current))
    except StewardError:
        return False


def verify_recovery_snapshot(receipt: Path, addons: Path) -> dict:
    _unlinked(receipt)
    snapshot = json.loads(receipt.read_text(encoding="utf-8"))
    if snapshot.get("status") != "verified" or not _same_live_path(snapshot.get("sources", {}).get("AddOns"), addons):
        raise RuntimeError("Recovery snapshot is not verified for this AddOns target")
    count = 0
    size = 0
    for group, entries in snapshot.get("files", {}).items():
        if group not in {"AddOns", "WTF", "Manager"} or not isinstance(entries, dict):
            raise RuntimeError("Recovery snapshot has an unexpected group")
        for relative, expected in entries.items():
            parts = PurePosixPath(relative).parts
            if not parts or ".." in parts or ":" in relative or "\\" in relative:
                raise RuntimeError("Recovery snapshot contains an unsafe relative path")
            file = receipt.parent / group / Path(*parts)
            _unlinked(file)
            content = file.read_bytes()
            if len(content) != expected.get("size") or hashlib.sha256(content).hexdigest() != expected.get("sha256"):
                raise RuntimeError(f"Recovery snapshot content changed: {group}/{relative}")
            count += 1
            size += len(content)
    if count != snapshot.get("file_count") or size != snapshot.get("total_bytes"):
        raise RuntimeError("Recovery snapshot counts or sizes changed")
    return {"file_count": count, "total_bytes": size}


def check(session: dict, *, required_free_bytes: int = 1_073_741_824) -> dict:
    if session.get("hard_no_z_writes") or session.get("live_writes_paused"):
        raise RuntimeError("Session state forbids live writes")
    if session.get("compatibility_revalidation_required"):
        raise RuntimeError("Current-build compatibility revalidation is still required")
    target = session["target"]
    if target.get("product") != "wowf":
        raise RuntimeError("Recorded target is not the verified Forever layout")
    # KG-01c: the recorded fields may each use their own spelling (8.3, case); the layout is checked on their
    # canonical forms, and everything below uses those.
    root, addons, executable = (_live_path(target[key]) for key in ("game_root", "addons_path", "executable"))
    if addons != root / "Interface" / "AddOns" or executable != root / "Wow.exe":
        raise RuntimeError("Recorded target is not the verified Forever layout")
    for path in (root, addons, executable, addons / target["protected_folder"]):
        _unlinked(path)
    version = _powershell(
        "$p=$env:FOREVER_PREFLIGHT_EXE; "
        "(Get-Item -LiteralPath $p -ErrorAction Stop).VersionInfo.FileVersion",
        environment={"FOREVER_PREFLIGHT_EXE": str(executable)},
    )
    observed = re.search(r"\d+\.\d+\.\d+\.\d+", version)
    if not observed or observed.group() != target["build"]:
        raise RuntimeError(f"Forever executable build changed: {version!r}")
    profile_path = _live_path(session["manager_profile_path"])
    _unlinked(profile_path / "config.json")
    config = json.loads((profile_path / "config.json").read_text(encoding="utf-8"))
    if (config.get("profile") != session["manager_profile"] or
            not _same_live_path(config.get("addon_dir"), addons) or config.get("flavour_override") is not None):
        raise RuntimeError("instawow profile no longer targets the verified AddOns folder")
    processes_raw = _powershell(
        "@(Get-CimInstance Win32_Process -ErrorAction Stop | "
        "Select-Object Name,ExecutablePath) | ConvertTo-Json -Compress"
    )
    processes = json.loads(processes_raw) if processes_raw else []
    if isinstance(processes, dict):
        processes = [processes]
    keys = gate_keys(Path(target["game_root"]), Path(target["executable"]))  # Recorded and canonical spellings.
    active = [p for p in processes if blocks_live_writes(p, root, executable, keys=keys)]
    if active:
        names = ", ".join(f"{p.get('Name')} ({p.get('ExecutablePath') or 'path unavailable'})" for p in active)
        raise RuntimeError("Game or addon updater processes remain open: " + names)
    free = shutil.disk_usage(addons).free
    if free < required_free_bytes:
        raise RuntimeError(f"Insufficient game-drive free space: {free} < {required_free_bytes}")
    baseline = _live_path(session["backup_receipt"])
    recovery = verify_recovery_snapshot(baseline, addons)
    return {"target": str(root), "build": observed.group(), "profile": config["profile"],
            "free_bytes": free, "active_processes": [], "baseline_receipt": str(baseline),
            "recovery_snapshot": recovery,
            "fresh_backup_waived": bool(session.get("fresh_backup_waived_by_user"))}
