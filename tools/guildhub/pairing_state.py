"""guild-pairing.json in the App data folder: exactly {"schema": 1, "guild_id": <32 lowercase hex>} or no file. Never a key,
code, invite or URL. Link-safe reads; anything else is PairingStateUnreadable, never overwritten. Atomic, locked writes."""
from __future__ import annotations

import os
from pathlib import Path
import re

from addon_files import StewardError, safe_path, write_json
from guildhub.sharing_state import lock_for, read_private_json

FILE = "guild-pairing.json"
_GUILD = re.compile(r"[0-9a-f]{32}\Z")


class PairingStateUnreadable(Exception):
    code = "pairing_state_unreadable"


def load_guild_id(home) -> str | None:
    path = Path(home) / FILE
    try:
        data = read_private_json(path)
    except (StewardError, OSError, ValueError) as error:
        raise PairingStateUnreadable(PairingStateUnreadable.code) from error
    if data is None and not os.path.lexists(path):  # a file holding JSON null is not a missing file
        return None
    if (type(data) is not dict or data.keys() != {"schema", "guild_id"} or type(data["schema"]) is not int
            or data["schema"] != 1 or type(data["guild_id"]) is not str or not _GUILD.match(data["guild_id"])):
        raise PairingStateUnreadable(PairingStateUnreadable.code)
    return data["guild_id"]


def _locked(home, work):
    lock = lock_for(home)
    lock.acquire()
    try:
        return work(safe_path(Path(home) / FILE))
    except (StewardError, OSError) as error:
        raise PairingStateUnreadable(PairingStateUnreadable.code) from error
    finally:
        lock.release()


def save_guild_id(home, guild_id) -> None:
    """Atomic. A corrupt or linked file raises (from load_guild_id, under the lock) before anything is written."""
    if type(guild_id) is not str or not _GUILD.match(guild_id):
        raise ValueError("A guild id is 32 lowercase hex characters.")
    _locked(home, lambda path: (load_guild_id(home), write_json(path, {"schema": 1, "guild_id": guild_id})))


def clear_pairing(home) -> bool:
    """Remove the file (Leave / Forget): True if removed, False if none. A linked path is refused, never followed."""
    return _locked(home, lambda path: os.path.lexists(path) and (os.unlink(path) or True))  # under the lock: no race
