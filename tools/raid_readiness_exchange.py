"""Raid readiness from a Waypoint raid-readiness/v1 file in the Waypoint inbox folder.

Read-only, like cooldowns_exchange and skills_exchange: the same inbox folder and guarded helpers from feature_exchange,
and the generic parse helpers of cooldowns_exchange, all unchanged. It keeps no state, writes nothing, never touches
the game folder, and carries no cooldowns (the page joins the cooldowns/v1 view by display_name).

The contract is the vendored contract/waypoint-v1/raid-readiness.schema.json (kitguide-data raid-readiness/v1). Beyond
the schema, parse_raid_readiness enforces the reader rules its description states: display_name values unique; bags
free <= total; attunement entries sorted by attunement (code-point order) with unique keys, at most 32 entries and 64
stops each; at most 64 runs; left and left_ct null together; scanned_at, entered_ct and left_ct a real calendar date
and clock time; no control character in any string, C1 (U+0080..U+009F) included; every integer written without a
fraction or exponent and in 0..2**53-1 (150.0 and 1e2 are refused, though the schema alone counts 150.0 as an
integer); fraction a number 0..1, never a bool; generated_at from 1970-01-01T00:00:00Z to 2106-02-07T06:28:15Z,
compared as text, never parsed.
Not checked: that entered_ct and left_ct are entered and left in CT. The page never reads them (it shows the epochs in
CT itself) and Windows Python has no zone database. The view drops source, time_basis, status, entered_ct and left_ct
(validated, never returned) and returns everything else as saved. Nothing is computed from the attunement entries or
their stops: Polestar's list is a saved to-do list, unverified, never progress. Error messages are fixed text and never
include a character name.
"""
from __future__ import annotations

from datetime import datetime
import re
from pathlib import Path

from addon_files import is_link
from cooldowns_exchange import (CT_TIME, GENERATED_AT, JSON_ERROR, LARGE, LINKED_FOLDER, NEWER, UNREADABLE, _loads,
                                _text)
from feature_exchange import MAX_BYTES, inbox_directory, linked, read_capped

FORMAT = "raid-readiness"
VERSION = 1
# The file Waypoint's exporter writes is raid-readiness-<CT date>.json.
FILE_NAME = re.compile(r"^raid-readiness.*\.json$", re.IGNORECASE)
ENVELOPE = {"format", "schema_version", "generated_by", "generated_at", "characters"}
CHARACTER = {"display_name", "durability_min", "bags", "attune_guide_steps_raw", "instance_runs"}
DURABILITY = {"fraction", "source", "scanned_at", "time_basis"}
BAGS = {"free", "total", "source", "scanned_at", "time_basis"}
ATTUNE = {"status", "source", "scanned_at", "time_basis", "entries"}
ENTRY = {"attunement", "stops"}
RUNS = {"source", "scanned_at", "time_basis", "runs"}
RUN = {"name", "entered", "entered_ct", "left", "left_ct", "level", "xp"}
EPOCH, SAFE, MAX_ENTRIES, MAX_STOPS, MAX_RUNS = 2 ** 32 - 1, 2 ** 53 - 1, 32, 64, 64
EARLIEST, LATEST = "1970-01-01T00:00:00Z", "2106-02-07T06:28:15Z"
TEXT = re.compile(r"[^\u0000-\u001f\u007f-\u009f]+")  # no control character: C0, DEL and C1 (the contract's reader rule)
KEY, STOP = re.compile(r"[A-Za-z0-9_.:-]{1,80}"), re.compile(r"[A-Za-z0-9_.:-]{1,40}")
INVALID = "This file is not a valid raid readiness file."
LINKED = "Kitguide does not read a raid readiness file that is a link or shortcut."


def _int(value, low, high=SAFE):
    return type(value) is int and low <= value <= high  # never a bool, never 150.0 or 1e2 (a float once parsed)


def _name(value, limit):
    return _text(value, TEXT) and len(value) <= limit


def _ct(value):  # CT text with a real date and clock time: the pattern alone would let 2026-02-30 or 24:00 through
    try:
        return _text(value, CT_TIME) and datetime.strptime(value, "%Y-%m-%d %H:%M CT") is not None
    except ValueError:
        return False


def _block(item, keys, source, basis):
    return (isinstance(item, dict) and set(item) == keys and item["source"] == source and item["time_basis"] == basis
            and (item["scanned_at"] is None or _ct(item["scanned_at"])))


def _entry(item):
    return (isinstance(item, dict) and set(item) == ENTRY and _text(item["attunement"], KEY) and isinstance(item["stops"], list)
            and len(item["stops"]) <= MAX_STOPS and all(_text(stop, STOP) for stop in item["stops"]))


def _run(item):
    if not (isinstance(item, dict) and set(item) == RUN and _name(item["name"], 80) and _int(item["entered"], 1, EPOCH)
            and _ct(item["entered_ct"]) and (item["level"] is None or _int(item["level"], 1, 255))
            and (item["xp"] is None or _int(item["xp"], 0))):
        return False
    left, left_ct = item["left"], item["left_ct"]
    return (left is None and left_ct is None) or (_int(left, 1, EPOCH) and _ct(left_ct))


def _character(person):
    if not (isinstance(person, dict) and set(person) == CHARACTER and _name(person["display_name"], 60)):
        raise ValueError(INVALID)
    durability, bags, attune, runs = (person[key] for key in ("durability_min", "bags", "attune_guide_steps_raw", "instance_runs"))
    fraction = durability.get("fraction") if isinstance(durability, dict) else None
    durability_ok = durability is None or (_block(durability, DURABILITY, "Mastercraft", "character_updated")
                                           and type(fraction) in (int, float) and 0 <= fraction <= 1)
    bags_ok = bags is None or (_block(bags, BAGS, "Mastercraft", "character_updated") and _int(bags["total"], 1)
                               and _int(bags["free"], 0, bags["total"]))
    entries = attune.get("entries") if isinstance(attune, dict) else None
    attune_ok = attune is None or (_block(attune, ATTUNE, "Polestar", "file_mtime") and attune["status"] == "unverified"
                                   and isinstance(entries, list) and 0 < len(entries) <= MAX_ENTRIES and all(_entry(e) for e in entries)
                                   and (keys := [e["attunement"] for e in entries]) == sorted(set(keys)))
    listed = runs.get("runs") if isinstance(runs, dict) else None
    runs_ok = runs is None or (_block(runs, RUNS, "Polestar", "file_mtime") and isinstance(listed, list)
                               and 0 < len(listed) <= MAX_RUNS and all(_run(run) for run in listed))
    if not (durability_ok and bags_ok and attune_ok and runs_ok):
        raise ValueError(INVALID)
    return {"display_name": person["display_name"],
            "durability_min": None if durability is None else {"fraction": fraction, "scanned_at": durability["scanned_at"]},
            "bags": None if bags is None else {"free": bags["free"], "total": bags["total"], "scanned_at": bags["scanned_at"]},
            "attune_guide_steps_raw": None if attune is None else {"scanned_at": attune["scanned_at"], "entries":
                                      [{"attunement": e["attunement"], "stops": list(e["stops"])} for e in entries]},
            "instance_runs": None if runs is None else {"scanned_at": runs["scanned_at"], "runs":
                             [{key: run[key] for key in ("name", "entered", "left", "level", "xp")} for run in listed]}}


def parse_raid_readiness(raw):
    """One file's bytes, text or dict to {generated_at, characters} in file order. Raises ValueError with fixed text."""
    value = _loads(raw) if isinstance(raw, (bytes, str)) else raw
    version = value.get("schema_version") if isinstance(value, dict) else None
    if isinstance(value, dict) and value.get("format") == FORMAT and type(version) is int and version > VERSION:
        raise ValueError(NEWER)
    if not (isinstance(value, dict) and set(value) == ENVELOPE and value["format"] == FORMAT and type(version) is int
            and version == VERSION and value["generated_by"] == "waypoint" and isinstance(value["characters"], list)
            and _text(value["generated_at"], GENERATED_AT) and EARLIEST <= value["generated_at"] <= LATEST):
        raise ValueError(INVALID)
    characters = [_character(person) for person in value["characters"]]
    if len({person["display_name"] for person in characters}) != len(characters):
        raise ValueError(INVALID)  # the page joins cooldowns on display_name, so it must be unique
    return {"generated_at": value["generated_at"], "characters": characters}


def raid_readiness_view(directory=None):
    """The newest valid raid readiness file in the inbox folder, or an empty view. Never creates or changes anything."""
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
            parsed = parse_raid_readiness(payload)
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
