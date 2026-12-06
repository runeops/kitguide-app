"""Public release notes and optional, read-only Codex digests, separate from install decisions."""
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from urllib.parse import urlsplit

from harness_state import canonical_json, file_lock, read_json, write_json_atomic

LIMIT = 12000


def public_url(value):
    if not isinstance(value, str) or len(value) > 2048:
        return None
    try:
        url = urlsplit(value)
        if (url.scheme == "https" and url.hostname in {"github.com", "www.curseforge.com"}
                and not url.username and not url.password and url.port in (None, 443)):
            return value
    except ValueError:
        pass
    return None


def release_notes(record, check):
    channel = check.get("channels", {}).get("stable", {})
    exact = channel.get("file_id") == check.get("available_file_id") and channel.get("file_id") is not None
    notes = (check.get("changelog_notes") or (channel.get("notes") if exact else "")) or ""
    link = public_url(check.get("publisher_file_url"))
    if not link:
        saved = record.get("installed_changelog") or {}
        if saved.get("version") == record.get("version"):
            return saved
        link = public_url(record.get("publisher_file_url"))
    notes = notes if isinstance(notes, str) else ""
    return {"url": link, "version": check.get("available_version") or record.get("version"),
            "notes": notes[:LIMIT], "truncated": len(notes) >= LIMIT,
            "status": "available" if notes.strip() else "not_captured" if link else "not_found"}


def bundle(snapshot, keys):
    packages = {p["key"]: p for p in snapshot["packages"]}
    if not keys or len(keys) != len(set(keys)) or any(k not in packages for k in keys):
        raise ValueError("Choose the exact addons whose changes you want to read.")
    entries = [{"key": k, "name": packages[k]["name"], "from_version": packages[k]["installed_version"],
                "to_version": packages[k]["changelog"]["version"], **packages[k]["changelog"]} for k in sorted(keys)]
    result = {"schema_version": 1, "entries": entries}
    return result | {"id": sha256(canonical_json(result)).hexdigest()}


def save_bundle(root, value):
    folder = root / "reports/update-changelogs"
    path = folder / "bundles" / f"{value['id']}.json"
    if path.exists():
        if read_json(path) != value:
            raise ValueError("The saved changelog compilation no longer matches its fingerprint.")
    else:
        write_json_atomic(path, value)
    return value["id"]


def load_bundle(root, identity):
    if not re.fullmatch(r"[a-f0-9]{64}", identity):
        raise ValueError("Invalid saved changelog compilation")
    value = read_json(root / "reports/update-changelogs/bundles" / f"{identity}.json")
    if value["id"] != identity or sha256(canonical_json({k: v for k, v in value.items() if k != "id"})).hexdigest() != identity:
        raise ValueError("Saved changelog fingerprint changed")
    return value


def record_result(root, identity, status):
    folder = root / "reports/update-changelogs"
    with file_lock(folder / "history.lock", timeout_seconds=5):
        path = folder / "history.json"
        history = read_json(path) if path.exists() else []
        history = [item for item in history if item["id"] != identity]
        history.insert(0, {"id": identity, "status": status, "at": datetime.now(timezone.utc).isoformat()})
        write_json_atomic(path, history[:100])


def history(root):
    path = root / "reports/update-changelogs/history.json"
    return read_json(path) if path.is_file() else []


def digest_path(root, identity):
    return root / "reports/update-changelogs/digests" / f"{identity}.json"


def summarize(root, value, progress):
    """Only public note fields leave the computer, and only on the user's model button."""
    saved = digest_path(root, value["id"])
    from public_changelogs import READER_VERSION
    if saved.is_file():
        previous = read_json(saved)
        if (previous.get("reader_version") == READER_VERSION and
                not any(e.get("linked_notes", {}).get("status") == "unavailable"
                        for e in previous.get("entries", []))):
            return 200, previous
    from public_summary import generate
    status, summary = generate(value["entries"], root / "staging-during-play/summary-scratch", progress)
    if status != 200:
        return status, summary
    text = summary["summary"]
    result = {**summary, "id": value["id"], "summary": text, "generated_at": datetime.now(timezone.utc).isoformat(),
              "basis": "Optional model summary of saved public publisher notes; not installation evidence."}
    write_json_atomic(saved, result)
    return 200, result
