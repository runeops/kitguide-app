"""No word token in the vendored contract is the owner's first name.

The name itself is never written in this repository. Only the sha256 of its lowercased form is pinned, and each
lowercased word token under contract/ (plus the byte copies of the vendored examples) is hashed and compared.
"""
from hashlib import sha256
from pathlib import Path
import re
import shutil
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
CONTRACT_ROOT = ROOT / "contract"
# Byte copies of contract/waypoint-v1/examples kept elsewhere in the repo.
COPIES = (ROOT / "tests" / "fixtures" / "waypoint-outbox",
          ROOT / "tools" / "guildhub" / "vendor" / "v1" / "fixtures" / "refuse-family")
# sha256 of the owner's lowercased first name (Kitguide Lead ruling 2026-12-06).
OWNER_FIRST_NAME_SHA256 = "d2653ff7cbb2d8ff129ac27ef5781ce68b2558c41a74af1f2ddca635cbeef07d"
# Unicode letters and digits; underscores and apostrophes split tokens.
WORD = re.compile(r"[^\W_]+")


def token_digest(token):
    return sha256(token.lower().encode("utf-8")).hexdigest()


def files_with_banned_token(root, banned=frozenset({OWNER_FIRST_NAME_SHA256})):
    """Relative POSIX paths of files under `root` holding a word token whose digest is banned. Names no content."""
    root = Path(root)
    hits = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        text = path.read_bytes().decode("utf-8", errors="replace")
        if any(token_digest(token) in banned for token in WORD.findall(text)):
            hits.append(path.relative_to(root).as_posix())
    return hits


class ContractNameTests(unittest.TestCase):
    def test_contract_tree_has_no_owner_first_name_token(self):
        self.assertTrue((CONTRACT_ROOT / "waypoint-v1").is_dir())
        self.assertEqual(files_with_banned_token(CONTRACT_ROOT), [])

    def test_example_copies_have_no_owner_first_name_token(self):
        for folder in COPIES:
            with self.subTest(folder=folder.name):
                self.assertTrue(folder.is_dir())
                self.assertEqual(files_with_banned_token(folder), [])

    def test_a_planted_banned_token_fails_the_scan(self):
        # A synthetic token stands in for the name: its digest is computed here and banned for this test only.
        token = "".join(chr(ord("q") + step % 5) for step in range(6))
        banned = frozenset({OWNER_FIRST_NAME_SHA256, token_digest(token)})
        with tempfile.TemporaryDirectory() as tmp:
            tree = Path(tmp) / "contract"
            shutil.copytree(CONTRACT_ROOT, tree)
            self.assertEqual(files_with_banned_token(tree, banned), [], "the clean copy must pass first")
            planted = tree / "waypoint-v1" / "companion" / "schema" / "planted.json"
            planted.parent.mkdir(parents=True, exist_ok=True)
            for spelling in (token, token.upper(), token.title() + "'s", "x_" + token, "é" + " " + token + "."):
                with self.subTest(spelling=spelling):
                    planted.write_text('{"description": "rows for ' + spelling + ' only"}\n', encoding="utf-8")
                    self.assertEqual(files_with_banned_token(tree, banned), ["waypoint-v1/companion/schema/planted.json"])
            planted.write_bytes(b"\xff\xfe " + token.encode() + b"\n")  # not UTF-8: still scanned, no crash
            self.assertEqual(files_with_banned_token(tree, banned), ["waypoint-v1/companion/schema/planted.json"])
            planted.unlink()
            self.assertEqual(files_with_banned_token(tree, banned), [])

    def test_the_digest_is_of_one_lowercased_token(self):
        self.assertRegex(OWNER_FIRST_NAME_SHA256, r"^[0-9a-f]{64}$")
        self.assertEqual(token_digest("Abc"), token_digest("aBC"))
        self.assertEqual(WORD.findall("a_b c'd été-9"), ["a", "b", "c", "d", "été", "9"])


if __name__ == "__main__":
    unittest.main()
