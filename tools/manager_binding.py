"""Bind a native manager operation to existing ownership and one audited release."""

from contextlib import closing
import sqlite3

from check_updates import get_json, github_repo
from live_preflight import _unlinked
from publisher_sources import canonical, effective


def bind(database, record, job, check):
    _unlinked(database)
    if not database.is_file() or any(database.with_name(database.name + s).exists()
                                    for s in ("-wal", "-shm", "-journal")):
        raise ValueError("Close instawow before preparing its exact ownership snapshot.")
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA trusted_schema=OFF")
        matches = [dict(row) for row in db.execute("SELECT * FROM pkg")
                   if (canonical(row["url"]) or "").casefold() == (canonical(record["source_url"]) or "!").casefold()]
        if len(matches) != 1:
            raise ValueError("Installed publisher does not identify exactly one manager package.")
        old = matches[0]
        identity = old["source"], old["id"]
        folders = sorted(r[0] for r in db.execute(
            "SELECT name FROM pkg_folder WHERE pkg_source=? AND pkg_id=?", identity))
        options = dict(db.execute("SELECT * FROM pkg_options WHERE pkg_source=? AND pkg_id=?", identity).fetchone())
        deps = sorted(r[0] for r in db.execute("SELECT id FROM pkg_dep WHERE pkg_source=? AND pkg_id=?", identity))
    if (old["version"] != record["version"] or folders != sorted(record["folders"])
            or old["source"] not in {"github", "curse"} or options["any_flavour"] or options["any_release_type"]):
        raise ValueError("Manager version, options or folders disagree with the installed record.")
    selected = effective(record)
    source = canonical(selected["source_url"])
    switched = bool(selected.get("source_changed"))
    provider = "github" if job["provider"] == "GitHub" else "curseforge"
    if job["provider"] == "GitHub":
        repo = github_repo(source)
        # AW-13: the observed side is the live repository ID the reviewed check saw at this address, carried by
        # the job; the manager database's stored ID is only ever the recorded side below.
        live = job.get("project_id")
        if type(live) is not int or live <= 0:
            raise ValueError("The reviewed job does not carry the repository's live numeric ID. Check for updates again.")
        if not switched:
            observed = {"provider": provider, "url": source, "project_id": live}
        else:
            # The publisher's own answer for the chosen address, including where a rename moved it.
            value = get_json(f"https://api.github.com/repos/{repo}")
            observed = {"provider": provider, "url": canonical(value.get("html_url")) if isinstance(value, dict) else None,
                        "project_id": value.get("id") if isinstance(value, dict) else None}
        target = {"source": "github", "slug": repo.lower(), "url": source,
                  "download_url": f"https://api.github.com/repos/{repo}/releases/assets/{job['file_id']}"}
    else:
        observed = {"provider": provider, "url": job["file_page"], "project_id": job.get("project_id")}
        target = {"source": "curse", "slug": source.rsplit("/", 1)[-1],
                  "url": source, "download_url": job["file_page"] + "/download"}
    # AW-13: the manager's package is the recorded project (its numeric ID at its own address). A different
    # project ID moves ownership only through an explicitly saved publisher switch; a redirect, a name or
    # a missing ID never does.
    from portable_steward.publishers import resolve_identity
    recorded = ({"provider": provider, "project_id": int(old["id"]), "url": canonical(old["url"]), "aliases": []}
                if old["source"] == {"github": "github", "curseforge": "curse"}[provider] and str(old["id"]).isdigit()
                and canonical(old["url"]) else None)
    if provider == "github" and not switched and recorded is None:
        raise ValueError("The manager's package has no numeric repository ID to compare with the publisher's.")
    decision = resolve_identity(recorded, source, observed | {"conflict": False}, chosen=switched)
    if decision["state"] == "needs_choice" or not decision["identity"]:
        raise ValueError(decision["reason"] or "The selected publisher needs its numeric project identity.")
    if provider == "github" and switched and observed["project_id"] != job["project_id"]:
        raise ValueError("The chosen repository's ID changed since the reviewed check. Check for updates again.")
    target["id"] = str(decision["identity"]["project_id"])
    if decision["state"] == "repaired":
        target["url"] = decision["address"]
    migrating = identity != (target["source"], target["id"])
    if deps and migrating:
        raise ValueError("This publisher switch needs an exact mapping for its manager dependencies.")
    # date_published is metadata, never compatibility or installation evidence.
    published = check.get("publisher_published_at") or check.get("channels", {}).get("stable", {}).get("published_at")
    target.update(name=old["name"], description=old["description"], version=job["version"],
                  date_published=published or check["checked_at_utc"], changelog_url=job["file_page"])
    return {"old": old, "new": target, "version_pinned": bool(options["version_eq"]),
            "dependencies": deps, "migration": migrating,
            "date_basis": "publisher" if published else "publisher_check_observation"}
