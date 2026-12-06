"""KG-producer-on-a (A2): stdlib Ed25519 and the hub's KG-SIG-V1 signing, pinned byte for byte.

Ed25519 is checked against RFC 8032 section 7.1 TEST 1, TEST 2 and TEST 3 (seed, public key, message, signature),
and against a cross-implementation fixture. The fixture was produced once with Node's built-in crypto (node 24):
the synthetic seed 0x01..0x20 was wrapped as a PKCS8 DER private key (prefix 302e020100300506032b657004220420),
the public key was taken from crypto.createPublicKey(key).export({format: "der", type: "spki"}) (its last 32
bytes), the device id as the hub's deviceIdFor computes it (sha256 of "kitguide-hub/device-id/v1\\0" + public key,
first 16 bytes, hex), and the signature with crypto.sign(null, canonicalString, key) over the KG-SIG-V1 string
for POST /v1/heartbeat below. The values were pasted here as constants. The seed is synthetic, never a real key.

The canonical string and device id follow contract/device-key.ts canonicalString and deviceIdFor.
"""
import base64
import hashlib
import pickle
import unittest

from kg_producer_support import EMPTY_SHA256, GUILD, SEED, credential, secret_spellings

from guildhub import ed25519, signing

RFC8032 = [  # (seed, public key, message, signature), RFC 8032 section 7.1
    ("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60",
     "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a", "",
     "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"),
    ("4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb",
     "3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c", "72",
     "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00"),
    ("c5aa8df43f9f837bedb7442f31dcb7b166d38535076f094b85ce3a2e0b4458f7",
     "fc51cd8e6218a1a38da47ed00230f0580816ed13ba3303ac5deb911548908025", "af82",
     "6291d657deec24024827e69c3abe01a30ce548a284743a445e3680d7db5ac3ac18ff9b538d16f290ae67f760984dc6594a7c15e9716ed28dc027beceea1ec40a"),
]

# Cross-implementation fixture (Node crypto; see the module docstring).
NODE_PUBLIC_HEX = "79b5562e8fe654f94078b112e8a98ba7901f853ae695bed7e0e3910bad049664"
NODE_PUBLIC_B64URL = "ebVWLo_mVPlAeLES6KmLp5AfhTrmlb7X4OORC60ElmQ"
NODE_DEVICE_ID = "f6b5a3241e95d809aa488bc3750b0f1f"
NODE_TIMESTAMP = 1_800_000_000_000
NODE_CANONICAL = ("KG-SIG-V1\nPOST\n/v1/heartbeat\n1800000000000\n0f1e2d3c4b5a69788796a5b4c3d2e1f0\n"
                  "f6b5a3241e95d809aa488bc3750b0f1f\ne3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855")
NODE_SIGNATURE_HEX = ("39bc7f75914c6883fdf8f11ce50fb416dd46545d10e85b1ae3adba63c8008afb"
                      "5e7d98352cc7aa3551ea8c19c7ef16e730b74356da9b90fdabc4f1cd2ed55d09")
NODE_SIGNATURE_B64URL = "Obx_dZFMaIP9-PEc5Q-0Ft1GVF0Q6Fsa4626Y8gAivtefZg1LMeqNVHqjBnH7xbnMLdDVtqbkP2rxPHNLtVdCQ"


class Rfc8032Vectors(unittest.TestCase):
    def test_public_keys_and_signatures_match_rfc8032_section_7_1(self):
        for number, (seed, public, message, signature) in enumerate(RFC8032, 1):
            with self.subTest(test=number):
                seed, message = bytes.fromhex(seed), bytes.fromhex(message)
                self.assertEqual(ed25519.public_key(seed).hex(), public)
                self.assertEqual(ed25519.sign(seed, message).hex(), signature)
                self.assertTrue(ed25519.verify(bytes.fromhex(public), message, bytes.fromhex(signature)))

    def test_verify_refuses_a_changed_message_signature_or_key(self):
        seed, public, message, signature = (bytes.fromhex(v) for v in RFC8032[2])
        self.assertFalse(ed25519.verify(public, message + b"\x00", signature))
        self.assertFalse(ed25519.verify(public, message, bytes([signature[0] ^ 1]) + signature[1:]))
        self.assertFalse(ed25519.verify(public, message, signature[:32] + bytes([signature[32] ^ 1]) + signature[33:]))
        self.assertFalse(ed25519.verify(bytes.fromhex(RFC8032[0][1]), message, signature))
        self.assertFalse(ed25519.verify(public, message, signature[:63]))
        self.assertFalse(ed25519.verify(public[:31], message, signature))

    def test_seed_must_be_32_bytes(self):
        for bad in (b"", bytes(31), bytes(33), "00" * 32, None):
            with self.subTest(bad=bad), self.assertRaises((TypeError, ValueError)):
                ed25519.public_key(bad)


class CrossImplementation(unittest.TestCase):
    def test_public_key_device_id_canonical_string_and_signature_match_node(self):
        public = ed25519.public_key(SEED)
        self.assertEqual(public.hex(), NODE_PUBLIC_HEX)
        self.assertEqual(signing.b64url(public), NODE_PUBLIC_B64URL)
        self.assertEqual(signing.device_id_for(public), NODE_DEVICE_ID)
        canonical = signing.canonical_string("POST", "/v1/heartbeat", NODE_TIMESTAMP, GUILD, NODE_DEVICE_ID,
                                             signing.body_sha256_hex(b""))
        self.assertEqual(canonical, NODE_CANONICAL)
        signature = ed25519.sign(SEED, canonical.encode("utf-8"))
        self.assertEqual(signature.hex(), NODE_SIGNATURE_HEX)
        self.assertEqual(signing.b64url(signature), NODE_SIGNATURE_B64URL)

    def test_signed_headers_for_the_fixture_request(self):
        headers = signing.signed_headers(credential(), "POST", "/v1/heartbeat", NODE_TIMESTAMP, b"")
        self.assertEqual(headers, {"Kitguide-Guild": GUILD, "Kitguide-Device": NODE_DEVICE_ID,
                                   "Kitguide-Timestamp": "1800000000000", "Kitguide-Signature": NODE_SIGNATURE_B64URL})


class CanonicalString(unittest.TestCase):
    def test_seven_lines_joined_by_newline_with_no_trailing_newline(self):
        text = signing.canonical_string("POST", "/v1/upload", 1_800_000_000_123, GUILD, "ab" * 16, "cd" * 32)
        self.assertEqual(text, "\n".join(["KG-SIG-V1", "POST", "/v1/upload", "1800000000123", GUILD, "ab" * 16, "cd" * 32]))
        self.assertFalse(text.endswith("\n"))
        self.assertEqual(text.count("\n"), 6)

    def test_body_hash_is_lowercase_hex_sha256_of_the_exact_bytes(self):
        self.assertEqual(signing.body_sha256_hex(b""), EMPTY_SHA256)
        body = b'{"format":"guildhub-share"}'
        self.assertEqual(signing.body_sha256_hex(body), hashlib.sha256(body).hexdigest())
        self.assertNotEqual(signing.body_sha256_hex(body + b" "), signing.body_sha256_hex(body))

    def test_device_id_is_the_first_16_bytes_of_the_domain_separated_sha256(self):
        public = ed25519.public_key(SEED)
        expected = hashlib.sha256(b"kitguide-hub/device-id/v1\x00" + public).digest()[:16].hex()
        self.assertEqual(signing.device_id_for(public), expected)
        self.assertRegex(signing.device_id_for(public), r"\A[0-9a-f]{32}\Z")
        with self.assertRaises(ValueError):
            signing.device_id_for(public[:31])

    def test_base64url_has_no_padding(self):
        self.assertEqual(len(signing.b64url(bytes(32))), 43)
        self.assertEqual(len(signing.b64url(bytes(64))), 86)
        self.assertEqual(signing.b64url(b"\xfb\xff"), "-_8")
        self.assertNotIn("=", signing.b64url(bytes(64)))

    def test_timestamp_is_exactly_13_decimal_digits(self):
        self.assertEqual(signing.timestamp_text(1_800_000_000_000), "1800000000000")
        self.assertEqual(signing.timestamp_text(1_000_000_000_000), "1000000000000")
        for bad in (999_999_999_999, 10 ** 13, -1_800_000_000_000, 0, True, 1.8e12, "1800000000000", None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                signing.timestamp_text(bad)

    def test_signed_headers_sign_the_exact_body(self):
        body = b'{"a":1}'
        headers = signing.signed_headers(credential(), "POST", "/v1/upload", NODE_TIMESTAMP, body)
        message = signing.canonical_string("POST", "/v1/upload", NODE_TIMESTAMP, GUILD, NODE_DEVICE_ID,
                                           hashlib.sha256(body).hexdigest())
        signature = base64.urlsafe_b64decode(headers["Kitguide-Signature"] + "==")
        self.assertEqual(len(signature), 64)
        self.assertTrue(ed25519.verify(ed25519.public_key(SEED), message.encode("utf-8"), signature))


class DeviceCredentialHidesTheKey(unittest.TestCase):
    def test_the_default_provider_has_no_credential(self):
        self.assertIsNone(signing.no_credential())

    def test_repr_str_and_pickle_never_carry_key_material(self):
        cred = credential()
        self.assertEqual(cred.device_id, NODE_DEVICE_ID)
        self.assertEqual(cred.guild_id, GUILD)
        self.assertEqual(cred.public_key.hex(), NODE_PUBLIC_HEX)
        for text in (repr(cred), str(cred)):
            self.assertIn(NODE_DEVICE_ID, text)
            for secret in secret_spellings():
                self.assertNotIn(secret, text)
        self.assertFalse(hasattr(cred, "__dict__"))
        with self.assertRaises(TypeError):
            pickle.dumps(cred)

    def test_a_malformed_credential_is_refused(self):
        public = ed25519.public_key(SEED)
        sign = lambda message: ed25519.sign(SEED, message)  # noqa: E731
        for args in ((public[:31], GUILD, sign), (public, GUILD.upper(), sign), (public, GUILD[:31], sign),
                     (public, GUILD, None), ("00" * 32, GUILD, sign)):
            with self.subTest(args=args[1:2]), self.assertRaises((TypeError, ValueError)):
                signing.DeviceCredential(*args)

    def test_a_signer_returning_the_wrong_size_is_refused(self):
        cred = signing.DeviceCredential(ed25519.public_key(SEED), GUILD, lambda message: b"\x00" * 63)
        with self.assertRaises(ValueError):
            cred.sign(b"x")


if __name__ == "__main__":
    unittest.main()
