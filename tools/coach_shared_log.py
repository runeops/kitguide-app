"""What Kitguide shared (D-033, the consent record): one metadata line per coach prompt shared (route copy_prompt or in_app),
never the prompt, appended to <engine home>/coach-shared-log.jsonl. Links on the home, an ancestor or the file are refused; failures are fixed texts, no path."""
from datetime import datetime, timezone
import json
import os

from addon_files import LinkedPath, StewardError, is_link, safe_path

NAME, AT, WINDOW, SHOWN, LONGEST = "coach-shared-log.jsonl", "%Y-%m-%dT%H:%M:%SZ", 1048576, 50, 4096
INVALID, READ_FAILED, WRITE_FAILED = "The shared log entry isn't valid.", "The shared log couldn't be read.", "The shared log couldn't be written."
LINKED, LINKED_FOLDER = "The shared log file is a link, so Kitguide leaves it alone.", "The shared log folder is a link, so Kitguide leaves it alone."
GROUPS = ("skills", "cooldowns", "raid_readiness", "addons", "guild")
FIELDS = ("character", "groups", "sources", "guild_included", "trimmed", "bytes")
ROUTES = ("copy_prompt", "in_app")  # how the prompt left: copied by the player, or sent from the in-app chat
text = lambda value, most: type(value) is str and 0 < len(value) <= most
route = lambda value: type(value) is str and value in ROUTES

def valid(entry):
    """E2: exactly the six fields, each of its type and range; groups known, unrepeated and in GROUPS order; route optional, in ROUTES."""
    if type(entry) is not dict or set(entry) - {"route"} != set(FIELDS) or ("route" in entry and not route(entry["route"])):
        return False
    groups, sources = entry["groups"], entry["sources"]
    return (text(entry["character"], 200) and type(groups) is list and all(type(g) is str and g in GROUPS for g in groups)
            and groups == sorted(set(groups), key=GROUPS.index) and type(sources) is list and len(sources) <= 8
            and all(type(s) is dict and set(s) == {"group", "line"} and s["group"] in GROUPS and text(s["line"], 500) for s in sources)
            and type(entry["guild_included"]) is bool and type(entry["trimmed"]) is bool and type(entry["bytes"]) is int and 1 <= entry["bytes"] <= 16384)

def _path(home):
    try:
        path = safe_path(home) / NAME
    except LinkedPath:
        raise StewardError(LINKED_FOLDER) from None
    if is_link(path):
        raise StewardError(LINKED)
    return path

def append(home, entry):
    if not valid(entry):
        raise StewardError(INVALID)
    record = {"v": 1, "at": datetime.now(timezone.utc).strftime(AT), "route": entry.get("route", "copy_prompt"), **{k: entry[k] for k in FIELDS}}  # the engine stamps; no route is a copy
    try:
        line = (json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    except UnicodeEncodeError:  # a lone surrogate cannot be stored as UTF-8
        raise StewardError(INVALID) from None
    try:  # O_APPEND: earlier bytes never change; O_NOFOLLOW where the OS has it, after the link check
        flags = os.O_RDWR | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        with os.fdopen(os.open(_path(home), flags, 0o666), "a+b") as file:
            size = file.seek(0, os.SEEK_END)
            whole = size == 0 or (file.seek(size - 1), file.read(1))[1] == b"\n"
            file.write(line if whole else b"\n" + line)  # E3: a crash-left partial line stays its own (skipped) line
    except OSError:
        raise StewardError(WRITE_FAILED) from None
    return {"logged": True}

def _record(raw):
    try:
        record = json.loads(raw.decode("utf-8"))
        datetime.strptime(record["at"], AT)
        ok = (len(raw) <= LONGEST and set(record) == {"v", "at", "route", *FIELDS} and type(record["v"]) is int and record["v"] == 1
              and len(record["at"]) == 20 and route(record["route"]) and valid({k: record[k] for k in FIELDS}))
    except (ValueError, RecursionError, TypeError, KeyError):  # bad UTF-8 or JSON, too deep, not an object, no or a bad at
        ok = False
    return record if ok else None

def view(home):
    """V rows: the last 1 MiB, newest first, at most 50; corrupt and partial trailing lines skipped and counted."""
    try:
        with open(_path(home), "rb") as file:
            size = file.seek(0, os.SEEK_END)
            start = max(0, size - WINDOW)
            file.seek(max(0, start - 1))
            data = file.read(size - max(0, start - 1))  # with the byte before the window, if any
    except FileNotFoundError:
        return {"entries": [], "skipped": 0, "older": False}
    except OSError:
        raise StewardError(READ_FAILED) from None
    if start:  # a window that starts mid-line drops that cut line silently
        data = data[1:] if data[:1] == b"\n" else data[data.find(b"\n") + 1:] if b"\n" in data else b""
    *lines, tail = data.split(b"\n")
    records = [_record(raw) for raw in lines if raw.strip(b" \t\r")]
    entries = [record for record in records if record is not None]
    return {"entries": entries[::-1][:SHOWN], "skipped": len(records) - len(entries) + bool(tail), "older": bool(start) or len(entries) > SHOWN}
