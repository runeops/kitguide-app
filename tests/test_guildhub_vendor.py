"""The vendored guildhub-share v1 pack stays the hub's formats/guildhub/v1/ plus the pinned refuse-family copies.

The hub (runeops/kitguide-hub) owns guildhub-* (KITGUIDE section 6). This App only copies the folder and pins
two values: the hub commit it came from, and the sha256 of its DIGESTS.txt. DIGESTS.txt lists the sha256 of
every other file in the folder; pinning DIGESTS.txt itself stops a matched rewrite of a payload file plus its
digest line. fixtures/refuse-family/ holds byte copies of the vendored contract examples (re-copied from
kitguide-data with DIGESTS.txt rebuilt). See tools/guildhub/vendor/v1.SOURCE.md.
"""
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

VENDOR = ROOT / "tools" / "guildhub" / "vendor" / "v1"
SOURCE = VENDOR.parent / "v1.SOURCE.md"
REFUSE = VENDOR / "fixtures" / "refuse-family"
EXAMPLES = ROOT / "contract" / "waypoint-v1" / "examples"
KITGUIDE_DATA_SHA = "38d7685b1ec2d17f86eeed4587f3985ba9c9127b"  # same pin as contract/waypoint-v1.SOURCE.md
HUB_SHA = "f2bff670368fcf4a9cf2e8d9561731eba092c17b"
DIGESTS_SHA256 = "ded72407d0dfa6b45ecaa45f6329f71986cac71de488a35e19fa9563303cfcf1"
DIGESTS = "DIGESTS.txt"
# sha256sum format: 64 lowercase hex, two spaces, a relative POSIX path. LF only.
DIGEST_LINE = re.compile(r"^([0-9a-f]{64})  ([^\s/][^\r\n]*)$")


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def tree_findings(tree, pinned_digests_sha256=DIGESTS_SHA256):
    """Every way `tree` differs from a clean copy of the pinned pack. Empty means clean.

    Ports the hub's `fixtures-digest.mjs --check` (a Python `sha256sum -c DIGESTS.txt` plus a file-list check)
    and adds the App-side pin of DIGESTS.txt itself. Findings name paths and line numbers, never file contents.
    """
    tree = Path(tree)
    findings = []
    files = []
    for folder, dirs, names in os.walk(tree, followlinks=False):
        for name in sorted(dirs + names):
            full = Path(folder) / name
            rel = full.relative_to(tree).as_posix()
            mode = os.lstat(full).st_mode
            if stat.S_ISLNK(mode):
                findings.append(f"{rel}: symlink")
            elif stat.S_ISDIR(mode):
                continue
            elif not stat.S_ISREG(mode):
                findings.append(f"{rel}: not a regular file")
            else:
                files.append(rel)
        dirs[:] = [d for d in dirs if not os.path.islink(Path(folder) / d)]

    digest_path = tree / DIGESTS
    if DIGESTS not in files:
        return findings + [f"{DIGESTS}: missing"]
    text = digest_path.read_bytes()
    if sha256(text) != pinned_digests_sha256:
        findings.append(f"{DIGESTS}: sha256 differs from the pin")
    if not text.endswith(b"\n") or b"\r" in text:
        findings.append(f"{DIGESTS}: not LF-terminated lines")
    listed = {}
    order = []
    for number, line in enumerate(text.decode("utf-8", errors="replace").split("\n")[:-1], start=1):
        match = DIGEST_LINE.match(line)
        if not match:
            findings.append(f"{DIGESTS}:{number}: malformed line")
            continue
        digest, rel = match.groups()
        if rel in listed:
            findings.append(f"{DIGESTS}:{number}: duplicate path {rel}")
        listed[rel] = digest
        order.append(rel)
    if order != sorted(order):
        findings.append(f"{DIGESTS}: paths not in sorted order")

    present = set(files) - {DIGESTS}
    for rel in sorted(present - set(listed)):
        findings.append(f"{rel}: not listed in {DIGESTS}")
    for rel in sorted(set(listed) - present):
        findings.append(f"{rel}: listed in {DIGESTS} but missing")
    for rel in sorted(present & set(listed)):
        if sha256((tree / rel).read_bytes()) != listed[rel]:
            findings.append(f"{rel}: changed (sha256 differs from {DIGESTS})")
    return findings


class VendoredCopyTests(unittest.TestCase):
    def test_vendored_copy_matches_digests_file_list_and_pin(self):
        self.assertTrue(VENDOR.is_dir(), "tools/guildhub/vendor/v1 is missing")
        self.assertEqual(tree_findings(VENDOR), [])

    def test_digests_txt_is_the_pinned_file(self):
        self.assertEqual(sha256((VENDOR / DIGESTS).read_bytes()), DIGESTS_SHA256)

    def test_copy_has_the_68_files_the_hub_ships_and_the_refuse_family_copies(self):
        files = sorted(p.relative_to(VENDOR).as_posix() for p in VENDOR.rglob("*") if p.is_file() or p.is_symlink())
        self.assertEqual(len(files), 68)
        for rel in (".gitattributes", DIGESTS, "README.md", "catalog.json", "envelope.schema.json", "fixtures/EXPECTED.json",
                    "fixtures/valid/share.json", "fixtures/refuse-family/SOURCE.txt"):
            self.assertIn(rel, files)
        listed = [line.split("  ", 1)[1] for line in (VENDOR / DIGESTS).read_text(encoding="utf-8").splitlines()]
        self.assertEqual(sorted(set(files) - {DIGESTS}), sorted(listed))

    def test_folder_gitattributes_turns_off_line_ending_conversion(self):
        lines = (VENDOR / ".gitattributes").read_bytes().split(b"\n")
        self.assertIn(b"* -text", lines)

    def test_no_app_file_inside_the_vendored_folder(self):
        for name in ("SOURCE.md", "v1.SOURCE.md", "__init__.py", "reader.py"):
            self.assertFalse((VENDOR / name).exists(), name)

    def test_provenance_sits_next_to_the_folder_and_records_both_pins(self):
        self.assertTrue(SOURCE.is_file(), "tools/guildhub/vendor/v1.SOURCE.md is missing")
        text = SOURCE.read_text(encoding="utf-8")
        self.assertIn(HUB_SHA, text)
        self.assertIn(DIGESTS_SHA256, text)
        self.assertIn("runeops/kitguide-hub", text)
        self.assertIn("formats/guildhub/v1/", text)

    def test_reader_carries_the_same_pins(self):
        from guildhub import reader
        self.assertEqual(reader.HUB_SHA, HUB_SHA)
        self.assertEqual(reader.DIGESTS_SHA256, DIGESTS_SHA256)
        self.assertEqual(Path(reader.VENDOR_DIR).resolve(), VENDOR.resolve())
        # The reader's own catalog pin is the DIGESTS.txt line for catalog.json, so the two pins cannot drift apart.
        listed = dict(reversed(line.split("  ", 1)) for line in (VENDOR / DIGESTS).read_text(encoding="utf-8").splitlines())
        self.assertEqual(reader.CATALOG_SHA256, listed["catalog.json"])

    def test_refuse_family_fixtures_are_byte_copies_of_the_vendored_examples(self):
        names = sorted(p.name for p in REFUSE.glob("*.json"))
        self.assertEqual(names, sorted(p.name for p in EXAMPLES.glob("*.json")))
        for name in names:
            with self.subTest(name=name):
                self.assertEqual((REFUSE / name).read_bytes(), (EXAMPLES / name).read_bytes())

    def test_refuse_family_source_names_the_pin_and_the_copied_bytes(self):
        text = (REFUSE / "SOURCE.txt").read_text(encoding="utf-8")
        self.assertIn(f"kitguide-data@{KITGUIDE_DATA_SHA}", text)
        listed = dict(reversed(line.split("  ", 1)) for line in text.splitlines() if DIGEST_LINE.match(line))
        for name in sorted(p.name for p in REFUSE.glob("*.json")):
            with self.subTest(name=name):
                self.assertEqual(listed[f"examples/{name}"], sha256((REFUSE / name).read_bytes()))
        self.assertIn(KITGUIDE_DATA_SHA, SOURCE.read_text(encoding="utf-8"))


class DriftCheckTests(unittest.TestCase):
    """The check itself fails on a bad copy. Each case mutates a temp copy, never the repository."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tree = Path(self._tmp.name) / "v1"
        shutil.copytree(VENDOR, self.tree, symlinks=True)
        self.assertEqual(tree_findings(self.tree), [], "the clean temp copy must pass first")

    def assertFlags(self, expected_fragment):
        findings = tree_findings(self.tree)
        self.assertTrue(findings, "a bad copy passed the drift check")
        self.assertTrue(any(expected_fragment in f for f in findings), findings)

    def test_a_changed_byte_fails(self):
        path = self.tree / "fixtures" / "valid" / "share.json"
        data = bytearray(path.read_bytes())
        data[10] ^= 0x01
        path.write_bytes(bytes(data))
        self.assertFlags("fixtures/valid/share.json: changed")

    def test_a_refuse_family_fixture_that_diverges_from_digests_fails(self):
        for name in sorted(p.name for p in REFUSE.glob("*.json")):
            with self.subTest(name=name):
                path = self.tree / "fixtures" / "refuse-family" / name
                original = path.read_bytes()
                path.write_bytes(original[:-1] + bytes([original[-1] ^ 0x01]))
                self.assertFlags(f"fixtures/refuse-family/{name}: changed")
                path.write_bytes(original)
                self.assertEqual(tree_findings(self.tree), [])

    def test_a_changed_catalog_fails(self):
        with open(self.tree / "catalog.json", "ab") as stream:
            stream.write(b"\n")
        self.assertFlags("catalog.json: changed")

    def test_crlf_conversion_fails(self):
        path = self.tree / "README.md"
        path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
        self.assertFlags("README.md: changed")

    def test_an_added_file_fails(self):
        (self.tree / "fixtures" / "valid" / "extra.json").write_bytes(b"{}\n")
        self.assertFlags("fixtures/valid/extra.json: not listed")

    def test_an_added_dotfile_fails(self):
        (self.tree / ".hidden").write_bytes(b"x")
        self.assertFlags(".hidden: not listed")

    def test_a_removed_file_fails(self):
        (self.tree / "fixtures" / "canary" / "email.json").unlink()
        self.assertFlags("fixtures/canary/email.json: listed in DIGESTS.txt but missing")

    def test_a_removed_digests_file_fails(self):
        (self.tree / DIGESTS).unlink()
        self.assertFlags("DIGESTS.txt: missing")

    def test_a_matched_rewrite_of_a_file_and_its_digest_line_fails_on_the_pin(self):
        path = self.tree / "catalog.json"
        old = sha256(path.read_bytes())
        path.write_bytes(path.read_bytes() + b"\n")
        digests = self.tree / DIGESTS
        digests.write_bytes(digests.read_bytes().replace(old.encode(), sha256(path.read_bytes()).encode()))
        findings = tree_findings(self.tree)
        self.assertEqual(findings, ["DIGESTS.txt: sha256 differs from the pin"])
        # Without the pin the rewrite would pass, which is why the pin exists.
        self.assertEqual(tree_findings(self.tree, pinned_digests_sha256=sha256(digests.read_bytes())), [])

    def test_a_malformed_or_crlf_digests_file_fails(self):
        digests = self.tree / DIGESTS
        original = digests.read_bytes()
        digests.write_bytes(original.replace(b"  ", b" ", 1))
        self.assertFlags("DIGESTS.txt:1: malformed line")
        digests.write_bytes(original.replace(b"\n", b"\r\n"))
        self.assertFlags("DIGESTS.txt: not LF-terminated lines")

    def test_a_symlink_fails(self):
        try:
            os.symlink(self.tree / "catalog.json", self.tree / "fixtures" / "link.json")
        except (OSError, NotImplementedError) as error:  # Windows without the symlink privilege
            self.skipTest(f"symlinks unavailable here: {error}")
        self.assertFlags("fixtures/link.json: symlink")


if __name__ == "__main__":
    unittest.main()
