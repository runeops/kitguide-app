"""Plan and rehearse exact addon replacements in disposable workspace fixtures."""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from uuid import uuid4

from harness_state import REPORTS, ROOT, assert_local_path, canonical_json, file_lock, read_json, sha256_file, write_json_atomic
from prepare_updates import QUESTIE_DATA_TOCS
from replacement_plan import ENGLISH_GEARQUEST, build_replacement_plan, plan_digest, verify_omission
from replacement_transaction import begin, commit, manual_replace, recover, seed_manual, verify_archive_tree


FIXTURES = ROOT / "staging-during-play/replacement-fixtures"
STATE = REPORTS / "session-state.json"
LOCK = REPORTS / "addon-lock.json"
RUN_ID = re.compile(r"run-[a-f0-9]{32}")
SENTINEL = Path("AddOns/FixtureUnmanaged/sentinel.txt")


def run_path(run_id):
    if not RUN_ID.fullmatch(run_id):
        raise ValueError("Use the exact run ID from an isolated replacement fixture.")
    path = FIXTURES / run_id
    assert_local_path(path)
    return path


def require_live_pause():
    state = read_json(STATE)
    if state.get("live_writes_paused") is not True:
        raise ValueError("The live-write pause must remain active during this rehearsal.")


def load_operation(run, key):
    require_live_pause()
    plan = read_json(run / "plan.json")
    if (plan.get("scope") != "isolated_replacement" or plan.get("schema_version") != 1
            or plan.get("replacement_id") != plan_digest(plan)):
        raise ValueError("The isolated plan fingerprint changed.")
    matches = [op for op in plan["operations"] if op["key"] == key]
    if len(matches) != 1:
        raise ValueError("This fixture operation is outside the reviewed scope.")
    return plan, matches[0]


def archive_options(operation, baseline=False):
    if baseline:
        return {**({"patches": operation["baseline_patches"]} if operation.get("baseline_patches") else {}),
                "archive_sha256": operation["baseline_sha256"],
                "omitted_folders": operation.get("baseline_omitted_folders", []),
                "large_tocs": QUESTIE_DATA_TOCS if operation["key"] == "questie" else ()}
    return {**({"patches": operation["patches"]} if operation.get("patches") else {}),
            "archive_sha256": operation["archive_sha256"], "omitted_folders": operation["omitted_folders"],
            "large_tocs": QUESTIE_DATA_TOCS if operation["key"] == "questie" else ()}


def replace_manual(run, operation, checkpoint=None):
    verify_omission(operation)
    return manual_replace(run, ROOT / operation["archive"], operation["folders"],
                          **archive_options(operation), checkpoint=checkpoint)


def manual_worker(run, key, phase):
    plan, operation = load_operation(run, key)
    if operation["route"] != "manual":
        raise ValueError("This fixture package belongs to instawow.")

    def stop(checkpoint):
        if checkpoint != phase:
            return
        write_json_atomic(run / f"reached-{phase}.json", {
            "phase": phase, "pid": os.getpid(), "key": key, "replacement_id": plan["replacement_id"],
        })
        time.sleep(30)
        os._exit(75)

    replace_manual(run, operation, stop)
    raise RuntimeError("The requested manual interruption boundary was not reached.")


def child(run, operation, action, interpreter, *, interrupt=None):
    key, route = operation["key"], operation["route"]
    command = ([str(interpreter), "-I", "-B", str(ROOT / "tools/replacement_instawow.py"), action]
               if route == "instawow" else [sys.executable, "-B", str(Path(__file__).resolve()), "_manual"])
    command += ["--run", str(run), "--key", key]
    if interrupt:
        command += ["--interrupt", interrupt]
    temp = run / "tmp"
    assert_local_path(temp)
    temp.mkdir(exist_ok=True)
    environment = {k: v for k, v in os.environ.items() if not k.upper().startswith("INSTAWOW_")}
    environment.update(INSTAWOW_HOME=str(run / "manager"), TMP=str(temp), TEMP=str(temp), TMPDIR=str(temp))
    log = run / f"{key}-{action}-{uuid4().hex}.log"
    with log.open("xb") as stream, subprocess.Popen(
        command, cwd=run, env=environment, stdin=subprocess.DEVNULL, stdout=stream, stderr=subprocess.STDOUT,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ) as process:
        try:
            if interrupt:
                marker = run / f"reached-{interrupt}.json"
                deadline = time.monotonic() + 120
                while not marker.is_file() and process.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.05)
                event = read_json(marker)
                plan, _ = load_operation(run, key)
                if (event.get("pid") != process.pid or event.get("key") != key or event.get("phase") != interrupt
                        or event.get("replacement_id") != plan["replacement_id"] or process.poll() is not None):
                    raise RuntimeError("The fixture did not reach the expected interruption boundary.")
                process.kill()  # Terminate only the disposable worker spawned above.
                event["exit_code"] = process.wait(timeout=10)
                if event["exit_code"] == 0:
                    raise RuntimeError("The interrupted worker exited successfully.")
                return event
            if process.wait(timeout=120) != 0:
                raise RuntimeError(f"Fixture {action} failed for {key}. See {log.relative_to(ROOT)}.")
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=10)
    return json.loads(log.read_bytes())


def verify_managed(run, operation, interpreter, *, baseline):
    result = child(run, operation, "readback", interpreter)
    expected = operation["installed_version"] if baseline else operation["version"]
    if (result.get("version") != expected or result.get("source") != operation.get("manager_binding", {}).get("old" if baseline else "new", {}).get("source", "github")
            or sorted(result.get("folders", [])) != sorted(operation.get("baseline_folders", operation["folders"]) if baseline else operation["folders"])):
        raise RuntimeError(f"Manager ownership or version differs for {operation['key']}.")
    return result


def rehearse_case(run, plan, interpreter, operations, *, interruption=None, progress=None):
    require_live_pause()
    keys = {operation["key"] for operation in operations}
    if any(set(operation["requires"]) - keys for operation in operations):
        raise ValueError("The isolated case needs an exact baseline for every required addon.")
    run.mkdir(parents=True)
    write_json_atomic(run / "plan.json", plan)
    with file_lock(run / "run.lock", timeout_seconds=0):
        sentinel = run / SENTINEL
        assert_local_path(sentinel)
        sentinel.parent.mkdir(parents=True)
        sentinel.write_bytes(b"unmanaged fixture addon\n")
        sentinel_sha = sha256_file(sentinel)
        managed = [op for op in operations if op["route"] == "instawow"]
        for op in operations:
            if op["route"] == "instawow":
                child(run, op, "seed", interpreter)
                from package_patches import apply_patches
                apply_patches(run / "AddOns", op.get("baseline_patches", []))
            else:
                seed_manual(run, ROOT / op["baseline_archive"], op.get("baseline_folders", op["folders"]), **archive_options(op, baseline=True))
        folders = [folder for op in operations for folder in op["folders"]]
        begin(run, folders, managed=bool(managed))
        observed = []
        event = None
        try:
            for op in operations:
                if progress:
                    progress("testing", op["key"], "Checking replacement and recovery in an isolated copy")
                if interruption:
                    event = child(run, op, "update", interpreter, interrupt=interruption)
                    if op["route"] == "instawow" and not op.get("manager_binding", {}).get("migration"):
                        before_commit = interruption == "before_sqlite_commit"
                        event["observed_manager"] = verify_managed(run, op, interpreter, baseline=before_commit)
                    break
                if op["route"] == "instawow":
                    child(run, op, "update", interpreter)
                    apply_patches(run / "AddOns", op.get("patches", []))
                    manager = verify_managed(run, op, interpreter, baseline=False)
                    files = verify_archive_tree(run, ROOT / op["archive"], op["folders"], **archive_options(op))
                else:
                    files = replace_manual(run, op)
                    manager = None
                if any((run / "AddOns" / folder).exists() for folder in op["omitted_folders"]):
                    raise RuntimeError("A reviewed optional omission was unexpectedly installed.")
                observed.append({
                    "key": op["key"], "version": op["version"], "route": op["route"], "omitted_folders": op["omitted_folders"],
                    "file_count": sum(len(tree) for tree in files.values()),
                    "verified_tree_sha256": hashlib.sha256(canonical_json(files)).hexdigest(), "manager": manager,
                })
            if sha256_file(sentinel) != sentinel_sha:
                raise RuntimeError("The unmanaged fixture addon changed.")
            if not interruption:
                commit(run)
        finally:
            rollback = recover(run)
        if rollback["state"] != "rolled_back" or sha256_file(sentinel) != sentinel_sha:
            raise RuntimeError("Rollback or unmanaged-addon verification failed.")
        recovered_managers = [verify_managed(run, op, interpreter, baseline=True) for op in managed]
        result = {
            "run_id": run.name, "interruption": event, "replaced": observed, "rolled_back": len(operations),
            "recovered_managers": recovered_managers, "unmanaged_addon_preserved": True,
        }
    return result


def test_plan(plan, interpreter, progress=None):
    require_live_pause()
    guards = {path: sha256_file(path) for path in (STATE, LOCK)}
    managed = next((op for op in plan["operations"] if op["route"] == "instawow"), None)
    if managed:
        if interpreter is None or not Path(interpreter).is_file():
            raise ValueError("Choose the verified instawow 7.3.0 Python executable.")
        interpreter = Path(interpreter).resolve(strict=True)
    cases = {"batch": (plan["operations"], None)}
    by_key = {op["key"]: op for op in plan["operations"]}
    manual = (by_key.get(ENGLISH_GEARQUEST["key"]) or by_key.get("manners")
              or next((op for op in plan["operations"] if op["route"] == "manual"), None))
    if manual:
        cases["manual_interruption"] = ([manual], "after_first_placement")
    if "dbm-core" in by_key:
        cases["instawow_before_commit"] = ([by_key["dbm-core"]], "before_sqlite_commit")
    if "ellesmereui" in by_key:
        cases["instawow_after_commit"] = ([by_key["ellesmereui"]], "after_sqlite_commit")
    if managed and "dbm-core" not in by_key and "ellesmereui" not in by_key:
        cases["instawow_before_commit"] = ([managed], "before_sqlite_commit")
    report = REPORTS / "replacement-tests" / f"{uuid4().hex}.json"
    evidence = {
        "schema_version": 1, "status": "running", "scope": "isolated_replacement",
        "plan": plan, "started_at": datetime.now(timezone.utc).isoformat(), "scenarios": {},
    }
    print(f"Fixture report {report.relative_to(ROOT)}", file=sys.stderr, flush=True)
    try:
        for name, (operations, interruption) in cases.items():
            run = run_path(f"run-{uuid4().hex}")
            evidence["scenarios"][name] = {"run_id": run.name, "status": "running"}
            write_json_atomic(report, evidence)
            result = rehearse_case(run, plan, interpreter, operations, interruption=interruption,
                                  **({"progress": progress} if progress else {}))
            evidence["scenarios"][name] = result | {"status": "passed"}
            write_json_atomic(report, evidence)
            print(f"{name}: {len(operations)} package(s) verified after rollback", file=sys.stderr, flush=True)
        if any(sha256_file(path) != expected for path, expected in guards.items()):
            raise RuntimeError("The live pause or installed lock changed during the isolated test.")
        evidence["status"] = "passed"
    except BaseException as error:
        evidence.update(status="failed", error=f"{type(error).__name__}: {error}")
        raise
    finally:
        write_json_atomic(report, evidence)
    for scenario in evidence["scenarios"].values():
        run = run_path(scenario["run_id"])
        try:
            if run.resolve(strict=True) != run:
                raise ValueError("Fixture cleanup path changed.")
            shutil.rmtree(run)
            scenario["scratch"] = "removed_after_verification"
        except (OSError, ValueError) as error:
            scenario.update(scratch="retained", cleanup_error=str(error))
    write_json_atomic(report, evidence)
    return {"status": evidence["status"], "report": report.relative_to(ROOT).as_posix(),
            "replacement_id": plan["replacement_id"], "packages": len(plan["operations"])}


def main():
    if sys.argv[1:2] in (["live-preview"], ["live-apply"], ["live-recover"], ["live-rollback"]):
        from live_replace_updates import main as live_main
        live_main(sys.argv[1:])
        return
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    for action in ("plan", "test"):
        sub = actions.add_parser(action)
        sub.add_argument("--plan", required=True, help="Full Review Updates plan ID")
        sub.add_argument("--english-only", action="store_true", help="Include the separately reviewed English-only GearQuest update")
        if action == "test":
            sub.add_argument("--instawow-python", help="Verified instawow 7.3.0 Python executable for managed updates")
    recovery = actions.add_parser("recover")
    recovery.add_argument("--run-id", required=True)
    worker = actions.add_parser("_manual", help=argparse.SUPPRESS)
    worker.add_argument("--run", type=Path, required=True)
    worker.add_argument("--key", required=True)
    worker.add_argument("--interrupt", choices=("after_first_placement",), required=True)
    args = parser.parse_args()
    if args.action == "_manual":
        if args.run != run_path(args.run.name):
            raise ValueError("The manual worker target is outside its fixture.")
        manual_worker(args.run, args.key, args.interrupt)
        return
    if args.action == "recover":
        require_live_pause()
        run = run_path(args.run_id)
        if not run.is_dir():
            raise ValueError("The isolated run directory does not exist.")
        with file_lock(run / "run.lock", timeout_seconds=0):
            result = recover(run)
    else:
        plan = build_replacement_plan(args.plan, english_only=args.english_only)
        result = plan if args.action == "plan" else test_plan(plan, args.instawow_python)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError) as error:
        raise SystemExit(str(error))
