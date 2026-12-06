"""The guild sharing producer's local state, kept in the App's own data folder (the engine's --home).

One small JSON file, `guild-sharing-state.json`, beside the bridge's other state (desktop.json, the job record).
It holds no secret: never a key, a signature, a request or response body, or a document. Only:

- last_sent_ms: the last signed timestamp used, persisted before each request leaves (device-auth "(b)");
- clock_offset_ms: hub time minus local time, from the Date header of a 401 auth_stale;
- signed_out_device: the device id a 401 auth_invalid latched signed out (a different device id clears it);
- accepted_digest: sha256 of the last section content the hub stored from an upload (every section's result
  "stored"; a "kept_newer" answer is not recorded);
- accepted_for: "<guild id>:<device id>" that upload was stored for; any other guild or device has no accepted
  upload yet, so its first attempt is an upload;
- accepted_at_ms: when the hub stored that upload (its received_at, else the corrected clock as it was sent), or
  null; an unchanged inventory is uploaded again once it is 24 hours old;
- expires_ms: the last known expiry of that upload on the hub (the upload's expires_at, or the corrected clock + 30
  days as a heartbeat that took the slot was sent), or null (unknown: the next attempt uploads);
- next_allowed_ms: no attempt before this (Retry-After of a 429 upload_throttled);
- last_attempt_ms: the start of the last upload or heartbeat attempt (one attempt per 15-minute slot);
- status: the last typed status (state, reason codes, source, stamps), never response text. A saved status with
  any other key or a value of another type makes the file malformed.

Reads and writes are link-safe: the path and every ancestor are checked with addon_files.safe_path (a link or
Windows reparse point is refused), and the file is opened without following a final link. A missing file is the
default state; a linked, oversized or malformed one raises StateUnreadable, and callers fail closed (nothing is
sent). Writes are atomic (addon_files.write_json). All access for one home is serialized by one re-entrant lock.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import stat
import threading

from addon_files import StewardError, is_link, safe_path, write_json

STATE_FILE = "guild-sharing-state.json"
MAX_BYTES = 65_536
DEFAULTS = {"schema": 1, "last_sent_ms": 0, "clock_offset_ms": 0, "signed_out_device": None, "accepted_digest": None,
            "accepted_for": None, "accepted_at_ms": None, "expires_ms": None, "next_allowed_ms": 0, "last_attempt_ms": 0, "status": None}
_INT_FIELDS = ("last_sent_ms", "clock_offset_ms", "next_allowed_ms", "last_attempt_ms")
_OPTIONAL_INT_FIELDS = ("accepted_at_ms", "expires_ms")
_DEVICE = re.compile(r"[0-9a-f]{32}\Z")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_ACCEPTED_FOR = re.compile(r"[0-9a-f]{32}:[0-9a-f]{32}\Z")
# The producer's typed status (producer._status): field -> type. Anything else in a saved status is malformed.
_STATUS_TYPES = {"state": str, "reason": str, "reasons": list, "source": str, "observed_at": str, "received_at": int,
                 "expires_at": int}

_REGISTRY = threading.Lock()
_LOCKS = {}


class StateUnreadable(Exception):
    """The state file is linked, unreadable or malformed. Nothing is sent until it is readable again."""

    code = "state_unreadable"


def lock_for(home):
    """One re-entrant lock per App data folder: signed requests and state writes are serialized per device."""
    key = os.path.normcase(os.path.abspath(str(home)))
    with _REGISTRY:
        return _LOCKS.setdefault(key, threading.RLock())


def state_path(home) -> Path:
    return Path(home) / STATE_FILE


def _reject_duplicates(pairs):
    keys = [key for key, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ValueError("duplicate key")
    return dict(pairs)


def read_private_json(path):
    """Strict JSON from one of the App's own small files, without following a link. Returns None if missing.

    Raises StewardError (a link anywhere on the path), OSError, or ValueError (oversized, not UTF-8, not JSON,
    a duplicate key, or a file that changed between the check and the read).
    """
    path = safe_path(path)
    try:
        before = path.lstat()
    except FileNotFoundError:
        return None
    if is_link(path) or not stat.S_ISREG(before.st_mode):
        raise ValueError("not a regular file")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    descriptor = os.open(path, flags)
    with os.fdopen(descriptor, "rb") as stream:
        opened = os.fstat(stream.fileno())
        if (not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino)
                or opened.st_size > MAX_BYTES):
            raise ValueError("the file changed or is too large")
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("too large")
    return json.loads(data.decode("utf-8"), object_pairs_hook=_reject_duplicates)


def _int(value):
    return type(value) is int


def _valid(state):
    if type(state) is not dict or set(state) - set(DEFAULTS) or state.get("schema") != 1 or type(state.get("schema")) is not int:
        return False
    state = {**DEFAULTS, **state}
    return (all(_int(state[name]) for name in _INT_FIELDS)
            and all(state[name] is None or _int(state[name]) for name in _OPTIONAL_INT_FIELDS)
            and (state["signed_out_device"] is None or (type(state["signed_out_device"]) is str and _DEVICE.match(state["signed_out_device"])))
            and (state["accepted_digest"] is None or (type(state["accepted_digest"]) is str and _DIGEST.match(state["accepted_digest"])))
            and (state["accepted_for"] is None or (type(state["accepted_for"]) is str and _ACCEPTED_FOR.match(state["accepted_for"])))
            and _valid_status(state["status"]))


def _valid_status(status):
    """None, or the producer's typed status: only its keys, each of its type (codes and stamps, never text)."""
    if status is None:
        return True
    if type(status) is not dict or set(status) - set(_STATUS_TYPES) or type(status.get("state")) is not str:
        return False
    reasons = status.get("reasons", [])
    return (all(status.get(key) is None or type(status[key]) is kind for key, kind in _STATUS_TYPES.items()
                if key not in ("state", "reasons"))
            and type(reasons) is list and all(type(reason) is str for reason in reasons))


class StateStore:
    """Load and update the producer state for one App data folder."""

    def __init__(self, home):
        self.home = Path(home)
        self.path = state_path(home)
        self.lock = lock_for(home)

    def load(self) -> dict:
        with self.lock:
            try:
                data = read_private_json(self.path)
            except (StewardError, OSError, ValueError) as error:
                raise StateUnreadable("state_unreadable") from error
            if data is None:
                return dict(DEFAULTS)
            if not _valid(data):
                raise StateUnreadable("state_unreadable")
            return {**DEFAULTS, **data}

    def update(self, change):
        """Load, apply change(state) (which edits the dict in place), check and save atomically. Returns change's result.

        If change raises, nothing is written.
        """
        with self.lock:
            state = self.load()
            result = change(state)
            if not _valid(state):
                raise ValueError("The guild sharing state would be malformed.")
            try:
                write_json(safe_path(self.path), state)
            except (StewardError, OSError) as error:
                raise StateUnreadable("state_unreadable") from error
            return result
