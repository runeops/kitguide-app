"""Ring 0 slice 11a (dark) Leave & forget me engine: Gate.forget_me, forget state files, bridge actions. FakeHub only."""
import json
import os
import socket
import threading
import unittest
from unittest.mock import MagicMock, patch

from kg_producer_support import (ALLOW, GUILD, OTHER_GUILD, ORIGIN, SEED, T0, FakeHub, credential, grant, header,
                                 heartbeat_ok, make_gate, refusal, reply, signature_valid, temp_home)
from test_guildhub_pairing import CODE, ME_ACTIVE, PAIRED, FakeStore, refused

from desktop_bridge import READ_ACTIONS, Desktop
from guildhub import consent, ed25519, forget, gate, pairing_state, sharing_state, signing

RID = "0123456789abcdef" * 2
RECEIPT = {"ok": True, "kind": "self_forget", "receipt_id": RID, "at": T0 + 9}
FORGOTTEN = reply(200, {**RECEIPT, "member_id": "m-SECRET"})
GUILD_FILES = ("guild-sharing-consent.json", "guild-consent-pending.json", "guild-sharing-state.json", "guild-pairing.json",
               "guild-forget-pending.json", "guild-forget-receipt.json")
OLD_RECEIPT = {"schema": 1, "kind": "self_forget", "receipt_id": "f" * 32, "at": 1}
NO_GAME = MagicMock(side_effect=AssertionError("forget never needs the game"))


class GateForget(unittest.TestCase):
    def setUp(self):
        self.home = temp_home(self)

    def test_exact_signed_post_with_an_empty_object_sharing_last_sent_ms(self):
        grant(self.home)
        g = make_gate(self.home, hub := FakeHub(heartbeat_ok(), FORGOTTEN))
        g.heartbeat()
        answer = g.forget_me(GUILD, credential())
        request = hub.calls[1]
        self.assertEqual((request.method, request.url, request.body, header(request, "Content-Type")),
                         ("POST", ORIGIN + "/v1/me/forget", b"{}", "application/json"))
        self.assertTrue(signature_valid(request))
        self.assertEqual([int(header(r, "Kitguide-Timestamp")) for r in hub.calls], [T0, T0 + 1])
        self.assertEqual((answer.status, answer.ok, answer.receipt_id, answer.receipt_at), (200, True, RID, T0 + 9))
        self.assertNotIn("SECRET", repr(answer))

    def test_opener_checks_origin_and_credential_not_consent_or_latch(self):
        hub = FakeHub()
        refused(self, lambda: make_gate(self.home, hub, allowlist=frozenset()).forget_me(GUILD, credential()), "hub_not_configured")
        for origin, code in (("http://hub.example.invalid", "not_https"), (ORIGIN + "/x", "not_https"), (ORIGIN + "?", "query_in_url")):
            refused(self, lambda: make_gate(self.home, hub, allowlist={origin}).forget_me(GUILD, credential()), code)
        refused(self, lambda: make_gate(self.home, hub).forget_me(GUILD, None), "not_paired")
        refused(self, lambda: make_gate(self.home, hub).forget_me(GUILD, credential(guild=OTHER_GUILD)), "not_paired")
        self.assertEqual((hub.calls, list(self.home.iterdir())), ([], []))
        sharing_state.StateStore(self.home).update(lambda state: state.update(signed_out_device=credential().device_id))
        hub.answers = [FORGOTTEN]  # no local consent, latched signed out, no credential provider: still sent
        self.assertTrue(make_gate(self.home, hub, cred=None).forget_me(GUILD, credential()).ok)
        self.assertEqual(len(hub.calls), 1)

    def test_receipt_is_strict_and_refusals_keep_status_and_code(self):
        def ask(answer):
            return make_gate(self.home, FakeHub(answer)).forget_me(GUILD, credential())
        bad = [{**RECEIPT, "ok": False}, {**RECEIPT, "ok": 1}, {**RECEIPT, "kind": "forget"}, {**RECEIPT, "receipt_id": RID.upper()},
               {**RECEIPT, "receipt_id": RID[:-1]}, {**RECEIPT, "receipt_id": "g" * 32}, {**RECEIPT, "receipt_id": int("1" * 32)},
               {**RECEIPT, "receipt_id": RID + "\n"}, {**RECEIPT, "at": True}, {**RECEIPT, "at": 1.0}, {**RECEIPT, "at": "1"},
               {**RECEIPT, "ok": False, "error": "bad_request"}, [RECEIPT], None]
        bad += [{k: v for k, v in RECEIPT.items() if k != drop} for drop in RECEIPT]
        for body in bad:
            with self.subTest(body=body):
                answer = ask(reply(200, body))
                self.assertEqual((answer.ok, answer.error, answer.receipt_id, answer.receipt_at), (False, "unreadable_response", None, None))
        self.assertEqual(ask(reply(200, raw=b"not json")).error, "unreadable_response")
        self.assertEqual(ask(reply(201, RECEIPT)).error, "unreadable_response")
        for status, code in ((400, "bad_request"), (401, "auth_invalid"), (413, "body_too_large"), (500, "internal_error"), (503, "hub_not_configured")):
            answer = ask(refusal(status, code))
            self.assertEqual((answer.status, answer.ok, answer.error), (status, False, code))
        self.assertEqual(ask(OSError("LEAKED")), gate.LOST)


class Bridge(unittest.TestCase):
    def setUp(self):
        self.home = temp_home(self)
        self.app = Desktop(self.home)
        self.store = self.app.pairing_key_store = FakeStore()
        self.hub = FakeHub()
        for patcher in (patch.object(gate, "HUB_ORIGINS", ALLOW), patch.object(gate, "urllib_transport", self.hub)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def ask(self, action, confirm=True):
        return self.app.request("guild_forget" + action, {"confirm": True} if confirm else {})

    def paired(self, receipt=True):
        self.store.seed = SEED
        pairing_state.save_guild_id(self.home, GUILD)
        grant(self.home)
        consent.mark_pending(self.home)
        sharing_state.StateStore(self.home).update(lambda state: state.update(last_sent_ms=T0 - 1))
        if receipt:
            (self.home / "guild-forget-receipt.json").write_text(json.dumps(OLD_RECEIPT), encoding="utf-8")

    def left(self):
        return sorted(p.name for p in self.home.iterdir())

    def assertClean(self, *results):
        text = json.dumps(results)
        for secret in (GUILD, "SECRET", "LEAKED", str(self.home), signing.b64url(ed25519.public_key(SEED)), credential().device_id,
                       *(header(r, "Kitguide-Signature") for r in self.hub.calls)):
            self.assertNotIn(secret, text)

    def test_order_local_off_and_marker_before_the_hub_with_key_and_pairing_present(self):
        self.paired()
        seen = []
        self.hub.on_call = lambda request: seen.append((consent.has_consent(self.home), forget.pending(self.home), forget.read_receipt(self.home),
                                                        self.store.seed == SEED, pairing_state.load_guild_id(self.home) == GUILD))
        self.hub.answers = [FORGOTTEN]
        done = self.ask("")
        self.assertEqual(seen, [(False, True, None, True, True)])
        self.assertEqual(done, {"state": "forgotten", "reason": None, "receipt_id": RID, "at": T0 + 9})
        self.assertEqual((self.left(), self.store.seed), (["guild-forget-receipt.json", "guild-sharing.lock"], None))
        self.assertEqual(json.loads((self.home / "guild-forget-receipt.json").read_text(encoding="utf-8")),
                         {"schema": 1, "kind": "self_forget", "receipt_id": RID, "at": T0 + 9})
        self.assertTrue(signature_valid(self.hub.calls[0]))
        self.assertClean(done)

    def test_outcomes_pair_status_and_code_and_keep_or_wipe(self):
        keep = ["guild-consent-pending.json", "guild-forget-pending.json", "guild-pairing.json", "guild-sharing-state.json", "guild-sharing.lock"]
        cases = [(refusal(401, "auth_invalid"), ("forgotten_unrecognized", "auth_invalid", 401, None), ["guild-sharing.lock"]),
                 (OSError("LEAKED"), ("pending", "network_error", 0, "retry"), keep),
                 (reply(200, {**RECEIPT, "at": 1.5}), ("pending", "unreadable_response", 200, "retry"), keep),
                 (refusal(500, "internal_error"), ("pending", "internal_error", 500, "retry"), keep),
                 (refusal(503, "hub_not_configured"), ("pending", "hub_not_configured", 503, "retry"), keep)]
        cases += [(refusal(401, code), ("pending", code, 401, "retry"), keep) for code in ("auth_stale", "auth_replayed", "auth_missing")]
        cases += [(refusal(status, code), ("refused", code, status, None), keep)
                  for status, code in ((400, "bad_request"), (413, "body_too_large"), (403, "auth_invalid"), (401, "member_not_found"))]
        for answer, expected, files in cases:
            with self.subTest(expected=expected):
                for name in self.left():
                    os.unlink(self.home / name)
                self.paired()
                self.hub.answers = [answer]
                done = self.ask("")
                self.assertEqual((done["state"], done["reason"], done["http_status"], done.get("next")), expected)
                self.assertEqual(self.left(), files)
                self.assertEqual(self.store.seed, None if files == ["guild-sharing.lock"] else SEED)
                self.assertFalse(consent.has_consent(self.home))
                self.assertClean(done)

    def test_typed_states_without_deleting_the_key(self):
        self.assertEqual(self.ask("")["state"], "not_paired")
        pairing_state.save_guild_id(self.home, GUILD)
        grant(self.home)
        self.assertEqual(self.ask("")["state"], "not_paired")
        self.store.seed = b"short"
        self.assertEqual(self.ask(""), {"state": "key_corrupt", "reason": "key_corrupt"})
        self.assertEqual((self.store.deletes, consent.has_consent(self.home), forget.pending(self.home)), (0, True, False))
        self.store.seed = SEED
        with patch.object(gate, "HUB_ORIGINS", frozenset()):
            off = self.ask("")
        self.assertEqual(off, {"state": "hub_not_configured", "reason": "hub_not_configured", "next": "clear_local"})
        self.assertEqual((self.store.seed, pairing_state.load_guild_id(self.home), consent.has_consent(self.home), forget.pending(self.home)),
                         (SEED, GUILD, False, True))
        (self.home / "guild-forget-pending.json").write_text("null", encoding="utf-8")
        self.assertEqual(self.ask(""), {"state": "error", "reason": "forget_state_unreadable"})
        self.assertEqual((self.hub.calls, self.store.deletes), ([], 0))

    def test_unpaired_pc_with_a_leftover_key_keeps_it_until_clear_local(self):
        self.store.seed = SEED  # a stored device key, but no guild-pairing.json
        self.assertFalse((self.home / pairing_state.FILE).exists())
        done = self.ask("")
        self.assertEqual(done, {"state": "not_paired", "reason": "not_paired"})
        self.assertEqual((self.hub.calls, self.store.seed, self.store.deletes), ([], SEED, 0))
        cleared = self.ask("_clear_local")
        self.assertEqual(cleared, {"state": "cleared_local", "reason": None})
        self.assertEqual((self.hub.calls, self.store.seed, self.store.deletes), ([], None, 1))
        self.assertClean(done, cleared)

    def test_wipe_is_link_safe_keeps_other_files_and_deletes_the_key_last(self):
        self.paired()
        outside = temp_home(self) / "target.json"
        outside.write_text("{}", encoding="utf-8")
        os.unlink(self.home / "guild-sharing-state.json")
        try:
            os.symlink(outside, self.home / "guild-sharing-state.json")
        except OSError:
            self.skipTest("symlinks unavailable")
        (self.home / "guild-consent-pending.json").write_text("{corrupt", encoding="utf-8")
        for name in ("desktop.json", "coach-shared-log.jsonl"):
            (self.home / name).write_text("keep", encoding="utf-8")
        order, delete = [], self.store.delete
        self.store.delete = lambda: (order.append(sorted(set(GUILD_FILES) & set(self.left()))), delete())[1]
        self.assertEqual(self.ask("_clear_local"), {"state": "cleared_local", "reason": None})
        self.assertEqual(order, [[]])  # every guild file was gone before the key was deleted
        self.assertEqual((self.left(), self.store.seed, outside.read_text(encoding="utf-8")),
                         (["coach-shared-log.jsonl", "desktop.json", "guild-sharing.lock"], None, "{}"))
        self.assertEqual(self.hub.calls, [])

    def test_partial_failure_after_the_hub_answered_names_items_and_leaves_clear_local(self):
        self.paired()
        pairing = self.home / "guild-pairing.json"
        self.hub.on_call = lambda request: (os.unlink(pairing), pairing.mkdir(), (pairing / "x").write_text("1", encoding="utf-8"))
        self.store.delete = MagicMock(side_effect=OSError(5, "LEAKED " + str(self.home)))
        self.hub.answers = [FORGOTTEN]
        done = self.ask("")
        self.assertEqual(done, {"state": "wipe_incomplete", "reason": "partial_wipe", "hub": "forgotten",
                                "failed": ["guild-pairing.json", "device_key"], "receipt_id": RID, "at": T0 + 9})
        self.assertEqual((self.left(), forget.read_receipt(self.home), self.store.seed), (["guild-pairing.json", "guild-sharing.lock"], None, SEED))
        status = self.ask("_status")  # no hub-retry marker: the leftover key is surfaced for Clear this PC only
        self.assertEqual((status["paired"], status["key"], status["pending_forget"]), (False, "present", False))
        self.store.delete = MagicMock(return_value=True)
        os.unlink(self.home / "guild-pairing.json" / "x")
        self.assertEqual(self.ask("_clear_local"), {"state": "cleared_local", "reason": None})
        self.assertEqual(self.left(), ["guild-sharing.lock"])
        self.store.delete = MagicMock(side_effect=OSError("LEAKED"))
        self.assertEqual(self.ask("_clear_local"), {"state": "wipe_incomplete", "reason": "partial_wipe", "failed": ["device_key"]})
        self.assertEqual(self.left(), ["guild-sharing.lock"])  # no marker invented by Clear this PC only
        forget.mark_pending(self.home)  # an unconfirmed hub forget: Clear this PC only keeps its marker on a partial wipe
        self.assertEqual(self.ask("_clear_local")["failed"], ["device_key"])
        self.assertTrue(forget.pending(self.home))
        self.assertEqual(len(self.hub.calls), 1)
        self.assertClean(done, status)

    def test_401_auth_invalid_key_failure_and_unsaved_receipt_never_recreate_the_marker(self):
        self.paired()
        delete = self.store.delete
        self.store.delete = MagicMock(side_effect=OSError("LEAKED"))
        self.hub.answers = [refusal(401, "auth_invalid")]
        self.assertEqual(self.ask(""), {"state": "wipe_incomplete", "reason": "partial_wipe", "hub": "unrecognized", "failed": ["device_key"]})
        self.assertEqual((self.left(), self.store.seed), (["guild-sharing.lock"], SEED))
        self.store.delete = delete
        self.paired()
        self.hub.answers = [FORGOTTEN]
        with patch.object(forget, "save_receipt", MagicMock(side_effect=OSError("LEAKED"))):
            done = self.ask("")
        self.assertEqual(done, {"state": "wipe_incomplete", "reason": "partial_wipe", "hub": "forgotten",
                                "failed": ["guild-forget-receipt.json"], "receipt_id": RID, "at": T0 + 9})
        self.assertEqual((self.left(), self.store.seed), (["guild-sharing.lock"], None))
        self.assertClean(done)

    def test_a_new_forget_clears_an_older_receipt_before_any_early_answer(self):
        self.paired(receipt=False)
        self.hub.answers = [FORGOTTEN]
        self.assertEqual(self.ask("")["state"], "forgotten")
        self.assertEqual(self.ask(""), {"state": "not_paired", "reason": "not_paired"})  # the repeat attempt
        self.assertEqual((self.ask("_status")["receipt"], self.left()), (None, ["guild-sharing.lock"]))
        pairing_state.save_guild_id(self.home, GUILD)
        for seed, marker, expected in ((b"short", None, {"state": "key_corrupt", "reason": "key_corrupt"}),
                                       (SEED, "null", {"state": "error", "reason": "forget_state_unreadable"})):
            self.store.seed = seed
            if marker:
                (self.home / "guild-forget-pending.json").write_text(marker, encoding="utf-8")
            forget.save_receipt(self.home, RID, T0)
            self.assertEqual((self.ask(""), forget.read_receipt(self.home)), (expected, None))
        os.unlink(self.home / "guild-forget-pending.json")
        self.paired(receipt=False)
        (self.home / "guild-forget-receipt.json").mkdir()  # a receipt that cannot be removed: said, and nothing else changes
        (self.home / "guild-forget-receipt.json" / "x").write_text("1", encoding="utf-8")
        done = self.ask("")
        self.assertEqual(done, {"state": "error", "reason": "forget_state_unreadable", "failed": ["guild-forget-receipt.json"]})
        self.assertEqual((consent.has_consent(self.home), forget.marked(self.home), self.store.seed, len(self.hub.calls)), (True, False, SEED, 1))
        self.assertClean(done)

    def test_sharing_not_off_aborts_before_the_hub(self):
        self.paired()
        os.unlink(self.home / "guild-sharing-consent.json")
        (self.home / "guild-sharing-consent.json").mkdir()
        (self.home / "guild-sharing-consent.json" / "x").write_text("1", encoding="utf-8")
        self.hub.answers = [FORGOTTEN]
        self.assertEqual(self.ask(""), {"state": "error", "reason": "consent_state_unreadable"})
        self.assertEqual((self.hub.calls, self.store.seed, pairing_state.load_guild_id(self.home), forget.marked(self.home)),
                         ([], SEED, GUILD, False))

    def test_confirm_required_and_production_defaults_send_nothing(self):
        self.paired()
        before = self.left()
        for action in ("", "_clear_local"):
            for payload in ({}, {"confirm": "true"}, {"confirm": 1}, None):
                self.assertEqual(self.app.request("guild_forget" + action, payload), {"state": "refused", "reason": "confirm_required"})
        self.assertEqual((self.left(), self.store.seed), (before, SEED))
        refuse = MagicMock(side_effect=AssertionError("no network in the default build"))
        with patch.object(gate, "HUB_ORIGINS", frozenset()), patch.object(gate, "urllib_transport", refuse), \
                patch.object(socket.socket, "connect", refuse):
            self.assertEqual(self.ask("")["state"], "hub_not_configured")
            self.assertEqual(self.ask("_clear_local")["state"], "cleared_local")
        self.assertEqual((self.hub.calls, self.app.job), ([], None))

    def test_status_is_local_and_survives_remount(self):
        self.paired()
        with patch.object(gate, "HUB_ORIGINS", frozenset()):
            self.assertEqual(self.ask("")["state"], "hub_not_configured")
        remounted = Desktop(self.home)
        remounted.pairing_key_store = self.store
        status = remounted.request("guild_forget_status", {})
        self.assertEqual(status, {"state": "ready", "reason": None, "configured": True, "paired": True, "key": "present",
                                  "pending_forget": True, "receipt": None})
        (self.home / "guild-forget-pending.json").write_text('{"schema": true, "action": "forget"}', encoding="utf-8")
        forget.save_receipt(self.home, RID, T0)
        os.unlink(self.home / "guild-pairing.json")  # a receipt is shown only while not paired
        before = self.left()
        status = remounted.request("guild_forget_status", {})
        self.assertEqual((status["pending_forget"], status["receipt"]), ("unreadable", {"kind": "self_forget", "receipt_id": RID, "at": T0}))
        self.assertEqual((self.left(), self.hub.calls, self.store.writes, self.store.deletes), (before, [], 0, 0))
        self.assertIn("guild_forget_status", READ_ACTIONS)
        self.assertFalse({"guild_forget", "guild_forget_clear_local"} & READ_ACTIONS)
        self.assertClean(status)

    def snap(self):
        return ({p.name: p.read_bytes() if p.is_file() else None for p in self.home.iterdir()}, self.store.seed,
                self.store.writes, self.store.deletes, len(self.hub.calls), self.app.job)

    def remount(self):
        self.app = Desktop(self.home)
        self.app.pairing_key_store = self.store

    def park(self):  # a real engine thread parked on an Event; released and joined even if the test fails
        release = threading.Event()
        (worker := threading.Thread(target=release.wait, daemon=True)).start()
        self.app._worker = worker
        self.addCleanup(stop := lambda: (release.set(), worker.join(5)))
        return stop

    def test_confirm_first_in_every_engine_state(self):
        self.paired()
        idle = self.ask("_status")
        for name, job, live in (("idle", None, False), ("saved_waiting", "waiting", False), ("live_waiting", "waiting", True),
                                ("live_running", "running", True), ("unavailable", None, False)):
            with self.subTest(state=name), patch.object(Desktop, "require_connected", NO_GAME):
                self.remount()
                self.app.job = {"id": "w", "action": "update", "state": job} if job else None
                self.app.installation_state = "unavailable" if name == "unavailable" else "not_selected"
                stop, before = self.park() if live else (lambda: None), self.snap()
                for action in ("", "_clear_local"):
                    for payload in ({}, {"confirm": "true"}, {"confirm": 1}, None):
                        self.assertEqual(self.app.request("guild_forget" + action, payload), {"state": "refused", "reason": "confirm_required"})
                self.assertEqual((self.ask("_status"), self.snap()), (idle, before))
                stop()

    def test_a_live_engine_thread_refuses_confirmed_writes_whatever_its_job(self):
        self.paired()
        before, stop = self.snap(), self.park()
        for job in (None, {"id": "r", "action": "update", "state": "running"}, {"id": "w", "action": "update", "state": "waiting"}):
            self.app.job = job
            for action in ("", "_clear_local"):
                with self.subTest(job=job, action=action), self.assertRaisesRegex(Exception, "An action is still running. Wait for its result."):
                    self.ask(action)
            self.assertEqual(self.ask("_status")["pending_forget"], False)  # the status never waits
        self.assertEqual((self.snap()[:5], forget.marked(self.home), self.store.deletes, self.hub.calls), (before[:5], False, 0, []))
        stop()
        self.hub.answers = [FORGOTTEN]  # the thread has ended: the same confirmed requests run
        self.assertEqual((self.app._worker.is_alive(), self.ask("")["state"], self.ask("_clear_local")["state"]),
                         (False, "forgotten", "cleared_local"))

    def test_a_saved_waiting_batch_without_a_thread_never_blocks_the_forget_writes(self):
        self.paired()
        self.app.job_path.write_text(json.dumps(job := {"id": "w", "action": "update", "state": "waiting", "items": []}), encoding="utf-8")
        saved, _ = self.app.job_path.read_bytes(), self.remount()
        self.assertEqual((bool(self.app._waiting_job()), self.app._worker), (True, None))
        self.hub.answers = [FORGOTTEN]
        with patch.object(Desktop, "require_connected", NO_GAME):
            self.assertEqual(self.ask(""), {"state": "forgotten", "reason": None, "receipt_id": RID, "at": T0 + 9})
            self.assertEqual((self.ask("_clear_local")["state"], self.ask("")["state"], self.ask("_status")["paired"]),
                             ("cleared_local", "not_paired", False))
            with self.assertRaisesRegex(Exception, "Prepared updates are waiting for WoW to close"):
                self.app.request("guild_consent_revoke", {})  # the consent writes still wait for the batch, as at the base
        self.assertEqual((self.app.job_path.read_bytes(), self.app.job, len(self.hub.calls)), (saved, job, 1))

    def test_receipt_file_is_strict_and_successful_pairing_clears_it(self):
        path, self.store.seed = self.home / "guild-forget-receipt.json", SEED
        for bad in ({**OLD_RECEIPT, "schema": True}, {**OLD_RECEIPT, "x": 1}, {**OLD_RECEIPT, "at": 1.0}, {**OLD_RECEIPT, "receipt_id": "F" * 32}, None):
            path.write_text(json.dumps(bad), encoding="utf-8")
            self.assertIsNone(forget.read_receipt(self.home))
        for answer, payload, kept in ((refusal(400, "pairing_invalid"), {"guild_id": GUILD, "pairing_code": CODE}, True),
                                      (PAIRED, {"guild_id": GUILD, "pairing_code": CODE}, False), (ME_ACTIVE, {"guild_id": GUILD}, False)):
            forget.save_receipt(self.home, RID, T0)
            self.hub.answers = [answer]
            action = "guild_pairing_pair" if "pairing_code" in payload else "guild_pairing_check"
            result = self.app.request(action, payload)
            self.assertEqual((result["state"], forget.read_receipt(self.home) is not None), ("refused" if kept else "paired", kept))
            self.assertNotIn("forget_receipt", result)
        forget.save_receipt(self.home, RID, T0)  # a receipt the new pairing cannot remove: said, never shown while paired
        self.hub.answers = [ME_ACTIVE]
        with patch.object(forget, "clear_receipt", MagicMock(side_effect=forget.ForgetStateUnreadable("LEAKED"))):
            result = self.app.request("guild_pairing_check", {"guild_id": GUILD})
        self.assertEqual((result["state"], result["forget_receipt"]), ("paired", "not_cleared"))
        status = self.ask("_status")
        self.assertEqual((status["paired"], status["receipt"], forget.read_receipt(self.home)["receipt_id"]), (True, None, RID))
        self.assertClean(result, status)
        with self.assertRaises(ValueError):
            forget.save_receipt(self.home, RID.upper(), T0)


if __name__ == "__main__":
    unittest.main()
