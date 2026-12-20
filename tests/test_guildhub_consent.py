"""Ring 0 slice 10a (dark) consent engine: Gate consent routes, consent state files, bridge actions. FakeHub only."""
import json
import os
import socket
import threading
import unittest
from unittest.mock import MagicMock, patch

from kg_producer_support import (ALLOW, GUILD, OTHER_GUILD, ORIGIN, SEED, T0, FakeHub, credential, grant, header,
                                 heartbeat_ok, make_gate, refusal, reply, signature_valid, temp_home)
from test_guildhub_pairing import CODE, PAIRED, FakeStore, refused

from desktop_bridge import READ_ACTIONS, Desktop
from guildhub import consent, ed25519, gate, pairing_state, producer, reader, sharing_state, signing
from portable_steward.library import Game, Library

BODY = b'{"consent_group":"addons.inventory","catalog_version":1,"section_version":1}'
GRANTED = reply(200, {"ok": True, "consent_group": "addons.inventory", "audience": "guild", "catalog_version": 1,
                      "section_version": 1, "granted_at": T0 - 5})
REVOKED = reply(200, {"ok": True, "consent_group": "addons.inventory", "receipt_id": "r-SECRET", "revoked_at": T0})
ALREADY = reply(200, {"ok": True, "consent_group": "addons.inventory", "already_revoked": True})
ITEM = {"consent_group": "addons.inventory", "audience": "guild", "catalog_version": 1, "section_version": 1, "granted_at": T0}
PENDING = {"schema": 1, "consent_group": "addons.inventory", "action": "revoke"}


def me(consents):
    return reply(200, {"ok": True, "served_at": T0, "member": {"status": "active"}, "discord_linked": False,
                       "sections": [{"kind": "addons.inventory"}], "consents": consents, "contact": "SECRET"})


class GateConsentRoutes(unittest.TestCase):
    def setUp(self):
        self.home = temp_home(self)

    def test_grant_revoke_and_me_are_signed_exact_requests_sharing_last_sent_ms(self):
        grant(self.home)
        g = make_gate(self.home, hub := FakeHub(PAIRED, GRANTED, ALREADY, heartbeat_ok(), me([ITEM, {**ITEM, "x": 1}])))
        g.pair(GUILD, CODE, credential())
        granted, revoked = g.consent_grant(GUILD, credential()), g.consent_revoke(GUILD, credential())
        g.heartbeat()
        mine = g.my_consents(GUILD, credential())
        self.assertEqual([int(header(r, "Kitguide-Timestamp")) for r in hub.calls], [T0 + i for i in range(5)])
        self.assertEqual(hub.paths(), ["/v1/devices/pair", "/v1/consent/grant", "/v1/consent/revoke", "/v1/heartbeat", "/v1/me"])
        for request in hub.calls[1:3]:
            self.assertEqual((request.method, request.body, header(request, "Content-Type")), ("POST", BODY, "application/json"))
        self.assertEqual((hub.calls[4].method, hub.calls[4].body), ("GET", b""))
        self.assertNotIn("Content-Type", dict(hub.calls[4].headers))
        self.assertTrue(all(signature_valid(r) for r in hub.calls))
        self.assertEqual((granted.status, granted.ok, granted.granted_at, revoked.already_revoked), (200, True, T0 - 5, True))
        self.assertEqual(mine.consents, (ITEM, ITEM))  # only the five typed keys; /v1/me "sections" is not an upload's
        self.assertIsNone(mine.results)
        self.assertEqual(g.consent_revoke(GUILD, credential()).already_revoked, False)  # FakeHub default: a 200 ok
        self.assertNotIn("SECRET", repr(revoked) + repr(mine))

    def test_the_consent_path_checks_origin_and_credential_but_not_consent_or_latch(self):
        calls = (lambda g, c: g.consent_grant(GUILD, c), lambda g, c: g.consent_revoke(GUILD, c), lambda g, c: g.my_consents(GUILD, c))
        hub = FakeHub()
        for call in calls:
            refused(self, lambda: call(make_gate(self.home, hub, allowlist=frozenset()), credential()), "hub_not_configured")
            for origin, code in (("http://hub.example.invalid", "not_https"), (ORIGIN + "/x", "not_https"), (ORIGIN + "?", "query_in_url")):
                refused(self, lambda: call(make_gate(self.home, hub, allowlist={origin}), credential()), code)
            refused(self, lambda: call(make_gate(self.home, hub), None), "not_paired")
            refused(self, lambda: call(make_gate(self.home, hub), credential(guild=OTHER_GUILD)), "not_paired")
        self.assertEqual((hub.calls, list(self.home.iterdir())), ([], []))  # not even the lock file
        latched = credential().device_id
        sharing_state.StateStore(self.home).update(lambda state: state.update(signed_out_device=latched))
        g, hub.answers = make_gate(self.home, hub, cred=None), [GRANTED, REVOKED, me([])]  # no consent, latched, no provider
        self.assertTrue(all(call(g, credential()).ok for call in calls))
        self.assertEqual(sharing_state.StateStore(self.home).load()["signed_out_device"], latched)
        refused(self, make_gate(self.home, hub).heartbeat, "signed_out")
        sharing_state.StateStore(self.home).update(lambda state: state.update(signed_out_device=None))
        refused(self, lambda: make_gate(self.home, hub).upload(b'{"x":1}'), "no_consent")
        self.assertEqual(len(hub.calls), 3)

    def test_typed_fields_are_strict_and_refusals_keep_status_and_code(self):
        def ask(answer, call="consent_grant"):
            return getattr(make_gate(self.home, FakeHub(answer)), call)(GUILD, credential())
        for body in ({"ok": True}, {"ok": True, "granted_at": True}, {"ok": True, "granted_at": "1"}, {"ok": True, "granted_at": 1.5}):
            self.assertEqual(ask(reply(200, body)).error, "unreadable_response")
        self.assertEqual(ask(reply(201, json.loads(GRANTED.body))).error, "unreadable_response")
        self.assertEqual(ask(reply(200, {"ok": True, "already_revoked": "yes"}), "consent_revoke").already_revoked, False)
        for consents in (None, "x", {}, [None], [{k: v for k, v in ITEM.items() if k != "audience"}], [{**ITEM, "granted_at": True}],
                         [{**ITEM, "catalog_version": "1"}], [{**ITEM, "consent_group": "é"}], [{**ITEM, "audience": "a" * 65}]):
            self.assertEqual(ask(me(consents), "my_consents").error, "unreadable_response", consents)
        self.assertEqual(ask(me([]), "my_consents").consents, ())
        pending = ask(refusal(403, "member_pending"))
        self.assertEqual((pending.status, pending.ok, pending.error), (403, False, "member_pending"))
        self.assertEqual(ask(refusal(429, "rate_limited", {"Retry-After": "86400"}), "consent_revoke").retry_after_s, 86400)


class ConsentStateFiles(unittest.TestCase):
    def setUp(self):
        self.home = temp_home(self)
        self.record, self.pending = consent.consent_path(self.home), self.home / "guild-consent-pending.json"

    def link(self, path):
        target = self.home.parent / "elsewhere.json"
        target.write_text(json.dumps(PENDING), encoding="utf-8")
        try:
            os.symlink(target, path)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks are not available here")
        return target

    def test_record_grant_keeps_the_hub_time_and_clears_a_stale_pending_file(self):
        consent.mark_pending(self.home)
        consent.record_grant(self.home, T0 - 5)
        self.assertEqual(json.loads(self.record.read_text(encoding="utf-8")), {"format": "kitguide-consent", "schema_version": 1,
                         "grants": [{"consent_group": "addons.inventory", "catalog_version": 1, "section_version": 1, "granted_at_ms": T0 - 5}]})
        self.assertEqual((consent.has_consent(self.home), consent.pending_revoke(self.home)), (True, False))
        self.assertRaises(ValueError, consent.record_grant, self.home, True)

    def test_revoke_local_removes_any_record_and_never_follows_a_link(self):
        self.assertFalse(consent.revoke_local(self.home))
        for text in ("{bad", "null", json.dumps({"format": "kitguide-consent"})):
            self.record.write_text(text, encoding="utf-8")
            self.assertTrue(consent.revoke_local(self.home))
            self.assertFalse(os.path.lexists(self.record))
        self.record.mkdir()  # an empty folder in its place goes too (a non-empty one: the bridge test below)
        self.assertTrue(consent.revoke_local(self.home))
        target = self.link(self.record)
        self.assertTrue(consent.revoke_local(self.home))
        self.assertEqual((os.path.lexists(self.record), json.loads(target.read_text(encoding="utf-8"))), (False, PENDING))

    def test_pending_round_trip(self):
        self.assertFalse(consent.pending_revoke(self.home))
        consent.mark_pending(self.home), consent.mark_pending(self.home)
        self.assertEqual((json.loads(self.pending.read_text(encoding="utf-8")), consent.pending_revoke(self.home)), (PENDING, True))
        consent.clear_pending(self.home), consent.clear_pending(self.home)
        self.assertFalse(consent.pending_revoke(self.home))
        self.assertEqual([p.name for p in self.home.iterdir() if p.suffix == ".tmp"], [])

    def test_corrupt_or_linked_pending_fails_closed_and_is_never_overwritten(self):
        for text in ("{bad", "null", "[]", "{}", '{"schema": true, "consent_group": "addons.inventory", "action": "revoke"}',
                     json.dumps({**PENDING, "schema": 2}), json.dumps({**PENDING, "action": "grant"}), json.dumps({**PENDING, "x": 1}),
                     '{"schema": 1, "schema": 1, "consent_group": "addons.inventory", "action": "revoke"}', " " * 70_000):
            self.pending.write_text(text, encoding="utf-8")
            for call in self.FAIL_CLOSED:  # never read past, overwritten, removed, or a grant written over it
                with self.assertRaises(consent.ConsentStateUnreadable) as caught:
                    call(self.home)
                self.assertEqual(caught.exception.code, "consent_state_unreadable")
            self.assertEqual((self.pending.read_text(encoding="utf-8"), os.path.lexists(self.record)), (text, False))
        self.pending.unlink()
        self.pending.mkdir()  # a folder in its place is unreadable too, and left as it is
        for call in self.FAIL_CLOSED:
            self.assertRaises(consent.ConsentStateUnreadable, call, self.home)
        self.assertEqual((self.pending.is_dir(), os.path.lexists(self.record)), (True, False))
        self.pending.rmdir()
        target = self.link(self.pending)
        for call in self.FAIL_CLOSED:
            self.assertRaises(consent.ConsentStateUnreadable, call, self.home)
        self.assertEqual((self.pending.is_symlink(), os.path.lexists(self.record)), (True, False))
        self.assertEqual(json.loads(target.read_text(encoding="utf-8")), PENDING)

    FAIL_CLOSED = (consent.pending_revoke, consent.mark_pending, consent.clear_pending, lambda home: consent.record_grant(home, T0))


class BridgeConsentActions(unittest.TestCase):
    def setUp(self):
        self.home = temp_home(self)
        self.app = Desktop(self.home)
        self.store = self.app.pairing_key_store = FakeStore()
        self.hub = FakeHub()
        for patcher in (patch.object(gate, "HUB_ORIGINS", ALLOW), patch.object(gate, "urllib_transport", self.hub)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def ask(self, action, payload=None):
        return self.app.request("guild_consent_" + action, payload or {})

    def paired(self):
        self.store.seed = SEED
        pairing_state.save_guild_id(self.home, GUILD)

    def state(self):
        return consent.has_consent(self.home), consent.pending_revoke(self.home)

    def assertClean(self, *results):
        text = json.dumps(results)
        for secret in (GUILD, "SECRET", "LEAKED", signing.b64url(ed25519.public_key(SEED)), credential().device_id,
                       *(header(r, "Kitguide-Signature") for r in self.hub.calls)):
            self.assertNotIn(secret, text)

    def test_production_defaults_send_nothing_and_revoke_still_turns_local_consent_off(self):
        self.paired()
        grant(self.home)
        refuse = MagicMock(side_effect=AssertionError("no network in the default build"))
        with patch.object(gate, "HUB_ORIGINS", frozenset()), patch.object(gate, "urllib_transport", refuse), \
                patch.object(socket.socket, "connect", refuse):
            status = self.ask("status")
            results = [self.ask(action) for action in ("grant", "check", "preview")]
            self.assertEqual(self.state(), (True, False))
            revoked = self.ask("revoke")
            after = self.ask("status")
        self.assertEqual((status["state"], status["reason"], status["configured"], status["paired"], status["key"],
                          status["local_granted"], status["pending_revoke"]), ("off", "hub_not_configured", False, True, "present", True, False))
        self.assertEqual([(r["state"], r["reason"]) for r in results],
                         [("refused", "hub_not_configured")] * 2 + [("unavailable", "library_unavailable")])
        self.assertEqual((revoked["state"], revoked["reason"], revoked["hub"], self.state()), ("revoked_local", "hub_not_configured", "pending", (False, True)))
        self.assertEqual((after["local_granted"], after["pending_revoke"]), (False, True))
        self.assertEqual((self.store.writes, self.app.job, self.hub.calls), (0, None, []))
        self.assertTrue({"guild_consent_status", "guild_consent_preview"} <= READ_ACTIONS)
        self.assertFalse({"guild_consent_grant", "guild_consent_revoke", "guild_consent_check"} & READ_ACTIONS)
        self.assertClean(status, revoked, after, *results)

    def test_grant_asks_the_hub_first_and_writes_locally_only_on_200(self):
        self.paired()
        consent.mark_pending(self.home)
        self.hub.answers = [refusal(403, "member_pending"), refusal(500, "member_pending"), refusal(409, "consent_version_mismatch"),
                            OSError("lost"), reply(200, {"ok": True}), reply(201, json.loads(GRANTED.body)), GRANTED]
        expected = [("member_pending", "member_pending"), ("refused", "member_pending"), ("refused", "consent_version_mismatch"),
                    ("unknown", "network_error"), ("unknown", "unreadable_response"), ("unknown", "unreadable_response")]
        for state, reason in expected:
            result = self.ask("grant")
            self.assertEqual((result["state"], result["reason"], self.state()), (state, reason, (False, True)))
        result = self.ask("grant")
        self.assertEqual((result["state"], result["granted_at_ms"], self.state()), ("granted", T0 - 5, (True, False)))
        self.assertEqual(json.loads(consent.consent_path(self.home).read_text(encoding="utf-8"))["grants"][0]["granted_at_ms"], T0 - 5)
        self.assertEqual(set(self.hub.paths()), {"/v1/consent/grant"})
        self.assertTrue(all(signature_valid(r) for r in self.hub.calls))
        self.assertClean(result)

    def test_revoke_turns_local_off_first_and_only_done_answers_clear_pending(self):
        self.paired()
        grant(self.home)
        self.hub.on_call = lambda request: self.assertFalse(os.path.lexists(consent.consent_path(self.home)))
        self.hub.answers = [OSError("lost"), refusal(500, "internal_error"), refusal(403, "guild_frozen"),
                            refusal(500, "consent_not_granted"), reply(200, {"ok": False, "error": "consent_not_granted"}),
                            ALREADY, refusal(404, "consent_not_granted"), REVOKED]
        for reason in ("network_error", "internal_error", "guild_frozen", "consent_not_granted", "consent_not_granted"):
            result = self.ask("revoke")
            self.assertEqual((result["state"], result["reason"], result["hub"], self.state()), ("revoked_local", reason, "pending", (False, True)))
        for _ in range(3):
            result = self.ask("revoke")
            self.assertEqual((result["state"], result["hub"], self.state()), ("revoked", "done", (False, False)))
            grant(self.home)
        self.assertEqual(set(self.hub.paths()), {"/v1/consent/revoke"})
        self.assertClean(result)

    def test_a_record_that_will_not_go_still_reaches_the_hub_and_the_pending_file(self):
        self.paired()
        (consent.consent_path(self.home) / "keep").mkdir(parents=True)  # unreadable, so already no consent
        self.hub.answers = [OSError("lost"), REVOKED]
        lost, done = self.ask("revoke"), self.ask("revoke")
        self.assertEqual([(r["state"], r["hub"], r["local_error"]) for r in (lost, done)] + [self.state()],
                         [("revoked_local", "pending", "consent_state_unreadable"), ("revoked", "done", "consent_state_unreadable"), (False, False)])
        with patch.object(consent, "revoke_local", MagicMock(side_effect=consent.ConsentStateUnreadable("x"))), \
                patch.object(consent, "has_consent", return_value=True):  # still reads as consent: an error, the hub still told
            still_on = self.ask("revoke")
        self.assertEqual((still_on["state"], still_on["reason"], still_on["hub"], len(self.hub.calls)), ("error", "consent_state_unreadable", "done", 3))

    def race(self, action, rival, step):
        """A rival thread starts while the hub answers; `step` (the local write after the hub) waits for it to finish.
        Only a gap in the folder lock between the hub call and that step lets the rival run first."""
        done, real, threads = threading.Event(), getattr(consent, step), []
        def start(request):
            threads.append(threading.Thread(target=lambda: (rival(self.home), done.set())))
            threads[0].start()
        self.hub.on_call = start
        with patch.object(consent, step, lambda *args: (done.wait(0.5), real(*args))[1]):
            result = self.ask(action)
        threads[0].join(20)
        return result, done.is_set()

    def test_grant_and_revoke_hold_the_lock_from_the_hub_answer_to_the_local_write(self):
        self.paired()
        self.hub.answers = [GRANTED]
        result, _ = self.race("grant", consent.revoke_local, "record_grant")
        self.assertEqual((result["state"], self.state()), ("granted", (False, False)))  # the revoke ran after: local off
        self.hub.answers = [OSError("lost")]
        result, _ = self.race("revoke", lambda home: consent.record_grant(home, T0), "mark_pending")
        self.assertEqual((result["state"], self.state()), ("revoked_local", (True, False)))  # the grant ran after: no stale pending

    def test_a_corrupt_pending_file_blocks_grant_before_sending_and_is_never_cleared(self):
        self.paired()
        pending = self.home / "guild-consent-pending.json"
        pending.write_text("{bad", encoding="utf-8")
        result = self.ask("grant")
        self.assertEqual((result["state"], result["reason"], self.hub.calls), ("error", "consent_state_unreadable", []))
        self.hub.answers = [ALREADY]
        revoked = self.ask("revoke")
        self.assertEqual((revoked["state"], revoked["hub"], revoked["pending_error"]), ("revoked", "done", "consent_state_unreadable"))
        self.assertEqual((pending.read_text(encoding="utf-8"), consent.has_consent(self.home)), ("{bad", False))

    def test_missing_or_corrupt_credentials_send_nothing(self):
        for setup, code in ((lambda: None, "not_paired"), (lambda: pairing_state.save_guild_id(self.home, GUILD), "not_paired"),
                            (lambda: setattr(self.store, "seed", b"short"), "key_corrupt")):
            setup()
            grant(self.home)
            self.assertEqual([self.ask(a)["state"] for a in ("grant", "check")], [code, code])
            revoked = self.ask("revoke")
            self.assertEqual((revoked["state"], revoked["reason"], self.state()), ("revoked_local", code, (False, True)))
        status = self.ask("status")
        self.assertEqual((status["paired"], status["key"]), (False, "corrupt"))
        self.assertEqual((self.hub.calls, self.store.writes), ([], 0))

    def test_check_returns_only_the_typed_consents(self):
        self.paired()
        self.hub.answers = [me([ITEM]), me("bad"), refusal(403, "member_pending"), refusal(401, "member_pending")]
        result = self.ask("check")
        self.assertEqual(result, {"state": "ready", "reason": None, "consents": [ITEM]})
        self.assertEqual([tuple(self.ask("check").values())[:2] for _ in range(3)],
                         [("unknown", "unreadable_response"), ("member_pending", "member_pending"), ("refused", "member_pending")])
        self.assertEqual((self.hub.calls[0].method, self.hub.paths()[0]), ("GET", "/v1/me"))

    def test_preview_is_the_producer_document_and_sends_and_writes_nothing(self):
        game = Game(self.home.parent / "Games" / "_forever_", "1.60.1.70938")
        for folder, toc in (("SampleRaidTimers", "## Interface: 16001\n## Version: 10.2.15\n"), ("!SampleBang", "## Version: 2\n")):
            (game.addons / folder).mkdir(parents=True)
            (game.addons / folder / f"{folder}.toc").write_text(toc, encoding="utf-8")
        self.app.library = library = Library(self.home, game)
        entries, omitted = producer.inventory_entries(library)
        before = sorted(p.name for p in self.home.iterdir())
        with patch("time.time", return_value=T0 / 1000):
            preview = self.ask("preview")
        label = next(s["label"] for s in json.loads(reader.CATALOG_PATH.read_bytes())["sections"] if s["kind"] == "addons.inventory")
        document = producer.build_document(entries, observed_ms=T0, generated_ms=T0)
        self.assertEqual(preview, {"state": "ready", "reason": None, "document_json": json.dumps(json.loads(document), indent=2),
                                   "label": label, "audience": "guild", "stamps_on_send": True, "omitted": omitted, "grant_enabled": True,
                                   "consent_group": "addons.inventory", "catalog_version": 1, "section_version": 1})
        self.assertEqual((omitted, len(entries)), (1, 1))
        self.assertEqual((sorted(p.name for p in self.home.iterdir()), self.hub.calls), (before, []))
        with patch.object(producer, "inventory_entries", MagicMock(side_effect=OSError("LEAKED"))):
            broken = self.ask("preview")
        self.app.installation_state = "unavailable"  # status, preview and revoke never wait for the game
        for result in (broken, self.ask("preview")):
            self.assertEqual((result["state"], result["reason"], result["grant_enabled"], "document_json" in result),
                             ("unavailable", "library_unavailable", False, False))
        self.assertEqual((self.ask("status")["state"], self.ask("revoke")["state"]), ("ready", "revoked_local"))
        self.assertClean(broken)

    def test_failures_are_typed_and_hub_actions_wait_for_a_running_action(self):
        self.paired()
        with patch.object(gate, "Gate", MagicMock(side_effect=RuntimeError("LEAKED"))):
            results = {action: self.ask(action) for action in ("status", "grant", "check", "revoke")}
        self.assertEqual({a: (r["state"], r["reason"]) for a, r in results.items()},
                         {"status": ("error", "consent_failed"), "grant": ("error", "consent_failed"),
                          "check": ("error", "consent_failed"), "revoke": ("revoked_local", "consent_failed")})
        (self.home / "guild-consent-pending.json").write_text("{bad", encoding="utf-8")
        self.hub.answers = [OSError("lost")]
        revoked = self.ask("revoke")
        self.assertEqual((revoked["state"], revoked["pending_error"], self.ask("status")["pending_revoke"]),
                         ("revoked_local", "consent_state_unreadable", "unreadable"))
        self.app._worker = MagicMock(**{"is_alive.return_value": True})
        for action in ("grant", "revoke", "check"):
            self.assertRaises(Exception, self.ask, action)
        self.assertEqual((self.ask("status")["state"], self.ask("preview")["state"], self.app.job), ("ready", "unavailable", None))
        self.assertClean(*results.values(), revoked)


if __name__ == "__main__":
    unittest.main()
