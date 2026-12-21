"""Ring 0 #12 slice 12a (dark): the signed Gate read of the guild addon matrix and its fail-closed reader. FakeHub only."""
import copy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import threading
import unittest
from unittest.mock import patch

from kg_producer_support import (GUILD, OTHER_GUILD, OTHER_SEED, ORIGIN, T0, Clock, FakeHub, credential, header, heartbeat_ok,
                                 grant, make_gate, refusal, reply, signature_valid, temp_home)

from guildhub import consent, forget, gate, guild_addons, sharing_state

M1, M2 = "0123456789abcdef" * 2, "fedcba9876543210" * 2
KIND = "addons.inventory"
ENTRY = {"family": "sample-raid-timers", "version": "10.2.15", "managed": True, "forever_compatible": True}
SECTION = {"kind": KIND, "consent_group": KIND, "audience": "guild", "catalog_version": 1, "section_version": 1,
           "source": "addon_files", "confidence": "verified", "observed_at": "2027-01-15T07:00:00.123456789Z", "age_ms": 10799877,
           "received_at": 1800000000000, "refreshed_at": 1800000000000, "stale_band": "fresh", "expires_at": 1802592000000,
           "data": {"entries": [ENTRY]}}
EXAMPLE = {"ok": True, "served_at": 1800007200000, "viewer": {"role": "officer"},
           "sharers": [{"member_id": M1, "is_self": False, "sections": [SECTION]}]}
UNKNOWN = {**SECTION, "audience": None, "section_version": 2, "source": None, "confidence": None, "data": None,
           "unknown_reason": "not_in_catalog"}
TYPED_ENTRY = {"family": "sample-raid-timers", "version": "10.2.15", "version_unknown_reason": None, "managed": True,
               "forever_compatible": True, "unknown_reason": None}
TYPED_SECTION = {"kind": KIND, "source": "addon_files", "confidence": "verified", "observed_at": SECTION["observed_at"],
                 "age_ms": 10799877, "stale_band": "fresh", "unknown_reason": None, "entries": (TYPED_ENTRY,)}
TYPED = {"served_at": 1800007200000, "viewer_role": "officer",
         "sharers": ({"member_id": M1, "is_self": False, "sections": (TYPED_SECTION,)},)}
DROP = object()
S, SEC = ("sharers", 0), ("sharers", 0, "sections", 0)
E = SEC + ("data", "entries", 0)


def changed(*edits, base=EXAMPLE):
    """A deep copy of base with each (path, value) set; DROP removes the key."""
    doc = copy.deepcopy(base)
    for path, value in edits:
        node = doc
        for key in path[:-1]:
            node = node[key]
        if value is DROP:
            del node[path[-1]]
        else:
            node[path[-1]] = value
    return doc


def raw(doc):
    return json.dumps(doc).encode("utf-8")


def sharer(member_id, is_self=False, sections=(SECTION,)):
    return {"member_id": member_id, "is_self": is_self, "sections": list(sections)}


def refused(case, call, code):
    with case.assertRaises(gate.GateRefused) as caught:
        call()
    case.assertEqual(caught.exception.code, code)


def listing(home, lock=True):
    """Every file and its bytes; lock=False leaves out the folder lock file (created by a locked read, never data)."""
    return {p.name: p.read_bytes() for p in Path(home).iterdir() if lock or p.name != sharing_state.LOCK_FILE}


class Request(unittest.TestCase):
    def setUp(self):
        self.home = temp_home(self)

    def test_signed_get_no_body_no_query_shared_stamps(self):
        grant(self.home)  # only for the heartbeat (the producer route); the matrix read never needs it
        g = make_gate(self.home, hub := FakeHub(heartbeat_ok(), reply(200, EXAMPLE), reply(200, EXAMPLE)))
        g.heartbeat()
        answers = [g.guild_addons(GUILD, credential()) for _ in range(2)]
        for request in hub.calls[1:]:
            self.assertEqual((request.method, request.url, request.body, request.max_bytes),
                             ("GET", ORIGIN + "/v1/guild/addons", b"", 4 * 1024 * 1024))
            self.assertEqual(sorted(name for name, _ in request.headers),
                             ["Kitguide-Device", "Kitguide-Guild", "Kitguide-Signature", "Kitguide-Timestamp"])
            self.assertTrue(signature_valid(request))
        self.assertEqual([int(header(r, "Kitguide-Timestamp")) for r in hub.calls], [T0, T0 + 1, T0 + 2])
        self.assertEqual(hub.calls[0].max_bytes, gate.MAX_RESPONSE_BYTES)
        for answer in answers:
            self.assertEqual((answer.status, answer.ok, answer.error, answer.matrix), (200, True, None, TYPED))
        self.assertEqual(sorted(listing(self.home)), ["guild-sharing-consent.json", "guild-sharing-state.json", "guild-sharing.lock"])
        self.assertEqual(guild_addons.classify(answers[0].status, answers[0].ok, answers[0].error, answers[0].matrix),
                         ("ready", None, None))

    def test_positional_transport_request_and_constants(self):
        request = gate.TransportRequest("GET", ORIGIN + "/x", (), b"", 5)
        self.assertEqual(request.max_bytes, 65_536)
        self.assertEqual((gate.GUILD_ADDONS_PATH, gate.MATRIX_MAX_BYTES, guild_addons.MAX_BYTES, gate.HUB_ORIGINS),
                         ("/v1/guild/addons", 4_194_304, 4_194_304, frozenset()))
        self.assertEqual((guild_addons.READER_ID, guild_addons.KILLED_READERS), ("guild-addons-matrix/1", frozenset()))

    def test_auth_stale_gives_the_floor_back_and_auth_invalid_never_latches(self):
        clock = Clock()
        grant(self.home)
        g = make_gate(self.home, FakeHub(heartbeat_ok(), refusal(401, "auth_stale"), refusal(401, "auth_invalid")), clock=clock)
        g.heartbeat()
        clock.advance(60_000)
        self.assertEqual(g.guild_addons(GUILD, credential()).error, "auth_stale")
        self.assertEqual(g.store.load()["last_sent_ms"], T0)
        self.assertEqual(g.guild_addons(GUILD, credential()).error, "auth_invalid")
        self.assertIsNone(g.store.load()["signed_out_device"])

    def test_the_reader_writes_and_logs_nothing(self):
        source = Path(guild_addons.__file__).read_text(encoding="utf-8")
        for word in ("open(", "write", "logging", "print(", "unlink", "/v1/"):
            self.assertNotIn(word, source)


class Guards(unittest.TestCase):
    def setUp(self):
        self.home = temp_home(self)
        self.hub = FakeHub(reply(200, EXAMPLE))

    def ask(self, cred="default", **kwargs):
        return make_gate(self.home, self.hub, **kwargs).guild_addons(GUILD, credential() if cred == "default" else cred)

    def assertRefused(self, code, cred="default", **kwargs):
        before = listing(self.home, lock=False)
        refused(self, lambda: self.ask(cred, **kwargs), code)
        self.assertEqual((self.hub.calls, listing(self.home, lock=False)), ([], before))
        self.assertIn(listing(self.home).get(sharing_state.LOCK_FILE, b""), [b""])

    def latch(self, seed=None):
        device = credential(*(() if seed is None else (seed,))).device_id
        sharing_state.StateStore(self.home).update(lambda state: state.update(signed_out_device=device))

    def test_production_defaults_refuse(self):
        g = gate.Gate(self.home, transport=self.hub, credentials=credential)
        refused(self, lambda: g.guild_addons(GUILD, credential()), "hub_not_configured")
        self.assertEqual((self.hub.calls, listing(self.home)), ([], {}))

    def test_each_guard_refuses_before_signing(self):
        self.assertRefused("hub_not_configured", allowlist=frozenset())
        for origin, code in (("http://hub.example.invalid", "not_https"), (ORIGIN + "/x", "not_https"), (ORIGIN + "?", "query_in_url")):
            self.assertRefused(code, allowlist={origin})
        self.assertRefused("not_paired", cred=None)
        self.assertRefused("not_paired", cred=credential(guild=OTHER_GUILD))
        marker = self.home / forget.PENDING_FILE
        for content, code in ((json.dumps(forget.PENDING), "forget_pending"), ("{", "forget_state_unreadable"),
                              ("null", "forget_state_unreadable"), ('{"schema": 1}', "forget_state_unreadable")):
            with self.subTest(code=code, content=content):
                marker.write_text(content, encoding="utf-8")
                self.assertRefused(code)
        marker.unlink()
        sharing_state.state_path(self.home).write_text("{not json", encoding="utf-8")
        self.assertRefused("state_unreadable")
        sharing_state.state_path(self.home).unlink()
        with patch.object(sharing_state.StateStore, "load", side_effect=sharing_state.StateBusy()):
            self.assertRefused("state_busy")
        self.latch()
        self.assertRefused("signed_out")
        sharing_state.state_path(self.home).unlink()
        with patch.object(guild_addons, "KILLED_READERS", frozenset({guild_addons.READER_ID})):
            self.assertRefused("reader_disabled")
            self.assertEqual(guild_addons.parse(raw(EXAMPLE)), (None, "reader_disabled"))
        with patch.object(guild_addons, "_RULES", None):
            self.assertRefused("reader_unavailable")
            self.assertEqual(guild_addons.parse(raw(EXAMPLE)), (None, "reader_unavailable"))

    def test_guard_order(self):
        (self.home / forget.PENDING_FILE).write_text(json.dumps(forget.PENDING), encoding="utf-8")
        self.latch()
        self.assertRefused("not_paired", cred=None)
        self.assertRefused("forget_pending")
        (self.home / forget.PENDING_FILE).unlink()
        with patch.object(guild_addons, "KILLED_READERS", frozenset({guild_addons.READER_ID})):
            self.assertRefused("signed_out")

    def test_not_guards_still_send_and_never_touch_the_latch(self):
        consent.mark_pending(self.home)  # a pending revoke; and no local consent grant at all
        self.latch(OTHER_SEED)  # another device's latch
        self.assertFalse(consent.has_consent(self.home))
        self.assertEqual(self.ask().matrix, TYPED)
        self.assertEqual(sharing_state.StateStore(self.home).load()["signed_out_device"], credential(OTHER_SEED).device_id)
        self.assertEqual(len(self.hub.calls), 1)

    def test_catalog_pin_fails_closed(self):
        folder = temp_home(self)
        copied = folder / "catalog.json"
        shutil.copyfile(guild_addons.CATALOG_PATH, copied)
        self.assertIsNotNone(guild_addons._load(copied))
        self.assertIsNone(guild_addons._load(copied, "0" * 64))
        copied.write_bytes(copied.read_bytes() + b" ")
        self.assertIsNone(guild_addons._load(copied))
        self.assertIsNone(guild_addons._load(folder / "missing.json"))
        self.assertIsNone(guild_addons.refusal())


class Cap(unittest.TestCase):
    def setUp(self):
        self.home = temp_home(self)
        grant(self.home)  # only for the heartbeat comparison

    def ask(self, answer, call="guild_addons"):
        return getattr(make_gate(self.home, FakeHub(answer)), call)(*((GUILD, credential()) if call != "heartbeat" else ()))

    def test_matrix_cap_is_four_mib_on_this_route_only(self):
        big = raw(changed((S, sharer(M1, sections=[changed((("data", "entries"), [{**ENTRY, "family": f"f{i:05d}" + "-" * 60} for i in range(500)]),
                                                                base=SECTION)]))))
        self.assertGreater(len(big), 65_536)
        self.assertEqual(len(self.ask(reply(200, raw=big)).matrix["sharers"][0]["sections"][0]["entries"]), 500)
        padded = raw(EXAMPLE) + b" " * (gate.MATRIX_MAX_BYTES - len(raw(EXAMPLE)))
        self.assertEqual(self.ask(reply(200, raw=padded)).matrix, TYPED)
        answer = self.ask(reply(200, raw=padded + b" "))
        self.assertEqual((answer.ok, answer.error, answer.matrix), (False, "unreadable_response", None))
        for call, body in (("heartbeat", {"ok": True, "slot_taken": True}), ("my_consents", {"ok": True, "consents": []})):
            with self.subTest(call=call):
                self.assertTrue(self.ask(reply(200, body), call).ok)
                text = raw(body)
                self.assertEqual(self.ask(reply(200, raw=text + b" " * (65_537 - len(text))), call).error, "unreadable_response")

    def test_refusals_over_64_kib_are_read_within_the_route_cap(self):  # review 1 High: not unreadable, not a retry
        for status in (200, 403):
            text = raw({"ok": False, "error": "guild_closed"})
            for size, code in ((65_589, "guild_closed"), (gate.MATRIX_MAX_BYTES, "guild_closed"),
                               (gate.MATRIX_MAX_BYTES + 1, "unreadable_response")):
                with self.subTest(status=status, size=size):
                    got = self.ask(reply(status, raw=text + b" " * (size - len(text))))
                    self.assertEqual((got.status, got.ok, got.error, got.matrix), (status, False, code, None))
                    self.assertEqual(guild_addons.classify(got.status, got.ok, got.error, got.matrix)[0],
                                     "unknown" if (status, code) == (200, "unreadable_response") else "refused")
        deep = b"[" * 200_000 + b"]" * 200_000  # inside the route cap: unreadable, never a RecursionError out of the Gate
        self.assertEqual(self.ask(reply(200, raw=deep)).error, "unreadable_response")
        self.assertEqual(self.ask(reply(403, raw=deep)).error, "unreadable_response")
        long_int = b'{"ok": false, "error": "guild_closed", "n": ' + b"9" * 5000 + b"}"  # review 2: never unreadable for it
        for status in (200, 403):
            self.assertEqual(self.ask(reply(status, raw=long_int)).error, "guild_closed")
        age = raw(EXAMPLE).replace(b"10799877", b"9" * 5000)  # a 200 matrix with it is read whole through the Gate
        self.assertEqual(self.ask(reply(200, raw=age)).matrix["sharers"][0]["sections"][0]["age_ms"], 10 ** 5000 - 1)
        text = raw({"ok": False, "error": "guild_closed"})  # other routes keep the 65,536-byte parse
        self.assertEqual(self.ask(reply(403, raw=text + b" " * (65_537 - len(text))), "heartbeat").error, "unreadable_response")

    def test_urllib_transport_reads_the_route_cap_plus_one(self):
        class Big(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                try:
                    self.wfile.write(b" " * (gate.MATRIX_MAX_BYTES + 100))
                except OSError:  # the client stops reading at its cap
                    pass

            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(("127.0.0.1", 0), Big)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_address[1]}/v1/guild/addons"
        for cap in (gate.MATRIX_MAX_BYTES, None):
            request = gate.TransportRequest("GET", url, (), b"", 5, *(() if cap is None else (cap,)))
            self.assertEqual(len(gate.urllib_transport(request).body), (cap or gate.MAX_RESPONSE_BYTES) + 1)


class Classify(unittest.TestCase):
    def test_every_row_of_the_table_by_status_and_code(self):
        rows = [(reply(200, EXAMPLE), ("ready", None, None)),
                (reply(200, changed((("served_at",), True))), ("unknown", "unreadable_response", "retry")),
                (reply(200, raw=b"not json"), ("unknown", "unreadable_response", "retry")),
                (refusal(200, "guild_closed"), ("refused", "guild_closed", None)),
                (refusal(200, "SECRET-TEXT"), ("refused", "unrecognized_error", None)),
                (OSError("SECRET-TEXT"), ("unknown", "network_error", "retry")),
                (refusal(400, "bad_request"), ("refused", "bad_request", None)),
                (refusal(401, "auth_invalid"), ("signed_out", "auth_invalid", None)),
                (refusal(401, "member_not_found"), ("refused", "member_not_found", None)),
                (refusal(403, "member_pending"), ("member_pending", "member_pending", None)),
                (refusal(403, "member_suspended"), ("member_suspended", "member_suspended", None)),
                (refusal(403, "guild_closed"), ("refused", "guild_closed", None)),
                (refusal(403, "forbidden_role"), ("refused", "forbidden_role", None)),
                (refusal(403, "auth_stale"), ("refused", "auth_stale", None)),
                (refusal(404, "bad_request"), ("refused", "bad_request", None)),
                (reply(405, raw=b"<html>SECRET-TEXT</html>"), ("refused", "unrecognized_error", None)),
                (refusal(413, "body_too_large"), ("refused", "body_too_large", None)),
                (refusal(429, "rate_limited"), ("unknown", "rate_limited", "retry")),
                (refusal(500, "matrix_too_large"), ("refused", "matrix_too_large", None)),
                (refusal(500, "internal_error"), ("unknown", "internal_error", "retry")),
                (refusal(500, "auth_stale"), ("refused", "auth_stale", None)),
                (refusal(503, "hub_not_configured"), ("off", "hub_not_configured", None)),
                (refusal(503, "internal_error"), ("refused", "internal_error", None)),
                (refusal(500, "hub_not_configured"), ("refused", "hub_not_configured", None)),
                (reply(302, raw=b""), ("refused", "unrecognized_error", None)),
                (reply(201, EXAMPLE), ("refused", "unrecognized_error", None))]
        rows += [(refusal(401, code), ("unknown", code, "retry")) for code in ("auth_missing", "auth_stale", "auth_replayed")]
        for answer, expected in rows:
            with self.subTest(expected=expected, status=getattr(answer, "status", 0)):
                home = temp_home(self)
                got = make_gate(home, FakeHub(answer)).guild_addons(GUILD, credential())
                self.assertEqual(guild_addons.classify(got.status, got.ok, got.error, got.matrix), expected)
                self.assertNotIn("SECRET", repr(got))
                self.assertEqual((got.ok, got.matrix is not None), (expected[0] == "ready",) * 2)  # never ok without a matrix
                self.assertIsNone(sharing_state.StateStore(home).load()["signed_out_device"])


class Parser(unittest.TestCase):
    def assertRejected(self, data):
        self.assertEqual(guild_addons.parse(data if isinstance(data, (bytes, bytearray, str)) or data is None else raw(data)),
                         (None, "unreadable_response"))

    def test_documented_example_empty_sharers_and_unknown_section(self):
        self.assertEqual(guild_addons.parse(raw(EXAMPLE)), (TYPED, None))
        self.assertEqual(guild_addons.parse(raw(changed((("sharers",), [])))), ({**TYPED, "sharers": ()}, None))
        for reason in ("not_in_catalog", "unreadable"):
            matrix, _ = guild_addons.parse(raw(changed((S, sharer(M1, sections=[{**UNKNOWN, "unknown_reason": reason}])))))
            self.assertEqual(matrix["sharers"][0]["sections"],
                             ({**TYPED_SECTION, "source": None, "confidence": None, "unknown_reason": reason, "entries": None},))
        nulls = changed((E + ("version",), None), (E + ("version_unknown_reason",), "not_scanned"),
                        (E + ("forever_compatible",), None), (E + ("unknown_reason",), "no_interface_line"),
                        (SEC + ("source",), None), (SEC + ("confidence",), None), (SEC + ("data", "entries"), []))
        self.assertEqual(guild_addons.parse(raw(nulls))[0]["sharers"][0]["sections"][0]["source"], None)
        bounds = changed((("served_at",), 0), (("sharers",), [sharer(f"{i:032x}", is_self=i == 7) for i in range(999)]))
        self.assertEqual(len(guild_addons.parse(raw(bounds))[0]["sharers"]), 999)
        self.assertIsNotNone(guild_addons.parse(raw(changed((("served_at",), 8_640_000_000_000_000))))[0])
        for age in (0, 8_640_000_000_000_001, 10 ** 30):  # review 1 High: age_ms is any int >= 0, no stamp cap
            with self.subTest(age_ms=age):
                self.assertEqual(guild_addons.parse(raw(changed((SEC + ("age_ms",), age))))[0]["sharers"][0]["sections"][0]["age_ms"], age)
        big = raw(EXAMPLE).replace(b'"age_ms": 10799877', b'"age_ms": ' + b"9" * 4301)  # review 2 High: past int()'s digit limit
        self.assertEqual(guild_addons.parse(big)[0]["sharers"][0]["sections"][0]["age_ms"], 10 ** 4301 - 1)
        self.assertEqual(guild_addons.parse(big.replace(b'"age_ms": 9', b'"age_ms": -9')), (None, "unreadable_response"))
        for text, value in (("1" + "0" * 9000, 10 ** 9000), ("12345" * 999, 12345 * (10 ** 4995 - 1) // 99999)):
            self.assertEqual((guild_addons.whole(text), guild_addons.whole("-" + text)), (value, -value))  # exact, odd splits too

    def test_drops_and_exact_keys(self):
        other = {**SECTION, "kind": "raid.roster", "consent_group": 5, "data": "anything", "observed_at": None}
        kept = {**SECTION, "note": "SECRET-NAME", "data": {"entries": [{**ENTRY, "x": "SECRET-NAME"}], "extra": "SECRET-NAME"}}
        doc = changed((("viewer", "name"), "SECRET-NAME"), (("guild_id",), GUILD),
                      (("sharers",), [{**sharer(M1, sections=[other, kept]), "discord": "SECRET-NAME"}, sharer(M2, sections=[other])]))
        matrix, reason = guild_addons.parse(raw(doc))
        self.assertEqual((matrix, reason), (TYPED, None))
        self.assertNotIn("SECRET", repr(matrix))
        self.assertEqual(set(matrix), {"served_at", "viewer_role", "sharers"})

    def test_each_kept_field_violation_rejects_the_whole_response(self):
        edits = [(("ok",), False), (("ok",), 1), (("ok",), DROP), (("served_at",), True), (("served_at",), 1.0), (("served_at",), -1),
                 (("served_at",), 8_640_000_000_000_001), (("served_at",), "1"), (("served_at",), DROP), (("viewer",), DROP),
                 (("viewer",), []), (("viewer", "role"), "guest"), (("viewer", "role"), ["officer"]), (("sharers",), {}),
                 (("sharers",), DROP), (S, "x"), (S + ("member_id",), M1.upper()), (S + ("member_id",), M1[:-1]),
                 (S + ("member_id",), M1 + "\n"), (S + ("member_id",), 5), (S + ("is_self",), 0), (S + ("is_self",), DROP),
                 (S + ("sections",), []), (S + ("sections",), [SECTION] + [{**SECTION, "kind": "k"}] * 8), (S + ("sections",), DROP),
                 (SEC, "x"), (SEC + ("kind",), 5), (SEC + ("kind",), DROP), (SEC + ("consent_group",), "other"),
                 (SEC + ("audience",), "self"), (SEC + ("audience",), None), (SEC + ("catalog_version",), 2),
                 (SEC + ("catalog_version",), True), (SEC + ("section_version",), 2), (SEC + ("section_version",), 1.0),
                 (SEC + ("age_ms",), -1), (SEC + ("age_ms",), True), (SEC + ("age_ms",), DROP), (SEC + ("received_at",), -1),
                 (SEC + ("refreshed_at",), 1.5), (SEC + ("expires_at",), DROP), (SEC + ("expires_at",), 8_640_000_000_000_001),
                 (SEC + ("stale_band",), "old"), (SEC + ("observed_at",), "2027-01-15 07:00:00Z"),
                 (SEC + ("observed_at",), "2027-01-15T07:00:00Z\n"), (SEC + ("observed_at",), "\u0662027-01-15T07:00:00Z"),
                 (SEC + ("observed_at",), None), (SEC + ("source",), "game"), (SEC + ("confidence",), "sure"),
                 (SEC + ("data",), None), (SEC + ("data",), []), (SEC + ("data", "entries"), DROP), (SEC + ("data", "entries"), {}),
                 (SEC + ("data", "entries"), [ENTRY, ENTRY]),
                 (SEC + ("data", "entries"), [{**ENTRY, "family": f"f{i}"} for i in range(501)]),
                 (SEC + ("unknown_reason",), "nope"), (SEC + ("unknown_reason",), "not_in_catalog"), (E, "x"),
                 (E + ("family",), "UPPER"), (E + ("family",), ""), (E + ("family",), "a" * 81), (E + ("family",), DROP),
                 (E + ("version",), ""), (E + ("version",), ".x"), (E + ("version",), "a" * 33), (E + ("version",), 1),
                 (E + ("version",), None), (E + ("version",), DROP), (E + ("version_unknown_reason",), "not_scanned"),
                 (E + ("managed",), 1), (E + ("managed",), DROP), (E + ("forever_compatible",), "yes"),
                 (E + ("forever_compatible",), None), (E + ("forever_compatible",), DROP), (E + ("unknown_reason",), "unreadable")]
        for edit in edits:
            with self.subTest(edit=edit[0], value=edit[1] if edit[1] is not DROP else "DROP"):
                self.assertRejected(changed(edit))
        unknown = [(("source",), "addon_files"), (("confidence",), "verified"), (("data",), {"entries": []}),
                   (("unknown_reason",), "not_scanned"), (("catalog_version",), True), (("audience",), "self")]
        for path, value in unknown:
            with self.subTest(unknown=path):
                self.assertRejected(changed((S + ("sections",), [changed((path, value), base=UNKNOWN)])))
        presence = [[(E + ("version_unknown_reason",), None)], [(E + ("unknown_reason",), None)],  # review 1 High
                    [(E + ("version",), None), (E + ("version_unknown_reason",), None)],
                    [(E + ("forever_compatible",), None), (E + ("unknown_reason",), None)], [(SEC + ("unknown_reason",), None)],
                    *([(SEC + (k,), DROP)] for k in ("audience", "source", "confidence"))]
        for edit in presence:
            with self.subTest(presence=edit):
                self.assertRejected(changed(*edit))
        for key in ("audience", "source", "confidence", "data"):
            with self.subTest(unknown_absent=key):
                self.assertRejected(changed((S + ("sections",), [changed(((key,), DROP), base=UNKNOWN)])))
        two = [(E + ("version",), None), (E + ("version_unknown_reason",), "bogus")]
        self.assertRejected(changed(*two))
        self.assertRejected(changed((E + ("forever_compatible",), None), (E + ("unknown_reason",), "not_a_version_token")))
        self.assertRejected(changed((("sharers",), [sharer(M1), sharer(M1)])))
        self.assertRejected(changed((("sharers",), [sharer(M1, True), sharer(M2, True)])))
        self.assertRejected(changed((("sharers",), [sharer(f"{i:032x}") for i in range(1000)])))
        self.assertRejected(changed((S + ("sections",), [SECTION, SECTION])))

    def test_bad_bytes_never_raise(self):
        text = raw(EXAMPLE)
        for data in (b"", b"\xff" + text, b"[]", b"null", b"1", text.replace(b"1800007200000", b"NaN"),
                     text.replace(b"1800007200000", b"Infinity"), text[:-1] + b', "x": NaN}', text[:-1] + b', "ok": true}', text + b"x",
                     b"[" * 100_000 + b"]" * 100_000, b'{"ok": true, "served_at": ' + b"9" * 5000 + b"}", text.decode(), None,
                     bytearray(text)):
            with self.subTest(data=repr(data)[:40]):
                self.assertRejected(data)


if __name__ == "__main__":
    unittest.main()
