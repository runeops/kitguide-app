"""Kitguide application service. UI adapters supply a library, never installation policy.

All preparation is outside the game. The library's transactional writer rechecks
the game and ownership immediately before mutation. No model is used here.
"""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import tempfile
from urllib.parse import quote, unquote, urlsplit
from zipfile import BadZipFile
import re

from addon_files import StewardError, digest, manual_route_fixes, require_archive_size, safe_path, write_json, read_json
from portable_steward.library import ordinary_tree, require
from portable_steward import publishers
from portable_steward.storage import require_space
import size_policy

NAME = "Kitguide"


def recovery_status(library):
    """Inspect the journal without creating a workflow or touching addon files."""
    from portable_steward.library import installation_guard
    with installation_guard(library.game):
        return library.recovery_status()


def undo_history(library):
    from portable_steward.library import installation_guard
    with installation_guard(library.game):
        return library.undo_history()


def undo_preview(library, receipt):
    from portable_steward.library import installation_guard
    with installation_guard(library.game):
        return library.undo_preview(receipt)


class PublisherDownloadRequired(StewardError):
    """The exact release could not be downloaded through the background route."""

    manual_download = True

    @classmethod
    def unless_typed(cls, error):
        """AW-11: the manual route for a failure it can fix; any other typed cause (low_space,
        storage_unavailable, invalid_archive) is returned as it is, so it keeps its kind and next action.
        KG-UX-manual-zip: an error that already is a manual-download step (such as publisher_browser's
        DownloadNameRefused) is returned unchanged, so what it carries (`checksum_tail`) is kept."""
        if getattr(error, "manual_download", False) is True:
            return error
        return cls(str(error)) if manual_route_fixes(error) else error


# AW-CF-S0: how a ZIP the user downloaded by hand may stand in for one exact reviewed release.
PUBLISHER_SHA256 = "publisher_sha256"   # The publisher states the file's SHA-256; the bytes must equal it.
USER_SELECTED_ZIP = "user_selected_zip"  # No publisher checksum exists; the user chose the file, by its exact name.
MANUAL_VERIFICATIONS = (PUBLISHER_SHA256, USER_SELECTED_ZIP)
CURSEFORGE_FILE = re.compile(r"https://www\.curseforge\.com/wow/addons/[a-z0-9-]+/files/(\d+)")


def manual_verification(asset):
    """The one rule for resuming an exact release from a hand-downloaded ZIP, or None (no resume).

    `publisher_sha256`: the release names a publisher SHA-256 (GitHub), and the chosen ZIP must match it
    byte for byte; its file name may differ. `user_selected_zip`: a CurseForge file, which never has a
    publisher checksum, identified by its numeric file ID, exact file page and released file name. The
    chosen ZIP must carry exactly that file name (`manual_file_name_accepted`) and then gets every check
    an automatic download gets.
    It is never described or recorded as publisher-verified, and no checksum is invented for it. A
    CurseForge row that claims a checksum is not one this route can produce, so it fails closed.
    """
    asset = asset if isinstance(asset, dict) else {}
    checksum, name = asset.get("sha256"), asset.get("name")
    if asset.get("provider") == "curseforge":
        page = CURSEFORGE_FILE.fullmatch(asset.get("url") or "")
        if (checksum is None and type(asset.get("id")) is int and asset["id"] > 0 and page
                and int(page[1]) == asset["id"] and isinstance(name, str)
                and re.fullmatch(r"[^/\\\x00-\x1f]{1,200}\.zip", name, re.I)):
            return USER_SELECTED_ZIP
        return None
    if isinstance(checksum, str) and re.fullmatch(r"[a-f0-9]{64}", checksum):
        return PUBLISHER_SHA256
    return None


def manual_file_name_accepted(verification, asset, file_name):
    """The one name rule for a hand-downloaded ZIP standing in for `asset` under `verification`.

    `publisher_sha256`: any name; the publisher digest decides. `user_selected_zip`: the chosen file's
    name must equal the released file name exactly, as the same string: no case folding, Unicode
    normalization or trimming, so a renamed, recapitalised or browser-numbered (`... (1).zip`) copy is
    refused. Anything else accepts no file.
    """
    if verification == PUBLISHER_SHA256:
        return True
    if verification == USER_SELECTED_ZIP:
        name = (asset or {}).get("name")
        return isinstance(name, str) and isinstance(file_name, str) and file_name == name
    return False


def link(value):
    """Preserve an exact release/file intent separately from its tracking source."""
    require(isinstance(value, str) and len(value) <= 2048, "Paste a GitHub or CurseForge addon link.")
    value = value.strip()
    parsed = urlsplit(value)
    require(parsed.scheme == "https" and not parsed.query and not parsed.fragment
            and not parsed.username and not parsed.password and parsed.port is None
            and not re.search(r"[\\\s\x00-\x1f]", value), "Use a public HTTPS publisher link without extra parameters.")
    parts = parsed.path.strip("/").split("/")
    require(all(unquote(part) not in (".", "..", "") and "\\" not in unquote(part) for part in parts), "Invalid publisher path.")
    if parsed.netloc == "github.com" and len(parts) >= 2:
        require(re.fullmatch(r"[A-Za-z0-9-]+", parts[0]) and re.fullmatch(r"[A-Za-z0-9_.-]+", parts[1]), "Invalid repository.")
        result = {"provider": "github", "source": f"https://github.com/{parts[0]}/{parts[1]}", "tag": None, "file_id": None}
        tail = parts[2:]
        if tail in ([], ["releases"], ["releases", "latest"]):
            return result
        require(len(tail) >= 3 and tail[:2] in (["releases", "tag"], ["releases", "download"]), "Use a repository, release or release ZIP link.")
        require(tail[1] == "tag" or len(tail) >= 4, "Invalid release link.")
        result["tag"] = unquote("/".join(tail[2:] if tail[1] == "tag" else tail[2:-1]))
        if tail[1] == "download":
            require(tail[-1].lower().endswith(".zip"), "Choose a publisher ZIP asset.")
            result["asset_url"] = value
        return result
    if parsed.netloc in ("curseforge.com", "www.curseforge.com"):
        require(len(parts) >= 3 and parts[:2] == ["wow", "addons"] and re.fullmatch(r"[a-z0-9-]+", parts[2]), "Use a CurseForge WoW addon link.")
        tail = parts[3:]
        require(tail in ([], ["files"], ["files", "all"]) or (len(tail) == 2 and tail[0] == "files" and tail[1].isdigit()), "Use a project or exact file link.")
        return {"provider": "curseforge", "source": "https://www.curseforge.com/" + "/".join(parts[:3]),
                "tag": None, "file_id": int(tail[1]) if len(tail) == 2 and tail[1].isdigit() else None}
    raise StewardError("Supported publishers are GitHub and CurseForge.")


def identity(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


def own_folder_message(package):
    own = publishers.own_folder(package)
    return (f"This ZIP does not contain {own}, the selected addon's own folder. A ZIP that only ships one of its "
            "bundled folders (a shared library, for example) is a separate package, not its update."
            if own else "This release does not contain the selected addon's own folder.")


def same_release_family(package, source, asset):
    """AW-10: whether a GitHub ZIP of a known family is the installed package's own release family.

    Uses the install path's family-stem identity (`Spoken-v3.zip` and `Spoken-Forever-v3.15.zip`
    are one family). A different family at the same project (`SpokenAudioEnglish-1.2.zip`) is a
    separate package, even when its ZIP happens to contain the package's own folder. Without a
    recorded asset, the ZIP's family must name the package's own folder (`Spoken-*.zip` names
    `Spoken`); an unknown own folder identifies no family. An unknown ZIP family, or another
    source, falls back to the folder rules.
    """
    installed = package.get("asset")
    # AW-13: "the same project" is the identity rule's decision (a repaired address with the same
    # project ID stays this project), never a URL comparison.
    if not (publishers.GITHUB_REPO.fullmatch(source or "") and publishers.release_family(asset)
            and publishers.change_decision(package, source, asset)["state"] in ("same", "repaired")):
        return True
    if publishers.release_family(installed):
        return publishers.same_family(asset, installed)
    own = publishers.own_folder(package)
    return bool(own) and publishers.compact_name(own) == publishers.family_stem(asset)


def family_names(package):
    """The family stems that identify an installed package: its recorded asset's, its own folder's, and
    the public family pattern recorded for a manually imported ZIP. Empty when none is known."""
    installed, own = package.get("asset"), publishers.own_folder(package)
    recorded = publishers.recorded_family(package) if not publishers.release_family(installed) else None
    return {publishers.family_stem(installed) if publishers.release_family(installed) else "",
            publishers.compact_name(own) if own else "",
            publishers.pattern_stem(recorded) if recorded else ""} - {""}


def imported_family(package, file_name, folders):
    """AW-10: whether a manually imported ZIP (no publisher asset) is the package's own release family.

    Its file name is the family evidence, by the install path's stem identity: `Spoken-v4.zip` and
    `Spoken-Forever-v4.zip` are core's family (True). A name that designates another folder in the ZIP
    or owned by the package (`SpokenAudioEnglish-1.3.zip`, `SpokenContributions.zip`), or that extends
    the family's name into another one (`SpokenAudioEnglish` beside `Spoken`), is a different package
    released at the project (False), even when the ZIP also ships the package's own folder. A family
    recorded from an earlier manual import (`spoken-v{version}.zip`) identifies the package too. A name that
    identifies nothing (`download.zip`), or a package whose own family is unknown, gives None: such a ZIP
    is never assigned to a package by the shared URL, and a chosen package takes it only while it keeps
    the package's folders (`unidentified_layout`). Never a repository URL.
    """
    stem = publishers.file_stem(file_name)
    names = family_names(package)
    if not stem or not names:
        return None
    if stem in names:
        return True
    named = {publishers.compact_name(folder) for folder in [*folders, *(package.get("folders") or [])]}
    return False if stem in named or any(stem.startswith(name) for name in names) else None


def unidentified_layout(package, folders):
    """AW-10: whether a chosen package may take a manual ZIP whose name identifies no family.

    Such a name is no evidence that the ZIP is the package's own release, so it must keep every folder
    the package owns (a bundled folder is never dropped) and add no folder that extends the package's
    own folder name into another (`SpokenAudioEnglish` beside `Spoken`), which may be a sibling family
    released at the project. This only refuses; folders never assign a family. An unrelated extra
    folder (`RetailOnly` beside `Example`) is still the chosen package's.
    """
    names = {folder.casefold() for folder in folders}
    owned = {folder.casefold() for folder in (package.get("folders") or [])}
    own = publishers.own_folder(package)
    stem = publishers.compact_name(own) if own else ""
    return owned <= names and not any(stem and publishers.compact_name(folder).startswith(stem)
                                      for folder in folders if folder.casefold() not in owned)


def unidentified_message(package, file_name):
    return (f"{file_name or 'This ZIP'} does not name {(package or {}).get('name') or 'the selected addon'}'s release "
            "family, so it cannot drop one of its folders or add a folder named like another package. Choose "
            "the ZIP under the file name its publisher released it with.")


def recipe_identity(row, url):
    """AW-13: the project a collection entry names: its public numeric project ID at its own address, or None."""
    found = publishers.project_address(url)
    project_id = (row or {}).get("project_id")
    if not found or type(project_id) is not int or project_id <= 0:
        return None
    return {"provider": found[0], "project_id": project_id, "url": found[1], "aliases": []}


def identity_decision(old, intent, asset, recipe_row=None):
    """AW-13: the one identity rule for a preparation. Raises when the address needs an explicit choice."""
    if intent["provider"] == "local" and (old or {}).get(publishers.IDENTITY) is None:
        return publishers.resolve_identity(None, intent["source"], None)
    observed = publishers.evidence(asset) if asset else None
    if old is not None:
        decision = publishers.package_decision(old, intent["source"], observed)
    else:
        decision = publishers.resolve_identity(recipe_identity(recipe_row, intent["source"]), intent["source"], observed)
    require(decision["state"] != "needs_choice", decision["reason"], issue_kind="ambiguous_identity")
    return decision


def family_message(package, asset):
    return (f"{(asset or {}).get('name') or 'This ZIP'} is a different package released at this project, not an update of "
            f"{(package or {}).get('name') or 'the selected addon'}. Add it as its own addon instead.")


class Workflow:
    def __init__(self, library, progress=None, curseforge=None):
        self.library = library
        self.progress = progress or (lambda *a, **kw: None)
        self.curseforge = curseforge
        self.home = safe_path(library.home / "workflow")
        self.home.mkdir(parents=True, exist_ok=True)
        self.cache = safe_path(getattr(library, "cache_home", self.home / "downloads"))
        self.cache.mkdir(parents=True, exist_ok=True)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        """End this job's publisher browser session (AW-CF-S0). Library actions stay usable; nothing else closes."""
        close = getattr(self.curseforge, "close", None)
        if callable(close):
            close()

    def bound_record(self, key, packages):
        if key is None:
            return None
        return self.library.bind_record(key) if hasattr(self.library, "bind_record") else packages.get(key)

    def adoption_plan(self, selections):
        from addon_adoption import plan
        return plan(self, selections)

    def switch_source(self, key, source):
        from addon_adoption import switch
        from portable_steward.library import installation_guard
        with installation_guard(self.library.game):
            return switch(self, key, source)

    def resolve(self, url, beta=False, *, complete=False):
        """A publisher's release rows. `complete` (APP-I2): a GitHub project link reads every release page
        (bounded; a full last page is refused), because the caller chooses a version by itself. A pasted
        link's choice list and an exact tag lookup stay one request."""
        intent = link(url)
        self.progress("checking_publishers", message="Reading the publisher’s release list")
        if intent["provider"] == "github":
            if complete and not intent["tag"]:
                rows = publishers.releases(intent["source"], beta, every_page=True)
            else:
                rows = publishers.releases(intent["source"], beta or bool(intent["tag"]), tag=intent["tag"])
            if intent.get("asset_url"):
                rows = [row for row in rows if row["url"] == intent["asset_url"]]
            require(rows, "No matching public ZIP was found at this release. Choose another release or import its ZIP.")
        elif self.curseforge:
            try:
                rows = self.curseforge.resolve(intent, beta)
            except (StewardError, OSError) as error:
                return {"intent": intent, "releases": [], "manual": True, "url": url,
                        "message": str(error) + " Open the publisher and import the exact Forever ZIP."}
        else:
            # A normal publisher download remains available without Firefox/Node.
            return {"intent": intent, "releases": [], "manual": True,
                    "message": "Download the Forever ZIP from this publisher, then choose Import ZIP.",
                    "url": intent["source"] + (f"/files/{intent['file_id']}" if intent["file_id"] else "/files")}
        return {"intent": intent, "releases": rows, "manual": False}

    def cached_publisher_archive(self, intent, asset):
        """Only reuse a ZIP identified by trusted, exact publisher metadata."""
        if (intent["provider"] != "github" or not publishers.publisher_asset(intent["source"], asset)
                or manual_verification(asset) != PUBLISHER_SHA256):
            return None
        try:
            release = link(asset["url"])
        except (StewardError, ValueError):
            return None
        if (not release.get("asset_url") or release["tag"] != asset["version"]
                or unquote(urlsplit(asset["url"]).path.rsplit("/", 1)[-1]) != asset["name"]
                or intent.get("tag") not in (None, release["tag"])
                or intent.get("asset_url") not in (None, asset["url"])):
            return None
        cached = safe_path(self.cache / (asset["sha256"] + ".zip"))
        if cached.is_file() and cached.stat().st_size == asset["size"] and digest(cached) == asset["sha256"]:
            return cached
        return None

    def prepare(self, source, *, asset=None, path=None, name="", package_id=None, recipe_row=None):
        intent = link(source) if source != "Local ZIP" else {"source": source, "provider": "local"}
        packages = self.library.read()["packages"]
        chosen = package_id is not None
        # AW-10: a manual GitHub ZIP has no release record; its file name is the family evidence.
        imported = Path(path).name if path and not asset and intent["provider"] == "github" else None
        # AW-13: a pasted address may be a package's recorded address or one of its verified aliases; the
        # identity rule below still decides with the publisher's project ID whether it is that package.
        existing = [key for key, row in packages.items() if source != "Local ZIP" and publishers.known_address(row, intent["source"])]
        deferred = []
        if recipe_row is not None:
            require(package_id is None, "Collection import only adds missing addons.")
        elif package_id is None and existing:
            # AW-10: a repository is a location, not one package. A ZIP of an installed package's family
            # (by name stem, so `Example.zip` -> `Example-Forever-2.zip` stays one family) updates that
            # package; a family no installed package releases is a new independently managed package.
            # A package without a recorded asset is known by its own folder. Unknown identities keep
            # the single-owner rule below, where the family check still refuses an in-place update.
            if intent["provider"] == "github" and publishers.release_family(asset):
                known = all(publishers.release_family(packages[key].get("asset")) or publishers.own_folder(packages[key])
                            for key in existing)
                same = [key for key in existing if same_release_family(packages[key], intent["source"], asset)]
                existing = same if same else [] if known else existing
            elif imported:
                # A manual GitHub ZIP's file name is its family evidence, the same way; it is read
                # with the ZIP's folders below, so the choice waits until they are known, even when
                # only one package is installed at the project.
                deferred, existing = existing, []
            require(len(existing) <= 1, "Several installed packages share this publisher. Choose one from Collection.",
                    issue_kind="ambiguous_identity")
            package_id = existing[0] if existing else None
        old = self.bound_record(package_id, packages)
        require(package_id is None or old is not None, "This addon changed. Refresh Collection before choosing a release.")
        # AW-13: before any download, the publisher's project ID decides whether this address is still the
        # selected package's project (possibly at a repaired address) or its explicitly saved publisher.
        decision = identity_decision(old, intent, asset, recipe_row)
        if recipe_row is not None:
            self.require_collection_addition(recipe_row, decision["address"], decision["identity"])
        if old:
            # AW-10: a selected package is only updated by its own release family, before any download.
            require(same_release_family(old, intent["source"], asset), family_message(old, asset),
                    issue_kind="ambiguous_identity")
        if not publishers.same_address(decision["address"], intent["source"]):
            # The same project ID at a new address: track and download from the address the publisher reports.
            intent = intent | {"source": decision["address"]}
        with tempfile.TemporaryDirectory(prefix="prepare-", dir=self.cache) as temporary:
            archive = Path(temporary) / "addon.zip"
            reused = None if path else self.cached_publisher_archive(intent, asset)
            if reused is None:
                self.progress("downloading", package_id, "Reading the selected ZIP" if path else "Downloading the selected publisher ZIP")
            manual = None
            if path:
                if asset:
                    verification = manual_verification(asset)
                    require(verification,
                            'This release has no publisher SHA-256, so a downloaded ZIP cannot resume it.'
                            ' Choose "Import downloaded ZIP" on this addon to review it separately,'
                            ' or retry the exact publisher download.')
                    if intent["provider"] == "curseforge":
                        require(type(asset.get("id")) is int and asset.get("url") == intent["source"] + f"/files/{asset['id']}"
                                and intent.get("file_id") in (None, asset["id"]), "Selected file differs from publisher link.")
                    else:
                        require(publishers.publisher_asset(intent["source"], asset), "Choose a published ZIP from this repository.")
                selected_zip = safe_path(path)
                require(selected_zip.suffix.casefold() == ".zip" and selected_zip.is_file(),
                        "Choose a downloaded addon ZIP.")
                if asset:
                    # Without a publisher checksum the exact released file name is the only identity the chosen
                    # file can show; a hashed release accepts any name, because its digest decides below.
                    require(manual_file_name_accepted(verification, asset, selected_zip.name),
                            f"Choose the ZIP named {asset['name']}, as the publisher released it. Without a publisher "
                            "checksum, Kitguide only accepts that exact file name for this release.",
                            issue_kind="invalid_archive")
                size = selected_zip.stat().st_size
                require_archive_size(size)
                require_space((archive, size, "copying the selected ZIP"))
                publishers.import_zip(selected_zip, archive)
                if asset and verification == PUBLISHER_SHA256:
                    require(digest(archive) == asset["sha256"],
                            "This ZIP does not match the selected publisher release. Choose the exact downloaded ZIP.", issue_kind="invalid_archive")
                if asset:
                    # Provenance of the bytes this plan installs: how they were accepted, never a publisher claim
                    # for a user-selected file. `local_sha256` is computed here, from the copy that is reviewed.
                    manual = {"verification": verification, "file_name": selected_zip.name, "local_sha256": digest(archive)}
            elif reused is not None:
                archive = reused
            elif intent["provider"] == "curseforge":
                if self.curseforge is None:
                    raise PublisherDownloadRequired("Publisher browser support is unavailable. Open the release page for the selected file.")
                # AW-11 redesign: CurseForge states no file size before the browser starts, so each browser
                # route reserves a whole ZIP of the policy cap in the shared ledger before the browser may
                # write (publisher_browser.BrowserReservation, on the folder the browser writes to). This
                # check only avoids launching a browser when this destination could not hold one now; it
                # holds nothing, so nothing is counted twice. Refused admission there is `low_space` too.
                require_space((archive, size_policy.MAX_ARCHIVE_BYTES, "publisher ZIP download"))
                self.curseforge.download(intent, asset, archive, self.progress)
            else:
                require(publishers.publisher_asset(intent["source"], asset), "Choose a published ZIP from this repository.")
                require_space((archive, asset["size"], "publisher ZIP download"))
                try:
                    publishers.download(asset, archive, self.progress)
                except (StewardError, OSError) as error:
                    # A fetch, HTTP or stall failure offers the manual route; a typed cause such as a
                    # mid-download low_space keeps its kind (AW-11).
                    replacement = PublisherDownloadRequired.unless_typed(error)
                    if replacement is error:
                        raise
                    raise replacement from error
            self.progress("auditing", package_id, "Checking saved ZIP, compatibility and dependencies" if reused
                          else "Checking folders, compatibility and dependencies")
            preview = self.library.inspect(archive, name=name, source=intent["source"],
                                           version=asset["version"] if asset else "", asset=asset)
            folders = preview["audit"]["addon_folders"]
            if deferred:
                # AW-10: a manual ZIP of one installed package's family (by file name stem, so
                # `Spoken-Forever-v4.zip` stays core's) updates it. A family whose name carries a version
                # and names a shipped folder, released by no installed package, is a new package, still
                # under the single-owner rule. A name that identifies nothing never picks one of several,
                # nor the only package at the project: it is reviewed as its own addition, where the
                # single-owner rule keeps the folders that package already owns.
                same = [key for key in deferred if imported_family(packages[key], imported, folders) is True]
                known = all(family_names(packages[key]) for key in deferred)
                named = publishers.file_family(imported, folders) is not None
                deferred = same if same else [] if (known and named) or len(deferred) == 1 else deferred
                require(len(deferred) <= 1, "Several installed packages share this publisher. Choose one from Collection.",
                        issue_kind="ambiguous_identity")
                package_id = deferred[0] if deferred else None
                old = self.bound_record(package_id, packages)
                require(package_id is None or old is not None, "This addon changed. Refresh Collection before choosing a release.")
                if old:
                    identity_decision(old, intent, asset)
            family = imported_family(old, imported, folders) if old and imported else None
            if family is False and not chosen:
                # AW-10: picked only by the shared repository URL, a different family's ZIP is reviewed as
                # its own addition, where the single-owner rule keeps folders the package already owns.
                package_id = old = None
            require(family is not False or old is None, family_message(old, {"name": imported}),
                    issue_kind="ambiguous_identity")
            # AW-10: a chosen package takes a ZIP whose name identifies no family only while it keeps the
            # package's folders; dropping a bundled one or adding one named like a sibling needs the family's name.
            require(family is not None or old is None or not imported or unidentified_layout(old, folders),
                    unidentified_message(old, imported), issue_kind="ambiguous_identity")
            if old:
                require(set(old["folders"]) & set(preview["audit"]["addon_folders"]),
                        "This release does not contain any folder from the selected addon.", issue_kind="ambiguous_identity")
                # AW-10: overlapping a shipped shared library is not enough; the family's own folder must remain.
                require(publishers.keeps_own_folder(old, folders), own_folder_message(old), issue_kind="ambiguous_identity")
            # AW-10: the family this change records, by the writers' rule (`kept_family`): a manual GitHub
            # ZIP's file-name family, else, for a same-project refresh whose name identifies none
            # (`download.zip`), the one already known for the package. The review states it; apply derives
            # it again and never trusts this copy.
            manual_family = publishers.file_family(imported, folders) if imported else None
            kept = publishers.kept_family({"source": intent["source"], "asset": asset,
                                           **({"family": manual_family} if manual_family else {})}, old)
            # Name a package after the folder its own release family designates, not a shipped library:
            # the publisher asset's family, or that recorded family (`Spoken-v3.12.0.zip`, or a later
            # `download.zip` refresh of it, shipping `LibSpokenShared` and `Spoken` is `Spoken`). Only a ZIP
            # of no known family falls back.
            preview["name"] = (name or (publishers.release_family(asset) and publishers.matched_folder(asset, folders))
                               or publishers.family_folder(kept, folders) or folders[0])
            if kept:
                preview["family"] = kept
            # AW-13: the review states the identity this change records; apply and the writer derive it again.
            recorded = publishers.kept_identity({"source": intent["source"], "asset": asset}, old)
            if recorded:
                preview["provider_identity"] = recorded
            # Preflight outside the game; compatible archive alone is not a runtime claim.
            self.library.review(preview, old)
            cached = safe_path(self.cache / (preview["audit"]["sha256"] + ".zip"))
            if archive != cached and (not cached.is_file() or digest(cached) != preview["audit"]["sha256"]):
                archive.replace(cached)
            preview["archive"] = str(cached)
            plan = {"action": "update" if old else "add", "package_id": package_id,
                    "before": old, "preview": preview, "game": str(self.library.game.root),
                    "build": self.library.game.version}
            if recipe_row is not None:
                plan["recipe_row"] = recipe_row
            if imported:
                plan["imported"] = imported
            if manual:
                plan["manual_zip"] = manual
            plan["id"] = identity(plan)
            write_json(self.home / f"{plan['id']}.json", plan)
            return plan

    def remove_plan(self, keys):
        require(isinstance(keys, list) and keys and len(set(keys)) == len(keys), "Select addons to remove.")
        packages = self.library.read()["packages"]
        require(all(key in packages for key in keys), "Refresh Collection; an addon changed.")
        selected = {key: self.bound_record(key, packages) for key in keys}
        self.library.review_remove(selected)
        folders = [name for row in selected.values() for name in row["folders"]]
        size = sum(item.stat().st_size for name in folders for item in (self.library.game.addons / name).rglob("*") if item.is_file())
        plan = {"action": "remove", "before": selected, "bytes": size, "folders": folders,
                "game": str(self.library.game.root), "build": self.library.game.version}
        plan["id"] = identity(plan)
        write_json(self.home / f"{plan['id']}.json", plan)
        for key, row in selected.items():
            self.progress("reviewed", key, "Ready for removal review", name=row["name"])
        return plan

    def load(self, plan_id):
        require(isinstance(plan_id, str) and re.fullmatch(r"[0-9a-f]{64}", plan_id), "Invalid action plan.")
        plan = read_json(safe_path(self.home / f"{plan_id}.json"))
        # KG-01d: the plan's game is this installation in any spelling (8.3, case: Library.same_game, never
        # through a link) and its build matches. identity(plan) still hashes the stored spelling, so a plan
        # saved before Game.find returned the canonical root loads as it is, without being rewritten.
        require(plan.pop("id") == identity(plan) == plan_id and self.library.recorded_target(plan),
                "This plan changed. Review the action again.")
        return plan

    def apply(self, plan_id):
        from portable_steward.library import installation_guard
        with installation_guard(self.library.game):
            return self._apply(plan_id)

    def _apply(self, plan_id):
        plan = self.load(plan_id)
        if plan["action"] == "adopt":
            from addon_adoption import apply
            return apply(self, plan)
        packages = self.library.read()["packages"]
        if plan["action"] == "remove":
            require(all(self.bound_record(key, packages) == value for key, value in plan["before"].items()), "An addon changed after review. Review removal again.")
            self.library.review_remove(plan["before"])
            keys = list(plan["before"])
            self.progress("removing", message=f"Removing {len(keys)} selected addons; keeping saved settings")
            self.library.remove_many(keys, progress=self.progress)
            return {"message": f"Removed {len(keys)} {'addon' if len(keys) == 1 else 'addons'}. Saved settings were kept.", "removed": len(keys)}
        key = plan["package_id"]
        if "recipe_row" in plan:
            from collection_recipe import FORMAT
            row = plan["recipe_row"]
            recipe = {"format": FORMAT, "schema_version": 3 if "project_id" in row else 2 if "family" in row else 1,
                      "name": "Prepared addition", "game": "wow-forever", "addons": [row]}
            require(self.import_collection(recipe)["rows"][0]["status"] == "missing",
                    "This addon is installed or its identity changed. Preview additions again.", issue_kind="stale_selection")
            # AW-13: and still missing at the address and project ID the publisher reported for it.
            self.require_collection_addition(row, plan["preview"]["source"], publishers.kept_identity(plan["preview"], None))
        require(self.bound_record(key, packages) == plan["before"], "The installed addon changed. Review its new state first.", issue_kind="stale_selection")
        require(not plan["before"] or publishers.keeps_own_folder(plan["before"], plan["preview"]["audit"]["addon_folders"]),
                own_folder_message(plan["before"] or {}), issue_kind="ambiguous_identity")
        require(not plan["before"] or same_release_family(plan["before"], plan["preview"]["source"], plan["preview"].get("asset")),
                family_message(plan["before"], plan["preview"].get("asset")), issue_kind="ambiguous_identity")
        require(not plan["before"] or not plan.get("imported") or imported_family(
                    plan["before"], plan["imported"], plan["preview"]["audit"]["addon_folders"]) is not False,
                family_message(plan["before"], {"name": plan.get("imported")}), issue_kind="ambiguous_identity")
        require(not plan["before"] or not plan.get("imported") or imported_family(
                    plan["before"], plan["imported"], plan["preview"]["audit"]["addon_folders"]) is not None
                or unidentified_layout(plan["before"], plan["preview"]["audit"]["addon_folders"]),
                unidentified_message(plan["before"], plan.get("imported")), issue_kind="ambiguous_identity")
        # AW-10: a manual GitHub ZIP has no publisher asset; its file name's public family pattern is the
        # package's recorded identity, derived here from the reviewed name and folders, never trusted from
        # the plan. Only the pattern is kept: no local path, download or changelog link is invented.
        plan["preview"].pop("family", None)
        # AW-13: the identity is never trusted from the plan either; the library writer derives it again
        # from the reviewed source, the publisher asset and the bound record, and refuses what needs a choice.
        plan["preview"].pop("provider_identity", None)
        if plan["before"]:
            publishers.kept_identity(plan["preview"], plan["before"])
        named = (publishers.file_family(plan["imported"], plan["preview"]["audit"]["addon_folders"])
                 if plan.get("imported") and not plan["preview"].get("asset") else None)
        # A same-package refresh from a ZIP whose name identifies no family (`download.zip`, allowed
        # above only while it keeps the package's folders) keeps the family already known for it. The
        # library writers apply this same rule themselves, so no caller can drop a known family.
        family = publishers.kept_family(plan["preview"] | ({"family": named} if named else {}), plan["before"])
        if family:
            plan["preview"]["family"] = family
        self.progress("installing", key, "Installing the reviewed files; keeping saved settings")
        receipt = self.library.change(plan["preview"], key)
        self.progress("installed", key, "Installed successfully")
        return {"message": f"{plan['preview']['name']} installed. Saved settings were kept.",
                "installed": 1, "receipt": receipt}

    def recover(self, expected=None):
        from portable_steward.library import installation_guard
        self.progress("recovering", message="Restoring the interrupted change")
        with installation_guard(self.library.game):
            result = self.library.recover() if expected is None else self.library.recover(expected=expected)
        return result if isinstance(result, dict) and "message" in result else {"message": "Recovered the previous addon files and ownership. Saved settings were kept."}

    def undo(self, receipt, expected):
        from portable_steward.library import installation_guard
        self.progress("recovering", message="Checking the reviewed change and restoring previous addon files")
        with installation_guard(self.library.game):
            return self.library.undo_apply(receipt, expected)

    def update(self, run):
        """Existing exact-version adapters retain their proven transactional executors."""
        pending = self.library.pending() if hasattr(self.library, "pending") else self.library.read().get("pending")
        require(not pending, "Recover the interrupted change before updating.", issue_kind="recovery_required")
        return run(self.progress)

    def export_collection(self, keys=None, name="My addon collection"):
        from collection_recipe import export
        packages = self.library.recipe_inventory() if hasattr(self.library, "recipe_inventory") else self.library.read()["packages"]
        return export(packages, keys, name)

    def import_collection(self, recipe):
        from collection_recipe import preview
        packages = self.library.recipe_inventory() if hasattr(self.library, "recipe_inventory") else self.library.read()["packages"]
        return preview(recipe, packages)

    def require_collection_addition(self, row, address, identity):
        """AW-13: a collection entry is added only while it is still missing at the address and project ID
        the publisher itself reported for it (live evidence, possibly a repaired address).

        The preview matched the recipe's own address only; when the publisher reports the entry at an
        installed package's address, or as an installed package's project ID, it is never added as a
        second owner. That package is reviewed (or checked for updates) instead.
        """
        from collection_recipe import FORMAT
        checked = {key: row[key] for key in ("name", "channel", "family") if key in row} | {"url": address}
        if identity:
            checked["project_id"] = identity["project_id"]
        recipe = {"format": FORMAT, "schema_version": 3 if identity else 2 if "family" in checked else 1,
                  "name": "Prepared addition", "game": "wow-forever", "addons": [checked]}
        found = self.import_collection(recipe)["rows"][0]
        require(found["status"] == "missing",
                f"The publisher reports this entry at {address}"
                + (f" (project ID {identity['project_id']})" if identity else "") + ". It was not added: "
                + (found.get("reason") or "that addon is already installed. Nothing was changed."),
                issue_kind="ambiguous_identity")

    def prepare_collection(self, recipe, indices, shared_versions=False):
        preview = self.import_collection(recipe)
        require(isinstance(indices, list) and indices and len(set(indices)) == len(indices)
                and all(type(i) is int and 0 <= i < len(preview["rows"]) for i in indices), "Select additions from the imported collection.")
        plans, attention, planned = [], [], {}
        for i in indices:
            row = preview["rows"][i]
            if row["status"] == "already_installed":
                continue
            if row["status"] != "missing":
                # AW-13: an entry that needs review (an unverified alias or project ID pointing at an installed
                # package, another project at its address, or an unconfirmed family) is never skipped as
                # installed and never added automatically; it is returned for the explicit review path.
                attention.append({"name": row["name"], "url": row["url"], "family": row.get("family"),
                                  "reason": row.get("reason") or "Review this entry before adding it; nothing was added.",
                                  "review": row.get("review")})
                continue
            url = (row.get("release_url") if shared_versions else None) or row["url"]
            try:
                intent = link(url)
                if shared_versions:
                    require(intent.get("tag") or intent.get("file_id") or row.get("shared_version"),
                            "This entry has no exact shared release or version. Review it before adding a different version.")
                    # AW-10: a GitHub tag or shared version names a release, not a file. One release can carry
                    # several separately released packages, so without the recorded family or exact ZIP link
                    # the original ZIP cannot be told from a sibling's: a lone `SpokenAudioEnglish` ZIP left
                    # at the tag is never "Spoken". CurseForge rows name the exact file by its id.
                    require(intent["provider"] != "github" or row.get("family") or intent.get("asset_url"),
                            "This entry does not record which ZIP was installed from that release. "
                            "Choose the exact ZIP you want; none was added automatically.",
                            issue_kind="ambiguous_identity")
                # APP-I2: with no exact release, ZIP or shared version named, the version is chosen here, so
                # it is chosen from the complete release list (GitHub lists by creation date, a page at a time).
                exact = bool(intent.get("tag") or intent.get("file_id") or intent.get("asset_url")
                             or (shared_versions and row.get("shared_version")))
                result = self.resolve(url, row["channel"] == "beta", complete=not exact)
                candidates = result["releases"]
                if result["manual"]:
                    raise StewardError(result["message"])
                if row.get("family") and shared_versions and not intent.get("asset_url"):
                    # AW-10: an exact release without its exact ZIP link is that release's ZIP of the recorded
                    # family pattern only. A same-stem ZIP left at the tag (`Spoken-Forever-v3.12.0.zip` once
                    # `Spoken-v3.12.0.zip` is gone) is a different file, never a silent substitute.
                    candidates = [asset for asset in candidates if publishers.asset_family(asset) == row["family"]]
                elif row.get("family"):
                    # The install path's identity: a renamed ZIP of one family (`spoken-v{version}.zip` ->
                    # `Spoken-Forever-v3.15.0.zip`) is that family's release even while the old name stays published.
                    stem = publishers.pattern_stem(row["family"])
                    candidates = [asset for asset in candidates if (publishers.family_stem(asset) == stem if stem
                                                                    else publishers.asset_family(asset) == row["family"])]
                if intent.get("asset_url"):
                    candidates = [asset for asset in candidates if asset["url"] == intent["asset_url"]]
                if intent.get("tag"):
                    candidates = [asset for asset in candidates if asset["version"] == intent["tag"]]
                elif intent.get("file_id"):
                    candidates = [asset for asset in candidates if asset["id"] == intent["file_id"]]
                elif shared_versions and row.get("shared_version"):
                    candidates = [asset for asset in candidates if asset["version"] == row["shared_version"]]
                require(candidates, "The requested release or ZIP family is unavailable. Review the publisher's files.")
                # AW-10: a plain project link names no family. When the project releases several
                # separately named packages (core, each audio language, a library), none is chosen
                # by recency; optional packages are never imported silently.
                if not row.get("family") and not intent.get("asset_url"):
                    stems = {publishers.family_stem(asset) for asset in candidates if publishers.release_family(asset)}
                    require(len(stems) <= 1, "This publisher project releases several separate packages. "
                            "Choose the exact ZIP family you want; none was added automatically.",
                            issue_kind="ambiguous_identity")
                    # The one family visible there must be the named package's own: a lone `SpokenAudioGerman`
                    # ZIP is optional audio released beside `Spoken`, never `Spoken` inferred from the repository.
                    named = next((asset["name"] for asset in candidates if publishers.release_family(asset)), None)
                    require(intent["provider"] != "github" or not stems or stems == {publishers.compact_name(row["name"])},
                            f"The ZIP published at this project ({named}) is not clearly "
                            f"{row['name']}'s own release; it may be a separate package. "
                            "Choose the exact ZIP you want; none was added automatically.",
                            issue_kind="ambiguous_identity")
                if intent["provider"] == "github" and not exact:
                    # APP-I2: the highest version by the update check's rank rule, never the newest-created;
                    # an order that cannot be established is refused (ambiguous_identity), nothing is added.
                    version = publishers.highest_version(candidates)
                else:
                    version = candidates[0]["version"] if candidates else None
                candidates = [asset for asset in candidates if asset["version"] == version]
                if row.get("family") and len(candidates) > 1:
                    # One release shipping both the old and the renamed ZIP keeps the recipe's exact name.
                    exact = [asset for asset in candidates if publishers.asset_family(asset) == row["family"]]
                    candidates = exact if len(exact) == 1 else candidates
                require(len(candidates) == 1, "The publisher offers several ZIPs. Choose the matching Forever file.",
                        issue_kind="ambiguous_identity")
                # Keep the portable row in the bound plan so the writer rechecks identity under its lock.
                portable_row = preview["recipe"]["addons"][i]
                plan = self.prepare(url, asset=candidates[0], name=row["name"], recipe_row=portable_row)
                require(plan["action"] == "add", "This addon is now installed. It will be kept unchanged.")
                folders = plan["preview"]["audit"]["addon_folders"]
                # Two additions that ship the same folder (a shared library) cannot both own it.
                shared = sorted(folder for folder in folders if folder.casefold() in planned)
                require(not shared, f"This ZIP also ships {', '.join(shared)}, which another selected addition includes. "
                        "That folder stays with one package; add these one at a time after review.", issue_kind="ownership")
                planned.update({folder.casefold(): plan["preview"]["source"] for folder in folders})
                plans.append({"plan": plan["id"], "name": plan["preview"]["name"], "version": plan["preview"]["version"],
                              "folders": folders})
            except (StewardError, ValueError, OSError, BadZipFile) as error:
                # APP-I2: a typed refusal (an unordered release list is ambiguous_identity) keeps its kind.
                kind = getattr(error, "issue_kind", None)
                attention.append({"name": row["name"], "url": url, "reason": str(error), "family": row.get("family"),
                                  **({"issue_kind": kind} if kind else {})})
        return {"plans": plans, "attention": attention,
                "counts": {"projects": len({link(source)["source"].casefold() for source in planned.values()}),
                           "packages": len(plans), "folders": len(planned)}}

    def apply_collection(self, ids):
        require(isinstance(ids, list) and ids and len(ids) <= 250 and len(set(ids)) == len(ids), "Choose the prepared additions.")
        require(all(self.load(plan_id)["action"] == "add" for plan_id in ids), "Collection import only adds missing addons.")
        installed = 0
        for plan_id in ids:
            try:
                plan = self.load(plan_id)
                self.apply(plan_id)
                installed += 1
                self.progress("installed", plan_id, f"Installed {installed} of {len(ids)} addons", name=plan["preview"]["name"])
            except Exception as error:
                from portable_steward.issues import issue_for
                return {"installed": installed, "failed": True, "remaining": ids[installed:],
                        "message": f"Installed {installed} of {len(ids)} addons. {error}", "issue": issue_for(error)}
        return {"installed": installed, "message": f"Added {installed} {'addon' if installed == 1 else 'addons'}. Existing addons and saved settings were kept."}
