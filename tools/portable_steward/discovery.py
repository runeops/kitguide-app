"""Read-only migration inventory. Suggestions never confer file ownership."""
import json
from contextlib import closing
import os
from pathlib import Path
import re
import sqlite3

from addon_files import StewardError, is_link, safe_path, same_path, read_json, write_json
from addon_workflow import link
from portable_steward.library import toc_fields, required, words
from addon_labels import display_name, group_modules


def display_title(value):
    return display_name(value)


def link_existing(library, folder, url):
    """Store an explicit publisher association outside the game; no ownership takeover."""
    source = link(url)["source"]
    inventory = inspect_existing(library)
    row = next((row for row in inventory["rows"] if row["folder"] == folder), None)
    if row is None or row["status"] == "protected":
        raise StewardError("That folder is missing or protected. Refresh the list.")
    with library.sibling(".sources.json") as path:  # KG-01f: bound under the sibling lock, read and saved there.
        saved = read_json(path) if path.exists() else {}
        saved[folder] = {"source": source, "chosen_by": "user", "name": row["name"]}
        write_json(path, saved)
    return inspect_existing(library)


def publisher(value):
    try:
        return link(value)["source"]
    except (ValueError, TypeError, StewardError):
        return None


def instawow_records(game, profiles=None):
    """Only profiles naming this exact installation; no auth or global config reads."""
    profiles = Path(profiles) if profiles else Path(os.environ.get("APPDATA", "")) / "instawow/profiles"
    if not profiles.is_dir() or is_link(profiles):
        return {}
    records = {}
    for profile in profiles.iterdir():
        if not profile.is_dir() or is_link(profile):
            continue
        try:
            config, database = safe_path(profile / "config.json"), safe_path(profile / "db.sqlite")
            if not config.is_file() or not database.is_file() or config.stat().st_size > 65536:
                continue
            settings = json.loads(config.read_text(encoding="utf-8-sig"))
            # KG-01c: the profile's addon_dir and the game's AddOns in any spelling (8.3, case). A missing, relative,
            # traversing or linked addon_dir raises StewardError and the profile is skipped below.
            if not same_path(settings.get("addon_dir", ""), game.addons):
                continue
            with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
                rows = db.execute("SELECT f.name,p.source,p.id,p.url,p.version FROM pkg_folder f JOIN pkg p ON p.source=f.pkg_source AND p.id=f.pkg_id").fetchall()
            for folder, provider, project, url, version in rows:
                records[folder.casefold()] = {"manager": "instawow", "provider": provider, "project_id": project,
                                               "source": publisher(url), "version": version}
        except (OSError, ValueError, sqlite3.Error, StewardError):
            continue  # An unsupported or locked profile is not authority to guess.
    return records


def inspect_existing(library, profiles=None):
    packages, external = library.inventory()
    managed = instawow_records(library.game, profiles)
    path = safe_path(library.file.with_suffix(".sources.json"))
    linked = read_json(path) if path.exists() else {}
    present = library.folders()
    rows = []
    for folder, title, version in external:
        path = library.game.addons / folder
        if is_link(path) or folder.casefold() in library.protected_folders():
            rows.append({"folder": folder, "name": title, "version": version, "sources": [], "preferred": None,
                         "evidence": "Protected local project — leave it intact", "manager": None, "status": "protected"})
            continue
        fields, compatible = toc_fields(path, library.game.interface)
        urls = set()
        for field in ("x-website", "x-github", "x-github-repo", "website", "url"):
            # Read declared identities, not prose/name guesses or executable Lua.
            for raw in re.findall(r"https://[^\s<>\"']+", fields.get(field, "")):
                source = publisher(raw.rstrip(".,;)"))
                if source:
                    urls.add(source)
        owner = managed.get(folder.casefold())
        if owner and owner["source"]:
            urls.add(owner["source"])
        project = fields.get("x-curse-project-id", "")
        cf_id = int(project) if re.fullmatch(r"[1-9]\d{0,9}", project) else None
        sources = sorted(urls, key=lambda url: (not url.startswith("https://github.com/"), url.casefold()))
        chosen = publisher(linked.get(folder, {}).get("source"))
        if chosen and chosen not in sources:
            sources.append(chosen)
        package_identity = (f"manager:{owner['provider']}:{owner['project_id']}" if owner else
                            f"curseforge:{cf_id}" if cf_id else None)
        dependencies = lambda names: [{"folder": present[name].name if name in present else name,
                                      "present": name in present} for name in sorted(names)]
        rows.append({"folder": folder, "name": display_title(title), "version": version, "sources": sources,
                     "preferred": sources[0] if sources else None, "curseforge_id": cf_id,
                     "linked_source": chosen,
                     "package_identity": package_identity,
                     "group_evidence": "Same installed manager package" if owner else "Same publisher project" if package_identity else "Separate addon folder",
                     "required": dependencies(required(fields)), "optional": dependencies(words(fields.get("optionaldeps", ""))),
                     "load_on_demand": fields.get("loadondemand") == "1",
                     "evidence": "Existing manager record + addon metadata" if owner else "Addon metadata" if sources or cf_id else "No declared publisher identity",
                     "manager": owner["manager"] if owner else None, "compatible_toc": compatible,
                     "status": "source_suggested" if sources else "source_needed"})
    return {"rows": rows, "groups": group_modules(rows), "preference": "GitHub when verified as the same addon", "ownership_changed": False,
            "message": "These are source suggestions. Installed folders and other managers remain unchanged."}
