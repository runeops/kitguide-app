"""Private JSON-lines bridge for the packaged Kitguide desktop host.

No HTTP listener, arbitrary commands, startup installs, or model dependency.
The desktop host owns this process and the existing Workflow owns file changes.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import errno
import json
from pathlib import Path
import re
import shutil
import sys
from threading import Event, Lock, Thread, current_thread
from uuid import uuid4

from addon_files import LinkedPath, StewardError, canonical_path, read_json, safe_path, same_path, write_json, is_link
from addon_workflow import Workflow, identity, recovery_status, undo_history, undo_preview
from portable_steward.library import Game, Library, exclusive, require
from portable_steward import publishers
from portable_steward import desktop_updates
from portable_steward.platform import browsers, launch
from feature_plan import FeaturePlan
from addon_labels import display_name
from collection_recipe import family_layout
import home_migration

VERSION = "0.6.8"
MAX_MESSAGE = 400_000
MOVED = frozenset({"migrated", "already_migrated", "nothing_to_migrate", "same_folder"})  # the engine may start on these only
GATE = frozenset({"failed", "refused_link", "conflict", "same_folder", "nothing_to_migrate", "already_migrated"})  # plan()'s answers
AFTER_COPY = frozenset({"migrated", "verify_failed", "conflict", "refused_link", "failed"})  # migrate_home's once plan() said copy
STOPPED = ("Kitguide couldn't copy your data from its old folder, so it can't open yet. Your old data is untouched. "
           "Close any other Kitguide window, then restart Kitguide to try again.")
# Only actions that write nothing. Inbox review, dismiss and create write the plan, the seen
# list or a folder, so they are tracked like feature_import.
READ_ACTIONS = {"snapshot", "export_collection", "preview_collection", "discover_existing", "feature_snapshot", "feature_export",
                "waypoint_inbox", "guild_sharing_status", "guild_pairing_status", "cooldowns_view", "skills_view",
                "raid_readiness_view", "guild_consent_status", "guild_consent_preview", "guild_forget_status"}
# Local reads (and choose_game, which finds the game itself) that never refresh the saved game's build first.
REFRESH_EXEMPT = frozenset({"coach_shared_log_append", "coach_shared_log_view", "job_status", "guild_sharing_status",
                            "guild_pairing_status", "guild_pairing_begin_url", "guild_consent_status", "guild_consent_preview",
                            "guild_forget_status", "guild_forget", "guild_forget_clear_local", "guild_matrix_view",
                            "waypoint_inbox", "cooldowns_view", "skills_view", "raid_readiness_view", "cancel_update",
                            "change_history", "storage_summary", "job_notes", "browser_preference", "choose_game"})


def now():
    return datetime.now(timezone.utc).isoformat()


def close_job_browser(workflow):
    """End the publisher browser session a workflow owns (AW-CF-S0). Safe for None and test doubles."""
    close = getattr(workflow, "close", None)
    if callable(close):
        close()


def recent_observation(value):
    try:
        observed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        age = (datetime.now(timezone.utc) - observed).total_seconds()
        return -300 <= age < 3600
    except (AttributeError, TypeError, ValueError):
        return False


class UpdateUnfinished(StewardError):
    """An update that finished with unfinished releases. It keeps the engine's saved result and typed issue."""

    def __init__(self, value):
        issue = value.get("issue")
        super().__init__(value["message"], issue_kind=issue.get("kind") if isinstance(issue, dict) else None)
        self.update_result = {k: deepcopy(v) for k, v in value.items() if k not in {"entries", "brief_pending"}}


class Desktop:
    def __init__(self, home, emit=None, channel="desktop", migration=None):
        require(channel in ("desktop", "dashboard"), "Unknown interface.")
        self.home = safe_path(home)
        self.home.mkdir(parents=True, exist_ok=True)
        self.migration = migration  # {"status", "files"} of the copy from the old app ID's folder; None without --migrate-from
        self.downloads_dir = None  # AW-CF-S1: None is the user's Downloads known folder; tests inject a temp dir.
        self.emit = emit or (lambda value: None)
        self.channel = channel
        self._job_lock = Lock()
        self._worker = None
        self._brief_worker = None
        self._running_snapshot = None
        # A prepared batch waiting for WoW wakes on cancel or engine shutdown, never a real sleep in tests.
        self._wake = Event()
        self._cancel_requested = False
        self._stopping = False
        self.game_poll_seconds = 5.0
        self.config_path = self.home / "desktop.json"
        self.job_path = self.home / f"{channel}-job.json"
        self.brief_path = self.home / "desktop-brief.json"
        self.config = read_json(self.config_path) if self.config_path.exists() else {}
        self.library = None
        self._game_stamp = None  # _stamp() when library.game was last found; None means "find it again"
        self.installation_state = "not_selected"
        self.startup_error = ""
        self.job = read_json(self.job_path) if self.job_path.exists() else None
        self.brief = read_json(self.brief_path) if channel == "desktop" and self.brief_path.exists() else None
        # A batch saved as `waiting` only waits for WoW to close; it is not a crash, so it is kept
        # as is and resumed by `resume_deferred`. A batch that died while committing is `running`.
        if channel == "desktop" and self.job and self.job["state"] == "running":
            self.job.update(state="interrupted", message="The previous action stopped. Review its result or recover before retrying.", finished=now())
            for item in self.job.get("items", []):
                if item["state"] in ("preparing", "installing"):
                    item.update(state="interrupted", message="Stopped before the outcome could be recorded.")
                elif item["state"] in ("queued", "prepared"):
                    item.update(state="untouched", message="Stopped before installing this release.")
            write_json(self.job_path, self.job)
        if self.brief and self.brief["state"] == "running":
            self.brief.update(state="interrupted", message="The optional brief stopped before completion.")
            write_json(self.brief_path, self.brief)
        if self.config.get("game"):
            try:
                game = Game.find(self.config["game"])
            except Exception as error:
                self.startup_error = str(error)
                self.installation_state = "unavailable"
                # The configured canonical path is only a profile key here. No game path is inspected.
                configured = self.config["game"]
                if isinstance(configured, str) and Path(configured).is_absolute():
                    self.library = Library(self.home, Game(Path(configured), ""))
            else:
                self.library = Library(self.home, game)
                self.installation_state = "connected"
            if channel == "desktop":
                self._game_stamp = self._stamp()

    @staticmethod
    def _forever_root(location):
        """The root Game.find resolves `location` to: the WoW folder or its _forever_ folder, in any spelling."""
        root = canonical_path(location, must_exist=False)
        return root if root.name.casefold() == "_forever_" else canonical_path(root / "_forever_", must_exist=False)

    def _stamp(self):
        """(mtime_ns, size) of the Wow.exe and .build.info Game.find reads for the saved spelling, located as it
        locates them; None when either cannot be resolved or read. Never PowerShell, never a write."""
        try:
            root = self._forever_root(self.config["game"])
            files = (safe_path(root / "Wow.exe").stat(), safe_path(root.parent / ".build.info").stat())
            return tuple((item.st_mtime_ns, item.st_size) for item in files)
        except Exception:  # OSError, StewardError (LinkedPath, PathUnavailable), ValueError, TypeError: changed
            return None

    def _refresh_game(self, action):
        """Idle only: adopt a new build of the saved installation (a WoW Forever patch), so it needs no Change
        installation. Never during an action, so the same_installation() guards inside each one stay strict."""
        if (self.channel != "desktop" or not self.config.get("game") or action in REFRESH_EXEMPT
                or current_thread() is self._worker or (self._worker is not None and self._worker.is_alive())):
            return
        with self._job_lock:
            if self._waiting_job():
                return
        stamp = self._stamp()
        if self.installation_state == "connected" and self.library is not None and stamp is not None and stamp == self._game_stamp:
            return
        self._game_stamp = stamp
        try:
            found = Game.find(self.config["game"])
        except Exception as error:  # Mid-patch or gone: kept as saved, reported like a failed startup.
            self.installation_state, self.startup_error = "unavailable", str(error)
            return
        if self.library is None:
            self.library = Library(self.home, found)
        else:
            try:  # A startup placeholder keeps the saved spelling as its root: the WoW folder is its _forever_.
                same = same_path(found.root, self._forever_root(self.library.game.root))
            except StewardError:
                same = found.root == self.library.game.root
            if not same:
                return
            self.library.game = found  # The same Library: its file and relocation state are kept.
        self.installation_state, self.startup_error = "connected", ""

    def connection_state(self):
        # The dashboard adapter supplies an already selected native library directly.
        return "connected" if self.library is not None and self.installation_state == "not_selected" else self.installation_state

    def require_connected(self):
        require(self.library is not None, "Choose your WoW Forever installation first.")
        require(self.connection_state() == "connected",
                "WoW installation unavailable. Reconnect it or choose the installation again before checking or changing addons.")

    def progress(self, phase, key=None, message="", **details):
        with self._job_lock:
            if self.job is None:
                return
            self.job.update(phase=phase, message=message, package=key, **details)
            # Consuming Play must be persisted before calling the launcher, and a prepared batch must be
            # saved as waiting (or as committing) before it waits or writes, so a restart reads it honestly.
            self._save_job(required=phase in ("launch_requested", "waiting_for_game", "committing"))

    def _save_job(self, *, required=False):
        try:
            write_json(self.job_path, self.job)
        except OSError:
            if required:
                raise
            self.job["progress_warning"] = "Progress could not be saved. Installation receipts remain the recovery record."
        if current_thread() is not self._worker:
            self.emit(self.job)

    def _job_view(self, job):
        value = deepcopy(job)
        if value and self.brief and self.brief["job_id"] == value["id"]:
            value["brief"] = deepcopy(self.brief)
        return value

    def job_status(self):
        with self._job_lock:
            value = self._job_view(self.job)
        # The outcome and retry view read the library, so they are built outside the job lock.
        return desktop_updates.results_view(self, value)

    def _last_update_path(self):
        """For reading only (KG-01f): the sibling beside the collection as it is now. _begin saves it bound."""
        self.library.relocate()
        return self.library.file.with_suffix(".last-update.json")

    def last_update(self):
        if self.channel != "desktop" or self.library is None:
            return None
        with self._job_lock:
            if (self.job and self.job.get("action") == "update"
                    and desktop_updates.is_job_target(self.library, self.job.get("target"))):
                value = self._job_view(self.job)
            else:
                path = self._last_update_path()
                value = self._job_view(read_json(path)) if path.exists() else None
        return desktop_updates.results_view(self, value)

    def _seen_path(self):
        return self.home / "waypoint-inbox.json"

    def _read_seen(self):
        path = self._seen_path()
        if not path.exists():
            return set()
        try:
            data = read_json(path)
        except (OSError, ValueError):
            return set()
        rows = data.get("sha256") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            return set()
        return {item for item in rows if isinstance(item, str) and len(item) == 64}

    def _write_seen(self, hashes):
        write_json(self._seen_path(), {"sha256": sorted(hashes)})

    def inbox_view(self, seen=None):
        from feature_exchange import inbox_directory, scan_inbox
        seen = self._read_seen() if seen is None else seen
        scanned = scan_inbox(inbox_directory(), seen)
        files = [{"name": item["name"], "error": item.get("error", ""), "sha256": item.get("sha256", "")}
                 for item in scanned["files"]]
        return {"count": scanned["count"], "path": scanned["path"], "files": files,
                "open_sha256": self._open_inbox_file(seen, {item["sha256"] for item in files if item["sha256"]})}

    def _open_inbox_file(self, seen, shown):
        """The banner file behind the open draft. Reads only the plan file, so a running action never blocks it."""
        from feature_exchange import open_inbox_file
        if self.library is None or not shown:
            return ""
        self.library.relocate()
        return open_inbox_file(FeaturePlan(self.library.file.with_suffix(".features.json"), library=self.library),
                               seen, shown)

    def inbox_dismiss(self, hashes):
        """Set the open draft aside by marking its file seen. Nothing else is marked.

        A waiting file the user never opened stays new, even if an older client sends its hash.
        """
        require(isinstance(hashes, list) and len(hashes) <= 1000
                and all(isinstance(item, str) and re.fullmatch(r"[0-9a-f]{64}", item) for item in hashes),
                "Refresh the Waypoint inbox and try again.")
        seen = self._read_seen()
        current = self.inbox_view(seen)
        chosen = {current["open_sha256"]} & set(hashes)
        if not chosen:
            return current
        seen |= chosen
        self._write_seen(seen)
        return self.inbox_view(seen)

    def inbox_create(self):
        from feature_exchange import ensure_inbox, inbox_directory
        created = ensure_inbox(inbox_directory())
        return created | self.inbox_view()

    def inbox_review(self, revision, discard=None):
        """Review the inbox. With discard (a draft id), first clear that draft if Review reported it as stale."""
        from feature_exchange import discard_stale_draft, inbox_directory, review_inbox
        require(self.library is not None, "Choose your WoW Forever installation first.")
        require(discard is None or isinstance(discard, str), "Review the Waypoint inbox again.")
        plan = self.feature_plan()
        if discard is None:
            outcome = review_inbox(plan, inbox_directory(), self._read_seen(), revision)
        else:
            outcome = discard_stale_draft(plan, inbox_directory(), self._read_seen(), revision, discard)
        self._write_seen(outcome["seen"])
        body = outcome["snapshot"] or plan.snapshot()
        return body | {"inbox": self.inbox_view(), "inbox_errors": outcome["errors"], "message": outcome["message"],
                       "stale_draft": outcome["stale_draft"]}

    def guild_sharing_status(self):
        """KG-producer-on-a: the guild sharing status. Reads Kitguide's own files only; never signs or sends."""
        from guildhub import producer
        try:
            return producer.status(self.home, key_store=self.pairing_key_store)
        except Exception as error:  # noqa: BLE001 - a typed status, never a traceback or the exception's text
            return producer.failure_status(error)

    def guild_sharing_tick(self):
        """KG-producer-on-a: one producer step. All egress goes through guildhub.gate.Gate, whose allowlist is empty
        in this slice, so this is inert: it refuses with hub_not_configured and sends and writes nothing. When the
        Gate opens, it reads the library (never the game's files beyond TOC headers) and writes only Kitguide's own
        sharing state in this data folder."""
        from guildhub import producer
        try:
            library = self.library if self.library is not None and self.connection_state() == "connected" else None
            return producer.tick(self.home, library, key_store=self.pairing_key_store)
        except Exception as error:  # noqa: BLE001 - a typed status, never a traceback or the exception's text
            return producer.failure_status(error)

    pairing_key_store = None  # the guild device key store; None is Windows Credential Manager (tests inject one)

    def guild_pairing(self, action, payload):
        """Slice 9a (dark), typed codes only: never a code, key, signature or error text; the invite only in the begin URL."""
        import base64
        from guildhub import device_key, forget, gate, pairing_state, sharing_state, signing
        store, payload = self.pairing_key_store, payload if isinstance(payload, dict) else {}

        def answer(state, reason=None, **extra):
            return {"state": state, "reason": reason, "next": None, "member_status": None, "retry_after_s": None, **extra}
        def paired(member_status):  # a successful pairing clears a saved forget receipt; a failure is said, the pairing stands
            try:
                forget.clear_receipt(self.home)
                return answer("paired", member_status=member_status)
            except Exception:  # noqa: BLE001 - typed, never its text (the status hides a receipt while paired)
                return answer("paired", member_status=member_status, forget_receipt="not_cleared")
        def key():  # (none | present | corrupt | unavailable, identity); never creates a key
            try:
                return ("none", None) if (found := device_key.public_identity(store=store)) is None else ("present", found)
            except device_key.DeviceKeyError as error:  # a corrupt stored key, apart from a failed or missing store
                return ("corrupt" if isinstance(error, device_key.CorruptDeviceKeyError) else "unavailable"), None
        try:
            if action == "guild_pairing_clear_key":
                if payload.get("confirm") is not True:
                    return answer("refused", "confirm_required")
                if key()[0] != "corrupt":
                    return answer("refused", "key_not_corrupt")
                device_key.delete_key(store=store)
                return answer("cleared")
            if action == "guild_pairing_pair":
                guild_id, code = gate.check_guild_id(payload.get("guild_id")), gate.normalize_pairing_code(payload.get("pairing_code"))
            elif action == "guild_pairing_check":
                guild_id = gate.check_guild_id(payload["guild_id"]) if "guild_id" in payload else pairing_state.load_guild_id(self.home)
            hub = gate.Gate(self.home)
            refused = hub.pairing_refusal()
            if action == "guild_pairing_status":
                return answer("off" if refused else "ready", refused, configured=refused is None,
                              guild_id=pairing_state.load_guild_id(self.home), key=key()[0])
            if action == "guild_pairing_begin_url":
                return answer("ready", url=hub.begin_url(payload.get("kind"), payload.get("guild_id"), payload.get("invite_code")))
            if guild_id is None:
                return answer("not_paired", "no_guild")
            if refused:
                return answer("refused", refused)
            state, identity = key()
            if action == "guild_pairing_pair" and state == "none":
                identity = device_key.ensure_key(store=store)
            if identity is None:
                state = {"none": "no_key"}.get(state, "key_" + state)
                return answer(state, state)
            credential = signing.DeviceCredential(base64.urlsafe_b64decode(identity.public_key + "="), guild_id,
                                                  lambda message: device_key.sign(message, store=store))
            if action == "guild_pairing_check":
                response = hub.device_status(guild_id, credential)
                if response.ok:
                    return paired(response.member_status) if response.device_status == "active" else answer("revoked", member_status=response.member_status)
                if response.status == 401 and response.error == "auth_invalid":  # never paired with this key: keep it
                    return answer("not_paired", "auth_invalid", next="retry_same_code")
            else:
                pairing_state.save_guild_id(self.home, guild_id)  # on the attempt, so a lost answer can be checked
                response = hub.pair(guild_id, code, credential)
                if response.ok:
                    return paired(response.member_status)
                if response.status == 409 and response.error == "device_key_reused":  # the code alone never rotates
                    device_key.rotate_key(store=store)  # once; the member pairs again with the same code
                    return answer("key_rotated", "device_key_reused", next="pair_again_same_code")
            if response.status == 0 or response.error == "unreadable_response":
                return answer("unknown", response.error, next="check")
            return answer("refused", response.error, retry_after_s=response.retry_after_s)
        except gate.GateRefused as refusal:
            return answer("refused", refusal.code)
        except device_key.CorruptDeviceKeyError:
            return answer("key_corrupt", "key_corrupt")
        except device_key.DeviceKeyError:
            return answer("key_unavailable", "key_unavailable")
        except Exception as error:  # noqa: BLE001 - a typed result, never a traceback or the exception's text
            return answer("error", error.code if isinstance(error, (pairing_state.PairingStateUnreadable, sharing_state.StateBusy, sharing_state.StateUnreadable)) else "pairing_failed")

    def guild_consent_preview(self):
        """Slice 10a: the exact document the producer would upload now (local read: no key, network or write)."""
        import time
        from guildhub import consent, producer, reader
        fixed = {"consent_group": consent.CONSENT_GROUP, "catalog_version": consent.CATALOG_VERSION, "section_version": consent.SECTION_VERSION}
        library = self.library if self.library is not None and self.connection_state() == "connected" else None
        try:
            label = next(s["label"] for s in json.loads(reader.CATALOG_PATH.read_bytes())["sections"] if s["kind"] == producer.KIND)
            entries, omitted = producer.inventory_entries(library)  # None raises: unavailable
            now_ms = int(time.time() * 1000)
            document = producer.build_document(entries, observed_ms=now_ms, generated_ms=now_ms)
            if not reader.validate_share(document)["ok"]:
                return {"state": "unavailable", "reason": "invalid_document", "grant_enabled": False, **fixed}
        except Exception:  # noqa: BLE001 - a typed result, never the exception's text
            return {"state": "unavailable", "reason": "library_unavailable", "grant_enabled": False, **fixed}
        return {"state": "ready", "reason": None, "document_json": json.dumps(json.loads(document), indent=2), "label": label,
                "audience": "guild", "stamps_on_send": True, "omitted": omitted, "grant_enabled": True, **fixed}

    def guild_consent(self, action):
        """Slice 10a (dark): consent status, grant (hub first), revoke (local off first) and the hub's consents. Typed codes
        only: never a guild id, key, signature or error text. Every hub refusal branch pairs the HTTP status with the code."""
        import base64
        from guildhub import consent, device_key, gate, pairing_state, sharing_state, signing
        store, typed = self.pairing_key_store, (pairing_state.PairingStateUnreadable, consent.ConsentStateUnreadable,
                                               sharing_state.StateBusy, sharing_state.StateUnreadable)

        def code_of(error):
            if isinstance(error, device_key.DeviceKeyError):
                return ("key_corrupt" if isinstance(error, device_key.CorruptDeviceKeyError) else
                        "not_paired" if isinstance(error, device_key.DeviceKeyMissing) else "key_unavailable")
            return error.code if isinstance(error, (gate.GateRefused, *typed)) else "consent_failed"
        def failed(error):
            code = code_of(error)
            return {"state": code if code in ("not_paired", "key_corrupt", "key_unavailable") else
                    "refused" if isinstance(error, gate.GateRefused) else "error", "reason": code}
        def call(method):  # the credential per call, as pairing builds it; nothing is read or sent when not configured
            hub = gate.Gate(self.home)
            if refused := hub.pairing_refusal():
                raise gate.GateRefused(refused)
            guild_id = pairing_state.load_guild_id(self.home)
            identity = device_key.public_identity(store=store) if guild_id else None
            if identity is None:
                raise gate.GateRefused("not_paired")
            credential = signing.DeviceCredential(base64.urlsafe_b64decode(identity.public_key + "="), guild_id,
                                                  lambda message: device_key.sign(message, store=store))
            if method != "consent_grant":
                return getattr(hub, method)(guild_id, credential)
            with consent.held(self.home):  # one hold from the hub's answer to the local write: no revoke runs between
                consent.pending_revoke(self.home)  # a corrupt pending file fails closed before anything is sent
                response = hub.consent_grant(guild_id, credential)
                if response.status == 200 and response.ok:
                    consent.record_grant(self.home, response.granted_at)  # only after the hub's 200 with its granted_at
                return response
        def answered(response):
            if response.status == 0 or response.error == "unreadable_response":
                return {"state": "unknown", "reason": response.error, "next": "retry"}
            if response.status == 403 and response.error == "member_pending":
                return {"state": "member_pending", "reason": "member_pending"}
            return {"state": "refused", "reason": response.error or "unrecognized_error", "http_status": response.status}
        def attempt(work):
            try:
                work(self.home)
            except Exception as error:  # noqa: BLE001 - typed, never text
                return code_of(error)
            return None
        try:
            if action == "guild_consent_status":
                try:
                    key = "none" if device_key.public_identity(store=store) is None else "present"
                except device_key.DeviceKeyError as error:
                    key = "corrupt" if isinstance(error, device_key.CorruptDeviceKeyError) else "unavailable"
                try:
                    pending = consent.pending_revoke(self.home)
                except consent.ConsentStateUnreadable:
                    pending = "unreadable"
                refused = gate.Gate(self.home).pairing_refusal()
                return {"state": "off" if refused else "ready", "reason": refused, "configured": refused is None,
                        "paired": key == "present" and pairing_state.load_guild_id(self.home) is not None, "key": key,
                        "local_granted": consent.has_consent(self.home), "pending_revoke": pending}
            if action == "guild_consent_revoke":
                with consent.held(self.home):  # one hold for the whole revoke: no grant runs between its steps
                    local_error = attempt(consent.revoke_local)  # local off first, whatever the hub, pairing, key or network
                    local_on = local_error is not None and consent.has_consent(self.home)  # an unremovable folder: still off
                    try:
                        response = call("consent_revoke")
                        done = ((response.status == 200 and response.ok) or
                                (response.status == 404 and response.error == "consent_not_granted"))  # never granted: done
                        reason = response.error or "unrecognized_error"
                    except Exception as error:  # noqa: BLE001 - not sent or not signed: the hub revoke is pending
                        done, reason = False, code_of(error)
                    result = {"state": "revoked", "reason": None, "hub": "done"} if done else {"state": "revoked_local", "reason": reason, "hub": "pending"}
                    return {**result, "pending_error": attempt(consent.clear_pending if done else consent.mark_pending),
                            "local_error": local_error, **({"state": "error", "reason": local_error} if local_on else {})}
            response = call("consent_grant" if action == "guild_consent_grant" else "my_consents")
            if not (response.status == 200 and response.ok):
                return answered(response)
            if action == "guild_consent_check":
                return {"state": "ready", "reason": None, "consents": [dict(item) for item in response.consents]}
            return {"state": "granted", "reason": None, "granted_at_ms": response.granted_at}
        except Exception as error:  # noqa: BLE001 - a typed result, never a traceback or the exception's text
            return failed(error)

    def guild_forget(self, action, payload):
        """Slice 11a (dark): Leave & forget me. Local sharing off and the pending marker first, then the hub while the key
        and guild-pairing.json still exist, then on a confirmed answer the guild files and the device key LAST. Typed codes
        only: never a guild id, device id, key, signature, path or error text. Hub refusals pair HTTP status and code."""
        import base64
        from guildhub import consent, device_key, forget, gate, pairing_state, sharing_state, signing
        store, payload = self.pairing_key_store, payload if isinstance(payload, dict) else {}
        typed = (forget.ForgetStateUnreadable, pairing_state.PairingStateUnreadable, consent.ConsentStateUnreadable,
                 sharing_state.StateBusy, sharing_state.StateUnreadable)

        def key():
            try:
                return "none" if device_key.public_identity(store=store) is None else "present"
            except device_key.CorruptDeviceKeyError:
                return "corrupt"
            except device_key.DeviceKeyError:
                return "unavailable"
        def wipe(keep_marker):  # files first, the key LAST; Clear this PC only keeps (rewrites) an unconfirmed marker
            uncleared = forget.wipe_files(self.home)
            try:
                device_key.delete_key(store=store)
            except Exception:  # noqa: BLE001 - named, never its text
                uncleared.append("device_key")
            if uncleared and keep_marker:
                try:
                    forget.mark_pending(self.home)
                except Exception:  # noqa: BLE001 - the uncleared names still say what is left
                    pass
            return uncleared
        if action == "guild_forget_status":  # local read: never writes, sends or deletes
            try:
                pending = forget.pending(self.home)
            except forget.ForgetStateUnreadable:
                pending = "unreadable"
            try:
                guild_id = pairing_state.load_guild_id(self.home)
            except pairing_state.PairingStateUnreadable:
                guild_id = "unreadable"
            refused, found = gate.Gate(self.home).pairing_refusal(), key()
            paired = found == "present" and guild_id not in (None, "unreadable")
            return {"state": "off" if refused else "ready", "reason": refused, "configured": refused is None, "paired": paired,
                    "key": found, "pending_forget": pending, "receipt": None if paired else forget.read_receipt(self.home)}
        if payload.get("confirm") is not True:
            return {"state": "refused", "reason": "confirm_required"}
        require(self._worker is None or not self._worker.is_alive(), "An action is still running. Wait for its result.")
        try:
            with consent.held(self.home):  # one hold for the whole operation (re-entrant with Gate._send)
                if action == "guild_forget_clear_local":  # Clear this PC only: no network; the hub may still hold data
                    failed = wipe(forget.marked(self.home))
                    return ({"state": "wipe_incomplete", "reason": "partial_wipe", "failed": failed} if failed
                            else {"state": "cleared_local", "reason": None})
                try:  # first, before any early answer: an older receipt is never mistaken for this action's result
                    forget.clear_receipt(self.home)
                except forget.ForgetStateUnreadable:  # said and named, never ignored; nothing else changed
                    return {"state": "error", "reason": "forget_state_unreadable", "failed": [forget.RECEIPT_FILE]}
                guild_id = pairing_state.load_guild_id(self.home)
                identity = device_key.public_identity(store=store) if guild_id else None
                if identity is None:
                    return {"state": "not_paired", "reason": "not_paired"}
                forget.pending(self.home)  # a corrupt or linked marker fails closed before sharing, marker or hub
                hub = gate.Gate(self.home)
                refused = hub.pairing_refusal()
                forget.turn_off_sharing(self.home)
                forget.mark_pending(self.home)
                if refused:  # nothing sent: key and pairing kept, Retry later or Clear this PC only
                    return {"state": "hub_not_configured" if refused == "hub_not_configured" else "refused", "reason": refused,
                            "next": "clear_local"}
                credential = signing.DeviceCredential(base64.urlsafe_b64decode(identity.public_key + "="), guild_id,
                                                      lambda message: device_key.sign(message, store=store))
                response = hub.forget_me(guild_id, credential)
                confirmed, reason = response.status == 200 and response.ok, response.error or "unrecognized_error"
                if confirmed or (response.status == 401 and reason == "auth_invalid"):
                    # The hub answered: no hub-retry marker is kept; what is left is Clear this PC only's to retry.
                    failed = wipe(False)
                    receipt = {"receipt_id": response.receipt_id, "at": response.receipt_at} if confirmed else {}
                    if confirmed and not failed:
                        try:
                            forget.save_receipt(self.home, response.receipt_id, response.receipt_at)
                        except Exception:  # noqa: BLE001 - shown once from memory, said to be unsaved
                            failed = [forget.RECEIPT_FILE]
                    if failed:
                        return {"state": "wipe_incomplete", "reason": "partial_wipe",
                                "hub": "forgotten" if confirmed else "unrecognized", "failed": failed, **receipt}
                    if not confirmed:  # the hub no longer recognizes this PC: signed out, local guild data cleared
                        return {"state": "forgotten_unrecognized", "reason": "auth_invalid", "http_status": 401}
                    return {"state": "forgotten", "reason": None, **receipt}
                if response.status in (0, 200, 500, 503) or (response.status == 401 and reason in ("auth_stale", "auth_replayed", "auth_missing")):
                    return {"state": "pending", "reason": reason, "http_status": response.status, "next": "retry"}
                return {"state": "refused", "reason": reason, "http_status": response.status}
        except device_key.CorruptDeviceKeyError:
            return {"state": "key_corrupt", "reason": "key_corrupt"}
        except device_key.DeviceKeyError:
            return {"state": "key_unavailable", "reason": "key_unavailable"}
        except gate.GateRefused as refusal:
            return {"state": "refused", "reason": refusal.code}
        except Exception as error:  # noqa: BLE001 - a typed result, never a traceback or the exception's text
            return {"state": "error", "reason": error.code if isinstance(error, typed) else "forget_failed"}

    def guild_matrix_view(self):
        """Slice 12b (dark): the guild addon matrix, in memory only (tables T2-T6). Local guards first, then the Gate's
        signed read; typed codes only: never a guild id, device id, key, signature, path or body text."""
        import base64
        from guildhub import device_key, gate, guild_addons, pairing_state, signing
        store, off = self.pairing_key_store, ("hub_not_configured", "not_https", "query_in_url", "reader_disabled", "reader_unavailable")
        states = {"not_paired": "not_paired", "signed_out": "signed_out", "forget_state_unreadable": "error",
                  "state_unreadable": "error", "state_busy": "error"} | dict.fromkeys(off, "off")
        def plain(value):  # the parser's tuples as JSON lists, recursively; nothing added or dropped
            return ({k: plain(v) for k, v in value.items()} if isinstance(value, dict) else
                    [plain(v) for v in value] if isinstance(value, (tuple, list)) else value)
        try:
            hub = gate.Gate(self.home)
            if refused := hub.pairing_refusal():
                raise gate.GateRefused(refused)
            guild_id = pairing_state.load_guild_id(self.home)
            identity = device_key.public_identity(store=store) if guild_id else None
            if identity is None:
                raise gate.GateRefused("not_paired")
            credential = signing.DeviceCredential(base64.urlsafe_b64decode(identity.public_key + "="), guild_id,
                                                  lambda message: device_key.sign(message, store=store))
            response = hub.guild_addons(guild_id, credential)
            state, reason, then = guild_addons.classify(response.status, response.ok, response.error, response.matrix)
            answer = {"state": state, "reason": reason, "next": then}
            if state != "ready":
                return {**answer, "http_status": response.status}
            answer |= {key: plain(response.matrix[key]) for key in ("served_at", "viewer_role", "sharers")}
            json.dumps(answer)  # an int too long for JSON text fails here, typed, never in the bridge's output
            return answer
        except gate.GateRefused as refusal:
            return {"state": states.get(refusal.code, "refused"), "reason": refusal.code, "next": None}
        except pairing_state.PairingStateUnreadable:
            return {"state": "error", "reason": "pairing_state_unreadable", "next": None}
        except device_key.DeviceKeyError as error:
            code = "key_corrupt" if isinstance(error, device_key.CorruptDeviceKeyError) else "key_unavailable"
            return {"state": code, "reason": code, "next": None}
        except Exception:  # noqa: BLE001 - a typed result, never a traceback or the exception's text
            return {"state": "error", "reason": "matrix_failed", "next": None}

    def collection_bytes(self, workflow):
        """The bytes Export collection writes for the full collection, or None if it cannot export one."""
        try:
            return workflow.export_collection()["text"].encode("utf-8")
        except (StewardError, ValueError):
            return None

    def feature_accept(self, plan, payload):
        """Accept rows. When an inbox draft has no rows left, its file is marked seen."""
        from feature_exchange import settle_accepted
        before = plan.load().get("draft")
        result = plan.accept(payload)
        seen = self._read_seen()
        settled = settle_accepted(before, result, seen)
        if settled != seen:
            self._write_seen(settled)
            result = result | {"inbox": self.inbox_view(settled)}
        return result

    def feature_plan(self):
        """KG-01e: the feature plan beside the collection as it is once read. feature_addons() reads the library,
        and that read may follow a tombstone or finish a move to the canonical key (refreshing library.file), so the
        plan's path is taken only after it: a path taken before could name a sibling the move has retired. KG-01f:
        every save re-binds that path under the sibling lock (FeaturePlan.saving)."""
        addons = self.feature_addons()
        return FeaturePlan(self.library.file.with_suffix(".features.json"), addons=addons, library=self.library)

    def feature_addons(self):
        self.require_connected()
        packages, external = self.library.inventory()
        addons = [{"id": key, "name": row["name"], "version": row["version"],
                   "url": row.get("update_source") or row["source"], "folders": list(row["folders"]),
                   "external": False} for key, row in packages.items()]
        addons += [{"id": "external:" + folder, "name": name, "version": version, "folders": [folder],
                    "external": True} for folder, name, version in external]
        return addons

    def workflow(self):
        self.require_connected()
        from portable_steward.curseforge import BrowserPublisher
        return Workflow(self.library, self.progress, BrowserPublisher(self.home, self.progress))

    def cache_file(self):
        """For reading only (KG-01f): the update cache beside the collection as it is now. Saves bind it with
        library.sibling(".updates.json")."""
        self.library.relocate()
        return self.library.file.with_suffix(".updates.json")

    def cache(self):
        return read_json(self.cache_file()) if self.library and self.cache_file().exists() else {"items": {}}

    def snapshot(self):
        if current_thread() is not self._worker and self._worker and self._worker.is_alive():
            status = self.job_status()
            if status["state"] == "running":
                return {**self._running_snapshot, "job": status, "last_update": self.last_update()}
        packages, external, pending, present = {}, [], None, None
        if self.library:
            state = self.library.read()
            packages = state["packages"]
            if self.connection_state() == "connected":
                present = self.library.folders()
                packages, external = self.library.inventory(state=state, folders=present)
            pending = state["pending"]
        cache_state = "saved" if self.library and self.cache_file().exists() else "missing"
        cache = self.cache()
        rows = []
        presence_mismatch_count = 0 if present is not None else None
        from portable_steward.library import required, words
        from portable_steward.change_history import note_coverage

        def relation(names):
            return [{"folder": present[n].name if n in present else n, "present": n in present} for n in sorted(names)]

        # AW-10: project, family, selected release and owned folders stay separate. A sibling at the
        # same project is listed as separately managed, never as one of this package's modules.
        layout, counts = family_layout(packages)

        for key, package in packages.items():
            family = layout[key]
            check = cache.get("items", {}).get(key, {})
            if check.get("installed") != identity(package):
                check = {}
            status = check.get("state", "Not checked")
            last_seen_at = check.get("last_seen_at") or cache.get("checked_at")
            reason = check.get("reason", "")
            if status == "Available" and check.get("candidate") and not recent_observation(last_seen_at):
                status = "Last seen"
                reason = "Cached publisher release needs a fresh check."
            source = package.get("update_source") or package["source"]
            installed_asset = package.get("asset") or {}
            installed_notes = installed_asset.get("notes") or ""
            installed_link = installed_asset.get("changelog_url") or package["source"]
            installed_coverage = note_coverage({"notes": installed_notes, "url": installed_link,
                                                "truncated": len(installed_notes) >= 6000})
            candidate = check.get("candidate")
            if candidate:
                coverage = note_coverage({"notes": candidate.get("notes"), "url": candidate.get("changelog_url") or source,
                                          "truncated": len(candidate.get("notes") or "") >= 6000})
                candidate = {**candidate, "note_coverage": coverage["coverage"], "note_excerpt": coverage["truncated"],
                             "notes_url": coverage["url"]}
            issue = None
            if status == "Choose manually":
                # Older caches have no recorded cause; their manual check is a publisher step.
                issue = desktop_updates.issue_for(reason, kind=check.get("issue_kind") or "publisher_interaction")
            elif status in ("Last seen", "Check unavailable"):
                issue = desktop_updates.issue_for(reason, kind="stale_selection")
            modules = []
            mismatches = None if present is None else []
            if present is not None:
                for folder in package["folders"]:
                    directory = present.get(folder.casefold())
                    mismatch = ("missing" if directory is None else "linked" if is_link(directory)
                                else "missing" if not directory.exists() else "not_directory" if not directory.is_dir() else None)
                    if mismatch:
                        mismatches.append({"folder": folder, "state": mismatch})
                    # Cached TOC header metadata only; it never certifies the folder's files.
                    fields, _ = ({}, False) if mismatch else self.library.toc_fields(directory)
                    modules.append({"folder": folder, "name": display_name(fields.get("title"), folder),
                                    "bundled": folder in family["bundled_folders"],
                                    "required": relation(required(fields)), "optional": relation(words(fields.get("optionaldeps", "")))})
                presence_mismatch_count += len(mismatches)
            rows.append({"id": key, "name": display_name(package.get("publisher_name") or package["name"]), "version": package["version"],
                         "source": source, "installed_source": package["source"], "folders": list(package["folders"]),
                         "status": status, "candidate": candidate, "issue": issue,
                         "presence_mismatches": mismatches,
                         "last_seen_at": last_seen_at,
                         "reason": reason, "notes": installed_notes,
                         "changelog_url": installed_asset.get("changelog_url") or "", "note_coverage": installed_coverage["coverage"],
                         "note_excerpt": installed_coverage["truncated"], "notes_url": installed_coverage["url"],
                         "modules": modules,
                         "family": {"project": (family["project"] or {}).get("url"), "provider": (family["project"] or {}).get("provider"),
                                    "project_id": (family["project"] or {}).get("project_id"),
                                    "family": family["family"], "release": family["release"],
                                    "primary_folder": family["primary_folder"], "bundled_folders": family["bundled_folders"],
                                    "separately_managed": [{"id": other, "name": display_name(packages[other].get("publisher_name") or packages[other]["name"])}
                                                           for other in family["separately_managed"]]}})
        return {"version": VERSION, "game": {"path": str(self.library.game.root),
                "build": self.library.game.version if self.connection_state() == "connected" else None} if self.library else None,
                "installation_state": self.connection_state(), "cache_state": cache_state,
                "presence_mismatch_count": presence_mismatch_count,
                "packages": sorted(rows, key=lambda row: row["name"].casefold()), "counts": counts,
                "external": [{"folder": row[0], "name": row[1], "version": row[2]} for row in external],
                "pending": bool(pending), "fingerprint": identity({"packages": packages, "updates": cache}),
                "checked_at": cache.get("checked_at"), "checked_at_confirmed": bool(cache.get("checked_at_confirmed")),
                "last_attempt_at": cache.get("last_attempt_at"),
                "job": self.job_status(), "last_update": self.last_update(), "startup_error": self.startup_error, "migration": self.migration, "browsers": browsers(),
                "browser_preference": read_json(self.home / "browser-preference.json").get("browser") if (self.home / "browser-preference.json").exists() else None,
                "codex_available": bool(shutil.which("codex.cmd") or shutil.which("codex.exe"))}

    def choose_game(self, path):
        game = Game.find(path)
        self.library = Library(self.home, game)
        self.installation_state = "connected"
        # KG-01c: the folder as selected, as before KG-01c, so a restart opens the same library (Library.__init__).
        self.config["game"] = game.selected or str(game.root)
        write_json(self.config_path, self.config)
        self._game_stamp = self._stamp()
        self.startup_error = ""
        return self.snapshot()

    def check(self):
        self.require_connected()
        previous = self.cache()
        cache = None
        newly_seen = []
        source_unavailable = False
        workflow = None
        try:
            # AW-CF-S0: one workflow, so prime and every resolve of this check share one browser session.
            workflow = self.workflow()
            packages = workflow.library.read()["packages"]
            self.progress("checking", message="Checking publisher releases", completed=0, total=len(packages))
            from portable_steward.library import toc_fields
            checked = {key: dict(row) for key, row in packages.items()}
            for row in checked.values():
                if row.get("adopted") and not row.get("asset"):
                    row["module_versions"] = {folder: toc_fields(self.library.game.addons / folder, self.library.game.interface)[0].get("version", "")
                                              for folder in row["folders"]}
            workflow.curseforge.prime(checked)
            results = publishers.check_updates(checked, resolver=workflow.resolve)
            source_unavailable = any(row["state"] == "Check unavailable" for row in results.values())
            old = previous.get("items", {})
            for key, row in results.items():
                prior = old.get(key, {})
                if row["state"] == "Check unavailable" and prior.get("installed") == identity(packages[key]) and prior.get("candidate"):
                    row.update(state="Last seen", candidate=prior["candidate"],
                               last_seen_at=prior.get("last_seen_at") or previous.get("checked_at"))
                elif row.get("candidate"):
                    newly_seen.append(row)
                row["installed"] = identity(packages[key])
            cache = {**previous, "items": results}
        finally:
            close_job_browser(workflow)
            completed_at = now()
            if cache is None:
                cache = dict(previous)
            else:
                for row in newly_seen:
                    row["last_seen_at"] = completed_at
                if results and not source_unavailable:
                    cache["checked_at"] = completed_at
                    cache["checked_at_confirmed"] = True
            cache["last_attempt_at"] = completed_at
            with self.library.sibling(".updates.json") as path:  # KG-01f: bound under the sibling lock.
                write_json(path, cache)
        self.progress("checked", message="Publisher check finished", completed=len(packages), total=len(packages))
        return self.snapshot()

    def update(self, keys, fingerprint, play=False, brief=False, **options):
        staged = options.pop("staged_pickup", None)
        try:
            self.require_connected()
            if options.get("defer_until_closed"):
                options.setdefault("wait_for_game", self.wait_for_game)
            return desktop_updates.update(self, keys, fingerprint, play, brief, launch_game=launch, **options)
        finally:
            if staged:
                # AW-CF-S1: this job's own pickup folder, and only it; however the job ends. It is removed
                # only as a real direct child of the staging root with no link or reparse point on its path.
                from portable_steward import downloads_pickup
                downloads_pickup.remove_pickup_folder(staged, self.home / "staging" / "downloads-pickup")

    def wait_for_game(self):
        """Block the update worker until require_closed passes. Returns closed, cancelled or stopped.

        Polls the same blocker the writer uses (WoW, the game root and competing addon managers;
        Battle.net may stay open). The switch from waiting to committing happens under the job lock,
        so a cancel either wins before any write or is refused because committing already began.
        """
        while True:
            if self._stopping:
                return "stopped"
            if self._cancel_requested:
                return "cancelled"
            try:
                self.library.game.require_closed()
            except (StewardError, OSError, ValueError) as error:
                with self._job_lock:
                    if self.job and self.job.get("state") == "waiting" and self.job.get("waiting_on") != str(error):
                        self.job["waiting_on"] = str(error)
                        self._save_job()
            else:
                with self._job_lock:
                    if self._stopping:
                        return "stopped"
                    if self._cancel_requested:
                        return "cancelled"
                    self.job.update(state="running", phase="committing", message="WoW closed. Installing the prepared updates.")
                    self.job.pop("waiting_on", None)
                    self._save_job(required=True)
                return "closed"
            self._wake.wait(self.game_poll_seconds)
            self._wake.clear()

    def _waiting_job(self):
        return (self.channel == "desktop" and self.job and self.job.get("action") == "update"
                and self.job.get("state") == "waiting")

    def cancel_deferred(self, job_id):
        """Cancel a prepared batch that is still waiting for WoW. Nothing is written to the game."""
        with self._job_lock:
            require(self.job and self.job.get("action") == "update" and self.job.get("id") == job_id,
                    "Open the latest update before cancelling it.")
            require(self._waiting_job(), "Only prepared updates that are still waiting for WoW to close can be cancelled.")
            worker = self._worker if self._worker and self._worker.is_alive() else None
            if worker:
                self._cancel_requested = True
                self._wake.set()
            else:
                # No engine thread holds this batch (for example right after a restart): settle it here.
                desktop_updates.cancel_items(self.job.get("items") or [])
                deferred = {**(self.job.get("deferred") or {}), "state": "cancelled", "cancelled_at": now()}
                message = desktop_updates.DEFERRED_CANCELLED
                self.job.update(state="failed", phase="cancelled", finished=now(), message=message, deferred=deferred,
                                result={"message": message, "install_message": message, "installed": 0,
                                        "failed": True, "cancelled": True})
                self._save_job()
        if worker:
            worker.join()
        return self.job_status()

    def resume_deferred(self):
        """Continue a batch saved as waiting for WoW after the engine restarted.

        Reuses the saved plan ids and fingerprint, so nothing is downloaded or applied twice. It
        commits only after require_closed passes and never starts Play or the optional brief.
        Returns the job, or None when there is nothing to resume or it cannot resume yet.
        """
        with self._job_lock:
            if not self._waiting_job() or (self._worker and self._worker.is_alive()):
                return None
            job = deepcopy(self.job)
        if self.connection_state() != "connected" or not desktop_updates.is_job_target(self.library, job.get("target")):
            return None  # It stays waiting and can still be cancelled.
        deferred = job.get("deferred") or {}
        payload = {"keys": list(deferred.get("keys") or []), "fingerprint": deferred.get("fingerprint"),
                   "play": bool(deferred.get("play_skipped")), "brief": bool(deferred.get("brief_skipped"))}
        try:
            return self._start_job("update", payload, resume=True, defer_until_closed=True, resumed=True,
                                   prior_items=job.get("items") or [], prior_job_id=job["id"])
        except StewardError:
            return None  # Another update holds the lease. The batch stays waiting.

    def stop_waiting(self):
        """Engine shutdown: a waiting batch stops waiting and stays saved; a commit already started finishes."""
        self._stopping = True
        self._wake.set()

    def dispatch(self, action, payload):
        if action == "waypoint_inbox":
            return self.inbox_view()
        if action == "waypoint_inbox_dismiss":
            return self.inbox_dismiss(payload.get("sha256"))
        if action == "waypoint_inbox_create":
            return self.inbox_create()
        if action == "waypoint_inbox_review":
            return self.inbox_review(payload.get("revision"), payload.get("discard_draft"))
        if action == "snapshot":
            return self.snapshot()
        if action == "browser_preference":
            preferred = payload.get("browser") or None
            require(preferred is None or preferred in browsers(), "Choose a detected browser or Automatic.")
            write_json(self.home / "browser-preference.json", {"browser": preferred})
            return {"message": "Publisher browser saved."}
        if action == "choose_game":
            return self.choose_game(payload["path"])
        if action == "check":
            return self.check()
        workflow = self.workflow()
        try:
            return self._workflow_action(action, payload, workflow)
        finally:
            close_job_browser(workflow)  # AW-CF-S0: a request's browser session ends with the request.

    def _workflow_action(self, action, payload, workflow):
        if action.startswith("feature_"):
            plan = self.feature_plan()
            if action == "feature_snapshot":
                return plan.snapshot()
            if action == "feature_export":
                from feature_exchange import export_batches
                documents = export_batches(plan, self.collection_bytes(workflow))
                return {"document": documents[0], "documents": documents}
            if action == "feature_import":
                return plan.import_exchange(payload.get("document"), payload.get("revision"))
            if action == "feature_draft":
                return plan.draft(payload, self.home / "ai-scratch", self.progress)
            if action == "feature_accept":
                return self.feature_accept(plan, payload)
            if action == "feature_undo":
                return plan.undo(payload)
            if action == "feature_save":
                plan.change(payload)
                return plan.snapshot()
            raise ValueError("Unknown feature action.")
        if action == "discover_existing":
            from portable_steward.discovery import inspect_existing
            return inspect_existing(self.library)
        if action == "adoption_plan":
            return workflow.adoption_plan(payload["selections"])
        if action == "switch_source":
            return workflow.switch_source(payload["key"], payload["source"])
        if action == "link_existing":
            from portable_steward.discovery import link_existing
            return link_existing(self.library, payload["folder"], payload["url"])
        if action == "resolve":
            return workflow.resolve(payload["url"], bool(payload.get("beta")))
        if action == "read_changes":
            from portable_steward.change_history import note_coverage
            from public_changelogs import enrich
            row = next((r for r in self.snapshot()['packages'] if r['id'] == payload.get('key')), None)
            require(row is not None, 'Refresh Collection; this addon changed.')
            asset = row.get('candidate')
            if asset:
                url = asset.get('changelog_url') or row['source']
                notes = asset.get('notes') or ''
                target_version = asset['version']
            else:
                url = row['changelog_url'] or row['installed_source']
                notes = row['notes'] or ''
                target_version = row['version']
            entry = {'name': row['name'], 'from_version': row['version'],
                     'to_version': target_version, 'url': url, 'notes': notes,
                     'truncated': bool(asset and asset.get('truncated')) or len(notes) >= 6000,
                     'status': 'captured' if notes else 'not_found'}
            captured = enrich([entry], self.home, self.progress)[0]
            return captured | note_coverage(captured)
        if action == "install":
            result = workflow.resolve(payload["url"], bool(payload.get("beta")))
            matches = [row for row in result["releases"] if row["id"] == payload.get("asset_id")]
            require(len(matches) == 1, "The selected release changed. Choose it again.")
            plan = workflow.prepare(payload["url"], asset=matches[0], package_id=payload.get("package_id"))
            return workflow.apply(plan["id"])
        if action == "import_zip":
            plan = workflow.prepare(payload["url"], path=payload["path"], package_id=payload.get("package_id"))
            return {"id": plan["id"], "name": plan["preview"]["name"], "version": plan["preview"]["version"],
                    "folders": plan["preview"]["audit"]["addon_folders"]}
        if action == "apply":
            return workflow.apply(payload["plan_id"])
        if action == "remove_plan":
            return workflow.remove_plan(payload["keys"])
        if action == "recover":
            return workflow.recover(payload.get("expected"))
        if action == "undo_apply":
            return workflow.undo(payload.get("receipt"), payload.get("expected"))
        if action == "update":
            require(not payload.get("defer_until_closed"), "Start a background update to prepare it until WoW closes.")
            return self.update(payload["keys"], payload["fingerprint"], bool(payload.get("play")), bool(payload.get("brief")))
        if action == "export_collection":
            return workflow.export_collection(payload.get("keys"), payload.get("name", "My addon collection"))
        if action == "preview_collection":
            return workflow.import_collection(payload["recipe"])
        if action == "prepare_collection":
            return workflow.prepare_collection(payload["recipe"], payload["indices"], bool(payload.get("shared_versions")))
        if action == "apply_collection":
            return workflow.apply_collection(payload["plans"])
        raise StewardError("This action is not supported by this version of Kitguide.")

    def _begin(self, action):
        with self._job_lock:
            if (self.channel == "desktop" and self.library and self.job and self.job.get("action") == "update"
                    and desktop_updates.is_job_target(self.library, self.job.get("target"))):
                with self.library.sibling(".last-update.json") as path:  # KG-01f: bound under the sibling lock.
                    write_json(path, self.job)
            job = {"id": uuid4().hex, "action": action, "state": "running", "phase": "starting",
                   "started": now(), "message": "Starting…", "completed": 0, "total": 0}
            write_json(self.job_path, job)
            self.job = job
            return deepcopy(job)

    def _finish(self, value):
        with self._job_lock:
            # An update with unfinished retained items is never `complete`; see finished_state.
            state = (desktop_updates.finished_state(value) if self.job["action"] == "update"
                     else "failed" if value.get("failed") else "complete")
            self.job.update(state=state, finished=now(), message=value.get("message", "Finished"))
            if value.get("issue"):
                self.job["issue"] = value["issue"]
            deferred = self.job.get("deferred")
            if isinstance(deferred, dict):
                if deferred.get("state") in ("preparing", "waiting", "committing"):
                    deferred["state"] = "finished"
                # A deferred batch that failed before it was staged never leaves items looking prepared.
                for item in self.job.get("items") or []:
                    if item.get("state") in ("queued", "preparing", "prepared"):
                        item.update(state="untouched", message=f"Not installed. {value.get('message', '')}".strip())
                        item.pop("issue", None)
            if self.job["action"] == "update":
                # The job view rebuilds `outcome` from the retained items, so it is not stored twice.
                self.job["result"] = {k: v for k, v in value.items() if k not in {"entries", "items", "brief_pending", "outcome"}}
            self._save_job()

    def _start_brief(self, job_id, entries):
        with self._job_lock:
            record = {"job_id": job_id, "state": "running"}
            if self._brief_worker and self._brief_worker.is_alive():
                record.update(state="failed", message="Another optional brief is still running.")
            self.brief = record
            try:
                write_json(self.brief_path, record)
            except OSError:
                record.update(state="failed", message="Could not save the optional brief job.")
            if record["state"] != "running":
                return

        def work():
            from portable_steward.brief import summarize_with_sources
            try:
                brief = summarize_with_sources(self.home, entries, lambda *_args, **_details: None)
                # The sources stay with the text so the brief always points at what it summarized.
                result = {"state": "complete", "text": brief["text"], "sources": brief["sources"]}
            except Exception as error:
                result = {"state": "failed", "message": str(error)}
            with self._job_lock:
                if self.brief["job_id"] == job_id:
                    self.brief.update(result)
                    try:
                        write_json(self.brief_path, self.brief)
                    except OSError:
                        pass

        self._brief_worker = Thread(target=work, name="Kitguide optional brief", daemon=True)
        self._brief_worker.start()

    def _start_job(self, action, payload, *, resume=False, **options):
        require(self.channel == "desktop" and action in ("check", "update") and isinstance(payload, dict),
                "Choose an update or publisher check.")
        self.require_connected()
        if action == "update" and payload.get("defer_until_closed") is True:
            # The explicit "Prepare now & finish when WoW closes" choice. Never a silent default.
            options["defer_until_closed"] = True
        from portable_steward.library import update_job_guard
        lease = update_job_guard(self.library.game) if action == "update" else None
        if lease:
            lease.__enter__()  # Refuse before recording or queuing a second update.
        try:
            self._running_snapshot = self.snapshot()
            self._cancel_requested = False
            self._wake.clear()
            if resume:
                # The same saved batch continues under its own id; it is not a new job.
                with self._job_lock:
                    initial = deepcopy(self.job)
            else:
                initial = self._begin(action)
        except BaseException:
            if lease:
                lease.__exit__(None, None, None)
            raise

        def work():
            try:
                try:
                    if action == "update":
                        value = self.update(payload["keys"], payload["fingerprint"], bool(payload.get("play")),
                                            bool(payload.get("brief")), **options)
                        if value.get("brief_pending"):
                            self._start_brief(initial["id"], value["entries"])
                    else:
                        self.check()
                        value = {"message": "Publisher check finished"}
                except desktop_updates.WaitStopped:
                    return  # The engine is closing. The batch stays saved as waiting and resumes on reopen.
                except Exception as error:
                    value = {"message": str(error), "failed": True, "issue": desktop_updates.issue_for(error)}
                self._finish(value)
            finally:
                if lease:
                    lease.__exit__(None, None, None)

        self._worker = Thread(target=work, name=f"Kitguide {action}")
        try:
            self._worker.start()
        except BaseException:
            if lease:
                lease.__exit__(None, None, None)
            raise
        return initial

    def _resume_from_downloads(self, payload):
        """AW-CF-S1: resume one waiting CurseForge release from its exact file in the user's Downloads.

        The same gating as `resume_update` (latest job, the item's own manual resume), and only for a
        `user_selected_zip` item. `downloads_pickup` reads exactly one expected file, verifies its browser
        `Zone.Identifier` CDN address and stages a copy; that staged copy runs the unchanged manual resume.
        """
        from addon_workflow import USER_SELECTED_ZIP
        from portable_steward import downloads_pickup
        self.require_connected()
        prior = self.last_update()
        require(prior and prior["id"] == payload.get("job_id"), "Open the latest update results before retrying.")
        key = payload.get("package_id")
        item = next((item for item in prior.get("items") or [] if isinstance(key, str) and item.get("id") == key), None)
        require(item is not None and desktop_updates.manual_resume(item) == USER_SELECTED_ZIP,
                "This release cannot be picked up from Downloads. Use \"Import downloaded ZIP & resume\" if it waits for a download.")
        # Each pickup gets its own fresh folder under this shared parent, which is never wiped: another
        # desktop process may hold a verified copy there. Only this pickup's folder is ever removed here.
        # `pickup` refuses (PickupRefused, below) when this folder or any ancestor such as `<home>/staging`
        # is a link or Windows reparse point, before anything is created in it.
        staging = self.home / "staging" / "downloads-pickup"
        try:
            picked = downloads_pickup.pickup(item, staging, downloads_dir=self.downloads_dir)
        except downloads_pickup.PickupRefused as error:
            raise StewardError(f"{error.reason} Use \"Import downloaded ZIP & resume\" to choose the file yourself.",
                               issue_kind="invalid_archive") from None
        try:
            return self._continue_update({"job_id": prior["id"], "package_id": key, "path": str(picked.path)},
                                         manual=True, evidence=picked.evidence, staged=picked.path.parent)
        except BaseException:
            # Refused (e.g. by the lease) or not started: only this pickup's own real folder is removed.
            downloads_pickup.remove_pickup_folder(picked.path.parent, staging)
            raise

    def _continue_update(self, payload, *, manual=False, evidence=None, staged=None):
        self.require_connected()
        prior = self.last_update()
        require(prior and prior["id"] == payload.get("job_id"), "Open the latest update results before retrying.")
        key = payload.get("package_id")
        if manual:
            # Resume only the exact release that waited for this download; the original selection authorized it.
            # Other unfinished releases keep their own Retry, and a changed one never blocks or joins this import.
            require(isinstance(key, str) and any(item["id"] == key and desktop_updates.manual_resume(item)
                    for item in prior.get("items") or []),
                    "This release does not have a verified ZIP resume available.")
            require(isinstance(payload.get("path"), str) and payload["path"].strip(), "Choose the downloaded ZIP.")
        selection = desktop_updates.retry_selection(self, prior, [key] if manual else payload.get("keys"))
        # A release whose commit was verified after an interruption still needs its history row saved,
        # so a retry may run that bookkeeping alone; it never installs that release again.
        require(selection["keys"] or selection["completed"], "These releases are already installed. Refresh the collection.")
        options = {"prior_items": prior["items"], "prior_job_id": prior["id"],
                   "already_committed": selection["completed"]}
        if manual:
            require(selection["keys"] == [key], "This release does not have a verified ZIP resume available.")
            options["manual_files"] = {key: payload["path"]}
            if evidence is not None:
                options.update(manual_evidence={key: evidence}, staged_pickup=staged)
        # Play is never carried into a retry or resume: WoW starts only from a fresh Update All & Play.
        selection["brief"] = prior.get("brief_requested", False)
        return self._start_job("update", selection, **options)

    def request(self, action, payload):
        self._refresh_game(action)  # Before the unavailable gate: a stuck engine reconnects on its next request.
        if action in {"coach_shared_log_append", "coach_shared_log_view"}:
            import coach_shared_log  # What Kitguide shared: engine home only, never blocked by the game or a job, never the job record
            return coach_shared_log.append(self.home, payload) if action.endswith("append") else coach_shared_log.view(self.home)
        if action == "job_status":
            return self.job_status()
        if action == "snapshot":
            return self.snapshot()
        if action == "guild_sharing_status":
            return self.guild_sharing_status()
        if action in {"guild_pairing_status", "guild_pairing_begin_url"}:  # local only: never blocked by the game or a job
            return self.guild_pairing(action, payload)
        if action in {"guild_consent_status", "guild_consent_preview"}:  # local reads, like the pairing status
            return self.guild_consent_preview() if action == "guild_consent_preview" else self.guild_consent(action)
        if action in {"guild_forget_status", "guild_forget", "guild_forget_clear_local"}:  # status, confirm, busy, work:
            return self.guild_forget(action, payload)  # never the game, the job record or the desktop job
        if action == "guild_matrix_view":  # like the forget writes: waits for a live worker only, never the desktop job
            require(self._worker is None or not self._worker.is_alive(), "An action is still running. Wait for its result.")
            return self.guild_matrix_view()  # not a READ_ACTION: the Gate persists last_sent_ms when it signs
        if self.installation_state == "unavailable" and action not in {
                "choose_game", "change_history", "storage_summary", "job_notes", "waypoint_inbox", "cooldowns_view", "skills_view", "raid_readiness_view", "browser_preference",
                "cancel_update", "guild_sharing_tick", "guild_pairing_pair", "guild_pairing_check", "guild_pairing_clear_key",
                "guild_consent_grant", "guild_consent_revoke", "guild_consent_check"}:  # Turning sharing off never needs the game. Cancelling a waiting batch writes only Kitguide's own job record.
            self.require_connected()
        if action == "change_history":
            from portable_steward.change_history import ChangeHistory
            return {"entries": ChangeHistory(self.library).entries() if self.library else []}
        if action == "storage_summary":
            from portable_steward.storage_summary import storage_summary
            return storage_summary(self.home, getattr(self.library, "cache_home", None))
        if action == "recovery_status":
            return recovery_status(self.library) if self.library else {"pending": None, "last_recovered": None}
        if action == "undo_history":
            return undo_history(self.library) if self.library else {"entries": []}
        if action == "undo_preview":
            require(self.library is not None, "Choose your WoW Forever installation first.")
            return undo_preview(self.library, payload.get("receipt"))
        if action == "job_notes":
            from portable_steward.change_history import note_coverage
            job_id = payload.get("job_id")
            result = self.last_update()
            require(result and result["id"] == job_id, "Open the latest update results to read its notes.")
            path = self.home / "changes" / f"{result['id']}.json"
            entries = read_json(path)["entries"] if path.exists() else []
            return {"entries": [entry | note_coverage(entry) for entry in entries]}
        if action == "waypoint_inbox":
            # The banner scan only reads the inbox, so a running check or update never blocks it.
            return self.inbox_view()
        if action == "cooldowns_view":
            # Reads only the Waypoint inbox folder, like the banner scan, so a running action never blocks it.
            from cooldowns_exchange import cooldowns_view
            return cooldowns_view()
        if action == "skills_view":
            # Read-only like cooldowns_view: a separate reader of the same inbox folder.
            from skills_exchange import skills_view
            return skills_view()
        if action == "raid_readiness_view":
            # Read-only like skills_view: a separate reader of the same inbox folder. It carries no cooldowns.
            from raid_readiness_exchange import raid_readiness_view
            return raid_readiness_view()
        if action == "cancel_update":
            return self.cancel_deferred(payload.get("job_id"))
        with self._job_lock:
            waiting = self._waiting_job()
        # Also after a restart, before the wait resumes: one staged batch per installation at a time.
        require(not waiting, "Prepared updates are waiting for WoW to close. Cancel them or let them finish first.")
        require(self._worker is None or not self._worker.is_alive(), "An action is still running. Wait for its result.")
        if action == "guild_sharing_tick":
            # Waits for running actions like any writing action, but is never recorded as the desktop job: a
            # periodic tick must not replace the job the UI shows or hold back the startup publisher check.
            return self.guild_sharing_tick()
        if action in {"guild_pairing_pair", "guild_pairing_check", "guild_pairing_clear_key"}:
            return self.guild_pairing(action, payload)  # like the tick: waits for a running action, never the desktop job
        if action in {"guild_consent_grant", "guild_consent_revoke", "guild_consent_check"}:
            return self.guild_consent(action)  # like the pairing writes: waits for a running action, never the desktop job
        if action == "start_job":
            return self._start_job(payload.get("action"), payload.get("payload", {}))
        if action in ("retry_update", "resume_update"):
            return self._continue_update(payload, manual=action == "resume_update")
        if action == "resume_from_downloads":
            return self._resume_from_downloads(payload)
        tracked = action not in READ_ACTIONS
        if tracked:
            self._begin(action)
        try:
            value = self.dispatch(action, payload)
            if action == "update":
                if value.get("failed"):
                    self._finish(value)
                    raise UpdateUnfinished(value)
                if value.pop("brief_pending", False):
                    from portable_steward.brief import summarize
                    try:
                        value["brief"] = summarize(self.home, value["entries"], self.progress)
                    except Exception as error:
                        value["brief_error"] = f"Updates are complete. The optional brief was unavailable: {error}"
                if value.get("launch", {}).get("state") == "complete":
                    # The headline follows Play; `install_message` keeps the install result readable.
                    value["message"] = value["launch"]["message"]
        except Exception as error:
            if tracked and self.job.get("state") == "running":
                self._finish({"message": str(error), "failed": True, "issue": desktop_updates.issue_for(error)})
            raise
        if tracked:
            self._finish(value)
        if action == "update":
            value["continuation"] = (self.job_status() or {}).get("continuation")
        return value

    def join_workers(self, *, include_brief=True):
        # Keep the engine lease until the main operation has stopped, even on pipe EOF.
        if self._worker:
            self._worker.join()
        if include_brief and self._brief_worker:
            self._brief_worker.join()


class OldAppRunning(Exception):
    """old/writer.lock is locked by another process: EACCES from the lock call, nothing else. Not a StewardError."""


@contextmanager
def exclusive_existing(home):
    """old/writer.lock locked like exclusive() does, but opened "r+b": a missing folder or file is an OSError, never made.
    The open is outside the lock's try, so its errors (EACCES too) are never contention; any other lock error is raised."""
    import msvcrt
    with safe_path(Path(home) / "writer.lock").open("r+b") as stream:  # a fresh stream is at byte 0
        try:
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as error:
            if error.errno == errno.EACCES:
                raise OldAppRunning() from error
            raise
        try:
            yield
        finally:
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


def _typed(outcome, allowed):
    """{"status", "files"} only for an Outcome whose status this phase may answer; anything else, a look-alike too, is failed."""
    typed = isinstance(outcome, home_migration.Outcome) and outcome.status in allowed
    return {"status": outcome.status, "files": outcome.files} if typed else {"status": "failed", "files": 0}


def move_old_home(home, old):
    """Copy the old app ID's folder into `home` (main holds its lock); {"status", "files"}. The gate, plan(), first and
    lock-free; only a copy takes old's lock (never created), and migrate_home decides on whatever is there under both
    locks (N1). Exactly five expressions give a status; any other exception, a failed unlock included, is failed."""
    try:
        early = home_migration.plan(old, home)  # an Outcome, or None to copy
        if early is not None:
            return _typed(early, GATE)
        with exclusive_existing(old):
            return _typed(home_migration.migrate_home(old, home), AFTER_COPY)
    except LinkedPath:  # old or its lock became a link after the gate
        return {"status": "refused_link", "files": 0}
    except OldAppRunning:
        return {"status": "old_app_running", "files": 0}
    except Exception:  # the catch-all
        return {"status": "failed", "files": 0}


def refuse_to_start(migration, lines, output):
    """The data did not move, so no Desktop is built: every request gets STOPPED and the typed outcome."""
    try:
        getattr(lines, "reconfigure", lambda **_: None)(errors="replace")  # bytes that are not UTF-8 are a garbled line too
        for line in iter(lambda: lines.readline(MAX_MESSAGE + 1), ""):
            try:
                request_id = json.loads(line).get("id") if len(line) <= MAX_MESSAGE else None
            except Exception:  # any line that does not parse (bad JSON, nesting too deep, not an object) has no id
                request_id = None
            output({"id": request_id if type(request_id) is int else None, "ok": False, "error": STOPPED, "migration": migration})
    except OSError:  # a closed pipe on read or write (BrokenPipeError, or EINVAL on Windows)
        pass


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--home", required=True)
    parser.add_argument("--migrate-from")
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
        sys.stdin.reconfigure(encoding="utf-8")
    def output(value):
        print(json.dumps(value, ensure_ascii=False), flush=True)
    with exclusive(safe_path(args.home)):
        migration = move_old_home(safe_path(args.home), args.migrate_from) if args.migrate_from is not None else None
        if migration is not None and migration["status"] not in MOVED:
            return refuse_to_start(migration, sys.stdin, output)
        app = Desktop(args.home, lambda value: output({"event": "progress", "data": value}), migration=migration)
        try:
            app.resume_deferred()
        except Exception:
            pass  # A batch that cannot resume yet stays waiting; the user can still cancel it.
        try:
            while line := sys.stdin.readline(MAX_MESSAGE + 1):
                request_id = None
                try:
                    require(len(line) <= MAX_MESSAGE and line.endswith("\n"), "Request is too large.")
                    message = json.loads(line)
                    request_id = message["id"]
                    require(type(request_id) is int and isinstance(message.get("payload", {}), dict), "Invalid desktop request.")
                    value = app.request(message["action"], message.get("payload", {}))
                except Exception as error:
                    output({"id": request_id, "ok": False, "error": str(error)})
                else:
                    output({"id": request_id, "ok": True, "data": value})
        except BrokenPipeError:
            pass
        finally:
            app.stop_waiting()
            app.join_workers(include_brief=False)


if __name__ == "__main__":
    main()
