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
default state; a linked, oversized, malformed or partial one raises StateUnreadable, and callers fail closed (nothing
is sent). A present file must hold every key of the first version (REQUIRED_KEYS: the stamp, the clock offset, the
signed-out latch and the rest); only keys added later (accepted_for, accepted_at_ms, expires_ms) may be missing and
take their defaults, so a file cut down to {"schema": 1} never resets last_sent_ms. Writes are atomic
(addon_files.write_json).

All access for one home is serialized across threads and processes by StateStore.lock: a re-entrant thread lock
plus an OS file lock on `guild-sharing.lock` beside the state file (msvcrt.locking on Windows, fcntl.flock
elsewhere), taken when the outermost hold starts and released when it ends, so nested use inside a held lock never
waits on itself. The lock file is opened link-safely and never holds data. Acquiring waits up to LOCK_WAIT_SECONDS
(longer than the Gate's transport timeout) and then raises StateBusy; a linked or unopenable lock file raises
StateUnreadable.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import stat
import threading
import time

from addon_files import StewardError, is_link, safe_path, write_json

STATE_FILE = "guild-sharing-state.json"
LOCK_FILE = "guild-sharing.lock"
LOCK_WAIT_SECONDS = 15.0  # longer than one signed request may take (gate.TIMEOUT_SECONDS)
_LOCK_POLL_SECONDS = 0.05
MAX_BYTES = 65_536
DEFAULTS = {"schema": 1, "last_sent_ms": 0, "clock_offset_ms": 0, "signed_out_device": None, "accepted_digest": None,
            "accepted_for": None, "accepted_at_ms": None, "expires_ms": None, "next_allowed_ms": 0, "last_attempt_ms": 0, "status": None}
# Every key of the first version of the file. A present file missing any of these is malformed (never defaulted).
REQUIRED_KEYS = frozenset({"schema", "last_sent_ms", "clock_offset_ms", "signed_out_device", "accepted_digest",
                           "next_allowed_ms", "last_attempt_ms", "status"})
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


class StateBusy(Exception):
    """Another thread or process held the home's lock for the whole wait. Nothing was read, written or sent."""

    code = "state_busy"


def _os_lock(stream):
    stream.seek(0)
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _os_unlock(stream):
    stream.seek(0)
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(stream, fcntl.LOCK_UN)


class HomeLock:
    """The lock for one App data folder: re-entrant in one thread, exclusive across threads and processes."""

    def __init__(self, home):
        self.path = Path(home) / LOCK_FILE
        self._thread = threading.RLock()
        self._depth = 0  # holds by the owning thread; the file lock is held while it is above 0
        self._stream = None

    def acquire(self, wait=LOCK_WAIT_SECONDS):
        """Hold the lock, waiting up to `wait` seconds. Raises StateBusy or StateUnreadable, holding nothing."""
        deadline = time.monotonic() + wait
        if not self._thread.acquire(timeout=max(wait, 0)):
            raise StateBusy("state_busy")
        try:
            if self._depth == 0:
                self._stream = self._lock_file(deadline)
            self._depth += 1
        except BaseException:
            self._thread.release()
            raise

    def release(self):
        self._depth -= 1
        try:
            if self._depth == 0:
                stream, self._stream = self._stream, None
                try:
                    _os_unlock(stream)
                except OSError:
                    pass  # closing the handle releases the lock as well
                finally:
                    stream.close()
        finally:
            self._thread.release()

    def _lock_file(self, deadline):
        try:
            path = safe_path(self.path)
            path.parent.mkdir(parents=True, exist_ok=True)
            path = safe_path(path)
            flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
            stream = os.fdopen(os.open(path, flags, 0o600), "r+b", buffering=0)
        except (StewardError, OSError) as error:
            raise StateUnreadable("state_unreadable") from error
        try:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise StateUnreadable("state_unreadable")
            while True:
                try:
                    _os_lock(stream)
                    return stream
                except OSError:
                    left = deadline - time.monotonic()
                    if left <= 0:
                        raise StateBusy("state_busy") from None
                    time.sleep(min(_LOCK_POLL_SECONDS, left))
        except BaseException:
            stream.close()
            raise


class _Hold:
    """`with store.lock:` holds the home's lock, waiting up to the store's lock_wait."""

    def __init__(self, home_lock, wait):
        self._lock = home_lock
        self.wait = wait

    def acquire(self):
        self._lock.acquire(self.wait)

    def release(self):
        self._lock.release()

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *exc):
        self.release()
        return False


def lock_for(home):
    """One HomeLock per App data folder: signed requests and state writes are serialized per device."""
    key = os.path.normcase(os.path.abspath(str(home)))
    with _REGISTRY:
        return _LOCKS.setdefault(key, HomeLock(key))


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
    if (type(state) is not dict or set(state) - set(DEFAULTS) or REQUIRED_KEYS - set(state)
            or state.get("schema") != 1 or type(state.get("schema")) is not int):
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
    """Load and update the producer state for one App data folder.

    `lock_wait` (seconds) is how long `with store.lock:` (and so load and update) waits for another holder before
    StateBusy; tests shorten it.
    """

    def __init__(self, home, *, lock_wait=None):
        self.home = Path(home)
        self.path = state_path(home)
        self.lock = _Hold(lock_for(home), LOCK_WAIT_SECONDS if lock_wait is None else lock_wait)

    def load(self) -> dict:
        if self._absent():  # nothing was ever written: defaults, with no lock file and no folder created by a read
            return dict(DEFAULTS)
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

    def _absent(self):
        try:
            self.path.lstat()
        except FileNotFoundError:
            return True
        except OSError:
            return False  # anything else goes through the lock and the strict read, which refuse it
        return False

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
