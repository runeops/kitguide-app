"""Updater manifest (unified rollout #3): latest.json is built only from checked fields and a verified signature.
Every key here is a THROWAWAY (os.urandom, made at test time); nothing reads a private key or the network."""
import contextlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "tests"))
from app_release import manifest_builder as mb, updater_config as uc, updater_signature as us  # noqa: E402
from test_updater_spike import edit_trusted, make_key, make_sig  # noqa: E402

SCRIPT = ROOT / "tools" / "app_release" / "manifest_builder.py"
RELEASES = "https://github.com/runeops/kitguide-app/releases/"
URL = RELEASES + "download/v0.7.0/Kitguide-0.7.0-Windows-Preview-setup.exe"
Str = type("Str", (str,), {})  # a str subclass is refused: only plain strings reach the manifest


class Build(unittest.TestCase):
    def setUp(self):
        self.seed, self.key_id, self.pub = make_key()
        self.data = b"Kitguide-Windows-preview " + os.urandom(64)
        self.sig = make_sig(self.seed, self.key_id, self.data)
        self.kw = dict(version="0.7.0", pub_date="2026-12-27T15:12:36Z", notes="Fixes.\nCaf\u00e9 \U0001f389",
                       url=URL, artifact=self.data, signature=self.sig, public_key=self.pub)

    def build(self, **changes):
        return mb.build_manifest(**{**self.kw, **changes})

    def refused(self, field, **changes):
        with self.assertRaises(mb.ManifestError) as caught:
            self.build(**changes)
        self.assertTrue(str(caught.exception).startswith(field), (changes, str(caught.exception)))
        return str(caught.exception)

    def test_manifest_is_rebuilt_from_checked_fields(self):
        manifest = self.build()
        self.assertEqual(manifest, {"version": "0.7.0", "notes": self.kw["notes"], "pub_date": "2026-12-27T15:12:36Z",
                                    "platforms": {"windows-x86_64": {"signature": self.sig, "url": URL}}})
        self.assertTrue(self.build() is not manifest and issubclass(mb.ManifestError, ValueError))
        platform = manifest.pop("platforms")["windows-x86_64"]
        self.assertEqual({type(v) for v in (*manifest.values(), *platform.values())}, {str})

    def test_each_bad_field_is_refused_by_name(self):
        bad = {
            "version": ["", " ", "\n", None, 7, b"0.7.0", Str("0.7.0"), "0.7", "0.7.0.1", "v0.7.0", "01.7.0",
                        "0.07.0", "0.7.00", "1234567890.0.0", "99999999999999999999.0.0", "0.7.0\n", " 0.7.0",
                        "0.7.0-beta", "\uff10.7.0", "0.7.0/..", "0.7.-0", "+0.7.0", "1000000.0.0", "0.0.1000000",
                        "999999999.999999999.999999999"],
            "pub_date": ["", " ", None, 1800000000, "2026-12-27", "2026-12-27T15:12:36", "2026-12-27T15:12:36+00:00",
                         "2026-12-27 15:12:36Z", "2026-02-30T00:00:00Z", "2026-13-01T00:00:00Z", "2026-12-27T24:00:00Z",
                         "2026-12-27T23:59:60Z", "0000-01-01T00:00:00Z", "2026-1-2T3:4:5Z", "2026-12-27T15:12:36.000Z",
                         "2026-12-27t15:12:36z", "2026-12-27T15:12:36Z\n", "\uff12026-12-27T15:12:36Z",
                         "0999-12-31T23:59:59Z", "0001-01-01T00:00:00Z"],
            "notes": ["", " ", "\n\n", " \t ", None, b"x", Str("x"), "x" * 16385, "a\tb", "a\rb", "a\x00b", "a\x7fb",
                      "a\x1bb", "\ud800", "x" * 16384, "x" * 401, "\U0001f600" * 201, "x" * 399 + "\U0001f600",
                      "\ufeff", "a\x85b", "a\u202eb"],
            "url": ["", " ", None, URL.encode(), URL.replace("https", "http", 1), URL.replace("https", "HTTPS", 1),
                    *(URL.replace("github.com", h) for h in ("github.com.example.test", "github.com\x40example.test",
                                                              "u\x40github.com", "github.com:443", "example.test")),
                    URL.replace("com/", "com:/"), "https://example.test/github.com/runeops/kitguide-app/releases/x.exe",
                    URL.replace("runeops", "other"), URL.replace("i", "\u0456", 1), "file:///C:/a.exe", RELEASES,
                    *(URL + tail for tail in ("?x=1", "?", "#x", "#", "/")), RELEASES + "x" * 2048 + ".exe",
                    *(RELEASES + tail for tail in ("../../x/a.exe", "%2e%2e/a.exe", "a%20b.exe", "..\\a.exe", "./a.exe",
                                                   "d//a.exe", "a..exe", "a b.exe", "a\t.exe", "a.exe ", "a.zip",
                                                   ".exe", "a.exe.bak", "a.txt", "d/", "a.EXE.", "\u00e9.exe"))],
            "artifact": [b"", None, "text", 7],
            "signature": ["", " ", None, self.sig.encode(), "\u00e9" + self.sig, self.sig + "\n", self.sig[:-8]],
        }
        for field, value in ((field, value) for field, values in bad.items() for value in values):
            self.refused(field, **{field: value})
        self.refused("version", version="", url="", signature="")  # the first bad field is the one named

    def test_boundary_values_pass(self):
        good = {"version": ["0.0.0", "999999.999999.999999", "10.20.30"],
                "pub_date": ["2028-02-29T23:59:59Z", "1970-01-01T00:00:00Z", "9999-12-31T23:59:59Z",
                             "1000-01-01T00:00:00Z"],
                "notes": ["x", "x" * 400, "\U0001f600" * 200, "x" * 398 + "\U0001f600", " padded \n",
                          "\u00e9\u4e2d\U0001f389", "a\u200db\u00a0c"],
                "url": [RELEASES + tail for tail in ("a.exe", "d/v1/K-1.0.0_x64-setup.nsis.zip", "K.msi", "a~b+c.exe")]}
        for field, value in ((field, value) for field, values in good.items() for value in values):
            manifest = self.build(**{field: value})
            self.assertEqual(manifest.get(field, manifest["platforms"]["windows-x86_64"]["url"]), value)
        legacy = make_sig(self.seed, self.key_id, self.data, alg=b"Ed", newline="\r\n")
        self.assertEqual(self.build(signature=legacy, artifact=bytearray(self.data))["version"], "0.7.0")

    def test_notes_forbidden_ranges_match_the_notice(self):  # C0 but LF, DEL + C1, ALM, bidi marks, BOM, surrogates
        ranges = [(0x00, 0x09), (0x0B, 0x1F), (0x7F, 0x9F), (0x61C, 0x61C), (0x200E, 0x200F), (0x202A, 0x202E),
                  (0x2066, 0x2069), (0xFEFF, 0xFEFF), (0xD800, 0xDFFF)]
        forbidden = {c for lo, hi in ranges for c in range(lo, hi + 1)}
        self.assertIsInstance(mb.NOTES_FORBIDDEN, re.Pattern)
        self.assertEqual({c for c in range(0x110000) if mb.NOTES_FORBIDDEN.fullmatch(chr(c))}, forbidden)
        with mock.patch.object(mb.us, "verify") as verify:  # refused before the signature check runs
            for c in sorted(forbidden):
                self.refused("notes", notes=f"a{chr(c)}b")
        verify.assert_not_called()
        neighbours = {c for lo, hi in ranges for c in (lo - 1, hi + 1) if c >= 0 and c not in forbidden}
        self.assertEqual(neighbours, {0x0A, 0x20, 0x7E, 0xA0, 0x61B, 0x61D, 0x200D, 0x2010, 0x2029, 0x202F, 0x2065,
                                      0x206A, 0xFEFE, 0xFF00, 0xD7FF, 0xE000})
        for c in sorted(neighbours):
            self.assertEqual(self.build(notes=f"a{chr(c)}b")["notes"], f"a{chr(c)}b")

    def test_refusals_state_the_new_limits(self):
        self.assertIn("6 digits", self.refused("version", version="1000000.0.0"))
        self.assertIn("1000-9999", self.refused("pub_date", pub_date="0999-12-31T23:59:59Z"))
        self.assertEqual(mb.MAX_NOTES, 400)
        for words in ("400", "UTF-16", "most emoji count as two"):
            self.assertIn(words, self.refused("notes", notes="x" * 401))
        for words in ("control", "C1", "bidi", "BOM", "surrogate"):
            self.assertIn(words, self.refused("notes", notes="\ufeff"))

    def test_signature_failures_fail_closed(self):
        cases = [("doesn't match", dict(artifact=bytes([self.data[0] ^ 1]) + self.data[1:])),
                 ("different key", dict(public_key=make_key()[2])),
                 ("trusted comment", dict(signature=edit_trusted(self.sig, "artifact", "other"))),
                 ("algorithm", dict(signature=make_sig(self.seed, self.key_id, self.data, b"XY"))),
                 ("isn't a Tauri updater signature", dict(signature="not base64!")),
                 ("public key", dict(public_key="")), ("public key", dict(public_key=None))]
        for words, changes in cases:
            self.assertIn(words, self.refused("signature", **changes))
        self.assertIn("8192", self.refused("signature", signature="A" * 8193))  # capped before verify runs
        self.assertEqual(self.build()["version"], "0.7.0")  # a failed build leaves nothing behind
        del self.kw["public_key"]  # the default is the App's pinned key, which refuses a throwaway signature
        with mock.patch.object(mb.us, "verify", wraps=us.verify) as verify:
            self.assertIn("4F956AA2048203C9", self.refused("signature"))
        self.assertEqual(verify.call_args.args[2], uc.PINNED_PUBKEY)

    def test_serialized_json_is_deterministic(self):
        text = mb.serialize_manifest(self.build())
        no_duplicates = lambda pairs: self.assertEqual(len(pairs), len(dict(pairs))) or dict(pairs)  # noqa: E731
        self.assertEqual(json.loads(text, object_pairs_hook=no_duplicates), self.build())
        self.assertTrue(text.isascii() and text.endswith("}\n") and "\\u00e9" in text)
        self.assertEqual(text, json.dumps(self.build(), indent=2, sort_keys=True, ensure_ascii=True) + "\n")
        self.assertEqual(text, mb.serialize_manifest(self.build()))


class Write(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.out = self.tmp / "latest.json"

    def test_write_is_atomic_and_repeatable(self):
        for _ in range(2):
            mb.write_manifest(self.out, '{"a": 1}\n')
            self.assertEqual((self.out.read_bytes(), os.listdir(self.tmp)), (b'{"a": 1}\n', ["latest.json"]))
        with mock.patch.object(mb.os, "fsync", wraps=os.fsync) as fsync, \
                mock.patch.object(mb.os, "replace", wraps=os.replace) as replace:
            mb.write_manifest(str(self.out), "{}\n")
        self.assertEqual((fsync.call_count, replace.call_count, self.out.read_bytes()), (1, 1, b"{}\n"))

    def test_write_refuses_and_keeps_old_file(self):
        self.out.write_bytes(b"old\n")
        (self.tmp / "dir").mkdir()
        for target, payload in ((self.tmp / "dir", "{}\n"), (self.tmp / "missing" / "x.json", "{}\n"), (self.out, {})):
            self.assertRaises(mb.ManifestError, mb.write_manifest, target, payload)
        for broken in ("fsync", "replace"):
            with mock.patch.object(mb.os, broken, side_effect=OSError("disk full")), self.assertRaises(OSError):
                mb.write_manifest(self.out, "{}\n")
            self.assertEqual(sorted(os.listdir(self.tmp)), ["dir", "latest.json"])
        self.assertEqual(self.out.read_bytes(), b"old\n")
        link = self.tmp / "link.json"
        try:
            link.symlink_to(self.out)
        except (OSError, NotImplementedError):
            self.skipTest("this account can't create symlinks")
        self.assertRaises(mb.ManifestError, mb.write_manifest, link, "{}\n")
        self.assertEqual((link.is_symlink(), self.out.read_bytes()), (True, b"old\n"))


class Cli(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        seed, key_id, self.pub = make_key()
        self.files = {name: self.tmp / name for name in ("a.exe", "a.exe.sig", "k.pub", "notes.md")}
        self.files["a.exe"].write_bytes(b"installer bytes")
        self.files["a.exe.sig"].write_text(make_sig(seed, key_id, b"installer bytes") + "\r\n", encoding="ascii")
        self.files["k.pub"].write_text(self.pub + "\n", encoding="ascii")
        self.files["notes.md"].write_bytes("\ufeffLine 1\r\nLine 2\r\n".encode("utf-8"))
        self.args = ["--version", "0.7.0", "--pub-date", "2026-12-27T15:12:36Z", "--url", URL,
                     "--artifact", str(self.files["a.exe"]), "--signature-file", str(self.files["a.exe.sig"])]
        self.keyed = [*self.args, "--public-key-file", str(self.files["k.pub"])]

    def main(self, *argv, streams=None):
        out, err = streams or (io.StringIO(), io.StringIO())
        with mock.patch.object(sys, "stdout", out), mock.patch.object(sys, "stderr", err):
            try:
                code = mb.main(list(argv))
            except SystemExit as exit:
                code = exit.code
        return (code, out.getvalue(), err.getvalue()) if streams is None else code

    def test_cli_both_forms(self):
        tail = [*self.keyed, "--notes-file", str(self.files["notes.md"]), "--output", str(out := self.tmp / "l.json")]
        for command in ([str(SCRIPT)], ["-m", "tools.app_release.manifest_builder"]):
            done = subprocess.run([sys.executable, "-B", *command, *tail], cwd=ROOT, capture_output=True, text=True)
            self.assertEqual((done.returncode, done.stderr), (0, ""), command)
            self.assertEqual(json.loads(out.read_text(encoding="ascii"))["notes"], "Line 1\nLine 2")
        code, stdout, _ = self.main(*self.keyed, "--notes", "Fixes.")
        self.assertEqual((code, json.loads(stdout)["platforms"]["windows-x86_64"]["url"]), (0, URL))

    def test_cli_failures_exit_codes(self):
        (self.tmp / "dir").mkdir()
        notes = ["--notes", "Fixes."]
        cases = [(1, [*self.args, *notes]), (1, [*self.keyed, "--notes", " "]), (1, [*self.keyed, "--notes", "x\ty"]),
                 (1, ["--version", "v0.7.0", *self.keyed[2:], *notes]), (2, self.keyed), (2, notes),
                 (2, [*self.keyed, *notes, "--notes-file", str(self.files["notes.md"])]),
                 *((2, [*self.keyed, "--notes-file", str(self.tmp / name)]) for name in ("missing.md", "dir")),
                 *((2, [*self.keyed, *notes, "--output", str(self.tmp / name)]) for name in ("dir", "missing/x.json")),
                 *((code, [*self.keyed[:7], str(path), *self.keyed[8:], *notes])  # artifact: other bytes, a folder
                   for code, path in ((1, self.files["a.exe.sig"]), (2, self.tmp / "dir")))]
        for code, argv in cases:
            got, out, err = self.main(*argv)
            self.assertEqual((got, out, err.count("\n"), self.pub in err), (code, "", 1, False), argv)
        link = self.tmp / "link.sig"
        with contextlib.suppress(OSError, NotImplementedError):  # Windows without the symlink privilege: not made
            link.symlink_to(self.files["a.exe.sig"])
            self.assertEqual(self.main(*[str(link) if a.endswith(".sig") else a for a in self.keyed], *notes)[0], 2)

    def test_cli_unprintable_output_exits_2(self):  # stdout missing, closed, broken, full or unable to encode
        out, closed, ascii_out = self.tmp / "\u00e9.json", io.StringIO(), io.TextIOWrapper(io.BytesIO(), "ascii")
        closed.close()
        broken = [None, closed, mock.Mock(**{"write.side_effect": BrokenPipeError(32, "Broken pipe")}),
                  mock.Mock(**{"flush.side_effect": OSError(28, "No space left on device")})]
        prints, writes = [*self.keyed, "--notes", "Fixes."], [*self.keyed, "--notes", "Fixes.", "--output", str(out)]
        for stream, argv in [*((s, a) for s in broken for a in (prints, writes, ["--help"])), (ascii_out, writes)]:
            self.assertEqual(self.main(*argv, streams=(stream, err := io.StringIO())), 2, (stream, argv))
            self.assertRegex(err.getvalue(), r"\ACouldn't print to standard output: \w+Error\(.*\)\.\n\Z")
            self.assertEqual(self.main(*argv, streams=(stream, stream)), 2)  # stderr broken too: still no traceback
        self.assertEqual(json.loads(out.read_text(encoding="ascii"))["version"], "0.7.0")  # written, then not said
        r, w = os.pipe()  # a real closed pipe: the flush at exit must not turn exit 2 into 120 plus a traceback
        os.close(r)
        done = subprocess.run([sys.executable, "-B", str(SCRIPT), *prints], stdout=w, stderr=subprocess.PIPE, text=True)
        os.close(w)
        self.assertEqual((done.returncode, done.stderr.count("\n")), (2, 1), done.stderr)

    def test_source_reads_no_secret_and_calls_no_network(self):
        pattern = r"os\.environ|getenv|TAURI_SIGNING|expanduser|home\(\)|\bimport (subprocess|socket|urllib|http)\b"
        self.assertIsNone(re.search(pattern, SCRIPT.read_text(encoding="utf-8")))


if __name__ == "__main__":
    unittest.main()
