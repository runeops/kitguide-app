"""Deterministic update preview from recorded inputs, with no execution path."""

from __future__ import annotations

from collections import Counter
import hashlib
import json
import re
from urllib.parse import unquote, urlsplit

from check_updates import FOREVER_FAMILIES
from publisher_sources import effective, source_changed


def release_id(value):
    return value if type(value) is int and value > 0 else None


def github_repo(url):
    repo = "/".join(url.path.split("/")[:3])
    if url.netloc == "github.com" and re.fullmatch(r"/[\w.-]+/[\w.-]+", repo):
        return repo
    return None


def release_link(record, check):
    record = effective(record)
    source = record.get("source_url")
    url = check.get("publisher_file_url")
    file_id = release_id(check.get("available_file_id"))
    if not file_id or not isinstance(source, str) or not isinstance(url, str):
        return None
    try:
        installed, candidate = urlsplit(source), urlsplit(url)
    except ValueError:
        return None
    if (installed.scheme != "https" or candidate.scheme != "https" or candidate.netloc != installed.netloc
            or candidate.query or candidate.fragment or any(ord(char) < 33 for char in url)):
        return None
    if check.get("provider") in ("curseforge_firefox", "curseforge_browser") and installed.netloc == "www.curseforge.com":
        if re.fullmatch(r"/wow/addons/[a-z0-9-]+", installed.path) and release_id(record.get("project_id") or check.get("publisher_project_id")):
            return url if candidate.path == f"{installed.path}/files/{file_id}" else None
    if check.get("provider") == "github":
        repo = github_repo(installed)
        tag = check.get("release_tag")
        if repo and isinstance(tag, str) and tag:
            return url if unquote(candidate.path) == f"{repo}/releases/tag/{tag}" else None
    return None


def build_update_plan(packages, lock_rows, checks, watch, session, inputs, manifest_matches, coherent):
    lock_counts = Counter(row.get("key") for row in lock_rows if isinstance(row.get("key"), str))
    installed = {row["key"]: row for row in lock_rows
                 if isinstance(row.get("key"), str) and row.get("outcome") == "installed"}
    installed_dependencies = {key for key, row in installed.items()
                              if lock_counts[key] == 1 and row.get("package_status") == "installed"}
    poll = watch.get("poll") if isinstance(watch.get("poll"), dict) else {}
    poll_rows = poll.get("rows") if isinstance(poll.get("rows"), list) else []
    poll_counts = Counter(row["key"] for row in poll_rows
                          if isinstance(row, dict) and isinstance(row.get("key"), str))
    folder_counts = Counter(folder.casefold() for p in packages if p["key"] in installed for folder in p["folders"])
    target = session.get("target") if isinstance(session.get("target"), dict) else {}
    build = target.get("build") if isinstance(target.get("build"), str) else ""
    version = re.match(r"^1\.60\.\d+(?=\.|$)", build)
    target_version = version[0] if version and session.get("desktop_target_verified") is True else None
    reviewed = watch.get("items") if isinstance(watch.get("items"), list) else []
    prior = {row["key"]: row for row in reviewed if isinstance(row, dict)
             and isinstance(row.get("key"), str) and row.get("archive_receipt")}

    shared_holds = []
    if not coherent or not manifest_matches:
        shared_holds.append("The local snapshot needs reconciliation.")
    if not target_version or session.get("compatibility_revalidation_required") is True:
        shared_holds.append("The recorded Forever build needs verification.")
    if not inputs.get("reports/addon-lock.json") or poll.get("installed_lock_sha256") != inputs["reports/addon-lock.json"]:
        shared_holds.append("Run Check for Updates to bind results to the current installed lock.")

    rows = []
    proposed = []
    for package in packages:
        key = package["key"]
        record = installed.get(key, {})
        check = checks.get(key, {})
        version_check = check.get("available_version")
        candidate_version = version_check if isinstance(version_check, str) and check.get("status") != "checked" else None
        candidate_id = release_id(check.get("available_file_id")) if candidate_version else None
        check_view = package["publisher_check"]
        link = release_link(record, check)
        owner = record.get("managed_by")
        route = "instawow:forever-live" if owner == "instawow:forever-live" else (
            "Manual publisher archive" if isinstance(owner, str) and
            (owner.startswith("manual:publisher") or owner == "manual publisher archive") else "Unresolved ownership"
        )
        if owner == "addonwell:native":
            route = "Kitguide"
        provider = {"github": "GitHub", "curseforge_firefox": "CurseForge", "curseforge_browser": "CurseForge"}.get(check_view["provider"])
        if provider is None:
            url = package["source_url"] or ""
            provider = "GitHub" if url.startswith("https://github.com/") else (
                "CurseForge" if url.startswith("https://www.curseforge.com/") else "Source unresolved"
            )
        reasons = []
        decision = "held"
        if lock_counts[key] > 1:
            reasons.append("More than one installed lock row claims this package key.")
        elif not record and package["state"] in {"staged", "deferred", "pending_resolution"}:
            decision = "outside_batch"
            reasons.append("This package has no recorded install to update.")
        elif not record or package["state"] != "installed":
            reasons.append("Installed outcome and file status need reconciliation.")
        elif poll_counts[key] > 1:
            reasons.append("Publisher scan contains conflicting or duplicate rows for this package.")
        elif check_view["status"] == "not_checked":
            reasons.append(check_view["reason"] or "No publisher check is bound to the current install.")
        elif check_view["status"] == "unresolved":
            reasons.append(check_view["reason"] or "Publisher release identity is unresolved.")
        else:
            if check_view["freshness"] != "recent":
                reasons.append("Refresh the stale, future-dated, or undated publisher check.")
            reasons.extend(shared_holds)
            if check_view["status"] == "checked" and not reasons:
                decision = "matched"
            elif check_view["status"] == "newer_candidate":
                if (not candidate_version or candidate_version == package["installed_version"] or not link
                        or (not source_changed(record) and candidate_id == release_id(record.get("file_id")))):
                    reasons.append("Verify the exact publisher project, release, and file identity.")
                game_version = check.get("publisher_game_version")
                asset_name = check.get("asset_name")
                publisher_hash = check.get("publisher_sha256")
                audit_for_version = (provider == "GitHub" and game_version is None
                                     and isinstance(publisher_hash, str) and re.fullmatch(r"[a-f0-9]{64}", publisher_hash)
                                     and isinstance(asset_name, str) and
                                     (key in FOREVER_FAMILIES or asset_name.casefold().endswith("-forever.zip")))
                if not check.get("native_candidate") and (check.get("publisher_flavor") != "Forever" or
                        (game_version != target_version and not audit_for_version)
                        or check.get("publisher_release_type") != "release"):
                    reasons.append("Confirm stable release compatibility with the recorded Forever build.")
                installed_hash = package["installed_sha256"]
                if route == "Unresolved ownership" or not re.fullmatch(r"[0-9a-f]{64}", installed_hash, re.I) or not package["folders"]:
                    reasons.append("Verify installed ownership, folder inventory, and fingerprint.")
                if any(folder_counts[folder.casefold()] > 1 for folder in package["folders"]):
                    reasons.append("Recorded installed folders have overlapping package owners.")
                if any(dep not in installed_dependencies for dep in package["dependencies"]):
                    reasons.append("Resolve recorded dependencies before proposing this update.")
                if not reasons:
                    decision = "proposed"
                    proposed.append(key)
                previous = prior.get(key, {})
                if (previous.get("available_file_id") == candidate_id and candidate_id and link
                        and previous.get("publisher_file_url") == link
                        and previous.get("available_version") == candidate_version
                        and previous.get("installed_version") == package["installed_version"]
                        and previous.get("installed_file_id") == record.get("file_id")):
                    reasons.append("A matching archive receipt is recorded. Revalidate it in replacement preflight.")
                else:
                    reasons.append("Verify Forever interface support in this exact ZIP before applying it."
                                   if audit_for_version else "Audit the archive for this exact release before applying it.")
                    if (isinstance(previous.get("available_version"), str)
                            and previous["available_version"] != candidate_version):
                        reasons.append(f"The recorded older archive is for {previous['available_version']}.")
                if provider == "CurseForge" and route == "Manual publisher archive":
                    reasons.append("Use the normal publisher download route for this manual install.")

        repo = github_repo(urlsplit(package["source_url"])) if provider == "GitHub" and package["source_url"] else None
        rows.append({"key": key, "name": package["name"], "decision": decision, "reasons": reasons,
                     "installed_version": package["installed_version"], "installed_file_id": release_id(package["file_id"]),
                     "candidate_version": candidate_version, "candidate_file_id": candidate_id, "release_url": link,
                     "provider": provider, "project_id": release_id(check.get("publisher_project_id") or package["project_id"]),
                     "repository": repo.lstrip("/") if repo else None, "route": route,
                     "checked_at": check_view["checked_at"], "check_freshness": check_view["freshness"]})

    blocks = ["A verified replacement and recovery executor is required before applying a batch."]
    if session.get("live_writes_paused") is not False:
        blocks.insert(0, "Live writes are paused.")
    if session.get("hard_no_z_writes") is not False:
        blocks.insert(0, "The storage-integrity gate blocks live writes.")
    identity = {"inputs": inputs, "rows": rows, "blocks": blocks, "proposed": proposed}
    plan_id = hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return {"id": plan_id, "rows": rows, "proposed": proposed, "apply_batch": [], "apply_blocks": blocks,
            "counts": dict(Counter(row["decision"] for row in rows)), "target_build": build}
