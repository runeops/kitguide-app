"""The member's local consent grant for guild sharing (KITGUIDE section 2: sharing is opt-in).

One JSON record, `guild-sharing-consent.json`, in the App's own data folder (the engine's --home):

    {"format": "kitguide-consent", "schema_version": 1,
     "grants": [{"consent_group": "addons.inventory", "catalog_version": 1, "section_version": 1,
                 "granted_at_ms": 1800000000000}]}

has_consent is True only for an exact grant of addons.inventory at catalog_version 1 and section_version 1 (the
vendored catalog v1). A missing, linked, unreadable or malformed record, or a grant at any other group or version,
means no consent. The record is read link-safely (sharing_state.read_private_json).

Slice 10a (dark; the bridge's consent actions, no UI yet) adds the locked writers, each under the App data folder's
lock (sharing_state.lock_for, the lock the Gate holds for every signed request):
- record_grant(home, granted_at_ms): only after the hub's grant 200, the one-grant record with the hub's granted_at,
  after removing a stale pending revoke (a hub grant supersedes it); a corrupt pending file raises first (fail closed).
- held(home): that lock (re-entrant: Gate._send takes it inside) as one hold across a multi-step bridge change.
- revoke_local(home): local consent off, whatever the hub: the record is removed (an unreadable or linked one too,
  since it already means no consent). A link is removed as an entry, never followed.
- guild-consent-pending.json, a hub revoke not yet confirmed: exactly {"schema": 1, "consent_group":
  "addons.inventory", "action": "revoke"}, or no file. pending_revoke reads it link-safely; a linked, oversized,
  corrupt, JSON null or any other content is ConsentStateUnreadable (fail closed), never overwritten or removed by
  mark_pending, clear_pending (after a confirmed hub revoke) or record_grant. Writes are atomic (write_json).
Any file or lock failure is ConsentStateUnreadable, StateBusy or StateUnreadable: codes only, never text.
"""
from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import time

from addon_files import StewardError, safe_path, write_json

from guildhub.sharing_state import lock_for, read_private_json

CONSENT_FILE = "guild-sharing-consent.json"
FORMAT = "kitguide-consent"
CONSENT_GROUP = "addons.inventory"
CATALOG_VERSION = 1
SECTION_VERSION = 1
_GRANT_KEYS = {"consent_group", "catalog_version", "section_version", "granted_at_ms"}
PENDING_FILE = "guild-consent-pending.json"
PENDING = {"schema": 1, "consent_group": CONSENT_GROUP, "action": "revoke"}


class ConsentStateUnreadable(Exception):
    code = "consent_state_unreadable"


def consent_path(home) -> Path:
    return Path(home) / CONSENT_FILE


def _grants(data):
    """The grant list of a well-formed record, else None."""
    if type(data) is not dict or set(data) != {"format", "schema_version", "grants"}:
        return None
    if data["format"] != FORMAT or type(data["schema_version"]) is not int or data["schema_version"] != 1:
        return None
    grants = data["grants"]
    if type(grants) is not list:
        return None
    for grant in grants:
        if (type(grant) is not dict or set(grant) != _GRANT_KEYS or type(grant["consent_group"]) is not str
                or type(grant["catalog_version"]) is not int or type(grant["section_version"]) is not int
                or type(grant["granted_at_ms"]) is not int):
            return None
    return grants


def has_consent(home) -> bool:
    """True only for an exact local grant of addons.inventory at catalog v1 and section v1."""
    try:
        grants = _grants(read_private_json(consent_path(home)))
    except (StewardError, OSError, ValueError):
        return False
    return bool(grants) and any(
        (g["consent_group"], g["catalog_version"], g["section_version"]) == (CONSENT_GROUP, CATALOG_VERSION, SECTION_VERSION)
        for g in grants)


def write_grant_record(home, *, consent_group=CONSENT_GROUP, catalog_version=CATALOG_VERSION,
                       section_version=SECTION_VERSION, granted_at_ms=None):
    """Test-only in this slice: writes a one-grant record with exactly these values (slice b adds the real grant)."""
    granted = int(time.time() * 1000) if granted_at_ms is None else granted_at_ms
    record = {"format": FORMAT, "schema_version": 1,
              "grants": [{"consent_group": consent_group, "catalog_version": catalog_version,
                          "section_version": section_version, "granted_at_ms": granted}]}
    write_json(safe_path(consent_path(home)), record)


@contextmanager
def held(home):
    """Hold the folder's lock (re-entrant in this thread) across several steps. StateBusy or StateUnreadable, holding nothing."""
    lock = lock_for(home)
    lock.acquire()
    try:
        yield
    finally:
        lock.release()


def _locked(home, work):
    with held(home):
        try:
            return work()
        except (StewardError, OSError) as error:
            raise ConsentStateUnreadable(ConsentStateUnreadable.code) from error


def _remove(home, name):
    """Remove one of the App's files as an entry, never following a link; a folder in its place only if empty (rmdir)."""
    path = safe_path(home) / name
    return os.path.lexists(path) and ((os.rmdir if os.path.isdir(path) and not os.path.islink(path) else os.unlink)(path) or True)


def pending_revoke(home) -> bool:
    """Whether a hub revoke is pending. Missing: False; exactly PENDING: True; anything else raises."""
    path = Path(home) / PENDING_FILE
    try:
        data = read_private_json(path)
    except (StewardError, OSError, ValueError) as error:
        raise ConsentStateUnreadable(ConsentStateUnreadable.code) from error
    if data is None and not os.path.lexists(path):  # a file holding JSON null is not a missing file
        return False
    if type(data) is not dict or data != PENDING or type(data["schema"]) is not int:
        raise ConsentStateUnreadable(ConsentStateUnreadable.code)
    return True


def record_grant(home, granted_at_ms) -> None:
    """After the hub's grant 200 only: clear a stale (well-formed) pending revoke, then write the grant with the hub's time."""
    if type(granted_at_ms) is not int:
        raise ValueError("granted_at is the hub's epoch ms.")
    record = {"format": FORMAT, "schema_version": 1, "grants": [{"consent_group": CONSENT_GROUP, "catalog_version": CATALOG_VERSION,
                                                                 "section_version": SECTION_VERSION, "granted_at_ms": granted_at_ms}]}
    _locked(home, lambda: (pending_revoke(home), _remove(home, PENDING_FILE), write_json(safe_path(consent_path(home)), record)))


def revoke_local(home) -> bool:
    """Local consent off: True if a record (of any content) was removed, False if there was none."""
    return _locked(home, lambda: _remove(home, CONSENT_FILE))


def mark_pending(home) -> None:
    """Record a hub revoke not yet confirmed. A corrupt or linked pending file raises and is left as it is."""
    _locked(home, lambda: pending_revoke(home) or write_json(safe_path(Path(home) / PENDING_FILE), PENDING))


def clear_pending(home) -> bool:
    """The hub confirmed the revoke: remove the pending file. True if one was removed; a corrupt or linked one raises."""
    return _locked(home, lambda: pending_revoke(home) and _remove(home, PENDING_FILE))
