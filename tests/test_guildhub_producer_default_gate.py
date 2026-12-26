"""Ring 0 #16a: producer.default_gate reads the paired device credential (the saved guild id and the stored device key)
and the bridge passes its key store. Still dark: gate.HUB_ORIGINS stays empty. FakeHub and an in-memory key store only;
tests patch gate.HUB_ORIGINS, gate.urllib_transport and the Gate's clock, and never contact a network."""
import functools
import json
import unittest
from unittest.mock import patch

from kg_producer_support import (ALLOW, GUILD, ORIGIN, OTHER_SEED, SEED, Clock, FakeHub, grant, heartbeat_ok,
                                 secret_spellings, signature_valid, temp_home, upload_ok)
from test_guildhub_pairing import FakeStore
from aw11_portability import make_file_link, remove_file_link

from desktop_bridge import Desktop
from guildhub import consent, device_key, ed25519, gate, pairing_state, producer, signing
from portable_steward.library import Game, Library

OFF, NOT_PAIRED, NO_CONSENT = ("off", "hub_not_configured"), ("not_paired", "not_paired"), ("no_consent", "no_consent")
DEVICE = signing.device_id_for(ed25519.public_key(SEED))


class CountingStore(FakeStore):
    """FakeStore that counts key reads and can fail them."""

    def __init__(self, seed=None, error=None):
        super().__init__(seed)
        self.reads = 0

        def read():
            self.reads += 1
            if error is not None:
                raise error
            return self.seed
        self._read = read


class Fixture(unittest.TestCase):
    def setUp(self):
        self.home = temp_home(self)
        game = Game(self.home.parent / "Games" / "_forever_", "1.60.1.70938")
        (game.addons / "SampleRaidTimers").mkdir(parents=True)
        (game.addons / "SampleRaidTimers" / "SampleRaidTimers.toc").write_text(
            "## Interface: 16001\n## Version: 10.2.15\n", encoding="utf-8")
        self.library = Library(self.home, game)
        self.hub, self.clock = FakeHub(), Clock()
        for patcher in (patch.object(gate, "urllib_transport", self.hub), patch.object(gate, "_now_ms", self.clock)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.app = Desktop(self.home)
        self.app.library, self.app.installation_state = self.library, "not_selected"

    def allow(self, origins=ALLOW):
        patcher = patch.object(gate, "HUB_ORIGINS", frozenset(origins))
        patcher.start()
        self.addCleanup(patcher.stop)

    def pair(self, consent_on=True):
        pairing_state.save_guild_id(self.home, GUILD)
        if consent_on:
            grant(self.home)

    def leaks(self, value):
        text = json.dumps(value)
        found = [s for s in [GUILD, DEVICE, signing.b64url(ed25519.public_key(SEED)), *secret_spellings(SEED)] if s in text]
        found += [h for r in self.hub.calls for n, h in r.headers if n == "Kitguide-Signature" and h in text]
        return found

    def routes(self, store):
        """status and tick directly with key_store, then through the bridge actions with Desktop.pairing_key_store."""
        self.app.pairing_key_store = store
        return {"status": producer.status(self.home, key_store=store),
                "tick": producer.tick(self.home, self.library, key_store=store),
                "bridge_status": self.app.request("guild_sharing_status", {}),
                "bridge_tick": self.app.request("guild_sharing_tick", {})}

    def assert_row(self, store, expected, *, reads):
        for route, value in self.routes(store).items():
            with self.subTest(route=route):
                self.assertEqual((value["state"], value["reason"]), expected)
                self.assertEqual(self.leaks(value), [])
        self.assertEqual(self.hub.calls, [])
        self.assertEqual((store.writes, store.deletes), (0, 0))
        self.assertEqual(store.reads > 0, reads)


class TruthTable(Fixture):
    def test_default_empty_hub_origins_is_off_and_reads_no_key_even_when_paired_with_consent(self):
        self.assertEqual(gate.HUB_ORIGINS, frozenset())
        self.pair()
        self.assert_row(CountingStore(SEED), OFF, reads=False)

    def test_origin_mismatch_is_off_and_reads_no_key(self):
        self.pair()
        self.allow(ALLOW | {"https://other.example.invalid"})  # no single pinned origin
        self.assert_row(CountingStore(SEED), OFF, reads=False)
        self.allow()
        with patch.object(gate, "Gate", functools.partial(gate.Gate, origin="https://other.example.invalid")):
            self.assert_row(CountingStore(SEED), OFF, reads=False)

    def test_unpaired_is_not_paired_and_reads_no_key(self):
        self.allow()
        grant(self.home)
        self.assert_row(CountingStore(SEED), NOT_PAIRED, reads=False)

    def test_unreadable_pairing_file_is_not_paired_and_reads_no_key(self):
        self.allow()
        grant(self.home)
        for text in ("{not json", "null", '{"schema": 1, "guild_id": "NOT-HEX"}'):
            with self.subTest(text=text):
                (self.home / pairing_state.FILE).write_text(text, encoding="utf-8")
                self.assert_row(CountingStore(SEED), NOT_PAIRED, reads=False)

    def test_linked_pairing_file_is_not_paired_and_reads_no_key(self):
        self.allow()
        grant(self.home)
        target, link = self.home.parent / "elsewhere-pairing.json", self.home / pairing_state.FILE
        target.write_text(json.dumps({"schema": 1, "guild_id": GUILD}), encoding="utf-8")
        saved = target.read_bytes()
        make_file_link(self, target, link)  # skips where file symlinks are unavailable (unprivileged Windows)
        self.addCleanup(remove_file_link, link)
        self.assertTrue(link.is_symlink())
        self.assert_row(CountingStore(SEED), NOT_PAIRED, reads=False)
        self.assertEqual((target.read_bytes(), link.is_symlink()), (saved, True))

    def test_missing_corrupt_or_unavailable_key_is_not_paired_and_never_creates_a_key(self):
        self.allow()
        self.pair()
        stores = [CountingStore(None), CountingStore(b"\x01" * 5),
                  CountingStore(SEED, device_key.DeviceKeyUnavailable("unavailable")),
                  CountingStore(SEED, device_key.DeviceKeyStoreError("store")), CountingStore(SEED, RuntimeError("x"))]
        for index, store in enumerate(stores):
            with self.subTest(store=index):
                self.assert_row(store, NOT_PAIRED, reads=True)
        self.assertIsNone(stores[0].seed)

    def test_consent_off_missing_revoked_or_malformed_is_no_consent(self):
        self.allow()
        self.pair(consent_on=False)
        self.assert_row(CountingStore(SEED), NO_CONSENT, reads=True)
        grant(self.home)
        consent.revoke_local(self.home)
        self.assert_row(CountingStore(SEED), NO_CONSENT, reads=True)
        consent.consent_path(self.home).write_text("{not json", encoding="utf-8")
        self.assert_row(CountingStore(SEED), NO_CONSENT, reads=True)

    def test_paired_key_and_consent_upload_then_respect_the_slot_then_heartbeat_signed_by_the_stored_key(self):
        self.allow()
        self.pair()
        store = self.app.pairing_key_store = CountingStore(SEED)
        self.hub.answers = [upload_ok(), heartbeat_ok()]
        first = producer.tick(self.home, self.library, key_store=store)
        self.assertEqual((first["state"], self.hub.paths()), ("sharing", [gate.UPLOAD_PATH]))
        self.clock.advance(producer.SLOT_MS - 1)
        inside = self.app.request("guild_sharing_tick", {})
        self.assertEqual((inside["state"], len(self.hub.calls)), ("sharing", 1))
        self.clock.advance(1)
        later = self.app.request("guild_sharing_tick", {})
        self.assertEqual((later["state"], self.hub.paths()), ("sharing", [gate.UPLOAD_PATH, gate.HEARTBEAT_PATH]))
        for request in self.hub.calls:
            self.assertTrue(request.url.startswith(ORIGIN))
            self.assertTrue(signature_valid(request, seed=SEED, guild=GUILD))
            self.assertEqual(dict(request.headers)["Kitguide-Device"], DEVICE)
        for value in (first, inside, later, producer.status(self.home, key_store=store),
                      self.app.request("guild_sharing_status", {})):
            self.assertEqual(value["state"], "sharing")
            self.assertEqual(self.leaks(value), [])
        self.assertEqual((store.writes, store.deletes, store.seed), (0, 0, SEED))


class Provider(Fixture):
    def test_credential_is_read_per_call_so_forget_or_a_key_change_is_seen_at_once(self):
        self.pair()
        store = FakeStore(SEED)
        g = producer.default_gate(self.home, key_store=store)
        self.assertEqual((g.identity(), g.device_id()), (f"{GUILD}:{DEVICE}", DEVICE))
        store.seed = OTHER_SEED
        self.assertEqual(g.device_id(), signing.device_id_for(ed25519.public_key(OTHER_SEED)))
        pairing_state.clear_pairing(self.home)
        self.assertEqual((g.identity(), g.device_id()), (None, None))
        self.assertEqual((store.writes, store.deletes), (0, 0))

    def test_key_store_none_is_device_keys_default_store(self):
        self.pair()
        store = CountingStore(SEED)
        with patch.object(device_key, "CredentialManagerStore", lambda: store):
            self.assertEqual(producer.default_gate(self.home).device_id(), DEVICE)
        self.assertEqual((store.reads > 0, store.writes, store.deletes), (True, 0, 0))

    def test_status_and_tick_call_default_gate_positionally_without_a_key_store(self):
        calls = []

        def recorder(*args, **kwargs):
            calls.append((args, kwargs))
            return gate.Gate(args[0])
        store = FakeStore(SEED)
        with patch.object(producer, "default_gate", recorder):
            producer.status(self.home)
            producer.tick(self.home, self.library)
            producer.status(self.home, key_store=store)
            producer.tick(self.home, self.library, key_store=store)
            producer.status(self.home, gate=gate.Gate(self.home), key_store=store)
            producer.tick(self.home, self.library, gate=gate.Gate(self.home), key_store=store)
            self.app.request("guild_sharing_status", {})  # the bridge's default pairing_key_store is None
        plain, keyed = ((self.home,), {}), ((self.home,), {"key_store": store})
        self.assertEqual(calls, [plain, plain, keyed, keyed, plain])
        self.assertEqual(self.hub.calls, [])


if __name__ == "__main__":
    unittest.main()
