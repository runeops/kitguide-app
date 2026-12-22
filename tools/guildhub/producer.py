"""The guild sharing producer: builds the addons.inventory share and sends it through the Gate (off by default).

tick(home, library) runs one producer step and returns a typed status; status(home) only reads. Neither ever opens
a connection itself: every request goes through guildhub.gate.Gate, whose allowlist is empty in this slice, so
the default tick refuses with hub_not_configured and sends and writes nothing.

One tick, when every gate is open:
1. At most one attempt per 15-minute slot: none within SLOT_MS after the last attempt's start on the local clock
   (a last attempt of 0 is never), and none before next_allowed_ms (a 429's Retry-After). A clock set back behind
   the last attempt, or more than SLOT_MS before next_allowed_ms, sends nothing that tick: it rebases the slot to
   the clock as it is now (last attempt = now, next_allowed_ms no later than now + SLOT_MS) and returns the
   current status, so a setback of any size neither bypasses the slot or Retry-After nor blocks ticks for longer
   than SLOT_MS. A rebase that cannot be written is state_unreadable. The attempt's start is recorded before
   anything is sent; if that
   record cannot be written, nothing is sent this tick (state_unreadable). The same holds for every state read
   or write in the tick, also after a hub answer (a 401 auth_stale whose clock offset cannot be saved is not
   re-signed): the tick returns state_unreadable and sends nothing further. It never raises for it.
2. The inventory is read from the library (inventory_entries) and its content digest (sha256 of the section
   without its stamps) compared with the last accepted upload's, which is bound to the guild id and device id it
   was stored for. Changed, never accepted, or accepted for another guild or device: upload the guildhub-share v1
   document, after tools/guildhub/reader.validate_share passed (a failing document is never sent: status
   invalid_document with reason codes only). Unchanged for this guild and device: a heartbeat with an empty body,
   but only while the hub surely still holds that upload: it is under 24 hours old (RENEW_MS) and its last known
   expiry is more than 24 hours away, both on the corrected clock (local + clock_offset_ms). An upload 24 hours
   old or more, or an expiry unknown, passed or within 24 hours, is uploaded again: the hub deletes a section 30
   days after the last accepted upload or heartbeat and never extends an expired one, and a heartbeat's success
   does not say whether anything was renewed.
3. Answers: upload 200 with every section's result "stored" records the digest for this guild and device, with
   the hub's received_at and expires_at (status sharing); a "kept_newer" result (the hub kept a newer copy)
   records nothing and forgets the last accepted upload, so the next slot uploads again (status kept_newer, never
   sharing); an upload 200 without readable section results is unreadable_response; heartbeat 200 slot_taken
   true is sharing and moves the known expiry to the corrected clock as it was sent + 30 days (EXPIRY_MS),
   slot_taken false a quiet no-op; 429 upload_throttled waits Retry-After;
   401 auth_invalid latches signed_out for this device id (persisted; only a new device id clears it); 401
   auth_stale takes the clock offset from Date and re-signs once, but only when the next stamp is inside the hub's
   5-minute window (Gate.can_resign); otherwise the attempt ends as waiting, reason auth_stale, and the next slot
   tries again with a new stamp; 401 auth_replayed re-signs once; 500
   internal_error re-signs at most twice; anything else (403 consent_required, guild_frozen, guild_closed,
   member_pending, member_suspended, 422, 400, 413, 503, a lost answer) ends the attempt with the code only.
   Every re-sign is a new Gate call: a new timestamp and new bytes, never the same bytes again.

Entries (catalog sections[].entries[]), from what the library already knows, never invented:
- one per managed package, at its own folder (collection_recipe.primary_folder; a package whose own folder is
  unknown is left out), managed true; and one per other AddOns folder (Library.inventory's unmanaged list),
  managed false;
- family: the folder name lowercased, when that is a catalog family key; a folder name that is not (for example
  "!Name" or "Name.Sub") is left out and counted in `omitted`, never rewritten into another key;
- version: the TOC Version when it is a catalog version token (and has no run of 11 digits), else null with
  no_version_line, not_a_version_token or unreadable;
- forever_compatible: whether the TOC's Interface lists this game's interface (and its load-type rules allow
  Forever), null with no_interface_line, interface_not_recognized (no numeric interface) or unreadable.
"""
from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
import json
import re

from addon_files import StewardError, is_link
from collection_recipe import primary_folder
from portable_steward.library import words

from guildhub import device_key, gate as gate_module, pairing_state, reader, signing
from guildhub.sharing_state import StateBusy, StateUnreadable

SLOT_MS = 15 * 60 * 1000
RENEW_MS = 24 * 60 * 60 * 1000  # heartbeat only inside 24 hours of the stored upload and outside 24 hours of its expiry
EXPIRY_MS = 30 * 24 * 60 * 60 * 1000  # the hub deletes a section 30 days after the last accepted upload or heartbeat
KIND = "addons.inventory"
SOURCE = "addon_files"
GENERATED_BY = "addonwell"
CONFIDENCE = "verified"
_LONG_NUMBER = re.compile(r"[0-9]{11}")
RETRIES = {"auth_stale": 1, "auth_replayed": 1, "internal_error": 2}
# Gate refusal -> UI state.
REFUSAL_STATES = {"hub_not_configured": "off", "not_https": "off", "query_in_url": "off", "not_paired": "not_paired",
                  "signed_out": "signed_out", "no_consent": "no_consent"}


def _catalog_patterns():
    """The family and version patterns of the vendored catalog (one source of truth), or never-matching ones."""
    try:
        catalog = json.loads(reader.CATALOG_PATH.read_bytes())
        fields = {f["path"]: f for s in catalog["sections"] if s["kind"] == KIND for f in s["fields"]}
        family = fields["sections[].entries[].family"]
        version = fields["sections[].entries[].version"]
        return (re.compile(family["pattern"][1:-1]), family["max_length"], re.compile(version["pattern"][1:-1]),
                version["max_length"])
    except Exception:  # noqa: BLE001 - fail closed: nothing matches, and the reader refuses the document anyway
        never = re.compile(r"(?!)")
        return never, 0, never, 0


FAMILY, FAMILY_MAX, VERSION, VERSION_MAX = _catalog_patterns()


def _version(fields):
    if not fields:
        return None, "unreadable"
    raw = fields.get("version")
    if raw is None:
        return None, "no_version_line"
    token = raw.strip()
    if len(token) <= VERSION_MAX and VERSION.fullmatch(token) and not _LONG_NUMBER.search(token):
        return token, None
    return None, "not_a_version_token"


def _forever(fields, compatible):
    if not fields:
        return None, "unreadable"
    interfaces = fields.get("interface-camelot", fields.get("interface"))
    if interfaces is None:
        return None, "no_interface_line"
    tokens = words(interfaces)
    if not tokens or not all(token.isdigit() for token in tokens):
        return None, "interface_not_recognized"
    return bool(compatible), None


def _entry(library, directory, family, managed):
    fields, compatible = {}, False
    if directory is not None and not is_link(directory):
        fields, compatible = library.toc_fields(directory)
    version, version_reason = _version(fields)
    forever, forever_reason = _forever(fields, compatible)
    entry = {"family": family, "version": version}
    if version is None:
        entry["version_unknown_reason"] = version_reason
    entry["managed"] = managed
    entry["forever_compatible"] = forever
    if forever is None:
        entry["unknown_reason"] = forever_reason
    return entry


def inventory_entries(library):
    """(entries sorted by family, number of addons left out because they have no catalog family key)."""
    state = library.read()
    folders = library.folders()
    packages, external = library.inventory(state=state, folders=folders)
    candidates = [(primary_folder(package), True) for package in packages.values()]
    candidates += [(folder, False) for folder, _name, _version in external]
    entries, omitted, seen = [], 0, set()
    for folder, managed in candidates:
        family = folder.lower() if isinstance(folder, str) else None
        if family is None or len(family) > FAMILY_MAX or not FAMILY.fullmatch(family) or family in seen:
            omitted += 1
            continue
        seen.add(family)
        entries.append(_entry(library, folders.get(folder.casefold()), family, managed))
    entries.sort(key=lambda entry: entry["family"])
    return entries, omitted


def stamp(ms):
    """RFC 3339 UTC with milliseconds, ending in Z."""
    seconds, millis = divmod(int(ms), 1000)
    return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S") + f".{millis:03d}Z"


def _section(entries):
    return {"kind": KIND, "section_version": 1, "consent_group": KIND, "source": SOURCE, "confidence": CONFIDENCE,
            "entries": entries}


def build_document(entries, *, observed_ms, generated_ms) -> bytes:
    """The guildhub-share v1 document bytes (compact JSON, catalog field order)."""
    section = {"kind": KIND, "section_version": 1, "consent_group": KIND, "observed_at": stamp(observed_ms),
               "source": SOURCE, "confidence": CONFIDENCE, "entries": entries}
    document = {"format": "guildhub-share", "schema_version": 1, "generated_by": GENERATED_BY,
                "generated_at": stamp(generated_ms), "sections": [section]}
    return json.dumps(document, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


def section_digest(entries) -> str:
    """sha256 of the section's content without its stamps (generated_at, observed_at)."""
    text = json.dumps(_section(entries), sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _status(state, reason=None, *, reasons=(), source=None, observed_at=None, received_at=None, expires_at=None):
    return {"state": state, "reason": reason, "reasons": list(reasons), "source": source, "observed_at": observed_at,
            "received_at": received_at, "expires_at": expires_at}


def _refused(code):
    return _status(REFUSAL_STATES.get(code, "error"), code)


_PERSISTED = {"sharing", "kept_newer", "waiting", "error", "signed_out"}


def _current(state, device_id, identity):
    saved = state.get("status")
    if not isinstance(saved, dict) or saved.get("state") not in _PERSISTED:
        return _status("ready")
    if saved["state"] == "signed_out" and state.get("signed_out_device") != device_id:
        return _status("ready")  # that latch was for another device and is gone
    if saved["state"] == "sharing" and state.get("accepted_for") != identity:
        return _status("ready")  # shared for another guild or device: this one has not uploaded yet
    keys = ("reason", "reasons", "source", "observed_at", "received_at", "expires_at")
    return _status(saved["state"], **{k: saved.get(k) for k in keys if k != "reasons"}, reasons=saved.get("reasons") or ())


def default_gate(home, *, key_store=None):
    """Production: HUB_ORIGINS (empty, so it sends nothing), the urllib transport and the paired device credential,
    read at each call: the saved guild id (none: no credential, the key store unread), then the stored device key
    (key_store None: device_key's default store), signing via device_key.sign. Never creates, rotates or deletes a
    key; any problem reading either is no credential (not_paired), never raised."""
    def credentials():
        try:
            guild_id = pairing_state.load_guild_id(home)
            identity = None if guild_id is None else device_key.public_identity(store=key_store)
            if identity is None:
                return None
            return signing.DeviceCredential(base64.urlsafe_b64decode(identity.public_key + "="), guild_id,
                                            lambda message: device_key.sign(message, store=key_store))
        except Exception:  # noqa: BLE001 - fail closed: not_paired
            return None
    return gate_module.Gate(home, credentials=credentials)


def _gate(home, key_store):
    """default_gate(home) exactly as before when no key store is passed (callers and tests may replace it)."""
    return default_gate(home) if key_store is None else default_gate(home, key_store=key_store)


def status(home, *, gate=None, key_store=None) -> dict:
    """The current typed status. Reads only: never signs, sends or writes."""
    g = gate or _gate(home, key_store)
    refused = g.refusal()
    if refused:
        return _refused(refused)
    try:
        return _current(g.store.load(), g.device_id(), g.identity())
    except StateUnreadable:
        return _refused("state_unreadable")


def _save(g, **changes):
    """Write changes to the state file. Any failure, a write that would leave the file malformed included, is
    StateUnreadable, which ends the tick with state_unreadable before anything further is sent."""
    try:
        g.store.update(lambda state: state.update(**changes))
    except ValueError as error:
        raise StateUnreadable("state_unreadable") from error


def _record(g, value, **changes):
    _save(g, status=value, **changes)
    return value


def _document(g, entries, observed_local_ms):
    offset = g.store.load()["clock_offset_ms"]  # StateUnreadable ends the tick: nothing is sent
    body = build_document(entries, observed_ms=observed_local_ms + offset, generated_ms=g.clock() + offset)
    result = reader.validate_share(body)
    if not result["ok"]:
        return None, None, sorted({reason["code"] for reason in result["reasons"]})
    return body, stamp(observed_local_ms + offset), None


def _renewable(state, corrected_now):
    """Whether a heartbeat surely renews the stored upload: under 24 hours old, and its known expiry more than 24
    hours away, on the corrected clock. Anything unknown, or a clock before the upload, is not."""
    accepted_at, expires = state["accepted_at_ms"], state["expires_ms"]
    return (accepted_at is not None and expires is not None and 0 <= corrected_now - accepted_at < RENEW_MS
            and expires - corrected_now > RENEW_MS)


def tick(home, library, *, gate=None, key_store=None) -> dict:
    """One producer step. Returns the typed status; sends only through the Gate, and only when every gate is open.

    Never raises for a state-file problem: any state read or write in the tick that fails (StateUnreadable, or a
    write that would leave the file malformed) ends it with state_unreadable, and nothing further is sent."""
    g = gate or _gate(home, key_store)
    refused = g.refusal()  # a closed gate answers before the lock file is ever created or taken
    if refused:
        return _refused(refused)
    try:
        with g.store.lock:
            return _tick(g, library)
    except StateBusy:
        return _refused("state_busy")
    except StateUnreadable:
        return _refused("state_unreadable")


def _tick(g, library):
    refused = g.refusal(clear_stale_latch=True)
    if refused:
        return _refused(refused)
    state = g.store.load()
    device_id, identity = g.device_id(), g.identity()
    now = g.clock()
    next_allowed, last_attempt = state["next_allowed_ms"], state["last_attempt_ms"]
    if last_attempt > now or next_allowed - now > SLOT_MS:
        # The clock was set back: rebase the slot to it and send nothing this tick, so the next attempt is at least
        # SLOT_MS away (never twice in one slot, never before a real Retry-After) and never further than SLOT_MS.
        _save(g, last_attempt_ms=now, next_allowed_ms=min(next_allowed, now + SLOT_MS) if next_allowed else 0)
        return _current(state, device_id, identity)
    if now < next_allowed or (last_attempt and now < last_attempt + SLOT_MS):
        return _current(state, device_id, identity)
    if library is None:
        return _record(g, _status("error", "library_unavailable"))
    try:
        entries, _omitted = inventory_entries(library)
    except (StewardError, OSError, ValueError, KeyError, TypeError):
        return _record(g, _status("error", "library_unavailable"))
    digest = section_digest(entries)
    upload = (digest != state["accepted_digest"] or identity != state["accepted_for"]
              or not _renewable(state, now + state["clock_offset_ms"]))
    if upload:
        _, _, problems = _document(g, entries, now)
        if problems:
            return _record(g, _status("error", "invalid_document", reasons=problems))
    _save(g, last_attempt_ms=now)  # the slot is taken before anything leaves; unrecorded, a later tick could send again in it
    retries = dict(RETRIES)
    while True:
        try:
            sent_at = g.corrected_now()  # StateUnreadable ends the tick: nothing is sent
            if upload:
                body, observed_at, problems = _document(g, entries, now)
                if problems:
                    return _record(g, _status("error", "invalid_document", reasons=problems))
                response = g.upload(body)
            else:
                response = g.heartbeat()
        except gate_module.GateRefused as refusal:
            return _refused(refusal.code)
        if response.ok:
            if upload:
                if not response.results:
                    return _record(g, _status("error", "unreadable_response"))
                if all(result == "stored" for result in response.results):
                    accepted_at = response.received_at if response.received_at is not None else sent_at
                    return _record(g, _status("sharing", source=SOURCE, observed_at=observed_at,
                                              received_at=response.received_at, expires_at=response.expires_at),
                                   accepted_digest=digest, accepted_for=identity, accepted_at_ms=accepted_at,
                                   expires_ms=response.expires_at)
                # kept_newer: the hub holds a newer copy, not this one. Nothing counts as accepted any more.
                return _record(g, _status("kept_newer", "kept_newer", received_at=response.received_at,
                                          expires_at=response.expires_at), accepted_digest=None, accepted_for=None,
                               accepted_at_ms=None, expires_ms=None)
            current = g.store.load()
            previous = _current(current, device_id, identity)
            if response.slot_taken:  # the hub renewed this live upload to its clock + 30 days, no earlier than sent_at's
                expires = max(value for value in (current["expires_ms"], sent_at + EXPIRY_MS) if value is not None)
                return _record(g, {**previous, "state": "sharing", "reason": None, "reasons": [], "expires_at": expires},
                               expires_ms=expires)
            return previous  # slot already taken: a no-op, not an error
        code = response.error or "unrecognized_error"
        if response.status == 401 and code == "auth_invalid":
            return _record(g, _status("signed_out", "signed_out"), signed_out_device=device_id)
        if retries.get(code, 0) > 0 and (code != "auth_stale" or response.date_ms is not None):
            retries[code] -= 1
            if code == "auth_stale":  # an offset that cannot be saved ends the tick here: no re-sign
                _save(g, clock_offset_ms=response.date_ms - g.clock())
                if not g.can_resign():  # the next stamp is outside the hub's window: wait for a later slot
                    return _record(g, _status("waiting", code))
            continue
        if response.status == 429 and code == "upload_throttled":
            wait_ms = (response.retry_after_s or SLOT_MS // 1000) * 1000
            return _record(g, _status("waiting", code), next_allowed_ms=g.clock() + wait_ms)
        return _record(g, _status("error", code))


def failure_status(error) -> dict:
    """The typed status for an exception out of tick or status (the desktop bridge's guard): never its text."""
    return _refused("state_unreadable" if isinstance(error, StateUnreadable) else "sharing_failed")
