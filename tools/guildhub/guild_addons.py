"""Fail-closed reader for the hub's guild addon matrix (guild-addons-matrix/1, Ring 0 #12 slice 12a, dark).

parse(bytes) -> (matrix, None) | (None, reason), never raises; classify(status, ok, error, matrix) -> (state, reason,
next), table 8.2; refusal() -> reader_disabled (READER_ID on the local kill list) | reader_unavailable | None. The
addons.inventory patterns, lengths, enums and entry cap come from the vendored catalog, sha256-pinned at load: a
missing, changed or reshaped catalog leaves no rules (reader_unavailable). All or nothing: any kept-field violation
fails the whole response. Other section kinds are dropped unread, a sharer left with none is dropped, unknown keys are
never copied, duplicate JSON keys are rejected (not last-wins). member_id stays the hub's opaque 32 hex id. Memory only.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re

READER_ID = "guild-addons-matrix/1"
KILLED_READERS: frozenset = frozenset()  # local kill switch, empty by default
CATALOG_SHA256 = "d11d41d2bd791e2d16076d6e2635970786bd134f7ead5a530a46930ebfc73ff3"
CATALOG_PATH = Path(__file__).resolve().parent / "vendor" / "v1" / "catalog.json"
MAX_BYTES = 4 * 1024 * 1024  # gate.MATRIX_MAX_BYTES (a test pins them equal)
KIND, MAX_SHARERS, MAX_STAMP = "addons.inventory", 999, 8_640_000_000_000_000  # hub: 1,000 rows is 500; largest JS Date
ROLES, STALE_BANDS = frozenset({"member", "officer", "owner"}), frozenset({"fresh", "aging", "stale"})
SECTION_UNKNOWN = frozenset({"not_in_catalog", "unreadable"})
_MEMBER = re.compile(r"[0-9a-f]{32}")
_RETRY_401 = frozenset({"auth_missing", "auth_stale", "auth_replayed"})


class _Bad(Exception):
    pass


def _need(condition):
    if not condition:
        raise _Bad


def _load(path=CATALOG_PATH, sha256=CATALOG_SHA256):
    """The addons.inventory rules from the catalog file, or None (fail closed) on any problem."""
    try:
        raw = Path(path).read_bytes()
        _need(hashlib.sha256(raw).hexdigest() == sha256)
        section = next(s for s in json.loads(raw)["sections"] if s["kind"] == KIND and s["section_version"] == 1)
        fields = {f["path"].split(".")[-1]: f for f in section["fields"]}
        rules = {name: (re.compile(fields[name]["pattern"]), fields[name]["max_length"]) for name in ("observed_at", "family", "version")}
        rules.update({name: frozenset(fields[name]["enum"]) for name in ("source", "confidence", "version_unknown_reason", "unknown_reason")})
        rules["max_entries"] = fields["entries"]["max_items"]
        _need(all(type(v) is int for v in (rules["max_entries"], *(rules[n][1] for n in ("observed_at", "family", "version")))))
        return rules
    except Exception:  # noqa: BLE001 - missing file, changed bytes, other shape: no rules
        return None


_RULES = _load()


def refusal():
    """The reader's own refusal before anything is signed or sent, or None."""
    return "reader_disabled" if READER_ID in KILLED_READERS else "reader_unavailable" if _RULES is None else None


def _enum(value, allowed):
    return type(value) is str and value in allowed


def _text(value, rule):  # fullmatch: a trailing newline never passes the catalog's "$"
    return type(value) is str and len(value) <= rule[1] and rule[0].fullmatch(value) is not None


def _int(value, low=0, high=MAX_STAMP):
    return type(value) is int and low <= value <= high  # bool is never an int here


def _unique_keys(pairs):
    _need(len({key for key, _ in pairs}) == len(pairs))
    return dict(pairs)


def whole(text):  # json parse_int: any int exactly, though int() refuses over sys.get_int_max_str_digits() (>= 640)
    half = len(text) // 2  # split under 640 chars; the cost is the 4 MiB cap's, like int() with no limit
    return int(text) if len(text) <= 600 else -whole(text[1:]) if text[0] == "-" else whole(text[:-half]) * 10 ** half + whole(text[-half:])


def _entry(e, r):
    _need(type(e) is dict and _text(e.get("family"), r["family"]) and type(e.get("managed")) is bool
          and "version" in e and "forever_compatible" in e)
    version, version_reason = e["version"], e.get("version_unknown_reason")
    forever, forever_reason = e["forever_compatible"], e.get("unknown_reason")
    # catalog present_iff_null: the reason KEY is present iff the value is null (an explicit null reason is a violation)
    _need(("version_unknown_reason" in e) is (version is None) and ("unknown_reason" in e) is (forever is None))
    _need(_enum(version_reason, r["version_unknown_reason"]) if version is None else _text(version, r["version"]))
    _need(_enum(forever_reason, r["unknown_reason"]) if forever is None else type(forever) is bool)
    return {"family": e["family"], "version": version, "version_unknown_reason": version_reason, "managed": e["managed"],
            "forever_compatible": forever, "unknown_reason": forever_reason}


def _section(s, r):
    reason = s.get("unknown_reason")  # its key present, even as null, means an unknown section (null fails the enum)
    _need(s.get("consent_group") == KIND and _int(s.get("age_ms"), high=float("inf"))  # age_ms: any int >= 0 (8.3)
          and all(k in s for k in ("audience", "source", "confidence", "data"))  # null, never absent
          and all(_int(s.get(k)) for k in ("received_at", "refreshed_at", "expires_at"))
          and _enum(s.get("stale_band"), STALE_BANDS) and _text(s.get("observed_at"), r["observed_at"]))
    if "unknown_reason" not in s:  # readable
        _need(s.get("audience") == "guild" and all(_int(s.get(k), 1, 1) for k in ("catalog_version", "section_version"))
              and (s.get("source") is None or _enum(s["source"], r["source"]))
              and (s.get("confidence") is None or _enum(s["confidence"], r["confidence"])))
        data = s.get("data")
        _need(type(data) is dict and type(data.get("entries")) is list and len(data["entries"]) <= r["max_entries"])
        entries = tuple(_entry(e, r) for e in data["entries"])
        _need(len({e["family"] for e in entries}) == len(entries))
    else:  # unknown: the hub could not read it; kept with its reason, never as zero entries
        _need(_enum(reason, SECTION_UNKNOWN) and s.get("audience") in ("guild", None)
              and all(type(s.get(k)) is int for k in ("catalog_version", "section_version"))
              and all(s.get(k) is None for k in ("source", "confidence", "data")))
        entries = None
    return {"kind": KIND, "source": s.get("source"), "confidence": s.get("confidence"), "observed_at": s["observed_at"],
            "age_ms": s["age_ms"], "stale_band": s["stale_band"], "unknown_reason": reason, "entries": entries}


def _matrix(doc, r):
    _need(type(doc) is dict and doc.get("ok") is True and _int(doc.get("served_at")))
    viewer, sharers = doc.get("viewer"), doc.get("sharers")
    _need(type(viewer) is dict and _enum(viewer.get("role"), ROLES) and type(sharers) is list and len(sharers) <= MAX_SHARERS)
    kept, seen, selves = [], set(), 0
    for sharer in sharers:
        _need(type(sharer) is dict and type(sharer.get("member_id")) is str and _MEMBER.fullmatch(sharer["member_id"])
              and sharer["member_id"] not in seen and type(sharer.get("is_self")) is bool)
        seen.add(sharer["member_id"])
        selves += sharer["is_self"]
        sections = sharer.get("sections")
        _need(type(sections) is list and 1 <= len(sections) <= 8 and all(type(s) is dict and type(s.get("kind")) is str for s in sections))
        inventory = [_section(s, r) for s in sections if s["kind"] == KIND]  # any other kind: dropped unread
        _need(len(inventory) <= 1)
        if inventory:
            kept.append({"member_id": sharer["member_id"], "is_self": sharer["is_self"], "sections": tuple(inventory)})
    _need(selves <= 1)
    return {"served_at": doc["served_at"], "viewer_role": viewer["role"], "sharers": tuple(kept)}


def parse(data):
    """A 200 body (bytes) -> (typed matrix, None), or (None, reason). Never raises."""
    if refusal():
        return None, refusal()
    try:
        _need(type(data) is bytes and len(data) <= MAX_BYTES)
        doc = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_keys, parse_int=whole, parse_constant=lambda _: _need(False))
        return _matrix(doc, _RULES), None
    except Exception:  # noqa: BLE001 - bad UTF-8 or JSON, deep nesting (RecursionError), NaN, any violation
        return None, "unreadable_response"


def classify(status, ok, error, matrix):
    """(state, reason, next) of one Gate answer, by (HTTP status, code) together (table 8.2). `error` is a Gate
    HubResponse error: a known hub code, unrecognized_error, unreadable_response or network_error, never body text."""
    if status == 0:
        return "unknown", "network_error", "retry"
    if status == 200 and ok and matrix is not None:
        return "ready", None, None
    if status == 200 and (ok or error == "unreadable_response"):
        return "unknown", "unreadable_response", "retry"
    code = error if type(error) is str and error != "unreadable_response" else "unrecognized_error"
    if status == 429 or (status == 401 and code in _RETRY_401) or (status == 500 and code == "internal_error"):
        return "unknown", code, "retry"
    if status == 401 and code == "auth_invalid":
        return "signed_out", code, None  # read-only: no wipe, no latch
    if status == 403 and code in ("member_pending", "member_suspended"):
        return code, code, None
    if status == 503 and code == "hub_not_configured":
        return "off", code, None
    return "refused", code, None
