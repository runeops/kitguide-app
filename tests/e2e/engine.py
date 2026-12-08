"""The real engine for the end-to-end gate: tools/desktop_bridge.py's own main() on a test profile, with only the msvcrt
lock (desktop_bridge.exclusive) made a no-op. Usage: python tests/e2e/engine.py --scenario <scenario.json> --profile <folder>"""
import argparse
import contextlib
import json
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MARKER = ".e2e-profile"  # a folder without it is never emptied


def load_scenario(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _safe(text, name=False):
    if not isinstance(text, str) or not text or any(bad in text for bad in ("..", "\\", ":")) or text[0] == "/" or (name and "/" in text):
        raise ValueError("The scenario lists an unsafe inbox path.")
    return text


def prepare_profile(scenario_path, profile_dir, root=ROOT):
    scenario_path, profile = Path(scenario_path).resolve(), Path(profile_dir)
    copies = []
    for item in load_scenario(scenario_path)["inbox"]:
        if "from" in item:
            copies.append((Path(root) / _safe(item["from"]), _safe(item["as"], name=True)))
        else:
            folder, _, name = _safe(item["file"]).partition("/")  # a scenario's own files live in its inbox/ folder
            copies.append((scenario_path.parent / "inbox" / _safe(name if folder == "inbox" else "", name=True), name))
    if profile.exists() and any(profile.iterdir()):
        if not (profile / MARKER).is_file():
            raise ValueError(f"Refusing to empty a folder that has no {MARKER} marker.")
        shutil.rmtree(profile)
    paths = {"home": profile / "home", "user": profile / "user", "inbox": profile / "user" / "Downloads" / "Waypoint"}
    for folder in (paths["home"], paths["inbox"]):
        folder.mkdir(parents=True, exist_ok=True)
    (profile / MARKER).write_text("end-to-end gate profile\n", encoding="utf-8")
    for source, name in copies:
        shutil.copyfile(source, paths["inbox"] / name)
    return paths


def main():
    parser = argparse.ArgumentParser()
    for name in ("--scenario", "--profile"):
        parser.add_argument(name, required=True)
    args = parser.parse_args()
    paths = prepare_profile(args.scenario, args.profile)
    os.environ["HOME"] = os.environ["USERPROFILE"] = str(paths["user"])  # feature_exchange.inbox_directory
    sys.path.insert(0, str(ROOT / "tools"))
    import desktop_bridge
    @contextlib.contextmanager
    def no_lock(_path):
        yield
    desktop_bridge.exclusive = no_lock
    sys.argv = ["desktop_bridge.py", "--home", str(paths["home"])]
    desktop_bridge.main()


if __name__ == "__main__":
    main()
