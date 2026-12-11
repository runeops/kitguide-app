"""Rust toolchain floor (the prerequisite for sign-in: the siwc crate needs Rust 1.89 and the locked Tauri crates need 1.90).
Offline: reads Cargo.toml, the workflows and the owner's local build script; it runs no Rust."""
from pathlib import Path
import re
import tomllib
import unittest

ROOT = Path(__file__).resolve().parents[1]
CRATE = ROOT / "tools/desktop/src-tauri"
FLOOR = "1.90"


def version(text):
    return tuple(int(part) for part in text.split("."))


class RustFloor(unittest.TestCase):
    def test_the_crate_declares_the_floor(self):
        text = (CRATE / "Cargo.toml").read_text(encoding="utf-8")
        self.assertEqual(tomllib.loads(text)["package"]["rust-version"], FLOOR)
        self.assertGreaterEqual(version(FLOOR), (1, 89))
        self.assertEqual(len(re.findall(r"(?m)^\s*rust-version\s*=", text)), 1)

    def test_nothing_pins_an_older_toolchain(self):
        chosen = []
        for workflow in sorted((ROOT / ".github/workflows").glob("*.yml")):
            chosen += re.findall(r"--default-toolchain[ =](\S+)", workflow.read_text(encoding="utf-8"))
        self.assertTrue(chosen)
        for name in chosen:
            if not name.startswith("stable"):
                self.assertRegex(name, r"^\d+\.\d+(\.\d+)?(-|$)")
                self.assertGreaterEqual(version(name.split("-")[0]), version(FLOOR), name)
        for folder in (CRATE, *CRATE.relative_to(ROOT).parents):
            for pin in ("rust-toolchain", "rust-toolchain.toml"):
                self.assertFalse((ROOT / folder / pin).exists(), ROOT / folder / pin)

    def test_the_owner_build_script_names_the_floor(self):
        script = (ROOT / "tools/build_windows.ps1").read_text(encoding="utf-8")
        self.assertIn(f"toolchain (Rust {FLOOR} or newer) first.", script)
        self.assertEqual(re.findall(r"Rust (\d+\.\d+) or newer", script), [FLOOR])


if __name__ == "__main__":
    unittest.main()
