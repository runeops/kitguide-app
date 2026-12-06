"""Read public GitHub releases and retrieve only the selected publisher asset."""

from __future__ import annotations

from http.client import HTTPException
from itertools import combinations
import json
from pathlib import Path
import re
import shutil
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from portable_steward.library import require
from addon_files import StewardError, receive_file, require_archive_size, stream_reader
import size_policy

if __name__ == "publishers":
    sys.modules.setdefault("portable_steward.publishers", sys.modules[__name__])


GITHUB_REPO = re.compile(r"https://github\.com/([a-z0-9-]+/[a-z0-9_.-]+)(?:/releases)?/?", re.I)
CURSE_PROJECT = re.compile(r"https://(?:www\.)?curseforge\.com/wow/addons/([a-z0-9-]+)(?:/files(?:/all|/\d+)?)?/?", re.I)
DOWNLOAD_HOSTS = {"github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com",
                  "github-releases.githubusercontent.com"}


def source_url(value):
    value = value.strip()
    if not value:
        return "Local ZIP"
    if match := GITHUB_REPO.fullmatch(value):
        require(all(part not in (".", "..") for part in match[1].split("/")), "Invalid GitHub repository.")
        return f"https://github.com/{match[1]}"
    if match := CURSE_PROJECT.fullmatch(value):
        return f"https://www.curseforge.com/wow/addons/{match[1]}"
    raise StewardError("Paste a public GitHub repository or CurseForge addon project URL.")


class Redirects(HTTPRedirectHandler):
    def __init__(self, hosts):
        self.hosts = hosts

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urlsplit(newurl)
        require(target.scheme == "https" and target.netloc in self.hosts,
                "The publisher redirected outside the approved download hosts.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url, hosts, timeout=25, **headers):
    target = urlsplit(url)
    require(target.scheme == "https" and target.netloc in hosts, "Unexpected publisher URL.")
    request = Request(url, headers={"User-Agent": "ForeverAddonSteward/0.1", **headers})
    try:
        return build_opener(Redirects(hosts)).open(request, timeout=timeout)
    except HTTPError as error:
        if error.code in (403, 429):
            raise StewardError("GitHub could not serve this request. Open the publisher page or try again later.") from error
        raise StewardError(f"GitHub returned HTTP {error.code}. Check that the repository and release are public.") from error
    except URLError as error:
        raise StewardError("GitHub could not be reached. Try again or import the publisher ZIP.") from error


# AW-13: stable provider identity.
#
# A managed package may persist `provider_identity`:
#     {"provider": "github" | "curseforge", "project_id": <positive int>,
#      "url": <canonical public project address>, "aliases": [<earlier canonical addresses>]}
# The numeric project ID (a GitHub repository id, a CurseForge project id) is authoritative; the URL
# is only where that project is published now, and `aliases` lists earlier addresses at which the
# same ID was verified. Older records have no such field and keep working at their exact address.
# Every ownership decision about an address goes through `resolve_identity`; redirects, display
# names, folder names and file names never establish or transfer identity.
IDENTITY = "provider_identity"
PROVIDERS = ("github", "curseforge")
MAX_ALIASES = 16


def project_address(url):
    """(provider, canonical project address) a public GitHub/CurseForge link names, else None.

    A release, tag, asset or file link names its project: `.../owner/repo/releases/download/...` is
    `https://github.com/owner/repo`. Nothing is fetched or followed.
    """
    if not isinstance(url, str) or len(url) > 2048 or re.search(r"[\\\s\x00-\x1f]", url):
        return None
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    if parts.scheme != "https" or parts.username or parts.password or port is not None or parts.fragment:
        return None
    path = parts.path.split("/")[1:]
    if (parts.netloc == "github.com" and len(path) >= 2 and re.fullmatch(r"[A-Za-z0-9-]+", path[0])
            and re.fullmatch(r"[A-Za-z0-9_.-]+", path[1]) and path[1] not in (".", "..")):
        return "github", f"https://github.com/{path[0]}/{path[1]}"
    if (parts.netloc in ("www.curseforge.com", "curseforge.com") and len(path) >= 3 and path[:2] == ["wow", "addons"]
            and re.fullmatch(r"[a-z0-9-]+", path[2])):
        return "curseforge", f"https://www.curseforge.com/wow/addons/{path[2]}"
    return None


def same_address(first, second):
    """Whether two publisher addresses are the same canonical project address (GitHub is case-insensitive)."""
    one, other = project_address(first), project_address(second)
    if one and other:
        return one[0] == other[0] and one[1].casefold() == other[1].casefold()
    return isinstance(first, str) and isinstance(second, str) and first.casefold() == second.casefold()


def valid_identity(value):
    """Whether a persisted `provider_identity` is complete and well formed."""
    if not isinstance(value, dict) or set(value) != {"provider", "project_id", "url", "aliases"}:
        return False
    aliases = value["aliases"]
    if (value["provider"] not in PROVIDERS or type(value["project_id"]) is not int or value["project_id"] <= 0
            or project_address(value["url"]) != (value["provider"], value["url"])
            or not isinstance(aliases, list) or len(aliases) > MAX_ALIASES):
        return False
    if not all(isinstance(alias, str) and project_address(alias) == (value["provider"], alias) for alias in aliases):
        return False
    return len({address.casefold() for address in [value["url"], *aliases]}) == len(aliases) + 1


def known_addresses(identity):
    """The current and verified earlier addresses of a valid identity, else none."""
    return [identity["url"], *identity["aliases"]] if valid_identity(identity) else []


def known_address(package, url):
    """Whether `url` is a managed package's recorded address or one of its verified aliases.

    Only a lookup: which package an address may refer to. Whether a change there keeps the same
    project is still decided by `resolve_identity` with the publisher's evidence.
    """
    package = package or {}
    return same_address(package.get("source"), url) or any(same_address(alias, url) for alias in known_addresses(package.get(IDENTITY)))


def evidence(rows):
    """What the publisher reported about the project behind a requested address.

    From release rows or one selected asset: the project address the rows' own download/file links
    name (None when they name none), and the authoritative project ID they carry (None when not
    reported). Rows that disagree are a conflict. Only publisher metadata counts: names never do.

    Identity is per row, never pooled: in a list where some rows report a project ID and others do not,
    no row's ID vouches for another, so that list is a conflict too.
    """
    rows = [rows] if isinstance(rows, dict) else [row for row in rows or [] if isinstance(row, dict)]
    addresses = {project_address(row.get("url")) for row in rows} - {None}
    ids = [row.get("project_id") for row in rows if row.get("project_id") is not None]
    conflict = (len(addresses) > 1 or 0 < len(ids) < len(rows)
                or any(type(value) is not type(ids[0]) or value != ids[0] for value in ids))
    found = next(iter(addresses)) if len(addresses) == 1 else None
    return {"provider": found[0] if found else None, "url": found[1] if found else None,
            "project_id": ids[0] if ids and not conflict else None, "conflict": conflict}


def _decision(state, code, identity, address, reason=""):
    return {"state": state, "code": code, "identity": identity, "address": address, "reason": reason}


UNVERIFIED_SWITCH = ("This addon's publisher project ID is recorded, and the new publisher's project ID was not "
                     "confirmed, so its publisher was not switched and nothing was changed. Check the new publisher "
                     "for updates so its project ID can be confirmed.")


def resolve_identity(recorded, address, observed, *, chosen=False):
    """AW-13: the one decision about whether a publisher address is still the recorded project.

    Fail-closed invariant (checked again on every result by `_kept_or_refused`): a recorded identity
    is never dropped, replaced or downgraded to unverified. It is kept (`same`), moved to another
    address of the same project ID (`repaired`), or replaced only by an explicit publisher switch
    (`chosen`) to a project ID the publisher reported for the new address (`switched`). Anything
    else needs a choice. A record without an identity (older, local) keeps its earlier behaviour.
    """
    return _kept_or_refused(recorded, _resolve(recorded, address, observed, chosen), chosen)


def _kept_or_refused(recorded, decision, chosen):
    if recorded is None or decision["state"] == "needs_choice":
        return decision
    identity = decision["identity"]
    kept = (valid_identity(identity) and identity["provider"] == recorded["provider"]
            and identity["project_id"] == recorded["project_id"] and decision["state"] in ("same", "repaired"))
    switched = valid_identity(identity) and chosen and decision["state"] == "switched"
    if kept or switched:
        return decision
    return _decision("needs_choice", "unverified_switch", recorded, decision["address"], UNVERIFIED_SWITCH)


def _resolve(recorded, address, observed, chosen):
    """The decision table behind `resolve_identity`.

    `recorded` is the persisted `provider_identity` (None for an older record without one), `address`
    the address that was requested, and `observed` the publisher's `evidence()` for it (None when no
    publisher metadata was consulted, as for a manually chosen ZIP). `chosen` marks an address the user
    explicitly saved as the package's publisher (the publisher switch), which may name another project.

    Returns `{"state", "code", "identity", "address", "reason"}` where `state` is:

    * `same`: the recorded project at its recorded address. An older record keeps working at its exact
      address; it gains an identity only from an authoritative ID the publisher reports for that same
      address (code `gained`), never from a redirect or a name.
    * `repaired`: the same authoritative project ID now at another address. `identity` carries the new
      address, with the previous one added to its verified aliases; ownership is unchanged.
    * `switched`: only with `chosen`; the explicitly saved address of another project at that address.
    * `needs_choice`: anything else (a different project at the address, a redirect without a recorded
      matching ID, a missing, malformed, conflicting or unverified ID). Nothing may be changed.

    `address` in the result is where the package is tracked afterwards.
    """
    place = project_address(address)
    if place is None:
        if recorded is None:
            return _decision("same", "local", None, address)
        return _decision("needs_choice", "unknown_address", recorded, address,
                         "This addon's publisher project is recorded, so it can only change through that publisher.")
    provider, address = place
    if recorded is not None and not valid_identity(recorded):
        return _decision("needs_choice", "malformed", recorded, address,
                         "This addon's recorded publisher identity is incomplete. Choose its publisher again; nothing was changed.")
    if recorded is not None and chosen and recorded["provider"] != provider:
        recorded_for_address = None  # An explicit switch to another provider is another project.
    else:
        recorded_for_address = recorded
    if (recorded_for_address is not None and not chosen
            and not any(same_address(address, known) for known in known_addresses(recorded_for_address))):
        return _decision("needs_choice", "unknown_address", recorded, address,
                         "Save the new publisher as this addon's update source before choosing its release.")
    if observed is None:
        if recorded is not None and not (recorded_for_address and same_address(address, recorded_for_address["url"])):
            # No publisher evidence (a manual ZIP): a recorded identity is never replaced by an unverified
            # address, whether the saved publisher is another address or another provider.
            return _decision("needs_choice", "unverified_switch" if chosen else "missing_id", recorded, address,
                             UNVERIFIED_SWITCH if chosen else
                             "This is an earlier address of this addon. Check its publisher so the project ID can be confirmed.")
        if recorded_for_address is None:
            return _decision("switched" if chosen else "same", "unverified", None, address)
        return _decision("same", "same", recorded_for_address, address)
    if observed.get("conflict"):
        return _decision("needs_choice", "conflict", recorded, address,
                         "The publisher reported conflicting project identities. Nothing was changed; choose the project explicitly.")
    found = observed.get("url") or address
    project_id = observed.get("project_id")
    if project_address(found) is None or project_address(found)[0] != provider:
        return _decision("needs_choice", "conflict", recorded, address,
                         "The publisher reported a project at another provider. Nothing was changed.")
    found = project_address(found)[1]
    if project_id is not None and (type(project_id) is not int or project_id <= 0):
        return _decision("needs_choice", "malformed", recorded, address,
                         "The publisher reported an invalid project ID. Nothing was changed.")
    moved = not same_address(found, address)
    if recorded_for_address is None:
        if moved and project_id is None:
            return _decision("needs_choice", "other_address", recorded, address,
                             f"This is not a published ZIP from {address}; its publisher link names {found}. Nothing was changed.")
        if moved:
            return _decision("needs_choice", "redirect", recorded, address,
                             f"The publisher now reports this addon at {found}. No recorded project ID confirms it is the "
                             "same addon, so nothing was changed. Choose that publisher explicitly if it is.")
        if project_id is None:
            if recorded is not None:  # An explicit switch to another provider must report its project ID.
                return _decision("needs_choice", "unverified_switch", recorded, address, UNVERIFIED_SWITCH)
            return _decision("switched" if chosen else "same", "unverified", None, address)
        gained = {"provider": provider, "project_id": project_id, "url": address, "aliases": []}
        return _decision("switched" if chosen else "same", "switched" if recorded is not None else "gained", gained, address)
    expected = recorded_for_address["project_id"]
    if project_id is None:
        return _decision("needs_choice", "missing_id", recorded, address,
                         f"The publisher did not confirm this addon's project ID ({expected}). Nothing was changed.")
    if project_id != expected:
        if chosen and not moved:
            return _decision("switched", "switched", {"provider": provider, "project_id": project_id,
                                                      "url": address, "aliases": []}, address)
        return _decision("needs_choice", "different_project", recorded, address,
                         f"{address} now belongs to a different publisher project (ID {project_id}, not {expected}). "
                         "It was not treated as this addon; nothing was changed. Choose that project explicitly if you want it.")
    if same_address(found, recorded_for_address["url"]):
        return _decision("same", "same", recorded_for_address, recorded_for_address["url"])
    aliases = []
    for alias in [*recorded_for_address["aliases"], recorded_for_address["url"]]:
        if not same_address(alias, found) and not any(same_address(alias, kept) for kept in aliases):
            aliases.append(alias)
    repaired = {"provider": provider, "project_id": expected, "url": found, "aliases": aliases[-MAX_ALIASES:]}
    return _decision("repaired", "repaired", repaired, found)


def package_decision(package, source, observed):
    """`resolve_identity` for `source` (an address checked or installed from) over a managed package.

    `source` must be the package's address, one of its verified aliases, or the publisher the user
    explicitly saved (`update_source`); any other address needs that explicit choice first.
    """
    if not package:
        return resolve_identity(None, source, observed)
    recorded, own, chosen = package.get(IDENTITY), package.get("source") or "", package.get("update_source")
    # The saved publisher is the user's explicit choice even when it is also a recorded alias (an earlier
    # address that may since have been reused by another project): alias recognition never shadows it.
    # `resolve_identity` still requires the project ID the publisher reports there to switch.
    if chosen and not same_address(chosen, own) and same_address(source, chosen):
        return resolve_identity(recorded, source, observed, chosen=True)
    if known_address(package, source):
        return resolve_identity(recorded, source, observed)
    return _decision("needs_choice", "unknown_address", recorded, source,
                     "Save the new publisher as this addon's update source before choosing its release.")


def change_decision(previous, source, asset):
    """The decision for a package change installing from `source` with publisher `asset` (None for a manual ZIP).

    `source` is either the requested address (the package's own, an alias, or its saved publisher) or
    the address a previous decision repaired it to; the result's `address` must equal it for a writer.
    """
    observed = evidence(asset) if asset else None
    decision = package_decision(previous, source, observed)
    if previous and decision["code"] == "unknown_address":
        for base in (previous.get("source"), previous.get("update_source")):
            if base:
                retry = package_decision(previous, base, observed)
                if retry["state"] != "needs_choice" and same_address(retry["address"], source):
                    return retry
    return decision


def kept_identity(preview, previous):
    """AW-13: the provider identity a package change records. Every writer uses it and refuses what needs a choice."""
    decision = change_decision(previous, preview["source"], preview.get("asset"))
    require(decision["state"] != "needs_choice", decision["reason"], issue_kind="ambiguous_identity")
    require(same_address(decision["address"], preview["source"]),
            "Save the new publisher as this addon's update source before choosing its release.", issue_kind="ambiguous_identity")
    # The writers' last line: a package that records an identity is never written without one.
    require((previous or {}).get(IDENTITY) is None or valid_identity(decision["identity"]),
            UNVERIFIED_SWITCH, issue_kind="ambiguous_identity")
    return decision["identity"]


def github_project(repo):
    """The repository's authoritative numeric ID and the canonical address GitHub reports for it."""
    with fetch(f"https://api.github.com/repos/{repo}", {"api.github.com"}, Accept="application/vnd.github+json") as response:
        body = response.read(1024**2 + 1)
    require(len(body) <= 1024**2, "GitHub returned repository metadata that is too large.")
    try:
        value = json.loads(body)
    except (ValueError, RecursionError) as error:  # APP-I1: nesting too deep to parse is unreadable too.
        raise StewardError("GitHub returned unreadable repository metadata.") from error
    found = project_address(value.get("html_url")) if isinstance(value, dict) else None
    require(isinstance(value, dict) and type(value.get("id")) is int and value["id"] > 0 and found and found[0] == "github",
            "GitHub did not confirm this repository's project ID.")
    return {"provider": "github", "project_id": value["id"], "url": found[1]}


def moved_rows(repo, rows):
    """Whether a release list names assets at another repository (GitHub followed a rename redirect)."""
    for release in rows if isinstance(rows, list) else []:
        for asset in (release.get("assets") or []) if isinstance(release, dict) else []:
            found = project_address(asset.get("browser_download_url")) if isinstance(asset, dict) else None
            if found and found[1].casefold() != f"https://github.com/{repo}".casefold():
                return True
    return False


RELEASE_PAGE_SIZE, RELEASE_PAGES = 100, 5
TOO_MANY_RELEASES = ("This publisher lists more releases than can be checked automatically. "
                     "Open the publisher and import its ZIP.")


def releases(source, include_beta=False, *, tag=None, packages=None, every_page=False):
    """Public ZIP release rows for a repository.

    APP-I2: `every_page` reads the complete list for a pasted link too (collection import choosing a
    version by itself), with the update check's bounds and TOO_MANY_RELEASES refusal.

    AW-13: rows carry the repository's numeric `project_id` when it is verified: always for a pasted
    link (`packages` is None), for packages with a recorded identity, and whenever the release list
    names another repository (a rename redirect), so that move is decided by ID, never followed blindly.
    """
    match = GITHUB_REPO.fullmatch(source)
    require(match, "Choose a GitHub repository first.")
    repo = match[1]
    from urllib.parse import quote
    verify = packages is None or any(valid_identity((package or {}).get(IDENTITY)) for package in packages)
    project = github_project(repo) if verify else None
    found = []
    # APP-I1: the update check (`packages`, no tag) gives a verdict, and GitHub lists releases by
    # creation date, so a higher version can sit on any later page. It reads every page until a short
    # one (drafts and prereleases count toward a full page); finding the addon's family proves nothing.
    # A tag lookup or a pasted link's list (no `packages`) is a list to choose from, never a verdict:
    # one request, as before.
    # Known limits: a repository with more than RELEASE_PAGES full pages (500+ releases) is "Check
    # unavailable"; each source costs one anonymous request per 100 releases; a release deleted between
    # page requests shifts the list and can hide one row from that check (a stable catalogue is assumed).
    paging = (bool(packages) or every_page) and not tag
    for page in range(1, (RELEASE_PAGES if paging else 1) + 1):
        endpoint = f"tags/{quote(tag, safe='')}" if tag else f"?per_page={RELEASE_PAGE_SIZE}&page={page}"
        with fetch(f"https://api.github.com/repos/{repo}/releases/{endpoint}".replace("/releases/?", "/releases?"), {"api.github.com"},
                   Accept="application/vnd.github+json") as response:
            body = response.read(8 * 1024**2 + 1)
        require(len(body) <= 8 * 1024**2, "GitHub returned a release list that is too large.")
        try:
            rows = json.loads(body)
        except RecursionError as error:  # APP-I1: valid JSON nested too deeply to parse.
            raise StewardError(UNEXPECTED_RELEASES) from error
        if tag and isinstance(rows, dict):
            rows = [rows]
        release_list(rows)
        if project is None and moved_rows(repo, rows):
            project = github_project(repo)
        # Assets must belong to the repository GitHub reports for this ID; the decision is the caller's.
        found.extend(release_assets(project["url"] if project else source, rows, include_beta))
        if len(rows) < RELEASE_PAGE_SIZE:
            break
    else:
        # The last allowed page was full: a later page could hold a higher version, so this source has no verdict.
        require(not paging, TOO_MANY_RELEASES)
    if project:
        for row in found:
            row["project_id"] = project["project_id"]
    return found


# APP-I1: the one shape rule for a GitHub release list. Every field the release-list path reads from
# publisher JSON (`moved_rows`, `release_assets`), with the exact JSON types the code accepts; a field
# that may be null may also be missing. A list of any other shape is an unreadable answer from that
# publisher (its check is unavailable), never an error that aborts the check of every addon. Every
# release is checked, including drafts and prereleases that are then skipped. A tag longer than
# MAX_TAG is not a release name this module can read (thousands of digits would make int() raise).
UNEXPECTED_RELEASES = "GitHub returned an unexpected release list."
MAX_TAG = 200
NULL = type(None)
RELEASE_SHAPE = {"draft": (bool,), "prerelease": (bool,), "tag_name": (str,), "assets": (list,),
                 "html_url": (str, NULL), "published_at": (str, NULL), "body": (str, NULL)}
ASSET_SHAPE = {"id": (int,), "name": (str,), "browser_download_url": (str,), "size": (int,), "state": (str,),
               "digest": (str, NULL)}


def has_shape(value, shape):
    """Whether `value` is a JSON object whose every `shape` field has one of its JSON types (`bool` is not `int`)."""
    return type(value) is dict and all(type(value.get(field)) in kinds for field, kinds in shape.items())


def release_list(rows):
    """`rows` when it is a GitHub release list of exactly the shape this module reads, else StewardError."""
    require(type(rows) is list and all(has_shape(release, RELEASE_SHAPE) and len(release["tag_name"]) <= MAX_TAG
                                       and all(has_shape(asset, ASSET_SHAPE) for asset in release["assets"])
                                       for release in rows), UNEXPECTED_RELEASES)
    return rows


def release_assets(source, rows, include_beta):
    found = []
    for release in release_list(rows):
        if release["draft"] or (release["prerelease"] and not include_beta):
            continue
        for asset in release["assets"]:
            url = asset["browser_download_url"]
            signature = asset.get("digest") or ""
            candidate = {"id": asset["id"], "version": release["tag_name"], "name": asset["name"],
                         "beta": release["prerelease"], "url": url, "size": asset["size"],
                         "sha256": signature[7:] if re.fullmatch(r"sha256:[0-9a-f]{64}", signature) else None,
                         "changelog_url": release.get("html_url", source + "/releases"),
                         "published": release.get("published_at"),
                         "notes": (release.get("body") or "")[:6000]}
            # Metadata remains visible even when an archive is too large to install.
            if type(candidate['size']) is int and candidate['size'] > size_policy.MAX_ARCHIVE_BYTES:
                candidate['download_blocker'] = size_policy.download_blocker()
            if asset["state"] == "uploaded" and publisher_asset(source, candidate, check_size=False):
                found.append(candidate)
    return found


def publisher_asset(source, asset, *, check_size=True):
    match = GITHUB_REPO.fullmatch(source)
    if not match or not isinstance(asset, dict) or not all(isinstance(asset.get(key), str)
                                                           for key in ("version", "name", "url", "notes")):
        return False
    try:
        parts = urlsplit(asset["url"])
    except ValueError:
        return False
    return (type(asset.get("id")) is int and type(asset.get("size")) is int and asset["size"] > 0 and (not check_size or asset["size"] <= size_policy.MAX_ARCHIVE_BYTES)
            and asset["name"].lower().endswith(".zip") and parts.scheme == "https" and parts.netloc == "github.com"
            and parts.path.casefold().startswith(f"/{match[1].casefold()}/releases/download/"))


def download(asset, destination: Path, progress=None):
    """Stream exactly the release record's size into `destination` (AW-11: see addon_files.receive_file).

    The size is checked against the policy before any request; a different Content-Length is refused
    before the first byte is written; a silent socket times out after the policy's stall window. Any
    failure removes the partial file.
    """
    require_archive_size(asset["size"])
    with fetch(asset["url"], DOWNLOAD_HOSTS, timeout=size_policy.STALL_SECONDS) as response:
        length = (getattr(response, "headers", None) or {}).get("Content-Length")
        if length is not None and (not length.strip().isdigit() or int(length) != asset["size"]):
            raise StewardError(f"The publisher is sending {length.strip()} bytes, not the {asset['size']:,} bytes its "
                               "release record names.", issue_kind="invalid_archive")
        report = (lambda done, total: progress("downloading", message="Downloading publisher ZIP",
                                               bytes_done=done, bytes_total=total)) if progress else None
        receive_file(stream_reader(response), destination, expected=asset["size"], what="publisher download",
                     progress=report, activity="publisher ZIP download")
    return destination


def import_zip(path, destination):
    require(path.suffix.casefold() == ".zip" and path.is_file(), "Choose a downloaded addon ZIP.")
    size = path.stat().st_size
    require_archive_size(size)
    with path.open("rb") as source:
        # Exactly the size seen when chosen: a file that grows or shrinks while copied is refused.
        receive_file(source.read, destination, expected=size, what="selected ZIP copy", activity="copying the selected ZIP")
    return destination


def version_order(tag):
    if re.fullmatch(r"v?\d+(?:\.\d+){0,3}", tag, re.I):
        parts = [int(value) for value in tag.lower().removeprefix("v").split(".")]
        return tuple(parts + [0] * (4 - len(parts)))
    return None


def release_rank(tag):
    """APP-I1: the leading version numbers of each part of a release tag, used only to refuse a verdict.

    The last path segment, split on `+` (a bundle): `spoken/v2.1.0`, `v2.1.0-forever` and `v2.1.0-beta1`
    rank as (2, 1, 0, 0); `1.2+3.4` as ((1, 2, 0, 0), (3, 4, 0, 0)); a date tag `v2026120101` as
    (2026120101, 0, 0, 0). None when a part has no leading `v?N(.N){0,3}` (`nightly`, `release-2`,
    `v2.1.0.0.1`). Any number a MAX_TAG tag can hold ranks; a longer one has no rank, so int() never sees
    thousands of digits whatever the caller. Never decides what is offered or what is Current;
    `version_order` keeps that role.
    """
    ranks = []
    for part in tag.rsplit("/", 1)[-1].split("+"):
        match = re.match(rf"v?([0-9]{{1,{MAX_TAG}}}(?:\.[0-9]{{1,{MAX_TAG}}}){{0,3}})(?!\.?[0-9])", part, re.I)
        if not match:
            return None
        numbers = [int(value) for value in match[1].split(".")]
        ranks.append(tuple(numbers + [0] * (4 - len(numbers))))
    return tuple(ranks)


def ranks_above(rank, first):
    """Whether `rank` is higher than `first` in any part (tags with the same number of parts only)."""
    return len(rank) == len(first) and any(theirs > ours for theirs, ours in zip(rank, first))


def highest_version(rows):
    """APP-I2: the version to take automatically from a complete GitHub release list (newest-created first).

    The APP-I1 rank rule (`release_rank`) chooses, never the creation order, and only from a total order:
    every pair of versions is ordered (one is at least the other in every part), and the version whose
    rank is at least every other version's is taken. One version (however many ZIP rows it has) needs no
    order. Otherwise the order is unknown, and StewardError(ambiguous_identity) is raised, when any version
    has no rank (`nightly`), when versions have a different number of `+` parts (`v2.0` against
    `bundle/1.2+3.4`), or when any two versions rank above each other in different parts (`bundle/1.2+3.4`
    against `bundle/1.3+3.3`, whatever tags sit beside or above them, `bundle/1.4+3.5` too). Known limit, as in
    the update check: the same numbers with another suffix rank equal, and the newest-created of them is
    taken. The native update check keeps its own rule.
    """
    versions = list(dict.fromkeys(row["version"] for row in rows))  # Newest-created first.
    if len(versions) == 1:
        return versions[0]
    listed = ", ".join(sorted(versions)[:4]) + (", ..." if len(versions) > 4 else "")
    ranks = {version: release_rank(version) for version in versions}
    unranked = [version for version in versions if ranks[version] is None]
    require(not unranked, f"The publisher's release {unranked[0] if unranked else ''} has no version number to compare "
            f"with its other releases ({listed}). Choose the release to install; none was added automatically.",
            issue_kind="ambiguous_identity")
    require(len({len(rank) for rank in ranks.values()}) == 1,
            f"The publisher's releases ({listed}) have different numbers of version parts and cannot be ordered. "
            "Choose the release to install; none was added automatically.", issue_kind="ambiguous_identity")
    at_least = lambda rank, other: all(ours >= theirs for ours, theirs in zip(rank, other))  # noqa: E731
    # Every pair, not only a greatest row: `bundle/1.4+3.5` tops `1.2+3.4` and `1.3+3.3`, yet those two
    # rank above each other in different parts, so the list has no order. At most 5 x 100 rows are listed.
    require(all(at_least(rank, other) or at_least(other, rank) for rank, other in combinations(set(ranks.values()), 2)),
            f"The publisher's releases ({listed}) rank above each other in different version parts and cannot be "
            "ordered. Choose the release to install; none was added automatically.", issue_kind="ambiguous_identity")
    # A total order: the first (newest-created) of the highest-ranked versions.
    return next(version for version in versions if all(at_least(ranks[version], other) for other in ranks.values()))


def asset_family(asset):
    version = re.escape(asset["version"].rsplit("/", 1)[-1].lower().removeprefix("v"))
    return re.sub(rf"(?<!\d){version}(?!\d)", "{version}", asset["name"].casefold())


def release_family(asset):
    """The independently released ZIP family named by public asset metadata, or None when unknown.

    AW-10: a family is one separately released package inside a provider project. It is never
    derived from a repository URL, so two families from one repository stay two packages.
    """
    if not isinstance(asset, dict) or not all(isinstance(asset.get(key), str) and asset[key].strip()
                                              for key in ("name", "version")):
        return None
    return asset_family(asset)


def version_identity(value):
    return re.sub(r"[\s_-]+", "", value.rsplit("/", 1)[-1].lower().removeprefix("v"))


def same_version(first, second):
    """Whether two version strings name one version (`v1.0` and `1.0.0` do). Says nothing about the file."""
    before, after = version_order(first), version_order(second)
    return version_identity(first) == version_identity(second) or (before is not None and before == after)


REPUBLISHED = "The publisher released a new file for the installed version (a new publisher file ID)."


def compact_name(value):
    return re.sub(r"[^a-z0-9]", "", value.casefold())


def pattern_stem(family):
    """The stem of a `{version}` family pattern (as written in a recipe), by the install path's rule."""
    family, previous = family.casefold().removesuffix(".zip").replace("{version}", ""), None
    while family != previous:  # `Name-Forever-v{version}` strips the `v` marker, then the flavor.
        previous = family
        family = re.sub(r"(?:[-_](?:forever|camelot|classic|mainline|retail))+$", "", family.strip("-_")).rstrip("-_")
        if family.endswith(("-v", "_v")):
            family = family[:-2]
    return compact_name(family)


def family_stem(asset):
    """A family's name without version, flavor or `v` marker: `Spoken-v3.zip` and `Spoken-4.zip` share `spoken`."""
    return pattern_stem(asset_family(asset))


def file_stem(file_name):
    """The family stem a manually imported ZIP's file name gives, by the same rule as `family_stem`.

    A local file has no release record, so its last version-like token stands in for the tag:
    `Spoken-v4.zip`, `Spoken-Forever-v4.0.0-beta.zip` and a browser copy `Spoken-v4 (1).zip` give
    `spoken`; `SpokenAudioEnglish-1.3.zip` gives `spokenaudioenglish`.
    """
    name, versions = _file_versions(file_name)
    if not versions:
        return pattern_stem(name)
    return family_stem({"name": name + ".zip", "version": versions[-1]})


def _file_versions(file_name):
    name = re.sub(r"\.zip$", "", file_name or "", flags=re.I)
    name = re.sub(r"\s*\(\d+\)$", "", name)
    return name, re.findall(r"\d+(?:\.\d+)*(?:[-_.]?(?:alpha|beta|rc|pre|dev)[-_.]?\d*)?", name, re.I)


def file_family(file_name, folders):
    """AW-10: the public ZIP family pattern a manually imported GitHub ZIP's file name records, or None.

    The same rule as `file_stem`: `SpokenAudioEnglish-1.4.0.zip` gives `spokenaudioenglish-{version}.zip`
    and a browser copy `Spoken-v4 (1).zip` gives `spoken-v{version}.zip`. The name is the evidence, never a
    folder: it must carry a version and its stem must name a folder the ZIP ships, so `download.zip`,
    `download-2.zip` or `addon-main.zip` identify no family. Only the file name is used, never its path.
    """
    name, versions = _file_versions(file_name)
    if not versions or "/" in name or "\\" in name:
        return None
    asset = {"name": name + ".zip", "version": versions[-1]}
    stem = family_stem(asset)
    if not stem or "{version}" not in asset_family(asset) or stem not in {compact_name(folder) for folder in folders}:
        return None
    return asset_family(asset)


def same_family(asset, installed):
    """AW-10: whether two ZIPs are one release family by the install path's stem identity.

    `Spoken-v3.12.0.zip` and a later `Spoken-Forever-v3.15.0.zip` are one family; `SpokenAudioEnglish-1.2.zip`
    is another. A name with no stem (only a version) falls back to the exact family pattern.
    """
    stem = family_stem(asset)
    return stem == family_stem(installed) if stem else asset_family(asset) == asset_family(installed)


def recorded_family(package):
    """AW-10: the public `{version}` family pattern recorded for a manually imported ZIP, or None.

    Only a package without a publisher asset carries one (`file_family`); a publisher update replaces
    it with the asset. A malformed or path-like value is ignored, and none is ever made from folders.
    """
    family = (package or {}).get("family")
    if (not isinstance(family, str) or "{version}" not in family or not family.endswith(".zip")
            or "/" in family or "\\" in family or not pattern_stem(family)):
        return None
    return family


def kept_family(preview, previous):
    """AW-10: the public `{version}` family pattern a package change records, or None. Every writer uses it.

    A publisher asset replaces any manual pattern (the asset is the identity). A pattern the change
    identifies (a named manual ZIP's `file_family`) is recorded. Otherwise an update of an existing
    package from its same GitHub project (`download.zip`, or any asset-less change whose preview names
    no family) keeps the family already known for it: its recorded manual pattern, else its previous
    publisher asset's. A new addition, another project or a non-GitHub source records none, and none
    is ever made from folders or a repository URL.
    """
    if (preview or {}).get("asset"):
        return None
    family = recorded_family(preview)
    if family or not previous or not GITHUB_REPO.fullmatch(preview.get("source") or ""):
        return family
    # AW-13: the same project is decided by the identity rule (an address repaired by the same
    # project ID stays the same project), never by comparing URLs.
    if change_decision(previous, preview["source"], preview.get("asset"))["state"] not in ("same", "repaired"):
        return None
    installed = release_family(previous.get("asset"))
    return recorded_family({"family": installed} if installed else previous)


def in_family(asset, family):
    """`same_family` against a recorded family pattern: `Spoken-Forever-v4.zip` is in `spoken-v{version}.zip`."""
    stem = family_stem(asset)
    return stem == pattern_stem(family) if stem else asset_family(asset) == family


def matched_folder(asset, folders):
    """The one owned folder an asset's family name designates, or None. Never a repository guess."""
    stem = family_stem(asset)
    return next((folder for folder in folders if compact_name(folder) == stem), None)


def family_folder(family, folders):
    """The one folder a `{version}` family pattern (`file_family`, `recorded_family`) designates, or None.

    `spoken-v{version}.zip` designates `Spoken`, never a shipped `LibSpokenShared`. Never a repository guess.
    """
    stem = pattern_stem(family) if isinstance(family, str) else ""
    return next((folder for folder in folders if stem and compact_name(folder) == stem), None)


def own_folder(package):
    """The folder a managed package's own release family designates, or None when it is not known.

    Other owned folders (a bundled sub-addon or a shipped shared library) stay owned by the package
    but never identify it: a separately released ZIP named after one of them is not its update.
    Evidence, in order: the recorded asset's family, the family pattern recorded for a manually
    imported ZIP (no asset), a folder named exactly like the package, the only owned folder, or one
    folder that prefixes every other owned folder (`Spoken`, `SpokenContributions`). Never a
    repository URL.
    """
    folders = [folder for folder in (package.get("folders") or []) if isinstance(folder, str)]
    asset = package.get("asset")
    if release_family(asset) and matched_folder(asset, folders):
        return matched_folder(asset, folders)
    # AW-10: a manual ZIP's recorded family names its own folder even when the package was named
    # after a shipped library by an earlier build (`LibSpokenShared` beside `Spoken`).
    recorded = recorded_family(package) if not release_family(asset) else None
    if recorded and family_folder(recorded, folders):
        return family_folder(recorded, folders)
    name = compact_name(package.get("name") or "")
    named = [folder for folder in folders if name and compact_name(folder) == name]
    if len(named) == 1:
        return named[0]
    if len(folders) == 1:
        return folders[0]
    prefixes = [folder for folder in folders
                if compact_name(folder) and all(compact_name(other).startswith(compact_name(folder)) for other in folders)]
    return prefixes[0] if len(prefixes) == 1 else None


def keeps_own_folder(package, folders):
    """Whether a replacement ZIP's folders still contain the package's own family folder.

    A layout change inside the family (a bundled folder added, renamed or dropped) keeps it; a ZIP
    that only overlaps a shipped shared library does not. When the own folder is unknown, any
    overlap with the owned folders is required, as before.
    """
    names = {folder.casefold() for folder in folders}
    own = own_folder(package)
    if own:
        return own.casefold() in names
    return bool(names & {folder.casefold() for folder in (package.get("folders") or [])})


def matches_folders(asset, folders):
    return matched_folder(asset, folders) is not None


def offered_row_refused(result, package, source, row, decision):
    """AW-13: the exact release row a check would offer (or call Current by its ID) must itself resolve
    to the same decision as its catalogue, from that row's own publisher evidence. Never pooled."""
    own = package_decision(package, source, evidence(row))
    if own == decision:
        return False
    result.update(state="Choose manually", candidate=None, issue_kind="ambiguous_identity",
                  identity=own["code"] if own["state"] == "needs_choice" else "conflict",
                  reason=own["reason"] if own["state"] == "needs_choice" else
                  "This release's own publisher record does not confirm this addon's project. Nothing was offered.")
    result.pop("address", None)
    return True


def check_updates(packages, resolver=None):
    """Check selected sources without requiring an old manager or retained ZIP."""
    results, catalogues = {}, {}
    for key, package in packages.items():
        source = package.get("update_source") or package["source"]
        installed = package.get("asset") or {}
        switched = source.casefold() != package["source"].casefold()
        beta = bool(package.get("include_beta", installed.get("beta", False)))
        result = results[key] = {"state": "Choose manually", "candidate": None, "reason": ""}
        cache_key = (source, beta)
        if cache_key not in catalogues:
            try:
                if GITHUB_REPO.fullmatch(source):
                    related = [p for p in packages.values() if (p.get('update_source') or p['source']) == source
                               and bool(p.get('include_beta', (p.get('asset') or {}).get('beta', False))) == beta]
                    catalogues[cache_key] = releases(source, beta, packages=related)
                elif resolver:
                    resolved = resolver(source, beta)
                    catalogues[cache_key] = resolved["releases"] if not resolved["manual"] else resolved.get("message") or None
                else:
                    catalogues[cache_key] = None
            except (StewardError, OSError, HTTPException, ValueError, KeyError) as error:
                catalogues[cache_key] = str(error) or "Publisher check failed."
        rows = catalogues[cache_key]
        if rows is None:
            result["reason"] = "Open the publisher and import its Forever ZIP to update."
            continue
        if isinstance(rows, str):
            result.update(state="Check unavailable", reason=rows)
            continue
        if not rows:
            result["reason"] = "No publisher ZIP was found for the selected channel."
            continue
        # AW-13: the publisher's project ID decides whether this address is still this addon. A different
        # project at the address, a redirect without a recorded matching ID, or a missing ID needs a choice.
        decision = package_decision(package, source, evidence(rows))
        if decision["state"] == "needs_choice":
            result.update(reason=decision["reason"], issue_kind="ambiguous_identity", identity=decision["code"])
            continue
        result["identity"] = decision["code"]
        if decision["state"] == "repaired":
            result["address"] = decision["address"]
        # AW-13: within the same project (decided above), a different publisher file/asset ID is a different
        # release even when its version string is unchanged (the publisher re-published that version). Only a
        # record without a known file ID (older, adopted, manual) still compares versions alone.
        known_id = installed.get("id") if installed.get("id") is not None else package.get("publisher_file_id")
        if CURSE_PROJECT.fullmatch(source):
            candidate = rows[0]
            if offered_row_refused(result, package, source, candidate, decision):
                continue
            unchanged = same_version(candidate["version"], package["version"])
            if not switched and candidate["id"] == known_id:
                result.update(state="Current", reason="Publisher file matches the installed release.")
            elif not switched and unchanged and known_id is None:
                result.update(state="Current", reason="Publisher reports the installed version.")
            else:
                before, after = version_order(package["version"]), version_order(candidate["version"])
                if not switched and not unchanged and before is not None and after is not None and after < before:
                    result.update(state="Current", reason="The selected publisher has no newer version.")
                elif not switched and unchanged:
                    result.update(state="Available", candidate=candidate, reason=REPUBLISHED)
                else:
                    result.update(state="Available", candidate=candidate, reason="Exact Forever publisher release available.")
            continue
        if not installed and not switched and package.get("archive_sha256"):
            originals = [row for row in rows if row.get("sha256") == package["archive_sha256"]]
            if len(originals) == 1:
                installed = originals[0]  # Exact publisher digest, never a title guess.
        # AW-10: a manually imported ZIP has no asset but records its public family pattern.
        recorded = recorded_family(package) if not installed and not switched else None
        if installed and not switched:
            # AW-10: the install path's family identity, so a renamed ZIP of the installed family
            # (`Spoken-v` -> `Spoken-Forever-v`) is its update even while the old name stays published.
            family_rows = [row for row in rows if same_family(row, installed)]
            if not family_rows:
                result.update(reason="The publisher changed its ZIP family. Choose the matching Forever package.",
                              issue_kind="ambiguous_identity")
                continue
            rows = family_rows
        elif recorded:
            # The same stem identity as a recorded asset: `Spoken-Forever-v4.zip` stays in
            # `spoken-v{version}.zip`, and a ZIP named after another owned folder never joins it.
            family_rows = [row for row in rows if in_family(row, recorded)]
            if not family_rows:
                result.update(reason="The publisher changed its ZIP family. Choose the matching Forever package.",
                              issue_kind="ambiguous_identity")
                continue
            rows = family_rows
        elif package.get("folders"):
            family_rows = [row for row in rows if matches_folders(row, package["folders"])]
            if not family_rows:
                result.update(reason="Choose this addon's publisher ZIP once to identify its release family.",
                              issue_kind="ambiguous_identity")
                continue
            # AW-10: separately released ZIPs can name different owned folders (a shipped shared
            # library, for example). Only one of them is this package's family; never pick by recency.
            if len({matched_folder(row, package["folders"]).casefold() for row in family_rows}) > 1:
                result.update(reason="Several separately released ZIPs match different folders of this addon. "
                                     "Choose its publisher ZIP once to identify its release family.",
                              issue_kind="ambiguous_identity")
                continue
            # A ZIP named after a shipped folder that is not this package's own (a separately released
            # shared library, say) is never its update, even as the only match in the catalogue.
            own = own_folder(package)
            if not own or matched_folder(family_rows[0], package["folders"]).casefold() != own.casefold():
                result.update(reason="This addon's own release family was not found; a ZIP named after one of its "
                                     "shipped folders is a separate package. Choose its publisher ZIP once to identify "
                                     "its release family.", issue_kind="ambiguous_identity")
                continue
            rows = family_rows
        # APP-I1: GitHub lists releases by creation date, not by version, so a maintenance release cut
        # after a higher one comes first. Every verdict below reads the first row as the newest. The rank
        # gate only refuses: when another row of this family and channel ranks higher than the first in
        # any part (`release_rank`), or the first has no rank while another row has one, the newest is
        # not known, so the user chooses. A later row with no rank (`nightly-9999`) proves nothing.
        # Known limits: the same numbers with another suffix rank equal (`[v2.1.0-beta1, v2.1.0]` with the
        # beta created last still reads Current); a family whose flavours use different numbers in one
        # list (`v2.0.0-forever`, `v3.0.0-classic`) always needs a choice; tags with a different number of
        # `+` parts are not compared; a higher release with no uploaded ZIP is not seen.
        first = release_rank(rows[0]["version"])
        ranked = [(row["version"], rank) for row in rows[1:] if (rank := release_rank(row["version"])) is not None]
        if first is None and ranked:
            result.update(reason=f"The publisher's newest release ({rows[0]['version']}) has no version number to "
                                 f"compare with its other releases ({max(ranked, key=lambda pair: pair[1])[0]}). "
                                 "Choose the release to install.", issue_kind="ambiguous_identity")
            continue
        higher = [(version, rank) for version, rank in ranked if first is not None and ranks_above(rank, first)]
        if higher:
            result.update(reason=f"The publisher's newest release ({rows[0]['version']}) is not its highest version "
                                 f"({max(higher, key=lambda pair: pair[1])[0]}). Choose the release to install.",
                          issue_kind="ambiguous_identity")
            continue
        if offered_row_refused(result, package, source, rows[0], decision):
            continue
        latest = rows[0]["version"]
        parts = latest.rsplit("/", 1)[-1].split("+")
        versions = {version_identity(value) for value in package.get("module_versions", {}).values()}
        if (not switched and not installed and len(parts) > 1
                and all(re.fullmatch(r"v?\d+(?:\.\d+){1,3}", part) for part in parts)
                and {version_identity(part) for part in parts} <= versions):
            result.update(state="Current", reason="Installed module metadata reports this bundle's versions; files were adopted unchanged.")
            continue
        if not switched and not installed and version_identity(package["version"]) == version_identity(latest):
            result.update(state="Current", reason="Installed metadata reports this release version; files were adopted unchanged.")
            continue
        matches = [row for row in rows if row["version"] == latest]
        if installed and not switched:
            family = [row for row in matches if same_family(row, installed)]
            # One release shipping both the old and the renamed ZIP keeps the installed name.
            exact = [row for row in family if asset_family(row) == asset_family(installed)]
            if family:
                matches = exact if len(exact) == 1 else family
            else:
                result.update(reason="This release changed its ZIP family. Choose the matching Forever package.",
                              issue_kind="ambiguous_identity")
                continue
        elif recorded:
            # Rows are already this family's; one release shipping both names keeps the recorded one.
            exact = [row for row in matches if asset_family(row) == recorded]
            matches = exact if len(exact) == 1 else matches
        if len(matches) > 1:
            forever = [row for row in matches if "forever" in row["name"].casefold() or "camelot" in row["name"].casefold()]
            if len(forever) == 1:
                matches = forever
        if len(matches) != 1:
            result.update(reason="This release has several ZIPs. Choose the Forever package once.",
                          issue_kind="ambiguous_identity")
            continue
        candidate = matches[0]
        if offered_row_refused(result, package, source, candidate, decision):
            continue
        if not switched and (candidate["id"] == installed.get("id") or
                             (not installed and package["version"].lstrip("v") == latest.lstrip("v"))):
            result.update(state="Current", reason="No newer release was found at the selected publisher.")
            continue
        before, after = version_order(package["version"]), version_order(latest)
        # The installed family's own asset ID is known here (recorded, or the exact publisher digest), so a
        # new ID at the same version is that version re-published, never the installed release.
        republished = (not switched and installed.get("id") is not None and candidate["id"] != installed["id"]
                       and same_version(latest, package["version"]))
        if not switched and not republished and before is not None and after is not None and after <= before:
            result.update(state="Current", reason="The selected publisher has no newer version.")
            continue
        if candidate.get('download_blocker'):
            result.update(reason=candidate['download_blocker'], issue_kind="incompatible_artifact")
            continue
        result.update(state="Available", candidate=candidate,
                      reason="Switch publisher on update; settings kept" if switched
                      else REPUBLISHED if republished else "Publisher release available")
    for result in results.values():
        # AW-07: `issue_kind` names why no exact candidate was chosen. Without a more specific cause
        # (an unconfirmed package identity or an unsupported file) it is a publisher step.
        if result["state"] == "Choose manually":
            result.setdefault("issue_kind", "publisher_interaction")
        else:
            result.pop("issue_kind", None)
    return results
