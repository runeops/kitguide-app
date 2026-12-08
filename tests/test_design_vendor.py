"""The vendored front-door design tokens stay pinned (design.lock.json, design/vendor/check-consumer)."""
from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "tools" / "desktop" / "src"
DESIGN_REF = "7d47f4d17793bb751fb6d31d7019707ad4e6fa68"
TOKENS_SHA256 = "ec5f67ef312dac0495c9caf4da8ec8cae6090ac3311869b595a765dffc031fd5"
CHECKER_SHA256 = "2c11e9e804aad22bd1534d20ab0f7cf27c9b94a283731dc9f54d0132fb581e69"
PINNED = {"design/vendor/tokens.css": TOKENS_SHA256, "design/vendor/check-consumer": CHECKER_SHA256,
          "tools/desktop/src/tokens.css": TOKENS_SHA256}
OLD_VALUES = {"--bg": "#101c23", "--surface": "#1b2d36", "--border": "#3d515b",
              "--text": "#e1e8eb", "--muted": "#a7bec8", "--gold": "#d6bd85"}


def lf_bytes(path):
    return Path(path).read_bytes().replace(b"\r\n", b"\n")


def pin_check(root):
    return subprocess.run([sys.executable, "-I", "-B", "design/vendor/check-consumer", "--root", str(root),
                           "--lock", "design.lock.json", "--no-hex"], cwd=ROOT, capture_output=True, text=True)


def undefined_vars(src):
    declared = {m for name in ("tokens.css", "style.css")
                for m in re.findall(r"(--[\w-]+)\s*:", (src / name).read_text(encoding="utf-8"))}
    used = {m for path in [*src.glob("*.css"), *src.glob("*.tsx")]
            for m in re.findall(r"var\(\s*(--[\w-]+)", path.read_text(encoding="utf-8"))}
    return used - declared


class DesignVendorTests(unittest.TestCase):
    def tree_copy(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        shutil.copytree(ROOT / "design", root / "design")
        shutil.copy2(ROOT / "design.lock.json", root)
        shutil.copytree(SRC, root / "tools/desktop/src")
        return root

    def test_pin_check_passes_on_real_tree_and_crlf_copy(self):
        result = pin_check(ROOT)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        root = self.tree_copy()
        (root / "tools/desktop/src/tokens.css").write_bytes(lf_bytes(SRC / "tokens.css").replace(b"\n", b"\r\n"))
        self.assertEqual(pin_check(root).returncode, 0)

    def test_pin_check_fails_on_tamper(self):
        for rel in ("tools/desktop/src/tokens.css", "design/vendor/tokens.css", "design/vendor/check-consumer"):
            with self.subTest(rel=rel):
                root, missing = self.tree_copy(), rel.endswith("consumer")
                if missing:  # the lock lists a file that is not there
                    (root / rel).unlink()
                else:  # one byte changed
                    (root / rel).write_bytes((root / rel).read_bytes().replace(b"--bg:#101c23", b"--bg:#101c24"))
                self.assertIn(pin_check(root).returncode, {1, 2} if missing else {1})

    def test_lock_pins_ref_files_and_hashes(self):
        lock = json.loads((ROOT / "design.lock.json").read_text(encoding="utf-8"))
        self.assertRegex(lock["ref"], r"^[0-9a-f]{40}$")
        self.assertEqual((lock["source"], lock["ref"], lock["hexIgnore"]), ("runeops/kitguide", DESIGN_REF, []))
        self.assertEqual({rel: meta["sha256"] for rel, meta in lock["files"].items()}, PINNED)
        for rel, digest in PINNED.items():
            self.assertEqual(sha256(lf_bytes(ROOT / rel)).hexdigest(), digest, rel)
        self.assertEqual(lf_bytes(SRC / "tokens.css"), lf_bytes(ROOT / "design/vendor/tokens.css"))

    def test_old_names_keep_values(self):  # look-identical: the six names pages already use
        text = (SRC / "tokens.css").read_text(encoding="utf-8")
        self.assertEqual({n: re.search(re.escape(n) + r":([^;]+);", text).group(1) for n in OLD_VALUES}, OLD_VALUES)

    def test_every_var_is_defined(self):
        self.assertEqual(undefined_vars(SRC), set())
        with TemporaryDirectory() as directory:
            copy = Path(directory) / "src"
            shutil.copytree(SRC, copy)
            (copy / "Typo.tsx").write_text('<p style={{ color: "var(--suface)" }} />\n', encoding="utf-8")
            self.assertEqual(undefined_vars(copy), {"--suface"})


if __name__ == "__main__":
    unittest.main()
