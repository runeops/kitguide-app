"""Project receipt-store adapter for the shared Kitguide workflow.

Uses the established recovery transaction with Kitguide as the only executor.
Other managers are optional read-only evidence sources, never required runtimes.
"""
from __future__ import annotations
from datetime import datetime, timezone
import json
from pathlib import Path
from uuid import uuid4

from addon_files import digest, safe_path, StewardError
from addon_workflow import identity, link
from publisher_sources import canonical
from harness_state import file_lock, read_json, write_json_atomic
from portable_steward.library import Game, Library, ordinary_tree, require, unpack
from portable_steward.publishers import kept_family, kept_identity
from live_replacement_transaction import begin, apply, commit, recover, inspect_targets, tree_fingerprints, database_fingerprint
from live_replace_updates import scoped_preflight, check_pending, verify_protected
from replacement_transaction import _fingerprint


def owned_folders(installed):
    """Folders each independently managed package owns, bundled components included.

    AW-10: a `bundled_by` row is never its own package; its folders (and any recorded
    `bundled_folders`) belong to the owner for inventory, hashing, scope and replacement.
    """
    bundled = {}
    for row in installed:
        if row.get("bundled_by"):
            bundled.setdefault(row["bundled_by"], []).extend(row.get("folders", []))
    owned = {}
    for row in installed:
        if row.get("bundled_by"):
            continue
        folders = {}
        for folder in [*row.get("folders", []), *row.get("bundled_folders", []), *bundled.get(row["key"], [])]:
            folders.setdefault(folder.casefold(), folder)
        owned[row["key"]] = list(folders.values())
    return owned


class ProjectLibrary(Library):
    def __new__(cls, root):
        from project_store import binding, SharedProjectLibrary
        if binding(root):
            return SharedProjectLibrary(root)
        return super().__new__(cls)

    def __init__(self, root):
        self.root = Path(root)
        self.state_path = self.root / "reports/session-state.json"
        self.state = read_json(self.state_path)
        self.lock = self.root / "reports/addon-lock.json"
        self.home = self.root / "reports/addon-library"
        self.cache_home = self.root / "staging-during-play/library-downloads"
        self.file = self.home / "active.json"
        self.game = Game(Path(self.state["target"]["game_root"]), self.state["target"]["build"])

    def read(self, keys=()):
        packages = {}
        installed = [row for row in read_json(self.lock)["packages"] if row.get("package_status") == "installed"]
        owned = owned_folders(installed)
        for record in installed:
            if record["key"] not in owned:
                continue
            source = canonical(record.get("source_url")) or record.get("source_url", "Local ZIP")
            try:
                source = link(source)["source"]
            except (StewardError, ValueError):
                pass
            packages[record["key"]] = {"name": record.get("name") or record["key"],
                "source": source, "update_source": (record.get("update_source") or {}).get("url", source), "version": record["version"],
                "folders": {name: ordinary_tree(self.game.addons / name) if record["key"] in keys else None for name in owned[record["key"]]},
                "record_digest": identity(record), "asset": record.get("workflow_asset")}
            if record.get("workflow_family"):
                packages[record["key"]]["family"] = record["workflow_family"]
            if record.get("provider_identity"):
                packages[record["key"]]["provider_identity"] = record["provider_identity"]
        return {"packages": packages, "pending": read_json(self.file) if self.file.exists() else None}

    def bind_record(self, key):
        """Only hash files in the action being reviewed; keep inventory cheap."""
        return self.read([key])["packages"].get(key)

    def save_adoption(self, records, expected):
        with file_lock(self.root / "reports/harness-writer.lock"):
            require(identity(self.read()["packages"]) == expected and not self.pending(), "The collection changed. Refresh adoption.")
            locked = read_json(self.lock)
            for row in records:
                locked["packages"].append({"key": "adopted-" + row["id"][:16], "name": row["name"],
                    "version": row["version"], "source_url": row["source"], "folders": list(row["folders"]),
                    "adopted_folder_hashes": row["folders"], "version_evidence": row["version_evidence"],
                    "package_status": "installed", "outcome": "installed", "managed_by": "manual:publisher",
                    "installation_writer": "addonwell:native", "activation_status": "not_recorded",
                    "runtime_status": "not_recorded", "installed_tree_sha256": _fingerprint({name: self._files(self.game.addons / name) for name in row["folders"]}),
                    "reason": "Adopted at the user's request; existing files kept."})
            write_json_atomic(self.lock, locked)

    def save_source(self, key, source):
        with file_lock(self.root / "reports/harness-writer.lock"):
            require(not self.pending(), "Recover the interrupted change before switching publishers.")
            locked = read_json(self.lock)
            row = next((r for r in locked["packages"] if r["key"] == key and r.get("package_status") == "installed"), None)
            require(row is not None, "Refresh this addon before changing its publisher.")
            self.protect(row["folders"])
            row["update_source"] = {"url": source, "provider": "GitHub" if source.startswith("https://github.com/") else "CurseForge",
                                    "selected_by": "user", "selected_at": datetime.now(timezone.utc).isoformat()}
            write_json_atomic(self.lock, locked)

    def pending(self):
        return self.file.exists()

    def inspect(self, archive, **options):
        result = super().inspect(archive, **options)
        from replacement_policy import ENGLISH_GEARQUEST_RELEASES
        asset = result.get("asset") or {}
        for rule in ENGLISH_GEARQUEST_RELEASES:
            if (result["source"] == rule["source_url"] and asset.get("id") == rule["file_id"]
                    and result["audit"]["sha256"] == rule["archive_sha256"]):
                result["audit"]["omitted_folders"] = [rule["folder"]]
                result["audit"]["addon_folders"] = [name for name in result["audit"]["addon_folders"] if name != rule["folder"]]
        return result

    def recipe_inventory(self):
        """One entry per independently managed package; a bundled row stays under its owner.

        AW-10: a `bundled_by` row is never exported or matched as its own package, and its folders
        (and any recorded `bundled_folders`) stay in the owner's folders, so counts keep them.
        """
        installed = [row for row in read_json(self.lock)["packages"] if row.get("package_status") == "installed"]
        owned = owned_folders(installed)
        return {row["key"]: {"name": row.get("name", row["key"]), "version": row["version"],
                             "source": row.get("source_url", "Local ZIP"), "asset": row.get("workflow_asset"),
                             "release_url": row.get("publisher_file_url"), "folders": owned[row["key"]],
                             **({"family": row["workflow_family"]} if row.get("workflow_family") else {}),
                             **({"provider_identity": row["provider_identity"]} if row.get("provider_identity") else {})}
                for row in installed if row["key"] in owned}

    def protected_folders(self):
        return {"wayfarer", "emberkeep", self.state["target"].get("protected_folder", "").casefold()}

    def check_scope(self, old, new, staged):
        names = set((old or {}).get("folders", {})) | set((new or {}).get("folders", {}))
        self.protect(names)
        super().check_scope(old, new, staged)

    def review_remove(self, selected):
        super().review_remove(selected)
        folders = {folder for row in selected.values() for folder in row["folders"]}
        for record in read_json(self.lock)["packages"]:
            if record.get("package_status") == "installed" and record["key"] not in selected and not record.get("bundled_by"):
                require(not folders & set(record.get("folders", [])), "Another addon owns a selected folder. Remove its owner instead.")

    def _closed(self):
        require(read_json(self.state_path)["target"] == self.state["target"], "The selected game changed. Review again.")
        scoped_preflight(self.state)
        verify_protected(self.state)

    def remove_many(self, keys, progress=None):
        return self._change(None, keys, progress)

    def change(self, preview=None, package_id=None):
        return self._change(preview, [package_id] if package_id else [], None)

    def _change(self, preview, keys, progress):
        report = progress or (lambda *a, **kw: None)
        self.home.mkdir(parents=True, exist_ok=True)
        with file_lock(self.root / "reports/live-writer.lock", timeout_seconds=0):
            check_pending()
            require(not self.file.exists(), "Recover the interrupted library action first.")
            self._closed()  # Before any game-directory scratch creation.
            locked = read_json(self.lock)
            records = {p["key"]: p for p in locked["packages"]}
            packages = self.read(keys)["packages"]
            require(all(key in packages for key in keys), "Refresh the collection before applying.")
            selected = {key: packages[key] for key in keys}
            if preview:
                require(len(keys) <= 1, "Choose one addon for an exact release change.")
                # AW-13: the shared identity rule, before any game-directory work; refuses what needs a choice.
                provider_identity = kept_identity(preview, next(iter(selected.values()), None))
                self.review(preview, next(iter(selected.values()), None))
            else:
                self.review_remove(selected)
            old_folders = {folder for row in selected.values() for folder in row["folders"]}
            folders = sorted(old_folders | set(preview["audit"]["addon_folders"] if preview else []))
            self.protect(folders)
            profile = None  # Kitguide owns execution; other managers remain untouched.
            before, manager = inspect_targets(self.game.addons, folders, profile)
            run = self.root / "backups/live-replacement" / ("run-" + uuid4().hex)
            run.mkdir(parents=True)
            write_json_atomic(run / "library-before.json", locked)
            begin(run, self.game.addons, folders, profile, before, manager)
            candidate = run / "library-candidate"
            if preview:
                require(digest(Path(preview["archive"])) == preview["audit"]["sha256"], "Archive changed after review.")
                unpack(Path(preview["archive"]), preview["audit"], candidate)
            else:
                candidate.mkdir()
            native_profile = None
            after = tree_fingerprints(candidate, folders)
            require(all(after[name] for name in (preview["audit"]["addon_folders"] if preview else [])), "Candidate folders are incomplete.")
            next_lock = json.loads(json.dumps(locked))
            if preview:
                # AW-10: a repository is a location, not one package. A new package gets its own key so a
                # second family released at the same project never overwrites the first one's record.
                key = keys[0] if keys else "added-" + uuid4().hex
                require(keys or all(p["key"] != key for p in next_lock["packages"]), "Refresh the collection before applying.")
                row = next((p for p in next_lock["packages"] if p["key"] == key), None)
                if row is None:
                    row = {"key": key, "activation_status": "not_recorded", "runtime_status": "not_recorded"}
                    next_lock["packages"].append(row)
                asset = preview.get("asset") or {}
                # Retain the exact archive for subsequent review/recovery; never treat it as runtime evidence.
                row.update(name=preview["name"], version=preview["version"], outcome="installed", package_status="installed",
                    source_url=preview["source"], folders=preview["audit"]["addon_folders"], archive_sha256=preview["audit"]["sha256"],
                    archive_path=str(Path(preview["archive"]).relative_to(self.root)).replace("\\", "/"),
                    file_id=asset.get("id"), project_id=asset.get("project_id"), managed_by="manual:publisher", installation_writer="addonwell:native",
                    workflow_asset=asset, installed_tree_sha256=_fingerprint({name: self._files(candidate / name) for name in preview["audit"]["addon_folders"]}),
                    publisher_file_url=asset.get("changelog_url", preview["source"]),
                    installed_changelog={"url": asset.get("changelog_url"), "notes": asset.get("notes", ""), "version": preview["version"]},
                    reason="Installed through Kitguide’s native workflow; saved settings preserved.", user_removed=False)
                row.pop("update_source", None)
                # AW-10: a manual GitHub ZIP's public family pattern; a publisher asset replaces it. An update
                # whose preview names none (`download.zip`) keeps the one already known, whoever called this.
                family = kept_family(preview, next(iter(selected.values()), None))
                row.pop("workflow_family", None)
                if family:
                    row["workflow_family"] = family
                row.pop("provider_identity", None)
                if provider_identity:
                    row["provider_identity"] = provider_identity
                row["omitted_folders"] = preview["audit"].get("omitted_folders", [])
                # A bundled folder this release no longer ships left with the transaction above; its
                # record must not keep reporting it as owned.
                shipped = {name.casefold() for name in preview["audit"]["addon_folders"]}
                if "bundled_folders" in row:
                    row["bundled_folders"] = [name for name in row["bundled_folders"] if name.casefold() in shipped]
                for child in next_lock["packages"]:
                    if child.get("bundled_by") == key and child.get("package_status") == "installed":
                        kept = [name for name in child.get("folders", []) if name.casefold() in shipped]
                        if kept:
                            child["folders"] = kept
                        else:
                            child.update(package_status="removed", outcome="removed",
                                         reason=f"No longer shipped by {preview['name']} {preview['version']}; removed with that update.")
            else:
                for row in next_lock["packages"]:
                    if row["key"] in keys or row.get("bundled_by") in keys:
                        row.update(package_status="removed", outcome="removed", user_removed=True,
                                   reason="Removed at the user’s request. Saved settings preserved.")
            write_json_atomic(run / "library-after.json", next_lock)
            intent = {"run": run.name, "profile": str(profile) if profile else None, "target": str(self.game.root),
                      "build": self.game.version, "keys": keys, "before": identity(locked), "after": identity(next_lock)}
            write_json_atomic(self.file, intent)
            def checkpoint(point):
                if point == "before_mutation":
                    self._closed()
                    require(identity(read_json(self.lock)) == intent["before"], "Collection changed during preparation.")
            apply(run, self.game.addons, folders, profile, candidate, native_profile,
                  expected_candidate_addons=after,
                  expected_candidate_database=database_fingerprint(native_profile / "db.sqlite") if native_profile else None,
                  checkpoint=checkpoint)
            verify_protected(self.state)
            write_json_atomic(self.lock, next_lock)
            commit(run)
            write_json_atomic(self.home / f"{run.name}.json", intent | {"status": "installed" if preview else "removed",
                              "at": datetime.now(timezone.utc).isoformat(), "settings": "preserved"})
            self.file.unlink()
            for key in keys:
                report("installed" if preview else "removed", key, "Completed; saved settings kept")

    @staticmethod
    def _files(folder):
        from steward import walk_files
        return {p.relative_to(folder).as_posix(): {"size": p.stat().st_size, "sha256": digest(p)} for p in walk_files(folder)}

    def recover(self):
        if not self.file.exists():
            from live_replace_updates import ACTIVE, recover_run
            require(ACTIVE.exists(), "No interrupted change needs recovery.")
            pending = read_json(ACTIVE)
            return recover_run(self.root / "backups/live-replacement" / pending["run_id"])
        with file_lock(self.root / "reports/live-writer.lock", timeout_seconds=0):
            intent = read_json(self.file)
            require(intent["target"] == str(self.game.root) and intent["build"] == self.game.version, "Recovery belongs to another game build.")
            self._closed()
            run = self.root / "backups/live-replacement" / intent["run"]
            before, after = read_json(run / "library-before.json"), read_json(run / "library-after.json")
            require(identity(before) == intent["before"] and identity(after) == intent["after"]
                    and identity(read_json(self.lock)) in (intent["before"], intent["after"]), "Collection changed after interruption; inspect recovery records.")
            completed = read_json(run / "live-transaction.json")["state"] == "committed"
            if completed:
                require(identity(read_json(self.lock)) == intent["after"], "Completed change has inconsistent ownership records.")
                commit(run)
            else:
                recover(run, self.game.addons, Path(intent["profile"]) if intent["profile"] else None,
                        checkpoint=lambda point: self._closed() if point == "before_recovery_mutation" else None)
                write_json_atomic(self.lock, before)
            self.file.unlink()
            return {"message": "The completed change was retained; recovery cleanup is finished."} if completed else None
