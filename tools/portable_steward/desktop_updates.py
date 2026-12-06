"""Exact update orchestration for the standalone desktop bridge."""
from copy import deepcopy
from datetime import datetime, timezone
from io import TextIOWrapper
from pathlib import Path
import re
from time import monotonic
from zipfile import BadZipFile, ZipFile

from addon_files import StewardError, read_json, safe_path, write_json
from addon_workflow import MANUAL_VERIFICATIONS, PUBLISHER_SHA256, USER_SELECTED_ZIP, identity, manual_verification
from portable_steward.issues import ISSUE_ACTIONS, RESOLVE_FIRST, issue_for, ordered, rank
from portable_steward.library import (built_in, installation_identity, parse_toc_header, require, required,
                                      toc_result)
from portable_steward.platform import launch
from portable_steward.publishers import known_address


class WaitStopped(Exception):
    """The engine is shutting down while a prepared batch waits for WoW. The batch stays saved as waiting."""


# Copy for a prepared batch that waits for WoW to close. Nothing here claims an install.
DEFERRED_CANCELLED_ITEM = "Cancelled before installing. Nothing was written to your AddOns folder."
DEFERRED_CANCELLED = "Cancelled the prepared updates before installing. No addons from this batch were installed."
DEFERRED_PLAY = ("Kitguide does not start WoW after updates that waited for it to close. "
                 "Use Play when you are ready.")


# Copy for a verified install whose receipt-backed change history row could not be saved.
HISTORY_UNSAVED_ITEM = "Installed and verified, but its change history entry could not be saved."
# Copy for a release installed from the user's selected ZIP, which no publisher checksum covers.
USER_SELECTED_INSTALLED = ("Installed from your selected ZIP. It passed every content check but was not "
                           "verified against a publisher checksum.")


def history_note(message, names):
    """Append that committed releases have no saved change history row, so nothing implies one was saved."""
    if not names:
        return message
    return (f"{message} The change history entry for {', '.join(names)} could not be saved; "
            f"{'that update is' if len(names) == 1 else 'those updates are'} still installed.")


def waiting_message(staged, unfinished):
    noun = "update" if staged == 1 else "updates"
    message = (f"Prepared {staged} {noun} in Kitguide's private storage. Nothing in your AddOns folder has "
               f"changed yet. {'It installs' if staged == 1 else 'They install'} when WoW and other addon "
               f"managers close.")
    if unfinished:
        message += (f" {unfinished} selected {'release needs' if unfinished == 1 else 'releases need'} "
                    f"attention and will not install.")
    return message


def cancel_items(items):
    """Turn prepared (never committed) items of a waiting batch into retry-eligible untouched items."""
    for item in items:
        if item.get("state") in ("queued", "preparing", "prepared"):
            item.update(state="untouched", message=DEFERRED_CANCELLED_ITEM)
            item.pop("issue", None)
    return items


def now():
    return datetime.now(timezone.utc).isoformat()


# Item outcomes a finished update can leave behind. Each package commits on its own,
# so a selection can end with some releases installed and others unfinished.
UNFINISHED_STATES = ("blocked", "untouched", "interrupted", "manual_required")
RETRY_JOB_STATES = ("failed", "interrupted", "manual_required")


def finished_state(value):
    """The job state for a finished update value.

    `complete` means every retained item is installed. A verified commit after an
    interruption reaches this point as `installed`, because `update` promotes the keys in
    `already_committed`. A successful batch that still carries unfinished releases from an
    earlier result (for example a subset retry) finishes as `failed`, so it stays a retry
    result that needs attention. Its message still reports what this batch installed.
    """
    if value.get("failed"):
        return "failed"
    if any(item.get("state") != "installed" for item in value.get("items") or []):
        return "failed"
    return "complete"


def retry_open(job):
    """True when an update result may still offer retries.

    The job state decides this, and so do the retained items: a result already saved as
    `complete` while it still holds unfinished releases stays open for retry.
    """
    if not job or job.get("action") != "update":
        return False
    if job.get("state") in RETRY_JOB_STATES:
        return True
    return job.get("state") == "complete" and any(
        item.get("state") != "installed" for item in job.get("items") or [])


def next_action(item):
    """One next action per item, from its recorded state and issue only.

    `none` means the exact release is committed. `retry` means nothing blocked this release
    itself. Running items have no next action yet. An interrupted item without an issue
    (recorded by an engine restart) needs review until `retry_eligibility` checks its receipt.
    """
    state = item.get("state")
    if state == "installed":
        return "none"
    issue = item.get("issue")
    if isinstance(issue, dict) and issue.get("action") in ISSUE_ACTIONS.values():
        return issue["action"]
    if state == "untouched":
        return "retry"
    if state in ("blocked", "interrupted", "manual_required"):
        return ISSUE_ACTIONS["unknown"]
    return None


def outcome_summary(items, verified=None):
    """Counts and names of committed versus unfinished releases for one result.

    `verified` maps interrupted items whose exact commit receipt was confirmed afterwards
    to that receipt; they count as installed. Nothing here implies the selection was atomic.
    """
    verified = verified or {}
    counts = {state: 0 for state in ("installed",) + UNFINISHED_STATES}
    completed, unfinished = [], []
    for item in items or []:
        release = {"id": item["id"], "name": item.get("name"), "from_version": item.get("from_version"),
                   "to_version": item.get("to_version")}
        if item.get("state") == "installed" or item["id"] in verified:
            counts["installed"] += 1
            receipt = item.get("receipt") or verified.get(item["id"])
            completed.append({**release, "receipt": receipt,
                              **({"verified_after_interruption": True} if item.get("state") != "installed" else {})})
            continue
        state = item.get("state")
        counts[state] = counts.get(state, 0) + 1
        unfinished.append({**release, "state": state, "next_action": item.get("next_action") or next_action(item)})
    return {"total": len(items or []), "counts": counts, "completed": completed, "unfinished": unfinished}


def selection(desktop):
    state = desktop.library.read()
    cache = desktop.cache()
    fingerprint = identity({"packages": state["packages"], "updates": cache})
    return state, cache, fingerprint


def eligible(key, packages, cached):
    check = cached.get(key, {})
    return (key in packages and check.get("installed") == identity(packages[key])
            and check.get("state") in ("Available", "Last seen") and check.get("candidate"))


def manual_resume(item):
    """How a waiting job item accepts a hand-downloaded ZIP, read from what the item recorded, or None.

    The recorded value is `addon_workflow.manual_verification` of the reviewed candidate; this only reads
    it back (fail closed). An item saved before AW-CF-S0 has no `manual_verification`: only its publisher
    SHA-256 offered a resume then, so that is the one thing it can mean.
    """
    if not isinstance(item, dict) or item.get("state") != "manual_required" or item.get("manual_import_available") is not True:
        return None
    if "manual_verification" in item:
        return item["manual_verification"] if item["manual_verification"] in MANUAL_VERIFICATIONS else None
    checksum = item.get("release_sha256")
    return PUBLISHER_SHA256 if isinstance(checksum, str) and re.fullmatch(r"[a-f0-9]{64}", checksum) else None


def job_target(library):
    """KG-01c: the `target` a new update job records: the hash of its installation's canonical root
    (installation_identity), the same for every spelling the game was chosen with."""
    return identity(str(installation_identity(library.game.root)))


def is_job_target(library, target):
    """KG-01c: whether a saved job's `target` hash names this library's installation. A hash cannot be
    canonicalized, so the hashes of the spellings this session knows are accepted: the canonical root (job_target),
    the root as given, and the root as selected (Game.selected). Before KG-01c Game.find kept the selected spelling,
    so a job saved under an 8.3 or differently cased selection recorded that spelling and still resumes after the
    upgrade. Any other installation, and any other build of this one, is still a different target elsewhere."""
    if not isinstance(target, str):
        return False
    game = library.game
    selected = getattr(game, "selected", None)
    spellings = {str(installation_identity(game.root)), str(game.root), *([str(selected)] if selected else [])}
    return target in {identity(spelling) for spelling in spellings}


def release_identity(asset):
    return identity({field: asset.get(field) for field in (
        "provider", "id", "project_id", "version", "tag", "name", "url", "size",
        "sha256", "sha1", "md5", "beta", "flavour", "game_version",
    )})


def _same_notes_source(entry, url, notes):
    """True when a saved job-notes entry was taken from this changelog source: the same publisher link and
    the same release notes, either as saved or with the linked capture attach() appended to them."""
    if entry.get("url") != url:
        return False
    saved = entry.get("notes")
    if saved == notes:
        return True
    linked = entry.get("linked_notes")
    if not isinstance(linked, dict):
        return False
    from public_changelogs import attach
    try:
        return attach({"notes": notes}, linked)["notes"] == saved
    except (KeyError, TypeError):
        return False


def _committed_after_interruption(desktop, state, item):
    """The exact commit receipt for an item whose outcome was not recorded, or None."""
    if item["state"] not in ("installing", "interrupted"):
        return None
    key = item["id"]
    row = state["packages"].get(key, {})
    token = state.get("last_recovery")
    receipt = load_receipt(desktop, token)
    if (receipt and item.get("archive_sha256") and row.get("archive_sha256") == item["archive_sha256"]
            and row == receipt["packages_after"].get(key)
            and identity(receipt["packages_before"].get(key)) == item["before_identity"]
            # AW-13: a commit that repaired the address keeps the reviewed one as a verified alias.
            and known_address(row, item["source"]) and row.get("version") == item["to_version"]
            and row.get("asset") and release_identity(row["asset"]) == item["candidate_identity"]):
        return token
    return None


def _still_exact(state, cache, item):
    """True when the recorded exact release is still the reviewed candidate for an unchanged package."""
    key = item["id"]
    candidate = eligible(key, state["packages"], cache.get("items", {}))
    return bool(candidate and identity(state["packages"].get(key, {})) == item.get("before_identity")
                and release_identity(candidate) == item.get("candidate_identity"))


def resolve_first(item):
    """The recorded issue when it must be resolved before this exact release can be retried, else None.

    A `dependency` issue without `requires` names a required addon this job does not provide, so
    a retry cannot install it. A withheld dependent (with `requires`) may retry with its providers.
    """
    issue = item.get("issue")
    if not isinstance(issue, dict):
        return None
    if issue.get("kind") in RESOLVE_FIRST or (issue.get("kind") == "dependency" and not issue.get("requires")):
        return issue
    return None


def unresolved_providers(item, done, ready):
    """Providers a withheld dependent still waits for: neither committed (`done`) nor retried with it (`ready`)."""
    issue = item.get("issue")
    if not isinstance(issue, dict) or issue.get("kind") != "dependency":
        return []
    return [key for key in issue.get("requires") or () if key not in done and key not in ready]


def retry_selection(desktop, previous_job, selected=None):
    """Retry only remaining exact versions, after recovery and a fresh user action.

    `completed` lists every interrupted item whose exact commit is verified, even when
    `selected` names a subset, so a retry carries those receipts as installed. A release whose
    recorded cause needs its own review first (`RESOLVE_FIRST`, including an explicit user hold)
    is never retried: without `selected` it is left out, and naming it is refused. The same holds
    for a withheld dependent named without every unresolved provider it requires.
    """
    require(retry_open(previous_job), "Open the results of an unfinished update first.")
    state, cache, fingerprint = selection(desktop)
    require(not state.get("pending"), "Recover the interrupted change before retrying.", issue_kind="recovery_required")
    require(is_job_target(desktop.library, previous_job.get("target")),
            "Choose the installation from this update before retrying.")
    available = {item["id"] for item in previous_job.get("items", []) if item["state"] != "installed"}
    require(selected is None or (isinstance(selected, list) and all(isinstance(key, str) for key in selected)
                                 and len(set(selected)) == len(selected) and set(selected) <= available),
            "Choose only unfinished updates from these results.")
    keys = []
    completed = []
    for item in previous_job.get("items", []):
        if item["state"] == "installed":
            continue
        if _committed_after_interruption(desktop, state, item):
            completed.append(item["id"])
            continue
        if selected is not None and item["id"] not in selected:
            continue
        blocker = resolve_first(item)
        if blocker:
            if selected is None:
                continue
            # A refusal, not a hold: issue_for never turns this technical error into a user hold.
            raise StewardError(f"{item['name']} ({item.get('to_version')}) needs its own action before it can be "
                               f"retried. {blocker.get('message') or ''}".strip(), issue_kind=blocker["kind"])
        require(_still_exact(state, cache, item),
                f"{item['name']} changed. Review its current release before updating.", issue_kind="stale_selection")
        keys.append(item["id"])
    # A withheld dependent retries only together with every provider it still waits for. The
    # install-time withhold sees only this retry's keys, so a provider left out (or kept back by
    # its own cause) would otherwise let the dependent install over the provider's older release.
    by_id = {item["id"]: item for item in previous_job.get("items", [])}
    done = {key for key, item in by_id.items() if item["state"] == "installed"} | set(completed)
    changed = True
    while changed:
        changed = False
        for key in list(keys):
            waiting = unresolved_providers(by_id[key], done, keys)
            if not waiting:
                continue
            if selected is None:
                keys.remove(key)
                changed = True
                continue
            item = by_id[key]
            names = ", ".join(by_id[other]["name"] if other in by_id else other for other in waiting)
            evidence = " ".join(f"{by_id[other]['name']}: {by_id[other]['issue']['message']}" for other in waiting
                                if isinstance((by_id.get(other) or {}).get("issue"), dict)
                                and by_id[other]["issue"].get("message"))
            raise StewardError(f"{item['name']} ({item.get('to_version')}) requires {names}, which must be resolved "
                               f"before it can be retried. {evidence}".strip(), issue_kind="dependency")
    return {"keys": keys, "fingerprint": fingerprint, "completed": completed}


def retry_eligibility(desktop, job):
    """Read-only retry view of a finished update result. It never raises or writes.

    `completed` holds installed items and interrupted items with a verified exact commit
    (`verified` maps those to their receipt). `retryable` is exactly what `retry_update`
    may submit now. `needs_review` releases changed since review and need a refreshed
    check, never a silent substitute. `resolve_first` releases have a recorded cause that a
    retry cannot clear (see `RESOLVE_FIRST`), or are withheld dependents whose provider is not
    retryable yet; they are never retryable. `blocked_by` names
    why nothing can be retried yet.
    """
    items = (job or {}).get("items") or []
    view = {"completed": [item["id"] for item in items if item.get("state") == "installed"],
            "verified": {}, "retryable": [], "needs_review": [], "resolve_first": [], "blocked_by": None}
    unfinished = [item for item in items if item.get("state") != "installed"]
    if not retry_open(job):
        view["blocked_by"] = "not_unfinished"
        return view
    if desktop.library is None or desktop.connection_state() != "connected":
        view["blocked_by"] = "installation_unavailable"
        return view
    try:
        state, cache, _ = selection(desktop)
    except (OSError, ValueError, StewardError):
        view["blocked_by"] = "unreadable"
        return view
    if state.get("pending"):
        view["blocked_by"] = "recovery_required"
        return view
    if not is_job_target(desktop.library, job.get("target")):
        view["blocked_by"] = "different_installation"
        return view
    for item in unfinished:
        token = _committed_after_interruption(desktop, state, item)
        if token:
            view["completed"].append(item["id"])
            view["verified"][item["id"]] = token
        elif not _still_exact(state, cache, item):
            view["needs_review"].append(item["id"])
        elif resolve_first(item):
            view["resolve_first"].append(item["id"])
        else:
            view["retryable"].append(item["id"])
    # A withheld dependent waits while any provider it requires is unfinished and not itself
    # retryable (resolve first, needs review). It may still retry together with a ready provider.
    done = set(view["completed"])
    by_id = {item["id"]: item for item in unfinished}
    changed = True
    while changed:
        changed = False
        for key in list(view["retryable"]):
            if unresolved_providers(by_id[key], done, view["retryable"]):
                view["retryable"].remove(key)
                view["resolve_first"].append(key)
                changed = True
    held = set(view["resolve_first"])
    view["resolve_first"] = [item["id"] for item in unfinished if item["id"] in held]
    if not view["retryable"] and not view["needs_review"]:
        view["blocked_by"] = "resolve_first" if view["resolve_first"] else "nothing_unfinished"
    return view


# `waiting`: prepared in private storage and waiting for WoW to close; nothing installed yet.
# `cancelled`: a waiting batch was cancelled before any write.
INSTALL_STATES = ("none", "running", "waiting", "complete", "failed", "interrupted", "cancelled")
LAUNCH_STATES = ("none", "not_attempted", "requested", "complete", "needs_attention")
BRIEF_STATES = ("none", "running", "complete", "failed", "interrupted")


def _install_continuation(job, result, launch):
    outcome = job.get("outcome") or outcome_summary(job.get("items") if isinstance(job.get("items"), list) else [])
    total, installed = outcome["total"], outcome["counts"].get("installed", 0)
    # Recorded when the install loop finished, before Play is consumed. Launch never rewrites it.
    install_message = result.get("install_message") or job.get("install_message")
    # Verified receipts for every selected item make the install final, even before the
    # install message is stored while the job is still running.
    all_installed = bool(total) and installed == total
    if job.get("state") == "waiting":
        return {"state": "waiting", "message": job.get("message"), "installed": installed, "total": total}
    if (job.get("deferred") or {}).get("state") == "cancelled":
        return {"state": "cancelled", "message": install_message or job.get("message"), "installed": installed,
                "total": total}
    if job.get("state") == "running" and not install_message and not all_installed:
        return {"state": "running", "message": job.get("message"), "installed": installed, "total": total}
    finished = bool(install_message) or job.get("state") == "complete"
    if not total:
        if finished:
            state = "none"
        else:
            state = "interrupted" if job.get("state") == "interrupted" else "failed"
    elif installed == total:
        state = "complete"
    elif job.get("state") == "interrupted" or any(row["state"] == "interrupted" for row in outcome["unfinished"]):
        state = "interrupted"
    else:
        state = "failed"
    message = install_message
    if not message and state == "complete":
        # Older records, or a commit verified after a restart, have no stored install message.
        message = f"Installed {installed} selected {'release' if installed == 1 else 'releases'}."
    if not message and not launch:
        message = result.get("message") or job.get("message")
    return {"state": state, "message": message, "installed": installed, "total": total}


def _launch_continuation(job, result, install_state):
    record = result.get("launch") or job.get("launch")
    requested = bool(job.get("play_requested") or job.get("launch_requested") or record)
    if not requested and (job.get("deferred") or {}).get("play_skipped"):
        # Play is never started by a deferred, background or post-reload commit.
        return {"state": "not_attempted", "requested": False, "deferred": True, "message": DEFERRED_PLAY}
    if not requested:
        return {"state": "none", "requested": False}
    running = job.get("state") == "running"
    if not isinstance(record, dict) or record.get("state") not in LAUNCH_STATES:
        if running:
            message = "Play starts after the selected updates finish."
        elif install_state in ("complete", "none"):
            message = "WoW was not started. Use Play when you are ready."
        else:
            message = "WoW was not started because the update did not finish."
        return {"state": "not_attempted", "requested": True, "message": message}
    view = {"state": record["state"], "requested": True, "message": record.get("message")}
    for field in ("observed", "already_running", "play_invoked"):
        if field in record:
            view[field] = record[field]
    if record["state"] == "requested":
        if running:
            view["message"] = view["message"] or "Starting WoW Forever through Battle.net"
        else:
            # The engine stopped while waiting for Battle.net. Play is never replayed on restart.
            view.update(state="needs_attention", observed=False,
                        message="Kitguide stopped before it could confirm WoW started. Use Play again if the game is not open.")
    return view


def _brief_continuation(job, result):
    requested = bool(job.get("brief_requested"))
    record = job.get("brief")
    if isinstance(record, dict) and record.get("state") in BRIEF_STATES:
        view = {"state": record["state"], "requested": True}
        if record.get("message"):
            view["message"] = record["message"]
        return view
    if result.get("brief_error"):
        return {"state": "failed", "requested": True, "message": result["brief_error"]}
    if isinstance(result.get("brief"), str):
        return {"state": "complete", "requested": True}
    return {"state": "none", "requested": requested}


def continuation_view(job):
    """Installation, Play and the optional brief as three separately readable results.

    Rebuilt on every read from the retained job. Installation comes only from the item
    outcomes and the stored install message, never from the launcher or the brief. A
    launch that was never attempted (for example after a failed update) is `not_attempted`,
    not a launch failure, and a restart never turns a requested launch into a new one.
    """
    if not job or job.get("action") != "update":
        return None
    result = job.get("result") if isinstance(job.get("result"), dict) else {}
    launch = result.get("launch") or job.get("launch")
    install = _install_continuation(job, result, launch)
    return {"install": install, "launch": _launch_continuation(job, result, install["state"]),
            "brief": _brief_continuation(job, result)}


def results_view(desktop, job):
    """Attach the outcome summary, retry view, live next actions and continuation to an update job copy."""
    if not job or job.get("action") != "update":
        return job
    if not isinstance(job.get("items"), list):
        # A play-only update or one refused before review still has a continuation to show.
        job["continuation"] = continuation_view(job)
        return job
    items = job["items"]
    for item in items:
        # Recompute: an engine restart can turn a running item into an interrupted one.
        item["next_action"] = next_action(item)
        item.pop("causes", None)
    job.pop("prerequisites", None)
    verified = {}
    if job.get("state") not in ("running", "waiting"):
        retry = job["retry"] = retry_eligibility(desktop, job)
        verified = retry["verified"]
        for item in items:
            item["causes"] = item_causes(item, retry)
            if item["id"] in verified:
                item["next_action"] = "none"
            elif item["causes"]:
                item["next_action"] = item["causes"][0]["action"]
            elif item.get("state") != "installed":
                # Recovery already restored the earlier release, so this exact release can be retried.
                item["next_action"] = "retry" if item["id"] in retry["retryable"] else item["next_action"]
        job["prerequisites"] = prerequisites(items)
    job["outcome"] = outcome_summary(items, verified)
    job["continuation"] = continuation_view(job)
    return job


RECOVERY_FIRST = "Recover the interrupted change before retrying or updating this release."


def item_causes(item, retry):
    """Every cause still in the way of one unfinished release, the first prerequisite first.

    The recorded issue keeps its original evidence. A pending recovery and a release that changed
    since review are added as their own causes, so one item can show all of them at once. An
    interrupted release that recovery already restored has no remaining cause; it can be retried.
    """
    key = item["id"]
    if item.get("state") == "installed" or key in retry["verified"]:
        return []
    causes = []
    own = item.get("issue") if isinstance(item.get("issue"), dict) else None
    restored = (item.get("state") == "interrupted" and key in retry["retryable"]
                and (not own or own.get("kind") in ("recovery_required", "unknown")))
    if own and not restored:
        causes.append(own)
    if retry["blocked_by"] == "recovery_required":
        causes.append({"kind": "recovery_required", "action": ISSUE_ACTIONS["recovery_required"],
                       "message": RECOVERY_FIRST})
    if key in retry["needs_review"]:
        causes.append({"kind": "stale_selection", "action": ISSUE_ACTIONS["stale_selection"],
                       "message": f"{item.get('name') or key} changed since you chose {item.get('to_version') or 'it'}. "
                                  "Check for updates and review the current release."})
    return ordered(causes)


def prerequisites(items):
    """What to resolve, in order, for a finished result. The first entry is the prerequisite to resolve first.

    Ordered by cause precedence; a dependent release always follows the providers it requires.
    Each entry keeps the affected release and the original evidence. Releases that only need a
    retry are not listed: the retry view already offers them.
    """
    by_id = {item["id"]: item for item in items}
    pending = [item for item in items if item.get("causes")]
    pending.sort(key=lambda item: rank(item["causes"][0]))
    ordered_items = []
    while pending:
        waiting = {item["id"] for item in pending}
        ready = next((item for item in pending
                      if not set(item["causes"][0].get("requires") or ()) & (waiting - {item["id"]})), pending[0])
        pending.remove(ready)
        ordered_items.append(ready)
    rows = []
    for item in ordered_items:
        cause = item["causes"][0]
        row = {"id": item["id"], "name": item.get("name"), "from_version": item.get("from_version"),
               "to_version": item.get("to_version"), "kind": cause["kind"], "action": cause["action"],
               "message": cause.get("message") or item.get("message"),
               "also": [other["kind"] for other in item["causes"][1:]]}
        requires = [key for key in cause.get("requires") or () if key in by_id]
        if requires:
            row["requires"] = requires
        rows.append(row)
    return rows


def archive_bytes(plan):
    """The measured size of the reviewed ZIP, or None when it cannot be read. Never a publisher estimate."""
    try:
        return Path(plan["preview"]["archive"]).stat().st_size
    except (KeyError, TypeError, OSError):
        return None


TOC_SUFFIXES = ("_Camelot", "_Forever", "_Mainline", "", "_Vanilla")


def archive_requirements(plan, interface):
    """Casefolded third-party folders that the reviewed ZIP's compatible TOCs require.

    Uses the writer's install-check rules (`check_scope`): only Forever-compatible TOCs
    count, `blizzard_*` modules ship with the client, and folders in this ZIP provide themselves.
    """
    preview = plan["preview"]
    audit = preview["audit"]
    folders = {name.casefold(): name for name in audit["addon_folders"]}
    wrapper = bool(audit["wrapper_to_strip"])
    needs = set()
    with ZipFile(preview["archive"]) as bundle:
        tocs = {}
        for entry in bundle.infolist():
            parts = entry.filename.replace("\\", "/").split("/")[wrapper:]
            if (not entry.is_dir() and len(parts) == 2 and parts[0].casefold() in folders
                    and parts[1].casefold().endswith(".toc")):
                tocs.setdefault(parts[0].casefold(), {})[parts[1].casefold()] = entry
        for key, name in folders.items():
            candidates = tocs.get(key, {})
            toc = next((candidates[choice] for choice in (f"{name}{suffix}.toc".casefold() for suffix in TOC_SUFFIXES)
                        if choice in candidates), None)
            if toc is None:
                continue
            with bundle.open(toc) as raw:
                fields, compatible = toc_result(
                    parse_toc_header(TextIOWrapper(raw, encoding="utf-8-sig", errors="replace")), interface)
            if compatible:
                needs |= {dep.casefold() for dep in required(fields) if not built_in(dep)}
    return needs - set(folders)


def commit_order(plans, needs, provides):
    """Selected order, except that a prepared provider installs before its prepared dependents."""
    pending, ordered = list(plans), []
    while pending:
        ready = next((plan for plan in pending if not any(
            needs[plan["package_id"]] & provides[other["package_id"]] for other in pending if other is not plan)),
            pending[0])  # A dependency cycle keeps the selected order.
        pending.remove(ready)
        ordered.append(ready)
    return ordered


def load_receipt(desktop, token):
    if not isinstance(token, str) or not re.fullmatch(r"[a-f0-9]{32}", token):
        return None
    try:
        receipt = read_json(safe_path(desktop.library.home / "recovery" / token / "receipt.json"))
    except (OSError, ValueError, StewardError):
        return None
    # KG-01c: this installation in any spelling (a receipt may predate Game.find's canonical root), same build.
    if (isinstance(receipt, dict) and desktop.library.recorded_target(receipt)
            and all(isinstance(receipt.get(field), dict) for field in ("packages_before", "packages_after"))):
        return receipt
    return None


def committed(desktop, plan, before, token=None):
    """Verify the library receipt for this exact commit before promoting the item."""
    state = desktop.library.read()
    pending = state.get("pending")
    if pending and (not token or pending["token"] == token):
        return None
    token = token or state.get("last_recovery")
    receipt = load_receipt(desktop, token)
    if not receipt:
        return None
    key = plan["package_id"]
    row = receipt["packages_after"].get(key)
    preview = plan["preview"]
    if (not isinstance(row, dict) or state["packages"].get(key) != row
            or row.get("archive_sha256") != preview["audit"]["sha256"]
            or row.get("source") != preview["source"] or row.get("asset") != preview["asset"]):
        return None
    if receipt["packages_before"].get(key) == before:
        return token, row
    return None


def update(desktop, keys, fingerprint, play=False, brief=False, **options):
    """Prepare and commit the selected exact releases (see `_update`).

    AW-CF-S0: the job's workflow owns its one publisher browser session. It is closed as soon as every
    release is prepared, and again (idempotently) when the job ends in any way, so it never outlives
    the job and never waits with a batch for WoW to close.
    """
    with desktop.workflow() as workflow:
        return _update(desktop, workflow, keys, fingerprint, play, brief, **options)


def _update(desktop, workflow, keys, fingerprint, play=False, brief=False, *, launch_game=launch,
            manual_files=None, prior_items=None, prior_job_id=None, already_committed=(),
            defer_until_closed=False, wait_for_game=None, resumed=False, manual_evidence=None):
    """Prepare and commit the selected exact releases.

    With `defer_until_closed`, preparation runs while WoW is open (it only writes to Kitguide's
    private storage), the job is saved as `waiting`, and `wait_for_game()` blocks until it returns
    `closed`, `cancelled` or `stopped`. Only `closed` (require_closed passed) reaches the commit loop,
    which still re-checks require_closed before every write. A deferred commit never starts Play or the
    optional brief. `resumed` marks the same batch continuing after the engine restarted.
    """
    defer = bool(defer_until_closed)
    state, cache, current_fingerprint = selection(desktop)
    require(current_fingerprint == fingerprint, "Your collection or publisher results changed. Refresh before updating.", issue_kind="stale_selection")
    require(isinstance(keys, list) and len(keys) <= 250 and all(isinstance(key, str) for key in keys)
            and len(set(keys)) == len(keys), "Select updates from your collection.")
    packages, checks = state["packages"], cache.get("items", {})
    require(all(eligible(key, packages, checks) for key in keys),
            "An update changed or has not been checked. Check for updates again.", issue_kind="stale_selection")
    require(keys or play or already_committed, "There are no selected updates.")
    require(keys or not defer, "There are no selected updates to prepare.")
    require(not defer or callable(wait_for_game), "Kitguide cannot wait for WoW to close here.")
    require(not (defer and manual_files), "Import the downloaded ZIP after WoW closes.")

    from portable_steward.change_history import with_cached_notes
    saved_notes = []
    if prior_job_id:
        path = desktop.home / "changes" / f"{prior_job_id}.json"
        if path.exists():
            saved_notes = read_json(path)["entries"]
    items, notes = {}, []
    for key in keys:
        row, asset = packages[key], checks[key]["candidate"]
        source = row.get("update_source") or row["source"]
        url = asset.get("changelog_url") or asset.get("url") or source
        if not asset.get("changelog_url") and "/releases/download/" in url:
            url = url.rsplit("/", 1)[0].replace("/releases/download/", "/releases/tag/", 1)
        verification = manual_verification(asset)
        # The pending identity a manual download must match, copied from the reviewed candidate only.
        # `manual_verification` says how a hand-downloaded ZIP may resume it: by the publisher SHA-256, or,
        # for a CurseForge file (which has none), as the user's selected ZIP with the exact released name
        # (`addon_workflow.manual_file_name_accepted`, which `prepare` applies; nothing here compares names).
        # `release_sha256` is only ever a publisher's checksum; nothing else is copied into it.
        items[key] = {"id": key, "name": row["name"], "from_version": row["version"],
                      "to_version": asset["version"], "state": "queued", "source": source,
                      "release_id": asset.get("id"), "release_url": url, "release_file": asset.get("name"),
                      "release_sha256": asset["sha256"] if verification == PUBLISHER_SHA256 else None,
                      "release_size": asset["size"] if type(asset.get("size")) is int else None,
                      "before_identity": identity(row), "candidate_identity": release_identity(asset),
                      "manual_verification": verification, "manual_import_available": verification is not None}
        # Linked publisher notes the user read for exactly this interval are kept with the selection,
        # so later review and the receipt-backed history never depend on the live page or its cache.
        # A retry or resume of the same interval and changelog source keeps the capture saved with the
        # earlier job; a changed publisher link or release notes records the newly selected source instead.
        base = next((dict(entry) for entry in saved_notes if entry.get("id") == key
                     and entry.get("from_version") == row["version"]
                     and entry.get("to_version") == asset["version"]
                     and _same_notes_source(entry, url, asset.get("notes", ""))), None) or {
            "id": key, "name": row["name"], "from_version": row["version"], "to_version": asset["version"],
            "url": url, "notes": asset.get("notes", ""),
            "truncated": bool(asset.get("truncated") or len(asset.get("notes") or "") >= 6000)}
        notes.append(with_cached_notes(desktop.library.home, base))
    notes_by_key = {entry["id"]: entry for entry in notes}

    previous = {item["id"]: deepcopy(item) for item in prior_items or []}
    unsaved = []  # Committed releases whose receipt-backed history row could not be saved.
    for key in already_committed:
        # The process stopped after this verified commit and before its history row was saved. Record it
        # now from the notes saved with the earlier job, for the reviewed (pre-commit) interval; the
        # current package row already holds the new version. record() is idempotent per receipt.
        from portable_steward.change_history import ChangeHistory
        token, prior = state.get("last_recovery"), previous[key]
        entry = next((entry for entry in saved_notes if entry.get("id") == key
                      and entry.get("from_version") == prior.get("from_version")
                      and entry.get("to_version") == prior.get("to_version")), None)
        history = ChangeHistory(desktop.library)
        saved = bool(entry) and (history.record(token, entry) or history.record(token, entry))
        prior.update(state="installed", receipt=token, history_saved=saved,
                     message="Installed before the interruption" if saved else HISTORY_UNSAVED_ITEM)
        if not saved:
            unsaved.append(key)
    carried = {key: item for key, item in previous.items() if key not in items}

    def unsaved_names():
        return [(items.get(key) or previous[key])["name"] for key in unsaved]

    def outcomes():
        values = list({**carried, **items}.values())
        for value in values:
            value["next_action"] = next_action(value)
        return values

    def report(phase, key=None, message="", **details):
        desktop.progress(phase, key, message, items=deepcopy(outcomes()), **details)

    deferred = None
    if defer:
        # Play and the optional brief are never started by a deferred commit; record what was skipped.
        deferred = {"state": "preparing", "keys": list(keys), "fingerprint": fingerprint,
                    "play_skipped": bool(play), "brief_skipped": bool(brief), "resumed": bool(resumed)}
        play = brief = False
    report("reviewed", message="Selected releases recorded", completed=0, total=len(keys),
           target=job_target(desktop.library), play_requested=bool(play),
           brief_requested=bool(brief), selection={"keys": list(keys), "fingerprint": fingerprint},
           **({"deferred": deepcopy(deferred)} if defer else {}))
    require(not state.get("pending"), "Recover the interrupted change before updating.", issue_kind="recovery_required")
    if keys or already_committed:
        if keys and not defer:
            try:
                desktop.library.game.require_closed()
            except StewardError as error:
                # Offer "Prepare now & finish when WoW closes" only when WoW itself is open, and only
                # for a fresh selection (a retry keeps its own earlier results and is not resubmitted).
                if (error.issue_kind == "game_open" and getattr(error, "game_running", False)
                        and not prior_items):
                    error.defer_available = True
                raise
        prior_notes = [entry for entry in saved_notes if entry.get("id") in carried]
        write_json(desktop.home / "changes" / f"{desktop.job['id']}.json",
                   {"created": now(), "entries": prior_notes + notes})

    active_key = None
    item_start = 0.0
    previous_elapsed = 0

    def item_progress(phase, key=None, message="", **details):
        if active_key:
            item = items[active_key]
            item.update(stage=phase, message=message,
                        elapsed_seconds=previous_elapsed + int(monotonic() - item_start))
            for field in ("bytes_done", "bytes_total"):
                if field in details:
                    item[field] = details[field]
            # The writer emits 'installed' before this adapter verifies its receipt.
            report(phase if phase != "installed" else "verifying", active_key, message, **details)
        else:
            report(phase, key, message, **details)

    workflow.progress = item_progress
    if getattr(workflow, "curseforge", None):
        workflow.curseforge.progress = item_progress
    plans = []
    failures = []
    manual_files = manual_files or {}
    require(isinstance(manual_files, dict) and all(
        key in items and manual_resume(previous.get(key)) is not None
        and items[key]["manual_verification"] == manual_resume(previous[key])
        and isinstance(path, str) and path.strip()
        and previous[key]["candidate_identity"] == items[key]["candidate_identity"]
        and previous[key]["before_identity"] == items[key]["before_identity"]
        for key, path in manual_files.items()), "Choose the downloaded ZIP for the exact waiting release.")
    # AW-CF-S1: provenance of a ZIP picked up from Downloads (`downloads_pickup`), only for a user-selected
    # resume. It is evidence beside `user_selected_zip`, never a publisher checksum.
    manual_evidence = manual_evidence or {}
    require(isinstance(manual_evidence, dict) and all(
        key in manual_files and manual_resume(previous[key]) == USER_SELECTED_ZIP and isinstance(value, dict)
        for key, value in manual_evidence.items()), "Choose the downloaded ZIP for the exact waiting release.")
    for key in keys:
        active_key, item_start = key, monotonic()
        item, row, asset = items[key], packages[key], checks[key]["candidate"]
        item.update(state="preparing", bytes_done=None, bytes_total=None)
        report("preparing", key, f"Preparing {row['name']}", bytes_done=None, bytes_total=None)
        path = manual_files.get(key)
        try:
            old = previous.get(key, {})
            prepared_id = old.get("plan_id") if old.get("state") in ("prepared", "untouched") else None
            if prepared_id:
                plan = {"id": prepared_id, **workflow.load(prepared_id)}
                require(plan["package_id"] == key and release_identity(plan["preview"]["asset"]) == release_identity(asset)
                        and plan["before"] == workflow.bound_record(key, packages),
                        "The saved preparation no longer matches this update. Review it again.", issue_kind="stale_selection")
            else:
                if path:
                    plan = workflow.prepare(item["source"], asset=asset, name=row["name"], package_id=key, path=path)
                    evidence = manual_evidence.get(key)
                    # The reviewed bytes must be the very bytes staged from Downloads after its checks.
                    require(not evidence or ((plan.get("manual_zip") or {}).get("verification") == USER_SELECTED_ZIP
                                             and plan["manual_zip"]["local_sha256"] == evidence.get("staged_sha256")),
                            "The ZIP picked up from Downloads changed before its review. Try again.",
                            issue_kind="invalid_archive")
                else:
                    plan = workflow.prepare(item["source"], asset=asset, name=row["name"], package_id=key)
            plans.append(plan)
            item.update(state="prepared", message="Ready to install", plan_id=plan["id"],
                        archive_sha256=plan["preview"]["audit"]["sha256"])
            if plan.get("manual_zip"):
                # How the hand-downloaded bytes were accepted, kept with the item's receipt.
                item["manual_zip"] = dict(plan["manual_zip"])
                if manual_evidence.get(key):
                    item["manual_zip"]["pickup"] = dict(manual_evidence[key])
                if plan["manual_zip"]["verification"] == USER_SELECTED_ZIP:
                    item["message"] = (f"Ready to install your selected {plan['manual_zip']['file_name']}. It passed every "
                                       "content check but is not verified against a publisher checksum.")
            measured = archive_bytes(plan)
            if measured is not None:
                item["archive_bytes"] = measured
        except (StewardError, OSError, ValueError, BadZipFile) as error:
            # A background download the publisher page can fix (`PublisherDownloadRequired`, or a file name the
            # background download refuses: DownloadNameRefused); any other typed cause is blocked. A hand-picked
            # ZIP that failed stays the waiting manual step.
            publisher_step = not path and getattr(error, "manual_download", False) is True
            manual = bool(path or publisher_step)
            detail = str(error)
            # KG-UX-manual-zip: the missing-checksum guidance is only for that publisher step, and not for one that
            # is no checksum case (`checksum_tail` False: a refused file name, whose message is its own). A chosen
            # ZIP's refusal already names its own next step (the exact name, the checksum, or a separate review).
            checksum_tail = publisher_step and getattr(error, "checksum_tail", True) is not False
            # The quoted labels are the app's real buttons (tools/desktop/src/manualImport.test.ts checks each one).
            if checksum_tail and not item["manual_import_available"]:
                detail += (' This release has no publisher SHA-256. Download the ZIP from the release page,'
                           ' then choose "Import downloaded ZIP" on this addon or on this result'
                           ' to review it separately, or retry later.')
            elif checksum_tail and item["manual_verification"] == USER_SELECTED_ZIP:
                detail += (f' This release has no publisher SHA-256. Download the ZIP named exactly {item["release_file"]}'
                           ' from the release page, then choose "Import downloaded ZIP & resume" on this result to resume it:'
                           ' it gets every content check, but it is not verified against a publisher checksum.'
                           ' To review a downloaded ZIP separately instead, choose "Import downloaded ZIP" on this addon.')
            issue = issue_for(error)
            issue["message"] = detail
            item.update(state="manual_required" if manual else "blocked", message=detail, issue=issue)
            failures.append((key, f"{row['name']} ({asset['version']}): {detail}"))
        item["elapsed_seconds"] = int(monotonic() - item_start)
        report(item["state"], key, item["message"])
    active_key = None
    # Every release is prepared: the publisher browser has no more work in this job.
    workflow.close()

    def withhold(key, detail, issue):
        item = items[key]
        item.update(state="blocked", message=detail, issue=issue)
        failures.append((key, f"{item['name']} ({item['to_version']}): {detail}"))
        report("blocked", key, detail, issue=issue)

    # Each prepared release commits on its own. A release that requires an addon this batch
    # could not finish is withheld before any write, so it never fails halfway through a commit.
    needs = {}
    for plan in plans:
        try:
            needs[plan["package_id"]] = archive_requirements(plan, desktop.library.game.interface)
        except (StewardError, OSError, ValueError, KeyError, BadZipFile) as error:
            withhold(plan["package_id"], f"Could not read the dependencies of the reviewed ZIP: {error}",
                     issue_for(error))
    provides = {key: {name.casefold() for name in packages[key]["folders"]} for key in keys}
    for plan in plans:
        provides[plan["package_id"]] |= {name.casefold() for name in plan["preview"]["audit"]["addon_folders"]}
    unready = {key for key in keys if items[key]["state"] != "prepared"}
    changed = True
    while changed:
        changed = False
        for plan in plans:
            key = plan["package_id"]
            if key in unready:
                continue
            providers = [other for other in keys if other in unready and needs[key] & provides[other]]
            if providers:
                names = ", ".join(items[other]["name"] for other in providers)
                detail = (f"Not installed because it requires {names}, which did not finish in this batch. "
                          f"Retry it after {names} is ready.")
                # `requires` names the providers whose own cause must be resolved first.
                withhold(key, detail, {**issue_for(detail, kind="dependency"), "requires": providers})
                unready.add(key)
                changed = True

    def stopped(message, issue, installed):
        message = history_note(message, unsaved_names())
        manual_required = any(item["state"] == "manual_required" for item in items.values())
        report("manual_required" if manual_required else "blocked", message=message, completed=installed, issue=issue)
        values = outcomes()
        return {"message": message, "install_message": message, "entries": notes, "items": values,
                "outcome": outcome_summary(values), "installed": installed, "failed": True,
                "manual_required": manual_required, "issue": issue}

    installed = 0
    ready = [plan for plan in plans if items[plan["package_id"]]["state"] == "prepared"]
    if defer and ready:
        # Every prepared plan and its cached ZIP stay in Kitguide's private storage. Save the batch as
        # waiting (not running), so a restart resumes the wait instead of reporting a crash.
        staged = [plan["package_id"] for plan in ready]
        deferred.update(state="waiting", keys=staged, prepared_at=now())
        waiting = waiting_message(len(staged), len(failures))
        report("waiting_for_game", message=waiting, state="waiting", deferred=deepcopy(deferred), completed=0)
        outcome = wait_for_game()
        if outcome == "stopped":
            raise WaitStopped(waiting)
        if outcome != "closed":
            cancel_items(items.values())
            deferred.update(state="cancelled", cancelled_at=now())
            report("cancelled", message=DEFERRED_CANCELLED, deferred=deepcopy(deferred), completed=0)
            values = outcomes()
            return {"message": DEFERRED_CANCELLED, "install_message": DEFERRED_CANCELLED, "entries": notes,
                    "items": values, "outcome": outcome_summary(values), "installed": 0, "failed": True,
                    "cancelled": True, "manual_required": any(value["state"] == "manual_required" for value in values)}
        deferred.update(state="committing", committing_at=now())
        report("committing", message="WoW closed. Installing the prepared updates.", state="running",
               deferred=deepcopy(deferred), completed=0)
    for plan in commit_order(ready, needs, provides):
        key = plan["package_id"]
        item = items[key]
        try:
            # WoW may have opened while releases were prepared. Check again before every game write.
            desktop.library.game.require_closed()
        except (StewardError, OSError, ValueError) as error:
            issue = issue_for(error)
            for remaining in items.values():
                if remaining["state"] == "prepared":
                    remaining.update(state="untouched", message=f"Not installed yet. {error}", issue=issue)
            message = (f"Updated {installed} of {len(keys)} addons. {error}" if installed
                       else f"{error} No addons from this batch were installed.")
            return stopped(message, issue, installed)
        active_key, item_start = key, monotonic()
        previous_elapsed = item["elapsed_seconds"]
        item["state"] = "installing"
        report("installing", key, f"Updating {item['name']}", completed=installed, bytes_done=None, bytes_total=None)
        apply_error = None
        result = {}
        try:
            result = workflow.update(lambda _progress: workflow.apply(plan["id"]))
        except (StewardError, OSError, ValueError) as error:
            apply_error = error

        proof = committed(desktop, plan, packages[key], result.get("receipt"))
        item["elapsed_seconds"] = previous_elapsed + int(monotonic() - item_start)
        if not proof:
            pending = desktop.library.read().get("pending")
            detail = str(apply_error) if apply_error else "Could not verify the transaction receipt."
            issue = issue_for(detail if pending or apply_error is None else apply_error,
                              kind="recovery_required" if pending else None)
            item.update(state="interrupted" if pending else "blocked", message=detail, issue=issue)
            for remaining in items.values():
                if remaining["state"] == "prepared":
                    remaining.update(state="untouched", message="Installation stopped before reaching this release.")
            message = history_note(f"Updated {installed} of {len(keys)} addons. {item['name']} ({item['to_version']}): {detail}",
                                   unsaved_names())
            report(item["state"], key, message, completed=installed, issue=issue)
            values = outcomes()
            result = {"message": message, "install_message": message, "entries": notes, "items": values,
                      "outcome": outcome_summary(values), "installed": installed, "failed": True, "issue": issue}
            if any(value["state"] == "manual_required" for value in items.values()):
                result["manual_required"] = True
            return result

        token, row = proof
        from portable_steward.change_history import ChangeHistory
        history = ChangeHistory(desktop.library)
        # The commit is verified and stays. record() is idempotent per receipt, so one retry is safe;
        # if the row still is not saved, say so instead of reporting a clean success.
        saved = history.record(token, notes_by_key[key]) or history.record(token, notes_by_key[key])
        installed += 1
        chosen = (item.get("manual_zip") or {}).get("verification") == USER_SELECTED_ZIP
        item.update(state="installed", receipt=token, history_saved=saved,
                    message=(HISTORY_UNSAVED_ITEM if not saved else USER_SELECTED_INSTALLED if chosen
                             else "Installed successfully"))
        if not saved:
            unsaved.append(key)
        report("installed", key, f"Updated {installed} of {len(keys)} addons", completed=installed)
        # A failed cache projection must never erase the committed result.
        checks[key] = {"state": "Current", "candidate": None, "installed": identity(row),
                       "reason": "Updated successfully."}
        try:
            with desktop.library.sibling(".updates.json") as path:  # KG-01f: bound under the sibling lock.
                write_json(path, {**cache, "items": checks})
        except (OSError, StewardError):  # Refused (a hold, or another window saving): the cache is not written.
            pass

    if failures:
        # A mixed or failed batch keeps every committed receipt, never starts Play and
        # leaves each unfinished release retryable on its own.
        first, detail = failures[0]
        if installed:
            remaining = sum(value["state"] != "installed" for value in outcomes())
            message = (f"Updated {installed} of {len(keys)} addons. {detail} {remaining} selected "
                       f"{'release still needs' if remaining == 1 else 'releases still need'} attention.")
        else:
            message = f"{detail} No addons from this batch were installed."
        return stopped(message, items[first]["issue"], installed)

    if keys:
        message = f"Updated {installed} {'addon' if installed == 1 else 'addons'}. Your settings were kept."
    elif already_committed:
        count = len(already_committed)
        message = (f"Confirmed {count} {'update' if count == 1 else 'updates'} installed before the interruption. "
                   f"Nothing was installed again.")
    else:
        message = "No addon updates were selected."
    values = outcomes()
    remaining = sum(value["state"] != "installed" for value in values)
    if defer and remaining:
        # A deferred batch resumed after a restart commits only its staged keys; the siblings that
        # were blocked or withheld while preparing are carried, not retried. It is the same mixed
        # batch as before the restart, so it reports failed, never Play or the brief.
        first = next(value for value in values if value["state"] != "installed")
        detail = f"{first['name']} ({first['to_version']}): {first.get('message', 'Not installed.')}"
        message = (f"Updated {installed} of {len(values)} addons. {detail} {remaining} selected "
                   f"{'release still needs' if remaining == 1 else 'releases still need'} attention.")
        message = history_note(message, unsaved_names())
        manual_required = any(value["state"] == "manual_required" for value in values)
        issue = first.get("issue") or issue_for(detail)
        report("manual_required" if manual_required else "blocked", message=message, completed=installed, issue=issue)
        return {"message": message, "install_message": message, "entries": notes, "items": outcomes(),
                "outcome": outcome_summary(values), "installed": installed, "failed": True,
                "manual_required": manual_required, "issue": issue}
    if remaining:
        # Carried from an earlier result: this batch succeeded, but the result is not complete.
        message += f" {remaining} other selected {'release still needs' if remaining == 1 else 'releases still need'} attention."
    message = history_note(message, unsaved_names())
    # The install result stays readable on its own after Play or the optional brief finishes.
    result = {"message": message, "install_message": message, "entries": notes, "items": values,
              "outcome": outcome_summary(values), "installed": installed}
    if unsaved:
        result["history_unsaved"] = list(unsaved)
    if play:
        # Persist the installation result and consume Play before contacting Battle.net.
        try:
            report("launch_requested", message="Starting WoW Forever through Battle.net",
                   launch_requested=True, launch={"state": "requested"}, installed=installed,
                   install_message=message)
            outcome = launch_game(desktop.library.game, desktop.progress)
        except Exception as error:
            outcome = {"message": str(error), "needs_attention": True}
        attention = outcome.get("needs_attention")
        result["launch"] = {**outcome, "state": "needs_attention" if attention else "complete"}
        result["message"] = ("Updated; game launch needs attention." if installed else "Game launch needs attention.") if attention else (
            message if installed else outcome["message"])
        report("launch_finished", message=result["message"], launch=result["launch"])
    if brief and notes:
        result["brief_pending"] = True
    return result
