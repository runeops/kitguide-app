"""KG-SIG-V1 request signing for the hub (runeops/kitguide-hub docs/device-auth.md, "Signed requests").

canonical_string and device_id_for match the hub's src/auth/device-key.ts canonicalString and deviceIdFor exactly.
The signature is Ed25519 over the UTF-8 canonical string, base64url without padding.

A device credential is a public key, a guild id and a sign(message) callable. The private key stays behind that
callable: DeviceCredential never holds it as data, and its repr names only the device id. The default provider,
no_credential, returns None (not paired). Pairing and Windows Credential Manager storage are a later slice.
"""
from __future__ import annotations

import base64
import hashlib
import re

SIG_VERSION = "KG-SIG-V1"
DEVICE_ID_DOMAIN = b"kitguide-hub/device-id/v1\x00"
HEADER_GUILD = "Kitguide-Guild"
HEADER_DEVICE = "Kitguide-Device"
HEADER_TIMESTAMP = "Kitguide-Timestamp"
HEADER_SIGNATURE = "Kitguide-Signature"
_ID = re.compile(r"[0-9a-f]{32}\Z")
_TIMESTAMP = re.compile(r"[1-9][0-9]{12}\Z")


def b64url(data: bytes) -> str:
    """base64url without padding."""
    return base64.urlsafe_b64encode(bytes(data)).decode("ascii").rstrip("=")


def body_sha256_hex(body: bytes) -> str:
    """Lowercase hex SHA-256 of the exact body bytes (of b"" when there is no body)."""
    return hashlib.sha256(bytes(body)).hexdigest()


def device_id_for(public_key: bytes) -> str:
    """Lowercase hex of the first 16 bytes of SHA-256("kitguide-hub/device-id/v1\\0" || raw public key)."""
    if type(public_key) is not bytes or len(public_key) != 32:
        raise ValueError("A device public key is 32 raw bytes.")
    return hashlib.sha256(DEVICE_ID_DOMAIN + public_key).digest()[:16].hex()


def timestamp_text(ms) -> str:
    """The Kitguide-Timestamp value: epoch milliseconds as exactly 13 decimal digits."""
    if type(ms) is not int:
        raise ValueError("A signed timestamp is an integer number of milliseconds.")
    text = str(ms)
    if not _TIMESTAMP.match(text):
        raise ValueError("A signed timestamp is 13 decimal digits.")
    return text


def canonical_string(method, path, timestamp, guild_id, device_id, body_sha256) -> str:
    """The seven KG-SIG-V1 lines joined by "\\n", with no trailing newline."""
    return "\n".join([SIG_VERSION, method, path, timestamp_text(timestamp), guild_id, device_id, body_sha256])


class DeviceCredential:
    """A paired device: its public key, its guild, and a way to sign. Never the private key itself."""

    __slots__ = ("_public_key", "_guild_id", "_device_id", "_sign")

    def __init__(self, public_key: bytes, guild_id: str, sign):
        if type(guild_id) is not str or not _ID.match(guild_id):
            raise ValueError("A guild id is 32 lowercase hex characters.")
        if not callable(sign):
            raise TypeError("A device credential needs a sign(message) callable.")
        self._device_id = device_id_for(public_key)
        self._public_key = public_key
        self._guild_id = guild_id
        self._sign = sign

    @property
    def public_key(self) -> bytes:
        return self._public_key

    @property
    def guild_id(self) -> str:
        return self._guild_id

    @property
    def device_id(self) -> str:
        return self._device_id

    def sign(self, message: bytes) -> bytes:
        signature = self._sign(bytes(message))
        if type(signature) is not bytes or len(signature) != 64:
            raise ValueError("The device signer returned a malformed signature.")
        return signature

    def __repr__(self):
        return f"DeviceCredential(device_id={self._device_id!r})"

    __str__ = __repr__

    def __reduce__(self):
        raise TypeError("A device credential is never serialized.")


def no_credential():
    """The default credential provider: this App install is not paired with a hub."""
    return None


def signed_headers(credential: DeviceCredential, method: str, path: str, timestamp_ms: int, body: bytes) -> dict:
    """The four signing headers for one request."""
    message = canonical_string(method, path, timestamp_ms, credential.guild_id, credential.device_id,
                               body_sha256_hex(body))
    return {HEADER_GUILD: credential.guild_id, HEADER_DEVICE: credential.device_id,
            HEADER_TIMESTAMP: timestamp_text(timestamp_ms),
            HEADER_SIGNATURE: b64url(credential.sign(message.encode("utf-8")))}
