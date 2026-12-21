"""The Gate: the only code that opens a connection to the guild hub (KITGUIDE section 5).

Typed operations only, to fixed paths on an allowlisted https origin:

    Gate(home).upload(document_bytes) -> HubResponse    POST /v1/upload     (H-05b2), body <= 262,144 bytes
    Gate(home).heartbeat()            -> HubResponse    POST /v1/heartbeat  (H-05c), empty body
    Gate(home).pair(...), .device_status(...): /v1/devices/pair, /v1/devices/me (GET, no body), via Gate._open_pairing
    Gate(home).consent_grant(...), .consent_revoke(...), .my_consents(...): /v1/consent/grant, /v1/consent/revoke (the
        exact CONSENT_BODY), /v1/me (GET, no body). Like pairing: origin checks and the credential passed for this
        guild, no local consent and no signed-out latch (the hub answers 401), through the same Gate._send.
    Gate(home).forget_me(...): POST /v1/me/forget, body exactly {} (slice 11a), the same pairing-style opener. Its 200 is
        ok only as the typed receipt (ok true, kind "self_forget", 32 lowercase hex receipt_id, int at), else unreadable.
    Gate(home).guild_addons(...): GET /v1/guild/addons, no body (slice 12a, dark): the pairing-style opener (no local
        consent; pending revoke ignored), then Gate._matrix_guards. Only this route reads up to MATRIX_MAX_BYTES; its
        200 is guild_addons.parse's whole typed matrix (HubResponse.matrix), else unreadable_response.

Before anything is signed or sent, Gate._open refuses with GateRefused(code), and the transport is never called,
when any of these is off (in this order): the origin is in the allowlist (HUB_ORIGINS, empty in this slice, so
production sends nothing: hub_not_configured); the origin is a bare https origin (not_https); the final URL has no
"?" or "#" at all, a bare trailing "?" included (query_in_url); a device credential exists (not_paired); the
device is not latched signed out (signed_out; a latch for another device id is cleared); and the member's local
consent grant is exactly addons.inventory at catalog v1 and section v1 (no_consent). An unreadable state file (or
an unreadable lock file) is state_unreadable; a home lock another process or thread held for the whole wait
(sharing_state.LOCK_WAIT_SECONDS, longer than TIMEOUT_SECONDS) is state_busy.

Timestamps (device-auth "(b)", "(a)", "(c)"), three rules. One lock per App data folder, held across threads and processes
(sharing_state.StateStore.lock: a thread lock plus an OS file lock), serializes signed requests in timestamp order;
it is held from the checks and the read-assign-persist step through the transport's answer:
1. Assign: each request uses max(now_ms + clock_offset_ms, last_sent_ms + 1), persisted as last_sent_ms before the
   request leaves. A request is never re-sent by the Gate: a retry is a new call, so a new timestamp.
2. One give-back: last_sent_ms returns to the floor it had before a request only when the hub answered 401
   auth_stale (refused before anything was recorded, so not consumed: device-auth "(a)") and the stamp was above
   floor + 1, meaning it came from the clock. Every other stamp stays used: a floor + 1 stamp, auth_missing, any
   other answer, and no answer (a lost response may have been accepted).
3. Guarded re-sign: can_resign() is whether the next stamp (at least last_sent_ms + 1) is within WINDOW_MS (the
   hub's 5 minutes) of the corrected clock. After auth_stale the producer saves the offset from Date and re-signs
   only then; otherwise it waits for a later slot.
Two accepted limits follow. A stamp that got no answer stays used, so sharing may wait until the hub's clock is
within 5 minutes of it. A stamp the hub answered auth_stale is unused and may be sent again in a later slot: its
first use at the hub (sending the same bytes of a never-accepted request again is allowed by device-auth "(a)").

The transport is injectable for tests. The default, urllib_transport, ignores proxy settings from the environment,
never follows a redirect, and has a timeout. A network failure or lost response is HubResponse(status=0,
error="network_error"). An upload's 200 lists each section's result, typed "stored" or "kept_newer"
(HubResponse.results); a section list that is empty or holds any other result is unreadable_response. Only a known
error code from the response is kept (KNOWN_ERRORS; an error that is not a string is unrecognized_error); no other response text reaches a HubResponse, a status, an
exception or a log. This module logs nothing.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
import http.client
import json
import re
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request

from guildhub import consent, forget, guild_addons, signing
from guildhub.sharing_state import StateBusy, StateStore, StateUnreadable

# The hub origins the Gate may send to. Empty in this slice: Kitguide Lead pins the production origin later.
HUB_ORIGINS: frozenset = frozenset()
UPLOAD_PATH = "/v1/upload"
HEARTBEAT_PATH = "/v1/heartbeat"
PAIR_PATH = "/v1/devices/pair"
DEVICE_PATH = "/v1/devices/me"
CONSENT_GRANT_PATH = "/v1/consent/grant"
CONSENT_REVOKE_PATH = "/v1/consent/revoke"
ME_PATH = "/v1/me"
CONSENT_PATHS = (CONSENT_GRANT_PATH, CONSENT_REVOKE_PATH, ME_PATH)
FORGET_PATH = "/v1/me/forget"
GUILD_ADDONS_PATH = "/v1/guild/addons"
CONSENT_BODY = json.dumps({"consent_group": consent.CONSENT_GROUP, "catalog_version": consent.CATALOG_VERSION,
                           "section_version": consent.SECTION_VERSION}, separators=(",", ":")).encode("ascii")
# /v1/me consents[]: exactly these typed keys are kept (any other key is dropped).
CONSENT_ITEM = {"consent_group": str, "audience": str, "catalog_version": int, "section_version": int, "granted_at": int}
BEGIN_PATHS = {"enroll": "/v1/enroll/begin", "login": "/v1/login/begin"}
_GUILD = re.compile(r"[0-9a-f]{32}\Z")
_PAIRING_CODE = re.compile(r"[0-9A-HJKMNP-TV-Z]{12}\Z")  # Crockford base32: no I, L, O or U
UPLOAD_MAX_BYTES = 262_144
TIMEOUT_SECONDS = 10
MAX_RESPONSE_BYTES = 65_536
MATRIX_MAX_BYTES = 4 * 1024 * 1024  # GUILD_ADDONS_PATH only; every other route reads MAX_RESPONSE_BYTES

# Every error code the hub contract names (docs/device-auth.md, "Error codes"). Anything else is unrecognized_error.
KNOWN_ERRORS = frozenset({
    "bad_request", "auth_missing", "auth_stale", "auth_invalid", "auth_replayed", "member_pending", "member_suspended",
    "forbidden_role", "forbidden_self", "guild_frozen", "guild_closed", "oauth_state_invalid", "oauth_denied",
    "invite_invalid", "pairing_invalid", "device_key_reused", "not_enrolled", "already_enrolled", "discord_unavailable",
    "discord_scope_mismatch", "guild_not_found", "member_not_found", "already_active", "body_too_large", "invalid_share",
    "future_stamp", "implausible_stamp", "consent_required", "unknown_consent_group", "consent_version_mismatch",
    "consent_not_granted", "upload_throttled", "rate_limited", "hub_not_configured", "matrix_too_large",
    "internal_error",
})
# The hub's timestamp window: a stamp more than 5 minutes from its clock is 401 auth_stale (device-auth "(c)").
WINDOW_MS = 5 * 60 * 1000
_RETRY_AFTER = re.compile(r"[1-9][0-9]{0,4}\Z")
# An upload's per-section result (device-auth "Upload (H-05b2)"): the hub stored this section, or kept a newer one.
SECTION_RESULTS = frozenset({"stored", "kept_newer"})


class GateRefused(Exception):
    """The Gate refused before signing or sending anything. `code` is the only detail."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class TransportRequest:
    method: str
    url: str
    headers: tuple  # ((name, value), ...)
    body: bytes = field(repr=False)
    timeout: float
    max_bytes: int = MAX_RESPONSE_BYTES  # the most body the transport may read (it reads one byte more to tell)


@dataclass(frozen=True)
class TransportResponse:
    status: int
    headers: dict  # lowercase names
    body: bytes = field(repr=False)


@dataclass(frozen=True)
class HubResponse:
    """What the producer may know about one answer: status, a known error code, and the few typed fields it uses."""

    status: int  # 0: no answer (network error or lost response)
    ok: bool
    error: str | None = None
    date_ms: int | None = None
    retry_after_s: int | None = None
    received_at: int | None = None
    expires_at: int | None = None
    slot_taken: bool | None = None
    results: tuple | None = None  # an upload's per-section results, in order: each "stored" or "kept_newer"
    device_status: str | None = None  # pairing answers only: "active" or "revoked"
    member_status: str | None = None  # pairing answers only: "pending", "active" or "suspended"
    granted_at: int | None = None  # consent grant 200 only: the hub's clock (ms)
    already_revoked: bool | None = None  # consent revoke 200 only
    consents: tuple | None = None  # /v1/me 200 only: dicts of exactly CONSENT_ITEM's keys and types
    receipt_id: str | None = None  # forget 200 only: 32 lowercase hex
    receipt_at: int | None = None  # forget 200 only: the hub's clock (ms)
    matrix: dict | None = field(default=None, repr=False)  # guild addons 200 only: guild_addons.parse's typed matrix


LOST = HubResponse(status=0, ok=False, error="network_error")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # urllib then raises HTTPError with the 3xx status, which is returned as an answer


def urllib_transport(request: TransportRequest) -> TransportResponse:
    """POST with urllib: no proxies from the environment, no redirects, a timeout. Raises OSError on no answer."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect(),
                                         urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    outgoing = urllib.request.Request(request.url, data=None if request.method == "GET" else request.body, method=request.method, headers=dict(request.headers))
    try:
        with opener.open(outgoing, timeout=request.timeout) as answer:
            return TransportResponse(answer.status, {k.lower(): v for k, v in answer.headers.items()},
                                     answer.read(request.max_bytes + 1))
    except urllib.error.HTTPError as answer:
        try:
            body = answer.read(request.max_bytes + 1)
        finally:
            answer.close()
        return TransportResponse(answer.code, {k.lower(): v for k, v in (answer.headers or {}).items()}, body)
    except (http.client.HTTPException, ValueError) as error:
        raise OSError("no answer") from error


def _date_ms(value):
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        return None
    if parsed is None or parsed.tzinfo is None:
        return None
    return int(parsed.timestamp() * 1000)


def _consent_fields(path, body):
    """A consent route's typed fields from a 200 body, or None (unreadable). Never a receipt id or other text."""
    if path == CONSENT_GRANT_PATH:
        return {"granted_at": body["granted_at"]} if type(body.get("granted_at")) is int else None
    if path == CONSENT_REVOKE_PATH:
        return {"already_revoked": body.get("already_revoked") is True}
    items = body.get("consents")
    if type(items) is not list or not all(type(i) is dict and all(type(i.get(k)) is t for k, t in CONSENT_ITEM.items())
                                          and all(i[k].isascii() and 0 < len(i[k]) <= 64 for k in ("consent_group", "audience"))
                                          for i in items):
        return None
    return {"consents": tuple({k: i[k] for k in CONSENT_ITEM} for i in items)}


def parse_response(raw: TransportResponse, *, success=(200,), retry_after_max=900, status_field=None,
                   consent_path=None, forget=False, matrix=False) -> HubResponse:
    """Reads only typed fields. The body's text never leaves this function except as a known error code."""
    headers = raw.headers or {}
    retry = headers.get("retry-after")
    common = {"status": raw.status, "date_ms": _date_ms(headers.get("date")) if headers.get("date") else None,
              "retry_after_s": int(retry) if isinstance(retry, str) and _RETRY_AFTER.match(retry) and int(retry) <= retry_after_max else None}
    try:
        body = json.loads(raw.body.decode("utf-8"), parse_int=str if matrix else None) if len(raw.body) <= (MATRIX_MAX_BYTES if matrix else MAX_RESPONSE_BYTES) else None
    except (UnicodeDecodeError, ValueError, RecursionError):  # matrix: its own cap for every status; ints unread here (parse's)
        body = None
    if forget and raw.status == 200:  # only the typed receipt: any other 200 body is unreadable, never a refusal
        if (type(body) is dict and body.get("ok") is True and body.get("kind") == "self_forget" and type(body.get("at")) is int
                and type(body.get("receipt_id")) is str and _GUILD.match(body["receipt_id"])):  # the same 32 lowercase hex
            return HubResponse(ok=True, receipt_id=body["receipt_id"], receipt_at=body["at"], **common)
        return HubResponse(ok=False, error="unreadable_response", **common)
    if matrix and raw.status == 200:  # the whole typed matrix, a 200 ok:false code, or unreadable: never partial
        typed = guild_addons.parse(raw.body)[0]
        if typed is not None:
            return HubResponse(ok=True, matrix=typed, **common)
        if type(body) is not dict or body.get("ok") is not False:
            return HubResponse(ok=False, error="unreadable_response", **common)
    if type(body) is not dict or type(body.get("ok")) is not bool:
        return HubResponse(ok=False, error="unreadable_response", **common)
    if not body["ok"]:
        code = body.get("error")
        known = type(code) is str and code in KNOWN_ERRORS  # a list or object is never looked up
        return HubResponse(ok=False, error=code if known else "unrecognized_error", **common)
    if raw.status not in success:
        return HubResponse(ok=False, error="unreadable_response", **common)
    if consent_path:  # before the upload fields: /v1/me also has a "sections" key
        fields = _consent_fields(consent_path, body)
        return HubResponse(ok=False, error="unreadable_response", **common) if fields is None else HubResponse(ok=True, **common, **fields)
    fields = {}
    if status_field:  # pair: {"status": member}; devices/me: {"device": {"status"}, "member": {"status"}}
        device, member = body.get("device"), body.get("member")  # tuple membership: a list or object never matches
        device, member = device.get("status") if type(device) is dict else None, member.get("status") if type(member) is dict else body.get("status")
        fields["device_status"] = device if device in ("active", "revoked") else None
        fields["member_status"] = member if member in ("pending", "active", "suspended") else None
        if fields[status_field] is None:
            return HubResponse(ok=False, error="unreadable_response", **common)
    if type(body.get("received_at")) is int:
        fields["received_at"] = body["received_at"]
    if "sections" in body:  # an upload's answer: every section's result must be a known one
        sections = body["sections"]
        if (type(sections) is not list or not sections
                or not all(type(s) is dict and type(s.get("result")) is str and s["result"] in SECTION_RESULTS for s in sections)):
            return HubResponse(ok=False, error="unreadable_response", **common)
        fields["results"] = tuple(s["result"] for s in sections)
        if type(sections[0].get("expires_at")) is int:
            fields["expires_at"] = sections[0]["expires_at"]
    if type(body.get("slot_taken")) is bool:
        fields["slot_taken"] = body["slot_taken"]
    return HubResponse(ok=True, **common, **fields)


def _now_ms():
    return int(time.time() * 1000)


def check_guild_id(value):
    if type(value) is not str or not _GUILD.match(value):
        raise GateRefused("guild_invalid")
    return value


def normalize_pairing_code(code):
    """Spaces and hyphens dropped, upper case: 12 Crockford base32 characters (no I, L, O, U), else a fixed refusal."""
    normal = code.replace(" ", "").replace("-", "").upper() if type(code) is str and len(code) <= 64 and code.isascii() else ""
    if not _PAIRING_CODE.match(normal):
        raise GateRefused("pairing_code_invalid")
    return normal


class Gate:
    """Hub egress for one App data folder. Construct per use; state lives on disk, the lock per folder.

    `lock_wait` (seconds) shortens the wait for the folder's lock in tests; None is sharing_state.LOCK_WAIT_SECONDS.
    """

    def __init__(self, home, *, allowlist=None, origin=None, transport=None, credentials=None, clock=None,
                 lock_wait=None):
        self.home = home
        self._allowlist = HUB_ORIGINS if allowlist is None else frozenset(allowlist)
        self._origin = origin if origin is not None else (next(iter(self._allowlist)) if len(self._allowlist) == 1 else None)
        self._transport = transport if transport is not None else urllib_transport
        self._credentials = credentials if credentials is not None else signing.no_credential
        self.clock = clock if clock is not None else _now_ms
        self.store = StateStore(home, lock_wait=lock_wait)

    def __repr__(self):
        return f"Gate(origin={self._origin!r})"

    def _open(self, path, *, write):
        """Every check, in order, before anything is signed. Returns (url, credential) or raises GateRefused."""
        origin = self._origin
        if origin is None or origin not in self._allowlist:
            raise GateRefused("hub_not_configured")
        parts = urllib.parse.urlsplit(origin)
        if ("?" in origin or "#" in origin) and parts.scheme == "https":
            raise GateRefused("query_in_url")
        if (parts.scheme != "https" or not parts.hostname or parts.username is not None or parts.password is not None
                or parts.path or parts.query or parts.fragment or origin != f"https://{parts.netloc}"):
            raise GateRefused("not_https")
        url = origin + path
        split = urllib.parse.urlsplit(url)
        if "?" in url or "#" in url or split.query or split.fragment or split.path != path:
            raise GateRefused("query_in_url")
        credential = self._credentials()
        if not isinstance(credential, signing.DeviceCredential):
            raise GateRefused("not_paired")
        try:
            latched = self.store.load()["signed_out_device"]
            if latched == credential.device_id:
                raise GateRefused("signed_out")
            if latched is not None and write:  # a new device credential clears another device's latch
                self.store.update(lambda state: state.update(signed_out_device=None))
        except StateUnreadable:
            raise GateRefused("state_unreadable") from None
        except StateBusy:
            raise GateRefused("state_busy") from None
        if not consent.has_consent(self.home):
            raise GateRefused("no_consent")
        return url, credential

    def _origin_url(self, path):
        """The pairing and begin-URL origin checks, as strict as _open's: allowlist, bare https origin, fixed path."""
        origin = self._origin
        if origin is None or origin not in self._allowlist:
            raise GateRefused("hub_not_configured")
        parts = urllib.parse.urlsplit(origin)
        if ("?" in origin or "#" in origin) and parts.scheme == "https":
            raise GateRefused("query_in_url")
        if (parts.scheme != "https" or not parts.hostname or parts.username is not None or parts.password is not None
                or parts.path or parts.query or parts.fragment or origin != f"https://{parts.netloc}"):
            raise GateRefused("not_https")
        url = origin + path
        split = urllib.parse.urlsplit(url)
        if "?" in url or "#" in url or split.query or split.fragment or split.path != path:
            raise GateRefused("query_in_url")
        return url

    def _open_pairing(self, path, pairing):
        """Origin, fixed path, the passed credential for this guild. No consent, provider or latch: opted in by asking.
        Pairing, the consent routes, forget and the guild addons read (which adds _matrix_guards) only."""
        url, (guild_id, credential) = self._origin_url(path), pairing
        if path not in (PAIR_PATH, DEVICE_PATH, *CONSENT_PATHS, FORGET_PATH, GUILD_ADDONS_PATH):
            raise GateRefused("query_in_url")
        if not isinstance(credential, signing.DeviceCredential) or credential.guild_id != guild_id:
            raise GateRefused("not_paired")
        if path == GUILD_ADDONS_PATH:
            self._matrix_guards(credential)
        return url, credential

    def _matrix_guards(self, credential):
        """Table 8.1 after the origin and credential, in order: forget pending (or its marker unreadable), this device
        latched signed out (read only: never written or cleared here), state unreadable or busy, the reader's refusal."""
        try:
            if forget.pending(self.home):
                raise GateRefused("forget_pending")
            latched = self.store.load()["signed_out_device"]
        except (forget.ForgetStateUnreadable, StateUnreadable, StateBusy) as error:
            raise GateRefused(error.code) from None
        if latched == credential.device_id:
            raise GateRefused("signed_out")
        if guild_addons.refusal():
            raise GateRefused(guild_addons.refusal())

    def pairing_refusal(self):
        """The code pairing would refuse with now (origin checks only), or None. Never signs, sends or writes."""
        try:
            self._origin_url(PAIR_PATH)
        except GateRefused as refused:
            return refused.code
        return None

    def refusal(self, *, clear_stale_latch=False):
        """The code the Gate would refuse with now, or None. Never signs or sends. It writes only to clear another
        device's signed-out latch, and only when asked (the producer's tick); the status read never writes."""
        try:
            self._open(HEARTBEAT_PATH, write=clear_stale_latch)
        except GateRefused as refused:
            return refused.code
        return None

    def device_id(self):
        credential = self._credentials()
        return credential.device_id if isinstance(credential, signing.DeviceCredential) else None

    def identity(self):
        """"<guild id>:<device id>" of the current device credential, or None. Never the key."""
        credential = self._credentials()
        if not isinstance(credential, signing.DeviceCredential):
            return None
        return f"{credential.guild_id}:{credential.device_id}"

    def corrected_now(self):
        """Local clock plus the stored hub clock offset (epoch ms)."""
        return self.clock() + self.store.load()["clock_offset_ms"]

    def can_resign(self):
        """Whether the next stamp, at least last_sent_ms + 1, is within the hub's window of the corrected clock."""
        state = self.store.load()
        return state["last_sent_ms"] + 1 - (self.clock() + state["clock_offset_ms"]) <= WINDOW_MS

    def upload(self, document: bytes) -> HubResponse:
        if type(document) is not bytes or not document:
            raise GateRefused("body_invalid")
        if len(document) > UPLOAD_MAX_BYTES:
            raise GateRefused("body_too_large")
        return self._send("POST", UPLOAD_PATH, document, (("Content-Type", "application/json"),))

    def heartbeat(self) -> HubResponse:
        return self._send("POST", HEARTBEAT_PATH, b"", ())

    def pair(self, guild_id, pairing_code, credential) -> HubResponse:
        """Signed by the new key. A lost answer is never re-sent: the caller asks device_status with the same key."""
        code, pairing = normalize_pairing_code(pairing_code), (guild_id, credential)
        self._open_pairing(PAIR_PATH, pairing)  # refuses before the body is built
        body = json.dumps({"public_key": signing.b64url(credential.public_key), "pairing_code": code},
                          separators=(",", ":")).encode("ascii")
        return self._send("POST", PAIR_PATH, body, (("Content-Type", "application/json"),), pairing=pairing)

    def device_status(self, guild_id, credential) -> HubResponse:
        return self._send("GET", DEVICE_PATH, b"", (), pairing=(guild_id, credential))

    def consent_grant(self, guild_id, credential) -> HubResponse:
        return self._send("POST", CONSENT_GRANT_PATH, CONSENT_BODY, (("Content-Type", "application/json"),), pairing=(guild_id, credential))

    def consent_revoke(self, guild_id, credential) -> HubResponse:
        return self._send("POST", CONSENT_REVOKE_PATH, CONSENT_BODY, (("Content-Type", "application/json"),), pairing=(guild_id, credential))

    def my_consents(self, guild_id, credential) -> HubResponse:
        return self._send("GET", ME_PATH, b"", (), pairing=(guild_id, credential))

    def forget_me(self, guild_id, credential) -> HubResponse:
        """Slice 11a: the member leaves and the hub forgets them. Never re-sent: a retry is a new call, a new stamp."""
        return self._send("POST", FORGET_PATH, b"{}", (("Content-Type", "application/json"),), pairing=(guild_id, credential))

    def guild_addons(self, guild_id, credential) -> HubResponse:
        """Slice 12a: the guild addon matrix, in memory only. A retry is a new call, a new stamp."""
        return self._send("GET", GUILD_ADDONS_PATH, b"", (), pairing=(guild_id, credential))

    def begin_url(self, kind, guild_id, invite_code=None) -> str:
        """The browser's begin URL, query values percent-encoded. Never signed, sent or logged; refusals never echo."""
        if type(kind) is not str or kind not in BEGIN_PATHS:
            raise GateRefused("kind_invalid")
        url = self._origin_url(BEGIN_PATHS[kind])
        query = {"guild_id": check_guild_id(guild_id)} | ({"invite_code": invite_code} if kind == "enroll" else {})
        if not (invite_code is None if kind == "login" else
                type(invite_code) is str and 0 < len(invite_code) <= 512 and invite_code.isprintable()):
            raise GateRefused("invite_invalid")
        return url + "?" + urllib.parse.urlencode(query, quote_via=urllib.parse.quote, safe="")

    @contextmanager
    def _held(self):
        """The folder's lock (threads and processes), or GateRefused before anything is read, signed or sent."""
        try:
            self.store.lock.acquire()
        except StateBusy:
            raise GateRefused("state_busy") from None
        except StateUnreadable:
            raise GateRefused("state_unreadable") from None
        try:
            yield
        finally:
            self.store.lock.release()

    def _send(self, method, path, body, extra_headers, pairing=None):
        opened = (lambda write: self._open(path, write=write)) if pairing is None else (lambda _: self._open_pairing(path, pairing))
        opened(False)  # a closed gate refuses before the lock file is ever created or taken
        with self._held():  # one signed request at a time per device, in timestamp order, through the answer
            url, credential = opened(True)
            now = self.clock()

            def assign(state):
                stamp = max(now + state["clock_offset_ms"], state["last_sent_ms"] + 1)
                signing.timestamp_text(stamp)  # 13 digits, or ValueError before anything is written
                floor = state["last_sent_ms"]
                state["last_sent_ms"] = stamp
                return stamp, floor
            try:
                stamp, floor = self.store.update(assign)  # persisted before the request leaves
            except ValueError:
                raise GateRefused("clock_invalid") from None
            except StateUnreadable:
                raise GateRefused("state_unreadable") from None
            headers = tuple(signing.signed_headers(credential, method, path, stamp, body).items()) + tuple(extra_headers)
            cap = MATRIX_MAX_BYTES if path == GUILD_ADDONS_PATH else MAX_RESPONSE_BYTES  # route-only 4 MiB read
            request = TransportRequest(method, url, headers, body, TIMEOUT_SECONDS, cap)
            try:
                raw = self._transport(request)
            except Exception:  # noqa: BLE001 - no answer: never retried with these bytes, and no text kept
                return LOST
            if pairing is None:
                response = parse_response(raw)
            elif path in CONSENT_PATHS:
                response = parse_response(raw, retry_after_max=86_400, consent_path=path)
            elif path == FORGET_PATH:
                response = parse_response(raw, retry_after_max=86_400, forget=True)
            elif path == GUILD_ADDONS_PATH:
                response = parse_response(raw, retry_after_max=86_400, matrix=True)
            else:
                response = parse_response(raw, success=(200, 201) if path == PAIR_PATH else (200,), retry_after_max=86_400,
                                          status_field="member_status" if path == PAIR_PATH else "device_status")
            if response.status == 401 and response.error == "auth_stale" and stamp > floor + 1:
                self._restore_floor(stamp, floor)  # only a stamp taken from the clock; floor + 1 stays used
            return response

    def _restore_floor(self, stamp, floor):
        """The hub consumed nothing for this auth_stale stamp: give back the stamps above the floor. Only while this
        stamp is still the last sent (the lock is held, so it is). If the write fails the higher floor stays, which
        is only ever safe."""
        def restore(state):
            if state["last_sent_ms"] == stamp:
                state["last_sent_ms"] = floor
        try:
            self.store.update(restore)
        except (ValueError, StateUnreadable):
            pass
