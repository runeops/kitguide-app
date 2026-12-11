"""The real engine for the end-to-end gate: tools/desktop_bridge.py's own main() on a test profile, with only the msvcrt
lock (desktop_bridge.exclusive) made a no-op. Usage: python tests/e2e/engine.py --scenario <scenario.json> --profile <folder>"""
import argparse
import contextlib
import json
import os
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MARKER = ".e2e-profile"  # a folder without it is never emptied
PART = r"(?!(?i:con|prn|aux|nul|com\d|lpt\d)(?:[./]|$))[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?"  # one path part, never a Windows device name
SAFE = re.compile(rf"(?!.*\.\.){PART}(?:/{PART})*")  # relative, "/" only: no drive, backslash, "..", leading "/", space or trailing dot


def load_scenario(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def source_path(scenario_path, item, root=ROOT):
    """The only way an inbox entry becomes a file: (inbox name, source). Raises ValueError before anything is read, copied or emptied."""
    own = "from" not in item  # the scenario's own file (inbox/<name>); otherwise a vendored repo file
    rel, base = (item.get("file"), Path(scenario_path).parent) if own else (item["from"], Path(root))
    name = str(rel).partition("/")[2] if own else item.get("as")
    ok = all(isinstance(text, str) and SAFE.fullmatch(text) for text in (rel, name)) and "/" not in name and (not own or rel.startswith("inbox/"))
    if not ok or not (base / rel).resolve().is_relative_to(base.resolve()):
        raise ValueError("The scenario lists an unsafe inbox path.")
    return name, base / rel


def seed_library(library, profile, home, root=ROOT):
    """A scenario's library/ folder: a synthetic game folder (game/) and a saved collection (home/), copied into the fresh profile.
    desktop.json points at the copied _forever_ folder and the one collection file takes that folder's library key. No Game.find."""
    shutil.copytree(library / "home", home, dirs_exist_ok=True)
    shutil.copytree(library / "game", profile / "game")
    if str(root / "tools") not in sys.path:
        sys.path.insert(0, str(root / "tools"))
    from portable_steward.library import canonical_path, library_key
    game = str(canonical_path((profile / "game" / "_forever_").absolute()))
    saved, = (home / "libraries").glob("*.json")
    saved.rename(saved.with_name(f"{library_key(game)}.json"))
    config = home / "desktop.json"
    settings = json.loads(config.read_text(encoding="utf-8")) if config.is_file() else {}
    config.write_text(json.dumps(dict(settings, game=game), indent=2) + "\n", encoding="utf-8")


def prepare_profile(scenario_path, profile_dir, root=ROOT):
    scenario_path, profile = Path(scenario_path).resolve(), Path(profile_dir)
    copies = [source_path(scenario_path, item, root) for item in load_scenario(scenario_path)["inbox"]]
    library = scenario_path.parent / "library"
    if library.is_dir() and len(list((library / "home" / "libraries").glob("*.json"))) != 1:
        raise ValueError("A library/ folder needs exactly one saved collection in home/libraries.")
    if profile.exists() and any(profile.iterdir()):
        if not (profile / MARKER).is_file():
            raise ValueError(f"Refusing to empty a folder that has no {MARKER} marker.")
        shutil.rmtree(profile)
    paths = {"home": profile / "home", "user": profile / "user", "inbox": profile / "user" / "Downloads" / "Waypoint"}
    for folder in (paths["home"], paths["inbox"]):
        folder.mkdir(parents=True, exist_ok=True)
    (profile / MARKER).write_text("end-to-end gate profile\n", encoding="utf-8")
    if library.is_dir():
        seed_library(library, profile, paths["home"], root)
    for name, source in copies:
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
