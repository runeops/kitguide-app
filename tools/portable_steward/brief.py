"""Optional summaries use the same public-note runner as the browser dashboard."""
from addon_files import StewardError, write_json
from addon_workflow import identity
from public_summary import generate


SOURCE_FIELDS = ("name", "from_version", "to_version", "coverage", "url", "release_url")


def public_sources(sources):
    """The bounded public sources a brief was written from: addon, versions, coverage and link."""
    rows = []
    for source in sources[:100] if isinstance(sources, list) else []:
        if not isinstance(source, dict):
            continue
        row = {key: source[key][:2048] for key in SOURCE_FIELDS if isinstance(source.get(key), str)}
        versions = source.get("versions")
        if isinstance(versions, list):
            row["versions"] = [str(label)[:40] for label in versions[:100]]
        rows.append(row)
    return rows


def summarize_with_sources(home, notes, progress):
    entries = [{**row, "status": "captured" if row.get("notes") else "not_found", "truncated": len(row.get("notes", "")) >= 6000} for row in notes]
    status, result = generate(entries, home / "summary-scratch", progress)
    if status != 200:
        raise StewardError(result["message"])
    write_json(home / "changes" / f"{identity(entries)}.brief.json", result)
    return {"text": result["summary"], "sources": public_sources(result.get("sources"))}


def summarize(home, notes, progress):
    return summarize_with_sources(home, notes, progress)["text"]
