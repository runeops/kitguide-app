"""Profession skills from a Waypoint skills/v1 file in the Waypoint inbox folder.

Read-only, like cooldowns_exchange: the same inbox folder and guarded helpers from feature_exchange, and the generic
parse helpers of cooldowns_exchange, all unchanged. It keeps no state, writes nothing, never touches the game folder.

The contract is the vendored contract/waypoint-v1/profession-skills.schema.json (kitguide-data skills/v1). Beyond the
schema, parse_skills enforces the reader rules its description states: professions and each day's skills sorted by
name (code-point order), names unique; history days ascending, unique, real calendar dates, at most 400; every number
an integer written without a fraction or exponent (150.0 and 1e2 are refused, though the schema alone counts 150.0 as
an integer); no control character in any string, C1 (U+0080..U+009F) included, which the schema's name pattern lets
through; generated_at from 1970-01-01T00:00:00Z to 2106-02-07T06:28:15Z, compared as text, never parsed.
Not checked: that updated_ct is updated in CT. The app never reads updated_ct and Windows Python has no zone database.
The view drops icon and updated_ct (validated, never returned) and returns gold_copper, skill_first, skill_last and
max as saved, computing nothing from them. Error messages are fixed text and never include a character name.
"""
from __future__ import annotations

from datetime import date
import re
from pathlib import Path

from addon_files import is_link
from cooldowns_exchange import (CT_TIME, GENERATED_AT, JSON_ERROR, LARGE, LINKED_FOLDER, NEWER, UNREADABLE, _loads,
                                _text)
from feature_exchange import MAX_BYTES, inbox_directory, linked, read_capped

FORMAT = "profession-skills"
VERSION = 1
# The file Waypoint's exporter writes is profession-skills-<CT date>.json.
FILE_NAME = re.compile(r"^profession-skills.*\.json$", re.IGNORECASE)
ENVELOPE = {"format", "schema_version", "generated_by", "generated_at", "characters"}
CHARACTER = {"display_name", "updated", "updated_ct", "professions", "history"}
PROFESSION = {"name", "skill", "max", "icon"}
DAY = {"date", "gold_copper", "skills"}
DAY_SKILL = {"name", "skill_first", "skill_last"}
SKILL, EPOCH, SAFE, MAX_DAYS = 65535, 2 ** 32 - 1, 2 ** 53 - 1, 400
EARLIEST, LATEST = "1970-01-01T00:00:00Z", "2106-02-07T06:28:15Z"
DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
TEXT = re.compile(r"[^\u0000-\u001f\u007f-\u009f]+")  # no control character: C0, DEL and C1 (the contract's reader rule)
INVALID = "This file is not a valid profession skills file."
LINKED = "Kitguide does not read a skills file that is a link or shortcut."


def _int(value, low, high):
    return type(value) is int and low <= value <= high  # never a bool, never 150.0 or 1e2 (a float once parsed)


def _name(value, limit=60):
    return _text(value, TEXT) and len(value) <= limit


def _ascending(values):
    return values == sorted(set(values))  # strictly ascending: sorted and unique


def _real_date(value):  # the pattern alone would let 2026-02-30 through
    try:
        return _text(value, DATE) and date.fromisoformat(value) is not None
    except ValueError:
        return False


def _profession(item):
    return (isinstance(item, dict) and set(item) == PROFESSION and _name(item["name"]) and _int(item["skill"], 0, SKILL)
            and (item["max"] is None or _int(item["max"], 0, SKILL))
            and (item["icon"] is None or _int(item["icon"], 0, SAFE) or _name(item["icon"], 200)))


def _day_skill(item):
    return (isinstance(item, dict) and set(item) == DAY_SKILL and _name(item["name"])
            and _int(item["skill_first"], 0, SKILL) and _int(item["skill_last"], 0, SKILL))


def _named(items, check):
    return isinstance(items, list) and bool(items) and all(check(item) for item in items) and _ascending([item["name"] for item in items])


def _day(item):
    return (isinstance(item, dict) and set(item) == DAY and _real_date(item["date"])
            and (item["gold_copper"] is None or _int(item["gold_copper"], 0, SAFE))
            and (item["skills"] is None or _named(item["skills"], _day_skill))
            and not (item["gold_copper"] is None and item["skills"] is None))


def _character(person):
    if not (isinstance(person, dict) and set(person) == CHARACTER and _name(person["display_name"])):
        raise ValueError(INVALID)
    updated, professions, history = person["updated"], person["professions"], person["history"]
    pair_ok = (updated is None and person["updated_ct"] is None) or (_int(updated, 1, EPOCH) and _text(person["updated_ct"], CT_TIME))
    history_ok = history is None or (isinstance(history, list) and 0 < len(history) <= MAX_DAYS and all(_day(day) for day in history)
                                     and _ascending([day["date"] for day in history]))
    if not (pair_ok and history_ok and (professions is None or _named(professions, _profession))):
        raise ValueError(INVALID)
    return {"display_name": person["display_name"], "updated": updated,
            "professions": None if professions is None else
            [{"name": item["name"], "skill": item["skill"], "max": item["max"]} for item in professions],
            "history": None if history is None else
            [{"date": day["date"], "gold_copper": day["gold_copper"], "skills": None if day["skills"] is None else
              [{"name": row["name"], "skill_first": row["skill_first"], "skill_last": row["skill_last"]} for row in day["skills"]]}
             for day in history]}


def parse_skills(raw):
    """One file's bytes, text or dict to {generated_at, characters} in file order. Raises ValueError with fixed text."""
    value = _loads(raw) if isinstance(raw, (bytes, str)) else raw
    version = value.get("schema_version") if isinstance(value, dict) else None
    if isinstance(value, dict) and value.get("format") == FORMAT and type(version) is int and version > VERSION:
        raise ValueError(NEWER)
    if not (isinstance(value, dict) and set(value) == ENVELOPE and value["format"] == FORMAT and type(version) is int
            and version == VERSION and value["generated_by"] == "waypoint" and isinstance(value["characters"], list)
            and _text(value["generated_at"], GENERATED_AT) and EARLIEST <= value["generated_at"] <= LATEST):
        raise ValueError(INVALID)
    return {"generated_at": value["generated_at"], "characters": [_character(person) for person in value["characters"]]}


def skills_view(directory=None):
    """The newest valid skills file in the inbox folder, or an empty view. Never creates or changes anything."""
    directory = Path(inbox_directory() if directory is None else directory)
    empty = {"found": False, "name": "", "generated_at": "", "characters": [], "error": ""}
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
            parsed = parse_skills(payload)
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
    return {"found": True, "name": best[1], "generated_at": best[2]["generated_at"], "characters": best[2]["characters"], "error": ""}
