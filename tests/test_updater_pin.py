"""Updater wiring (unified rollout #2): the App pins the release owner's updater PUBLIC key and one update host.
All other keys here are THROWAWAY (os.urandom, made at test time); nothing reads a private key or the network."""
import base64
import copy
import hashlib
import json
import os
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "tests"))
from app_release import updater_config as uc, updater_signature as us  # noqa: E402
from test_updater_spike import make_key, make_sig  # noqa: E402

# The owner's public key file (kitguide-updater.key.pub) minus its final newline: 153 bytes with it, key id 4F956AA2048203C9.
PIN = ("dW50cnVzdGVkIGNvbW1lbnQ6IG1pbmlzaWduIHB1YmxpYyBrZXk6IDRGOTU2QUEyMDQ4MjAzQzkKUldUSkE0SUVvbXFWVDhubzRoVy9ERFVt"
       "YlFjdGoxYmVIZTlxd2lnNU16TXp2YWxOUzdMV202QmYK")
PIN_SHA256 = "ddb09c872e9912bbf7b3c19bd6797d80232426fb6149ccc7183038b8bd34c34f"
PIN_RAW_ID = bytes.fromhex("C9038204A26A954F")  # the key id as stored, reversed from the printed one
URL = "https://github.com/runeops/kitguide-app/releases/latest/download/latest.json"
TEXT = (ROOT / "tools/desktop/src-tauri/tauri.conf.json").read_text(encoding="utf-8")
CONFIG = json.loads(TEXT)


def with_updater(**changes):
    config = copy.deepcopy(CONFIG)
    config["plugins"]["updater"] = {k: v for k, v in {**CONFIG["plugins"]["updater"], **changes}.items() if v is not ...}
    return config


class PinnedKey(unittest.TestCase):
    def test_the_app_pins_exactly_the_owners_public_key(self):
        pubkey = CONFIG["plugins"]["updater"]["pubkey"]
        self.assertEqual(pubkey, PIN)
        self.assertEqual(uc.PINNED_PUBKEY, PIN)
        self.assertEqual(hashlib.sha256((pubkey + "\n").encode("ascii")).hexdigest(), PIN_SHA256)
        self.assertEqual(len(pubkey) + 1, 153)
        comment, key_line = base64.b64decode(pubkey).decode("utf-8").splitlines()
        self.assertEqual(comment, "untrusted comment: minisign public key: 4F956AA2048203C9")
        self.assertEqual(base64.b64decode(key_line)[:10], b"Ed" + PIN_RAW_ID)
        self.assertEqual(uc.problems(CONFIG), [])

    def test_the_config_has_no_duplicate_keys(self):  # a second "pubkey" would hide behind the last-wins parse
        def no_duplicates(pairs):
            self.assertEqual(len(pairs), len(dict(pairs)), [name for name, _ in pairs])
            return dict(pairs)
        self.assertEqual(json.loads(TEXT, object_pairs_hook=no_duplicates), CONFIG)

    def test_any_other_key_is_rejected(self):
        changed = PIN[:-5] + ("B" if PIN[-5] == "A" else "A") + PIN[-4:]
        for name, other in (("random key", make_key()[2]), ("pinned key id, other key", make_key(key_id=PIN_RAW_ID)[2]),
                            ("one character changed", changed), ("trailing newline", PIN + "\n"),
                            ("null", None), ("missing", ...), ("empty", "")):
            self.assertIn("pubkey is not the pinned updater key", uc.problems(with_updater(pubkey=other)), name)

    def test_the_pinned_key_refuses_signatures_from_other_keys(self):
        data = b"Kitguide-Windows-preview " + os.urandom(32)
        seed, key_id, _ = make_key()
        result = us.verify(data, make_sig(seed, key_id, data), PIN)
        self.assertEqual((result.ok, result.reason, result.key_id), (False, "key_id_mismatch", "4F956AA2048203C9"))
        seed, _, _ = make_key()
        forged = us.verify(data, make_sig(seed, PIN_RAW_ID, data), PIN)
        self.assertEqual((forged.ok, forged.reason), (False, "bad_signature"))


class UpdateHost(unittest.TestCase):
    def test_only_the_projects_github_releases_are_allowed(self):
        self.assertEqual(CONFIG["plugins"]["updater"]["endpoints"], [URL])
        releases = "https://github.com/runeops/kitguide-app/releases/"
        bad = ("http://github.com/runeops/kitguide-app/releases/latest/download/latest.json",
               "https://github.com.example.test/runeops/kitguide-app/releases/",
               "https://github.com\x40example.test/runeops/kitguide-app/releases/",
               URL.replace("//", "//u\x40"), URL.replace("//", "//\x40"), URL.replace("com/", "com:/"),
               "https://g\u0456thub.com/runeops/kitguide-app/releases/latest.json",
               "https://github.com:8443/runeops/kitguide-app/releases/latest/download/latest.json",
               "https://github.com:443/runeops/kitguide-app/releases/latest.json",
               "https://example.test/runeops/kitguide-app/releases/latest/download/latest.json",
               "https://github.com/other/kitguide-app/releases/latest/download/latest.json",
               releases + "../../x/latest.json", releases + "%2e%2e/%2E%2E/x/latest.json", releases + "..\\..\\x.json",
               releases + ".\t./x.json", releases + "latest.json ", URL + "?next=https://example.test/", URL + "#x",
               "file:///C:/latest.json", "", None, URL.encode("ascii"), 443, URL + "?", URL + "#", URL + "?#")
        for url in bad:
            self.assertNotEqual(uc.problems(with_updater(endpoints=[URL, url])), [], url)
        for endpoints in ([], None, URL, ...):
            self.assertNotEqual(uc.problems(with_updater(endpoints=endpoints)), [], endpoints)
        self.assertEqual(uc.problems(with_updater(endpoints=["HTTPS://github.com/runeops/kitguide-app/releases/x"])), [])

    def test_no_insecure_transport_extra_plugin_or_ci_signing(self):
        self.assertIn("updater setting dangerousInsecureTransportProtocol is not allowed",
                      uc.problems(with_updater(dangerousInsecureTransportProtocol=True)))
        self.assertNotEqual(uc.problems(with_updater(windows={"installMode": "quiet"})), [])
        extra = copy.deepcopy(CONFIG)
        extra["plugins"]["shell"] = {}
        signing = copy.deepcopy(CONFIG)
        signing["bundle"]["createUpdaterArtifacts"] = True
        for config in (extra, signing, {}, {"plugins": {}}, {"plugins": {"updater": None}}, {"plugins": []}, None, []):
            self.assertNotEqual(uc.problems(config), [], config)
        self.assertEqual(uc.problems(dict(CONFIG, bundle=None)), [])


if __name__ == "__main__":
    unittest.main()
