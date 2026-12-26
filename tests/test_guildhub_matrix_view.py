"""Ring 0 #12 slice 12b (dark): the bridge action guild_matrix_view over Gate.guild_addons (12a). FakeHub only."""
from contextlib import nullcontext
import inspect
import json
import threading
import unittest
from unittest.mock import MagicMock, patch

from kg_producer_support import ALLOW, GUILD, ORIGIN, SEED, FakeHub, credential, header, refusal, reply, signature_valid, temp_home
from test_guildhub_guild_addons import EXAMPLE, M1, M2, SECTION, TYPED_ENTRY, TYPED_SECTION, UNKNOWN, changed, listing, sharer
from test_guildhub_pairing import FakeStore

from desktop_bridge import READ_ACTIONS, Desktop
from guildhub import device_key, ed25519, forget, gate, guild_addons, pairing_state, sharing_state, signing

PRODUCTION_ORIGINS = gate.HUB_ORIGINS
NO_GAME = MagicMock(side_effect=AssertionError("the matrix never needs the game"))
BUSY = "An action is still running. Wait for its result."


def plain(code, state):
    return {"state": state, "reason": code, "next": None}


class Base(unittest.TestCase):
    origins = ALLOW

    def setUp(self):
        self.home = temp_home(self)
        self.app = Desktop(self.home)
        self.store = self.app.pairing_key_store = FakeStore()
        self.hub, self.answers = FakeHub(), []
        for patcher in (patch.object(gate, "HUB_ORIGINS", self.origins), patch.object(gate, "urllib_transport", self.hub)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def ask(self, payload=None):
        answer = self.app.request("guild_matrix_view", {} if payload is None else payload)
        self.answers.append(answer)
        return answer

    def paired(self):
        self.store.seed = SEED
        pairing_state.save_guild_id(self.home, GUILD)

    def assertClean(self):
        text = json.dumps(self.answers)
        for secret in (GUILD, "SECRET", "LEAKED", str(self.home), signing.b64url(ed25519.public_key(SEED)), credential().device_id,
                       *(header(r, "Kitguide-Signature") for r in self.hub.calls)):
            self.assertNotIn(secret, text)

    def assertNothing(self, before, lock=False):
        self.assertEqual((self.hub.calls, self.store.writes, self.store.deletes, listing(self.home, lock=lock)), ([], 0, 0, before))


class Production(Base):
    origins = PRODUCTION_ORIGINS

    def test_production_defaults_answer_off_and_read_nothing(self):
        self.assertEqual(PRODUCTION_ORIGINS, frozenset())
        (self.home / pairing_state.FILE).write_text("{not json", encoding="utf-8")
        self.store._read = MagicMock(side_effect=AssertionError("the key is never read"))
        before = listing(self.home)
        with patch.object(pairing_state, "load_guild_id", side_effect=AssertionError("never read")):
            self.assertEqual(self.ask(), plain("hub_not_configured", "off"))
        self.assertNothing(before, lock=True)
        self.store._read.assert_not_called()
        self.assertClean()


class Matrix(Base):
    def test_local_guards_in_order_send_and_write_nothing(self):
        no_key = AssertionError("the key is never read")
        cases = [({"http://hub.example.invalid"}, None, no_key, plain("not_https", "off")),
                 ({ORIGIN + "?"}, None, no_key, plain("query_in_url", "off")),
                 (frozenset(), "{not json", no_key, plain("hub_not_configured", "off")),
                 (ALLOW, None, no_key, plain("not_paired", "not_paired")),
                 (ALLOW, "{not json", no_key, plain("pairing_state_unreadable", "error")),
                 (ALLOW, "null", no_key, plain("pairing_state_unreadable", "error")),
                 (ALLOW, GUILD, None, plain("not_paired", "not_paired")),
                 (ALLOW, GUILD, b"short", plain("key_corrupt", "key_corrupt")),
                 (ALLOW, GUILD, device_key.DeviceKeyUnavailable("LEAKED"), plain("key_unavailable", "key_unavailable")),
                 (ALLOW, GUILD, device_key.DeviceKeyMissing("LEAKED"), plain("key_unavailable", "key_unavailable")),
                 (ALLOW, GUILD, device_key.DeviceKeyStoreError("LEAKED"), plain("key_unavailable", "key_unavailable"))]
        for origins, pairing, key, expected in cases:
            with self.subTest(expected=expected, pairing=pairing), patch.object(gate, "HUB_ORIGINS", frozenset(origins)):
                path = self.home / pairing_state.FILE
                path.unlink(missing_ok=True)
                if pairing == GUILD:
                    pairing_state.save_guild_id(self.home, GUILD)
                elif pairing is not None:
                    path.write_text(pairing, encoding="utf-8")
                read = MagicMock(side_effect=key) if isinstance(key, BaseException) else MagicMock(return_value=key)
                self.store._read, before = read, listing(self.home, lock=True)
                self.assertEqual(self.ask(), expected)
                self.assertNothing(before, lock=True)
                self.assertEqual(read.called, pairing == GUILD)
        self.assertClean()

    def test_gate_refusals_map_by_code(self):
        self.paired()
        table = {"hub_not_configured": "off", "not_https": "off", "query_in_url": "off", "not_paired": "not_paired",
                 "forget_pending": "refused", "forget_state_unreadable": "error", "signed_out": "signed_out",
                 "state_unreadable": "error", "state_busy": "error", "reader_disabled": "off", "reader_unavailable": "off",
                 "clock_invalid": "refused", "no_consent": "refused", "something_new": "refused"}
        for code, state in table.items():
            with self.subTest(code=code), patch.object(gate.Gate, "guild_addons", side_effect=gate.GateRefused(code)):
                self.assertEqual(self.ask(), plain(code, state))

    def test_real_gate_refusals(self):
        self.paired()
        marker, state = self.home / forget.PENDING_FILE, sharing_state.state_path(self.home)
        latch = lambda: sharing_state.StateStore(self.home).update(lambda s: s.update(signed_out_device=credential().device_id))
        cases = [(lambda: marker.write_text(json.dumps(forget.PENDING), encoding="utf-8"), marker.unlink, None, plain("forget_pending", "refused")),
                 (lambda: marker.write_text("null", encoding="utf-8"), marker.unlink, None, plain("forget_state_unreadable", "error")),
                 (latch, state.unlink, None, plain("signed_out", "signed_out")),
                 (lambda: state.write_text("{not json", encoding="utf-8"), state.unlink, None, plain("state_unreadable", "error")),
                 (None, None, patch.object(sharing_state.StateStore, "load", side_effect=sharing_state.StateBusy()), plain("state_busy", "error")),
                 (None, None, patch.object(guild_addons, "KILLED_READERS", frozenset({guild_addons.READER_ID})), plain("reader_disabled", "off")),
                 (None, None, patch.object(guild_addons, "_RULES", None), plain("reader_unavailable", "off")),
                 (None, None, patch.object(gate, "_now_ms", lambda: 10 ** 14), plain("clock_invalid", "refused"))]
        for setup, undo, patcher, expected in cases:
            with self.subTest(expected=expected):
                setup and setup()
                before = listing(self.home, lock=False)
                with patcher or nullcontext():
                    self.assertEqual(self.ask(), expected)
                self.assertNothing(before)
                self.assertIn(listing(self.home).get(sharing_state.LOCK_FILE, b""), [b""])
                undo and undo()
        self.assertClean()

    def test_every_hub_answer_row(self):
        rows = [(reply(200, changed((("served_at",), True))), 200, ("unknown", "unreadable_response", "retry")),
                (reply(200, raw=b"not json"), 200, ("unknown", "unreadable_response", "retry")),
                (refusal(200, "guild_closed"), 200, ("refused", "guild_closed", None)),
                (refusal(200, "SECRET-TEXT"), 200, ("refused", "unrecognized_error", None)),
                (OSError("SECRET-TEXT"), 0, ("unknown", "network_error", "retry")),
                (refusal(401, "auth_invalid"), 401, ("signed_out", "auth_invalid", None)),
                (refusal(401, "member_not_found"), 401, ("refused", "member_not_found", None)),
                (refusal(403, "member_pending"), 403, ("member_pending", "member_pending", None)),
                (refusal(403, "member_suspended"), 403, ("member_suspended", "member_suspended", None)),
                (refusal(403, "guild_closed"), 403, ("refused", "guild_closed", None)),
                (refusal(403, "forbidden_role"), 403, ("refused", "forbidden_role", None)),
                (refusal(404, "bad_request"), 404, ("refused", "bad_request", None)),
                (reply(405, raw=b"<html>SECRET-TEXT</html>"), 405, ("refused", "unrecognized_error", None)),
                (refusal(413, "body_too_large"), 413, ("refused", "body_too_large", None)),
                (refusal(429, "rate_limited"), 429, ("unknown", "rate_limited", "retry")),
                (refusal(500, "matrix_too_large"), 500, ("refused", "matrix_too_large", None)),
                (refusal(500, "internal_error"), 500, ("unknown", "internal_error", "retry")),
                (refusal(503, "hub_not_configured"), 503, ("off", "hub_not_configured", None)),
                (refusal(503, "internal_error"), 503, ("refused", "internal_error", None)),
                (reply(302, raw=b""), 302, ("refused", "unrecognized_error", None)),
                (reply(201, EXAMPLE), 201, ("refused", "unrecognized_error", None)),
                (refusal(400, "bad_request"), 400, ("refused", "bad_request", None)),
                (refusal(403, "auth_stale"), 403, ("refused", "auth_stale", None)),
                (refusal(500, "auth_stale"), 500, ("refused", "auth_stale", None)),
                (refusal(500, "hub_not_configured"), 500, ("refused", "hub_not_configured", None))]
        rows += [(refusal(401, code), 401, ("unknown", code, "retry")) for code in ("auth_missing", "auth_stale", "auth_replayed")]
        self.paired()
        for answer, status, (state, reason, then) in rows:
            with self.subTest(state=state, reason=reason, status=status):
                self.hub.answers = [answer]
                self.assertEqual(self.ask(), {"state": state, "reason": reason, "next": then, "http_status": status})
                self.assertIsNone(sharing_state.StateStore(self.home).load()["signed_out_device"])  # never latched
                self.assertEqual((pairing_state.load_guild_id(self.home), self.store.seed, self.store.deletes), (GUILD, SEED, 0))
        self.assertEqual(len(self.hub.calls), len(rows))
        self.assertClean()

    def test_ready_payload_is_plain_json_lists_with_the_parsers_keys(self):
        self.paired()
        doc = changed((("sharers",), [sharer(M2, True, [UNKNOWN]), *EXAMPLE["sharers"]]))
        self.hub.answers = [reply(200, doc), reply(200, changed((("sharers",), [])))]
        ready = self.ask()
        unknown = {**TYPED_SECTION, "source": None, "confidence": None, "unknown_reason": "not_in_catalog", "entries": None}
        self.assertEqual(ready, {"state": "ready", "reason": None, "next": None, "served_at": EXAMPLE["served_at"], "viewer_role": "officer",
                                 "sharers": [{"member_id": M2, "is_self": True, "sections": [unknown]},
                                             {"member_id": M1, "is_self": False, "sections": [{**TYPED_SECTION, "entries": [TYPED_ENTRY]}]}]})
        self.assertEqual(json.loads(json.dumps(ready)), ready)
        self.assertEqual([type(ready["sharers"]), type(ready["sharers"][1]["sections"]), type(ready["sharers"][1]["sections"][0]["entries"])],
                         [list, list, list])
        self.assertEqual(self.ask()["sharers"], [])
        huge = json.dumps(doc).replace(str(SECTION["age_ms"]), "9" * 5000).encode("utf-8")  # 12a reads it; JSON output cannot
        self.hub.answers = [reply(200, raw=huge)]
        self.assertEqual(self.ask(), plain("matrix_failed", "error"))
        self.assertClean()

    def test_signed_read_writes_only_the_gate_state(self):
        self.paired()
        before = listing(self.home, lock=False)
        self.hub.answers = [reply(200, EXAMPLE), reply(200, EXAMPLE)]
        self.assertEqual([self.ask()["state"], self.ask(["ignored"])["state"]], ["ready", "ready"])
        after = listing(self.home)
        self.assertEqual(set(after) - set(before), {sharing_state.STATE_FILE, sharing_state.LOCK_FILE})
        self.assertEqual({k: v for k, v in after.items() if k in before}, before)
        stamps = [int(header(r, "Kitguide-Timestamp")) for r in self.hub.calls]
        self.assertEqual(sharing_state.StateStore(self.home).load()["last_sent_ms"], stamps[1])
        self.assertLess(*stamps)
        for request in self.hub.calls:
            self.assertEqual((request.method, request.url, request.body), ("GET", ORIGIN + "/v1/guild/addons", b""))
            self.assertTrue(signature_valid(request))
        source = inspect.getsource(Desktop.guild_matrix_view)
        for word in ("open(", "write", "print(", "logging", "unlink", "cache"):
            self.assertNotIn(word, source)
        self.assertClean()

    def test_unexpected_errors_are_matrix_failed(self):
        self.paired()
        for target, name in ((gate.Gate, "guild_addons"), (guild_addons, "classify"), (signing, "DeviceCredential")):
            with self.subTest(name=name), patch.object(target, name, side_effect=RuntimeError(f"LEAKED {self.home}")):
                self.assertEqual(self.ask(), plain("matrix_failed", "error"))
        self.assertClean()


class Dispatch(Base):
    def park(self):  # a real engine thread parked on an Event; released and joined even if the test fails
        release = threading.Event()
        (worker := threading.Thread(target=release.wait, daemon=True)).start()
        self.app._worker = worker
        self.addCleanup(stop := lambda: (release.set(), worker.join(5)))
        return stop

    def test_a_live_worker_refuses_and_sends_nothing(self):
        self.paired()
        self.app.job = job = {"id": "r", "action": "update", "state": "running"}
        before, stop = listing(self.home, lock=True), self.park()
        with self.assertRaisesRegex(Exception, BUSY):
            self.ask()
        self.assertNothing(before, lock=True)
        self.assertEqual(self.app.job, job)
        stop()
        self.hub.answers = [reply(200, EXAMPLE)]
        self.assertEqual(self.ask()["state"], "ready")

    def test_a_saved_waiting_batch_never_blocks_or_is_touched_and_the_game_is_never_needed(self):
        self.paired()
        self.app.job_path.write_text(json.dumps(job := {"id": "w", "action": "update", "state": "waiting", "items": []}), encoding="utf-8")
        saved = self.app.job_path.read_bytes()
        self.app = Desktop(self.home)
        self.app.pairing_key_store, self.app.installation_state = self.store, "unavailable"
        self.assertEqual((bool(self.app._waiting_job()), self.app._worker), (True, None))
        self.hub.answers = [reply(200, EXAMPLE)] * 4
        waiting = MagicMock(side_effect=AssertionError("the waiting job is never read"))
        with patch.object(Desktop, "require_connected", NO_GAME), patch.object(Desktop, "_waiting_job", waiting), \
                patch.object(Desktop, "_begin", side_effect=AssertionError("never the desktop job")):
            for payload in ({}, {"confirm": True}, None, "x"):
                self.assertEqual(self.app.request("guild_matrix_view", payload)["state"], "ready")
        self.assertEqual((self.app.job_path.read_bytes(), self.app.job, len(self.hub.calls)), (saved, job, 4))
        self.assertNotIn("guild_matrix_view", READ_ACTIONS)


if __name__ == "__main__":
    unittest.main()
