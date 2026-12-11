"""Updater spike (unified rollout #1): offline minisign signatures fit the Tauri updater. Every key is a THROWAWAY
made at test time (os.urandom seeds, or the pinned Tauri CLI in a TemporaryDirectory) and key output is never printed;
the guards check the tree for secret-key headers and updater wiring."""
import base64
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from app_release import updater_signature as us  # noqa: E402
from guildhub import ed25519  # noqa: E402

SCRIPT = ROOT / "tools" / "app_release" / "updater_signature.py"
CLI = ROOT / "tools" / "desktop" / "node_modules" / "@tauri-apps" / "cli" / "tauri.js"
TRUSTED = "timestamp:1800000000\tfile:artifact.bin"


def b64(raw):
    return base64.b64encode(raw).decode("ascii")


def make_key(seed=None, key_id=None):
    seed, key_id = seed or os.urandom(32), key_id or os.urandom(8)
    text = f"untrusted comment: minisign public key: {key_id[::-1].hex().upper()}\n"
    return seed, key_id, b64((text + b64(b"Ed" + key_id + ed25519.public_key(seed)) + "\n").encode())


def make_sig(seed, key_id, data, alg=b"ED", trusted=TRUSTED, newline="\n"):
    sig = ed25519.sign(seed, hashlib.blake2b(data, digest_size=64).digest() if alg == b"ED" else data)
    glob = ed25519.sign(seed, sig + trusted.encode("utf-8"))
    lines = ["untrusted comment: signature from tauri secret key", b64(alg + key_id + sig),
             "trusted comment: " + trusted, b64(glob)]
    return b64((newline.join(lines) + newline).encode("utf-8"))


def edit_trusted(signature_b64, old, new):
    return b64(base64.b64decode(signature_b64).decode("utf-8").replace(old, new).encode("utf-8"))


def run_cli(*args):
    return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, timeout=120)


class Vectors(unittest.TestCase):
    def setUp(self):
        self.seed, self.key_id, self.pub = make_key()
        self.data = b"Kitguide-Windows-preview " + os.urandom(64)

    def test_prehashed_and_legacy_verify(self):
        for alg in (b"ED", b"Ed"):
            result = us.verify(self.data, make_sig(self.seed, self.key_id, self.data, alg), self.pub)
            self.assertEqual((result.ok, result.reason, result.key_id), (True, "ok", self.key_id[::-1].hex().upper()))
        for data, kwargs in ((b"", {}), (self.data, {"trusted": "file:café.exe"}), (self.data, {"newline": "\r\n"})):
            self.assertTrue(us.verify(data, make_sig(self.seed, self.key_id, data, **kwargs), self.pub).ok, kwargs)

    def test_each_failure_has_its_reason(self):
        good = make_sig(self.seed, self.key_id, self.data)
        cases = {
            "bad_signature": us.verify(bytes([self.data[0] ^ 1]) + self.data[1:], good, self.pub),
            "key_id_mismatch": us.verify(self.data, good, make_key()[2]),
            "bad_trusted_comment_signature": us.verify(self.data, edit_trusted(good, "artifact", "other"), self.pub),
            "unknown_algorithm": us.verify(self.data, make_sig(self.seed, self.key_id, self.data, b"XY"), self.pub),
            "bad_signature (same key id, other key)": us.verify(self.data, good, make_key(key_id=self.key_id)[2]),
        }
        for name, result in cases.items():
            self.assertEqual((result.ok, result.reason), (False, name.split(" ")[0]), name)

    def test_malformed_inputs_are_reasons(self):
        good = make_sig(self.seed, self.key_id, self.data)
        lines = base64.b64decode(good).decode("utf-8").split("\n")
        enc = lambda *parts: b64("\n".join(parts).encode("utf-8"))  # noqa: E731
        bad_sigs = [None, 7, b"", "", "not base64!", good[:-4], "é" + good, b64(b"\xff\xfe\n" * 4),
                    enc(*lines[:3]), enc(*lines[:4], "extra", ""), enc(lines[0], b64(b"ED" + bytes(71)), *lines[2:]),
                    enc(lines[0], lines[1], "comment: x", lines[3]), enc("comment", *lines[1:]),
                    enc(*lines[:3], b64(bytes(63)))]
        for value in bad_sigs:
            self.assertEqual(us.verify(self.data, value, self.pub).reason, "malformed_signature", repr(value)[:60])
        key_lines = base64.b64decode(self.pub).decode("utf-8").split("\n")
        bad_keys = [None, "", "%%%", enc(key_lines[0]), enc(key_lines[0], b64(b"Ed" + bytes(39))),
                    enc(key_lines[0], b64(b"ED" + base64.b64decode(key_lines[1])[2:])), enc("comment", key_lines[1])]
        for value in bad_keys:
            self.assertEqual(us.verify(self.data, good, value).reason, "malformed_public_key", repr(value)[:60])
        with self.assertRaises(TypeError):
            us.verify("text, not bytes", good, self.pub)


class Cli(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.tmp = Path(holder.name)
        seed, key_id, pub = make_key()
        self.files = {"pub": self.tmp / "k.pub", "sig": self.tmp / "a.bin.sig", "bin": self.tmp / "a.bin"}
        self.files["bin"].write_bytes(b"artifact")
        self.files["pub"].write_text(pub + "\n", encoding="ascii")
        self.files["sig"].write_text(make_sig(seed, key_id, b"artifact"), encoding="ascii")
        self.args = ["verify", "--public-key-file", str(self.files["pub"]), "--signature-file", str(self.files["sig"])]

    def test_exit_codes_and_one_line(self):
        good = run_cli(*self.args, str(self.files["bin"]))
        self.assertEqual(good.returncode, 0, good.stderr)
        self.assertRegex(good.stdout, r"^OK: signature verifies with updater key [0-9A-F]{16}\.\n$")
        self.files["bin"].write_bytes(b"artifacT")
        bad = run_cli(*self.args, str(self.files["bin"]))
        self.assertEqual((bad.returncode, bad.stdout), (1, "FAILED: the artifact doesn't match the signature.\n"))
        for usage in ([], ["verify"], self.args, [*self.args, str(self.tmp / "missing.bin")]):
            result = run_cli(*usage)
            self.assertEqual((result.returncode, result.stdout, result.stderr.count("\n")), (2, "", 1), usage)

    def test_reads_only_the_named_files(self):
        with mock.patch("builtins.open", wraps=open) as opened, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(us.main([*self.args, str(self.files["bin"])]), 0)
        self.assertEqual(sorted(str(c.args[0]) for c in opened.call_args_list), sorted(map(str, self.files.values())))

    def test_source_reads_no_secret_and_runs_nothing(self):
        source = SCRIPT.read_text(encoding="utf-8")
        pattern = r"os\.environ|getenv|TAURI_SIGNING|expanduser|home\(\)|\bimport (subprocess|socket|urllib|http)\b"
        self.assertIsNone(re.search(pattern, source))
        self.assertEqual((ROOT / "tools" / "app_release" / "__init__.py").read_text(encoding="utf-8"), "")


def tauri_cli():
    node = shutil.which("node")
    if node and CLI.is_file():
        return [node, str(CLI)]
    message = "the pinned Tauri CLI is not installed; run npm ci --prefix tools/desktop to run these tests"
    if os.environ.get("GITHUB_ACTIONS") == "true" or os.environ.get("KITGUIDE_REQUIRE_TAURI_CLI") == "1":
        raise AssertionError(message + " (required on CI and with KITGUIDE_REQUIRE_TAURI_CLI=1)")
    raise unittest.SkipTest(message)


class TauriCli(unittest.TestCase):  # the repo's pinned Tauri CLI, throwaway keys deleted with the temp dir
    @classmethod
    def setUpClass(cls):
        tauri = tauri_cli()
        holder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(holder.cleanup)
        cls.tmp = Path(holder.name)
        env = {name: value for name, value in os.environ.items() if not name.startswith("TAURI_")}
        def run(*args):  # noqa: E306  key text is never captured or printed
            done = subprocess.run([*tauri, "signer", *args], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                  env=env, timeout=180, check=False)
            assert done.returncode == 0, f"tauri signer {args[0]} exited {done.returncode}"
        for name in ("throwaway.key", "other.key"):
            run("generate", "--ci", "-p", "", "-w", str(cls.tmp / name))
        cls.artifact = cls.tmp / "artifact.bin"
        cls.artifact.write_bytes(os.urandom(4096))
        run("sign", "-f", str(cls.tmp / "throwaway.key"), "-p", "", "--app-version", "0.6.9", str(cls.artifact))
        cls.sig = (cls.tmp / "artifact.bin.sig").read_text(encoding="ascii").strip()
        cls.pub = (cls.tmp / "throwaway.key.pub").read_text(encoding="ascii").strip()

    def test_cli_signature_verifies_tampering_is_named_and_exit_codes(self):
        data = self.artifact.read_bytes()
        self.assertTrue(us.verify(data, self.sig, self.pub).ok)
        text = base64.b64decode(self.sig).decode("utf-8").split("\n")
        self.assertEqual((base64.b64decode(text[1])[:2], text[2].endswith("\tversion:0.6.9")), (b"ED", True))
        other_pub = (self.tmp / "other.key.pub").read_text(encoding="ascii").strip()
        self.assertEqual(us.verify(bytes([data[0] ^ 1]) + data[1:], self.sig, self.pub).reason, "bad_signature")
        self.assertEqual(us.verify(data, self.sig, other_pub).reason, "key_id_mismatch")
        edited = edit_trusted(self.sig, "file:artifact.bin", "file:other.bin")
        self.assertEqual(us.verify(data, edited, self.pub).reason, "bad_trusted_comment_signature")
        args = ["verify", "--public-key-file", str(self.tmp / "throwaway.key.pub"), "--signature-file",
                str(self.tmp / "artifact.bin.sig")]
        self.assertEqual([run_cli(*args, str(path)).returncode for path in (self.artifact, SCRIPT)], [0, 1])


class RepoGuards(unittest.TestCase):
    def test_no_tracked_secret_key(self):
        git = shutil.which("git")
        listed = git and subprocess.run([git, "-C", str(ROOT), "ls-files", "-z"], capture_output=True, timeout=60)
        if not listed or listed.returncode != 0:
            self.skipTest("git is not available here, so tracked files can't be listed")
        paths = [p for p in listed.stdout.decode("utf-8", "surrogateescape").split("\0") if p]
        self.assertEqual([p for p in paths if Path(p).suffix in (".key", ".pub", ".sig", ".minisig")], [])
        headers = [" ".join(["untrusted comment:", tool, kind, "key"]).encode("ascii")  # built here: no self-match
                   for tool in ("minisign", "rsign") for kind in ("encrypted secret", "secret")]
        needles = [h[19:] for h in headers] + [base64.b64encode(h)[:len(h) // 3 * 4] for h in headers]
        hits = [p for p in paths if (ROOT / p).is_file() and any(map((ROOT / p).read_bytes().__contains__, needles))]
        self.assertEqual(hits, [])

    def test_tauri_config_never_signs_in_ci(self):  # #2 wires the updater; the pin is tests/test_updater_pin.py
        text = (ROOT / "tools" / "desktop" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8")
        self.assertNotIn("createUpdaterArtifacts", text)


if __name__ == "__main__":
    unittest.main()
