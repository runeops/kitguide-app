"""Exercise the frozen engine with no Python, Node, Codex or inherited state.

This is not a different Windows account or real publisher installation test.
"""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
engine = ROOT / "tools/desktop/src-tauri/binaries/addonwell-engine-x86_64-pc-windows-msvc.exe"


def exchange(home, env, *requests):
    body = "".join(json.dumps({"id": index, "action": action, "payload": payload}) + "\n"
                   for index, (action, payload) in enumerate(requests, 1))
    result = subprocess.run([str(engine), "--home", str(home)], input=body, capture_output=True,
                            encoding="utf-8", env=env, timeout=110)
    if result.returncode:
        raise RuntimeError(result.stderr or f"Engine exited {result.returncode}")
    replies = [row for line in result.stdout.splitlines()
               if (row := json.loads(line)).get("event") != "progress"]
    assert [row["id"] for row in replies] == list(range(1, len(requests) + 1)), replies
    assert all(row["ok"] for row in replies), replies
    return [row["data"] for row in replies]


def fixture_game(root, system):
    """Use a copied version resource to exercise selection without a game executable."""
    powershell = system / "WindowsPowerShell/v1.0/powershell.exe"
    game = root / "Fixture games" / "_forever_"
    game.mkdir(parents=True)
    executable = game / "Wow.exe"
    env = {**os.environ, "ADDONWELL_VERSION_FIXTURE": str(executable)}
    # Some Windows executables need their adjacent language resource to report a version.
    # Read the disposable copy, which the engine will inspect without launching it.
    for original in (powershell, system / "kernel32.dll", system / "ntdll.dll"):
        shutil.copyfile(original, executable)
        text = subprocess.check_output([str(powershell), "-NoProfile", "-NonInteractive", "-Command",
                                        "(Get-Item -LiteralPath $env:ADDONWELL_VERSION_FIXTURE).VersionInfo.FileVersion"],
                                       env=env, encoding="utf-8", timeout=20)
        if match := re.search(r"\b\d+\.\d+\.\d+\.\d+\b", text):
            version = match[0]
            break
    else:
        raise RuntimeError("No disposable Windows version resource was available to test client selection.")
    (game.parent / ".build.info").write_text(f"Product|Active|Version\nwowf|1|{version}\n", encoding="utf-8")
    major, minor, patch, _ = map(int, version.split("."))
    return game, str(major * 10000 + minor * 100 + patch)


def fixture_zip(root, interface, version):
    path = root / f"Fixture-{version}.zip"
    with ZipFile(path, "w") as archive:
        archive.writestr("Fixture/Fixture.toc", f"## Interface: {interface}\n## Title: Fixture\n## Version: {version}\n")
        archive.writestr("Fixture/main.lua", f"-- Fixture {version}")
    return path


with tempfile.TemporaryDirectory(prefix="packaged-", dir=ROOT / "staging/windows-build") as temporary:
    root = Path(temporary)
    home = root / "New user"
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith(("PYTHON", "CODEX", "OPENAI"))}
    system = Path(os.environ["SystemRoot"]) / "System32"
    env["PATH"] = os.pathsep.join(map(str, (system, system / "WindowsPowerShell/v1.0")))
    env["LOCALAPPDATA"] = str(root / "Local data")
    env["USERPROFILE"] = str(root / "Profile")
    state, history, job = exchange(home, env, ("snapshot", {}), ("change_history", {}), ("job_status", {}))
    assert state["game"] is None and state["packages"] == [] and state["external"] == []
    assert state["codex_available"] is False
    assert history == {"entries": []} and job is None
    assert not (home / "desktop.json").exists(), "The app preselected a game"

    game, interface = fixture_game(root, system)
    settings = game / "WTF/Fixture-settings.lua"
    settings.parent.mkdir()
    settings.write_bytes(b"-- Preserve settings\n")
    first = fixture_zip(root, interface, "1.0")
    second = fixture_zip(root, interface, "2.0")
    selected, prepared = exchange(home, env, ("choose_game", {"path": str(game)}),
                                  ("import_zip", {"path": str(first), "url": "Local ZIP"}))
    canonical = game.resolve(strict=True)  # KG-01c: the engine reports the canonical folder.
    assert selected["game"]["path"] == str(canonical) and selected["packages"] == []
    _, applied = exchange(home, env, ("apply", {"plan_id": prepared["id"]}), ("snapshot", {}))
    package, = applied["packages"]
    addon_file = game / "Interface/AddOns/Fixture/main.lua"
    assert package["version"] == "1.0" and addon_file.read_bytes() == b"-- Fixture 1.0"
    # Reopen a disposable journal captured at the folder move boundary of a removal.
    token = "d" * 32
    # KG-01e: a new collection is created under the canonical folder's key (an 8.3 selection included).
    registry = home / "libraries" / (sha256(str(canonical).casefold().encode()).hexdigest() + ".json")
    state = json.loads(registry.read_text(encoding="utf-8"))
    state["pending"] = {"token": token, "before": state["packages"][package["id"]]["folders"], "after": {},
                        "packages_before": state["packages"]}
    work = game / "Interface" / f".steward-{token}"
    (work / "old").mkdir(parents=True)
    (work / "discard").mkdir()
    addon_file.parent.rename(work / "old/Fixture")
    registry.write_text(json.dumps(state), encoding="utf-8")
    review, recovered, status = exchange(home, env, ("recovery_status", {}), ("recover", {"expected": token}),
                                         ("recovery_status", {}))
    assert review["pending"]["can_recover"] and review["pending"]["id"] == token
    assert recovered["receipt"] == token and status["pending"] is None
    assert status["last_recovered"]["id"] == token and status["last_recovered"]["folders"] == ["Fixture"]
    assert addon_file.read_bytes() == b"-- Fixture 1.0" and settings.read_bytes() == b"-- Preserve settings\n"
    assert json.loads(registry.read_text(encoding="utf-8"))["packages"] == state["packages"]
    replacement, = exchange(home, env, ("import_zip", {"path": str(second), "url": "Local ZIP", "package_id": package["id"]}))
    changed, updated, removal = exchange(home, env, ("apply", {"plan_id": replacement["id"]}), ("snapshot", {}),
                                         ("remove_plan", {"keys": [package["id"]]}))
    assert updated["packages"][0]["version"] == "2.0" and addon_file.read_bytes() == b"-- Fixture 2.0"
    assert (home / "recovery" / changed["receipt"] / "Fixture/main.lua").read_bytes() == b"-- Fixture 1.0"
    _, removed, storage = exchange(home, env, ("apply", {"plan_id": removal["id"]}),
                                   ("snapshot", {}), ("storage_summary", {}))
    assert removed["packages"] == [] and not addon_file.exists()
    assert settings.read_bytes() == b"-- Preserve settings\n"
    assert storage["archives"] == {"count": 2, "bytes": sum(file.stat().st_size for file in (first, second)), "complete": True}
    assert storage["recovery"]["count"] >= 2 and storage["recovery"]["complete"]
    history, = exchange(home, env, ("undo_history", {}))
    removed_id = history["entries"][0]["receipt"]
    assert history["entries"][0]["action"] == "remove"
    remove_review, = exchange(home, env, ("undo_preview", {"receipt": removed_id}))
    _, restored = exchange(home, env, ("undo_apply", {"receipt": removed_id, "expected": remove_review["id"]}), ("snapshot", {}))
    assert restored["packages"][0]["version"] == "2.0" and addon_file.read_bytes() == b"-- Fixture 2.0"
    update_review, = exchange(home, env, ("undo_preview", {"receipt": changed["receipt"]}))
    _, restored, remaining = exchange(home, env, ("undo_apply", {"receipt": changed["receipt"], "expected": update_review["id"]}),
                                      ("snapshot", {}), ("undo_history", {}))
    assert restored["packages"][0]["version"] == "1.0" and addon_file.read_bytes() == b"-- Fixture 1.0"
    assert remaining["entries"] == [] and settings.read_bytes() == b"-- Preserve settings\n"
    receipt = {"packaged_engine": "passed", "empty_first_launch": True, "python_node_codex_not_on_path": True,
               "offline_history_on_empty_first_launch": True, "managed_storage_summary": "passed",
               "interrupted_journal_review_and_restore": "passed",
               "completed_undo_update_and_removal": "passed",
               "offline_local_zip_lifecycle": {"install": "passed", "update": "passed", "remove": "passed",
                                               "previous_files_retained": True, "settings_preserved": True},
               "no_bundled_addons": True, "different_windows_account": "not_run", "real_publisher_and_game_acceptance": "pending"}
    (ROOT / "dist/windows-acceptance.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(receipt))
