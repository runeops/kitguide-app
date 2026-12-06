"""Portable publisher references, never files, credentials, settings or machine paths.

AW-10 identity model. Four concepts stay separate and none is inferred from another:

* provider project -- where a package is published (a GitHub repository or CurseForge project).
  It is a location, never ownership of every file released there. AW-13: a package whose record
  holds a verified `provider_identity` is keyed by its numeric provider project ID, and a recipe
  carries that public ID (schema 3); an older record is still keyed by its canonical public URL.
* family -- one independently released package inside that project (a public ZIP family).
* selected release -- the exact version, tag, file id or release URL the user chose.
* owned folders -- the physical folders this managed package owns, bundled sub-addons included.

A recipe carries only the first three, as public publisher references. Owned folders stay in the
library and the desktop snapshot.
"""
from __future__ import annotations
import json
import re
from addon_files import StewardError
from addon_workflow import link
from portable_steward.publishers import (IDENTITY, known_address, own_folder, pattern_stem, release_family,
                                         same_address, valid_identity)

FORMAT = "addonwell-collection"
MAX_BYTES = 256 * 1024
MAX_ADDONS = 250
FAMILY = re.compile(r"[a-z0-9][a-z0-9_. +{}-]{0,149}\.zip")


def verified_identity(package):
    """A package's persisted provider identity when it is valid and names the package's own address."""
    identity = (package or {}).get(IDENTITY)
    return identity if valid_identity(identity) and same_address(identity["url"], (package or {}).get("source")) else None


def project_identity(source, package=None):
    """The provider project a package is published at, or None for a local ZIP.

    AW-13: with a verified provider identity the key is its numeric project ID, so a renamed address
    stays one project; otherwise the canonical public URL, as before.
    """
    try:
        intent = link(source)
    except (StewardError, ValueError, TypeError):
        return None
    result = {"provider": intent["provider"], "url": intent["source"],
              "key": f"{intent['provider']}:{intent['source'].casefold()}", "project_id": None}
    identity = verified_identity(package)
    if identity and same_address(identity["url"], intent["source"]):
        result.update(project_id=identity["project_id"], key=f"{identity['provider']}:id:{identity['project_id']}")
    return result


def project_keys(packages):
    """AW-13: one project key per package. An older record at the exact current address of a package with
    a verified ID shares that project's key; it is never given an ID of its own. A recorded alias is never
    used: an earlier address may since have been reused by another project, so a record still there is
    counted as its own project until the publisher confirms otherwise."""
    by_address = {}
    for package in packages:
        identity = verified_identity(package)
        if identity:
            by_address.setdefault(identity["url"].casefold(), f"{identity['provider']}:id:{identity['project_id']}")
    keys = []
    for package in packages:
        project = project_identity(package.get("source"), package)
        keys.append(None if not project else project["key"] if project["project_id"]
                    else by_address.get(project["url"].casefold(), project["key"]))
    return keys


def known_family(package):
    """Use public GitHub asset metadata, never local folder names or paths.

    Without a publisher asset, the family recorded when its ZIP was manually imported
    (`publishers.file_family`, a public `{version}` pattern from the file name) stands in.
    """
    project = project_identity(package.get("source"))
    if not project or project["provider"] != "github":
        return None
    family = release_family(package.get("asset")) or package.get("family")
    return family if isinstance(family, str) and FAMILY.fullmatch(family) else None


def selected_release(package, url=None):
    """The exact release the user selected: version plus a same-project tag or file link when known.

    The installed asset's own publisher ZIP link wins over a tag or changelog page (a project
    library's `publisher_file_url`): a tag page names the release but not the file, so an exact
    import could otherwise accept a different ZIP of the same family stem published at that tag.
    """
    url = url or (project_identity(package.get("source")) or {}).get("url")
    asset = package.get("asset") or {}
    release = {"version": package.get("version"), "tag": None, "file_id": None, "url": None}
    exact_links = []
    for candidate in (package.get("release_url"), asset.get("url"), asset.get("changelog_url")):
        if not candidate or not url:
            continue
        try:
            exact = link(candidate)
        except (StewardError, ValueError, TypeError):
            continue
        if exact["source"].casefold() == url.casefold() and (exact.get("tag") or exact.get("file_id")):
            exact_links.append((candidate, exact))
    # A same-project ZIP download link first; otherwise the first tag or file page, as before.
    exact_links.sort(key=lambda item: not item[1].get("asset_url"))
    if exact_links:
        candidate, exact = exact_links[0]
        return release | {"tag": exact.get("tag"), "file_id": exact.get("file_id"), "url": candidate}
    return release


def owned_folders(package):
    return [folder for folder in (package.get("folders") or []) if isinstance(folder, str)]


def primary_folder(package):
    """The package's own folder by the install path's rule (`publishers.own_folder`), or None.

    Never a length guess: a package `Spoken` owning `Spoken` and `Lib` is the `Spoken` family with
    `Lib` bundled, not the other way round.
    """
    return own_folder({"name": package.get("name"), "asset": package.get("asset"), "family": package.get("family"),
                       "folders": owned_folders(package)})


def package_identity(package):
    """Project, family, selected release and owned folders as separate fields."""
    folders = owned_folders(package)
    primary = primary_folder(package)
    # Every other owned folder shipped in this package's ZIP is bundled, never a separate package.
    # When the own folder is unknown, no folder is labelled bundled rather than guessing one.
    return {"project": project_identity(package.get("source"), package), "family": known_family(package),
            "release": selected_release(package), "folders": folders, "primary_folder": primary,
            "bundled_folders": [folder for folder in folders if folder != primary] if primary else []}


def counts(packages):
    """Distinct provider projects, independently managed packages and physical owned folders.

    A Local ZIP has no provider project and is not counted as one. Folders are counted once
    even if (incorrectly) recorded by two packages, so a collision never inflates the total.
    """
    packages = list(packages)
    identities = [package_identity(package) for package in packages]
    return {"projects": len(set(project_keys(packages)) - {None}),
            "packages": len(identities),
            "folders": len({folder.casefold() for row in identities for folder in row["folders"]})}


def family_layout(packages):
    """Per-package identity plus the other packages managed separately at the same project.

    Sharing a project is shown as a location only: siblings are never bundled modules and never
    share ownership of each other's folders.
    """
    identities = {key: package_identity(package) for key, package in packages.items()}
    keys = dict(zip(packages, project_keys(list(packages.values()))))
    by_project = {}
    for key in identities:
        if keys[key]:
            by_project.setdefault(keys[key], []).append(key)
    for key, row in identities.items():
        row["separately_managed"] = [other for other in by_project.get(keys[key], []) if other != key]
    return identities, counts(packages.values())


def clean_text(value, limit=160):
    if not isinstance(value, str) or len(value) > limit or any(ord(c) < 32 for c in value):
        raise StewardError("Collection names and versions must be short plain text.")
    return value


def export(packages, keys=None, name="My addon collection"):
    selected = list(packages) if keys is None else keys
    if not isinstance(selected, list) or len(selected) != len(set(selected)) or not set(selected) <= packages.keys():
        raise StewardError("Choose addons from your current collection.")
    rows, omitted, seen, exported = [], [], set(), []
    for key in selected:
        package = packages[key]
        try:
            intent = link(package["source"])
        except (ValueError, StewardError):
            omitted.append(package["name"])
            continue
        url = intent["source"]
        asset = package.get("asset") or {}
        family = known_family(package)
        key = (url.casefold(), family)
        if key in seen:
            raise StewardError(f"Several selected packages share an indistinguishable publisher reference for {package['name']}. Export them separately after reviewing their releases.")
        seen.add(key)
        row = {"name": clean_text(package["name"]), "url": url,
               "channel": "beta" if asset.get("beta") else "stable",
               "shared_version": clean_text(package["version"])}
        if family:
            row["family"] = family
        # AW-13: the public numeric project ID, only when verified for this exact address. Never a path.
        identity = verified_identity(package)
        if identity and same_address(identity["url"], url):
            row["project_id"] = identity["project_id"]
        release = selected_release(package, url)["url"]
        if release:
            row["release_url"] = release
        rows.append(row)
        exported.append(package)
    version = 3 if any("project_id" in row for row in rows) else 2 if any("family" in row for row in rows) else 1
    recipe = {"format": FORMAT, "schema_version": version,
              "name": clean_text(name), "game": "wow-forever", "addons": rows}
    validate(recipe)
    # Counts describe the exported library packages; owned folders are never written to the recipe.
    return {"recipe": recipe, "omitted": omitted, "text": file_text(recipe), "counts": counts(exported)}


def file_text(recipe):
    """The exact text Export collection writes (UTF-8, no trailing newline).

    The desktop host writes this string verbatim, and the plan export hashes these same bytes for
    collection_digest, so Waypoint's sha256 of the file matches. Sorted keys and 2-space indent keep
    the layout earlier builds wrote with serde_json's pretty printer.
    """
    return json.dumps(recipe, indent=2, sort_keys=True, ensure_ascii=False)


def validate(value):
    if isinstance(value, str):
        if len(value.encode("utf-8")) > MAX_BYTES:
            raise StewardError("Choose a collection smaller than 256 KB.")
        try:
            value = json.loads(value)
        except ValueError:
            # Plain one-link-per-line lists remain an easy exchange format.
            values = [line.strip() for line in value.splitlines() if line.strip()]
            value = {"format": FORMAT, "schema_version": 1, "name": "Shared links", "game": "wow-forever",
                     "addons": [{"name": link(url)["source"].rsplit("/", 1)[-1], "url": url, "channel": "stable"} for url in values]}
    if (not isinstance(value, dict) or set(value) - {"format", "schema_version", "name", "game", "addons"}
            or value.get("format") != FORMAT or type(value.get("schema_version")) is not int
            or value["schema_version"] not in (1, 2, 3) or value.get("game") != "wow-forever"
            or not isinstance(value.get("addons"), list) or len(value["addons"]) > MAX_ADDONS):
        raise StewardError("This is not a supported Kitguide collection recipe.")
    clean_text(value.get("name"))
    seen = set()
    for row in value["addons"]:
        if not isinstance(row, dict) or set(row) - {"name", "url", "channel", "shared_version", "release_url", "family", "project_id"}:
            raise StewardError("Collection entries may contain publisher links and version preferences only.")
        clean_text(row.get("name"))
        intent = link(row.get("url"))
        source = intent["source"].casefold()
        family = row.get("family")
        if "family" in row and (value["schema_version"] not in (2, 3) or intent["provider"] != "github"
                                or not isinstance(family, str) or not FAMILY.fullmatch(family)):
            raise StewardError("A collection contains an invalid publisher ZIP family.")
        # AW-13: a public numeric provider project ID (schema 3), never a guess from a name.
        if "project_id" in row and (value["schema_version"] != 3 or type(row["project_id"]) is not int
                                    or not 0 < row["project_id"] < 2**53):
            raise StewardError("A collection contains an invalid publisher project ID.")
        key = (source, family)
        if key in seen or row.get("channel") not in ("stable", "beta"):
            raise StewardError("The collection repeats a publisher package or contains an unsupported release channel.")
        seen.add(key)
        if "shared_version" in row:
            clean_text(row["shared_version"])
        if row.get("release_url") and link(row["release_url"])["source"].casefold() != source:
            raise StewardError("A shared version points to another publisher.")
    return value


def preview(recipe, packages):
    recipe = validate(recipe)
    managed = []
    for package in packages.values():
        try:
            link(package["source"])
        except (StewardError, ValueError):
            continue
        managed.append(package)
    rows, matched = [], []
    source_counts = {}
    for row in recipe["addons"]:
        source = link(row["url"])["source"].casefold()
        source_counts[source] = source_counts.get(source, 0) + 1
    for index, row in enumerate(recipe["addons"]):
        url = link(row["url"])["source"]
        source = url.casefold()
        # AW-13: only an installed package's exact current recorded address can match a recipe row. A
        # recipe's project ID is a claim, not publisher evidence, and a recorded alias is an earlier
        # address that may since have been reused, so neither establishes a match on its own: a row
        # they point at needs review (never `already_installed`, and never `missing`, which would add
        # a second owner). A package whose verified ID differs is another project at that address.
        claimed_id = row.get("project_id") if type(row.get("project_id")) is int else None
        provider = link(row["url"])["provider"]
        present, different, aliased, claimed = [], [], [], []
        for package in managed:
            identity = verified_identity(package)
            if same_address(package["source"], url):
                if identity and claimed_id is not None and identity["project_id"] != claimed_id:
                    different.append(package)
                else:
                    present.append(package)
            elif known_address(package, url):
                aliased.append(package)
            elif identity and claimed_id is not None and (identity["provider"], identity["project_id"]) == (provider, claimed_id):
                claimed.append(package)
        family = row.get("family")
        known = [(package, known_family(package)) for package in present]
        # Exact family first; otherwise the install path's identity, so `Spoken-v3.12.0.zip` and a later
        # `Spoken-Forever-v3.13.0.zip` stay one family while `SpokenAudioEnglish` stays another.
        matches = [package for package, current_family in known if not family or family == current_family]
        if family and not matches and pattern_stem(family):
            matches = [package for package, current_family in known
                       if current_family and pattern_stem(current_family) == pattern_stem(family)]
        # A plain project URL names a location, not a family: once any installed package there has a
        # known family, the URL cannot say whether that family or a sibling released beside it is meant.
        # Only the legacy case (one installed package with no known family) still matches it.
        ambiguous = (len(matches) > 1 or (not family and source_counts[source] > 1)
                     or (not family and any(current_family for _, current_family in known))
                     or (family and not matches and any(current_family is None for _, current_family in known)))
        installed = matches[0] if len(matches) == 1 and not ambiguous else None
        status = "needs_review" if ambiguous else "already_installed" if installed else "missing"
        reason = {"reason": "This publisher has multiple or unconfirmed package families. Review the exact release before adding it.",
                  "review": "family"} if ambiguous else {}
        if not installed and (different or aliased or claimed):
            status = "needs_review"
            if different:
                # The address is installed for another publisher project; adding this entry needs a choice.
                reason = {"reason": f"{different[0]['name']} is installed from this address under a different publisher project ID. "
                                    "Review the exact project before adding it; nothing was matched by name or address.",
                          "review": "different_project"}
            elif aliased:
                reason = {"reason": f"{aliased[0]['name']} was installed from this earlier address and is now tracked at "
                                    f"{aliased[0]['source']}. The publisher has not confirmed that this address is still that "
                                    "addon (it may have been reused), so it was not treated as installed and was not added. "
                                    f"Check {aliased[0]['name']} for updates, or review the exact project before adding it.",
                          "review": "unverified_alias"}
            else:
                reason = {"reason": f"{claimed[0]['name']} is installed with this collection's publisher project ID "
                                    f"({claimed_id}) at {claimed[0]['source']}. The collection's project ID was not "
                                    "verified against the publisher for this address, so it was not treated as installed "
                                    "and was not added. Review the exact project before adding it.",
                          "review": "unverified_project_id"}
        rows.append(row | {"index": index, "status": status, "installed_version": installed["version"] if installed else None} | reason)
        if installed:
            matched.append(installed)
    # Each recipe row is one independently released package. Folders are only known for packages
    # already installed; a missing package has none until its exact ZIP is reviewed.
    return {"recipe": recipe, "rows": rows, "missing": sum(row["status"] == "missing" for row in rows),
            "already_installed": sum(row["status"] == "already_installed" for row in rows),
            "needs_review": sum(row["status"] == "needs_review" for row in rows),
            "counts": {"projects": len({f"{link(row['url'])['provider']}:id:{row['project_id']}" if "project_id" in row
                                        else project_identity(row["url"])["key"] for row in recipe["addons"]}),
                       "packages": len(rows), "installed_folders": counts(matched)["folders"]}}
