"""KG-producer-on-a (A1, A4, A5, A6, A7): the producer's tick over a synthetic library and a recording fake hub.

The library is a disposable temp folder laid out like a WoW Forever AddOns folder; nothing here touches a real
game folder or contacts a hub. Every tick goes through guildhub.gate.Gate with an injected allowlist, credential
and transport (kg_producer_support).
"""
from email.utils import formatdate
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from kg_producer_support import (
    ALLOW, ORIGIN, OTHER_GUILD, OTHER_SEED, T0, Clock, FakeHub, credential, grant, header, heartbeat_ok, make_gate, refusal,
    reply, secret_spellings, signature_valid, temp_home, upload_ok)

from guildhub import consent, gate, producer, reader, sharing_state
from portable_steward.library import Game, Library

MIN = 60_000
SLOT = 15 * MIN
HOUR = 60 * MIN
DAY = 24 * HOUR
TOCS = {
    "SampleRaidTimers": "## Interface: 16001\n## Title: Sample Raid Timers\n## Version: 10.2.15\n",
    "Sample_Bag_Tools": "## Interface: 16001\n## Title: Sample Bag Tools\n",
    "SampleUnitFrames": "## Interface: 110005\n## Version: r1203\n",
    "SampleNoInterface": "## Title: No interface line\n## Version: 1.0\n",
    "SampleOddValues": "## Interface: soon\n## Version: 1.0 beta\n",
    "SampleLongNumber": "## Interface: 16001\n## Version: 12345678901\n",
    "!SampleBang": "## Interface: 16001\n## Version: 2.0\n",
}


class Fixture(unittest.TestCase):
    def setUp(self):
        self.home = temp_home(self)
        self.game = Game(self.home.parent / "Games" / "_forever_", "1.60.1.70938")
        self.game.addons.mkdir(parents=True)
        for folder, toc in TOCS.items():
            self.addon(folder, toc)
        (self.game.addons / "SampleNoToc").mkdir()
        self.library = Library(self.home, self.game)
        self.clock = Clock()
        grant(self.home)

    def addon(self, folder, toc):
        (self.game.addons / folder).mkdir()
        (self.game.addons / folder / f"{folder}.toc").write_text(toc, encoding="utf-8")

    def gate(self, hub, **options):
        options.setdefault("clock", self.clock)
        return make_gate(self.home, hub, **options)

    def tick(self, hub, **options):
        return producer.tick(self.home, self.library, gate=self.gate(hub, **options))

    def state(self):
        return json.loads(sharing_state.state_path(self.home).read_text(encoding="utf-8"))


class InventoryDocument(Fixture):
    """A5: the document is built from what the library already knows and passes the vendored reader."""

    def test_entries_map_known_values_and_keep_unknowns_null_with_a_catalog_reason(self):
        entries, omitted = producer.inventory_entries(self.library)
        by_family = {entry["family"]: entry for entry in entries}
        self.assertEqual(by_family["sampleraidtimers"], {"family": "sampleraidtimers", "version": "10.2.15",
                                                         "managed": False, "forever_compatible": True})
        self.assertEqual(by_family["sample_bag_tools"], {"family": "sample_bag_tools", "version": None,
                                                         "version_unknown_reason": "no_version_line", "managed": False,
                                                         "forever_compatible": True})
        self.assertEqual(by_family["sampleunitframes"]["forever_compatible"], False)
        self.assertEqual(by_family["sampleunitframes"]["version"], "r1203")
        self.assertEqual(by_family["samplenointerface"], {"family": "samplenointerface", "version": "1.0", "managed": False,
                                                          "forever_compatible": None, "unknown_reason": "no_interface_line"})
        self.assertEqual(by_family["sampleoddvalues"], {"family": "sampleoddvalues", "version": None,
                                                        "version_unknown_reason": "not_a_version_token", "managed": False,
                                                        "forever_compatible": None, "unknown_reason": "interface_not_recognized"})
        self.assertEqual(by_family["samplelongnumber"]["version_unknown_reason"], "not_a_version_token")
        self.assertEqual(by_family["samplenotoc"], {"family": "samplenotoc", "version": None, "version_unknown_reason": "unreadable",
                                                    "managed": False, "forever_compatible": None, "unknown_reason": "unreadable"})
        self.assertNotIn("!samplebang", by_family)
        self.assertEqual(omitted, 1)  # "!SampleBang" has no catalog family key; it is left out, never renamed
        self.assertEqual([e["family"] for e in entries], sorted(by_family))

    def test_the_document_passes_validate_share_with_the_catalog_envelope(self):
        entries, _ = producer.inventory_entries(self.library)
        data = producer.build_document(entries, observed_ms=T0, generated_ms=T0 + 1_500)
        result = reader.validate_share(data)
        self.assertTrue(result["ok"], result)
        doc = result["doc"]
        self.assertEqual((doc["format"], doc["schema_version"], doc["generated_by"], doc["generated_at"]),
                         ("guildhub-share", 1, "addonwell", "2027-01-15T08:00:01.500Z"))
        section, = doc["sections"]
        self.assertEqual({k: section[k] for k in ("kind", "section_version", "consent_group", "observed_at", "source", "confidence")},
                         {"kind": "addons.inventory", "section_version": 1, "consent_group": "addons.inventory",
                          "observed_at": "2027-01-15T08:00:00.000Z", "source": "addon_files", "confidence": "verified"})
        self.assertEqual(section["entries"], entries)

    def test_the_digest_ignores_the_stamps_but_not_the_entries(self):
        entries, _ = producer.inventory_entries(self.library)
        self.assertEqual(producer.section_digest(entries), producer.section_digest([dict(e) for e in entries]))
        changed = [dict(entries[0], version="9.9.9")] + entries[1:]
        self.assertNotEqual(producer.section_digest(entries), producer.section_digest(changed))
        self.assertRegex(producer.section_digest(entries), r"\A[0-9a-f]{64}\Z")

    def test_a_managed_package_is_managed_and_read_from_its_own_folder(self):
        file = self.home.parent / "Example-1.0.zip"
        with ZipFile(file, "w") as archive:
            archive.writestr("Example/Example.toc", "## Interface: 16001\n## Title: Example\n## Version: 1.0\n")
            archive.writestr("Example/main.lua", "-- example")
        with patch.object(Game, "require_closed"), patch.object(Game, "find", return_value=self.game):
            self.library.change(self.library.inspect(file, name="Example", source="https://example.com/addon", version="1.0"))
        entries, _ = producer.inventory_entries(self.library)
        self.assertIn({"family": "example", "version": "1.0", "managed": True, "forever_compatible": True}, entries)


class GateOffTicksSendNothing(Fixture):
    """A1: every gate-off case ends the tick with a typed status and zero transport calls."""

    def assertOff(self, state, reason, **options):
        hub = FakeHub()
        status = self.tick(hub, **options)
        self.assertEqual((status["state"], status["reason"]), (state, reason))
        self.assertEqual(hub.calls, [])
        return status

    def test_the_default_gate_is_inert(self):
        hub = FakeHub()
        status = producer.tick(self.home, self.library, gate=gate.Gate(self.home, transport=hub, credentials=credential))
        self.assertEqual((status["state"], status["reason"]), ("off", "hub_not_configured"))
        self.assertEqual(producer.tick(self.home, self.library)["state"], "off")  # production defaults
        self.assertEqual(hub.calls, [])
        self.assertFalse(sharing_state.state_path(self.home).exists())

    def test_every_closed_gate(self):
        self.assertOff("off", "hub_not_configured", allowlist=frozenset())
        self.assertOff("off", "hub_not_configured", origin="https://other.example.invalid")
        self.assertOff("off", "not_https", allowlist=frozenset({"http://hub.example.invalid"}), origin="http://hub.example.invalid")
        self.assertOff("not_paired", "not_paired", cred=None)
        with patch.object(gate, "UPLOAD_PATH", "/v1/upload?"), patch.object(gate, "HEARTBEAT_PATH", "/v1/heartbeat?"):
            self.assertOff("off", "query_in_url")

    def test_signed_out_latch(self):
        sharing_state.StateStore(self.home).update(lambda s: s.update(signed_out_device=credential().device_id))
        self.assertOff("signed_out", "signed_out")

    def test_consent_cases(self):
        path = consent.consent_path(self.home)
        path.unlink()
        self.assertOff("no_consent", "no_consent")
        grant(self.home, catalog_version=2)
        self.assertOff("no_consent", "no_consent")
        grant(self.home, section_version=2)
        self.assertOff("no_consent", "no_consent")
        path.write_bytes(b"{malformed")
        self.assertOff("no_consent", "no_consent")
        grant(self.home)
        real = self.home.parent / "consent-elsewhere.json"
        real.write_bytes(path.read_bytes())
        path.unlink()
        try:
            os.symlink(real, path)
        except (OSError, NotImplementedError):
            self.skipTest("this platform cannot create a symlink here")
        self.assertOff("no_consent", "no_consent")

    def test_no_library(self):
        hub = FakeHub()
        status = producer.tick(self.home, None, gate=self.gate(hub))
        self.assertEqual((status["state"], status["reason"]), ("error", "library_unavailable"))
        self.assertEqual(hub.calls, [])

    def test_an_invalid_document_is_never_sent(self):
        self.addon("Item-1-a", "## Interface: 16001\n## Version: 1.0\n")  # family "item-1-a" trips the game_guid canary
        hub = FakeHub()
        status = self.tick(hub)
        self.assertEqual((status["state"], status["reason"], status["reasons"]), ("error", "invalid_document", ["canary"]))
        self.assertEqual(hub.calls, [])

    def test_reading_the_status_never_sends_or_writes(self):
        hub = FakeHub()
        status = producer.status(self.home, gate=self.gate(hub))
        self.assertEqual(status["state"], "ready")
        self.assertEqual(hub.calls, [])
        self.assertFalse(sharing_state.state_path(self.home).exists())


class UploadThenHeartbeat(Fixture):
    """A5/A6: upload when the section changed, else a heartbeat; one attempt per 15-minute slot."""

    def test_upload_first_then_heartbeat_then_upload_after_a_change(self):
        hub = FakeHub(upload_ok(received_at=T0 + 50), heartbeat_ok(True), upload_ok())
        status = self.tick(hub)
        self.assertEqual(hub.paths(), ["/v1/upload"])
        self.assertTrue(signature_valid(hub.calls[0]))
        self.assertEqual(reader.validate_share(hub.calls[0].body)["ok"], True)
        self.assertEqual((status["state"], status["reason"], status["source"], status["received_at"]),
                         ("sharing", None, "addon_files", T0 + 50))
        self.assertEqual(status["observed_at"], "2027-01-15T08:00:00.000Z")
        self.assertEqual(self.state()["accepted_digest"], producer.section_digest(producer.inventory_entries(self.library)[0]))
        self.clock.advance(SLOT)
        status = self.tick(hub)
        self.assertEqual(hub.paths(), ["/v1/upload", "/v1/heartbeat"])
        self.assertEqual(hub.calls[1].body, b"")
        self.assertEqual(status["state"], "sharing")
        self.addon("SampleNewAddon", "## Interface: 16001\n## Version: 3.0\n")
        self.clock.advance(SLOT)
        self.tick(hub)
        self.assertEqual(hub.paths(), ["/v1/upload", "/v1/heartbeat", "/v1/upload"])
        self.assertIn(b"samplenewaddon", hub.calls[2].body)

    def test_at_most_one_attempt_per_15_minute_slot(self):
        hub = FakeHub(upload_ok(), heartbeat_ok())
        self.tick(hub)
        self.clock.advance(SLOT - 1)
        self.tick(hub)
        self.assertEqual(len(hub.calls), 1)
        self.clock.advance(1)
        self.tick(hub)
        self.assertEqual(len(hub.calls), 2)

    def test_a_clock_set_back_after_an_accepted_upload_starts_a_new_15_minute_slot_without_sending(self):
        """Review round 4: a clock set back (an hour, or one second inside the slot) sends nothing at once; the
        slot is rebased to the clock as it is now, and the next attempt is 15 minutes after that rebase."""
        for setback in (HOUR, 1_000):
            with self.subTest(setback=setback):
                self.clock.value = T0 + 10 * DAY
                hub = FakeHub(upload_ok(), upload_ok())
                self.assertEqual(self.tick(hub)["state"], "sharing")
                self.clock.value = T0 + 10 * DAY - setback
                self.assertEqual(self.tick(hub)["state"], "sharing")  # the current status, nothing sent
                self.assertEqual(len(hub.calls), 1)
                rebased = self.clock.value
                self.assertEqual((self.state()["last_attempt_ms"], self.state()["next_allowed_ms"]), (rebased, 0))
                for later in (1, MIN, SLOT - 1):
                    self.clock.value = rebased + later
                    self.tick(hub)
                    self.assertEqual(len(hub.calls), 1)
                self.clock.value = rebased + SLOT
                self.tick(hub)
                self.assertEqual(len(hub.calls), 2)

    def test_slot_taken_false_is_a_quiet_no_op_not_an_error(self):
        hub = FakeHub(upload_ok(received_at=T0 + 7), heartbeat_ok(False))
        before = self.tick(hub)
        self.clock.advance(SLOT)
        after = self.tick(hub)
        self.assertEqual(hub.paths(), ["/v1/upload", "/v1/heartbeat"])
        self.assertEqual((after["state"], after["reason"], after["received_at"]), ("sharing", None, T0 + 7))
        self.assertEqual(after, before)

    def test_upload_throttled_waits_for_retry_after(self):
        def slow(request):
            self.clock.advance(5_000)  # the answer arrives 5 s after the attempt starts
        hub = FakeHub(refusal(429, "upload_throttled", {"Retry-After": "900"}), upload_ok(), on_call=slow)
        status = self.tick(hub)
        self.assertEqual((status["state"], status["reason"]), ("waiting", "upload_throttled"))
        self.assertEqual(self.state()["next_allowed_ms"], T0 + 5_000 + 900_000)
        self.clock.value = T0 + 900_000  # the slot has ended, but Retry-After has not
        self.tick(hub)
        self.assertEqual(len(hub.calls), 1)
        self.clock.value = T0 + 905_000
        self.assertEqual(self.tick(hub)["state"], "sharing")
        self.assertEqual(hub.paths(), ["/v1/upload", "/v1/upload"])
        self.assertNotEqual(header(hub.calls[0], "Kitguide-Timestamp"), header(hub.calls[1], "Kitguide-Timestamp"))


class ClockSetBack(Fixture):
    """A5/A6 (review round 4): a clock set back behind the last attempt, or far before next_allowed_ms, neither
    bypasses the slot and Retry-After nor blocks ticks for the whole skew. That tick sends nothing and rebases the
    slot to the clock as it is now (next_allowed_ms no later than 15 minutes from then); the normal rule follows."""

    def assertNextSendAt(self, hub, rebased):
        sent = len(hub.calls)
        for later in (0, 1, MIN, SLOT - 1):
            self.clock.value = rebased + later
            self.tick(hub)
            self.assertEqual(len(hub.calls), sent, later)
        self.clock.value = rebased + SLOT
        self.tick(hub)
        self.assertEqual(len(hub.calls), sent + 1)

    def test_a_clock_set_back_an_hour_or_one_second_after_upload_throttled_sends_nothing_and_waits_15_minutes(self):
        """Hard case 3 (fixup review 1): after a 429 with Retry-After 900, a setback of one hour or of one second
        (inside the slot and inside the Retry-After) sends nothing at once, and the first send is 15 minutes after
        the rebase, which on the real clock is never before the Retry-After has passed."""
        for setback in (HOUR, 1_000):
            with self.subTest(setback=setback):
                self.setUp()  # a fresh home: the previous setback's accepted upload would make this a heartbeat
                hub = FakeHub(refusal(429, "upload_throttled", {"Retry-After": "900"}), upload_ok())
                self.assertEqual(self.tick(hub)["reason"], "upload_throttled")
                self.assertEqual(self.state()["next_allowed_ms"], T0 + 900_000)
                rebased = T0 - setback
                self.clock.value = rebased
                status = self.tick(hub)
                self.assertEqual((status["state"], status["reason"]), ("waiting", "upload_throttled"))
                self.assertEqual(len(hub.calls), 1)
                self.assertEqual((self.state()["last_attempt_ms"], self.state()["next_allowed_ms"]),
                                 (rebased, rebased + SLOT))
                self.assertNextSendAt(hub, rebased)
                self.assertEqual(hub.paths(), ["/v1/upload", "/v1/upload"])
                self.assertGreaterEqual(self.clock.value + setback, T0 + 900_000)  # real time: Retry-After is over
                self.assertEqual(self.state()["status"]["state"], "sharing")

    def test_a_retry_after_far_ahead_of_the_clock_is_rebased_down_to_15_minutes(self):
        """next_allowed_ms more than 15 minutes ahead (a clock set back from after the attempt) is not waited out."""
        hub = FakeHub(refusal(429, "upload_throttled", {"Retry-After": "900"}), upload_ok(), upload_ok())
        self.tick(hub)
        self.clock.value = T0 + SLOT  # the slot is over: the normal rule would send here
        sharing_state.StateStore(self.home).update(lambda s: s.update(next_allowed_ms=T0 + SLOT + 2 * HOUR))
        self.tick(hub)
        self.assertEqual(len(hub.calls), 1)
        self.assertEqual(self.state()["next_allowed_ms"], T0 + 2 * SLOT)
        self.assertNextSendAt(hub, T0 + SLOT)

    def test_a_clock_set_back_30_days_blocks_no_longer_than_15_minutes(self):
        for first in (upload_ok(), refusal(429, "upload_throttled", {"Retry-After": "900"})):
            with self.subTest(first=first.status):
                self.clock.value = T0 + 60 * DAY
                hub = FakeHub(first, upload_ok())
                self.tick(hub)
                self.clock.value = T0 + 30 * DAY
                self.tick(hub)
                self.assertEqual(len(hub.calls), 1)
                self.assertNextSendAt(hub, T0 + 30 * DAY)
                self.assertEqual(self.state()["status"]["state"], "sharing")

    def test_a_rebase_that_cannot_be_written_is_state_unreadable_and_sends_nothing(self):
        cases = [(first, error)
                 for first in (lambda: upload_ok(), lambda: refusal(429, "upload_throttled", {"Retry-After": "900"}))
                 for error in (sharing_state.StateUnreadable("state_unreadable"), ValueError("malformed"))]
        for first, error in cases:
            with self.subTest(first=first().status, error=type(error).__name__):
                self.setUp()  # a fresh home for each case
                self.clock.value = T0 + 10 * DAY
                hub = FakeHub(first(), upload_ok())
                self.tick(hub)
                self.clock.value = T0 + 10 * DAY - HOUR

                def refuse(store, change):
                    raise error

                with patch.object(sharing_state.StateStore, "update", refuse):
                    status = self.tick(hub)
                self.assertEqual((status["state"], status["reason"]), ("error", "state_unreadable"))
                self.assertEqual(len(hub.calls), 1)
                self.assertEqual(self.state()["last_attempt_ms"], T0 + 10 * DAY)
                self.assertNextSendAt(hub, self.clock.value)  # the write works again: the rebase, then the rule


class Responses(Fixture):
    """A6: each hub answer, with the retry bounds the contract asks for."""

    def stamps(self, hub):
        return [int(header(request, "Kitguide-Timestamp")) for request in hub.calls]

    def assertAllDistinct(self, hub):
        sent = [(tuple(request.headers), request.body) for request in hub.calls]
        self.assertEqual(len(set(sent)), len(sent), "the same signed bytes were sent twice")
        self.assertEqual(len(set(header(r, "Kitguide-Signature") for r in hub.calls)), len(hub.calls))
        self.assertTrue(all(signature_valid(r) for r in hub.calls))

    def test_auth_invalid_latches_signed_out_across_a_restart_until_a_new_device(self):
        hub = FakeHub(refusal(401, "auth_invalid"))
        status = self.tick(hub)
        self.assertEqual((status["state"], status["reason"]), ("signed_out", "signed_out"))
        self.assertEqual(self.state()["signed_out_device"], credential().device_id)
        self.clock.advance(4 * SLOT)
        restarted = FakeHub()
        self.assertEqual(producer.tick(self.home, self.library, gate=self.gate(restarted))["state"], "signed_out")
        self.assertEqual(producer.status(self.home, gate=self.gate(restarted))["state"], "signed_out")
        self.assertEqual(restarted.calls, [])
        paired_again = FakeHub(upload_ok())
        status = self.tick(paired_again, cred=credential(OTHER_SEED))
        self.assertEqual(status["state"], "sharing")
        self.assertEqual(len(paired_again.calls), 1)
        self.assertTrue(signature_valid(paired_again.calls[0], seed=OTHER_SEED))
        self.assertIsNone(self.state()["signed_out_device"])

    def test_auth_stale_takes_the_offset_from_date_and_re_signs_once_with_new_bytes(self):
        hub_ahead = "Fri, 15 Jan 2027 08:10:00 GMT"  # T0 is 08:00:00Z: the hub is 10 minutes ahead
        hub = FakeHub(refusal(401, "auth_stale", {"Date": hub_ahead}), upload_ok())
        status = self.tick(hub)
        self.assertEqual(status["state"], "sharing")
        self.assertEqual(self.state()["clock_offset_ms"], 600_000)
        self.assertEqual(self.stamps(hub), [T0, T0 + 600_000])
        self.assertNotEqual(hub.calls[0].body, hub.calls[1].body)  # generated_at follows the corrected clock
        self.assertIn(b'"generated_at":"2027-01-15T08:10:00.000Z"', hub.calls[1].body)
        self.assertAllDistinct(hub)

    def test_a_clock_10_minutes_ahead_re_signs_inside_the_hub_window_and_above_every_used_stamp(self):
        hub_clock = Clock(T0)
        script = [upload_ok(), OSError("reset")]
        calls = []

        def hub(request):  # answers auth_stale (with its Date) outside +/-5 minutes of its own clock, as the hub does
            calls.append(request)
            if abs(int(header(request, "Kitguide-Timestamp")) - hub_clock()) > 5 * MIN:
                return refusal(401, "auth_stale", {"Date": formatdate(hub_clock() / 1000, usegmt=True)})
            answer = script.pop(0) if script else heartbeat_ok(True)
            if isinstance(answer, BaseException):
                raise answer
            return answer

        self.assertEqual(self.tick(hub)["state"], "sharing")  # stamp T0: accepted
        self.clock.advance(SLOT)
        hub_clock.advance(SLOT)
        self.assertEqual(self.tick(hub)["reason"], "network_error")  # stamp T0 + SLOT: the answer was lost
        self.clock.advance(SLOT + 10 * MIN)  # the local clock jumps 10 minutes ahead of the hub's
        hub_clock.advance(SLOT)
        status = self.tick(hub)
        stamps = [int(header(request, "Kitguide-Timestamp")) for request in calls]
        self.assertEqual(status["state"], "sharing")
        self.assertEqual(stamps[:3], [T0, T0 + SLOT, T0 + 2 * SLOT + 10 * MIN])
        self.assertEqual(len(stamps), 4)
        self.assertLessEqual(abs(stamps[3] - hub_clock()), 5 * MIN)  # inside the hub's window
        self.assertGreater(stamps[3], max(stamps[:2]))  # above the accepted and the lost stamps
        self.assertEqual(self.state()["last_sent_ms"], stamps[3])
        self.assertEqual(self.state()["clock_offset_ms"], -10 * MIN)

    def windowed_hub(self, hub_clock, *script):
        """A recording transport that, like the hub, answers auth_stale (with its Date) to any stamp more than 5
        minutes from its own clock. Each call takes the next scripted answer first; a scripted exception (a lost
        answer) is raised before the stamp is checked. With the script used up it answers heartbeat_ok(True)."""
        script = list(script)

        def hub(request):
            hub.calls.append(request)
            answer = script.pop(0) if script else heartbeat_ok(True)
            if isinstance(answer, BaseException):
                raise answer
            if abs(int(header(request, "Kitguide-Timestamp")) - hub_clock()) > 5 * MIN:
                return refusal(401, "auth_stale", {"Date": formatdate(hub_clock() / 1000, usegmt=True)})
            return answer
        hub.calls = []
        return hub

    def test_a_floor_ahead_of_the_hub_waits_and_never_repeats_a_stamp(self):
        """Review round 3: a lost stamp from a clock an hour ahead stays used. After auth_stale the producer saves
        the offset and re-signs only if the next stamp is inside the hub's window; otherwise it waits, and each
        later slot sends one new stamp until the hub's clock reaches the floor."""
        hub_clock = Clock(T0)
        hub = self.windowed_hub(hub_clock, upload_ok(), OSError("reset"))
        self.assertEqual(self.tick(hub)["state"], "sharing")  # stamp T0: accepted
        self.clock.advance(SLOT + HOUR)  # the local clock jumps an hour ahead and stays there
        hub_clock.advance(SLOT)
        floor = T0 + SLOT + HOUR
        self.assertEqual(self.tick(hub)["reason"], "network_error")  # heartbeat at the floor: the answer was lost
        for _ in range(3):
            self.clock.advance(SLOT)
            hub_clock.advance(SLOT)
            before = len(hub.calls)
            status = self.tick(hub)
            self.assertEqual((status["state"], status["reason"]), ("waiting", "auth_stale"))
            self.assertEqual(len(hub.calls), before + 1)
            self.assertEqual(self.state()["clock_offset_ms"], -HOUR)
        self.clock.advance(SLOT)
        hub_clock.advance(SLOT)
        self.assertEqual(self.tick(hub)["state"], "sharing")
        self.assertEqual([r.url[len(ORIGIN):] for r in hub.calls], ["/v1/upload"] + ["/v1/heartbeat"] * 5)
        self.assertEqual(self.stamps(hub), [T0, floor, floor + SLOT, floor + 1, floor + 2, floor + 3])
        self.assertEqual(self.state()["last_sent_ms"], floor + 3)
        self.assertAllDistinct(hub)

    def test_a_clock_20_minutes_ahead_re_signs_only_when_the_floor_is_inside_the_hub_window(self):
        """The floor 4 minutes ahead of the hub: the re-sign at floor + 1 is inside the window and shares. The floor
        6 minutes ahead: no re-sign this slot (waiting, auth_stale), and the refused clock stamp is given back."""
        for floor_ahead, calls, state, reason in ((4 * MIN, 2, "sharing", None), (6 * MIN, 1, "waiting", "auth_stale")):
            with self.subTest(floor_ahead=floor_ahead):
                home = temp_home(self)
                grant(home)
                library = Library(home, self.game)
                hub_clock = Clock(T0)
                hub = self.windowed_hub(hub_clock, upload_ok(), upload_ok())
                store = sharing_state.StateStore(home)
                store.update(lambda s: s.update(last_sent_ms=T0 + floor_ahead))
                g = make_gate(home, hub, clock=Clock(T0 + 20 * MIN))
                status = producer.tick(home, library, gate=g)
                self.assertEqual((status["state"], status["reason"]), (state, reason))
                self.assertEqual(self.stamps(hub), [T0 + 20 * MIN, T0 + floor_ahead + 1][:calls])
                self.assertEqual(store.load()["clock_offset_ms"], -20 * MIN)
                self.assertEqual(store.load()["last_sent_ms"], T0 + floor_ahead + (1 if calls == 2 else 0))
                self.assertAllDistinct(hub)

    def test_auth_stale_is_retried_at_most_once_per_tick(self):
        stale = refusal(401, "auth_stale", {"Date": "Fri, 15 Jan 2027 08:10:00 GMT"})
        hub = FakeHub(stale, stale, upload_ok())
        status = self.tick(hub)
        self.assertEqual((status["state"], status["reason"]), ("error", "auth_stale"))
        self.assertEqual(len(hub.calls), 2)
        self.assertAllDistinct(hub)

    def test_auth_stale_without_a_usable_date_stops(self):
        hub = FakeHub(refusal(401, "auth_stale"), upload_ok())
        self.assertEqual(self.tick(hub)["reason"], "auth_stale")
        self.assertEqual(len(hub.calls), 1)

    def test_internal_error_re_signs_with_a_new_timestamp_at_most_twice(self):
        hub = FakeHub(refusal(500, "internal_error"), refusal(500, "internal_error"), refusal(500, "internal_error"), upload_ok())
        status = self.tick(hub)
        self.assertEqual((status["state"], status["reason"]), ("error", "internal_error"))
        self.assertEqual(len(hub.calls), 3)
        self.assertEqual(self.stamps(hub), [T0, T0 + 1, T0 + 2])
        self.assertAllDistinct(hub)

    def test_internal_error_then_success(self):
        hub = FakeHub(refusal(500, "internal_error"), upload_ok())
        self.assertEqual(self.tick(hub)["state"], "sharing")
        self.assertEqual(len(hub.calls), 2)
        self.assertAllDistinct(hub)

    def test_auth_replayed_re_signs_once(self):
        hub = FakeHub(refusal(401, "auth_replayed"), refusal(401, "auth_replayed"), upload_ok())
        status = self.tick(hub)
        self.assertEqual((status["state"], status["reason"]), ("error", "auth_replayed"))
        self.assertEqual(len(hub.calls), 2)
        self.assertAllDistinct(hub)

    def test_a_lost_response_is_never_resent_the_next_tick_re_signs(self):
        hub = FakeHub(OSError("reset"), upload_ok())
        status = self.tick(hub)
        self.assertEqual((status["state"], status["reason"]), ("error", "network_error"))
        self.assertEqual(len(hub.calls), 1)
        self.clock.advance(SLOT - 1)
        self.tick(hub)
        self.assertEqual(len(hub.calls), 1)
        self.clock.advance(1)
        self.assertEqual(self.tick(hub)["state"], "sharing")
        self.assertEqual(len(hub.calls), 2)
        self.assertAllDistinct(hub)

    def test_stop_codes_end_the_attempt_with_the_code_only(self):
        for status_code, code in ((403, "consent_required"), (403, "guild_frozen"), (403, "guild_closed"),
                                  (403, "member_pending"), (403, "member_suspended"), (422, "invalid_share"),
                                  (422, "future_stamp"), (422, "implausible_stamp"), (400, "bad_request"),
                                  (413, "body_too_large"), (503, "hub_not_configured")):
            with self.subTest(code=code):
                sharing_state.state_path(self.home).unlink(missing_ok=True)
                hub = FakeHub(refusal(status_code, code, reasons=[{"code": "LEAKED-VALUE", "path": "/LEAKED"}],
                                      detail="LEAKED-TEXT"))
                status = self.tick(hub)
                self.assertEqual((status["state"], status["reason"]), ("error", code))
                self.assertEqual(len(hub.calls), 1)
                for text in (json.dumps(status), sharing_state.state_path(self.home).read_text(encoding="utf-8")):
                    self.assertNotIn("LEAKED", text)

    def test_an_unknown_answer_is_not_echoed(self):
        hub = FakeHub(reply(418, {"ok": False, "error": "LEAKED-CODE", "x": "LEAKED"}))
        status = self.tick(hub)
        self.assertEqual((status["state"], status["reason"]), ("error", "unrecognized_error"))
        self.assertNotIn("LEAKED", json.dumps(status) + sharing_state.state_path(self.home).read_text(encoding="utf-8"))

    def test_the_private_key_never_reaches_state_status_or_repr(self):
        hub = FakeHub(upload_ok(), refusal(401, "auth_invalid"))
        g = self.gate(hub)
        texts = [json.dumps(producer.tick(self.home, self.library, gate=g))]
        self.clock.advance(SLOT)
        texts.append(json.dumps(producer.tick(self.home, self.library, gate=g)))
        texts += [json.dumps(producer.status(self.home, gate=g)), repr(g), repr(credential()),
                  sharing_state.state_path(self.home).read_text(encoding="utf-8")]
        texts += [p.read_text(encoding="utf-8", errors="replace") for p in self.home.rglob("*") if p.is_file()]
        for text in texts:
            for secret in secret_spellings():
                self.assertNotIn(secret, text)


class AcceptedUploads(Fixture):
    """A5/A6 (review round 1): "nothing changed" means the hub stored this content for this guild and device."""

    def test_a_new_guild_or_device_uploads_first_even_when_the_addons_did_not_change(self):
        a = credential()
        other_guild_same_key = credential(guild=OTHER_GUILD)
        b = credential(OTHER_SEED, guild=OTHER_GUILD)
        other_device_same_guild = credential(OTHER_SEED)
        steps = [(a, "/v1/upload"), (a, "/v1/heartbeat"),
                 (b, "/v1/upload"), (b, "/v1/heartbeat"),
                 (other_guild_same_key, "/v1/upload"), (other_guild_same_key, "/v1/heartbeat"),
                 (other_device_same_guild, "/v1/upload"), (other_device_same_guild, "/v1/heartbeat"),
                 (a, "/v1/upload")]
        hub = FakeHub(*[upload_ok() if path == "/v1/upload" else heartbeat_ok() for _, path in steps])
        for number, (cred, path) in enumerate(steps):
            with self.subTest(step=number):
                status = self.tick(hub, cred=cred)
                self.assertEqual(hub.paths()[number:], [path])
                self.assertEqual(status["state"], "sharing")
                self.assertEqual(header(hub.calls[number], "Kitguide-Guild"), cred.guild_id)
                self.assertEqual(header(hub.calls[number], "Kitguide-Device"), cred.device_id)
                self.clock.advance(SLOT)

    def test_kept_newer_is_not_shared_and_the_next_slot_uploads_again(self):
        hub = FakeHub(upload_ok(received_at=T0 + 9, results=("kept_newer",)), upload_ok(), heartbeat_ok())
        status = self.tick(hub)
        self.assertEqual((status["state"], status["reason"]), ("kept_newer", "kept_newer"))
        self.assertEqual(status["received_at"], T0 + 9)
        self.assertIsNone(self.state()["accepted_digest"])
        self.assertEqual(producer.status(self.home, gate=self.gate(hub))["state"], "kept_newer")
        self.clock.advance(SLOT - 1)
        self.assertEqual(self.tick(hub)["state"], "kept_newer")
        self.assertEqual(len(hub.calls), 1)  # still once per slot: no tight loop
        self.clock.advance(1)
        self.assertEqual(self.tick(hub)["state"], "sharing")
        self.assertEqual(hub.paths(), ["/v1/upload", "/v1/upload"])
        self.assertEqual(self.state()["accepted_digest"], producer.section_digest(producer.inventory_entries(self.library)[0]))
        self.clock.advance(SLOT)
        self.tick(hub)
        self.assertEqual(hub.paths(), ["/v1/upload", "/v1/upload", "/v1/heartbeat"])

    def test_after_kept_newer_even_the_earlier_stored_content_uploads_again(self):
        hub = FakeHub(upload_ok(), upload_ok(results=("kept_newer",)), upload_ok(), heartbeat_ok())
        self.tick(hub)
        stored = self.state()["accepted_digest"]
        self.addon("SampleNewAddon", "## Interface: 16001\n## Version: 3.0\n")
        self.clock.advance(SLOT)
        self.assertEqual(self.tick(hub)["state"], "kept_newer")
        (self.game.addons / "SampleNewAddon" / "SampleNewAddon.toc").unlink()
        (self.game.addons / "SampleNewAddon").rmdir()
        self.assertEqual(producer.section_digest(producer.inventory_entries(self.library)[0]), stored)
        self.clock.advance(SLOT)
        self.assertEqual(self.tick(hub)["state"], "sharing")  # the hub may hold neither copy: upload, not heartbeat
        self.assertEqual(hub.paths(), ["/v1/upload", "/v1/upload", "/v1/upload"])
        self.assertEqual(self.state()["accepted_digest"], stored)

    def test_the_digest_is_recorded_only_when_every_section_was_stored(self):
        for results, state in ((("stored", "kept_newer"), "kept_newer"), (("kept_newer", "stored"), "kept_newer"),
                               (("stored", "stored"), "sharing")):
            with self.subTest(results=results):
                sharing_state.state_path(self.home).unlink(missing_ok=True)
                status = self.tick(FakeHub(upload_ok(results=results)))
                self.assertEqual(status["state"], state)
                recorded = self.state()["accepted_digest"]
                self.assertEqual(recorded is not None, state == "sharing")

    def test_an_upload_answer_without_readable_section_results_records_nothing(self):
        bodies = [{"ok": True, "received_at": T0},
                  {"ok": True, "received_at": T0, "sections": []},
                  {"ok": True, "received_at": T0, "sections": [{"kind": "addons.inventory", "result": "LEAKED-RESULT"}]},
                  {"ok": True, "received_at": T0, "sections": [{"kind": "addons.inventory"}]},
                  {"ok": True, "received_at": T0, "sections": "stored"}]
        for body in bodies:
            with self.subTest(body=body):
                sharing_state.state_path(self.home).unlink(missing_ok=True)
                hub = FakeHub(reply(200, body))
                status = self.tick(hub)
                self.assertEqual((status["state"], status["reason"]), ("error", "unreadable_response"))
                self.assertEqual(len(hub.calls), 1)
                self.assertIsNone(self.state()["accepted_digest"])
                self.assertNotIn("LEAKED", json.dumps(status) + sharing_state.state_path(self.home).read_text(encoding="utf-8"))


class RenewalBeforeExpiry(Fixture):
    """A5/A6 (review round 2): an unchanged inventory heartbeats only while the hub surely still holds this upload:
    the last stored upload for this guild and device is under 24 hours old and its last known expiry is more than
    24 hours away, both on the corrected clock. Otherwise it is uploaded again (sections expire 30 days after the
    last accepted upload or heartbeat, and an expired one is never extended by a heartbeat)."""

    def first_upload(self, answer=None):
        status = self.tick(FakeHub(answer or upload_ok()))
        self.assertEqual(status["state"], "sharing")

    def next_tick(self, after_ms, answer):
        self.clock.advance(after_ms)
        hub = FakeHub(answer)
        return hub.paths, self.tick(hub)

    def test_after_31_days_closed_the_unchanged_inventory_is_uploaded_again(self):
        self.first_upload()
        paths, status = self.next_tick(31 * DAY, upload_ok(received_at=T0 + 31 * DAY, expires_at=T0 + 61 * DAY))
        self.assertEqual(paths(), ["/v1/upload"])
        self.assertEqual((status["state"], status["received_at"], status["expires_at"]),
                         ("sharing", T0 + 31 * DAY, T0 + 61 * DAY))

    def test_an_upload_24_hours_old_or_more_is_uploaded_again(self):
        for age in (25 * HOUR, 24 * HOUR):
            with self.subTest(age=age):
                sharing_state.state_path(self.home).unlink(missing_ok=True)
                start = self.clock.value
                self.first_upload(upload_ok(received_at=start, expires_at=start + 30 * DAY))
                paths, status = self.next_tick(age, upload_ok(received_at=start + age, expires_at=start + age + 30 * DAY))
                self.assertEqual(paths(), ["/v1/upload"])
                self.assertEqual(status["state"], "sharing")
                self.clock.advance(SLOT)

    def test_an_upload_2_hours_old_with_a_far_expiry_heartbeats(self):
        self.first_upload()
        paths, status = self.next_tick(2 * HOUR, heartbeat_ok(True))
        self.assertEqual(paths(), ["/v1/heartbeat"])
        self.assertEqual(status["state"], "sharing")

    def test_an_unknown_expiry_is_uploaded_again(self):
        no_expiry = reply(200, {"ok": True, "received_at": T0, "sections": [{"kind": "addons.inventory", "result": "stored"}]})
        self.first_upload(no_expiry)
        paths, status = self.next_tick(SLOT, upload_ok(received_at=T0 + SLOT))
        self.assertEqual(paths(), ["/v1/upload"])
        self.assertEqual(status["state"], "sharing")
        paths, _ = self.next_tick(SLOT, heartbeat_ok(True))
        self.assertEqual(paths(), ["/v1/heartbeat"])  # the expiry is known again

    def test_a_record_from_before_the_expiry_was_kept_is_uploaded_again(self):
        entries, _ = producer.inventory_entries(self.library)
        sharing_state.StateStore(self.home).update(lambda s: s.update(
            accepted_digest=producer.section_digest(entries), accepted_for=self.gate(FakeHub()).identity(),
            status={"state": "sharing", "reason": None, "reasons": [], "received_at": T0, "expires_at": T0 + 30 * DAY}))
        paths, _ = self.next_tick(0, upload_ok())
        self.assertEqual(paths(), ["/v1/upload"])

    def test_an_expiry_passed_or_within_24_hours_is_uploaded_again(self):
        for expires_in in (-MIN, 0, 24 * HOUR):
            with self.subTest(expires_in=expires_in):
                sharing_state.state_path(self.home).unlink(missing_ok=True)
                start = self.clock.value
                self.first_upload(upload_ok(received_at=start, expires_at=start + 2 * HOUR + expires_in))
                paths, _ = self.next_tick(2 * HOUR, upload_ok(received_at=start + 2 * HOUR))
                self.assertEqual(paths(), ["/v1/upload"])
                self.clock.advance(SLOT)

    def test_a_heartbeat_that_took_the_slot_renews_the_known_expiry_from_the_corrected_clock(self):
        for taken, then in ((True, "/v1/heartbeat"), (False, "/v1/upload")):
            with self.subTest(slot_taken=taken):
                sharing_state.state_path(self.home).unlink(missing_ok=True)
                start = self.clock.value
                self.first_upload(upload_ok(received_at=start, expires_at=start + 24 * HOUR + 20 * MIN))
                paths, _ = self.next_tick(SLOT, heartbeat_ok(taken))  # the expiry is 24 h 5 min away: heartbeat
                self.assertEqual(paths(), ["/v1/heartbeat"])
                paths, _ = self.next_tick(SLOT, heartbeat_ok(True) if taken else upload_ok(received_at=start + 2 * SLOT))
                self.assertEqual(paths(), [then])  # renewed to now + 30 days only when the heartbeat took the slot
                self.clock.advance(SLOT)

    def test_the_age_and_the_expiry_use_the_corrected_clock(self):
        offset = -23 * HOUR  # the local clock is 23 hours ahead of the hub
        sharing_state.StateStore(self.home).update(lambda s: s.update(clock_offset_ms=offset))
        hub_t0 = T0 + offset
        self.first_upload(upload_ok(received_at=hub_t0, expires_at=hub_t0 + 30 * DAY))
        paths, _ = self.next_tick(2 * HOUR, heartbeat_ok(True))  # 2 hours on the hub's clock, not 25
        self.assertEqual(paths(), ["/v1/heartbeat"])
        paths, _ = self.next_tick(22 * HOUR, upload_ok(received_at=hub_t0 + 24 * HOUR))  # 24 hours on the hub's clock
        self.assertEqual(paths(), ["/v1/upload"])


class SharingIsPerIdentity(Fixture):
    """A7 (review round 2): "sharing" is shown only for the guild and device whose upload the hub stored."""

    def test_a_newly_paired_guild_or_device_is_not_shown_as_sharing_before_its_first_upload(self):
        a = credential()
        hub = FakeHub(upload_ok())
        self.assertEqual(self.tick(hub, cred=a)["state"], "sharing")
        for other in (credential(OTHER_SEED, guild=OTHER_GUILD), credential(guild=OTHER_GUILD), credential(OTHER_SEED)):
            with self.subTest(guild=other.guild_id, device=other.device_id):
                for status in (producer.status(self.home, gate=self.gate(hub, cred=other)),
                               self.tick(hub, cred=other)):  # inside the slot a's upload took: the tick only reads
                    self.assertEqual((status["state"], status["reason"], status["source"], status["received_at"],
                                      status["expires_at"]), ("ready", None, None, None, None))
        self.assertEqual(len(hub.calls), 1)
        self.assertEqual(producer.status(self.home, gate=self.gate(hub, cred=a))["state"], "sharing")


class AttemptRecord(Fixture):
    """A5 (review round 1): an attempt whose slot could not be recorded sends nothing."""

    def test_a_failed_attempt_record_sends_nothing_and_the_next_tick_is_normal(self):
        real_update = sharing_state.StateStore.update
        failures = []

        def flaky(store, change):
            probe = store.load()
            before = probe["last_attempt_ms"]
            change(probe)
            if probe["last_attempt_ms"] != before and not failures:
                failures.append(before)
                raise sharing_state.StateUnreadable("state_unreadable")
            return real_update(store, change)

        hub = FakeHub(upload_ok(), heartbeat_ok())
        with patch.object(sharing_state.StateStore, "update", flaky):
            status = self.tick(hub)
            self.assertEqual(failures, [0])
            self.assertEqual((status["state"], status["reason"]), ("error", "state_unreadable"))
            self.assertEqual(hub.calls, [])
            self.assertEqual(self.tick(hub)["state"], "sharing")  # the write works again: a normal attempt
            self.assertEqual(hub.paths(), ["/v1/upload"])
            self.assertEqual(self.state()["last_attempt_ms"], T0)
            self.tick(hub)
            self.clock.advance(SLOT - 1)
            self.tick(hub)
            self.assertEqual(hub.paths(), ["/v1/upload"])  # still one attempt in this slot
            self.clock.advance(1)
            self.tick(hub)
            self.assertEqual(hub.paths(), ["/v1/upload", "/v1/heartbeat"])

    def test_a_malformed_attempt_record_also_sends_nothing(self):
        real_update = sharing_state.StateStore.update

        def refuse_attempt(store, change):
            probe = store.load()
            change(probe)
            if probe["last_attempt_ms"]:
                raise ValueError("The guild sharing state would be malformed.")
            return real_update(store, change)

        hub = FakeHub(upload_ok())
        with patch.object(sharing_state.StateStore, "update", refuse_attempt):
            status = self.tick(hub)
        self.assertEqual((status["state"], status["reason"]), ("error", "state_unreadable"))
        self.assertEqual(hub.calls, [])


class StateProblemsInsideTheTick(Fixture):
    """A5 (review round 1, fixup 1b): every state read or write inside a tick, also after the attempt record, ends
    the tick with the typed status state_unreadable. The tick never raises for it and sends nothing further."""

    def break_state(self, request=None):
        sharing_state.state_path(self.home).write_text("{not json", encoding="utf-8")

    def assertUnreadable(self, status):
        self.assertEqual((status["state"], status["reason"]), ("error", "state_unreadable"))

    def test_a_state_file_broken_while_the_hub_answers_ends_the_tick_typed(self):
        stale = refusal(401, "auth_stale", {"Date": "Fri, 15 Jan 2027 08:10:00 GMT"})
        cases = [("auth_stale: the clock offset cannot be saved", False, (stale, upload_ok())),
                 ("heartbeat slot_taken true: the earlier status cannot be read", True, (heartbeat_ok(True),)),
                 ("heartbeat slot_taken false: the earlier status cannot be read", True, (heartbeat_ok(False),)),
                 ("internal_error: the retry's document cannot read the clock offset", False,
                  (refusal(500, "internal_error"), upload_ok())),
                 ("upload stored: the result cannot be recorded", False, (upload_ok(),)),
                 ("auth_invalid: the latch cannot be recorded", False, (refusal(401, "auth_invalid"),)),
                 ("upload_throttled: the wait cannot be recorded", False,
                  (refusal(429, "upload_throttled", {"Retry-After": "60"}),))]
        for name, heartbeat, answers in cases:
            with self.subTest(name):
                sharing_state.state_path(self.home).unlink(missing_ok=True)
                if heartbeat:
                    self.tick(FakeHub(upload_ok()))  # the content was accepted: the next slot is a heartbeat
                    self.clock.advance(SLOT)
                hub = FakeHub(*answers, on_call=self.break_state)
                status = self.tick(hub)
                self.assertUnreadable(status)
                self.assertEqual(len(hub.calls), 1, "nothing further is sent once the state cannot be read")
                self.assertEqual(hub.paths(), ["/v1/heartbeat" if heartbeat else "/v1/upload"])
                self.clock.advance(SLOT)

    def test_an_auth_stale_whose_offset_could_not_be_saved_is_not_re_signed(self):
        real_update = sharing_state.StateStore.update
        stale = refusal(401, "auth_stale", {"Date": "Fri, 15 Jan 2027 08:10:00 GMT"})
        for failure in (sharing_state.StateUnreadable("state_unreadable"), ValueError("malformed")):
            with self.subTest(failure=type(failure).__name__):
                sharing_state.state_path(self.home).unlink(missing_ok=True)

                def refuse_offset(store, change):
                    probe = store.load()
                    change(probe)
                    if probe["clock_offset_ms"]:
                        raise failure
                    return real_update(store, change)

                hub = FakeHub(stale, upload_ok())
                with patch.object(sharing_state.StateStore, "update", refuse_offset):
                    status = self.tick(hub)
                self.assertUnreadable(status)
                self.assertEqual(len(hub.calls), 1)
                self.assertEqual(self.state()["clock_offset_ms"], 0)
                self.clock.advance(SLOT)

    def test_a_state_file_broken_before_the_document_is_built_sends_nothing(self):
        real = producer.inventory_entries

        def then_break(library):
            entries = real(library)
            self.break_state()
            return entries

        hub = FakeHub(upload_ok())
        with patch.object(producer, "inventory_entries", then_break):
            status = self.tick(hub)
        self.assertUnreadable(status)
        self.assertEqual(hub.calls, [])

    def test_a_malformed_saved_status_is_state_unreadable_for_tick_and_status(self):
        saved = [{"state": "error", "reason": "network_error", "reasons": 5},
                 {"state": "error", "reason": 7},
                 {"state": ["sharing"]},
                 {"state": "sharing", "received_at": "soon"},
                 {"state": "sharing", "source": {"x": 1}},
                 {"state": "sharing", "detail": "LEAKED"}]
        for status_value in saved:
            with self.subTest(status=status_value):
                path = sharing_state.state_path(self.home)
                path.write_text(json.dumps({"schema": 1, "last_attempt_ms": T0, "status": status_value}), encoding="utf-8")
                hub = FakeHub(upload_ok())
                self.assertUnreadable(self.tick(hub))
                self.assertUnreadable(producer.status(self.home, gate=self.gate(hub)))
                self.assertEqual(hub.calls, [])


class BusyHome(Fixture):
    """Another thread or process holds the home's lock: the tick and the status answer state_busy, send nothing."""

    def test_a_held_lock_is_state_busy_with_nothing_sent(self):
        hub = FakeHub()
        g = self.gate(hub, lock_wait=0.2)
        held, release = threading.Event(), threading.Event()

        def hold():
            with g.store.lock:
                held.set()
                release.wait(10)

        holder = threading.Thread(target=hold)
        holder.start()
        self.addCleanup(holder.join)
        self.addCleanup(release.set)
        self.assertTrue(held.wait(10))
        result = producer.tick(self.home, self.library, gate=g)
        self.assertEqual((result["state"], result["reason"]), ("error", "state_busy"))
        self.assertEqual(hub.calls, [])

    def test_a_closed_gate_tick_creates_no_file(self):
        hub = FakeHub()
        before = sorted(p.name for p in self.home.iterdir())
        result = producer.tick(self.home, self.library, gate=self.gate(hub, allowlist=()))
        self.assertEqual(result["state"], "off")
        self.assertEqual(sorted(p.name for p in self.home.iterdir()), before)
        self.assertEqual(hub.calls, [])


if __name__ == "__main__":
    unittest.main()
