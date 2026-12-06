"""The member's local consent grant for guild sharing (KITGUIDE section 2: sharing is opt-in).

One JSON record, `guild-sharing-consent.json`, in the App's own data folder (the engine's --home):

    {"format": "kitguide-consent", "schema_version": 1,
     "grants": [{"consent_group": "addons.inventory", "catalog_version": 1, "section_version": 1,
                 "granted_at_ms": 1800000000000}]}

has_consent is True only for an exact grant of addons.inventory at catalog_version 1 and section_version 1 (the
vendored catalog v1). A missing, linked, unreadable or malformed record, or a grant at any other group or version,
means no consent. The record is read link-safely (sharing_state.read_private_json).

This slice adds only the reader and write_grant_record, which only tests call. The grant and revoke UI, and
their hub calls, are slice (b).
"""
from __future__ import annotations

from pathlib import Path
import time

from addon_files import StewardError, safe_path, write_json

from guildhub.sharing_state import read_private_json

CONSENT_FILE = "guild-sharing-consent.json"
FORMAT = "kitguide-consent"
CONSENT_GROUP = "addons.inventory"
CATALOG_VERSION = 1
SECTION_VERSION = 1
_GRANT_KEYS = {"consent_group", "catalog_version", "section_version", "granted_at_ms"}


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
