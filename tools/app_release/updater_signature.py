"""Check a Tauri updater signature offline (updater spike, unified rollout #1).

The Tauri updater (tauri-plugin-updater, through minisign-verify with legacy signatures allowed) checks a minisign
signature against the public key the App pins. This module repeats that check with the standard library, so the
release owner can confirm an offline signature before publishing. It mirrors the plugin's check; it does not
replace it. It only ever takes a PUBLIC key and a signature: it never reads a private key, a password or a
setting, and it never installs, runs or downloads anything.

Formats (each file is base64 of the text shown):
- public key: "untrusted comment: ..." / base64 of b"Ed" + 8-byte key id + 32-byte Ed25519 key
- signature:  "untrusted comment: ..." / base64 of algorithm + key id + 64-byte signature /
              "trusted comment: ..." / base64 of the 64-byte signature over signature + trusted comment text.
  Algorithm b"ED" signs BLAKE2b-512 of the file (what the Tauri CLI makes); legacy b"Ed" signs the file bytes.

Usage: python tools/app_release/updater_signature.py verify --public-key-file <file.pub>
       --signature-file <file.sig> <artifact>
Prints one line and exits 0 (verifies), 1 (does not verify) or 2 (usage error or a file can't be read).
"""
from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
from pathlib import Path
import sys
from typing import NamedTuple

_TOOLS = str(Path(__file__).resolve().parents[1])
if _TOOLS not in sys.path:  # run as a script; tests and other tools already have tools/ on the path
    sys.path.insert(0, _TOOLS)
from guildhub import ed25519  # noqa: E402

UNTRUSTED, TRUSTED = "untrusted comment: ", "trusted comment: "
USAGE = "Usage: updater_signature.py verify --public-key-file <file.pub> --signature-file <file.sig> <artifact>"
REASONS = {
    "ok": "the signature verifies",
    "malformed_public_key": "the public key file isn't a Tauri updater public key",
    "malformed_signature": "the signature file isn't a Tauri updater signature",
    "unknown_algorithm": "the signature uses an algorithm the updater doesn't accept",
    "key_id_mismatch": "the signature was made with a different key, not updater key {key}",
    "bad_signature": "the artifact doesn't match the signature",
    "bad_trusted_comment_signature": "the signature's trusted comment was changed after signing",
}


class Result(NamedTuple):
    ok: bool
    reason: str  # one of REASONS
    key_id: str = ""  # the updater key's id as minisign prints it, once the public key parsed


def _lines(value, count):
    """Base64 text holding exactly `count` lines of UTF-8 (one trailing newline, CRLF allowed), or None."""
    if not isinstance(value, str):
        return None
    try:
        text = base64.b64decode(value, validate=True).decode("utf-8")
    except ValueError:  # binascii.Error, UnicodeDecodeError and non-ASCII input are all ValueError
        return None
    lines = [line[:-1] if line.endswith("\r") else line for line in text.split("\n")]
    if lines[-1] == "":
        lines.pop()
    return lines if len(lines) == count else None


def _blob(line, size):
    try:
        raw = base64.b64decode(line, validate=True)
    except (binascii.Error, ValueError):
        return None
    return raw if len(raw) == size else None


def verify(data: bytes, signature_b64: str, public_key_b64: str) -> Result:
    """Check `data` against a Tauri signature and updater public key. Malformed input is a reason, never raised."""
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError("data is the artifact's bytes.")
    key_lines = _lines(public_key_b64, 2)
    key = key_lines and key_lines[0].startswith(UNTRUSTED) and _blob(key_lines[1], 42)
    if not key or key[:2] != b"Ed":
        return Result(False, "malformed_public_key")
    key_id, public = key[2:10][::-1].hex().upper(), key[10:]
    sig_lines = _lines(signature_b64, 4)
    if not sig_lines or not sig_lines[0].startswith(UNTRUSTED) or not sig_lines[2].startswith(TRUSTED):
        return Result(False, "malformed_signature", key_id)
    sig, global_sig = _blob(sig_lines[1], 74), _blob(sig_lines[3], 64)
    if not sig or not global_sig:
        return Result(False, "malformed_signature", key_id)
    if sig[:2] not in (b"ED", b"Ed"):
        return Result(False, "unknown_algorithm", key_id)
    if sig[2:10] != key[2:10]:
        return Result(False, "key_id_mismatch", key_id)
    data = bytes(data)
    message = hashlib.blake2b(data, digest_size=64).digest() if sig[:2] == b"ED" else data
    if not ed25519.verify(public, message, sig[10:]):
        return Result(False, "bad_signature", key_id)
    if not ed25519.verify(public, sig[10:] + sig_lines[2][len(TRUSTED):].encode("utf-8"), global_sig):
        return Result(False, "bad_trusted_comment_signature", key_id)
    return Result(True, "ok", key_id)


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, USAGE + "\n")


def main(argv=None) -> int:
    parser = _Parser(prog="updater_signature.py", description="Check a Tauri updater signature offline.")
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("verify", help="check one artifact against its .sig and the updater .pub")
    check.add_argument("--public-key-file", required=True)
    check.add_argument("--signature-file", required=True)
    check.add_argument("artifact")
    args = parser.parse_args(argv)
    contents = []
    for label, path in (("the public key file", args.public_key_file), ("the signature file", args.signature_file),
                        ("the artifact", args.artifact)):
        try:
            with open(path, "rb") as handle:
                contents.append(handle.read())
        except OSError:
            print(f"Couldn't read {label} {path}. Nothing was verified. Check the path and try again.", file=sys.stderr)
            return 2
    public_key, signature, data = contents
    result = verify(data, signature.decode("ascii", "replace").strip(), public_key.decode("ascii", "replace").strip())
    if result.ok:
        print(f"OK: signature verifies with updater key {result.key_id}.")
        return 0
    print(f"FAILED: {REASONS[result.reason].format(key=result.key_id)}.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
