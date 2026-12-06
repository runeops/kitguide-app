"""Windows integration, independent of Python or Codex installed by the player."""
import os
from pathlib import Path
import re
import subprocess
import json
import sys
import time

from addon_files import LinkedPath, StewardError, canonical_path, location_keys, process_matches
from portable_steward.library import Game, require, windows_query


def browsers():
    from portable_steward.publisher_browser import detect
    return [row["name"] for row in detect()]


def launcher():
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, r"battlenet\shell\open\command") as key:
            command = winreg.QueryValueEx(key, None)[0]
    except OSError:
        command = None  # No registered battlenet: handler.
    match = re.match(r'^"([^"\r\n]+)"\s', command) if isinstance(command, str) else None
    require(match is not None, "Install or repair Battle.net to use Update All & Play.")
    try:
        # KG-01c: links refused on the registered spelling, then the long form, so an 8.3 leaf is still Battle.net.exe.
        path = canonical_path(match[1])
    except LinkedPath:
        raise
    except StewardError:
        path = None  # Relative or missing.
    require(path is not None and path.name.casefold() == "battle.net.exe" and path.is_file(),
            "Battle.net's registered launcher is unavailable.")
    product = windows_query('(Get-Item -LiteralPath $env:ADDONWELL_LAUNCHER).VersionInfo.ProductName', ADDONWELL_LAUNCHER=str(path))
    require(product.strip() == "Battle.net", "Windows did not identify the registered Battle.net application.")
    return path


def game_executable(game):
    """KG-01c: the selected Wow.exe in its canonical spelling (a link is refused); as selected when it cannot be
    canonicalized (missing or not absolute)."""
    executable = game.root / "Wow.exe"
    try:
        return canonical_path(executable)
    except LinkedPath:
        raise
    except StewardError:
        return executable


def running_game(game):
    # KG-01c: Wow.exe is already a valid 8.3 name, so PowerShell narrows by name; the path compare happens here, in
    # every spelling of both sides (an 8.3 ExecutablePath or selected root cannot hide the running game).
    raw = windows_query("@(Get-CimInstance Win32_Process -ErrorAction Stop | Where-Object { $_.Name -eq 'Wow.exe' } | "
                        "Select-Object ProcessId,ExecutablePath) | ConvertTo-Json -Compress")
    rows = json.loads(raw or "[]")
    rows = [rows] if isinstance(rows, dict) else rows
    files = location_keys(game.root / "Wow.exe")  # As selected and canonical.
    return [row for row in rows if process_matches(row.get("ExecutablePath"), files=files, fail_closed=False)]


def launcher_play(executable, game):
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
    script = base / "portable_steward/battle_net_play.ps1"
    return windows_query(script.read_text(encoding="utf-8"), ADDONWELL_LAUNCHER=str(executable),
                         ADDONWELL_GAME_EXE=str(game_executable(game)))


def launch(game, progress=None):
    progress = progress or (lambda *a, **k: None)
    require(Game.find(game.root).same_installation(game), "WoW changed. Choose its installation again before launching.")
    if running_game(game):
        return {"message": "WoW Forever is already running.", "already_running": True, "observed": True}
    executable = launcher()
    # Battle.net parses its raw command line; retain the documented value quotes.
    subprocess.Popen(subprocess.list2cmdline([str(executable)]) + ' --exec="launch WoWF"', cwd=executable.parent,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    start, invoked = time.monotonic(), False
    while time.monotonic() - start < 90:
        rows = running_game(game)
        if rows:
            return {"message": "WoW Forever is running. Enjoy your adventure.", "requested": True, "observed": True,
                    "processes": rows, "via": "battle.net", "play_invoked": invoked}
        elapsed = time.monotonic() - start
        progress("launching", message="Waiting for Battle.net to start WoW Forever", elapsed_seconds=int(elapsed))
        if elapsed >= 15 and not invoked:
            result = launcher_play(executable, game)
            invoked = result in ("play_invoked", "already_running")
        time.sleep(2)
    return {"message": "Your addons are ready. Battle.net needs attention—check sign-in or its Play button.",
            "requested": True, "observed": False, "needs_attention": True, "play_invoked": invoked}
