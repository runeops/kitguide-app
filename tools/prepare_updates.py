"""Review and prepare exact Forever addon updates in project-local staging."""

from __future__ import annotations

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit
from urllib.request import Request, build_opener
import zipfile

from check_updates import GitHubRedirects, asset_url, github_repo
from gui.model import build_snapshot
from harness_state import REPORTS, ROOT, assert_local_path, file_lock, read_json, sha256_file, write_json_atomic
from launch_brief import update_view
from replacement_policy import spoken_omission, bundled_additions, gearquest_omission
from publisher_sources import effective
from steward import StewardError, audit_archive
from addon_files import QUESTIE_DATA_TOCS, require_archive_size
import size_policy


BATCH_DIR = REPORTS / "prepared-updates"
STAGING = ROOT / "staging-during-play" / "prepared-updates"
HEX = re.compile(r"[a-f0-9]{64}")
SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
SAFE_ZIP = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_+.() -]{0,150}\.zip", re.I)


def reviewed(plan_id):
    if not HEX.fullmatch(plan_id):
        raise ValueError("A full reviewed plan ID is required.")
    paths = [REPORTS / "update-watch.json", REPORTS / "addon-lock.json", ROOT / "config/addon-plan.json"]
    before = [sha256_file(path) for path in paths]
    watch, lock, manifest = (read_json(path) for path in paths)
    plan = build_snapshot(ROOT)["update_plan"]
    if plan["id"] != plan_id or before != [sha256_file(path) for path in paths]:
        raise ValueError("The reviewed plan changed. Refresh Review Updates before preparing.")
    if not plan["proposed"]:
        raise ValueError("There are no proposed updates in this plan.")
    return plan, lock, manifest, update_view(watch, lock)[1]["checks"]


def switched_identity(record, source, observed):
    """AW-13: for a switched record that persists a provider identity, the identity the switch records.

    A recorded identity is replaced only through the explicit switch with a project ID the reviewed
    check observed at the new address; a missing, malformed or redirected ID holds the job. None for
    an unswitched record or one without an identity (it keeps its earlier behaviour).
    """
    recorded = record.get("provider_identity")
    if not record.get("source_changed") or recorded is None:
        return None
    from portable_steward.publishers import resolve_identity
    decision = resolve_identity(recorded, source, observed, chosen=True)
    if decision["state"] == "needs_choice":
        raise ValueError(decision["reason"])
    return decision["identity"]


def exact_job(row, check, record):
    record = effective(record)
    key, name = row["key"], check.get("asset_name")
    file_id = row["candidate_file_id"]
    if (not SLUG.fullmatch(key) or not isinstance(name, str) or not SAFE_ZIP.fullmatch(name)
            or type(file_id) is not int or file_id <= 0
            or check.get("available_file_id") != file_id or check.get("publisher_file_url") != row["release_url"]):
        raise ValueError("Exact reviewed archive identity is incomplete.")
    job = {"key": key, "name": name, "file_id": file_id, "file_page": row["release_url"],
           "version": row["candidate_version"], "provider": row["provider"]}
    if row["provider"] == "GitHub":
        digest = check.get("publisher_sha256")
        repo = github_repo(record["source_url"])
        if not repo or not isinstance(digest, str) or not HEX.fullmatch(digest):
            raise ValueError("Exact GitHub asset needs its recorded publisher SHA-256.")
        url = asset_url(repo, check["release_tag"], {"name": name, "browser_download_url": check["asset_url"]})
        job |= {"asset_url": url, "publisher_sha256": digest}
        # AW-13: every GitHub job carries the live repository ID the reviewed check observed at this address
        # (the observed side). A persisted identity is the recorded side; without one the live ID is still
        # required, and the record gains it from that same-address answer.
        live = check.get("publisher_project_id")
        if type(live) is not int or live <= 0:
            raise ValueError("The reviewed check did not observe this repository's numeric ID. Check for updates again.")
        recorded = record.get("provider_identity") if not record.get("source_changed") else None
        observed = {"provider": "github", "url": url, "project_id": live, "conflict": False}
        from portable_steward.publishers import resolve_identity
        decision = resolve_identity(recorded, f"https://github.com/{repo}", observed)
        if decision["state"] != "same" or not decision["identity"]:
            raise ValueError(decision["reason"] or "The repository's numeric ID was not confirmed.")
        job["project_id"] = decision["identity"]["project_id"]
        if record.get("provider_identity") is None:
            job["provider_identity"] = decision["identity"]
        switched = switched_identity(record, f"https://github.com/{repo}", observed)
        if switched:
            job |= {"project_id": switched["project_id"], "provider_identity": switched}
        return job
    if row["provider"] == "CurseForge":
        slug = urlsplit(record["source_url"]).path.rsplit("/", 1)[-1]
        # AW-13: the recorded project and the reviewed check's project at this address must be one ID.
        from portable_steward.publishers import resolve_identity
        source = f"https://www.curseforge.com/wow/addons/{slug}"
        recorded = record.get("provider_identity") if not record.get("source_changed") else None
        if recorded is None and type(record.get("project_id")) is int:
            recorded = {"provider": "curseforge", "project_id": record["project_id"], "url": source, "aliases": []}
        observed = {"provider": "curseforge", "url": row["release_url"],
                    "project_id": check.get("publisher_project_id"), "conflict": False}
        decision = resolve_identity(recorded, source, observed)
        if decision["state"] != "same":
            raise ValueError(decision["reason"])
        project_id = (decision["identity"] or {}).get("project_id")
        switched = switched_identity(record, source, observed)
        if switched and switched["project_id"] != project_id:
            raise ValueError("The new publisher's project ID differs from the saved publisher choice.")
        if (not SLUG.fullmatch(slug) or type(project_id) is not int
                or row["release_url"] != f"https://www.curseforge.com/wow/addons/{slug}/files/{file_id}"):
            raise ValueError("Exact CurseForge project or file URL is missing.")
        return job | {"slug": slug, "project_id": project_id, **({"provider_identity": switched} if switched else {})}
    raise ValueError("Unsupported reviewed publisher.")


def fetch_github(job, path, progress=None):
    """Stream one exact GitHub asset into `path` under the declared size policy (AW-11).

    No fixed wall-clock deadline: a silent socket times out after the policy's stall window, a transfer
    making almost no progress for that window is stopped, and an overall ceiling grows with the declared
    size. A Content-Length above the cap is refused before the first byte is written. Free space is the
    shared running guard inside `receive_file` (portable_steward.storage.SpaceGuard): with Content-Length,
    every announced byte before the first one is written; without it (the reviewed job records no asset
    size), the next 64 MiB window before the first byte and again at each window, so the staging volume
    is never filled past the reserve. Low space stays a typed `low_space` StewardError. More or fewer
    bytes than Content-Length, a dropped connection or low space mid-stream removes the partial file.
    """
    from addon_files import StewardError, manual_route_fixes, receive_file, stream_reader
    request = Request(job["asset_url"], headers={"User-Agent": "Forever-Addon-Steward/1.0"})
    with build_opener(GitHubRedirects()).open(request, timeout=size_policy.STALL_SECONDS) as source:
        length = source.headers.get("Content-Length", "")
        total = int(length) if length.strip().isdigit() else None
        if total is not None:
            require_archive_size(total)
        reported = [0.0]

        def report(done, expected):
            if progress and (time.monotonic() - reported[0] >= 0.5 or done == expected):
                progress("downloading", job["key"], "Downloading from GitHub", bytes_done=done, bytes_total=expected)
                reported[0] = time.monotonic()
        try:
            _, digest = receive_file(stream_reader(source), path, expected=total, what="GitHub download", progress=report,
                                     activity="publisher ZIP download")
        except StewardError as error:
            if not manual_route_fixes(error):
                raise  # AW-11: low_space, storage_unavailable, invalid_archive keep their kind.
            raise ValueError(str(error)) from error
    if digest != job["publisher_sha256"]:
        path.unlink(missing_ok=True)
        raise ValueError("ZIP SHA-256 does not match the reviewed GitHub asset.")
    return "GitHub release asset and publisher SHA-256"


def firefox_stage(jobs, directory, progress=None):
    """Keep the provider's bounded browser sessions internal to one user request.

    AW-CF-S0: one isolated Firefox session (publisher_browser.PublisherSession) serves every batch of
    this request and is closed when it returns, however it ends.
    """
    from portable_steward.publisher_browser import PublisherSession
    results = {}
    firefox = _firefox_name()
    if not firefox:
        return {job["key"]: {"reason": "Firefox staging requires an installed Firefox."} for job in jobs}
    with tempfile.TemporaryDirectory(prefix="publisher-", dir=directory.parent) as home, \
            PublisherSession(Path(home), firefox) as session:
        for start in range(0, len(jobs), 4):
            batch = jobs[start:start + 4]
            # Every Firefox batch gets a fresh exact staging directory.
            with tempfile.TemporaryDirectory(prefix="incoming-", dir=directory.parent) as temporary:
                incoming = Path(temporary)
                rows = _firefox_batch(batch, incoming, progress, session)
                for job in batch:
                    row = rows.get(job["key"], {"reason": "Firefox returned no result"})
                    archive = incoming / job["name"]
                    if not row.get("reason") and archive.is_file():
                        destination = directory / job["name"]
                        if destination.exists():
                            row = {"reason": "Two publisher archives use the same filename. Their identities need separate staging."}
                        else:
                            archive.rename(destination)
                    results[job["key"]] = row
    return results


def _firefox_name():
    from portable_steward.publisher_browser import detect
    return next((browser["name"] for browser in detect() if browser["family"] == "firefox"), None)


def _firefox_batch(batch, directory, progress=None, session=None):
    """Stage up to four exact CurseForge ZIPs through the desktop engine's publisher runner.

    AW-CF-S0: the former Node catalogue runner is not part of this tree;
    this is the same job shape on `publisher_browser.run`, with its CDN binding, challenge detection
    and bounded browser shutdown. Without `session`, the call is its own one-batch session.
    """
    from addon_files import StewardError
    from portable_steward.publisher_browser import run
    keys = {job["key"] for job in batch}

    def relay(phase, key=None, message="", **details):
        if progress and key in keys and phase in ("downloading", "downloaded"):
            progress(phase, key, "Downloading through Firefox" if phase == "downloading" else "Publisher download received",
                     bytes_done=details.get("bytes_done"), bytes_total=details.get("bytes_total"))
    try:
        firefox = session.preferred if session is not None else _firefox_name()
        if not firefox:
            return {job["key"]: {"reason": "Firefox staging requires an installed Firefox."} for job in batch}
        with tempfile.TemporaryDirectory(prefix="publisher-", dir=directory.parent) as home:
            return run(batch, Path(home), directory, relay, firefox, session=session)
    except (OSError, ValueError, StewardError) as error:
        return {job["key"]: {"reason": f"Firefox staging failed ({type(error).__name__}: {error})."} for job in batch}


def audit_candidate(path, job, record, installed_folders, protected):
    assert_local_path(path)
    require_archive_size(path.stat().st_size)
    digest = sha256_file(path)
    if job.get("publisher_sha256") and digest != job["publisher_sha256"]:
        raise ValueError("ZIP SHA-256 does not match the reviewed GitHub asset.")
    # QuestieDB embeds per-flavor data in these seven TOCs in both the installed
    # bundle and the exact reviewed publisher bundle. Keep the general limit.
    large_tocs = QUESTIE_DATA_TOCS if job["key"] == "questie" and job.get("publisher_sha256") else ()
    audit = audit_archive(path, protected=protected, large_tocs=large_tocs)
    folders = {folder.casefold() for folder in audit["addon_folders"]}
    expected = {folder.casefold() for folder in record["folders"]}
    holds, notes = [], []
    tocs, required = {}, set()
    wrapper = audit["wrapper_to_strip"]
    with zipfile.ZipFile(path) as archive:
        if archive.testzip():
            raise ValueError("ZIP CRC verification failed.")
        for info in archive.infolist():
            parts = PurePosixPath(info.filename.replace("\\", "/")).parts
            if wrapper and parts[:1] == (wrapper,):
                parts = parts[1:]
            if job["key"] == "node-sight" and parts == ("NodeSight", "NodeSight.lua"):
                with archive.open(info) as source:
                    defaults = source.read(16 * 1024).decode("utf-8-sig", "replace")
                if re.search(r"(?m)^\s*scanMap\s*=\s*true\s*,", defaults):
                    notes.append("Map while scanning (Beta) defaults to on in this release. Check its setting after updating.")
            if len(parts) != 2 or not parts[1].casefold().endswith(".toc"):
                continue
            fields = {}
            with archive.open(info) as toc:
                header = toc.read(256 * 1024).decode("utf-8-sig", "replace")
            if info.file_size > 256 * 1024:
                header = header.rpartition("\n")[0]
            for line in header.splitlines():
                if line.startswith("##") and ":" in line:
                    field, value = line[2:].split(":", 1)
                    fields.setdefault(field.strip().casefold(), []).append(value.strip())
            interfaces = set(re.split(r"[,\s]+", " ".join(fields.get("interface", []))))
            if "16001" in interfaces:
                tocs["/".join(parts)] = fields.get("version", [])
                for field in ("dependencies", "requireddeps", "deps"):
                    required.update(token.casefold() for token in re.split(r"[,\s]+", " ".join(fields.get(field, []))) if token)
    result = {"archive_sha256": audit["sha256"], "archive_bytes": path.stat().st_size,
              "archive_folders": audit["addon_folders"], "forever_tocs": tocs,
              "required_toc_dependencies": sorted(required), "holds": holds, "notes": notes}
    omitted = spoken_omission(result, record, job)
    added_folders = bundled_additions(result, record, job)
    if any(folder.casefold() in installed_folders for folder in added_folders):
        holds.append("A new bundled folder is already owned by an installed package.")
    if added_folders:
        notes.append("Includes publisher-bundled modules: " + ", ".join(added_folders))
    if omitted:
        notes.append("This update keeps the existing Spoken folders. The optional SpokenContributions folder stays in the publisher ZIP.")
    if folders != expected | {folder.casefold() for folder in omitted + added_folders}:
        added = ", ".join(folder for folder in audit["addon_folders"] if folder.casefold() not in expected)
        removed = ", ".join(folder for folder in record["folders"] if folder.casefold() not in folders)
        holds.append(f"The archive folder set differs from the installed owner. Added: {added or 'none'}. Removed: {removed or 'none'}.")
    if record.get("omitted_optional_folders") == ["GearQuestForever_Languages"]:
        english = gearquest_omission(result | {"key": job["key"], "status": "audited_with_holds"}, record, job)
        if english:
            result["omitted_folders"] = english
            holds.clear()
            notes.append("Preserves the selected English-only installation; optional translations remain in the publisher ZIP.")
    if not tocs:
        holds.append("No top-level TOC declares Forever interface 16001.")
    missing = sorted(required - installed_folders - folders)
    if missing:
        holds.append("Required TOC dependencies need resolution: " + ", ".join(missing))
    return result


def preparation_history(plan_id, candidates):
    by_asset = defaultdict(list)
    current = {}
    for path in sorted(BATCH_DIR.glob("*.json"), key=lambda path: path.lstat().st_mtime, reverse=True):
        if not HEX.fullmatch(path.stem):
            continue
        try:
            saved = read_json(path)
        except (ValueError, OSError):
            continue
        if (not isinstance(saved, dict) or saved.get("schema_version") != 1 or
                saved.get("plan_id") != path.stem or not isinstance(saved.get("rows"), list)):
            continue
        if path.stem == plan_id:
            current = saved
        for row in saved["rows"]:
            if isinstance(row, dict) and isinstance(row.get("key"), str) and type(row.get("file_id")) is int:
                asset = row["key"], row["file_id"]
                if asset in candidates:
                    by_asset[asset].append(row)
    return current, by_asset


def retained(job, previous, destination):
    for old in previous:
        relative = old.get("archive", "")
        pattern = rf"staging-during-play/prepared-updates/[a-f0-9]{{64}}/{job['key']}-{job['file_id']}\.zip"
        same_plan_legacy = (old.get("identity") is None and relative == destination.relative_to(ROOT).as_posix()
                            and all(old.get(field) == job[field] for field in ("key", "file_id", "version", "provider"))
                            and old.get("provenance") == "Firefox download observed on the exact CurseForge publisher route")
        if ((old.get("identity") == job or same_plan_legacy) and isinstance(relative, str)
                and re.fullmatch(pattern, relative) and isinstance(old.get("provenance"), str)):
            path = ROOT / relative
            assert_local_path(path)
            if path.is_file() and sha256_file(path) == old.get("archive_sha256"):
                return path, old
    # Earlier GitHub receipts can be recovered directly from publisher bytes.
    if destination.is_file() and job.get("publisher_sha256") and sha256_file(destination) == job["publisher_sha256"]:
        return destination, {"provenance": "GitHub release asset and publisher SHA-256"}
    if job.get("publisher_sha256"):
        for directory in ("staging-during-play/archives", "staging/archives"):
            path = ROOT / directory / job["name"]
            assert_local_path(path)
            if path.is_file() and sha256_file(path) == job["publisher_sha256"]:
                return path, {"provenance": "GitHub release asset and publisher SHA-256"}
    return None, {}


def prepare(plan_id, keys=(), progress=None):
    with file_lock(BATCH_DIR / "prepare.lock", timeout_seconds=0):
        plan, lock, manifest, checks = reviewed(plan_id)
        requested = set(keys or plan["proposed"])
        if (keys and len(requested) != len(keys)) or not requested <= set(plan["proposed"]):
            raise ValueError("Choose unique addons from the exact reviewed batch.")
        records = {row["key"]: row for row in lock["packages"] if row.get("package_status") == "installed" and row.get("outcome") == "installed"}
        installed_folders = {folder.casefold() for row in records.values() for folder in row.get("folders", [])}
        protected = tuple(value for value in manifest.get("protected", {}).values() if isinstance(value, str))
        directory, receipt_path = STAGING / plan_id, BATCH_DIR / f"{plan_id}.json"
        assert_local_path(directory)
        rows = {row["key"]: row for row in plan["rows"]}
        current, history = preparation_history(plan_id, {(key, rows[key]["candidate_file_id"]) for key in plan["proposed"]})
        previous = {row["key"]: row for row in current.get("rows", [])
                    if isinstance(row, dict) and isinstance(row.get("key"), str)}
        receipts, jobs = {}, {}
        cached = {}

        def save(finished=False):
            nonlocal current
            result = {"schema_version": 1, "plan_id": plan_id, "target_build": plan["target_build"],
                      "finished": finished,
                      "rows": [receipts[key] for key in plan["proposed"] if key in receipts]}
            if finished and all(current.get(field) == value for field, value in result.items()):
                return current
            result["updated_at"] = datetime.now(timezone.utc).isoformat()
            write_json_atomic(receipt_path, result)
            current = result
            return result

        for key in plan["proposed"]:
            row = rows[key]
            receipts[key] = {"key": key, "file_id": row["candidate_file_id"], "version": row["candidate_version"],
                             "provider": row["provider"], "status": "pending"}
            if key not in requested:
                saved = previous.get(key, {})
                if all(saved.get(field) == receipts[key][field] for field in ("file_id", "version", "provider")):
                    receipts[key] = saved
                continue
            try:
                jobs[key] = exact_job(row, checks[key], records[key])
                destination = directory / f"{key}-{row['candidate_file_id']}.zip"
                assert_local_path(destination)
                cached[key] = retained(jobs[key], history[key, row["candidate_file_id"]], destination)
            except (KeyError, ValueError, OSError) as error:
                jobs.pop(key, None)
                receipts[key].update(status="held", holds=[str(error)])
                if progress:
                    progress("failed", key, str(error))

        def one(job, incoming, browser):
            key = job["key"]
            destination = directory / f"{key}-{job['file_id']}.zip"
            assert_local_path(destination)
            path, old = cached[key]
            evidence = old.get("browser_evidence")
            if path is not None:
                if progress:
                    progress("verifying", key, "Checking the saved archive")
                provenance = old["provenance"]
            elif job["provider"] == "GitHub":
                if progress:
                    progress("downloading", key, "Connecting to GitHub")
                path = incoming / f"{key}.zip"
                provenance = fetch_github(job, path, **({"progress": progress} if progress else {}))
            else:
                if browser.get("reason"):
                    if browser.get("issue_kind"):  # AW-11: e.g. low_space from the browser reservation.
                        raise StewardError(browser["reason"], issue_kind=browser["issue_kind"])
                    raise ValueError(browser["reason"])
                if (browser.get("file_id") != job["file_id"] or browser.get("file_page") != job["file_page"]
                        or browser.get("filename") != job["name"] or browser.get("project_id") != job["project_id"]
                        or browser.get("download_page") != f"https://www.curseforge.com/wow/addons/{job['slug']}/download/{job['file_id']}"):
                    raise ValueError("Firefox did not bind a completed ZIP to the exact publisher file page.")
                path = incoming / job["name"]
                provenance = "Firefox download observed on the exact CurseForge publisher route"
                evidence = {field: browser.get(field) for field in ("download_page", "source")}
            if progress:
                progress("verifying", key, "Checking archive contents, compatibility and ownership")
            result = audit_candidate(path, job, records[key], installed_folders, protected)
            if cached[key][0] is None:
                if destination.exists():
                    raise ValueError("A retained ZIP needs review before replacement.")
                path.rename(destination)
                path = destination
            elif old.get("archive_sha256") and result["archive_sha256"] != old["archive_sha256"]:
                raise ValueError("Retained ZIP changed during audit.")
            return result | {"status": "audited_with_holds" if result["holds"] else "audited",
                             "provenance": provenance, "browser_evidence": evidence,
                             "identity": job, "archive": path.relative_to(ROOT).as_posix()}

        def attempt(job, incoming=None, browser=None):
            try:
                result = one(job, incoming, browser or {})
                if progress:
                    progress("audited" if result["status"] == "audited" else "failed", job["key"],
                             "; ".join(result["holds"]) or "Downloaded and verified")
                return result
            except (OSError, ValueError, RuntimeError, StewardError, zipfile.BadZipFile) as error:
                reason = str(error) if type(error) in (ValueError, StewardError) else f"Staging or ZIP audit failed ({type(error).__name__})."
                if progress:
                    progress("failed", job["key"], reason)
                held = {"status": "held", "holds": [reason]}
                if getattr(error, "issue_kind", None):
                    held["issue_kind"] = error.issue_kind  # AW-11: the typed cause stays with the receipt.
                return held

        if all(path is not None for path, _ in cached.values()):
            for key, job in jobs.items():
                receipts[key].update(attempt(job))
            return save(finished=True)

        save()
        directory.mkdir(parents=True, exist_ok=True)
        # The browser and downloader only use this fresh project-local directory.
        with tempfile.TemporaryDirectory(prefix="incoming-", dir=directory) as temporary:
            incoming = Path(temporary)
            with ThreadPoolExecutor(max_workers=3) as pool:
                github = {key: pool.submit(attempt, job, incoming) for key, job in jobs.items() if job["provider"] == "GitHub"}
                curseforge = [job for key, job in jobs.items() if job["provider"] == "CurseForge" and
                              cached[key][0] is None]
                firefox = pool.submit(firefox_stage, curseforge, incoming,
                                      **({"progress": progress} if progress else {})) if curseforge else None
                futures = {future: key for key, future in github.items()}
                for future in as_completed(futures):
                    key = futures[future]
                    receipts[key].update(future.result())
                    save()
                browser = firefox.result() if firefox else {}
                for key, job in jobs.items():
                    if job["provider"] == "CurseForge":
                        receipts[key].update(attempt(job, incoming, browser.get(key)))
                        save()
        return save(finished=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("review", "prepare"))
    parser.add_argument("--plan", help="Full ID from the reviewed plan")
    parser.add_argument("--addon", action="append", default=[], help="Prepare only the named addon from the reviewed batch")
    args = parser.parse_args()
    if args.action == "review":
        result = build_snapshot(ROOT)["update_plan"]
    else:
        if not args.plan:
            parser.error("prepare requires --plan from review")
        result = prepare(args.plan, args.addon)
        try:
            harness = [sys.executable, str(ROOT / "tools/harness.py")]
            options = {"cwd": ROOT, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "timeout": 60,
                       "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
            current = subprocess.run([*harness, "status"], **options).returncode == 0
            result["sqlite_synced"] = current or subprocess.run([*harness, "sync"], **options).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            result["sqlite_synced"] = False
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError) as error:
        raise SystemExit(str(error))
