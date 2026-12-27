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
    """Seed a scenario's library/: home/ into the profile home, game/ into <profile>/game, an empty Wow.exe there, and answer its build."""
    shutil.copytree(library / "home", home, dirs_exist_ok=True)
    shutil.copytree(library / "game", profile / "game")
    (profile / "game" / "_forever_" / "Wow.exe").write_bytes(b"")
    if str(root / "tools") not in sys.path:
        sys.path.insert(0, str(root / "tools"))
    import portable_steward.library as lib
    game = str(lib.canonical_path((profile / "game" / "_forever_").absolute()))
    saved, = (home / "libraries").glob("*.json")
    saved.rename(saved.with_name(f"{lib.library_key(game)}.json"))
    config = home / "desktop.json"
    settings = json.loads(config.read_text(encoding="utf-8")) if config.is_file() else {}
    config.write_text(json.dumps(dict(settings, game=game), indent=2) + "\n", encoding="utf-8")
    build, = {f[2] for f in (l.split("|") for l in (profile / "game" / ".build.info").read_text(encoding="utf-8-sig").splitlines()[1:]) if f[1:2] == ["1"] and f[3:4] == ["wowf"]}
    real, exe = lib.windows_query, Path(game) / "Wow.exe"
    lib.windows_query = lambda script, **env: build if Path(env.get("STEWARD_GAME_EXE", "")).resolve() == exe else real(script, **env)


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


def old_home(folder, profile, home):
    """Exactly home-moved and home-stopped: a synthetic old app ID folder inside the profile for --migrate-from. home-stopped's
    new folder already has a file of its own, so the gate answers conflict. Any other scenario starts with no old folder."""
    if folder not in ("home-moved", "home-stopped"):
        return []
    (old := profile.absolute() / "old-id").mkdir()
    (old / "synthetic-note.txt").write_text("synthetic e2e file\n", encoding="utf-8")
    (old / "writer.lock").write_bytes(b"")  # never copied; the no-op lock never opens it
    if folder == "home-stopped":
        (home / "synthetic-own.txt").write_text("synthetic e2e file\n", encoding="utf-8")
    return ["--migrate-from", str(old)]


def main():
    parser = argparse.ArgumentParser()
    for name in ("--scenario", "--profile"):
        parser.add_argument(name, required=True)
    args = parser.parse_args()
    paths = prepare_profile(args.scenario, args.profile)
    os.environ["HOME"] = os.environ["USERPROFILE"] = str(paths["user"])  # feature_exchange.inbox_directory
    sys.path.insert(0, str(ROOT / "tools"))
    import desktop_bridge
    if Path(args.scenario).resolve().parent.name == "guild-sharing-error":  # exactly this folder: its read fails, so the App shows the error banner
        def refuse_sharing_status(_self):
            raise RuntimeError("Synthetic e2e failure: the guild sharing status read failed.")
        desktop_bridge.Desktop.guild_sharing_status = refuse_sharing_status
    if Path(args.scenario).resolve().parent.name == "coach-signin":  # exactly this folder: the shell's signed-out status answer, so Today shows the sign-in block
        engine_request = desktop_bridge.Desktop.request
        desktop_bridge.Desktop.request = lambda self, action, payload: {"state": "signed_out"} if action == "coach_signin_status" else engine_request(self, action, payload)
    if Path(args.scenario).resolve().parent.name == "coach-today-chat":  # exactly this folder: the shell's signed-in status answer, so Today opens the Coach chat card
        today_request = desktop_bridge.Desktop.request
        desktop_bridge.Desktop.request = lambda self, action, payload: {"state": "signed_in"} if action == "coach_signin_status" else today_request(self, action, payload)
    if Path(args.scenario).resolve().parent.name == "guild-pairing":  # exactly this folder: a configured hub, nothing paired, so the Guild tab shows the pairing form
        pairing_request = desktop_bridge.Desktop.request
        ready = {"state": "ready", "reason": None, "next": None, "member_status": None, "retry_after_s": None, "configured": True, "guild_id": None, "key": "none"}
        desktop_bridge.Desktop.request = lambda self, action, payload: dict(ready) if action == "guild_pairing_status" else pairing_request(self, action, payload)
    if Path(args.scenario).resolve().parent.name == "guild-consent":  # exactly this folder: configured and paired, not granted; the preview stays real
        consent_request = desktop_bridge.Desktop.request
        unshared = {"state": "ready", "reason": None, "configured": True, "paired": True, "key": "present", "local_granted": False, "pending_revoke": False}
        desktop_bridge.Desktop.request = lambda self, action, payload: dict(unshared) if action == "guild_consent_status" else consent_request(self, action, payload)
    if Path(args.scenario).resolve().parent.name == "guild-forget":  # exactly this folder: configured and paired, nothing pending, no receipt
        forget_request = desktop_bridge.Desktop.request
        paired = {"state": "ready", "reason": None, "configured": True, "paired": True, "key": "present", "pending_forget": False, "receipt": None}
        desktop_bridge.Desktop.request = lambda self, action, payload: dict(paired) if action == "guild_forget_status" else forget_request(self, action, payload)
    if (folder := Path(args.scenario).resolve().parent).name == "guild-matrix-members":  # exactly this folder: a ready guild_matrix_view, read from its own JSON
        matrix_request, matrix = desktop_bridge.Desktop.request, (folder / "guild-matrix-view.json").read_text(encoding="utf-8")
        desktop_bridge.Desktop.request = lambda self, action, payload: json.loads(matrix) if action == "guild_matrix_view" else matrix_request(self, action, payload)
    @contextlib.contextmanager
    def no_lock(_path):
        yield
    desktop_bridge.exclusive = desktop_bridge.exclusive_existing = no_lock  # the real old lock is test_home_migration_wiring's job
    sys.argv = ["desktop_bridge.py", "--home", str(paths["home"]), *old_home(Path(args.scenario).resolve().parent.name, Path(args.profile), paths["home"])]
    desktop_bridge.main()


if __name__ == "__main__":
    main()
