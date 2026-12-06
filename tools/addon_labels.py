"""Display-only names and module grouping; never changes folder identities."""
import re


def display_name(value, fallback="Addon"):
    value = str(value or fallback)
    value = re.sub(r"\|[cC][0-9a-fA-F]{8}|\|[rR]", "", value)
    value = re.sub(r"\|[TA].*?\|[ta]", "", value)
    value = re.sub(r"\|H[^|]*\|h(.*?)\|h", r"\1", value)
    value = re.sub(r"[\x00-\x1f]", "", value)
    value = re.sub(r"^<([^>]+)>\s*", r"\1 — ", value)
    return re.sub(r"\s+", " ", value).strip(" -—")[:160] or fallback


def group_modules(rows):
    """Use exact publisher identities, manager bundles or declared parent metadata, never name prefixes."""
    grouped = {}
    for row in rows:
        key = row.get("package_identity") or "folder:" + row["folder"].casefold()
        grouped.setdefault(key, []).append(row)
    result = []
    for key, modules in grouped.items():
        modules = sorted(modules, key=lambda m: (len(m["folder"]), m["folder"].casefold()))
        primary = next((m for m in modules if not m.get("load_on_demand") and not m.get("required")), modules[0])
        name = primary.get("publisher_name") or primary["name"]
        if len(modules) > 1:
            prefixes = {m["name"].split(" — ")[0] for m in modules}
            if len(prefixes) == 1:
                name = prefixes.pop()
        result.append({"id": key, "name": display_name(name), "primary": primary["folder"],
                       "modules": modules, "evidence": primary.get("group_evidence", "Separate addon folder")})
    return sorted(result, key=lambda g: g["name"].casefold())
