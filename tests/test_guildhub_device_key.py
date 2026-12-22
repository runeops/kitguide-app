"""APP-guild-device-key-v1: the guild device key store (dark). Unit tests use a fake store and a fake advapi32; the
Windows-only round trip uses a throwaway credential name, always deleted. The real name is never touched."""
import ast
import base64
import ctypes
import os
import re
import secrets
import sys
import threading
import time
import unittest
from unittest.mock import patch

from kg_producer_support import ROOT, SEED, secret_spellings

from guildhub import device_key as DK, ed25519, signing

SOURCE = (ROOT / "tools" / "guildhub" / "device_key.py").read_text(encoding="utf-8")


def raw(identity):
    return base64.urlsafe_b64decode(identity.public_key + "=")


class FakeStore:
    def __init__(self, seed=None):
        self.seed, self.writes, self._read = seed, 0, lambda: self.seed
    def write(self, seed):
        self.seed, self.writes = seed, self.writes + 1
    def delete(self):
        found, self.seed = self.seed is not None, None
        return found


class FakeAdvapi:
    """advapi32 stand-in: one credential slot, a forced error code (fail), and a CredFree count."""
    def __init__(self):
        self.seed, self.null, self.fail, self.error, self.freed, self.written = None, False, 0, 0, 0, None
        self.CredWriteW = lambda ref, flags: self._done(self._write, ref._obj)
        self.CredReadW = lambda name, kind, flags, ref: self._done(self._read, ref._obj)
        self.CredDeleteW = lambda name, kind, flags: self._done(self._delete)
        self.CredFree = lambda pointer: setattr(self, "freed", self.freed + 1)
    def _done(self, action, *args):
        ok = not self.fail and action(*args)
        self.error = self.fail or (0 if ok else DK.ERROR_NOT_FOUND)
        return int(ok)
    def _write(self, cred):
        self.written, self.seed = (cred.TargetName, cred.Persist), bytes(cred.CredentialBlob[:cred.CredentialBlobSize])
        return cred.Type == DK.CRED_TYPE_GENERIC
    def _read(self, out):
        if self.seed is not None:
            self.buffer = (ctypes.c_ubyte * 64)(*self.seed)
            pointer = None if self.null else ctypes.cast(self.buffer, ctypes.POINTER(ctypes.c_ubyte))
            out.contents = self.cred = DK.CREDENTIALW(CredentialBlobSize=len(self.seed), CredentialBlob=pointer)
        return self.seed is not None
    _delete = FakeStore.delete  # the same one-slot semantics


class DeviceKey(unittest.TestCase):
    def test_ensure_creates_once_rotate_replaces_and_the_identity_is_public_only(self):
        store = FakeStore()
        self.assertEqual((DK.public_identity(store=store), store.writes), (None, 0))  # never creates
        first = DK.ensure_key(store=store)
        self.assertEqual((len(store.seed), store.writes), (32, 1))
        self.assertEqual((DK.public_identity(store=store), DK.ensure_key(store=store), store.writes), (first, first, 1))
        old, store = DK.public_identity(store=FakeStore(SEED)), FakeStore(SEED)
        self.assertRegex(" ".join(old), r"\A[A-Za-z0-9_-]{43} [0-9a-f]{32}\Z")  # exactly these two public fields
        self.assertEqual((raw(old), old.device_id), (ed25519.public_key(SEED), signing.device_id_for(raw(old))))
        new = DK.rotate_key(store=store)
        self.assertTrue(store.seed != SEED and new.public_key != old.public_key and new.device_id != old.device_id)
        self.assertEqual(DK.public_identity(store=store), new)
        self.assertEqual(DK.rotate_key(store=(empty := FakeStore())), DK.public_identity(store=empty))  # none stored

    def test_sign_verifies_and_delete_is_idempotent(self):
        store = FakeStore(SEED)
        signature = DK.sign(b"KG-SIG-V1 test", store=store)
        self.assertEqual(len(signature), 64)
        self.assertTrue(ed25519.verify(raw(DK.ensure_key(store=store)), b"KG-SIG-V1 test", signature))
        for message in ("text", bytearray(b"x"), memoryview(b"x"), None):
            self.assertRaises(TypeError, DK.sign, message, store=store)
        self.assertEqual((DK.delete_key(store=store), DK.delete_key(store=store)), (True, False))
        self.assertIsNone(DK.public_identity(store=store))
        self.assertRaises(DK.DeviceKeyMissing, DK.sign, b"x", store=store)

    def test_lifecycle_is_atomic_in_process(self):
        store, results = FakeStore(), []
        store._read = lambda: (store.seed, time.sleep(0.1))[0]  # a slow read: unguarded, both callers see no key
        threads = [threading.Thread(target=lambda: results.append(DK.ensure_key(store=store))) for _ in range(2)]
        for step in (threading.Thread.start, threading.Thread.join):
            list(map(step, threads))
        self.assertEqual((store.writes, results), (1, [DK.public_identity(store=store)] * 2))  # one key, both match
        for call in (DK.ensure_key, DK.rotate_key, DK.delete_key):
            with DK._LIFECYCLE:
                (thread := threading.Thread(target=call, kwargs={"store": store})).start()
                thread.join(0.05)
                self.assertTrue(thread.is_alive())  # waits for the lifecycle lock
            thread.join()

    def test_a_corrupt_blob_is_refused_and_never_replaced(self):
        for blob in (SEED[:31], SEED + b"\0", b"", bytearray(SEED), "x" * 32):
            store = FakeStore(blob)
            for call in (DK.public_identity, DK.ensure_key, DK.rotate_key, lambda store: DK.sign(b"x", store=store)):
                with self.subTest(blob=len(blob)), self.assertRaises(DK.DeviceKeyStoreError):
                    call(store=store)
            self.assertEqual((store.seed, store.writes, DK.delete_key(store=store)), (blob, 0, True))  # only delete

    def test_off_windows_every_call_is_unavailable_no_file_io_and_the_seed_never_leaks(self):
        texts = [repr(DK.public_identity(store=FakeStore(SEED))), str(DK.ensure_key(store=FakeStore(SEED)))]
        self.assertEqual([n for n in dir(DK.CredentialManagerStore) if n[0] != "_"], ["delete", "write"])
        seeds, store = [SEED], FakeStore(SEED)  # no public function or method returns a seed
        for call in (DK.public_identity, DK.ensure_key, lambda store: DK.sign(b"x", store=store), DK.rotate_key,
                     DK.public_identity, DK.ensure_key, DK.delete_key, DK.rotate_key):
            texts.append(repr(call(store=store)))
            seeds.append(store.seed)
        store = DK.CredentialManagerStore("Kitguide guild device key test off-windows")
        calls = [(DK.DeviceKeyUnavailable, call) for call in (DK.ensure_key, DK.public_identity, DK.rotate_key,
                 DK.delete_key, lambda: DK.sign(SEED), store._read, store.delete, lambda: store.write(SEED))]
        calls += [(DK.DeviceKeyMissing, lambda: DK.sign(b"x", store=FakeStore())),
                  (DK.DeviceKeyStoreError, lambda: DK.public_identity(store=FakeStore(SEED[:31]))),
                  (DK.DeviceKeyStoreError, lambda: DK.ensure_key(store=FakeStore(SEED + b"!")))]
        with patch.object(sys, "platform", "linux"):
            for error, call in calls:
                with self.assertRaises(error) as caught:
                    call()
                texts += [str(caught.exception), repr(caught.exception)]
        for banned in "open( pathlib tempfile json os. io. shutil windll print( logging warnings ENTERPRISE".split():
            self.assertNotIn(banned, SOURCE)
        for text in texts:
            for spelling in sum((secret_spellings(s) for s in seeds if s), secret_spellings(SEED[:31])):
                self.assertNotIn(spelling.lower(), text.lower())

    def test_constants_lazy_load_layout_cred_free_in_finally_and_dark(self):
        self.assertEqual(DK.CREDENTIAL_NAME, "Kitguide guild device key")
        self.assertEqual((DK.CRED_TYPE_GENERIC, DK.CRED_PERSIST_LOCAL_MACHINE, DK.ERROR_NOT_FOUND), (1, 2, 1168))
        self.assertEqual(re.findall(r"\S*WinDLL[^)]*\)", SOURCE), ['ctypes.WinDLL("advapi32", use_last_error=True)'])
        if ctypes.sizeof(ctypes.c_void_p) == 8:
            self.assertEqual((ctypes.sizeof(DK.FILETIME), ctypes.sizeof(DK.CREDENTIALW)), (8, 80))
            names = "TargetName LastWritten CredentialBlobSize CredentialBlob Persist Attributes UserName".split()
            self.assertEqual([getattr(DK.CREDENTIALW, n).offset for n in names], [8, 24, 32, 40, 48, 56, 72])
        read = next(f for f in ast.walk(ast.parse(SOURCE))
                    if getattr(f, "name", "") == "_read" and "CredFree" in ast.dump(f))
        finals = [ast.dump(ast.Module(t.finalbody, [])) for t in ast.walk(read) if isinstance(t, ast.Try)]
        self.assertEqual([("CredFree" in f) for f in finals], [True])  # after every successful CredReadW
        users = [p.name for p in (ROOT / "tools").rglob("*.py") if "node_modules" not in p.parts and p.name !=
                 "device_key.py" and re.search(r"\bdevice_key\b", p.read_text(encoding="utf-8", errors="replace"))]
        # dark: the bridge's pairing actions, which no UI calls yet, and the producer, which stays dark while
        # gate.HUB_ORIGINS is empty (every Gate call refuses hub_not_configured before the key is read)
        self.assertEqual(sorted(users), ["desktop_bridge.py", "producer.py"])
        self.assertTrue(issubclass(DK.CorruptDeviceKeyError, DK.DeviceKeyStoreError))

    def test_the_store_against_a_fake_advapi32(self):
        api, name = FakeAdvapi(), "Kitguide guild device key test fake"
        load = lambda *a, **k: api if (a, k) == (("advapi32",), {"use_last_error": True}) else None  # noqa: E731
        with patch.object(sys, "platform", "win32"), patch.object(ctypes, "WinDLL", load, create=True), \
                patch.object(ctypes, "get_last_error", lambda: api.error, create=True):
            store = DK.CredentialManagerStore(name)
            self.assertIsNone(store._read())
            self.assertEqual((api.CredReadW.argtypes[3], api.CredFree.argtypes, api.CredFree.restype),
                             (ctypes.POINTER(ctypes.POINTER(DK.CREDENTIALW)), [ctypes.c_void_p], None))
            store.write(SEED)
            self.assertEqual((api.written, store._read(), api.freed), ((name, 2), SEED, 1))
            for api.seed, api.null in ((SEED[:31], False), (SEED + b"!", False), (SEED, True)):
                self.assertRaises(DK.DeviceKeyStoreError, store._read)
            api.fail = 5
            for call in (store._read, store.delete, lambda: store.write(SEED)):
                self.assertRaisesRegex(DK.DeviceKeyStoreError, r"\ACred\w+W failed \(Windows error 5\)\.\Z", call)
            api.fail = 0
            self.assertEqual((store.delete(), store.delete(), api.freed), (True, False, 4))


@unittest.skipUnless(sys.platform == "win32", "Windows Credential Manager")
class WindowsRoundTrip(unittest.TestCase):
    def test_round_trip_with_a_throwaway_credential(self):
        name = f"Kitguide guild device key test {os.getpid()}-{secrets.token_hex(6)}"
        store, fresh = DK.CredentialManagerStore(name), DK.CredentialManagerStore(name)  # fresh reads what persisted
        try:
            DK.delete_key(store=store)
            self.assertIsNone(DK.public_identity(store=store))
            first = DK.ensure_key(store=store)
            self.assertEqual((DK.public_identity(store=fresh), DK.ensure_key(store=store)), (first, first))
            self.assertTrue(ed25519.verify(raw(first), b"trip", DK.sign(b"trip", store=store)))
            rotated = DK.rotate_key(store=store)
            self.assertEqual((rotated != first, DK.public_identity(store=fresh)), (True, rotated))
            self.assertTrue(ed25519.verify(raw(rotated), b"trip", DK.sign(b"trip", store=store)))
            self.assertEqual((DK.delete_key(store=store), DK.delete_key(store=store)), (True, False))
            self.assertIsNone(DK.public_identity(store=fresh))
        finally:
            store.delete()  # False if already gone; any other failure is reported (chained), never swallowed


if __name__ == "__main__":
    unittest.main()
