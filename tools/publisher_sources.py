"""Explicit publisher preferences, separate from installed package ownership."""

from datetime import datetime, timezone
import re

from harness_state import file_lock, read_json, sha256_file, write_json_atomic


def canonical(url):
    if not isinstance(url, str):
        return None
    match = re.fullmatch(r"https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)(?:/[^?#\s]*)?", url)
    if match:
        return "https://github.com/" + match[1].removesuffix(".git")
    return url if re.fullmatch(r"https://www\.curseforge\.com/wow/addons/[a-z0-9-]+", url) else None


def source_url(package):
    return package.get("update_source", {}).get("url") or package.get("source_url")


def source_changed(package):
    return canonical(source_url(package)) != canonical(package.get("source_url"))


def effective(package):
    choice = package.get("update_source") or {}
    result = dict(package, source_url=source_url(package))
    result["installed_source_url"] = package.get("source_url")
    result["source_changed"] = source_changed(package)
    if choice.get("provider") == "CurseForge":
        result["project_id"] = choice.get("project_id")
    return result


def choices(package, definition):
    """Only existing package-to-publisher mappings; no guessed sibling projects."""
    candidates = [(package.get("source_url"), package.get("project_id")),
                  (definition.get("source_url"), definition.get("curseforge_project_id")),
                  (package.get("official_alternative_candidate"), None)]
    found = {}
    for url, project_id in candidates:
        url = canonical(url)
        if not url:
            continue
        provider = "GitHub" if url.startswith("https://github.com/") else "CurseForge"
        if provider == "CurseForge" and (type(project_id) is not int or project_id <= 0):
            continue
        found[url] = {"url": url, "provider": provider, "project_id": project_id if provider == "CurseForge" else None}
    return list(found.values())


def save(root, key, url):
    """Caller holds the GUI job lock. No publisher request or game write occurs."""
    with file_lock(root / "reports/harness-writer.lock"):
        path = root / "reports/addon-lock.json"
        lock = read_json(path)
        before = sha256_file(path)
        packages = [p for p in lock["packages"] if p.get("key") == key]
        if len(packages) != 1:
            raise ValueError("Choose one installed addon from this collection.")
        package = packages[0]
        definitions = read_json(root / "config/addon-plan.json").get("addons", [])
        definition = next((p for p in definitions if p.get("key") == key), {})
        available = [item for item in choices(package, definition) if item["url"] == url]
        if len(available) != 1:
            raise ValueError("Choose one of this addon's mapped GitHub or CurseForge sources.")
        if canonical(source_url(package)) == url:
            return False
        package["update_source"] = available[0] | {"selected_at": datetime.now(timezone.utc).isoformat(), "selected_by": "user"}
        write_json_atomic(path, lock)
        # Only this lookup preference changed. Other packages' publisher checks
        # still bind to the exact same installed versions, IDs and sources.
        watch_path = root / "reports/update-watch.json"
        if watch_path.is_file():
            watch = read_json(watch_path)
            if watch.get("poll", {}).get("installed_lock_sha256") == before:
                watch["poll"]["installed_lock_sha256"] = sha256_file(path)
                write_json_atomic(watch_path, watch)
        return True
