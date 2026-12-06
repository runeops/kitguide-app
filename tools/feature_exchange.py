"""File handoff between Kitguide and Waypoint.

Export writes a feature-owner-map. Import reads waypoint-suggestions or
feature-plan-proposals into the existing draft lane and a suggested-addons
list. Nothing here installs addons, edits settings, opens a port, or copies
private notes.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

from addon_files import is_link, write_json
from feature_plan import digest, locked, text


# Publisher hosts accepted in Waypoint exchange files. A www. prefix matches too.
PUBLISHER_HOSTS = frozenset({"curseforge.com", "github.com", "wowinterface.com", "wago.io"})
MAX_BYTES = 256 * 1024
MAX_PROPOSALS = 30
# The only inbox Kitguide reads. It is not created unless the user asks.
INBOX_PARTS = ("Downloads", "Waypoint")
INBOX_NAME = re.compile(r"^(?:feature-plan-proposals|waypoint-suggestions).*\.json$", re.IGNORECASE)
LINK_KINDS = {"page", "community"}
OPS = {"set_owner", "add_feature", "add_support", "remove_support", "hide_feature", "edit_scope"}
CONFIDENCE = {"verified", "likely", "unverified"}
RATINGS = {"none", "low", "partial", "high"}
RECOMMENDATIONS = {"add", "consider", "skip"}
EVIDENCE_KINDS = {"page", "files", "savedvariables", "community"}
# Exact patterns from contract/waypoint-v1 (proposal and suggestion ids, feature keys).
ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._-]{1,79}$")
FEATURE_PATTERN = re.compile(r"^[a-z0-9_-]{1,80}$")
PROTECTED_REASON = "Protected choices are left unchanged."
HIDDEN_REASON = "Hidden features are left unchanged."
# Re-importing cannot apply these: an accepted row is protected, so the same file would skip it.
REPEATED_REASON = ("Not applied: another proposal in this file changes the same feature, and a draft holds one "
                   "change per feature. Waypoint should send this one separately.")
NESTED = "This file is nested too deeply to read."
UNREADABLE = "This file could not be read as a Waypoint file."
EMPTY_PROPOSALS = "This file is empty: it has no proposals. Nothing was changed."
EMPTY_SUGGESTIONS = "This file is empty: it has no suggestions. Nothing was changed."


def export_map(plan, collection=None):
    """collection is the exact bytes of the addonwell-collection file, or None when there is none."""
    value = plan.load()
    by_id = {addon["id"]: addon for addon in plan.addons}
    features = []
    for row in plan.rows(value):
        item = {
            "feature": row["feature"],
            "name": plain(row.get("name"), 100) or row["feature"],
            "scope": plain(row.get("scope"), 500),
            "supports": [],
            "protected": bool(row.get("protected", True)),
            "hidden": bool(row.get("hidden", False)),
            "origin": plain(row.get("origin"), 80) or "manual",
        }
        owner = public_addon(by_id.get(row.get("owner")))
        if owner:
            item["owner"] = owner
        for support in row.get("supports") or []:
            addon = public_addon(by_id.get(support.get("addon")))
            if addon:
                item["supports"].append({"addon": addon, "role": plain(support.get("role"), 300)})
        features.append(item)
    return {
        "format": "feature-owner-map",
        "schema_version": 1,
        "generated_by": "addonwell",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "plan_revision": plan.revision(value),
        "collection_digest": collection_digest(collection),
        "features": features,
    }


def import_exchange(plan, document, revision):
    parsed = load_document(document)
    with plan.saving():  # KG-01f: bound under the collection's sibling lock, then the plan's own lock.
        value = plan.load()
        plan.check_revision(value, revision)
        if parsed["format"] == "waypoint-suggestions":
            value["suggested_addons"] = merge_suggested(value, parsed["suggestions"])
            message = suggestions_message(len(value["suggested_addons"]))
        else:
            draft, suggested = build_proposal_draft(plan, value, parsed)
            value["draft"] = draft
            value["suggested_addons"] = merge_suggested(value, suggested)
            message = proposals_message(draft, value["suggested_addons"])
        value["schema_version"] = 2
        write_json(plan.path, value)
    return plan.snapshot() | {"message": message}


def load_document(raw):
    try:
        return parse_document(raw)
    except RecursionError as error:
        raise ValueError(NESTED) from error


def file_error(error):
    """The reason shown for one inbox file. Anything unexpected still stays with that file."""
    return str(error) if isinstance(error, ValueError) and str(error) else UNREADABLE


def parse_document(raw):
    value = decode(raw)
    if not isinstance(value, dict):
        raise ValueError("This file is not a Waypoint suggestions or feature-plan proposals file.")
    if type(value.get("schema_version")) is not int or value.get("schema_version") != 1:
        raise ValueError("This file needs a newer Kitguide version.")
    kind = value.get("format")
    if kind == "feature-owner-map":
        raise ValueError("Export files cannot be imported. Choose a Waypoint suggestions or proposals file.")
    if kind not in ("waypoint-suggestions", "feature-plan-proposals"):
        raise ValueError("This file is not a Waypoint suggestions or feature-plan proposals file.")
    if value.get("generated_by") != "waypoint":
        raise ValueError("This file was not produced as a Waypoint exchange file.")
    stamp = utc_timestamp(value.get("generated_at"), "generated at")
    if kind == "waypoint-suggestions":
        optional_text(value, "based_on_collection", 128)
        return {"format": kind, "generated_at": stamp, "suggestions": load_suggestions(value.get("suggestions"))}
    anchor = value.get("based_on_plan_revision")
    return {"format": kind, "generated_at": stamp, "based_on_plan_revision": None if anchor is None else opaque_revision(anchor),
            "proposals": load_proposals(value.get("proposals"))}


def collection_digest(collection):
    """Contract: SHA-256 (lowercase hex) of the exact bytes of the addonwell-collection file. None if none."""
    return None if collection is None else sha256(collection).hexdigest()


def encoded_size(document):
    """Bytes as the desktop host writes the file: pretty JSON (2-space indent), UTF-8, trailing newline."""
    return len((json.dumps(document, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))


def export_batches(plan, collection=None):
    """At most 30 features and 256 KiB per file. Further features go in numbered batches."""
    document = export_map(plan, collection)
    header = {key: value for key, value in document.items() if key != "features"}
    # Room for the batch numbers added below, so a full file never crosses the cap.
    numbered = header | {"batch": 10**6, "batches": 10**6}
    chunks, current = [], []
    for feature in document["features"]:
        candidate = current + [feature]
        if current and (len(candidate) > MAX_PROPOSALS or encoded_size(numbered | {"features": candidate}) > MAX_BYTES):
            chunks.append(current)
            candidate = [feature]
        if encoded_size(numbered | {"features": candidate}) > MAX_BYTES:
            raise ValueError(f"The feature {feature['feature']} is too large to export in one file.")
        current = candidate
    chunks.append(current)
    if len(chunks) == 1:
        return [document]
    return [header | {"features": chunk, "batch": index + 1, "batches": len(chunks)} for index, chunk in enumerate(chunks)]


def public_addon(addon):
    """A Waypoint addonRef: name and folders always; url unless external; an external addon needs a folder.

    An addon with neither a publisher link nor an external folder has no public identity, so it is left out.
    """
    if not addon:
        return None
    folders, seen = [], set()
    for folder in addon.get("folders") or []:
        try:
            folder = clean_folder(folder)
        except ValueError:
            continue
        if folder.casefold() not in seen:  # Waypoint requires unique folders.
            seen.add(folder.casefold())
            folders.append(folder)
    external = bool(addon.get("external"))
    url = None
    if addon.get("url"):
        try:
            url = canonical_project(addon["url"])
        except ValueError:
            url = None
    if not url and not (external and folders):
        return None
    name = plain(addon.get("name"), 160) or (folders[0] if folders else "") or (url or "").rsplit("/", 1)[-1] or "Addon"
    ref = {"name": name, "folders": folders, "external": external}
    if url:
        ref["url"] = url
    return ref


def decode(raw):
    if isinstance(raw, str):
        if len(raw.encode("utf-8")) > MAX_BYTES:
            raise ValueError("Choose a Waypoint file smaller than 256 KB.")
        try:
            return json.loads(raw.lstrip("\ufeff"))
        except RecursionError as error:
            raise ValueError(NESTED) from error
        except ValueError as error:
            raise ValueError("This file is not valid JSON.") from error
    if isinstance(raw, dict):
        try:
            size = len(json.dumps(raw, ensure_ascii=False).encode("utf-8"))
        except RecursionError as error:
            raise ValueError(NESTED) from error
        if size > MAX_BYTES:
            raise ValueError("Choose a Waypoint file smaller than 256 KB.")
        return raw
    raise ValueError("This file is not valid JSON.")


def load_proposals(value):
    if not isinstance(value, list):
        raise ValueError("This file needs a list of proposals.")
    if len(value) > MAX_PROPOSALS:
        raise ValueError("This file has too many proposals. The limit is 30.")
    proposals = [clean_proposal(item) for item in value]
    if len({item["id"] for item in proposals}) != len(proposals):
        raise ValueError("This file repeats a proposal.")
    return proposals


def clean_proposal(value):
    if not isinstance(value, dict):
        raise ValueError("Each proposal needs an operation and a feature.")
    op = value.get("op")
    if not isinstance(op, str) or op not in OPS:
        raise ValueError("A proposal uses an unknown operation.")
    after = value.get("after", {})
    if not isinstance(after, dict):
        raise ValueError("Each proposal needs an after object.")
    proposal = {
        "id": identifier(value.get("id"), "proposal"),
        "op": op,
        "feature": feature_key(value.get("feature")),
        "after": clean_after(op, after),
        "reason": text(value.get("reason", ""), 1000, "reason", True),
        "evidence": evidence_list(value.get("evidence")),
    }
    if "expect_before" in value and value["expect_before"] is not None:
        proposal["expect_before"] = clean_expect(value["expect_before"])
    if "confidence" in value and value["confidence"] is not None:
        if not isinstance(value["confidence"], str) or value["confidence"] not in CONFIDENCE:
            raise ValueError("Confidence must be verified, likely, or unverified.")
        proposal["confidence"] = value["confidence"]
    if "requires_install" in value and type(value["requires_install"]) is not bool:
        raise ValueError("requires_install must be true or false.")
    return proposal


def clean_after(op, after):
    cleaned = {}
    if "name" in after and after["name"] is not None:
        # Optional in the schema, even for add_feature: a missing or blank name comes from the feature id.
        name = text(after.get("name", ""), 100, "feature name")
        if name:
            cleaned["name"] = name
    if "scope" in after and after["scope"] is not None:
        cleaned["scope"] = text(after.get("scope", ""), 500, "main addon's job", op == "edit_scope")
    elif op == "edit_scope":
        text("", 500, "main addon's job", True)
    if "owner" in after and after["owner"] is not None:
        cleaned["owner"] = addon_ref(after["owner"])
    elif op == "set_owner":
        raise ValueError("Name the addon that should own this feature.")
    if "supports" in after and after["supports"] is not None:
        cleaned["supports"] = support_list(after["supports"], role_required=op != "remove_support")
    if op in ("add_support", "remove_support") and not cleaned.get("supports"):
        raise ValueError("Name the supporting addon for this proposal.")
    for flag in ("protected", "hidden"):
        if after.get(flag) is None:
            continue  # null is the same as leaving the flag out.
        if type(after[flag]) is not bool:
            raise ValueError(f"{flag} must be true or false.")
        # Only the owner opens a protected feature. Waypoint may protect or hide, never unprotect.
        if after[flag] is True or flag == "hidden":
            cleaned[flag] = after[flag]
    return cleaned


def clean_expect(value):
    if not isinstance(value, dict):
        raise ValueError("expect_before must describe the current feature.")
    cleaned = {}
    if "name" in value and value["name"] is not None:
        cleaned["name"] = text(value.get("name", ""), 100, "feature name", True)
    if "scope" in value and value["scope"] is not None:
        cleaned["scope"] = text(value.get("scope", ""), 500, "main addon's job")
    if "owner" in value:
        cleaned["owner"] = None if value["owner"] is None else addon_ref(value["owner"])
    if "supports" in value and value["supports"] is not None:
        cleaned["supports"] = support_list(value["supports"], role_required=False)
    for flag in ("hidden", "protected"):
        if value.get(flag) is not None:  # null is the same as leaving the flag out, as in after.*.
            if type(value[flag]) is not bool:
                raise ValueError(f"{flag} must be true or false.")
            cleaned[flag] = value[flag]
    return cleaned


def load_suggestions(value):
    if not isinstance(value, list):
        raise ValueError("This file needs a list of suggestions.")
    if len(value) > MAX_PROPOSALS:
        raise ValueError("This file has too many suggestions. The limit is 30.")
    rows = [clean_install_suggestion(item) for item in value]
    if len({item["id"] for item in rows}) != len(rows):
        raise ValueError("This file repeats a suggestion.")
    return rows


def clean_install_suggestion(value):
    if not isinstance(value, dict):
        raise ValueError("Each suggestion needs an addon and a reason.")
    ref = addon_ref(value.get("addon"))  # The schema's addonRef: a url, or external:true with a folder.
    if "evidence" in value and value["evidence"] is not None:
        evidence = evidence_list(value["evidence"])
    else:
        evidence = source_list(value.get("sources"))
    row = {
        "id": identifier(value.get("id"), "suggestion"),
        "name": ref.get("name") or "Suggested addon",
        "folders": ref.get("folders") or [],
        "reason": text(value.get("reason", ""), 1000, "reason", True),
        "evidence": evidence,
        "feature": "",
    }
    if ref.get("url"):
        row["url"] = ref["url"]
    if value.get("gap_feature"):
        row["feature"] = feature_key(value["gap_feature"], "gap feature")
    overlap = clean_overlap(value.get("overlap"))
    if overlap:
        row["overlap"] = overlap
    # Required by the schema: a file without a recommendation is rejected, not guessed.
    if not isinstance(value.get("recommendation"), str) or value["recommendation"] not in RECOMMENDATIONS:
        raise ValueError("Recommendation must be add, consider, or skip.")
    row["recommendation"] = value["recommendation"]
    if "version_seen" in value:
        if not isinstance(value["version_seen"], str) or len(value["version_seen"]) > 80:
            raise ValueError("Use a version of up to 80 characters.")
        if value["version_seen"]:
            row["version_seen"] = text(value["version_seen"], 80, "version", True)
    discard_suggestion_extras(value)
    return row


def discard_suggestion_extras(value):
    """Known optional fields are checked, then dropped. Settings are never stored."""
    if "settings_to_change" in value and value["settings_to_change"] is not None:
        items = value["settings_to_change"]
        if not isinstance(items, list):
            raise ValueError("Settings notes must be a list.")
        for item in items:
            text(item if isinstance(item, str) else "", 300, "settings note")
    if "mentions" in value and value["mentions"] is not None:
        if not whole(value["mentions"]) or value["mentions"] < 0:
            raise ValueError("Mention counts must be a whole number.")
    if value.get("trend"):
        text(value["trend"], 40, "trend", True)
    if "forever_file_verified" in value and value["forever_file_verified"] is not None and type(value["forever_file_verified"]) is not bool:
        raise ValueError("forever_file_verified must be true or false.")
    if "interface" in value and value["interface"] is not None:
        if not whole(value["interface"]):
            raise ValueError("Interface must be a whole number.")
    if value.get("expires"):
        short_date(value["expires"])


def whole(value):
    """A JSON Schema integer: 5 and 5.0 both count. true and false do not."""
    return type(value) is int or (type(value) is float and value.is_integer())


def addon_ref(value):
    if not isinstance(value, dict):
        raise ValueError("Name an addon by its publisher link or external folder.")
    ref = {"external": value.get("external") is True}
    if value.get("name") is not None:
        ref["name"] = text(value.get("name", ""), 160, "addon name")
    folders = value.get("folders") if isinstance(value.get("folders"), list) else []
    if len(folders) > 32:
        raise ValueError("An addon has too many folders.")
    cleaned = [clean_folder(folder) for folder in folders]
    if cleaned:
        ref["folders"] = cleaned
    if value.get("url"):
        ref["url"] = canonical_project(value["url"])
    elif not (ref["external"] and cleaned):
        raise ValueError("Name an addon by its publisher link or external folder.")
    return ref


def support_list(value, *, role_required):
    if not isinstance(value, list) or len(value) > 5:
        raise ValueError("Use up to five supporting addons with distinct jobs.")
    cleaned = []
    for item in value:
        if not isinstance(item, dict):
            raise ValueError("Each paired addon needs its identity and job.")
        entry = {"addon": addon_ref(item.get("addon"))}
        if role_required or item.get("role") is not None:
            entry["role"] = text(item.get("role", ""), 300, "paired addon's job", role_required)
        cleaned.append(entry)
    return cleaned


def evidence_list(value):
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("Evidence must be a list.")
    cleaned = []
    for item in value:
        if not isinstance(item, dict) or not isinstance(item.get("kind"), str) or item["kind"] not in EVIDENCE_KINDS:
            raise ValueError("Evidence needs a known kind.")
        entry = {"kind": item["kind"]}
        url = item.get("url")
        if item["kind"] in LINK_KINDS:
            if not url:
                raise ValueError("Page and community evidence needs a publisher link.")
            entry["url"] = clean_link(url)
        elif url:
            entry["url"] = clean_link(url)
        if item.get("date"):
            entry["date"] = short_date(item["date"])
        if item.get("quote"):
            entry["quote"] = text(item["quote"], 300, "evidence quote")
        cleaned.append(entry)
    return cleaned


def source_list(value):
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("Sources must be a list.")
    cleaned = []
    for item in value:
        if not isinstance(item, dict):
            raise ValueError("Evidence needs a publisher link.")
        entry = {"kind": "page", "url": clean_link(item.get("url", ""))}
        if item.get("date"):
            entry["date"] = short_date(item["date"])
        if item.get("quote"):
            entry["quote"] = text(item["quote"], 300, "evidence quote")
        cleaned.append(entry)
    return cleaned


def clean_overlap(value):
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("Overlap must describe the addons it overlaps with.")
    rating = value.get("rating")
    if rating is not None and (not isinstance(rating, str) or rating not in RATINGS):
        raise ValueError("Overlap rating must be none, low, partial, or high.")
    items = value.get("with") or []
    if not isinstance(items, list):
        raise ValueError("Overlap notes must be a list.")
    cleaned = []
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("Each overlap note must be an object.")
        entry = {}
        if item.get("detail") is not None:
            entry["detail"] = text(item["detail"], 300, "overlap note")
        if item.get("url"):
            entry["url"] = canonical_project(item["url"])
        if item.get("feature"):
            entry["feature"] = text(item["feature"], 80, "overlap feature", True)
        cleaned.append(entry)
    overlap = {"with": cleaned}
    if rating is not None:
        overlap["rating"] = rating
    return overlap


def build_proposal_draft(plan, value, parsed):
    rows = {row["feature"]: row for row in plan.rows(value)}
    by_id = {addon["id"]: addon for addon in plan.addons}
    by_url, by_folder = indexes(plan)
    suggestions, conflicts, skipped, installs = [], [], [], []
    classified = [(proposal, *classify(plan, proposal, rows, by_id, by_url, by_folder)) for proposal in parsed["proposals"]]
    # The schema allows several proposals for one feature, but a draft holds one change per feature.
    # The first reviewable proposal is used (else the first in file order, with its own reason); the
    # others are listed as not applied instead of being silently merged.
    chosen = {}
    for index, (proposal, kind, _payload) in enumerate(classified):
        first = chosen.get(proposal["feature"])
        if first is None or (kind == "suggestion" and classified[first][1] != "suggestion"):
            chosen[proposal["feature"]] = index
    for index, (proposal, kind, payload) in enumerate(classified):
        if chosen[proposal["feature"]] != index:
            conflicts.append(conflict_row(proposal, rows.get(proposal["feature"]), REPEATED_REASON))
        elif kind == "suggestion":
            suggestions.append(payload)
        elif kind == "conflict":
            conflicts.append(payload)
        elif kind == "skip":
            skipped.append(payload)
        else:
            installs.extend(payload)
    revision = plan.revision(value)
    draft = {
        "id": uuid4().hex, "source": "waypoint", "based_on": revision, "context": digest(plan.addons),
        "created_at": datetime.now(timezone.utc).isoformat(), "suggestions": suggestions,
        "conflicts": conflicts, "skipped": skipped, "skipped_protected": len(skipped),
    }
    anchor = parsed.get("based_on_plan_revision")
    if anchor is not None and anchor != revision:
        draft["revision_note"] = ("This file was based on a different plan export. Proposals that still match "
                                  "your current choices can be reviewed. Mismatches are shown as stale and were not applied.")
    return draft, dedupe_suggestions(installs)


def classify(plan, proposal, rows, by_id, by_url, by_folder):
    op, feature, reason = proposal["op"], proposal["feature"], proposal["reason"]
    current = rows.get(feature)
    if current and (current["protected"] or current["hidden"]):
        why = PROTECTED_REASON if current["protected"] else HIDDEN_REASON
        return "skip", {"feature": feature, "name": current["name"], "reason": why, "detail": reason}
    if op == "add_feature" and current:
        return "conflict", conflict_row(proposal, current, "Stale: this feature already exists. It was not applied.")
    if op != "add_feature" and current is None:
        return "conflict", conflict_row(proposal, None, "Stale: this feature is not in the current plan. It was not applied.")
    if op != "add_feature":
        expect = proposal.get("expect_before")
        if not isinstance(expect, dict):
            message = ("Stale: this feature is not in the current plan. It was not applied." if current is None
                       else "Stale: this proposal expected a new feature. It was not applied.")
            return "conflict", conflict_row(proposal, current, message)
        mismatch = expect_mismatch(current, expect, by_id)
        if mismatch:
            return "conflict", conflict_row(proposal, current, f"Stale: the current {mismatch} does not match this proposal. It was not applied.")
    if op == "remove_support":
        for item in proposal["after"].get("supports") or []:
            if resolve_ref(item["addon"], by_url, by_folder) is None:
                return "conflict", conflict_row(proposal, current, "Not applied: that supporting addon is not installed.")
    missing = [ref for ref, _role in referenced_addons(proposal) if resolve_ref(ref, by_url, by_folder) is None]
    if missing:
        return "install", [install_row(proposal, ref) for ref in missing]
    built = build_suggestion(proposal, current, by_url, by_folder)
    if built is None:
        return "conflict", conflict_row(proposal, current, "This proposal does not change the current feature. It was not applied.")
    try:
        plan.validate(built, ai=True)
    except ValueError as error:
        return "conflict", conflict_row(proposal, current, f"Not applied: {error}")
    return "suggestion", built


def referenced_addons(proposal):
    op, after = proposal["op"], proposal["after"]
    refs = []
    if op == "set_owner" and after.get("owner"):
        refs.append((after["owner"], None))
    if op == "add_feature":
        if after.get("owner"):
            refs.append((after["owner"], None))
        refs.extend((item["addon"], item.get("role")) for item in after.get("supports") or [])
    if op == "add_support":
        refs.extend((item["addon"], item.get("role")) for item in after.get("supports") or [])
    return refs


def build_suggestion(proposal, current, by_url, by_folder):
    op, after = proposal["op"], proposal["after"]
    if current:
        name, scope, owner = current["name"], current["scope"], current["owner"]
        supports = deepcopy(current["supports"])
    else:
        # The same fallback the plan uses for a feature with no name. If it leaves nothing (an id of
        # only underscores), validation rejects just this row with "Enter feature name."
        name, scope, owner, supports = proposal["feature"].replace("_", " ").strip(), "", "", []
    hide = False
    if op == "add_feature":
        name = after.get("name") or name
        scope = after.get("scope") or ""
        owner = resolve_ref(after["owner"], by_url, by_folder)["id"] if after.get("owner") else ""
        supports = [{"addon": resolve_ref(item["addon"], by_url, by_folder)["id"], "role": item.get("role", "")}
                    for item in after.get("supports") or []]
    elif op == "set_owner":
        owner = resolve_ref(after["owner"], by_url, by_folder)["id"]
    elif op == "edit_scope":
        scope = after.get("scope", "")
    elif op == "add_support":
        for item in after.get("supports") or []:
            supports.append({"addon": resolve_ref(item["addon"], by_url, by_folder)["id"], "role": item.get("role", "")})
    elif op == "remove_support":
        removing = {resolve_ref(item["addon"], by_url, by_folder)["id"] for item in after.get("supports") or []}
        supports = [item for item in supports if item["addon"] not in removing]
    elif op == "hide_feature":
        hide = True
    suggestion = {
        "id": proposal["id"], "feature": proposal["feature"], "name": name, "scope": scope, "owner": owner,
        "supports": supports, "notes": "", "reason": proposal["reason"], "op": op,
        "before": blank_notes(current), "evidence": proposal["evidence"],
    }
    if proposal.get("confidence"):
        suggestion["confidence"] = proposal["confidence"]
    if after.get("protected") is True:
        suggestion["protected"] = True
    if after.get("hidden") is True:
        hide = True
    if hide:
        suggestion["hide"] = True
        suggestion["hidden"] = True
    # Adding protection is a change. Removing it never is: Waypoint cannot unprotect.
    protect = bool(current and current["protected"]) or suggestion.get("protected") is True
    if (current and current["name"] == name and current["scope"] == scope and current["owner"] == owner
            and current["supports"] == supports and bool(current["hidden"]) == hide and bool(current["protected"]) == protect):
        return None
    return suggestion


def expect_mismatch(current, expect, by_id):
    parts = []
    if "name" in expect and current["name"] != expect["name"]:
        parts.append("name")
    if "scope" in expect and current["scope"] != expect["scope"]:
        parts.append("scope")
    if "owner" in expect and not owner_matches(by_id.get(current["owner"]) if current["owner"] else None, expect["owner"]):
        parts.append("owner")
    if "supports" in expect and not supports_match(current["supports"], expect["supports"], by_id):
        parts.append("supporting addons")
    if "hidden" in expect and bool(current["hidden"]) != expect["hidden"]:
        parts.append("hidden flag")
    if "protected" in expect and bool(current["protected"]) != expect["protected"]:
        parts.append("protected flag")
    return " and ".join(parts)


def owner_matches(addon, expected):
    if expected is None:
        return addon is None
    if not addon:
        return False
    return same_addon(addon, expected)


def supports_match(current, expected, by_id):
    if len(current) != len(expected):
        return False
    def identity_text(key):
        return json.dumps(key, sort_keys=True, default=str)

    left = sorted(((identity_of(by_id.get(item["addon"])), item["role"]) for item in current), key=lambda pair: (identity_text(pair[0]), pair[1]))
    right = []
    roles = True
    for item in expected:
        ref = item["addon"]
        if ref.get("url"):
            key = identity_key(ref["url"])
        elif ref.get("external") and ref.get("folders"):
            key = ("external", tuple(sorted(folder.casefold() for folder in ref["folders"])))
        else:
            return False
        if "role" not in item:
            roles = False
        right.append((key, item.get("role", "")))
    if not roles:
        return sorted(identity_text(key) for key, _role in left) == sorted(identity_text(key) for key, _role in right)
    right.sort(key=lambda pair: (identity_text(pair[0]), pair[1]))
    return left == right


def same_addon(addon, ref):
    if ref.get("url"):
        try:
            return bool(addon.get("url")) and identity_key(addon["url"]) == identity_key(ref["url"])
        except ValueError:
            return False
    if ref.get("external") and ref.get("folders"):
        left = {folder.casefold() for folder in addon.get("folders") or []}
        right = {folder.casefold() for folder in ref["folders"]}
        return bool(addon.get("external")) and left == right
    return False


def identity_of(addon):
    if not addon:
        return None
    if addon.get("url"):
        try:
            return identity_key(addon["url"])
        except ValueError:
            return None
    if addon.get("external"):
        return ("external", tuple(sorted(folder.casefold() for folder in addon.get("folders") or [])))
    return None


def indexes(plan):
    by_url, by_folder = {}, {}
    for addon in plan.addons:
        if not addon.get("installed", True):
            continue
        url = addon.get("url")
        if url:
            try:
                by_url.setdefault(identity_key(url), addon)
            except ValueError:
                pass
        if addon.get("external"):
            for folder in addon.get("folders") or []:
                by_folder.setdefault(folder.casefold(), addon)
    return by_url, by_folder


def resolve_ref(ref, by_url, by_folder):
    if not isinstance(ref, dict):
        return None
    url = ref.get("url")
    if url:
        try:
            return by_url.get(identity_key(url))
        except ValueError:
            return None
    if ref.get("external"):
        found = [by_folder.get(folder.casefold()) for folder in ref.get("folders") or []]
        if found and all(item is not None and item is found[0] for item in found):
            return found[0]
    return None


def install_row(proposal, ref):
    url = ref.get("url") or ""
    name = ref.get("name") or ((ref.get("folders") or ["Suggested addon"])[0])
    suffix = sha256(f"{proposal['id']}|{url}|{name}".encode()).hexdigest()[:12]
    return {
        "id": f"sg_{suffix}", "name": name, "url": url,
        "folders": list(ref.get("folders") or []), "reason": proposal["reason"],
        "evidence": list(proposal["evidence"]), "feature": proposal["feature"],
    }


def merge_suggested(value, incoming):
    """One row per addon, whichever file named it. The result does not depend on import order."""
    previous = value.get("suggested_addons")
    previous = [row for row in previous if isinstance(row, dict)] if isinstance(previous, list) else []
    return dedupe_suggestions(list(incoming) + previous)


SEVERITY = ("high", "partial", "low", "none")


def suggestion_key(row):
    url = row.get("url") or ""
    if url:
        try:
            return "url:" + identity_key(url)
        except ValueError:
            return "url:" + url.casefold()
    folders = sorted({str(folder).casefold() for folder in row.get("folders") or []})
    if folders:
        return "folder:" + "|".join(folders)
    return "id:" + str(row.get("id") or "")


def stable(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


def pick(values):
    """Non-empty wins. Between several, the smallest by a fixed sort, never the first to arrive."""
    present = [value for value in values if value not in (None, "", [], {})]
    return min(present, key=stable) if present else None


def dedupe_suggestions(rows):
    groups = {}
    for row in rows:
        if isinstance(row, dict):
            groups.setdefault(suggestion_key(row), []).append(row)
    merged = [merge_group(group) for group in groups.values()]
    merged.sort(key=lambda row: (row["name"].casefold(), suggestion_key(row), row["id"]))
    return merged


def merge_group(group):
    reasons = sorted({reason for row in group for reason in (row.get("reasons") or [row.get("reason") or ""]) if reason})
    folders, seen = [], set()
    for folder in sorted((folder for row in group for folder in row.get("folders") or []), key=lambda item: (item.casefold(), item)):
        if folder.casefold() not in seen:
            seen.add(folder.casefold())
            folders.append(folder)
    evidence = {stable(item): item for row in group for item in row.get("evidence") or [] if isinstance(item, dict)}
    row = {
        "id": min(str(item.get("id") or "") for item in group),
        "name": pick(item.get("name") for item in group) or "Suggested addon",
        "folders": folders,
        "reason": " ".join(reasons)[:1000],
        "reasons": reasons,
        "evidence": [evidence[key] for key in sorted(evidence)],
        "feature": pick(item.get("feature") for item in group) or "",
    }
    for field in ("url", "recommendation", "version_seen"):
        value = pick(item.get(field) for item in group)
        if value is not None:
            row[field] = value
    overlaps = [item["overlap"] for item in group if isinstance(item.get("overlap"), dict)]
    if overlaps:
        ratings = [item.get("rating") for item in overlaps if item.get("rating") in SEVERITY]
        notes = {stable(note): note for item in overlaps for note in item.get("with") or [] if isinstance(note, dict)}
        overlap = {"with": [notes[key] for key in sorted(notes)]}
        if ratings:
            overlap["rating"] = min(ratings, key=SEVERITY.index)  # The strongest overlap anyone reported.
        row["overlap"] = overlap
    return row


def conflict_row(proposal, current, message):
    name = current["name"] if current else proposal["after"].get("name") or proposal["feature"]
    return {"id": proposal["id"], "feature": proposal["feature"], "name": name, "conflict": message, "detail": proposal["reason"]}


def blank_notes(row):
    if not row:
        return None
    value = deepcopy(row)
    value["notes"] = ""
    return value


def proposals_message(draft, suggested):
    ready = len(draft["suggestions"])
    parts = [f"{ready} {'proposal' if ready == 1 else 'proposals'} ready to review."]
    if draft["skipped_protected"]:
        count = draft["skipped_protected"]
        parts.append(f"{count} protected or hidden {'choice was' if count == 1 else 'choices were'} skipped.")
    if draft["conflicts"]:
        count = len(draft["conflicts"])
        parts.append(f"{count} {'proposal is' if count == 1 else 'proposals are'} shown as not applied.")
    if suggested:
        count = len(suggested)
        parts.append(f"{count} {'addon is' if count == 1 else 'addons are'} listed under Suggested addons.")
    parts.append("Nothing was installed. Private notes were not changed.")
    return " ".join(parts)


def suggestions_message(count):
    noun = "addon" if count == 1 else "addons"
    return f"{count} suggested {noun} listed. Nothing was installed, and the feature plan was not changed."


def canonical_project(value):
    parsed, bare = require_allowed(value)
    if bare in ("github.com", "curseforge.com"):
        from addon_workflow import StewardError, link
        host = "github.com" if bare == "github.com" else parsed.hostname.lower()
        rewritten = urlunsplit(("https", host, parsed.path, "", ""))
        try:
            return link(rewritten)["source"]
        except StewardError:
            pass  # Not a project link the install flow knows. Keep it as written.
    path = parsed.path[:-1] if len(parsed.path) > 1 and parsed.path.endswith("/") else parsed.path
    return urlunsplit(("https", bare, path, "", ""))


def clean_link(value):
    parsed, bare = require_allowed(value)
    host = "github.com" if bare == "github.com" else ("www.curseforge.com" if bare == "curseforge.com" else bare)
    return urlunsplit(("https", host, parsed.path, "", ""))


def identity_key(value):
    return canonical_project(value).casefold()


def require_allowed(value):
    if not isinstance(value, str):
        raise ValueError("Use a public https publisher link.")
    raw = value.strip()
    if not raw or len(raw) > 2048 or any(ord(char) < 32 for char in raw) or "\\" in raw:
        raise ValueError("Use a public https publisher link.")
    parsed = urlsplit(raw)
    host = (parsed.hostname or "").lower()
    bare = host[4:] if host.startswith("www.") else host
    if (parsed.scheme != "https" or parsed.username or parsed.password or parsed.port is not None
            or parsed.fragment or parsed.query or host not in (bare, "www." + bare) or bare not in PUBLISHER_HOSTS):
        if bare not in PUBLISHER_HOSTS or host not in (bare, "www." + bare):
            raise ValueError("That publisher link is not on the allowlist.")
        raise ValueError("Use a public https publisher link without extra parameters.")
    return parsed, bare


def plain(value, limit):
    if not isinstance(value, str):
        value = "" if value is None else str(value)
    return "".join(char for char in value if ord(char) >= 32).strip()[:limit]


def clean_folder(value):
    value = text(value if isinstance(value, str) else "", 80, "addon folder", True)
    if any(char in value for char in '\\/:*?"<>|') or value in {".", ".."}:
        raise ValueError("Addon folder names cannot include a path.")
    return value


def identifier(value, label):
    # fullmatch, not match: "$" alone would accept a trailing newline. No whitespace is stripped.
    if not isinstance(value, str) or not ID_PATTERN.fullmatch(value):
        raise ValueError(f"Use a {label} id of 2 to 80 lowercase letters, numbers, dots, dashes, or underscores.")
    return value


def feature_key(value, label="feature id"):
    if not isinstance(value, str) or not FEATURE_PATTERN.fullmatch(value):
        raise ValueError(f"Use a {label} of up to 80 lowercase letters, numbers, dashes, or underscores.")
    return value


def utc_timestamp(value, label):
    value = text(value if isinstance(value, str) else "", 40, label, True)
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]00:00)", value):
        raise ValueError(f"Use a UTC timestamp for {label}.")
    return value


def opaque_revision(value):
    """Waypoint stores and returns plan_revision unchanged. Anything else simply will not match."""
    if not isinstance(value, str):
        raise ValueError("The plan revision must be text.")
    return value


def short_date(value):
    value = text(value if isinstance(value, str) else "", 40, "date", True)
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|\+00:00)?)?", value):
        raise ValueError("Use a calendar date.")
    return value


def optional_text(value, key, limit):
    if key in value and value[key] is not None:
        text(value[key] if isinstance(value[key], str) else "", limit, key, True)


def inbox_directory(profile=None):
    root = profile if profile is not None else os.environ.get("USERPROFILE") or os.environ.get("HOME") or ""
    return Path(root).joinpath(*INBOX_PARTS)


def linked(path):
    """True if the path or any folder above it is a link or reparse point (the whole path is checked)."""
    path = Path(os.path.abspath(path))
    return any(is_link(part) for part in (path, *path.parents))


def read_capped(path):
    """One read of at most MAX_BYTES + 1 bytes. The same bytes are hashed and parsed."""
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags)
    with os.fdopen(descriptor, "rb") as stream:
        return stream.read(MAX_BYTES + 1)


def inbox_entries(directory, seen):
    """Unseen matching files, each read once. Valid entries carry the parsed document."""
    directory = Path(directory)
    try:
        if linked(directory) or not directory.is_dir():
            return []
        paths = sorted(directory.iterdir(), key=lambda item: (item.name.casefold(), item.name))
    except OSError:
        return []
    entries = []
    for path in paths:
        if not INBOX_NAME.match(path.name):
            continue
        entry = {"name": path.name}
        try:
            if is_link(path) or not path.is_file():
                continue
            payload = read_capped(path)
            entry["sha256"] = sha256(payload).hexdigest()
            if entry["sha256"] in seen:
                continue
            if len(payload) > MAX_BYTES:
                # Hashed by its first MAX_BYTES + 1 bytes, so Dismiss can still hide it.
                entry["error"] = "Choose a Waypoint file smaller than 256 KB."
            else:
                entry["document"] = load_document(payload.decode("utf-8-sig"))
        except UnicodeError:
            entry["error"] = "This file is not valid JSON."
        except OSError:
            entry["error"] = "This file could not be read. It may have been moved or deleted."
        except Exception as error:  # One file's problem never hides the others.
            entry["error"] = file_error(error)
        entries.append(entry)
    return entries


def scan_inbox(directory, seen):
    """Read matching files. Does not create the folder or change anything inside it."""
    files = [{key: value for key, value in entry.items() if key != "document"} for entry in inbox_entries(directory, seen)]
    return {"path": str(Path(directory)), "count": len(files), "files": files}


def ensure_inbox(directory):
    """Create only the inbox folder, and only when the user asks. Do not create Downloads."""
    directory = Path(directory)
    if is_link(directory):
        raise ValueError("The Waypoint inbox path is not a folder.")
    if directory.is_dir():
        return {"created": False, "path": str(directory)}
    if directory.exists():
        raise ValueError("The Waypoint inbox path is not a folder.")
    parent = directory.parent
    if is_link(parent) or not parent.is_dir():
        raise ValueError("The Downloads folder was not found. Create it before adding a Waypoint inbox.")
    directory.mkdir()
    return {"created": True, "path": str(directory)}


def stamp_order(value):
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return float("inf")


def open_draft(plan, value, seen):
    """The draft Review must keep: it still has rows to accept and its inbox file was not dismissed."""
    draft = value.get("draft")
    if not isinstance(draft, dict) or not draft.get("suggestions"):
        return None
    if draft.get("inbox_sha256") and draft["inbox_sha256"] in seen:
        return None  # Its file was dismissed in the banner, so it is set aside.
    return draft


STALE_DRAFT = ("Your open draft is out of date: the feature plan or your addons changed since it was made, "
               "so its rows can no longer be accepted.")
ORPHANED_DRAFT = "The Waypoint file your open draft came from has changed or is gone."
DISCARD_ADVICE = (" Choose Discard stale draft to clear only that draft and load the next Waypoint file. "
                  "No other file is marked seen.")


def blocked_reason(plan, value, draft, present):
    """Why an open draft must not hold up the inbox, or None if Review should keep it.

    present: hashes of the unseen proposals files that have rows. A stale inbox draft whose file is
    still present unchanged is rebuilt from it instead, so it is not blocked.
    """
    stale = draft.get("based_on") != plan.revision(value) or draft.get("context") != digest(plan.addons)
    sha = draft.get("inbox_sha256")
    if sha and sha not in present:
        return ORPHANED_DRAFT + (" " + STALE_DRAFT if stale else " You can still accept its rows.")
    if stale and not sha:
        return STALE_DRAFT
    return None


def proposal_hashes(entries):
    return {item["sha256"] for item in entries if item.get("document") and item["document"]["format"] == "feature-plan-proposals"
            and item["document"]["proposals"]}


def discard_stale_draft(plan, directory, seen, revision, draft_id):
    """Clear the open draft only if Review reports it as stale or orphaned, then Review the inbox again.

    Nothing is marked seen here: an overwritten file with a new hash is simply the next unseen file.
    """
    with plan.saving():  # KG-01f: bound under the collection's sibling lock, then the plan's own lock.
        value = plan.load()
        plan.check_revision(value, revision)
        draft = value.get("draft")
        if not isinstance(draft, dict) or draft.get("id") != draft_id:
            raise ValueError("This draft changed. Review the Waypoint inbox again.")
        keep = open_draft(plan, value, seen)
        if keep is None or blocked_reason(plan, value, keep, proposal_hashes(inbox_entries(directory, seen))) is None:
            raise ValueError("This draft is still current. Accept the rows you want, or Dismiss its file in the banner.")
        value.pop("draft")
        write_json(plan.path, value)
        revision = plan.revision(value)
    outcome = review_inbox(plan, directory, seen, revision)
    outcome["snapshot"] = outcome["snapshot"] or plan.snapshot()  # The editor must see the draft is gone.
    outcome["message"] = "Stale draft discarded. " + outcome["message"]
    return outcome


def open_inbox_file(plan, seen, shown):
    """The sha256 of the inbox file behind the open draft, if the banner shows it. Else "".

    This is the only file Dismiss may mark seen: a waiting file the user never opened stays new.
    """
    try:
        draft = open_draft(plan, plan.load(), seen)
    except (OSError, ValueError):
        return ""
    sha = (draft or {}).get("inbox_sha256") or ""
    return sha if sha in shown else ""


def review_inbox(plan, directory, seen, revision):
    """Review new inbox files, one proposals file at a time.

    Each proposals file is its own draft: the oldest (by generated_at, then name) is loaded,
    and the others wait. Review never replaces a draft that still has rows to accept: while
    one is open, Review shows that same draft (rebuilt from the same file if the plan moved on).
    A draft that is out of date, or whose inbox file changed or is gone, never blocks the inbox:
    Review says so and returns stale_draft, and discard_stale_draft clears it and loads the next file.
    A proposals file is marked seen only when its draft is accepted or dismissed, or when it
    leaves nothing to accept. Suggestions files are added to Suggested addons and marked seen.
    Nothing is merged across proposal files or truncated.
    """
    with locked(plan.path):
        value = plan.load()
        plan.check_revision(value, revision)
    keep = open_draft(plan, value, seen)
    handled, errors, proposals, listings = set(seen), [], [], []
    for item in inbox_entries(directory, seen):
        if item.get("error") or "document" not in item:
            errors.append({"name": item["name"], "error": item.get("error") or UNREADABLE})
            if item.get("sha256"):
                handled.add(item["sha256"])  # Rejected with a reason. Dismiss or a changed file brings it back.
            continue
        listing = item["document"]["format"] == "waypoint-suggestions"
        if not item["document"]["suggestions" if listing else "proposals"]:
            # Schema-valid but empty: nothing to load. Marked seen, and the banner says so once.
            errors.append({"name": item["name"], "error": EMPTY_SUGGESTIONS if listing else EMPTY_PROPOSALS})
            handled.add(item["sha256"])
            continue
        (listings if listing else proposals).append(item)
    proposals.sort(key=lambda item: (stamp_order(item["document"]["generated_at"]), item["name"].casefold(), item["name"]))
    load, still_open, blocked = proposals[:1], None, None
    if keep is not None:
        same = [item for item in proposals if item["sha256"] == keep.get("inbox_sha256")]
        stale = keep["based_on"] != plan.revision(value) or keep["context"] != digest(plan.addons)
        load = same if same and stale else []
        still_open = None if load else keep
        if still_open is not None:
            reason = blocked_reason(plan, value, keep, proposal_hashes(proposals))
            if reason:
                blocked = {"id": keep["id"], "reason": reason}
    snapshot, draft_snapshot, current = None, None, revision
    for item in listings + load:
        document = item["document"]
        try:
            if document["format"] == "waypoint-suggestions":
                result = apply_inbox(plan, [], document["suggestions"], None, current)
            else:
                result = apply_inbox(plan, document["proposals"], [], document.get("based_on_plan_revision"), current,
                                     source=item["sha256"])
                draft_snapshot = result
        except Exception as error:  # Left unseen so it shows again; the other files still apply.
            errors.append({"name": item["name"], "error": file_error(error)})
            continue
        if document["format"] == "waypoint-suggestions" or not (result.get("draft") or {}).get("suggestions"):
            handled.add(item["sha256"])  # Nothing in it is left to accept.
        snapshot, current = result, result["revision"]
    message = "Nothing new to review." if not errors else "Waypoint files were found, but none could be reviewed."
    if snapshot:
        message = (draft_snapshot or snapshot)["message"]
    if blocked is not None:
        message = blocked["reason"] + DISCARD_ADVICE
        snapshot = snapshot or plan.snapshot()
    elif still_open is not None:
        message = ("Your draft is still open, so it was not replaced. Accept the rows you want"
                   + (", or Dismiss its file in the banner to set it aside." if still_open.get("inbox_sha256") else "."))
        snapshot = snapshot or plan.snapshot()
    opened = draft_snapshot["draft"] if draft_snapshot else still_open
    waiting = len([item for item in proposals if not opened or item["sha256"] != opened.get("inbox_sha256")])
    if waiting:
        noun = "file is" if waiting == 1 else "files are"
        message += f" {waiting} more Waypoint proposals {noun} waiting. Review again after this draft."
    return {"seen": handled, "errors": errors, "snapshot": snapshot, "message": message, "waiting": waiting,
            "stale_draft": blocked}


def settle_accepted(before, after, seen):
    """After Accept: an inbox draft with no rows left marks its file seen. Returns the new seen set."""
    sha = (before or {}).get("inbox_sha256")
    remaining = (after or {}).get("draft") or {}
    if sha and remaining.get("inbox_sha256") != sha:
        return set(seen) | {sha}
    return set(seen)


def apply_inbox(plan, proposals, suggestions, anchor, revision, source=None):
    with plan.saving():  # KG-01f: bound under the collection's sibling lock, then the plan's own lock.
        value = plan.load()
        plan.check_revision(value, revision)
        if proposals:
            draft, suggested = build_proposal_draft(plan, value, {
                "based_on_plan_revision": anchor, "proposals": proposals})
            if source:
                draft["inbox_sha256"] = source  # Which inbox file to mark seen once this draft is accepted.
            value["draft"] = draft
            value["suggested_addons"] = merge_suggested(value, suggested + suggestions)
            message = proposals_message(draft, value["suggested_addons"])
        else:
            value["suggested_addons"] = merge_suggested(value, suggestions)
            message = suggestions_message(len(value["suggested_addons"]))
        value["schema_version"] = 2
        write_json(plan.path, value)
    return plan.snapshot() | {"message": message}
