"""KG-producer-on-a (A1, A3, A4, A6, A7, A9): the Gate is the only way a byte reaches the hub.

Every test uses a recording fake transport (kg_producer_support.FakeHub) or, for the urllib transport itself, a
local http.server stub on 127.0.0.1. Nothing here contacts a live hub. Each gate-off case asserts that the
transport was never called at all.
"""
import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import threading
import time
import unittest
from unittest.mock import patch

from kg_producer_support import (
    ALLOW, GUILD, ORIGIN, OTHER_SEED, T0, Clock, FakeHub, credential, grant, header, heartbeat_ok, make_gate,
    refusal, reply, secret_spellings, signature_valid, temp_home, upload_ok)

from guildhub import consent, gate, sharing_state


class GateOffSendsNothing(unittest.TestCase):
    """A1/A3: each closed gate refuses with a typed code before anything is signed or sent."""

    def setUp(self):
        self.home = temp_home(self)
        self.hub = FakeHub()
        grant(self.home)

    def assertRefused(self, code, call):
        with self.assertRaises(gate.GateRefused) as caught:
            call()
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(self.hub.calls, [], "the transport must never be called when a gate is off")

    def both(self, code, g):
        self.assertRefused(code, g.heartbeat)
        self.assertRefused(code, lambda: g.upload(b"{}"))

    def test_the_production_allowlist_is_empty_so_the_default_gate_sends_nothing(self):
        self.assertEqual(gate.HUB_ORIGINS, frozenset())
        g = gate.Gate(self.home, transport=self.hub, credentials=credential)
        self.both("hub_not_configured", g)
        self.assertEqual(gate.Gate(self.home).refusal(), "hub_not_configured")

    def test_an_origin_outside_the_allowlist_is_refused(self):
        self.both("hub_not_configured", make_gate(self.home, self.hub, origin="https://other.example.invalid"))
        self.both("hub_not_configured", make_gate(self.home, self.hub, allowlist=frozenset()))

    def test_a_non_https_origin_is_refused_even_when_allowlisted(self):
        for origin in ("http://hub.example.invalid", "ftp://hub.example.invalid", "hub.example.invalid",
                       "https://user:pw@hub.example.invalid", "https://hub.example.invalid/base", "https://"):
            with self.subTest(origin=origin):
                self.both("not_https", make_gate(self.home, self.hub, allowlist=frozenset({origin}), origin=origin))

    def test_a_query_or_fragment_is_refused_a_bare_trailing_question_mark_included(self):
        for path in ("/v1/heartbeat?", "/v1/heartbeat?a=1", "/v1/heartbeat#", "/v1/heartbeat#x", "/v1/heart?beat"):
            with self.subTest(path=path), patch.object(gate, "HEARTBEAT_PATH", path):
                self.assertRefused("query_in_url", make_gate(self.home, self.hub).heartbeat)
        for path in ("/v1/upload?", "/v1/upload#"):
            with self.subTest(path=path), patch.object(gate, "UPLOAD_PATH", path):
                self.assertRefused("query_in_url", lambda: make_gate(self.home, self.hub).upload(b"{}"))
        for origin in ("https://hub.example.invalid?", "https://hub.example.invalid#"):
            with self.subTest(origin=origin):
                self.both("query_in_url", make_gate(self.home, self.hub, allowlist=frozenset({origin}), origin=origin))

    def test_no_device_credential_is_refused(self):
        self.both("not_paired", make_gate(self.home, self.hub, cred=None))
        self.both("not_paired", gate.Gate(self.home, allowlist=ALLOW, transport=self.hub, clock=Clock()))

    def test_a_signed_out_latch_for_this_device_is_refused(self):
        cred = credential()
        sharing_state.StateStore(self.home).update(lambda s: s.update(signed_out_device=cred.device_id))
        self.both("signed_out", make_gate(self.home, self.hub, cred=cred))

    def test_no_consent_record_is_refused(self):
        consent.consent_path(self.home).unlink()
        self.both("no_consent", make_gate(self.home, self.hub))

    def test_a_grant_at_any_other_group_or_version_is_no_consent(self):
        for versions in ({"catalog_version": 2}, {"section_version": 2}, {"catalog_version": 0},
                         {"consent_group": "addons.other"}, {"catalog_version": True}, {"section_version": "1"},
                         {"catalog_version": 1.0}):
            with self.subTest(versions=versions):
                grant(self.home, **versions)
                self.both("no_consent", make_gate(self.home, self.hub))

    def test_a_malformed_consent_record_is_no_consent(self):
        path = consent.consent_path(self.home)
        good = json.loads(path.read_text(encoding="utf-8"))
        bad = [b"", b"{", b"[]", b"null", b'"addons.inventory"', "﻿".encode() + path.read_bytes(),
               json.dumps({**good, "schema_version": 2}).encode(), json.dumps({**good, "grants": {}}).encode(),
               json.dumps({k: v for k, v in good.items() if k != "format"}).encode(),
               json.dumps({**good, "grants": [{**good["grants"][0], "extra": 1}]}).encode(),
               path.read_bytes()[:-3], b"\xff\xfe"]
        for data in bad:
            with self.subTest(data=data[:40]):
                path.write_bytes(data)
                self.both("no_consent", make_gate(self.home, self.hub))
        path.unlink()
        path.mkdir()
        self.both("no_consent", make_gate(self.home, self.hub))

    def test_a_linked_consent_record_is_no_consent(self):
        path = consent.consent_path(self.home)
        real = self.home.parent / "elsewhere.json"
        real.write_bytes(path.read_bytes())
        path.unlink()
        try:
            os.symlink(real, path)
        except (OSError, NotImplementedError):
            self.skipTest("this platform cannot create a symlink here")
        self.both("no_consent", make_gate(self.home, self.hub))

    def test_an_unreadable_state_file_refuses(self):
        sharing_state.state_path(self.home).write_bytes(b"{not json")
        self.both("state_unreadable", make_gate(self.home, self.hub))

    def test_a_linked_state_file_refuses(self):
        real = self.home.parent / "state-elsewhere.json"
        real.write_text("{}", encoding="utf-8")
        try:
            os.symlink(real, sharing_state.state_path(self.home))
        except (OSError, NotImplementedError):
            self.skipTest("this platform cannot create a symlink here")
        self.both("state_unreadable", make_gate(self.home, self.hub))

    def test_upload_body_cap_and_type(self):
        g = make_gate(self.home, self.hub)
        self.assertRefused("body_too_large", lambda: g.upload(b"x" * (gate.UPLOAD_MAX_BYTES + 1)))
        for body in ("{}", None, bytearray(b"{}"), b""):
            with self.subTest(body=body):
                self.assertRefused("body_invalid", lambda: g.upload(body))
        self.assertEqual(gate.UPLOAD_MAX_BYTES, 262_144)
        g.upload(b"x" * gate.UPLOAD_MAX_BYTES)
        self.assertEqual(len(self.hub.calls), 1)

    def test_paths_are_fixed_constants(self):
        self.assertEqual((gate.UPLOAD_PATH, gate.HEARTBEAT_PATH), ("/v1/upload", "/v1/heartbeat"))


class SignedRequests(unittest.TestCase):
    """A2/A4: what the Gate sends once every gate is open."""

    def setUp(self):
        self.home = temp_home(self)
        grant(self.home)
        self.clock = Clock()

    def test_heartbeat_is_a_signed_post_with_an_empty_body(self):
        hub = FakeHub(heartbeat_ok())
        response = make_gate(self.home, hub, clock=self.clock).heartbeat()
        request, = hub.calls
        self.assertEqual((request.method, request.url, request.body), ("POST", ORIGIN + "/v1/heartbeat", b""))
        self.assertEqual(set(dict(request.headers)), {"Kitguide-Guild", "Kitguide-Device", "Kitguide-Timestamp",
                                                      "Kitguide-Signature"})
        self.assertEqual(header(request, "Kitguide-Guild"), GUILD)
        self.assertEqual(header(request, "Kitguide-Device"), credential().device_id)
        self.assertRegex(header(request, "Kitguide-Timestamp"), r"\A[1-9][0-9]{12}\Z")
        self.assertEqual(len(base64.urlsafe_b64decode(header(request, "Kitguide-Signature") + "==")), 64)
        self.assertTrue(signature_valid(request))
        self.assertEqual((response.status, response.ok, response.slot_taken), (200, True, True))

    def test_upload_signs_the_exact_document_bytes(self):
        hub = FakeHub(upload_ok())
        body = b'{"format":"guildhub-share"}'
        response = make_gate(self.home, hub, clock=self.clock).upload(body)
        request, = hub.calls
        self.assertEqual((request.method, request.url, request.body), ("POST", ORIGIN + "/v1/upload", body))
        self.assertEqual(dict(request.headers).get("Content-Type"), "application/json")
        self.assertTrue(signature_valid(request))
        self.assertEqual((response.received_at, response.expires_at), (T0, T0 + 30 * 86_400_000))

    def test_timestamp_is_the_corrected_clock_or_one_past_the_last_sent(self):
        hub = FakeHub()
        g = make_gate(self.home, hub, clock=self.clock)
        g.heartbeat()
        g.heartbeat()
        sharing_state.StateStore(self.home).update(lambda s: s.update(clock_offset_ms=5_000))
        g.heartbeat()
        stamps = [int(header(r, "Kitguide-Timestamp")) for r in hub.calls]
        self.assertEqual(stamps, [T0, T0 + 1, T0 + 5_000])

    def test_last_sent_is_persisted_before_the_request_leaves(self):
        seen = []

        def on_call(request):
            seen.append((int(header(request, "Kitguide-Timestamp")),
                         json.loads(sharing_state.state_path(self.home).read_text(encoding="utf-8"))["last_sent_ms"]))
        make_gate(self.home, FakeHub(on_call=on_call), clock=self.clock).heartbeat()
        (stamp, stored), = seen
        self.assertEqual(stamp, stored)

    def refused_after_four_used_stamps(self, code):
        """Four heartbeats (accepted, lost, internal_error, auth_replayed: each stamp stays used), then the local
        clock jumps 10 minutes ahead and the fifth is refused with `code`. Returns (gate, hub, store)."""
        home = temp_home(self)
        grant(home)
        clock = Clock(T0)
        hub = FakeHub(heartbeat_ok(), OSError("reset"), refusal(500, "internal_error"),
                      refusal(401, "auth_replayed"), refusal(401, code, {"Date": "Fri, 15 Jan 2027 08:00:00 GMT"}),
                      heartbeat_ok())
        g = make_gate(home, hub, clock=clock)
        for _ in range(4):
            g.heartbeat()
        clock.advance(10 * 60_000)
        self.assertEqual(g.heartbeat().error, code)
        return g, hub, sharing_state.StateStore(home)

    def test_a_refused_auth_stale_stamp_taken_from_the_clock_is_not_used_up(self):
        """Review round 2: the hub consumes no stamp it answered auth_stale, so a stamp that came from the clock
        (above the floor + 1) is given back: last_sent_ms returns to the floor it had before that request."""
        g, hub, store = self.refused_after_four_used_stamps("auth_stale")
        self.assertEqual(store.load()["last_sent_ms"], T0 + 3)  # the floor from before the refused request
        store.update(lambda s: s.update(clock_offset_ms=-10 * 60_000))  # what the producer saves from Date
        g.heartbeat()
        stamps = [int(header(r, "Kitguide-Timestamp")) for r in hub.calls]
        self.assertEqual(stamps, [T0, T0 + 1, T0 + 2, T0 + 3, T0 + 600_000, T0 + 4])
        self.assertEqual(store.load()["last_sent_ms"], T0 + 4)

    def test_a_refused_auth_missing_stamp_stays_used(self):
        """Review round 3: only auth_stale gives a stamp back; an auth_missing stamp stays used like any other."""
        g, hub, store = self.refused_after_four_used_stamps("auth_missing")
        self.assertEqual(store.load()["last_sent_ms"], T0 + 600_000)
        store.update(lambda s: s.update(clock_offset_ms=-10 * 60_000))
        g.heartbeat()
        stamps = [int(header(r, "Kitguide-Timestamp")) for r in hub.calls]
        self.assertEqual(stamps, [T0, T0 + 1, T0 + 2, T0 + 3, T0 + 600_000, T0 + 600_001])
        self.assertEqual(store.load()["last_sent_ms"], T0 + 600_001)

    def test_a_stale_stamp_taken_from_the_floor_stays_used(self):
        """Review round 3: a refused stamp that is floor + 1 is never given back, so the next one is new."""
        floor = T0 + 3_600_000
        sharing_state.StateStore(self.home).update(lambda s: s.update(last_sent_ms=floor))
        stale = refusal(401, "auth_stale", {"Date": "Fri, 15 Jan 2027 08:00:00 GMT"})
        hub = FakeHub(stale, stale)
        g = make_gate(self.home, hub, clock=Clock(T0))
        self.assertEqual([g.heartbeat().error, g.heartbeat().error], ["auth_stale", "auth_stale"])
        self.assertEqual([int(header(r, "Kitguide-Timestamp")) for r in hub.calls], [floor + 1, floor + 2])
        self.assertEqual(sharing_state.StateStore(self.home).load()["last_sent_ms"], floor + 2)
        self.assertNotEqual(header(hub.calls[0], "Kitguide-Signature"), header(hub.calls[1], "Kitguide-Signature"))

    def test_can_resign_edges(self):
        """A re-sign is allowed only when the next stamp (at least last_sent_ms + 1) is within 5 minutes of the
        corrected clock (local + clock_offset_ms)."""
        self.assertEqual(gate.WINDOW_MS, 300_000)
        store = sharing_state.StateStore(self.home)
        for offset, local in ((0, T0), (-20 * 60_000, T0 + 20 * 60_000), (7_000, T0 - 7_000)):
            g = make_gate(self.home, FakeHub(), clock=Clock(local))
            for ahead, expected in ((-3_600_000, True), (0, True), (299_999, True), (300_000, False), (3_600_000, False)):
                with self.subTest(offset=offset, ahead=ahead):
                    store.update(lambda s: s.update(clock_offset_ms=offset, last_sent_ms=T0 + ahead))
                    self.assertIs(g.can_resign(), expected)

    def test_last_sent_survives_a_restart_and_a_clock_that_went_back(self):
        hub = FakeHub()
        make_gate(self.home, hub, clock=Clock(T0)).heartbeat()
        make_gate(self.home, hub, clock=Clock(T0 - 3_600_000)).heartbeat()  # a new Gate: as after a restart
        self.assertEqual([int(header(r, "Kitguide-Timestamp")) for r in hub.calls], [T0, T0 + 1])

    def test_a_timestamp_that_is_not_13_digits_is_refused_and_not_recorded(self):
        hub = FakeHub()
        with self.assertRaises(gate.GateRefused) as caught:
            make_gate(self.home, hub, clock=Clock(999_999_999_999)).heartbeat()
        self.assertEqual(caught.exception.code, "clock_invalid")
        self.assertEqual(hub.calls, [])
        self.assertEqual(sharing_state.StateStore(self.home).load()["last_sent_ms"], 0)

    def test_signed_requests_are_serialized_one_at_a_time_in_timestamp_order(self):
        active, peak, lock = [0], [0], threading.Lock()

        def on_call(request):
            with lock:
                active[0] += 1
                peak[0] = max(peak[0], active[0])
            time.sleep(0.01)
            with lock:
                active[0] -= 1
        hub = FakeHub(on_call=on_call)
        gates = [make_gate(self.home, hub, clock=self.clock) for _ in range(6)]
        threads = [threading.Thread(target=g.heartbeat) for g in gates]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        stamps = [int(header(r, "Kitguide-Timestamp")) for r in hub.calls]
        self.assertEqual(peak[0], 1)
        self.assertEqual(stamps, sorted(stamps))
        self.assertEqual(len(set(stamps)), 6)

    def test_a_latch_for_another_device_is_cleared_by_a_new_credential(self):
        old = credential(OTHER_SEED)
        store = sharing_state.StateStore(self.home)
        store.update(lambda s: s.update(signed_out_device=old.device_id))
        hub = FakeHub()
        make_gate(self.home, hub, clock=self.clock).heartbeat()
        self.assertEqual(len(hub.calls), 1)
        self.assertIsNone(store.load()["signed_out_device"])

    def test_a_network_error_is_a_lost_response_with_no_error_text(self):
        hub = FakeHub(OSError("connection reset by 203.0.113.9 secret-detail"))
        response = make_gate(self.home, hub, clock=self.clock).heartbeat()
        self.assertEqual((response.status, response.error, response.ok), (0, "network_error", False))
        self.assertNotIn("secret-detail", repr(response))

    def test_only_known_error_codes_are_kept_never_other_body_text(self):
        cases = [
            (refusal(403, "guild_frozen", note="LEAK-A"), 403, "guild_frozen"),
            (refusal(400, "<b>LEAK-B</b>"), 400, "unrecognized_error"),
            (reply(502, raw=b"<html>LEAK-C</html>"), 502, "unreadable_response"),
            (reply(200, raw=b"LEAK-D"), 200, "unreadable_response"),
            (reply(200, {"ok": "yes", "detail": "LEAK-E"}), 200, "unreadable_response"),
        ]
        for answer, status, code in cases:
            with self.subTest(code=code):
                response = make_gate(self.home, FakeHub(answer), clock=self.clock).heartbeat()
                self.assertEqual((response.status, response.error, response.ok), (status, code, False))
                self.assertNotIn("LEAK", repr(response))

    def test_upload_section_results_are_typed_stored_or_kept_newer(self):
        for results in (("stored",), ("kept_newer",), ("stored", "kept_newer")):
            with self.subTest(results=results):
                response = make_gate(self.home, FakeHub(upload_ok(results=results)), clock=self.clock).upload(b"{}")
                self.assertEqual((response.ok, response.error, response.results), (True, None, results))
        response = make_gate(self.home, FakeHub(heartbeat_ok()), clock=self.clock).heartbeat()
        self.assertEqual((response.ok, response.results, response.slot_taken), (True, None, True))
        unreadable = [[], [{"kind": "addons.inventory"}], [{"result": "LEAK-F"}], [{"result": "stored"}, {"result": None}],
                      ["stored"], "stored", {"result": "stored"}, None]
        for sections in unreadable:
            with self.subTest(sections=sections):
                answer = reply(200, {"ok": True, "received_at": T0, "sections": sections})
                response = make_gate(self.home, FakeHub(answer), clock=self.clock).upload(b"{}")
                self.assertEqual((response.status, response.ok, response.error, response.results),
                                 (200, False, "unreadable_response", None))
                self.assertNotIn("LEAK", repr(response))

    def test_date_and_retry_after_are_parsed_strictly(self):
        date = {"Date": "Fri, 15 Jan 2027 07:00:00 GMT"}
        response = make_gate(self.home, FakeHub(refusal(401, "auth_stale", date)), clock=self.clock).heartbeat()
        self.assertEqual((response.error, response.date_ms), ("auth_stale", 1_799_996_400_000))
        for value, parsed in (("120", 120), ("1", 1), ("900", 900), ("0", None), ("901", None), ("1.5", None),
                              ("abc", None), (" 60", None), ("+60", None)):
            with self.subTest(value=value):
                answer = refusal(429, "upload_throttled", {"Retry-After": value})
                response = make_gate(self.home, FakeHub(answer), clock=self.clock).upload(b"{}")
                self.assertEqual(response.retry_after_s, parsed)
        response = make_gate(self.home, FakeHub(refusal(401, "auth_stale", {"Date": "yesterday"})),
                             clock=self.clock).heartbeat()
        self.assertIsNone(response.date_ms)

    def test_the_private_key_never_reaches_state_responses_or_refusals(self):
        hub = FakeHub(upload_ok(), refusal(401, "auth_invalid"))
        g = make_gate(self.home, hub, clock=self.clock)
        texts = [repr(g.upload(b"{}")), repr(g.heartbeat()), repr(g)]
        sharing_state.StateStore(self.home).update(lambda s: s.update(signed_out_device=credential().device_id))
        try:
            g.heartbeat()
        except gate.GateRefused as error:
            texts += [repr(error), str(error)]
        texts.append(sharing_state.state_path(self.home).read_text(encoding="utf-8"))
        texts += [repr(r) for r in hub.calls]
        for text in texts:
            for secret in secret_spellings():
                self.assertNotIn(secret, text)


class _Stub(BaseHTTPRequestHandler):
    seen = []

    def do_POST(self):  # noqa: N802 - http.server API
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        _Stub.seen.append((self.command, self.path, dict(self.headers), body))
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/v1/heartbeat")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path == "/throttled":
            data = b'{"ok":false,"error":"upload_throttled"}'
            self.send_response(429)
            self.send_header("Retry-After", "42")
        else:
            data = b'{"ok":true,"slot_taken":true}'
            self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class UrllibTransportOnLoopback(unittest.TestCase):
    """The default transport against a stub bound to 127.0.0.1 only. The Gate (https only) is not used here."""

    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _Stub)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        _Stub.seen.clear()

    def send(self, path, body=b"", headers=(("Kitguide-Timestamp", "1800000000000"),)):
        return gate.urllib_transport(gate.TransportRequest("POST", self.base + path, headers, body, 5))

    def test_sends_the_exact_bytes_and_headers_and_returns_the_answer(self):
        response = self.send("/v1/heartbeat")
        (method, path, headers, body), = _Stub.seen
        self.assertEqual((method, path, body, headers["Kitguide-Timestamp"]), ("POST", "/v1/heartbeat", b"", "1800000000000"))
        self.assertEqual((response.status, json.loads(response.body)), (200, {"ok": True, "slot_taken": True}))

    def test_an_error_status_is_an_answer_with_its_headers(self):
        response = self.send("/throttled", b"{}")
        self.assertEqual((response.status, response.headers.get("retry-after")), (429, "42"))

    def test_redirects_are_never_followed(self):
        response = self.send("/redirect")
        self.assertEqual(response.status, 302)
        self.assertEqual([seen[1] for seen in _Stub.seen], ["/redirect"])

    def test_proxies_from_the_environment_are_ignored(self):
        dead = "http://127.0.0.1:9"
        with patch.dict(os.environ, {"HTTP_PROXY": dead, "http_proxy": dead, "HTTPS_PROXY": dead, "https_proxy": dead,
                                     "ALL_PROXY": dead, "all_proxy": dead, "NO_PROXY": "", "no_proxy": ""}):
            response = self.send("/v1/heartbeat")
        self.assertEqual(response.status, 200)
        self.assertEqual(len(_Stub.seen), 1)

    def test_a_refused_connection_raises_for_the_gate_to_treat_as_lost(self):
        with self.assertRaises(OSError):
            gate.urllib_transport(gate.TransportRequest("POST", "http://127.0.0.1:9/v1/heartbeat", (), b"", 2))


if __name__ == "__main__":
    unittest.main()
