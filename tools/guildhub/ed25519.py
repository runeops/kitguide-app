"""Minimal Ed25519 (RFC 8032, section 5.1) in the standard library: public key derivation, signing, and verify.

The frozen engine has no crypto library and takes no new dependency, so this is a direct port of the RFC's
reference arithmetic over edwards25519 in extended coordinates, with hashlib's SHA-512. It is pinned by RFC 8032
section 7.1 TEST 1-3 and a cross-implementation fixture (tests/test_kg_producer_signing.py).

The 32-byte seed is the private key. It is only ever an argument: this module never stores, logs or returns it.
Python integers are not constant time; signing happens on the member's own PC over requests the App itself builds,
so the timing of a few signatures per 15 minutes is the accepted exposure. Verify exists for tests and checks.
"""
from __future__ import annotations

import hashlib

_P = 2 ** 255 - 19
_L = 2 ** 252 + 27742317777372353535851937790883648493
_D = -121665 * pow(121666, _P - 2, _P) % _P
_SQRT_M1 = pow(2, (_P - 1) // 4, _P)


def _sha512_int(*parts):
    return int.from_bytes(hashlib.sha512(b"".join(parts)).digest(), "little")


def _add(p, q):
    """Point addition in extended coordinates (X, Y, Z, T), x = X/Z, y = Y/Z, x*y = T/Z (RFC 8032 5.1.4)."""
    a = (p[1] - p[0]) * (q[1] - q[0]) % _P
    b = (p[1] + p[0]) * (q[1] + q[0]) % _P
    c = 2 * p[3] * q[3] * _D % _P
    d = 2 * p[2] * q[2] % _P
    e, f, g, h = b - a, d - c, d + c, b + a
    return (e * f % _P, g * h % _P, f * g % _P, e * h % _P)


def _multiply(scalar, point):
    result = (0, 1, 1, 0)  # the neutral element
    while scalar:
        if scalar & 1:
            result = _add(result, point)
        point = _add(point, point)
        scalar >>= 1
    return result


def _equal(p, q):
    return (p[0] * q[2] - q[0] * p[2]) % _P == 0 and (p[1] * q[2] - q[1] * p[2]) % _P == 0


def _recover_x(y, sign):
    if y >= _P:
        return None
    x2 = (y * y - 1) * pow(_D * y * y + 1, _P - 2, _P) % _P
    if x2 == 0:
        return None if sign else 0
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x - x2) % _P:
        x = x * _SQRT_M1 % _P
    if (x * x - x2) % _P:
        return None
    if (x & 1) != sign:
        x = _P - x
    return x


_GY = 4 * pow(5, _P - 2, _P) % _P
_GX = _recover_x(_GY, 0)
_G = (_GX, _GY, 1, _GX * _GY % _P)


def _encode(point):
    z_inverse = pow(point[2], _P - 2, _P)
    x, y = point[0] * z_inverse % _P, point[1] * z_inverse % _P
    return (y | ((x & 1) << 255)).to_bytes(32, "little")


def _decode(data):
    if len(data) != 32:
        return None
    y = int.from_bytes(data, "little")
    sign = y >> 255
    y &= (1 << 255) - 1
    x = _recover_x(y, sign)
    if x is None:
        return None
    return (x, y, 1, x * y % _P)


def _expand(seed):
    if type(seed) is not bytes:
        raise TypeError("An Ed25519 seed is 32 bytes.")
    if len(seed) != 32:
        raise ValueError("An Ed25519 seed is 32 bytes.")
    digest = hashlib.sha512(seed).digest()
    scalar = int.from_bytes(digest[:32], "little")
    scalar &= (1 << 254) - 8
    scalar |= 1 << 254
    return scalar, digest[32:]


def public_key(seed: bytes) -> bytes:
    """The raw 32-byte public key for a 32-byte seed."""
    scalar, _ = _expand(seed)
    return _encode(_multiply(scalar, _G))


def sign(seed: bytes, message: bytes) -> bytes:
    """The 64-byte Ed25519 signature of `message` (RFC 8032 5.1.6)."""
    scalar, prefix = _expand(seed)
    message = bytes(message)
    public = _encode(_multiply(scalar, _G))
    r = _sha512_int(prefix, message) % _L
    big_r = _encode(_multiply(r, _G))
    k = _sha512_int(big_r, public, message) % _L
    s = (r + k * scalar) % _L
    return big_r + s.to_bytes(32, "little")


def verify(public: bytes, message: bytes, signature: bytes) -> bool:
    """RFC 8032 5.1.7. Any malformed key or signature is a plain False."""
    if not isinstance(public, bytes) or not isinstance(signature, bytes) or len(public) != 32 or len(signature) != 64:
        return False
    point_a, point_r = _decode(public), _decode(signature[:32])
    s = int.from_bytes(signature[32:], "little")
    if point_a is None or point_r is None or s >= _L:
        return False
    k = _sha512_int(signature[:32], public, bytes(message)) % _L
    return _equal(_multiply(s, _G), _add(point_r, _multiply(k, point_a)))
