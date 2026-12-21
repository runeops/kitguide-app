"""Leave & forget me (slice 11a, dark): the guild files of a member who leaves. Files only: never the device key (the
bridge deletes it, LAST), never the network. Callers hold the folder's lock (consent.held); helpers re-take it.

- PENDING_FILE, a hub forget not yet confirmed: exactly PENDING or no file, written before the hub is asked so Retry
  and Clear this PC only survive a restart. A linked, corrupt, JSON null or other marker is ForgetStateUnreadable.
- RECEIPT_FILE, a confirmed self forget: {"schema": 1, "kind", "receipt_id", "at"}, no member, guild or device id.
  A paired PC never shows one (the bridge hides a receipt a new pairing could not remove).
- wipe_files removes WIPE as entries (links unlinked, never followed; a folder only if empty) and returns the names
  it could not clear. guild-sharing.lock and every other file stay. Codes only, never text or paths.
"""
from __future__ import annotations

import os
from pathlib import Path
import re

from addon_files import StewardError, safe_path, write_json

from guildhub import consent, pairing_state
from guildhub.sharing_state import STATE_FILE, read_private_json

PENDING_FILE = "guild-forget-pending.json"
RECEIPT_FILE = "guild-forget-receipt.json"
PENDING = {"schema": 1, "action": "forget"}
KIND = "self_forget"
_RECEIPT_ID = re.compile(r"[0-9a-f]{32}\Z")
WIPE = (consent.CONSENT_FILE, consent.PENDING_FILE, STATE_FILE, pairing_state.FILE, PENDING_FILE, RECEIPT_FILE)


class ForgetStateUnreadable(Exception):
    code = "forget_state_unreadable"


def _locked(home, work):
    with consent.held(home):
        try:
            return work()
        except (StewardError, OSError) as error:
            raise ForgetStateUnreadable(ForgetStateUnreadable.code) from error


def pending(home) -> bool:
    """Whether a hub forget is pending. Missing: False; exactly PENDING: True; anything else raises."""
    path = Path(home) / PENDING_FILE
    try:
        data = read_private_json(path)
    except (StewardError, OSError, ValueError) as error:
        raise ForgetStateUnreadable(ForgetStateUnreadable.code) from error
    if data is None and not os.path.lexists(path):  # a file holding JSON null is not a missing file
        return False
    if type(data) is not dict or data != PENDING or type(data["schema"]) is not int:
        raise ForgetStateUnreadable(ForgetStateUnreadable.code)
    return True


def marked(home) -> bool:
    """Whether any entry (of any content) is in the marker's place."""
    return os.path.lexists(Path(home) / PENDING_FILE)


def mark_pending(home) -> None:
    """Before the hub is asked. A corrupt or linked marker raises and is left as it is."""
    _locked(home, lambda: pending(home) or write_json(safe_path(Path(home) / PENDING_FILE), PENDING))


def turn_off_sharing(home) -> None:
    """Local sharing off first: the consent record (any content) removed as an entry. Any entry left in its place raises
    ConsentStateUnreadable, so the hub is never asked while it is still there."""
    consent.revoke_local(home)


def read_receipt(home):
    """{"kind", "receipt_id", "at"} of a well-formed saved receipt, else None. Never raises for its content."""
    try:
        data = read_private_json(Path(home) / RECEIPT_FILE)
    except (StewardError, OSError, ValueError):
        return None
    if (type(data) is not dict or data.keys() != {"schema", "kind", "receipt_id", "at"} or type(data["schema"]) is not int
            or data["schema"] != 1 or data["kind"] != KIND or type(data["receipt_id"]) is not str
            or not _RECEIPT_ID.match(data["receipt_id"]) or type(data["at"]) is not int):
        return None
    return {"kind": KIND, "receipt_id": data["receipt_id"], "at": data["at"]}


def save_receipt(home, receipt_id, at) -> None:
    """After a clean wipe only. Atomic; a linked receipt path raises (the caller reports it as not saved)."""
    if type(receipt_id) is not str or not _RECEIPT_ID.match(receipt_id) or type(at) is not int:
        raise ValueError("A receipt is 32 lowercase hex characters and the hub's epoch ms.")
    record = {"schema": 1, "kind": KIND, "receipt_id": receipt_id, "at": at}
    _locked(home, lambda: write_json(safe_path(Path(home) / RECEIPT_FILE), record))


def clear_receipt(home) -> bool:
    """Remove a saved receipt as an entry (an older receipt is never mistaken for the latest action)."""
    return _locked(home, lambda: consent._remove(home, RECEIPT_FILE))


def wipe_files(home) -> list:
    """Remove every WIPE file as an entry. Returns the names that could not be cleared, in WIPE order."""
    uncleared = []
    with consent.held(home):
        for name in WIPE:
            try:
                consent._remove(home, name)
            except (StewardError, OSError):
                uncleared.append(name)
    return uncleared
