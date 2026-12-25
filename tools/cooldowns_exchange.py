"""Profession cooldowns from a Waypoint cooldowns/v1 file in the Waypoint inbox folder.

Read-only. It reads the same folder as the Waypoint inbox with the same guarded helpers from feature_exchange,
used unchanged (link refusal, one capped read), keeps no state and writes nothing. It never touches the game folder.

The contract is the vendored contract/waypoint-v1/profession-cooldowns.schema.json (kitguide-data cooldowns/v1).
parse_cooldowns checks that schema's rules and the one it cannot say: a non-zero ready_at is after generated_at.
Error messages are fixed text and never include a character name.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import re
from pathlib import Path

from addon_files import is_link
from feature_exchange import MAX_BYTES, inbox_directory, linked, read_capped

FORMAT = "profession-cooldowns"
VERSION = 1
# The file Waypoint's exporter writes is profession-cooldowns-<CT date>.json.
FILE_NAME = re.compile(r"^profession-cooldowns.*\.json$", re.IGNORECASE)
ENVELOPE = {"format", "schema_version", "generated_by", "generated_at", "characters"}
CHARACTER = {"display_name", "cooldowns"}
ENTRY = {"spell_id", "item_id", "name", "shared_group", "ready_at", "ready_at_ct", "dur", "source", "scanned_at",
         "time_basis"}
MAX_EPOCH = 2 ** 32 - 1
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
GENERATED_AT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
CT_TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2} CT")
GROUP = re.compile(r"[0-9]+")
NO_CONTROL = re.compile(r"[^\u0000-\u001f\u007f]+")
INVALID = "This file is not a valid profession cooldowns file."
NEWER = "This file needs a newer Kitguide version."
JSON_ERROR = "This file is not valid JSON."
LARGE = "Choose a Waypoint file smaller than 256 KB."
UNREADABLE = "This file could not be read. It may have been moved or deleted."
LINKED = "Kitguide does not read a cooldowns file that is a link or shortcut."
LINKED_FOLDER = "Kitguide does not read the Waypoint inbox folder because it, or a folder above it, is a link."


def _strict(pairs):
    if len({key for key, _ in pairs}) != len(pairs):
        raise ValueError("duplicate key")
    return dict(pairs)


def _number(text):
    raise ValueError("NaN or Infinity")


def _loads(raw):
    try:
        text = raw.decode("utf-8-sig") if isinstance(raw, bytes) else raw
        return json.loads(text, object_pairs_hook=_strict, parse_constant=_number)
    except (ValueError, RecursionError):
        raise ValueError(JSON_ERROR) from None


def _integer(value):
    """The int a JSON Schema integer stands for (2020-12: 5.0 is the integer 5), else None. A bool is not one."""
    if type(value) is int:
        return value
    if type(value) is float and value.is_integer():
        return int(value)
    return None


def _whole(value, minimum, maximum=None):
    value = _integer(value)
    return value is not None and value >= minimum and (maximum is None or value <= maximum)


def _text(value, pattern):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _utc(seconds):
    """ready_at in generated_at's fixed-width UTC form. The schema bounds generated_at only by its pattern, so it is
    never parsed or range-checked: the two are compared as text, which for this form is time order."""
    return (EPOCH + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _entry(item, character, generated):
    if not isinstance(item, dict) or set(item) != ENTRY:
        raise ValueError(INVALID)
    spell, item_id, ready, dur = (_integer(item[key]) for key in ("spell_id", "item_id", "ready_at", "dur"))
    ids_ok = (_whole(spell, 1) and item["item_id"] is None) or (item["spell_id"] is None and _whole(item_id, 1))
    ready_ok = _whole(ready, 0, MAX_EPOCH) and (item["ready_at_ct"] is None if ready == 0 else _text(item["ready_at_ct"], CT_TIME))
    if not (ids_ok and ready_ok and isinstance(item["name"], str) and item["name"]
            and (item["shared_group"] is None or _text(item["shared_group"], GROUP))
            and (item["dur"] is None or _whole(dur, 1))
            and item["source"] == "Mastercraft" and item["time_basis"] == "character_updated"
            and (item["scanned_at"] is None or _text(item["scanned_at"], CT_TIME))):
        raise ValueError(INVALID)
    if ready > 0 and _utc(ready) <= generated:
        raise ValueError(INVALID)  # a cooldown already ready when the file was built must say ready_at 0
    return {"character": character, "name": item["name"], "spell_id": spell, "item_id": item_id,
            "shared_group": item["shared_group"], "ready_at": ready, "dur": dur, "scanned_at": item["scanned_at"]}


def parse_cooldowns(raw):
    """One file's bytes, text or dict to {generated_at, rows}; rows soonest first. Raises ValueError with fixed text."""
    value = _loads(raw) if isinstance(raw, (bytes, str)) else raw
    version = _integer(value.get("schema_version")) if isinstance(value, dict) else None
    if isinstance(value, dict) and value.get("format") == FORMAT and version is not None and version > VERSION:
        raise ValueError(NEWER)
    if not (isinstance(value, dict) and set(value) == ENVELOPE and value["format"] == FORMAT and version == VERSION
            and value["generated_by"] == "waypoint" and isinstance(value["characters"], list)):
        raise ValueError(INVALID)
    generated = value["generated_at"]
    if not _text(generated, GENERATED_AT):
        raise ValueError(INVALID)
    rows = []
    for person in value["characters"]:
        if not (isinstance(person, dict) and set(person) == CHARACTER and _text(person["display_name"], NO_CONTROL)
                and len(person["display_name"]) <= 60):
            raise ValueError(INVALID)
        listed = person["cooldowns"]
        if listed is None:
            continue  # unknown: nothing to show for this character
        if not isinstance(listed, list) or not listed:
            raise ValueError(INVALID)
        rows.extend(_entry(item, person["display_name"], generated) for item in listed)
    # Soonest first, ties by name then character; the ids only keep two same-named rows of one character in a fixed order.
    rows.sort(key=lambda row: (row["ready_at"], row["name"], row["character"], row["spell_id"] or 0, row["item_id"] or 0))
    return {"generated_at": value["generated_at"], "rows": rows}


def cooldowns_view(directory=None):
    """The newest valid cooldowns file in the inbox folder, or an empty view. Never creates or changes anything."""
    directory = Path(inbox_directory() if directory is None else directory)
    empty = {"found": False, "name": "", "generated_at": "", "rows": [], "error": ""}
    try:
        if linked(directory):
            return empty | {"error": LINKED_FOLDER}
        if not directory.is_dir():
            return empty
        paths = sorted(directory.iterdir(), key=lambda item: (item.name.casefold(), item.name))
    except OSError:
        return empty
    best, error = None, ""
    for path in paths:
        if not FILE_NAME.match(path.name):
            continue
        try:
            if is_link(path):
                error = LINKED  # refused unread, with a reason, like any other bad file
                continue
            if not path.is_file():
                continue
            payload = read_capped(path)
            if len(payload) > MAX_BYTES:
                error = LARGE
                continue
            parsed = parse_cooldowns(payload)
        except OSError:
            error = UNREADABLE
            continue
        except Exception as problem:  # One bad file never hides a good one. The text is fixed, never file content.
            error = str(problem) if isinstance(problem, ValueError) and str(problem) in (INVALID, NEWER, JSON_ERROR) else INVALID
            continue
        key = (parsed["generated_at"], path.name.casefold())
        if best is None or key > best[0]:
            best = (key, path.name, parsed)
    if best is None:
        return empty | {"error": error}
    return {"found": True, "name": best[1], "generated_at": best[2]["generated_at"], "rows": best[2]["rows"], "error": ""}
