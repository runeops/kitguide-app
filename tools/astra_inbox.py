"""Validate Astra receipts and hand off verified review work locally."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
import sys

from harness_state import REPORTS, ROOT, assert_local_path, file_lock, read_json, sha256_file, write_json_atomic


WATCH = REPORTS / "astra-watch"
RUNS = WATCH / "runs"
INBOX = WATCH / "inbox"
DISPOSITIONS = WATCH / "dispositions"
HANDOFF = WATCH / "handoff.json"
RUN_ID = re.compile(r"\d{8}T\d{6}Z")
ACTIONABLE = {"complete", "partial_paged_review"}
FINDING_STATES = {"fixed", "already_fixed", "not_reproduced", "blocked", "deferred"}


def optional_json(path):
    assert_local_path(path)
    return read_json(path) if path.is_file() else {}


def receipt_for(path):
    run_id = path.stem
    if not RUN_ID.fullmatch(run_id):
        raise ValueError("Invalid review run ID")
    receipt = read_json(path)
    result = RUNS / f"{run_id}-suggestions.md"
    if (not isinstance(receipt, dict) or type(receipt.get("schema_version")) is not int
            or receipt["schema_version"] != 1 or not isinstance(receipt.get("coverage", "historical_unvalidated"), str)
            or not isinstance(receipt.get("result"), str)):
        raise ValueError("Invalid review receipt schema")
    if receipt.get("run_id") != run_id or Path(receipt["result"]) != result:
        raise ValueError("Review receipt does not identify its exact local output")
    if sha256_file(result) != receipt.get("result_sha256"):
        raise ValueError("Review result hash differs from its receipt")
    if receipt.get("coverage") in ACTIONABLE:
        changes = read_json(RUNS / f"{run_id}-changes.json")
        fingerprint = receipt.get("input_fingerprint")
        if (not isinstance(changes, dict) or not isinstance(fingerprint, str)
                or not re.fullmatch(r"[0-9a-f]{64}", fingerprint)
                or changes.get("new_fingerprint") != fingerprint):
            raise ValueError("Review input fingerprint differs from the recorded change set")
    return receipt


def valid_findings(findings):
    return (isinstance(findings, list) and bool(findings) and all(
        isinstance(item, dict) and isinstance(item.get("status"), str) and item["status"] in FINDING_STATES
        and isinstance(item.get("finding"), str) and item["finding"].strip()
        and isinstance(item.get("evidence"), str) and item["evidence"].strip()
        for item in findings
    ) and len({item["finding"] for item in findings}) == len(findings))


def disposition_for(receipt):
    path = DISPOSITIONS / f"{receipt['run_id']}.json"
    try:
        saved = optional_json(path)
    except (OSError, ValueError):
        return {}
    if (not isinstance(saved, dict) or saved.get("schema_version") != 1
            or (saved.get("run_id"), saved.get("result_sha256")) != (receipt["run_id"], receipt["result_sha256"])):
        return {}
    if saved.get("disposition") == "no_findings" and saved.get("findings") == []:
        return saved
    return saved if saved.get("disposition") == "triaged" and valid_findings(saved.get("findings")) else {}


def records():
    assert_local_path(INBOX)
    for path in sorted(INBOX.glob("*.json")):
        try:
            yield path.stem, receipt_for(path)
        except (OSError, ValueError, KeyError, TypeError):
            yield path.stem, None


def record_disposition(run_id, findings, *, no_findings=False):
    if not RUN_ID.fullmatch(run_id) or (findings != [] if no_findings else not valid_findings(findings)):
        raise ValueError("A disposition requires a valid run ID and findings")
    with file_lock(WATCH / "handoff-writer.lock"):
        receipt = receipt_for(INBOX / f"{run_id}.json")
        path = DISPOSITIONS / f"{run_id}.json"
        result = {"schema_version": 1, "run_id": run_id, "result_sha256": receipt["result_sha256"],
                  "disposition": "no_findings" if no_findings else "triaged", "findings": findings}
        previous = optional_json(path)
        if previous:
            if not isinstance(previous, dict) or previous.get("result_sha256") != receipt["result_sha256"]:
                raise ValueError("Existing disposition belongs to different review bytes")
            accepted = disposition_for(receipt)
            if accepted and (accepted["disposition"], accepted["findings"]) == (result["disposition"], findings):
                return
            if accepted and (no_findings or accepted["disposition"] == "no_findings"):
                raise ValueError("A clean disposition cannot replace or be replaced by recorded findings")
            if not valid_findings(previous.get("findings")):
                result["invalid_prior_disposition"] = previous
                write_json_atomic(path, result)
                return
            old = {item["finding"]: item for item in previous["findings"]}
            new = {item["finding"]: item for item in findings}
            if old.keys() != new.keys() or any(old[name] != item and old[name]["status"] not in ("blocked", "deferred")
                                               for name, item in new.items()):
                raise ValueError("Only existing blocked or deferred findings can be revised")
            result["history"] = [*previous.get("history", []), {
                "superseded_at_utc": datetime.now(timezone.utc).isoformat(), "findings": previous["findings"],
            }]
        write_json_atomic(path, result)


def deterministic_checks():
    def run(script, argument):
        result = subprocess.run([sys.executable, str(ROOT / "tools" / script), argument], cwd=ROOT,
                                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90)
        return result.returncode, (result.stdout + result.stderr).strip()[-1400:]

    try:
        code, output = run("steward.py", "validate")
        if code:
            return {"status": "pack_check_failed", "detail": output}
        code, output = run("harness.py", "status")
        if code == 0:
            return {"status": "projection_current"}
        code, output = run("harness.py", "sync")
        return {"status": "projection_rebuilt" if code == 0 else "projection_blocked", "detail": output}
    except (OSError, subprocess.SubprocessError) as error:
        return {"status": "check_unavailable", "detail": type(error).__name__}


def reconcile():
    with file_lock(WATCH / "handoff-writer.lock"):
        previous = optional_json(HANDOFF)
        retained = {item["run_id"] for item in previous.get("pending", [])}
        checks = previous.get("checks", {})
        receipts = [row for _, row in records() if row and row.get("coverage") in ACTIONABLE]
        newest = receipts[-1]["input_fingerprint"] if receipts else None
        pending = []
        followups = []
        checked = set()
        for receipt in receipts:
            run_id, fingerprint = receipt["run_id"], receipt["input_fingerprint"]
            disposition = disposition_for(receipt)
            if disposition:
                followups.extend({"run_id": run_id, **finding} for finding in disposition.get("findings", [])
                                 if finding.get("status") in ("blocked", "deferred"))
                continue
            if (receipt["coverage"] != "complete" and fingerprint != newest and run_id not in retained
                    and not (DISPOSITIONS / f"{run_id}.json").exists()):
                continue
            if fingerprint not in checked and checks.get(fingerprint, {}).get("status") not in ("projection_current", "projection_rebuilt"):
                checks[fingerprint] = deterministic_checks()
            checked.add(fingerprint)
            pending.append({"run_id": run_id, "coverage": receipt["coverage"], "owner": "steward",
                            "result": f"reports/astra-watch/runs/{run_id}-suggestions.md",
                            "result_sha256": receipt["result_sha256"], "input_fingerprint": fingerprint,
                            "check_status": checks[fingerprint]["status"]})
        queue = {"schema_version": 1, "pending": pending, "followups": followups, "checks": checks}
        if queue != previous:
            write_json_atomic(HANDOFF, queue)
        return queue


def summarize() -> dict:
    watch = optional_json(WATCH / "status.json")
    entries = []
    invalid_dispositions = []
    for run_id, receipt in records():
        disposition = disposition_for(receipt) if receipt else {}
        if receipt and not disposition and (DISPOSITIONS / f"{run_id}.json").exists():
            invalid_dispositions.append(run_id)
        entries.append({"run_id": run_id, "valid": receipt is not None,
                        "coverage": (receipt or {}).get("coverage", "historical_unvalidated"),
                        "disposition": disposition.get("disposition", "untriaged")})
    indexed = {item["run_id"] for item in entries}
    assert_local_path(RUNS)
    unindexed = [p.name for p in RUNS.glob("*-suggestions.md") if p.name.split("-suggestions.md")[0] not in indexed]
    return {"watch_status": watch.get("status", "missing"),
            "watch_checked_at_utc": watch.get("checked_at_utc"),
            "watch_error": watch.get("error"),
            "indexed_outputs": len(entries),
            "complete_untriaged": [item["run_id"] for item in entries if item["valid"] and item["disposition"] == "untriaged" and item["coverage"] == "complete"],
            "handoff_pending": [row["run_id"] for row in optional_json(HANDOFF).get("pending", [])],
            "historical_unvalidated": [item["run_id"] for item in entries if item["coverage"] == "historical_unvalidated"],
            "partial_or_stale": [item["run_id"] for item in entries if item["coverage"] not in ("complete", "historical_unvalidated")],
            "invalid_receipts": [item["run_id"] for item in entries if not item["valid"]],
            "invalid_dispositions": invalid_dispositions,
            "unindexed_reviews": unindexed}


def backfill() -> int:
    assert_local_path(INBOX)
    assert_local_path(RUNS)
    INBOX.mkdir(parents=True, exist_ok=True)
    added = 0
    for result in sorted(RUNS.glob("*-suggestions.md")):
        assert_local_path(result)
        run_id = result.name.removesuffix("-suggestions.md")
        receipt = INBOX / f"{run_id}.json"
        if receipt.exists():
            continue
        first = result.read_text(encoding="utf-8-sig").splitlines()[:1]
        match = re.match(r"REVIEWED:\s*(\d+)", first[0]) if first else None
        if not match:
            continue
        changes = RUNS / f"{run_id}-changes.json"
        change = read_json(changes) if changes.is_file() else {}
        write_json_atomic(receipt, {
            "schema_version": 1, "run_id": run_id, "result": str(result),
            "result_sha256": sha256_file(result),
            "input_fingerprint": change.get("new_fingerprint"),
            "excerpt_count": int(match.group(1)),
            "recorded_at_utc": None, "disposition": "untriaged",
            "coverage": "historical_unvalidated",
            "historical_backfill": True,
        })
        added += 1
    return added


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("status", "backfill", "handoff", "disposition"))
    parser.add_argument("run_id", nargs="?")
    parser.add_argument("--no-findings", action="store_true", help="Close a reviewed result with no actionable findings")
    args = parser.parse_args()
    if (args.action == "disposition") != bool(args.run_id):
        parser.error("provide a run ID only when recording a disposition")
    if args.no_findings and args.action != "disposition":
        parser.error("--no-findings requires a disposition")
    if args.action == "backfill":
        backfill()
    if args.action == "handoff":
        reconcile()
    if args.action == "disposition":
        record_disposition(args.run_id, [] if args.no_findings else json.load(sys.stdin), no_findings=args.no_findings)
        reconcile()
    result = summarize()
    print(json.dumps(result))
    return int(bool(result["invalid_receipts"] or result["invalid_dispositions"]))


if __name__ == "__main__":
    raise SystemExit(main())
