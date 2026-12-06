"""Test-only helpers for the KG-producer-on-a tests (not a test module itself).

Nothing here talks to a hub. FakeHub is a recording transport: it keeps every request the Gate hands it and
answers from a scripted list. The signing keys are synthetic: SEED is the bytes 0x01..0x20 and OTHER_SEED the
bytes 0x21..0x40. They are never real keys, and no file under tools/ holds a seed (test_kg_producer_boundary).
"""
import base64
import json
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from guildhub import consent, ed25519, gate, signing  # noqa: E402

SEED = bytes(range(1, 33))
OTHER_SEED = bytes(range(33, 65))
GUILD = "0f1e2d3c4b5a69788796a5b4c3d2e1f0"
OTHER_GUILD = "a1b2c3d4e5f60718293a4b5c6d7e8f90"
ORIGIN = "https://hub.example.invalid"
ALLOW = frozenset({ORIGIN})
T0 = 1_800_000_000_000  # epoch ms, 13 digits
EMPTY_SHA256 = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"


def credential(seed=SEED, guild=GUILD):
    """A device credential whose private key stays inside the signing closure (as the provider interface wants)."""
    return signing.DeviceCredential(ed25519.public_key(seed), guild, lambda message: ed25519.sign(seed, message))


def secret_spellings(seed=SEED):
    """Every way a seed could leak into text: hex (both cases), base64, base64url, and the raw bytes' repr."""
    return [seed.hex(), seed.hex().upper(), base64.b64encode(seed).decode(), base64.urlsafe_b64encode(seed).decode().rstrip("="),
            repr(seed)[2:-1]]


class Clock:
    """A settable millisecond clock."""

    def __init__(self, value=T0):
        self.value = value

    def __call__(self):
        return self.value

    def advance(self, ms):
        self.value += ms


def reply(status, body=None, headers=None, raw=None):
    data = raw if raw is not None else (b"" if body is None else json.dumps(body).encode("utf-8"))
    return gate.TransportResponse(status, {k.lower(): v for k, v in (headers or {}).items()}, data)


def upload_ok(received_at=T0, expires_at=T0 + 30 * 86_400_000, results=("stored",)):
    """An upload 200. `results` is each section's result ("stored", or "kept_newer": the hub kept a newer copy)."""
    return reply(200, {"ok": True, "received_at": received_at,
                       "sections": [{"kind": "addons.inventory", "result": result, "expires_at": expires_at}
                                    for result in results]})


def heartbeat_ok(slot_taken=True):
    return reply(200, {"ok": True, "slot_taken": slot_taken})


def refusal(status, code, headers=None, **extra):
    return reply(status, {"ok": False, "error": code, **extra}, headers)


class FakeHub:
    """A recording transport. Each call takes the next scripted answer (a response or an exception to raise)."""

    def __init__(self, *answers, on_call=None):
        self.calls = []
        self.answers = list(answers)
        self.on_call = on_call

    def __call__(self, request):
        self.calls.append(request)
        if self.on_call:
            self.on_call(request)
        answer = self.answers.pop(0) if self.answers else heartbeat_ok()
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def paths(self):
        return [request.url[len(ORIGIN):] for request in self.calls]


def header(request, name):
    return dict(request.headers)[name]


def signature_valid(request, seed=SEED, guild=GUILD):
    """Rebuilds KG-SIG-V1 from what was sent and checks the signature against the seed's public key."""
    headers = dict(request.headers)
    path = request.url[len(ORIGIN):]
    message = "\n".join(["KG-SIG-V1", request.method, path, headers["Kitguide-Timestamp"], guild,
                         headers["Kitguide-Device"], signing.body_sha256_hex(request.body)])
    sig = base64.urlsafe_b64decode(headers["Kitguide-Signature"] + "==")
    return ed25519.verify(ed25519.public_key(seed), message.encode("utf-8"), sig)


def make_gate(home, hub, *, clock=None, cred="default", allowlist=ALLOW, origin=None, lock_wait=None):
    """A Gate on the fake hub. lock_wait (seconds) shortens the wait for the home's lock; None is the default."""
    cred = credential() if cred == "default" else cred
    extra = {} if lock_wait is None else {"lock_wait": lock_wait}
    return gate.Gate(home, allowlist=allowlist, origin=origin, transport=hub, credentials=lambda: cred,
                     clock=clock or Clock(), **extra)


def grant(home, **versions):
    consent.write_grant_record(home, **versions)


def temp_home(case):
    folder = tempfile.TemporaryDirectory(prefix="kg-poa-")
    case.addCleanup(folder.cleanup)
    home = Path(folder.name) / "app-data"
    home.mkdir()
    return home
