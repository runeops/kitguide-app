"""Local dashboard projection of the same installation library as the desktop.

Only the native library owns current collection/source/recovery state. Historical
project receipts remain readable; generated views never write back to the library.
"""
from contextlib import nullcontext
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
import os

from addon_files import read_json, write_json, digest
from addon_workflow import identity
from portable_steward.library import Game, Library, require, installation_guard


def binding(root):
    path = Path(root) / "reports/shared-store.json"
    return read_json(path) if path.is_file() else None


def native(root):
    selected = binding(root)
    require(selected, "Connect this dashboard to the shared Kitguide collection first.")
    state = read_json(Path(root) / "reports/session-state.json")
    require(str(Path(selected["game"])) == str(Path(state["target"]["game_root"])), "The shared collection targets a different installation.")
    return Library(Path(selected["home"]), Game(Path(selected["game"]), state["target"]["build"]))


def connect(root, home):
    """One-time metadata migration, keeping both previous inputs as evidence."""
    root, home = Path(root), Path(home)
    target = read_json(root / "reports/session-state.json")["target"]
    library = Library(home, Game(Path(target["game_root"]), target["build"]))
    with installation_guard(library.game):
        current = library.read()
        require(not current["pending"], "Recover the interrupted desktop change before connecting interfaces.")
        old = read_json(root / "reports/addon-lock.json")
        records = [r for r in old["packages"] if r.get("package_status") == "installed"]
        names = lambda row: {name.casefold() for name in row["folders"]}
        for key, row in current["packages"].items():
            matches = [r for r in records if names(r) == names(row)]
            require(len(matches) == 1, f"{row['name']}: reconcile its folder ownership before connecting the collection.")
            row["project_key"] = matches[0]["key"]
            if matches[0].get("archive_sha256") and not row.get("archive_sha256"):
                row["archive_sha256"] = matches[0]["archive_sha256"]
            if row["source"].startswith("https://www.curseforge.com/") and not row.get("asset"):
                row["publisher_file_id"] = matches[0].get("file_id")
        require(len(records) == len(current["packages"]), "The two collections contain different packages. Reconcile them before connecting.")
        history = root / "reports/shared-store-migration"
        # Everything connect writes is decided first; reads (and any refusal) come before the first write.
        evidence = library.read() if not (history / "before.json").exists() else None
        # Feature plans use canonical addon IDs on both surfaces. Keep every
        # manual row, note and protection choice, and materialize the old base.
        from feature_preferences import store
        prior = store(root).snapshot() if not binding(root) else None
        # KG-01f: the plan beside the collection is read and saved bound under the sibling lock. The lock is taken
        # (busy or held refuses) before connect writes anything of its own, so a refusal here writes nothing of
        # connect's: the collection, its siblings, the migration evidence and the binding stay as the locked read
        # above left them. That read is not gated by siblings.lock: on an unstamped collection it has already written
        # the KG-01e M1 stamp (its own write, under writer.lock). Lock order: writer.lock -> siblings.lock; no read()
        # inside it.
        with (library.sibling(".features.json") if prior else nullcontext()) as features:
            if evidence is not None:
                write_json(history / "before.json", {"native": evidence, "project": old})
                if (root / "reports/update-watch.json").exists():
                    write_json(history / "publisher-before.json", read_json(root / "reports/update-watch.json"))
            write_json(library.file, current)
            if prior:
                previous = read_json(features) if features.exists() else {"schema_version": 2, "features": {}}
                write_json(history / "features-before.json", previous)
                aliases = {r["project_key"]: key for key, r in current["packages"].items()}
                for row in prior["features"]:
                    item = deepcopy(row)
                    feature = item.pop("feature")
                    item["owner"] = aliases.get(item["owner"], item["owner"])
                    for support in item.get("supports", []):
                        support["addon"] = aliases.get(support.get("addon"), support.get("addon"))
                    previous["features"].setdefault(feature, item)
                previous.pop("draft", None)  # Old contexts cannot authorize new edits.
                previous.pop("undo", None)
                write_json(features, previous)
            write_json(root / "reports/shared-store.json", {"schema": 1, "home": str(home), "game": str(library.game.root),
                       "library": str(library.file), "connected_at": datetime.now(timezone.utc).isoformat()})
    project(root)
    return {"packages": len(current["packages"]), "library": str(library.file), "game_files_changed": False}


def project(root):
    """Refresh legacy report consumers from the canonical store, idempotently."""
    root = Path(root)
    if not binding(root):
        return
    from harness_state import file_lock
    library = native(root)
    current = library.read()
    # A transaction's intermediate ledger must never be projected as committed.
    if current["pending"]:
        return
    with file_lock(root / "reports/harness-writer.lock"):
        path = root / "reports/addon-lock.json"
        lock = read_json(path)
        before = deepcopy(lock)
        old = {r["key"]: r for r in lock["packages"]}
        for key, row in current["packages"].items():
            alias = row.get("project_key", "added-" + key)
            record = old.get(alias)
            if record is None:
                record = {"key": alias, "activation_status": "not_recorded", "runtime_status": "not_recorded"}
                lock["packages"].append(record)
            asset = row.get("asset") or {}
            if ((record.get("version"), record.get("source_url"), record.get("workflow_asset"))
                    != (row["version"], row["source"], asset or None)):
                # Project the restored publisher evidence instead of carrying IDs
                # from the release that was just replaced.
                for field in ("archive_sha256", "file_id", "project_id", "publisher_file_url", "changelog_url"):
                    record.pop(field, None)
            record.update(name=row["name"], version=row["version"], source_url=row["source"], folders=list(row["folders"]),
                          workflow_asset=asset or None, native_package_id=key,
                          native_record_sha256=identity(row), installation_writer="addonwell:native",
                          managed_by="addonwell:native", package_status="installed", outcome="installed")
            record.pop("user_removed", None)
            record.pop("workflow_family", None)
            record.pop("provider_identity", None)
            if row.get("provider_identity"):
                record["provider_identity"] = row["provider_identity"]  # AW-13: public ID and verified aliases.
            if row.get("family") and not asset:
                record["workflow_family"] = row["family"]  # AW-10: a manual GitHub ZIP's public family.
            if row.get("archive_sha256"):
                record["archive_sha256"] = row["archive_sha256"]
            record["installed_tree_sha256"] = identity(row["folders"])
            record["installed_tree_hash_method"] = "SHA-256 of canonical JSON folder-to-native-tree-hash map; native_record_sha256 binds the full canonical package."
            if asset:
                record.update(file_id=asset["id"], project_id=asset.get("project_id"),
                              publisher_file_url=asset.get("changelog_url"), changelog_url=asset.get("changelog_url"))
            elif row.get("publisher_file_id") is not None:
                record["file_id"] = row["publisher_file_id"]
            chosen = row.get("update_source", row["source"])
            record["update_source"] = {"url": chosen, "provider": "GitHub" if chosen.startswith("https://github.com/") else "CurseForge",
                                       "project_id": asset.get("project_id") if chosen == row["source"] else None}
        for record in lock["packages"]:
            if record.get("native_package_id") and record["native_package_id"] not in current["packages"]:
                record.update(package_status="removed", outcome="removed", user_removed=True)
        if lock != before:
            write_json(path, lock)
        cache_path = library.file.with_suffix(".updates.json")
        cache = read_json(cache_path) if cache_path.exists() else {"items": {}}
        rows = []
        for key, row in current["packages"].items():
            alias = row.get("project_key", "added-" + key)
            record = next(r for r in lock["packages"] if r["key"] == alias)
            check = cache.get("items", {}).get(key, {})
            if check.get("installed") != identity(row):
                check = {}
            candidate = check.get("candidate") or {}
            source = row.get("update_source", row["source"])
            available = check.get("state") in ("Available", "Last seen") and bool(candidate)
            rows.append({"key": alias, "source_url": source, "installed_version": row["version"],
                "installed_file_id": record.get("file_id"), "checked_at_utc": cache.get("checked_at"),
                "status": "newer_candidate" if available else "checked" if check.get("state") == "Current" else "unresolved",
                "reason": check.get("reason", "Check for updates to refresh this collection."),
                "available_version": candidate.get("version"), "available_file_id": candidate.get("id"),
                "publisher_project_id": candidate.get("project_id"), "publisher_file_url": candidate.get("changelog_url"),
                "provider": "github" if source.startswith("https://github.com/") else "curseforge_browser",
                "browser": candidate.get("browser"),
                "release_tag": candidate.get("version"), "asset_name": candidate.get("name"),
                "publisher_sha256": candidate.get("sha256"), "changelog_notes": candidate.get("notes", ""),
                "source_changed": source != row["source"], "native_candidate": True,
                "publisher_flavor": candidate.get("flavour"), "publisher_game_version": candidate.get("game_version"),
                "publisher_release_type": "beta" if candidate.get("beta") else "release"})
        watch_path = root / "reports/update-watch.json"
        watch = read_json(watch_path) if watch_path.exists() else {}
        new_watch = deepcopy(watch)
        new_watch.update(items=[r for r in rows if r["status"] == "newer_candidate"],
                         poll={"checked_at_utc": cache.get("checked_at"), "installed_lock_sha256": digest(path), "rows": rows},
                         canonical_store=str(library.file))
        if new_watch != watch:
            write_json(watch_path, new_watch)


class SharedProjectLibrary:
    """Legacy row keys are presentation aliases; all writes use Library."""
    def __init__(self, root):
        self.root = Path(root)
        self.native = native(root)
        self.home, self.game = self.native.home, self.native.game

    @property
    def file(self):
        """KG-01f: always the native library's current file (a read, a relocate or a bound save may rebind it),
        never a copy taken at construction."""
        return self.native.file

    def __getattr__(self, name):
        return getattr(self.native, name)

    def key(self, alias):
        return next((key for key, row in self.native.read()["packages"].items()
                     if alias in (key, row.get("project_key", "added-" + key))), alias)

    def read(self, keys=()):
        state = self.native.read()
        return state | {"packages": {row.get("project_key", "added-" + key): row for key, row in state["packages"].items()}}

    def bind_record(self, key):
        return self.read()["packages"].get(key)

    def pending(self):
        return self.native.read()["pending"]

    def _closed(self):
        self.game.require_closed()

    def save_adoption(self, records, expected):
        require(identity(self.read()["packages"]) == expected, "The collection changed. Refresh adoption.")
        for row in records:
            row["project_key"] = "adopted-" + row["id"][:16]
        self.native.save_adoption(records, identity(self.native.read()["packages"]))
        project(self.root)

    def save_source(self, key, source):
        self.native.save_source(self.key(key), source)
        project(self.root)

    def change(self, preview=None, package_id=None):
        key = [self.key(k) for k in package_id] if isinstance(package_id, list) else self.key(package_id) if package_id else None
        self.native.change(preview, key)
        project(self.root)

    def remove_many(self, keys, progress=None):
        self.change(package_id=keys)

    def review_remove(self, selected):
        return self.native.review_remove({self.key(key): row for key, row in selected.items()})

    def recover(self, expected=None):
        result = self.native.recover(expected=expected)
        project(self.root)
        return result
