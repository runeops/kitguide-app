"""Native adoption plans: explicit sources, complete folder groups, no game writes."""
from uuid import uuid4

from addon_files import write_json
from addon_labels import display_name
from portable_steward.library import ordinary_tree, require


def plan(workflow, selections):
    from addon_workflow import identity, link
    from portable_steward.discovery import inspect_existing
    require(isinstance(selections, list) and 0 < len(selections) <= 250,
            "Select the existing addons you want Kitguide to manage.")
    discovery = inspect_existing(workflow.library)
    groups = {row["folder"]: group for group in discovery["groups"] for row in group["modules"]}
    chosen, folders = [], set()
    for choice in selections:
        require(isinstance(choice, dict) and choice.get("folder") in groups, "Refresh the existing addon list.")
        group = groups[choice["folder"]]
        names = [row["folder"] for row in group["modules"]]
        require(not folders.intersection(name.casefold() for name in names), "Select each addon package only once.")
        require(all(row["status"] != "protected" for row in group["modules"]), "Linked projects cannot be adopted.")
        workflow.library.protect(names)
        source = link(choice.get("source"))["source"]
        before = {name: ordinary_tree(workflow.library.game.addons / name) for name in names}
        require(all(before.values()), "An addon folder disappeared. Refresh the list.")
        primary = next(row for row in group["modules"] if row["folder"] == group["primary"])
        chosen.append({"id": uuid4().hex, "name": display_name(choice.get("name") or group["name"]), "source": source,
                       "selection_group": str(choice.get("group") or group["id"]),
                       "version": primary.get("version", ""),
                       "module_versions": {row["folder"]: row.get("version", "") for row in group["modules"]},
                       "version_evidence": "installed metadata; release not fingerprinted",
                       "folders": before, "archive_sha256": None, "asset": None,
                       "adopted": True, "group_evidence": group["evidence"]})
        folders.update(name.casefold() for name in names)
    # Only an explicitly selected group joins separate modules. A shared repository
    # alone is insufficient: it can publish several independent addon packages.
    merged = {}
    for row in chosen:
        group_key = (row.pop("selection_group"), row["source"])
        if group_key in merged:
            parent = merged[group_key]
            parent["folders"].update(row["folders"])
            parent["module_versions"].update(row["module_versions"])
            parent["group_evidence"] = "Explicit selected package group and publisher"
            if not parent["version"]:
                parent["version"] = row["version"]
        else:
            merged[group_key] = row
    chosen = list(merged.values())
    result = {"action": "adopt", "packages": chosen,
              "collection": identity(workflow.library.read()["packages"]),
              "game": str(workflow.library.game.root), "build": workflow.library.game.version}
    result["id"] = identity(result)
    write_json(workflow.home / f"{result['id']}.json", result)
    return result


def apply(workflow, plan):
    from addon_workflow import identity
    library = workflow.library
    require(identity(library.read()["packages"]) == plan["collection"], "Your collection changed. Review adoption again.")
    require(not library.read().get("pending"), "Recover the interrupted change before adopting addons.")
    known = {name.casefold() for row in library.read()["packages"].values() for name in row["folders"]}
    for row in plan["packages"]:
        library.protect(row["folders"])
        require(not known.intersection(name.casefold() for name in row["folders"]), "Another package now owns a selected folder.")
        require(all(ordinary_tree(library.game.addons / name) == expected for name, expected in row["folders"].items()),
                "Installed files changed after adoption review. Refresh before continuing.")
    library.save_adoption(plan["packages"], plan["collection"])
    return {"message": f"Managing {len(plan['packages'])} addons. Existing files and saved settings were kept.",
            "adopted": len(plan["packages"])}


def switch(workflow, key, source):
    from addon_workflow import link
    source = link(source)["source"]
    workflow.library.save_source(key, source)
    return {"message": "Update source saved. Check for updates to use it; installed files are unchanged.", "source": source}
