"""Ring 0 slice 9a (dark) pairing: Gate, begin URLs, guild-pairing.json, bridge actions. FakeHub and in-memory key store only."""
import json
import os
import socket
import unittest
import urllib.request
from unittest.mock import MagicMock, patch

from kg_producer_support import (ALLOW, GUILD, OTHER_GUILD, OTHER_SEED, ORIGIN, SEED, T0, FakeHub, credential, grant,
                                 header, heartbeat_ok, make_gate, refusal, reply, signature_valid, temp_home, upload_ok)

from desktop_bridge import READ_ACTIONS, Desktop
from guildhub import device_key, ed25519, gate, pairing_state, sharing_state, signing

CODE, NORMAL = "abcd-efgh-jkmn", "ABCDEFGHJKMN"
PAIRED = reply(201, {"ok": True, "device_id": "d" * 32, "member_id": "m-1", "status": "pending"})
ME_ACTIVE = reply(200, {"ok": True, "device": {"status": "active"}, "member": {"status": "active"}})
ME_REVOKED = reply(200, {"ok": True, "device": {"status": "revoked"}})


class FakeStore:
    def __init__(self, seed=None):
        self.seed, self.writes, self.deletes, self._read = seed, 0, 0, lambda: self.seed
    def write(self, seed):
        self.seed, self.writes = seed, self.writes + 1
    def delete(self):
        found, self.seed, self.deletes = self.seed is not None, None, self.deletes + 1
        return found


def refused(case, call, code):
    with case.assertRaises(gate.GateRefused) as caught:
        call()
    case.assertEqual(caught.exception.code, code)
    return str(caught.exception)


class GateFixes(unittest.TestCase):
    def setUp(self):
        self.home = temp_home(self)

    def gate(self, *answers, **options):
        self.hub = FakeHub(*answers)
        return make_gate(self.home, self.hub, cred=None, **options)  # no credential provider: pairing never asks it

    def test_pair_accepts_200_and_201_devices_me_only_200_and_retry_after_up_to_a_day(self):
        for status, ok in ((201, True), (200, True), (202, False), (204, False), (302, False), (400, False)):
            answer = self.gate(reply(status, {"ok": True, "status": "active"})).pair(GUILD, CODE, credential())
            self.assertEqual((answer.ok, answer.error), (ok, None if ok else "unreadable_response"), status)
        self.assertEqual(self.gate(reply(201, json.loads(ME_ACTIVE.body))).device_status(GUILD, credential()).error, "unreadable_response")
        me = self.gate(ME_ACTIVE).device_status(GUILD, credential())
        self.assertEqual((me.ok, me.device_status, me.member_status), (True, "active", "active"))
        for body in ({"ok": True, "status": "weird"}, {"ok": True, "status": ["active"]}, {"ok": True}):
            self.assertEqual(self.gate(reply(201, body)).pair(GUILD, CODE, credential()).error, "unreadable_response")
        self.assertEqual(self.gate(reply(200, {"ok": True, "device": {"status": {}}})).device_status(GUILD, credential()).error, "unreadable_response")
        self.assertEqual(self.gate(refusal(403, "pairing_invalid")).pair(GUILD, CODE, credential()).error, "pairing_invalid")
        for value, seconds in (("900", 900), ("901", 901), ("3600", 3600), ("86400", 86400), ("86401", None),
                               ("0", None), ("01", None), ("1.5", None), ("abc", None), ("999999", None)):
            answer = self.gate(refusal(429, "rate_limited", {"Retry-After": value})).pair(GUILD, CODE, credential())
            self.assertEqual(answer.retry_after_s, seconds, value)  # pairing: up to the hub's daily 86,400 s

    def test_upload_and_heartbeat_keep_200_only_and_the_900_second_cap(self):
        grant(self.home)
        stored = {"ok": True, "received_at": T0, "sections": [{"kind": "addons.inventory", "result": "stored"}]}
        g = make_gate(self.home, FakeHub(reply(201, {"ok": True, "slot_taken": True}), reply(201, stored),
                                         *(refusal(429, "rate_limited", {"Retry-After": v}) for v in ("901", "900"))))
        self.assertEqual((g.heartbeat().error, g.upload(b'{"x":1}').error), ("unreadable_response",) * 2)
        self.assertEqual((g.heartbeat().retry_after_s, g.heartbeat().retry_after_s), (None, 900))

    def test_urllib_get_sends_no_body_and_post_keeps_it(self):
        captured, answer, opener = [], MagicMock(status=200, headers={}), MagicMock()
        answer.read.return_value, answer.__enter__.return_value = b'{"ok":true}', answer
        opener.open.side_effect = lambda request, timeout: captured.append(request) or answer
        with patch.object(urllib.request, "build_opener", lambda *handlers: opener):
            gate.urllib_transport(gate.TransportRequest("GET", ORIGIN + gate.DEVICE_PATH, (), b"", 5))
            gate.urllib_transport(gate.TransportRequest("POST", ORIGIN + gate.PAIR_PATH, (), b"{}", 5))
        handler, handler.parent = urllib.request.HTTPSHandler(), urllib.request.OpenerDirector()
        for request in captured:
            handler.do_request_(request)  # what urllib adds before sending: a body length only when data is not None
        self.assertEqual((captured[0].data, captured[0].has_header("Content-length")), (None, False))
        self.assertEqual((captured[1].data, captured[1].get_method(), captured[1].has_header("Content-length")), (b"{}", "POST", True))

    def test_pair_is_a_post_and_devices_me_a_bodiless_get_signed_by_the_new_key(self):
        answer = self.gate(PAIRED).pair(GUILD, "ABCD EFGH-jkmn", credential(OTHER_SEED))
        request = self.hub.calls[0]
        self.assertEqual((request.method, request.url), ("POST", ORIGIN + "/v1/devices/pair"))
        self.assertEqual(request.body, json.dumps({"public_key": signing.b64url(ed25519.public_key(OTHER_SEED)),
                                                   "pairing_code": NORMAL}, separators=(",", ":")).encode())
        self.assertEqual((header(request, "Content-Type"), header(request, "Kitguide-Guild"), header(request, "Kitguide-Device")),
                         ("application/json", GUILD, credential(OTHER_SEED).device_id))
        self.assertTrue(signature_valid(request, OTHER_SEED))
        self.assertEqual((answer.status, answer.ok, answer.member_status, answer.device_status), (201, True, "pending", None))
        self.assertEqual(self.gate(ME_REVOKED).device_status(GUILD, credential()).device_status, "revoked")
        request = self.hub.calls[0]
        self.assertEqual((request.method, request.url, request.body), ("GET", ORIGIN + "/v1/devices/me", b""))
        self.assertNotIn("Content-Type", dict(request.headers))
        self.assertTrue(signature_valid(request))

    def test_every_signed_route_shares_last_sent_ms(self):
        grant(self.home)
        g = make_gate(self.home, hub := FakeHub(PAIRED, ME_ACTIVE, heartbeat_ok(), upload_ok()))
        g.pair(GUILD, CODE, credential()), g.device_status(GUILD, credential()), g.heartbeat(), g.upload(b'{"x":1}')
        self.assertEqual([int(header(r, "Kitguide-Timestamp")) for r in hub.calls], [T0, T0 + 1, T0 + 2, T0 + 3])
        self.assertEqual(sharing_state.StateStore(self.home).load()["last_sent_ms"], T0 + 3)
        self.assertEqual(sorted(p.name for p in self.home.iterdir()),
                         ["guild-sharing-consent.json", sharing_state.STATE_FILE, sharing_state.LOCK_FILE])

    def test_the_pairing_path_checks_the_origin_but_not_consent_credential_or_latch(self):
        for call in (lambda g: g.pair(GUILD, CODE, credential()), lambda g: g.device_status(GUILD, credential()),
                     lambda g: g.begin_url("enroll", GUILD, "SECRET-INVITE")):
            self.assertNotIn("SECRET", refused(self, lambda: call(self.gate(allowlist=frozenset())), "hub_not_configured"))
        for origin, code in (("http://hub.example.invalid", "not_https"), (ORIGIN + "/x", "not_https"), (ORIGIN + "?", "query_in_url")):
            refused(self, lambda: self.gate(allowlist={origin}).pair(GUILD, CODE, credential()), code)
        refused(self, lambda: self.gate().pair(GUILD, CODE, None), "not_paired")
        refused(self, lambda: self.gate().pair(GUILD, CODE, credential(guild=OTHER_GUILD)), "not_paired")
        self.assertEqual((self.hub.calls, list(self.home.iterdir())), ([], []))
        latched = credential().device_id
        sharing_state.StateStore(self.home).update(lambda state: state.update(signed_out_device=latched))
        g = self.gate(PAIRED, ME_ACTIVE)  # no consent was ever granted and the credential provider returns None
        self.assertTrue(g.pair(GUILD, CODE, credential()).ok and g.device_status(GUILD, credential()).ok)
        self.assertEqual(sharing_state.StateStore(self.home).load()["signed_out_device"], latched)
        refused(self, g.heartbeat, "not_paired")
        refused(self, make_gate(self.home, self.hub).heartbeat, "signed_out")
        self.assertEqual(len(self.hub.calls), 2)

    def test_pairing_code_normalization_and_exact_encoded_begin_urls(self):
        for typed in ("abcd-efgh-jkmn", "ABCD EFGH JKMN", "abcdefghjkmn", " ab-cd efgh  jkmn-", "0123-4567-89VZ"):
            self.assertEqual(gate.normalize_pairing_code(typed), typed.upper().replace(" ", "").replace("-", ""))
        for bad in ("ABCD-EFGH-JKMI", "ABCD-EFGH-JKML", "ABCD-EFGH-JKMO", "ABCD-EFGH-JKMU", "ABCD-EFGH-JKM", "ABCD-EFGH-JKMNP",
                    "", "ABCD\tEFGH-JKMN", "ABCDEFGHJK\ufb00", "ABCD_EFGH_JKMN", "A" * 100, 123456789012, b"ABCDEFGHJKMN", None):
            self.assertEqual(refused(self, lambda: gate.normalize_pairing_code(bad), "pairing_code_invalid"), "pairing_code_invalid")
        g = self.gate()
        self.assertEqual(g.begin_url("login", GUILD), f"{ORIGIN}/v1/login/begin?guild_id={GUILD}")
        self.assertEqual(g.begin_url("enroll", GUILD, "a&b c+d/e=f?g#h\u00e9"),
                         f"{ORIGIN}/v1/enroll/begin?guild_id={GUILD}&invite_code=a%26b%20c%2Bd%2Fe%3Df%3Fg%23h%C3%A9")
        for args, code in ((("login", GUILD, "SECRET-INVITE"), "invite_invalid"), (("enroll", GUILD), "invite_invalid"),
                           (("enroll", GUILD, ""), "invite_invalid"), (("enroll", GUILD, "SECRET\ud800"), "invite_invalid"),
                           (("enroll", GUILD, "SECRET\tX"), "invite_invalid"), (("enroll", GUILD, "S" * 513), "invite_invalid"),
                           (("enroll", GUILD, 5), "invite_invalid"), (("enroll", GUILD.upper(), "SECRET-INVITE"), "guild_invalid"),
                           (("enroll", None, "SECRET-INVITE"), "guild_invalid"), (("other", GUILD, "SECRET-INVITE"), "kind_invalid"),
                           ((["enroll"], GUILD, "SECRET-INVITE"), "kind_invalid")):
            self.assertNotIn("SECRET", refused(self, lambda: g.begin_url(*args), code))


class PairingStateFile(unittest.TestCase):
    def setUp(self):
        self.home = temp_home(self)
        self.path = self.home / "guild-pairing.json"

    def test_round_trip_and_clear(self):
        self.assertEqual((pairing_state.load_guild_id(self.home), pairing_state.clear_pairing(self.home)), (None, False))
        pairing_state.save_guild_id(self.home, GUILD), pairing_state.save_guild_id(self.home, OTHER_GUILD)
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), {"schema": 1, "guild_id": OTHER_GUILD})
        self.assertEqual(pairing_state.load_guild_id(self.home), OTHER_GUILD)
        self.assertEqual([p.name for p in self.home.iterdir() if p.suffix == ".tmp"], [])
        self.assertEqual((pairing_state.clear_pairing(self.home), pairing_state.clear_pairing(self.home),
                          pairing_state.load_guild_id(self.home)), (True, False, None))
        for bad in (GUILD.upper(), GUILD[:-1], None, 7):
            self.assertRaises(ValueError, pairing_state.save_guild_id, self.home, bad)
        self.assertFalse(self.path.exists())

    def test_corrupt_or_unknown_content_fails_closed_and_is_never_overwritten(self):
        for text in ("{not json", "null", "[]", '{"schema": 1}', f'{{"schema": 1, "guild_id": "{GUILD}", "invite": "x"}}',
                     f'{{"schema": 2, "guild_id": "{GUILD}"}}', f'{{"schema": true, "guild_id": "{GUILD}"}}',
                     '{"schema": 1, "guild_id": "ABC"}', f'{{"schema": 1, "guild_id": "{GUILD}", "guild_id": "{GUILD}"}}',
                     "\ufeff{}", " " * 70_000):
            self.path.write_text(text, encoding="utf-8")
            with self.assertRaises(pairing_state.PairingStateUnreadable) as caught:
                pairing_state.load_guild_id(self.home)
            self.assertEqual(caught.exception.code, "pairing_state_unreadable")
            self.assertRaises(pairing_state.PairingStateUnreadable, pairing_state.save_guild_id, self.home, OTHER_GUILD)
            self.assertEqual(self.path.read_text(encoding="utf-8"), text)

    def test_a_linked_file_is_refused_and_never_followed(self):
        target = self.home.parent / "elsewhere.json"
        target.write_text(json.dumps({"schema": 1, "guild_id": GUILD}), encoding="utf-8")
        try:
            os.symlink(target, self.path)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks are not available here")
        for call in (pairing_state.load_guild_id, lambda home: pairing_state.save_guild_id(home, OTHER_GUILD), pairing_state.clear_pairing):
            self.assertRaises(pairing_state.PairingStateUnreadable, call, self.home)
        self.assertTrue(self.path.is_symlink())
        self.assertEqual(json.loads(target.read_text(encoding="utf-8"))["guild_id"], GUILD)


class BridgePairingActions(unittest.TestCase):
    def setUp(self):
        self.home = temp_home(self)
        self.app = Desktop(self.home)
        self.store = self.app.pairing_key_store = FakeStore()
        self.hub = FakeHub()
        for patcher in (patch.object(gate, "HUB_ORIGINS", ALLOW), patch.object(gate, "urllib_transport", self.hub)):
            patcher.start()  # the Gate's module defaults: an allowlisted test origin and the fake hub
            self.addCleanup(patcher.stop)

    def ask(self, action, payload=None):
        return self.app.request(action, {} if payload is None else payload)

    def pair(self):
        return self.ask("guild_pairing_pair", {"guild_id": GUILD, "pairing_code": CODE})

    def assertClean(self, *results):
        text = json.dumps(results)
        for secret in (NORMAL, CODE, "SECRET", *(signing.b64url(ed25519.public_key(s)) for s in (SEED, OTHER_SEED)),
                       *(header(request, "Kitguide-Signature") for request in self.hub.calls)):
            self.assertNotIn(secret, text)

    def test_production_defaults_send_nothing_create_no_key_and_write_nothing(self):
        refuse = MagicMock(side_effect=AssertionError("no network in the default build"))
        before = sorted(p.name for p in self.home.iterdir())
        with patch.object(gate, "HUB_ORIGINS", frozenset()), patch.object(gate, "urllib_transport", refuse), \
                patch.object(socket.socket, "connect", refuse):
            status = self.ask("guild_pairing_status")
            results = [self.ask(action, payload) for action, payload in (
                ("guild_pairing_pair", {"guild_id": GUILD, "pairing_code": CODE}), ("guild_pairing_check", {"guild_id": GUILD}),
                ("guild_pairing_begin_url", {"kind": "enroll", "guild_id": GUILD, "invite_code": "SECRET-INVITE"}))]
        self.assertEqual((status["state"], status["reason"], status["configured"], status["guild_id"], status["key"]),
                         ("off", "hub_not_configured", False, None, "none"))
        self.assertEqual([(r["state"], r["reason"], r.get("url")) for r in results], [("refused", "hub_not_configured", None)] * 3)
        self.assertEqual((sorted(p.name for p in self.home.iterdir()), self.store.writes, self.app.job, "guild_pairing_status" in READ_ACTIONS),
                         (before, 0, None, True))
        self.assertClean(status, *results)

    def test_pair_saves_the_guild_and_bad_input_uses_no_key_no_network_and_no_file(self):
        self.hub.answers = [PAIRED]
        result = self.pair()
        self.assertEqual((result["state"], result["member_status"], self.store.writes), ("paired", "pending", 1))
        self.assertEqual(pairing_state.load_guild_id(self.home), GUILD)
        self.assertTrue(signature_valid(self.hub.calls[0], self.store.seed))
        status = self.ask("guild_pairing_status")
        self.assertEqual((status["configured"], status["guild_id"], status["key"]), (True, GUILD, "present"))
        self.assertEqual(self.ask("guild_pairing_begin_url", {"kind": "login", "guild_id": GUILD})["url"],
                         f"{ORIGIN}/v1/login/begin?guild_id={GUILD}")
        self.assertClean(result, status)
        self.hub.calls, self.store.seed, self.store.writes = [], None, 0
        pairing_state.clear_pairing(self.home)
        for payload in ({}, {"guild_id": GUILD, "pairing_code": "ABCD-EFGH-JKMI"}, {"guild_id": "x", "pairing_code": CODE}, ["x"]):
            result = self.ask("guild_pairing_pair", payload)
            self.assertEqual(result["state"], "refused")
            self.assertClean(result)
        self.assertEqual((self.hub.calls, self.store.writes, (self.home / "guild-pairing.json").exists()), ([], 0, False))

    def test_409_rotates_once_without_resending_and_the_next_pair_uses_the_new_key(self):
        self.store.seed = SEED
        self.hub.answers = [refusal(500, "device_key_reused"), refusal(403, "device_key_reused")]
        for _ in range(2):  # the error code without HTTP 409 never rotates the key
            self.assertEqual((self.pair()["state"], self.store.seed, self.store.writes), ("refused", SEED, 0))
        self.hub.calls, self.hub.answers = [], [refusal(409, "device_key_reused"), PAIRED]
        result = self.pair()
        self.assertEqual((result["state"], result["reason"], result["next"]), ("key_rotated", "device_key_reused", "pair_again_same_code"))
        self.assertEqual((len(self.hub.calls), self.store.writes), (1, 1))
        self.assertNotEqual(self.store.seed, SEED)
        self.assertEqual(self.pair()["state"], "paired")
        rotated = credential(self.store.seed).device_id
        self.assertEqual([header(r, "Kitguide-Device") for r in self.hub.calls], [credential(SEED).device_id, rotated])

    def test_a_corrupt_key_is_never_overwritten_and_clears_only_with_confirmation(self):
        self.store.seed = b"short"
        self.assertEqual(self.pair()["state"], "key_corrupt")
        self.assertEqual(self.ask("guild_pairing_check", {"guild_id": GUILD})["state"], "key_corrupt")
        self.assertEqual(self.ask("guild_pairing_status")["key"], "corrupt")
        for payload in ({}, {"confirm": 1}, {"confirm": "true"}, {"confirm": False}, ["confirm"]):
            self.assertEqual(self.ask("guild_pairing_clear_key", payload)["reason"], "confirm_required")
        self.assertEqual((self.store.seed, self.store.writes, self.store.deletes, self.hub.calls), (b"short", 0, 0, []))
        self.assertEqual(self.ask("guild_pairing_clear_key", {"confirm": True})["state"], "cleared")
        self.assertEqual((self.store.seed, self.store.deletes), (None, 1))
        for seed in (None, SEED):
            self.store.seed = seed
            self.assertEqual(self.ask("guild_pairing_clear_key", {"confirm": True})["reason"], "key_not_corrupt")
        self.assertEqual((self.store.seed, self.store.deletes), (SEED, 1))

    def test_a_lost_201_then_auth_invalid_keeps_the_same_key(self):
        self.store.seed = SEED
        self.hub.answers = [refusal(500, "auth_invalid"), OSError("lost"), refusal(401, "auth_invalid"), PAIRED]
        odd = self.ask("guild_pairing_check", {"guild_id": GUILD})  # auth_invalid without HTTP 401 is a plain refusal
        self.assertEqual((odd["state"], odd["next"]), ("refused", None))
        self.hub.calls = []
        lost = self.pair()
        self.assertEqual((lost["state"], lost["next"]), ("unknown", "check"))
        check = self.ask("guild_pairing_check")  # the guild id saved by the attempt
        self.assertEqual((check["state"], check["reason"], check["next"]), ("not_paired", "auth_invalid", "retry_same_code"))
        self.assertEqual(self.pair()["state"], "paired")
        self.assertEqual(self.hub.paths(), ["/v1/devices/pair", "/v1/devices/me", "/v1/devices/pair"])
        self.assertEqual({header(r, "Kitguide-Device") for r in self.hub.calls}, {credential(SEED).device_id})
        self.assertClean(lost, check)

    def test_check_active_revoked_rate_limited_and_no_key(self):
        self.assertEqual(self.ask("guild_pairing_check")["reason"], "no_guild")
        self.store.seed = SEED
        pairing_state.save_guild_id(self.home, GUILD)
        self.hub.answers = [ME_ACTIVE, ME_REVOKED, refusal(429, "rate_limited", {"Retry-After": "86400"})]
        active = self.ask("guild_pairing_check")
        self.assertEqual((active["state"], active["member_status"]), ("paired", "active"))
        self.assertEqual(self.ask("guild_pairing_check", {"guild_id": GUILD})["state"], "revoked")
        limited = self.pair()
        self.assertEqual((limited["state"], limited["reason"], limited["retry_after_s"]), ("refused", "rate_limited", 86400))
        self.store.seed = None
        self.assertEqual(self.ask("guild_pairing_check")["state"], "no_key")
        self.assertEqual((len(self.hub.calls), self.store.writes), (3, 0))

    def test_failures_are_typed_and_sending_actions_wait_for_a_running_action(self):
        def boom(*args, **kwargs):
            raise RuntimeError("LEAKED-TEXT")
        payload = {"guild_id": GUILD, "pairing_code": CODE, "kind": "login", "confirm": True}
        with patch.object(gate, "Gate", boom), patch.object(device_key, "public_identity", boom):
            for action in ("status", "begin_url", "pair", "check", "clear_key"):
                result = self.ask("guild_pairing_" + action, payload)
                self.assertEqual((result["state"], result["reason"]), ("error", "pairing_failed"))
                self.assertNotIn("LEAKED", json.dumps(result))
        (self.home / "guild-pairing.json").write_text("{not json", encoding="utf-8")
        self.assertEqual(self.ask("guild_pairing_check")["reason"], "pairing_state_unreadable")
        self.assertEqual(self.hub.calls, [])
        self.app._worker = MagicMock(**{"is_alive.return_value": True})
        for action in ("guild_pairing_pair", "guild_pairing_check", "guild_pairing_clear_key"):
            self.assertRaises(Exception, self.ask, action, {"confirm": True})
        self.assertEqual((self.ask("guild_pairing_status")["reason"], self.app.job), ("pairing_state_unreadable", None))


if __name__ == "__main__":
    unittest.main()
