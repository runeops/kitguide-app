"""Check official publisher release metadata for the recorded Forever packages."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.client import HTTPException
import json
from pathlib import Path
import re
import tempfile
from urllib.error import HTTPError
from urllib.parse import quote, unquote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from harness_state import REPORTS, ROOT, file_lock, read_json, sha256_file, write_json_atomic
from launch_brief import recorded_install
from publisher_sources import effective, source_url


LOCK = REPORTS / "addon-lock.json"
WATCH = REPORTS / "update-watch.json"
INTERFACE = 16001
# APP-I2: the release-list bounds of the native update check (`portable_steward.publishers`
# RELEASE_PAGE_SIZE / RELEASE_PAGES, APP-I1): GitHub lists releases by creation date, so a higher
# version can sit on any later page. Every page is read until a short one; a full last allowed page
# leaves that repository without a verdict.
PAGE_SIZE, PAGES = 100, 5
TOO_MANY_RELEASES = ("GitHub lists more releases than can be checked automatically "
                     f"({PAGE_SIZE * PAGES} or more). Check this addon's publisher page.")
VERSION = r"\d+(?:\.\d+)*(?:-(?:[a-z]|beta(?:\.?\d+)?|\d+))?"
GITHUB_ASSETS = {
    "itemrack-universal": "ItemRack-universal-{v}.zip",
    "dbm-core": "DBM-Core-{tag}.zip",
    "dbm-dungeons": "DBM-Dungeons-{tag}.zip",
    "dialogueui": "DialogueUI-{v}.zip",
    "ellesmereui": "EllesmereUI-{tag}.zip",
    "spoken": "Spoken-{v}.zip",
    "spoken-audio-bosses": "SpokenBossesAudio-{v}.zip",
    "spoken-audio-places": "SpokenPlacesAudio-{v}.zip",
    "spoken-audio-readables": "SpokenReadablesAudio-{v}.zip",
    "spoken-audio-quests-all": "SpokenQuestsAudioAll-{v}.zip",
    "total-rp-3": "totalRP3-{v}.zip",
    "healbot": "HealBot_{v}.zip",
    "questie": "Questie-{bundle}.zip",
    "openmap": "OpenMap-{tag}-forever.zip",
    "bugsack": "BugSack-{tag}.zip",
    "narcissus": "Narcissus-{v}.zip",
    "loot-triage": "LootTriage-{v}.zip",
    "manners": "Manners-{tag}.zip",
    "polestar": "Polestar-{v}.zip",
    "node-sight": "NodeSight-{v}.zip",
    "full-mana-forever": "FullManaForever-{v}.zip",
}
# These approved publisher package families target Forever. Audit the candidate's
# TOC before staging it for a particular build.
FOREVER_FAMILIES = {"polestar", "node-sight", "loot-triage", "spoken", "narcissus"}
GITHUB_HOSTS = {"api.github.com", "github.com", "release-assets.githubusercontent.com",
                "objects.githubusercontent.com"}


class GitHubRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlsplit(newurl).scheme != "https" or urlsplit(newurl).hostname not in GITHUB_HOSTS:
            raise ValueError("GitHub redirected outside its release hosts")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def get_json(url):
    if urlsplit(url).scheme != "https" or urlsplit(url).hostname not in GITHUB_HOSTS:
        raise ValueError("Unapproved GitHub metadata URL")
    request = Request(url, headers={"User-Agent": "Forever-Addon-Steward/1.0",
                                    "Accept": "application/vnd.github+json"})
    with build_opener(GitHubRedirects()).open(request, timeout=8) as response:
        raw = response.read(2_000_001)
    if len(raw) > 2_000_000:
        raise ValueError("Publisher metadata exceeds the response limit")
    return json.loads(raw)


def github_repo(url):
    match = re.match(r"^https://github\.com/([\w.-]+/[\w.-]+)(?:/|$)", url or "")
    return match[1].removesuffix(".git") if match else None


def version_key(value):
    if not isinstance(value, str):
        return None
    if value.startswith("bundle/"):
        parts = value.removeprefix("bundle/").split("+")
        keys = [version_key(part) for part in parts]
        return tuple(keys) if len(keys) == 2 and all(keys) else None
    match = re.fullmatch(rf"[vr]?({VERSION})(?:-forever|-release)?", value, re.I)
    if not match:
        return None
    number, _, suffix = match[1].lower().partition("-")
    beta = re.fullmatch(r"beta\.?(\d*)", suffix)
    label, index = ("beta", int(beta[1] or 0)) if beta else (suffix, 0)
    return (tuple(map(int, number.split("."))), (2, int(suffix)) if suffix.isdigit()
            else (0, label, index) if suffix else (1, ""))


def publisher_version_key(package, value):
    # Peterodox used -b for later revisions in these exact releases:
    # DialogueUI 1.0.7-b (5 Nov after 4 Nov) and Narcissus 1.8.7-b
    # (2 Nov after 24 Oct). Do not treat these as beta prereleases.
    revisions = {("dialogueui", "v1.0.7-b"): (1, 0, 7),
                 ("narcissus", "v1.8.7-b"): (1, 8, 7)}
    if (package["key"], value) in revisions:
        return (revisions[package["key"], value], (2, 1))
    return version_key(value)


def asset_for(package, release):
    tag = release["tag_name"]
    stem = tag.rsplit("/", 1)[-1]
    if package["key"] in GITHUB_ASSETS and tag.startswith("bundle/") != (package["key"] == "questie"):
        return [], None
    if package["key"] == "spoken" and not tag.startswith("spoken/"):
        return [], None
    template = GITHUB_ASSETS.get(package["key"])
    if not template:
        installed = package.get("workflow_asset")
        if not installed or not installed.get("name") or not installed.get("version"):
            return [], None
        from portable_steward.publishers import asset_family
        family = asset_family(installed)
        return [asset for asset in release["assets"] if asset.get("state") == "uploaded"
                and asset_family({"name": asset["name"], "version": tag}) == family], tag
    wanted = template.format(v=stem.removeprefix("v"), tag=tag, bundle=stem)
    matches = [asset for asset in release["assets"]
               if asset.get("name", "").lower() == wanted.lower() and asset.get("state") == "uploaded"]
    return matches, tag if package["key"] == "questie" else stem


def asset_url(repo, tag, asset):
    url = asset.get("browser_download_url", "")
    parsed = urlsplit(url)
    owner, name, exact_path = (unquote(parsed.path).lstrip("/").split("/", 2) + [""] * 3)[:3]
    if (parsed.scheme != "https" or parsed.netloc != "github.com" or parsed.query or parsed.fragment
            or f"{owner}/{name}".casefold() != repo.casefold()
            or exact_path != f"releases/download/{tag}/{asset['name']}"):
        raise ValueError("GitHub asset URL does not bind to the exact repository, tag and filename")
    return url


def github_channels(repo, package, releases):
    channels = {}
    for channel, prerelease in (("stable", False), ("beta", True)):
        matches = []
        for release in releases:
            if release.get("draft") or release.get("prerelease") is not prerelease:
                continue
            assets, version = asset_for(package, release)
            published = release.get("published_at")
            if len(assets) == 1 and isinstance(published, str) and published:
                matches.append((published, release, assets[0], version))
        if not matches:
            continue
        highest = max(match[0] for match in matches)
        best = [match for match in matches if match[0] == highest]
        if len(best) != 1:
            continue
        _, release, asset, version = best[0]
        tag = release["tag_name"]
        asset_url(repo, tag, asset)
        notes = release.get("body")
        channels[channel] = {"version": version, "file_id": asset["id"],
                             "url": f"https://github.com/{repo}/releases/tag/{quote(tag, safe='')}",
                             "release_tag": tag,
                             "notes": notes[:12000] if isinstance(notes, str) else "",
                             "published_at": release.get("published_at"),
                             "compatibility": "Compare release metadata and audit the exact archive for Forever."}
    return channels


def github_coverage(repo, package, releases):
    installed = publisher_version_key(package, package["version"])
    if installed is None:
        raise ValueError("Installed version format needs review")
    found = []
    for release in releases:
        if (not isinstance(release, dict) or not isinstance(release.get("tag_name"), str)
                or not isinstance(release.get("assets"), list) or any(
                    not isinstance(asset, dict) or not isinstance(asset.get("name"), str)
                    for asset in release["assets"]
                )):
            raise ValueError("Malformed GitHub release or asset metadata")
        if release.get("draft") or (release.get("prerelease") and release["tag_name"] != package["version"]):
            continue
        assets, version = asset_for(package, release)
        rank = publisher_version_key(package, version)
        if assets and rank is not None:
            found.append((rank, release, assets, version))
    if not found:
        raise ValueError("No exact package asset in the bounded release window")
    highest = max(item[0] for item in found)
    matches = [item for item in found if item[0] == highest]
    if len(matches) != 1 or len(matches[0][2]) != 1:
        raise ValueError("Highest package version does not identify one exact release asset")
    ranked, release, (asset,), version = matches[0]
    tag = release["tag_name"]
    url = asset_url(repo, tag, asset)
    digest = asset.get("digest")
    row = {"available_version": version, "available_file_id": asset["id"],
           "publisher_file_url": f"https://github.com/{repo}/releases/tag/{quote(tag, safe='')}",
           "asset_url": url, "asset_name": asset["name"], "release_tag": tag,
           "publisher_sha256": digest.removeprefix("sha256:") if isinstance(digest, str) else None,
           "publisher_release_type": "prerelease" if release.get("prerelease") else "release",
           "publisher_published_at": release.get("published_at"),
           "changelog_notes": (release.get("body") or "")[:12000]}
    if ranked < installed:
        raise ValueError("Latest matching GitHub asset is older than the recorded install")
    if ranked == installed:
        if not package.get("source_changed") and github_repo(package["source_url"]) and package.get("file_id") not in (None, asset["id"]):
            return row | {"status": "unresolved", "reason": "Same version has a different GitHub asset ID"}
        if not package.get("source_changed") and row["publisher_sha256"] and package.get("archive_sha256") and (
            row["publisher_sha256"] != package["archive_sha256"]
        ):
            return row | {"status": "unresolved", "reason": "Same version has a different publisher archive digest"}
        return row | {"status": "checked", "reason": "Same version in the bounded publisher window"}

    if asset["name"].lower().endswith("-forever.zip") or package["key"] in FOREVER_FAMILIES or package.get("workflow_asset"):
        return row | {"status": "newer_candidate", "publisher_flavor": "Forever",
                      "reason": "Exact Forever package family. Candidate TOC audit is pending"}
    manifests = [a for a in release["assets"] if a.get("name") == "release.json"]
    if len(manifests) == 1:
        metadata = get_json(asset_url(repo, tag, manifests[0]))
        for entry in metadata.get("releases", []):
            if entry.get("filename") == asset["name"] and any(
                item.get("flavor") == "forever" and item.get("interface") == INTERFACE
                for item in entry.get("metadata", [])
            ):
                return row | {"status": "newer_candidate", "publisher_flavor": "Forever",
                              "publisher_game_version": "1.60.1",
                              "reason": "Publisher manifest binds the exact ZIP to interface 16001"}
    return row | {"status": "unresolved",
                  "reason": "Newer exact asset found, but Forever support needs publisher or TOC evidence"}


def firefox_coverage(queue):
    """CurseForge rows for the harness check, through the desktop engine's publisher runner.

    AW-CF-S0: the former Node catalogue runner is not part of this tree.
    The same job shape runs on `publisher_browser` in one isolated Firefox session for the whole queue
    (closed when this returns), with its challenge detection and bounded shutdown.
    """
    if not queue:
        return {}
    from addon_files import StewardError
    from portable_steward.publisher_browser import PublisherSession, detect
    try:
        firefox = next((browser["name"] for browser in detect() if browser["family"] == "firefox"), None)
        if not firefox:
            return {item["key"]: {"reason": "Firefox for the publisher check is not installed"} for item in queue}
        rows = {}
        with tempfile.TemporaryDirectory(prefix="forever-update-check-") as temporary, \
                PublisherSession(Path(temporary), firefox) as session:
            for start in range(0, len(queue), 60):
                rows.update(session.run(queue[start:start + 60]))
        return rows
    except (OSError, ValueError, StewardError) as error:
        return {item["key"]: {"reason": f"Firefox metadata session failed ({type(error).__name__})"} for item in queue}


def recorded_identity(package):
    """AW-13: a lock record's persisted provider identity for its own (unswitched) address, else None."""
    return package.get("provider_identity") if not package.get("source_changed") else None


def switched_identity(package):
    """AW-13: the persisted provider identity of a lock record whose publisher the user switched, else None."""
    return package.get("provider_identity") if package.get("source_changed") else None


def switch_decision(package, source, observed):
    """AW-13: a recorded identity is replaced only by a project ID the switched-to publisher reports; else held."""
    from portable_steward.publishers import resolve_identity
    decision = resolve_identity(switched_identity(package), source, observed, chosen=True)
    if decision["state"] == "needs_choice":
        raise ValueError(decision["reason"] or "The new publisher's project ID was not confirmed")
    return decision


def curseforge_coverage(package, source, result):
    if result.get("reason"):
        raise ValueError(result["reason"])
    file_id, filename = result["file_id"], result["file_name"]
    project_id = result.get("project_id")
    # AW-13: the shared identity rule decides whether the project at this address is the recorded one.
    from portable_steward.publishers import resolve_identity
    recorded = recorded_identity(package)
    if recorded is None and type(package.get("project_id")) is int:
        # An older lock row (or the saved publisher choice) records the CurseForge project ID of this exact address.
        recorded = {"provider": "curseforge", "project_id": package["project_id"], "url": source, "aliases": []}
    observed = {"provider": "curseforge", "url": result.get("url"), "project_id": project_id, "conflict": False}
    decision = resolve_identity(recorded, source, observed)
    if decision["state"] != "same":
        raise ValueError(decision["reason"] or "The publisher project needs an explicit choice")
    if switched_identity(package):
        switch_decision(package, source, observed)
    if (type(project_id) is not int or project_id <= 0
            or result["url"] != f"{source}/files/{file_id}"
            or result.get("flavour") != "Forever" or result.get("game_version") != "1.60.1"
            or result.get("release_type") != "release" or not isinstance(file_id, int)):
        raise ValueError("Firefox evidence failed the exact CurseForge file gate")
    installed_id = None if package.get("source_changed") else package.get("file_id")
    row = {"available_file_id": file_id, "publisher_project_id": project_id, "publisher_file_url": result["url"], "asset_name": filename,
           "publisher_flavor": "Forever", "publisher_game_version": "1.60.1", "publisher_release_type": "release"}
    row["changelog_notes"] = result.get("notes", "")[:12000]
    beta = result.get("beta")
    if (isinstance(beta, dict) and type(beta.get("file_id")) is int and beta["file_id"] > 0
            and beta.get("project_id") == project_id and beta.get("release_type") == "beta"
            and beta.get("flavour") == "Forever" and beta.get("game_version") == "1.60.1"
            and beta.get("url") == f"{source}/files/{beta['file_id']}"
            and isinstance(beta.get("file_name"), str)):
        row["channels"] = {
            "stable": {"version": filename, "file_id": file_id, "url": result["url"],
                       "notes": result.get("notes", ""), "compatibility": "Publisher lists Forever 1.60.1."},
            "beta": {"version": beta["file_name"], "file_id": beta["file_id"], "url": beta["url"],
                     "notes": beta.get("notes", ""), "compatibility": "Publisher lists Forever 1.60.1."},
        }
    if file_id == installed_id:
        return row | {"available_version": package["version"], "status": "checked",
                      "reason": "Publisher's latest stable Forever file ID matches the installed record"}
    versions = re.findall(rf"(?<![.\d])(?:v|r)?({VERSION})(?![a-z.\d])", filename.removesuffix(".zip"), re.I)
    installed_version = version_key(package["version"])
    if len(versions) != 1 or installed_version is None or not version_key(versions[0]):
        return row | {"status": "unresolved", "reason": "Exact publisher file found. Version comparison needs review"}
    version = versions[0]
    if version_key(version) == installed_version:
        if package.get("source_changed") or installed_id is None:
            return row | {"available_version": version, "status": "checked",
                          "reason": "Selected publisher lists the installed version; no newer release."}
        return row | {"available_version": version, "status": "unresolved",
                      "reason": "Same version has a different CurseForge file ID"}
    if version_key(version) < installed_version:
        return row | {"available_version": version, "status": "unresolved",
                      "reason": "Publisher file differs but does not establish a newer version"}
    return row | {"available_version": version, "status": "newer_candidate",
                  "reason": "Exact stable Forever 1.60.1 file observed in Firefox"}


def poll(packages):
    packages = [effective(package) for package in packages]
    stamp = datetime.now(timezone.utc).isoformat()
    repos = {p["key"]: github_repo(p["source_url"]) or github_repo(p.get("official_alternative_candidate"))
             for p in packages}
    curseforge = [p for p in packages if re.fullmatch(
        r"https://www\.curseforge\.com/wow/addons/[a-z0-9-]+", p["source_url"]
    )]
    # AW-13: jobs only observe the project ID at each address; `curseforge_coverage` decides with it.
    queue = [{"key": p["key"], "slug": p["source_url"].rsplit("/", 1)[1], "project_id": None}
             for p in curseforge]
    unique = sorted({repo for repo in repos.values() if repo}, key=str.lower)

    def catalogue(repo):
        # APP-I2: the complete release list, or a reason that repository has no verdict. Unreadable answers
        # (too deeply nested JSON, a torn HTTP response, a page that is not a list) are per repository too:
        # they never abort the check of every other addon.
        rows = []
        try:
            for page in range(1, PAGES + 1):
                value = get_json(f"https://api.github.com/repos/{repo}/releases?per_page={PAGE_SIZE}&page={page}")
                if not isinstance(value, list):
                    return "GitHub returned an unexpected release list"
                rows.extend(value)
                if len(value) < PAGE_SIZE:
                    return rows
            return TOO_MANY_RELEASES
        except (OSError, ValueError, HTTPException, RecursionError) as error:
            return f"GitHub catalogue unavailable ({error.code if isinstance(error, HTTPError) else type(error).__name__})"

    # AW-13: every GitHub row that can become a candidate carries the repository's live numeric ID. A
    # recorded identity is checked against it; a switched one needs it before it may be replaced; an older
    # record without one still needs it, because a stored ID is never the observed side of the decision.
    verified = sorted({repos[p["key"]] for p in packages if repos[p["key"]] and github_repo(p["source_url"])},
                      key=str.lower)

    def repository(repo):
        try:
            value = get_json(f"https://api.github.com/repos/{repo}")
            return {"provider": "github", "url": value.get("html_url"), "project_id": value.get("id"), "conflict": False}
        except (OSError, ValueError, AttributeError, HTTPException, RecursionError) as error:
            return f"GitHub repository identity unavailable ({error.code if isinstance(error, HTTPError) else type(error).__name__})"

    with ThreadPoolExecutor(max_workers=5) as pool:
        firefox = pool.submit(firefox_coverage, queue)
        catalogues = dict(zip(unique, pool.map(catalogue, unique)))
        projects = dict(zip(verified, pool.map(repository, verified)))
        cf_results = firefox.result()

    def check(package):
        key, source = package["key"], package["source_url"]
        repo = repos[key]
        row = {"key": key, "installed_version": package["version"], "installed_file_id": package.get("file_id"),
               "manager": package.get("managed_by"), "source_url": source,
               "source_changed": package.get("source_changed", False),
               "status": "unresolved", "reason": "No exact approved source route"}
        try:
            if repo:
                try:
                    releases = catalogues[repo]
                    if not isinstance(releases, list):
                        raise ValueError(releases)
                    observed = projects.get(repo) if github_repo(source) else None
                    if github_repo(source) and recorded_identity(package):
                        # AW-13: the shared identity rule; a different project, a missing ID or a moved
                        # repository holds the check here (repair a move in Kitguide's native workflow).
                        if not isinstance(observed, dict):
                            raise ValueError(observed or "GitHub repository identity unavailable")
                        from portable_steward.publishers import resolve_identity
                        decision = resolve_identity(recorded_identity(package), f"https://github.com/{repo}", observed)
                        if decision["state"] != "same":
                            raise ValueError(decision["reason"] or "The repository moved; review it in Kitguide")
                    elif github_repo(source) and switched_identity(package):
                        if not isinstance(observed, dict):
                            raise ValueError(observed or "GitHub repository identity unavailable")
                        switch_decision(package, f"https://github.com/{repo}", observed)
                    elif github_repo(source):
                        # No persisted identity: the live ID at this exact address is still required; a
                        # missing, malformed or redirected answer holds the check.
                        if not isinstance(observed, dict):
                            raise ValueError(observed or "GitHub repository identity unavailable")
                        from portable_steward.publishers import resolve_identity
                        decision = resolve_identity(None, f"https://github.com/{repo}", observed)
                        if decision["state"] != "same" or not decision["identity"]:
                            raise ValueError(decision["reason"] or "GitHub did not confirm this repository's numeric ID")
                    github = github_coverage(repo, package, releases)
                    if isinstance(observed, dict) and type(observed.get("project_id")) is int:
                        github["publisher_project_id"] = observed["project_id"]
                    if github_repo(source):
                        try:
                            row["channels"] = github_channels(repo, package, releases)
                        except (KeyError, TypeError, ValueError):
                            pass  # Channel browsing never changes the stable decision.
                        return row | {"provider": "github", "catalogue_url": f"https://github.com/{repo}/releases"} | github
                    row["github_alternative"] = {"catalogue_url": f"https://github.com/{repo}/releases", **github}
                except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
                    reason = str(error) if type(error) is ValueError else f"GitHub metadata failed ({type(error).__name__})"
                    if github_repo(source):
                        return row | {"provider": "github", "reason": reason}
                    row["github_alternative"] = {"status": "unresolved", "reason": reason}
            if key in cf_results:
                row["provider"] = "curseforge_firefox"
                return row | curseforge_coverage(package, source, cf_results[key])
            return row
        except (ValueError, KeyError, TypeError) as error:
            return row | {"reason": str(error) if type(error) is ValueError else "Invalid publisher evidence"}

    with ThreadPoolExecutor(max_workers=4) as pool:
        rows = list(pool.map(check, packages))
    # Releases read per repository at most; a repository that fills every page has no verdict.
    return {"checked_at_utc": stamp, "github_release_window": PAGE_SIZE * PAGES,
            "rows": [row | {"checked_at_utc": stamp} for row in rows]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--record", action="store_true", help="Publish the check to reports/update-watch.json")
    parser.add_argument("--addon", help="Refresh one installed package without spending requests on unrelated publishers")
    args = parser.parse_args()
    from project_store import binding, project
    if args.record and binding(ROOT):
        from steward_gui import shared_desktop
        shared_desktop(ROOT).request("check", {})
        project(ROOT)
        print(json.dumps(read_json(WATCH).get("poll", {}), indent=2))
        return 0
    snapshot = sha256_file(LOCK)
    packages = [p for p in read_json(LOCK)["packages"] if recorded_install(p)]
    selected = [p for p in packages if p["key"] == args.addon] if args.addon else packages
    if args.addon and len(selected) != 1:
        parser.error("--addon must name one recorded installed package")
    result = poll(selected) | {"installed_lock_sha256": snapshot}
    if args.record:
        with file_lock(REPORTS / "harness-writer.lock"):
            if sha256_file(LOCK) != snapshot:
                raise RuntimeError("Installed lock changed during the catalogue check. Run again.")
            watch = read_json(WATCH)
            if args.addon:
                old = {row["key"]: row for row in watch.get("poll", {}).get("rows", [])
                       if isinstance(row, dict) and isinstance(row.get("key"), str)}
                fresh = result["rows"][0]
                old[args.addon] = fresh
                result["rows"] = [old[p["key"]] for p in packages if p["key"] in old
                                  and (old[p["key"]]["installed_version"] == p["version"]
                                       and old[p["key"]]["source_url"] == source_url(p)
                                       and old[p["key"]].get("installed_file_id") == p.get("file_id"))]
                result["scope"] = "one_addon_refresh"
            if watch.get("poll", {}).get("checked_at_utc", "") < result["checked_at_utc"]:
                write_json_atomic(WATCH, watch | {"poll": result})
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
