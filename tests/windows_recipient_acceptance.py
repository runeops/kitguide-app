"""AW-09 recipient harness: run by a person signed in to a DIFFERENT Windows account. Windows only.

Builder account, once:   python tests/windows_recipient_acceptance.py --write-builder-identity builder.json
                             (--game-installation <path> for each game installation of the builder | --no-game-installations)
Recipient account:       python tests/windows_recipient_acceptance.py --builder-identity builder.json --out run/receipt.json
                             --installation <the recipient's game installation> [--shared-game-install]
                             [--appx-all-users <elevated Get-AppxPackage -AllUsers inventory>]

Run it BEFORE installing Kitguide or opening any browser on the recipient account. It scans for inherited
records (including leftover browser runtimes in the temp folders), credentials (including any browser profile
folder and Windows Vault entries) and Codex (installed-package inventories, PATH), drives a copy of the packaged
engine against a disposable installation and local ZIP fixtures, and records those cases as engine_test evidence
only. --shared-game-install must match the computed overlap with the builder's game installations. The receipt carries a
random run_id that every JSON artifact repeats, and provenance harness_partial, which never passes the
gate. Native UI, real transaction and runtime cases stay not_run with a checklist; attach their typed
evidence (see docs/WINDOWS-ACCEPTANCE.md), then run `python tools/windows_acceptance.py gate run/receipt.json`.
Not collected by unittest (no test_ prefix).
"""
import argparse
import csv
from datetime import datetime
from hashlib import sha256
import json
import ntpath
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import windows_acceptance as wa  # noqa: E402

ENGINE = ROOT / "tools/desktop/src-tauri/binaries/addonwell-engine-x86_64-pc-windows-msvc.exe"
POWERSHELL = Path(os.environ.get("SystemRoot", "C:\\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
# Installed-package inventories as strict JSON arrays (always an array, even of one or none). Exit 3 = command absent.
APPX = "ConvertTo-Json -Compress -InputObject @(Get-AppxPackage{} | Select-Object Name, PackageFamilyName, InstallLocation)"
GET_PACKAGE = ("if (-not (Get-Command Get-Package -ErrorAction SilentlyContinue)) { exit 3 }; "
               "ConvertTo-Json -Compress -InputObject @(Get-Package | Select-Object Name, ProviderName, Source, FullPath)")
# The order engine_cases() observes them in; everything else needs a person and stronger evidence.
ENGINE_CASES = ("first_launch_empty", "choose_installation", "choose_addon", "install", "packaged_interruption_recovery",
                "update", "protected_content_survives", "unknown_content_survives")


def identity():
    """This account's SID hash and real paths. The four app folders are derived from local and roaming data, exactly as
    the gate derives them, so the scan can only name the folders the gate expects."""
    if not all(os.environ.get(name) for name in ("USERPROFILE", "LOCALAPPDATA", "APPDATA")):
        raise SystemExit("USERPROFILE, LOCALAPPDATA and APPDATA must all be set.")
    row = next(csv.reader(subprocess.check_output(["whoami", "/user", "/fo", "csv", "/nh"], encoding="utf-8").splitlines()))
    local = os.path.realpath(os.environ["LOCALAPPDATA"])  # realpath expands 8.3 short names on Windows
    return {"account_sha256": wa.account_digest(row[1]), "profile_path": os.path.realpath(os.environ["USERPROFILE"]),
            "home_path": ntpath.join(local, wa.APP_ID), "local_data_path": local,
            "roaming_data_path": os.path.realpath(os.environ["APPDATA"])}


def write_evidence(directory, name, kind, run_id, value):
    path = directory / name
    path.write_text(json.dumps({"schema": wa.EVIDENCE_SCHEMA, "kind": kind, "run_id": run_id, **value}, indent=2) + "\n", encoding="utf-8")
    return {"path": path.relative_to(directory.parent).as_posix(), "sha256": wa.file_sha256(path), "kind": kind}


def registry_paths():
    """User- and system-scope PATH as Explorer would give them to the app; None when unreadable (unknown, not clean)."""
    import winreg
    values = []
    for hive, key in ((winreg.HKEY_CURRENT_USER, r"Environment"),
                      (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment")):
        try:
            with winreg.OpenKey(hive, key) as handle:
                values.append(winreg.ExpandEnvironmentStrings(winreg.QueryValueEx(handle, "Path")[0]))
        except FileNotFoundError:
            values.append("")
        except OSError:
            values.append(None)
    return values


def uninstall_entries():
    """The Uninstall keys of HKLM (64-bit view), HKLM WOW6432Node and HKCU as wa.scan_uninstall reads them: per hive
    [(subkey, {value: text})], a subkey whose values cannot be read as None, an unreadable hive as None."""
    import winreg
    uninstall = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
    hives = {"HKLM": (winreg.HKEY_LOCAL_MACHINE, uninstall, winreg.KEY_WOW64_64KEY),
             "HKLM-WOW6432Node": (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall",
                                  winreg.KEY_WOW64_64KEY),
             "HKCU": (winreg.HKEY_CURRENT_USER, uninstall, 0)}
    result = {}
    for label, (hive, key, view) in hives.items():
        try:
            handle = winreg.OpenKey(hive, key, 0, winreg.KEY_READ | view)
        except FileNotFoundError:  # only a hive whose Uninstall key does not exist is empty
            result[label] = []
            continue
        except OSError:
            result[label] = None
            continue
        try:
            with handle:
                rows = []
                for index in range(winreg.QueryInfoKey(handle)[0]):
                    name = winreg.EnumKey(handle, index)
                    try:
                        with winreg.OpenKey(handle, name, 0, winreg.KEY_READ | view) as sub:
                            values = {}
                            for field in wa.UNINSTALL_VALUES:
                                try:
                                    values[field] = str(winreg.QueryValueEx(sub, field)[0])
                                except FileNotFoundError:
                                    pass
                    except OSError:
                        values = None
                    rows.append((name, values))
                result[label] = rows
        except OSError:  # enumeration failed part way: unknown, not clean
            result[label] = None
    return result


def powershell(script, timeout=120):
    """Output of a -NoProfile -NonInteractive PowerShell script: wa.ABSENT when it exits 3 (its command does not exist),
    None when it fails, times out or cannot start (unknown, not clean)."""
    command = "$ErrorActionPreference = 'Stop'; [Console]::OutputEncoding = [Text.Encoding]::UTF8; " + script
    try:
        done = subprocess.run([str(POWERSHELL), "-NoProfile", "-NonInteractive", "-Command", command], capture_output=True,
                              encoding="utf-8", errors="replace", timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    return wa.ABSENT if done.returncode == 3 else done.stdout if done.returncode == 0 else None


def winget_list(timeout=180):
    """`winget list` output; wa.ABSENT when winget is not on this machine, None when it fails or times out."""
    if shutil.which("winget") is None:
        return wa.ABSENT
    try:
        done = subprocess.run(["winget", "list", "--accept-source-agreements", "--disable-interactivity"], capture_output=True,
                              encoding="utf-8", errors="replace", timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def elevated():
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, ImportError, OSError):
        return False


def codex_inventories(appx_all_users=None):
    """Every inventory wa.scan_codex reads. The all-users AppX inventory needs elevation: it is read here when elevated,
    taken from the operator's elevated inventory file when given, and otherwise left None (a finding)."""
    if appx_all_users is not None:
        try:
            machine = appx_all_users.read_bytes().decode("utf-8-sig", errors="replace")
        except OSError:
            machine = None
    else:
        machine = powershell(APPX.format(" -AllUsers")) if elevated() else None
    return {"appx-user": powershell(APPX.format("")), "appx-allusers": machine, "uninstall": uninstall_entries(),
            "get-package": powershell(GET_PACKAGE), "winget": winget_list()}


def game_installations(paths, none):
    """The builder's game installations, each named explicitly (or explicitly none), real, provably absolute folders."""
    if bool(paths) == bool(none):
        raise SystemExit("Name every game installation on this account with --game-installation <path>, "
                         "or pass --no-game-installations; never both.")
    games = [os.path.realpath(path) for path in paths]
    bad = [game for game in games if wa.windows_path_key(game) is None or not os.path.isdir(game)]
    if bad:
        raise SystemExit("Not an existing folder with a provably absolute path: " + ", ".join(bad))
    return games


def confirm_sharing(builder, installation, flagged):
    """The operator's --shared-game-install must equal the computed overlap; the harness never guesses it."""
    shared = wa.shared_installations({"installation_path": installation, "builder": builder})
    if bool(shared) != flagged:
        raise SystemExit(f"--shared-game-install is {'set' if flagged else 'not set'}, but {installation} "
                         + (f"overlaps the builder's {', '.join(shared)}." if shared else "overlaps no builder game installation."))
    return flagged


def credential_store():
    """`cmdkey /list` output, or None when it could not run or failed (unknown, not clean)."""
    try:
        done = subprocess.run(["cmdkey", "/list"], capture_output=True, encoding="utf-8", errors="replace", timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def temp_folders(recipient):
    """local\\Temp derived from the recorded identity, plus TEMP and TMP when they point elsewhere."""
    folders = [ntpath.join(recipient["local_data_path"], "Temp")]
    folders += [os.path.realpath(os.environ[name]) for name in ("TEMP", "TMP") if os.environ.get(name)]
    return list({ntpath.normcase(folder): folder for folder in folders}.values())


def scan_environment(recipient, inventories):
    roots = wa.record_roots(recipient)
    if not roots:
        raise SystemExit("LOCALAPPDATA and APPDATA must be absolute folders, neither equal to nor inside the other, to scan every app folder.")
    profile, local, roaming = recipient["profile_path"], recipient["local_data_path"], recipient["roaming_data_path"]
    return {**recipient, "roots": roots, "inherited_records": wa.scan_inherited(roots, temp_folders(recipient)),
            "credentials": wa.scan_credentials(os.environ, profile, credential_store(), local, roaming),
            "codex": wa.scan_codex(os.environ, profile, roaming, [os.environ.get("PATH", "")] + registry_paths(), inventories),
            "absent_inventories": wa.absent_inventories(inventories)}


def reply_rows(lines):
    """Stored engine reply lines (raw JSON text, as the engine_exchange evidence keeps them) as objects, progress events
    left out. ValueError names the first line that is not a JSON object."""
    rows = []
    for number, line in enumerate(lines, 1):
        try:
            row = json.loads(line)
        except (TypeError, ValueError, RecursionError):
            row = None
        if not isinstance(row, dict):
            raise ValueError(f"engine reply line {number} is not a JSON object: {str(line)[:200]!r}")
        if row.get("event") != "progress":
            rows.append(row)
    return rows


def exchange(transcript, engine, home, env, *requests):
    body = "".join(json.dumps({"id": index, "action": action, "payload": payload}) + "\n"
                   for index, (action, payload) in enumerate(requests, 1))
    result = subprocess.run([str(engine), "--home", str(home)], input=body, capture_output=True,
                            encoding="utf-8", env=env, timeout=110)
    lines = [line for line in result.stdout.splitlines() if line]
    transcript.append({"requests": body.splitlines(), "replies": lines, "exit": result.returncode})  # recorded before parsing
    try:
        replies = reply_rows(lines)
    except ValueError as error:
        raise RuntimeError(f"engine exchange failed ({result.returncode}): {error}") from None
    if (result.returncode or [row.get("id") for row in replies] != list(range(1, len(requests) + 1))
            or not all(r.get("ok") and "data" in r for r in replies)):
        raise RuntimeError(f"engine exchange failed ({result.returncode}): {result.stderr[-400:]}")
    return [row["data"] for row in replies]


def app_version(transcript):
    """The app version the first exchange's first reply (the snapshot) reports. The engine always runs, so an empty
    transcript, a malformed line, a failed reply or a missing version is a ValueError, never an invented version."""
    if not transcript:
        raise ValueError("no engine exchange was recorded")
    try:
        rows = reply_rows(transcript[0]["replies"])
    except ValueError as error:
        raise ValueError(f"the first engine exchange is unusable: {error}") from None
    if not rows:
        raise ValueError("the first engine exchange has no reply")
    if rows[0].get("ok") is not True:
        raise ValueError(f"the first engine reply is not ok: {json.dumps(rows[0])[:200]}")
    data = rows[0].get("data")
    version = data.get("version") if isinstance(data, dict) else None
    if not isinstance(version, str) or not wa.VERSION.fullmatch(version):
        raise ValueError(f"the first engine reply carries no app version: {version!r}"[:300])
    return version


def fixture_game(root, system):
    """A disposable installation whose Wow.exe is a copied Windows version resource (never launched)."""
    powershell = system / "WindowsPowerShell/v1.0/powershell.exe"
    game = root / "Fixture games" / "_forever_"
    game.mkdir(parents=True)
    executable = game / "Wow.exe"
    env = {**os.environ, "ADDONWELL_VERSION_FIXTURE": str(executable)}
    for original in (powershell, system / "kernel32.dll", system / "ntdll.dll"):
        shutil.copyfile(original, executable)
        text = subprocess.check_output([str(powershell), "-NoProfile", "-NonInteractive", "-Command",
                                        "(Get-Item -LiteralPath $env:ADDONWELL_VERSION_FIXTURE).VersionInfo.FileVersion"],
                                       env=env, encoding="utf-8", timeout=20)
        if match := re.search(r"\b\d+\.\d+\.\d+\.\d+\b", text):
            break
    else:
        raise RuntimeError("No disposable Windows version resource was available.")
    (game.parent / ".build.info").write_text(f"Product|Active|Version\nwowf|1|{match[0]}\n", encoding="utf-8")
    major, minor, patch, _ = map(int, match[0].split("."))
    return game, str(major * 10000 + minor * 100 + patch)


def fixture_zip(root, interface, version):
    path = root / f"Fixture-{version}.zip"
    with ZipFile(path, "w") as archive:
        archive.writestr("Fixture/Fixture.toc", f"## Interface: {interface}\n## Title: Fixture\n## Version: {version}\n")
        archive.writestr("Fixture/main.lua", f"-- Fixture {version}")
    return path


def tree(folder):
    return {p.relative_to(folder).as_posix(): wa.file_sha256(p) for p in sorted(folder.rglob("*")) if p.is_file()}


def engine_cases(engine, root, transcript):
    """Yield (case_id, facts) as each engine-observable case completes; the caller records a failure and stops."""
    home, system = root / "Recipient home", Path(os.environ["SystemRoot"]) / "System32"
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("PYTHON", "CODEX", "OPENAI"))}
    env.update(PATH=os.pathsep.join(map(str, (system, system / "WindowsPowerShell/v1.0"))),
               LOCALAPPDATA=str(root / "Local data"), USERPROFILE=str(root / "Profile"))
    run = lambda *requests: exchange(transcript, engine, home, env, *requests)  # noqa: E731
    state, = run(("snapshot", {}))
    yield "first_launch_empty", {"selections": len(state["packages"]), "bundled_addons": len(state["packages"]) + len(state["external"]),
                                 "preselected_game": state["game"] is not None or (home / "desktop.json").exists()}
    game, interface = fixture_game(root, system)
    addons = game / "Interface/AddOns"
    for folder, text in (("MyProject", "## Title: My local project\n"), ("RecipientUnknown", "## Title: Not managed\n")):
        (addons / folder).mkdir(parents=True)
        (addons / folder / f"{folder}.toc").write_text(text, encoding="utf-8")
    (game / "WTF").mkdir()
    (game / "WTF/Recipient-settings.lua").write_bytes(b"-- Recipient settings\n")
    selected, = run(("choose_game", {"path": str(game)}))
    # KG-01c: the engine reports the canonical (long, true-case) folder, so a TEMP in 8.3 spelling still selects
    # this game; KG-01e: a new collection is created under the canonical folder's key.
    canonical = game.resolve(strict=True)
    registry = home / "libraries" / (sha256(str(canonical).casefold().encode()).hexdigest() + ".json")
    registry.parent.mkdir(parents=True, exist_ok=True)
    registry.with_suffix(".protected.json").write_text(json.dumps(["MyProject"]), encoding="utf-8")
    protected, unknown = tree(addons / "MyProject"), {**tree(addons / "RecipientUnknown"), **tree(game / "WTF")}
    yield "choose_installation", {"installation_selected": selected["game"]["path"] == str(canonical) and selected["packages"] == []}
    first, second = fixture_zip(root, interface, "1.0"), fixture_zip(root, interface, "2.0")
    prepared, = run(("import_zip", {"path": str(first), "url": "Local ZIP"}))
    yield "choose_addon", {"addon_selected": bool(prepared.get("id"))}
    _, applied = run(("apply", {"plan_id": prepared["id"]}), ("snapshot", {}))
    package, = applied["packages"]
    addon_file = addons / "Fixture/main.lua"
    yield "install", {"installed_version_matches": package["version"] == "1.0" and addon_file.read_bytes() == b"-- Fixture 1.0"}
    token = "e" * 32  # reopen a disposable journal captured at the folder-move boundary of a removal
    journal = json.loads(registry.read_text(encoding="utf-8"))
    journal["pending"] = {"token": token, "before": journal["packages"][package["id"]]["folders"], "after": {},
                          "packages_before": journal["packages"]}
    work = game / "Interface" / f".steward-{token}"
    (work / "old").mkdir(parents=True)
    (work / "discard").mkdir()
    addon_file.parent.rename(work / "old/Fixture")
    registry.write_text(json.dumps(journal), encoding="utf-8")
    review, recovered, status = run(("recovery_status", {}), ("recover", {"expected": token}), ("recovery_status", {}))
    yield "packaged_interruption_recovery", {
        "interruption_reviewed": bool(review["pending"] and review["pending"]["can_recover"] and review["pending"]["id"] == token),
        "files_and_ownership_reconciled": recovered["receipt"] == token and status["pending"] is None
        and addon_file.read_bytes() == b"-- Fixture 1.0"
        and json.loads(registry.read_text(encoding="utf-8"))["packages"] == journal["packages"]}
    replacement, = run(("import_zip", {"path": str(second), "url": "Local ZIP", "package_id": package["id"]}))
    changed, updated = run(("apply", {"plan_id": replacement["id"]}), ("snapshot", {}))
    yield "update", {"updated_version_matches": updated["packages"][0]["version"] == "2.0" and addon_file.read_bytes() == b"-- Fixture 2.0",
                     "previous_files_retained": (home / "recovery" / changed["receipt"] / "Fixture/main.lua").read_bytes() == b"-- Fixture 1.0"}
    yield "protected_content_survives", {"bytes_unchanged": tree(addons / "MyProject") == protected}
    yield "unknown_content_survives", {"bytes_unchanged": {**tree(addons / "RecipientUnknown"), **tree(game / "WTF")} == unknown}


def finish_run(out, engine, run_id, builder, recipient, environment, results, transcript, installation, shared):
    """Write the engine transcript evidence, then the validated receipt at out (its 'evidence' folder must exist).
    A transcript without a usable app version stops here with SystemExit and no receipt."""
    log = write_evidence(out.parent / "evidence", "engine-transcript.json", "engine_exchange", run_id, {"exchanges": transcript})
    for result in results.values():
        result["evidence"] = [log]
    try:
        version = app_version(transcript)
    except ValueError as error:
        failed = next((f"{name}: {r['notes']}" for name, r in results.items() if r.get("notes")), "")
        raise SystemExit(f"No receipt written: {error}. See {log['path']}" + (f"; {failed}" if failed else "") + ".") from None
    build = {"app_version": version, "engine_sha256": wa.file_sha256(engine)}
    receipt = wa.assemble_receipt(datetime.now().astimezone().isoformat(timespec="seconds"), run_id, build, builder, recipient,
                                  environment, results, installation, shared)
    errors = wa.validate_receipt(receipt)
    if errors:
        raise SystemExit("Receipt failed validation: " + "; ".join(errors))
    out.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    return receipt


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--write-builder-identity", type=Path, help="builder account: write this account's identity file and stop")
    parser.add_argument("--builder-identity", type=Path, help="identity file written on the builder account")
    parser.add_argument("--out", type=Path, help="receipt path; evidence goes to an 'evidence' folder beside it")
    parser.add_argument("--engine", type=Path, default=ENGINE, help="the packaged engine to exercise")
    parser.add_argument("--game-installation", action="append", default=[], help="builder: one of this account's game installations")
    parser.add_argument("--no-game-installations", action="store_true", help="builder: this account has no game installation")
    parser.add_argument("--installation", help="recipient: the game installation the recipient will use")
    parser.add_argument("--shared-game-install", action="store_true",
                        help="recipient: confirm the installation is shared with a builder game installation")
    parser.add_argument("--appx-all-users", type=Path, help="an elevated Get-AppxPackage -AllUsers inventory (see the runbook)")
    args = parser.parse_args(argv)
    if os.name != "nt":
        print("windows_recipient_acceptance.py runs only on Windows, under a different account from the builder.", file=sys.stderr)
        return 2
    if args.write_builder_identity:
        games = game_installations(args.game_installation, args.no_game_installations)
        args.write_builder_identity.write_text(json.dumps({"schema": wa.IDENTITY_SCHEMA, **identity(), "game_installation_paths": games},
                                                          indent=2) + "\n", encoding="utf-8")
        return 0
    if not (args.builder_identity and args.out and args.installation and args.engine.is_file()):
        parser.error("--builder-identity, --out, --installation and an existing --engine are required for a recipient run")
    builder, recipient, run_id = wa.load_identity(args.builder_identity), identity(), secrets.token_hex(16)
    installation = os.path.realpath(args.installation)
    if wa.windows_path_key(installation) is None or not os.path.isdir(installation):
        raise SystemExit(f"--installation must be an existing folder with a provably absolute path: {installation}")
    shared = confirm_sharing(builder, installation, args.shared_game_install)
    inventories = codex_inventories(args.appx_all_users)
    if inventories["appx-allusers"] is None:
        print("The all-users AppX inventory was not read (not elevated): the scan records pkg:appx-allusers?unread. See the "
              "runbook to supply --appx-all-users from an administrator account.", file=sys.stderr)
    scan = scan_environment(recipient, inventories)  # before the engine or app ever runs as this account
    evidence = args.out.parent / "evidence"
    evidence.mkdir(parents=True, exist_ok=False)
    environment = {key: scan[key] for key in wa.FINDINGS}
    environment["evidence"] = [write_evidence(evidence, "environment-scan.json", "environment_scan", run_id, scan)]
    results, transcript = {}, []
    with tempfile.TemporaryDirectory(prefix="kitguide-recipient-") as temporary:
        cases = engine_cases(args.engine, Path(temporary), transcript)
        while True:
            try:
                name, facts = next(cases)
            except StopIteration:
                break
            except Exception as error:  # the case that was running failed; later cases stay not_run
                name = next(n for n in ENGINE_CASES if n not in results)
                results[name] = {"tier": "engine_test", "status": "failed", "facts": {},
                                 "notes": f"{type(error).__name__}: {error}"[:4000]}
                break
            passed = not wa.check_facts(name, "passed", facts, name)
            results[name] = {"tier": "engine_test", "status": "passed" if passed else "failed", "facts": facts}
    receipt = finish_run(args.out, args.engine, run_id, builder, recipient, environment, results, transcript, installation, shared)
    verdict = wa.gate(args.out.read_bytes(), str(args.out.parent))
    print(json.dumps({"receipt": str(args.out), "gate": verdict["gate"], "unmet": verdict["unmet"]}, indent=2))
    print("\nOperator checklist (engine cases are engine_test only; attach typed evidence carrying run_id "
          f"{run_id} per docs/WINDOWS-ACCEPTANCE.md):")
    print("\n".join(wa.checklist(receipt)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
