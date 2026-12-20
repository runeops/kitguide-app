"""This App install's guild device key: an Ed25519 seed in one Windows Credential Manager credential (LOCAL_MACHINE,
never roams). Off Windows the store is unavailable, never a file; this module touches no file. Callers get a signature
or a DeviceIdentity (base64url public key, hub device id), never the seed. Dark: nothing calls it yet (D-036 opt-in)."""

import ctypes
from collections import namedtuple
import secrets
import sys
import threading

from . import ed25519, signing

CREDENTIAL_NAME = "Kitguide guild device key"
CRED_TYPE_GENERIC = 1
CRED_PERSIST_LOCAL_MACHINE = 2
ERROR_NOT_FOUND = 1168
SEED_BYTES = 32
_CORRUPT = "The stored device key is corrupt."
DeviceIdentity = namedtuple("DeviceIdentity", "public_key device_id")
_LIFECYCLE = threading.Lock()  # ensure/rotate/delete: check-then-write is atomic in this process


class DeviceKeyError(Exception):
    """A device key problem: fixed text (plus only the code of a Win32 failure), never key material."""


class DeviceKeyUnavailable(DeviceKeyError):
    """Windows Credential Manager is not available here."""


class DeviceKeyMissing(DeviceKeyError):
    """No device key is stored."""


class DeviceKeyStoreError(DeviceKeyError):
    """A Credential Manager call failed, or the stored key is corrupt."""


class CorruptDeviceKeyError(DeviceKeyStoreError):
    """The stored key is corrupt: never silently replaced; only an explicit, confirmed delete_key clears it."""


class FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", ctypes.c_uint32), ("dwHighDateTime", ctypes.c_uint32)]


class CREDENTIALW(ctypes.Structure):
    _fields_ = [("Flags", ctypes.c_uint32), ("Type", ctypes.c_uint32), ("TargetName", ctypes.c_wchar_p),
                ("Comment", ctypes.c_wchar_p), ("LastWritten", FILETIME), ("CredentialBlobSize", ctypes.c_uint32),
                ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)), ("Persist", ctypes.c_uint32),
                ("AttributeCount", ctypes.c_uint32), ("Attributes", ctypes.c_void_p),
                ("TargetAlias", ctypes.c_wchar_p), ("UserName", ctypes.c_wchar_p)]


class CredentialManagerStore:
    """The seed as one generic credential. advapi32 loads on first use; off Windows every call is unavailable."""
    def __init__(self, name=CREDENTIAL_NAME):
        self._name, self._api = name, None

    def _call(self, operation, *args):
        """Run one Cred*W call: True on success, False on ERROR_NOT_FOUND, else a DeviceKeyStoreError."""
        if self._api is None:
            if sys.platform != "win32":
                raise DeviceKeyUnavailable("Windows Credential Manager is not available on this system.")
            self._api = api = ctypes.WinDLL("advapi32", use_last_error=True)
            dword, credential = ctypes.c_uint32, ctypes.POINTER(CREDENTIALW)
            api.CredWriteW.argtypes = [credential, dword]
            api.CredReadW.argtypes = [ctypes.c_wchar_p, dword, dword, ctypes.POINTER(credential)]
            api.CredDeleteW.argtypes = [ctypes.c_wchar_p, dword, dword]
            api.CredFree.argtypes = [ctypes.c_void_p]
            api.CredWriteW.restype = api.CredReadW.restype = api.CredDeleteW.restype = ctypes.c_int
            api.CredFree.restype = None
        if getattr(self._api, operation)(*args):
            return True
        code = ctypes.get_last_error()  # read at once, before any other call
        if code == ERROR_NOT_FOUND and operation != "CredWriteW":
            return False
        raise DeviceKeyStoreError(f"{operation} failed (Windows error {int(code)}).")

    def _read(self):  # private, like every seed read: no public function or method returns the seed
        out = ctypes.POINTER(CREDENTIALW)()
        if not self._call("CredReadW", self._name, CRED_TYPE_GENERIC, 0, ctypes.byref(out)):
            return None
        try:
            if not out or out.contents.CredentialBlobSize != SEED_BYTES or not out.contents.CredentialBlob:
                raise CorruptDeviceKeyError(_CORRUPT)
            return ctypes.string_at(out.contents.CredentialBlob, SEED_BYTES)  # a new bytes copy, made before CredFree
        finally:
            self._api.CredFree(ctypes.cast(out, ctypes.c_void_p))

    def write(self, seed):
        if type(seed) is not bytes or len(seed) != SEED_BYTES:
            raise DeviceKeyStoreError("A device key is 32 bytes.")
        blob = (ctypes.c_ubyte * SEED_BYTES).from_buffer_copy(seed)  # kept alive across the call
        credential = CREDENTIALW(Type=CRED_TYPE_GENERIC, TargetName=self._name, CredentialBlobSize=SEED_BYTES,
                                 CredentialBlob=ctypes.cast(blob, ctypes.POINTER(ctypes.c_ubyte)),
                                 Persist=CRED_PERSIST_LOCAL_MACHINE)
        self._call("CredWriteW", ctypes.byref(credential), 0)

    def delete(self):
        return self._call("CredDeleteW", self._name, CRED_TYPE_GENERIC, 0)


def _store(store):
    return CredentialManagerStore() if store is None else store


def _read_seed(store):
    seed = _store(store)._read()
    if seed is not None and (type(seed) is not bytes or len(seed) != SEED_BYTES):
        raise CorruptDeviceKeyError(_CORRUPT)
    return seed


def _identity(seed):
    public = ed25519.public_key(seed)
    return DeviceIdentity(signing.b64url(public), signing.device_id_for(public))


def _write_new(store):
    seed = secrets.token_bytes(SEED_BYTES)
    store.write(seed)
    return _identity(seed)


def public_identity(*, store=None):
    """The stored key's identity, or None. Never creates a key."""
    seed = _read_seed(store)
    return None if seed is None else _identity(seed)


def ensure_key(*, store=None):
    """The stored key's identity, or a new key stored now. Never overwrites a stored (or corrupt) key."""
    with _LIFECYCLE:  # no second caller can read "none" between this read and this write
        seed = _read_seed(store := _store(store))
        return _write_new(store) if seed is None else _identity(seed)


def rotate_key(*, store=None):
    """Store a fresh key, replacing a valid stored one (or none), and return its identity. A corrupt key is refused."""
    with _LIFECYCLE:
        _read_seed(store := _store(store))  # fail closed: a corrupt stored key is never silently replaced
        return _write_new(store)


def sign(message, *, store=None):
    """The 64-byte Ed25519 signature of `message` with the stored key."""
    if type(message) is not bytes:
        raise TypeError("A message to sign is bytes.")
    seed = _read_seed(store)
    if seed is None:
        raise DeviceKeyMissing("No device key is stored.")
    return ed25519.sign(seed, message)


def delete_key(*, store=None):
    """Remove the stored key: True if one was removed, False if none was stored (idempotent)."""
    with _LIFECYCLE:
        return bool(_store(store).delete())
