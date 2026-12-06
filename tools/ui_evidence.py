"""Private, immutable UI evidence and deterministic promotion checks.

No game access or report promotion occurs here. Narrative strings and successful
input calls never count as a configured/runtime pass. A future UI operator records
captures and observations; report writers may cite only evaluated contracts.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sys


ROOT = Path(os.environ["ADDONWELL_STEWARD_ROOT"]).resolve() if os.environ.get("ADDONWELL_STEWARD_ROOT") else Path(__file__).resolve().parents[1]
CONTRACTS = "reports/ui-contracts.json"
CAPTURES = "reports/ui-captures"
EVENTS = "reports/ui-events"
ARTIFACTS = "reports/ui-artifacts"
KINDS = {"package_config", "package_runtime", "feature_owner", "smoke_test"}
PROMOTED = {
    "package_config": ("activation_status", {"configured", "on_demand"}, "configuration_event_ids"),
    "package_runtime": ("runtime_status", {"pass", "passed", "verified", "tested_pass", "runtime_passed"}, "runtime_event_ids"),
    "feature_owner": ("status", {"pass", "passed", "verified", "tested_pass", "runtime_passed"}, "ownership_event_ids"),
    "smoke_test": ("status", {"pass", "passed", "verified", "tested_pass", "runtime_passed"}, "runtime_event_ids"),
}


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def file_digest(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def read(root, relative):
    return json.loads((root / relative).read_text(encoding="utf-8"))


def safe_private_path(root, relative, prefix):
    if not isinstance(relative, str) or "\\" in relative or ":" in relative or relative.startswith("/"):
        raise ValueError("invalid private evidence path")
    parts = Path(relative).parts
    if not parts or ".." in parts or not relative.startswith(prefix + "/"):
        raise ValueError("private evidence path is outside its store")
    root = root.resolve()
    path = root / relative
    if not path.resolve(strict=False).is_relative_to(root):
        raise ValueError("private evidence path escapes project")
    for node in (path, *path.parents):
        if node == root.parent:
            break
        if node.is_symlink() or (node.exists() and
                                 getattr(node.stat(follow_symlinks=False), "st_file_attributes", 0) & 0x400):
            raise ValueError("private evidence path crosses a link")
        if node == root:
            break
    return path


def timestamp(value):
    if not isinstance(value, str):
        raise ValueError("timestamp is required")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("timestamp needs a timezone")
    return parsed.astimezone(timezone.utc)


def stored(root, folder, identifier):
    if not isinstance(identifier, str) or len(identifier) != 64 or any(c not in "0123456789abcdef" for c in identifier):
        raise ValueError("invalid evidence identifier")
    relative = f"{folder}/{identifier}.json"
    path = safe_private_path(root, relative, folder)
    value = json.loads(path.read_text(encoding="utf-8"))
    if digest(value) != identifier:
        raise ValueError("evidence content hash changed")
    return value


def store(root, folder, value):
    root = Path(root).resolve()
    identifier = digest(value)
    relative = f"{folder}/{identifier}.json"
    path = safe_private_path(root, relative, folder)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x", encoding="utf-8") as stream:
            json.dump(value, stream, indent=2, ensure_ascii=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
    except FileExistsError:
        if stored(root, folder, identifier) != value:
            raise ValueError("evidence identifier collision")
    return identifier


def contracts(root):
    data = read(root, CONTRACTS)
    if data.get("schema_version") != 1 or not isinstance(data.get("contracts"), list):
        raise ValueError("invalid UI contract registry")
    output = {}
    for contract in data["contracts"]:
        identifier = contract.get("id")
        if (not isinstance(identifier, str) or identifier in output or contract.get("subject_kind") not in KINDS or
                identifier != f"{contract.get('subject_kind')}:{contract.get('subject_id')}" or
                not isinstance(contract.get("scope_sha256"), str)):
            raise ValueError("invalid or duplicate UI contract")
        predicates = contract.get("required_predicates")
        if not isinstance(predicates, list) or not predicates or len({p.get("id") for p in predicates}) != len(predicates):
            raise ValueError("UI contract needs distinct required predicates")
        for predicate in predicates:
            if (not isinstance(predicate.get("id"), str) or predicate.get("modality") not in
                    ("direct_visual", "direct_audio", "direct_ui_state", "user_report") or
                    predicate.get("phase") not in ("before", "after", "post_reload", "scenario") or
                    "expected" not in predicate):
                raise ValueError("invalid UI predicate")
        output[identifier] = contract
    return output


def current_binding(root, contract, mode):
    """Only related plan/package inputs invalidate an observation."""
    root = Path(root)
    kind, subject = contract["subject_kind"], contract["subject_id"]
    session = read(root, "reports/session-state.json")
    lock = {p["key"]: p for p in read(root, "reports/addon-lock.json")["packages"]}
    if mode not in {p["key"] for p in read(root, "config/profiles.json")["profiles"]} | {"global"}:
        raise ValueError("unknown UI mode")
    owner_binding = None
    if kind in ("package_config", "package_runtime"):
        plans = {p["key"]: p for p in read(root, "config/addon-plan.json")["addons"]}
        scope = plans.get(subject, {"dependency_key": subject})
        keys = [subject]
    elif kind == "feature_owner":
        plans = {p["feature"]: p for p in read(root, "config/feature-owners.json")["features"]}
        scope = plans[subject]
        active = {p["feature"]: p for p in read(root, "reports/feature-owners.json")["features"]}[subject]
        owner_binding = active["owner"]
        keys = [] if active["owner"].startswith("existing:") else [active["owner"]]
    else:
        plans = {p["id"]: p for p in read(root, "config/smoke-tests.json")["cases"]}
        scope = plans[subject]
        keys = [key for key in scope["addons"] if not key.startswith("existing:")]
    packages = []
    for key in sorted(set(keys)):
        package = lock[key]
        if package.get("package_status") not in ("installed", "existing", "bundled"):
            raise ValueError(f"package is not installed for UI evidence: {key}")
        version, tree = package.get("version"), package.get("installed_tree_sha256")
        if (not version or not isinstance(tree, str) or len(tree) != 64 or
                any(character not in "0123456789abcdef" for character in tree.lower())):
            raise ValueError(f"installed package binding incomplete: {key}")
        packages.append({"key": key, "version": version, "installed_tree_sha256": tree})
    controls = [x for x in read(root, "reports/native-control-rules.json").get("rules", [])
                if x.get("addon") in keys]
    target = session["target"]
    target_identity = {field: target.get(field) for field in ("game_root", "executable", "product")}
    if not all(target_identity.values()) or not session.get("manager_profile"):
        raise ValueError("verified target or manager profile binding incomplete")
    return {"target_id": "primary-client", "target_sha256": digest(target_identity),
            "manager_profile": session["manager_profile"], "client_build": target["build"],
            "mode": mode, "scope_sha256": digest(scope), "packages": packages,
            "feature_owner": owner_binding,
            "control_rules_sha256": digest(controls)}


def validate_capture(root, value):
    if value.get("schema_version") != 1 or value.get("privacy_class") != "local_private":
        raise ValueError("invalid capture metadata")
    if not value.get("session_id") or not value.get("tool_call_id") or not value.get("window_identity"):
        raise ValueError("capture lacks session/tool/window identity")
    timestamp(value.get("captured_at_utc"))
    relative = value.get("artifact_path")
    path = safe_private_path(Path(root), relative, ARTIFACTS)
    if not path.is_file() or file_digest(path) != value.get("artifact_sha256"):
        raise ValueError("capture artifact missing or changed")


def validate_event(root, value, registry=None):
    registry = registry or contracts(root)
    if value.get("schema_version") != 1 or value.get("kind") not in (
            "ui.access.observed", "ui.action.attempted", "ui.observation.recorded"):
        raise ValueError("invalid UI event kind")
    timestamp(value.get("captured_at_utc"))
    if not isinstance(value.get("producer"), dict) or not value["producer"].get("run_id"):
        raise ValueError("UI event lacks producer run")
    if value.get("kind") == "ui.action.attempted":
        if (value.get("action_kind") not in ("native_setting", "reload", "open_panel") or
                not value.get("session_id") or not value.get("tool_call_id") or
                value.get("target_id") != "primary-client"):
            raise ValueError("UI action attempt lacks exact kind/session/tool/target")
        return
    if value.get("kind") != "ui.observation.recorded":
        return
    contract = registry.get(value.get("contract_id"))
    if not contract or value.get("contract_digest") != digest(contract):
        raise ValueError("unknown or changed UI contract")
    predicate = next((p for p in contract["required_predicates"] if p["id"] == value.get("predicate_id")), None)
    if predicate is None or value.get("phase") != predicate["phase"] or value.get("modality") != predicate["modality"]:
        raise ValueError("observation does not match registered predicate")
    if value.get("binding") != current_binding(root, contract, value.get("mode")):
        raise ValueError("UI observation context is stale or incomplete")
    observation = value.get("observation")
    if not isinstance(observation, dict) or "value" not in observation or not observation.get("interpretation"):
        raise ValueError("observation value and interpretation are required")
    source = value.get("source_kind")
    if source not in ("native_computer_use", "user_report") or (
            (source == "user_report") != (predicate["modality"] == "user_report")):
        raise ValueError("inference or unsupported source cannot satisfy UI predicate")
    capture = stored(Path(root), CAPTURES, value.get("capture_id"))
    validate_capture(root, capture)
    if (capture["captured_at_utc"] != value["captured_at_utc"] or
            capture["session_id"] != value.get("session_id")):
        raise ValueError("observation is not bound to its original capture session and time")
    if value.get("phase") in ("after", "post_reload"):
        action = stored(Path(root), EVENTS, value.get("action_ref"))
        validate_event(root, action, registry)
        needed = "reload" if value["phase"] == "post_reload" else "native_setting"
        if (action.get("kind") != "ui.action.attempted" or action.get("action_kind") != needed or
                action.get("session_id") != value["session_id"] or
                timestamp(action["captured_at_utc"]) >= timestamp(value["captured_at_utc"])):
            raise ValueError("post-action observation lacks an earlier matching action attempt")


def evaluate(root, contract_id, event_ids, mode="exploration"):
    try:
        registry = contracts(root)
    except (OSError, ValueError, KeyError, TypeError) as error:
        return {"status": "blocked", "reason": f"contract_registry_{type(error).__name__}",
                "missing_predicates": [], "rejected_evidence": []}
    contract = registry.get(contract_id)
    if contract is None:
        return {"status": "blocked", "reason": "unknown_contract", "missing_predicates": [], "rejected_evidence": []}
    try:
        expected_binding = current_binding(root, contract, mode)
    except (KeyError, ValueError, OSError) as error:
        return {"status": "blocked", "reason": type(error).__name__, "missing_predicates": [], "rejected_evidence": []}
    if contract["scope_sha256"] != expected_binding["scope_sha256"]:
        return {"status": "stale", "reason": "contract_changed", "missing_predicates": [], "rejected_evidence": []}
    observed, rejected = {}, []
    cited = set(event_ids) if isinstance(event_ids, list) else set()
    event_dir = Path(root) / EVENTS
    discovered = {path.stem for path in event_dir.glob("*.json")} if event_dir.is_dir() else set()
    for identifier in sorted(cited | discovered):
        try:
            event = stored(Path(root), EVENTS, identifier)
            if event.get("contract_id") != contract_id:
                if identifier in cited:
                    raise ValueError("cited event belongs to another contract")
                continue
            validate_event(root, event, registry)
            if event.get("kind") != "ui.observation.recorded":
                raise ValueError("event is not an observation for this contract")
            if event["binding"] != expected_binding or event["mode"] != mode:
                raise ValueError("event is stale for current context")
            observed.setdefault(event["predicate_id"], []).append(event)
        except (OSError, ValueError, KeyError, TypeError) as error:
            rejected.append({"event_id": identifier, "reason": str(error)[:160]})
    missing, failed, unresolved = [], [], []
    for predicate in contract["required_predicates"]:
        sequence = sorted(observed.get(predicate["id"], []), key=lambda e: timestamp(e["captured_at_utc"]))
        if not sequence:
            missing.append(predicate["id"])
            continue
        event = sequence[-1]
        matches = (type(event["observation"]["value"]) is type(predicate["expected"]) and
                   event["observation"]["value"] == predicate["expected"])
        if not matches:
            failed.append(predicate["id"])
        else:
            earlier_failure = next((prior for prior in reversed(sequence[:-1])
                                    if type(prior["observation"]["value"]) is not type(predicate["expected"]) or
                                    prior["observation"]["value"] != predicate["expected"]), None)
            if earlier_failure and event.get("retest_of") != digest(earlier_failure):
                unresolved.append(predicate["id"])
    applicable_ids = {digest(event) for sequence in observed.values() for event in sequence}
    if not cited or not cited.issubset(applicable_ids):
        missing.append("cited_applicable_observation")
    status = ("blocked" if rejected else "failed" if failed or unresolved else
              "satisfied" if not missing else "partial" if observed else "not_observed")
    return {"status": status, "reason": None, "missing_predicates": missing,
            "failed_predicates": failed, "unresolved_contradictions": unresolved,
            "rejected_evidence": rejected,
            "applicable_event_ids": sorted(applicable_ids),
            "applicability_digest": digest(expected_binding)}


def claim_issues(root, documents=None):
    """A raw status is never sufficient to promote a UI-derived claim."""
    root = Path(root)
    if documents is None:
        contracts(root)  # The operational coordinator refuses a malformed registry even with no current claims.
    documents = documents or {}
    lock = documents["lock"] if "lock" in documents else read(root, "reports/addon-lock.json")
    features = documents["features"] if "features" in documents else read(root, "reports/feature-owners.json")
    tests = documents["tests"] if "tests" in documents else read(root, "reports/smoke-tests.json")
    sources = (("package_config", lock.get("packages", []), "key"),
               ("package_runtime", lock.get("packages", []), "key"),
               ("feature_owner", features.get("features", []), "feature"),
               ("smoke_test", tests.get("cases", []), "id"))
    issues = []
    for kind, rows, key_field in sources:
        field, promoted, ids_field = PROMOTED[kind]
        for row in rows:
            if row.get(field) not in promoted:
                continue
            subject = row.get(key_field)
            result = evaluate(root, f"{kind}:{subject}", row.get(ids_field, []), row.get("mode", "exploration"))
            if result["status"] != "satisfied":
                issues.append({"kind": kind, "subject": subject, "reason": result.get("reason") or result["status"]})
    return issues


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("check", "record-capture", "record-event"))
    parser.add_argument("draft", nargs="?")
    args = parser.parse_args()
    if args.action == "check":
        issues = claim_issues(ROOT)
        print(json.dumps({"status": "claims_valid" if not issues else "unverified_claims", "issues": issues}))
        return int(bool(issues))
    if not args.draft:
        raise ValueError("a local draft JSON path is required")
    draft = Path(args.draft).resolve()
    if not draft.is_relative_to(ROOT.resolve()) or draft.is_symlink():
        raise ValueError("draft must be an ordinary file inside the project")
    value = json.loads(draft.read_text(encoding="utf-8"))
    if args.action == "record-capture":
        validate_capture(ROOT, value)
        identifier = store(ROOT, CAPTURES, value)
    else:
        validate_event(ROOT, value)
        identifier = store(ROOT, EVENTS, value)
    print(json.dumps({"status": "recorded", "id": identifier}))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(json.dumps({"status": "blocked", "reason": str(error)}), file=sys.stderr)
        raise SystemExit(1)
