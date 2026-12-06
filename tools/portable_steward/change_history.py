"""Bounded, local publisher notes for receipt-backed Kitguide updates."""
from datetime import datetime, timezone
from hashlib import sha256
import json
import re
from urllib.parse import urlsplit

from addon_files import StewardError, read_json, safe_path, write_json
from portable_steward.library import exclusive
from public_changelogs import ELLESMERE, LINK, attach, cached_capture, fit_target, present, valid_capture

MAX_ENTRIES = 50
MAX_NOTES = 6_000
MAX_HISTORY_BYTES = 4 * 1024 * 1024


def _public_url(value):
    if not isinstance(value, str) or len(value) > 2048 or re.search(r"[\\\s\x00-\x1f]", value):
        return ""
    try:
        parsed = urlsplit(value)
        if parsed.scheme != "https" or parsed.username or parsed.password or parsed.port is not None:
            return ""
        if parsed.hostname in ("github.com", "curseforge.com", "www.curseforge.com"):
            return value if parsed.path.startswith("/") and not parsed.query and not parsed.fragment else ""
        return ELLESMERE if value.rstrip("/") == ELLESMERE else ""
    except ValueError:
        return ""


def _target_first(notes, linked, limit):
    """Fit attached notes into limit, dropping the oldest intervening releases before the selected target's.

    attach() lays out the release's own notes, the short publisher attribution, then the linked capture
    oldest first, so a plain head cut would drop the target. None when the notes are not laid out that way."""
    text = linked["notes"].rstrip()
    if not notes.endswith(text):
        return None
    head = notes[:len(notes) - len(text)]
    split = head.rfind("Publisher patch notes: ")
    lead, attribution = (head[:split], head[split:]) if split >= 0 else (head, "")
    marker = "Version " + linked["versions"][-1] + "\n"
    start = text.find(marker)
    while start > 0 and text[start - 2:start] != "\n\n":
        start = text.find(marker, start + 1)
    if start < 0:
        return None
    return fit_target(text[:start], text[start:], limit, lead, attribution)


def excerpt(entry, limit=MAX_NOTES):
    """The entry's notes within limit, keeping the selected target release's notes and attribution."""
    raw = entry.get("notes")
    notes = raw.strip() if isinstance(raw, str) else ""
    if len(notes) <= limit:
        return notes
    linked = entry.get("linked_notes")
    if _public_url(linked.get("url") if isinstance(linked, dict) else None) \
            and valid_capture(linked, entry.get("from_version"), entry.get("to_version")):
        kept = _target_first(notes, linked, limit)
        if kept is not None:
            return kept
    return notes[:limit]


# Words that only invite the reader to follow a link; they are not release notes themselves.
INVITATION = frozenset("""a all an and are at available can changelog changes check click complete details find
for full go here in info information is latest list more note notes of on our out page patch please read release
releases see site the this to version versions view visit website you""".split())
# A version number ("3", "0" of "3.0", "v1") names a release; it does not describe its changes.
VERSION_PART = re.compile(r"v?\d+", re.I)


URL = re.compile(r"https?://\S+", re.I)


def _release_prose(notes):
    """True when the release's own text, without URLs or invitations to follow them, still describes changes."""
    own = notes.split("\n\nPublisher patch notes: ", 1)[0]  # Never the separately attributed capture.
    words = re.findall(r"[^\W_]+", URL.sub(" ", own))
    return len([word for word in words
                if word.casefold() not in INVITATION and not VERSION_PART.fullmatch(word)]) >= 3


def _notes_url(notes):
    """The first supported public URL written in the notes, without trailing punctuation, else ""."""
    for match in URL.finditer(notes):
        url = _public_url(match.group().rstrip(".,;:!?)]}>'\""))
        if url:
            return url
    return ""


def _linked_text(text, linked):
    """The part of saved text that follows attach()'s attribution for this capture, else all of it."""
    header = "Publisher patch notes: " + ELLESMERE + "\nCoverage: " + linked["coverage"] + "\n"
    start = text.rfind(header)
    return text[start + len(header):] if start >= 0 else text


def note_coverage(entry, limit=MAX_NOTES):
    """Describe saved evidence without treating a release excerpt as an interval.

    Coverage is judged from the excerpt within limit that is saved or shown: a release dropped from it is
    not evidence. Notes that only invite the reader to follow a link, to any publisher, are a link."""
    raw = entry.get("notes")
    notes = raw.strip() if isinstance(raw, str) else ""
    linked = entry.get("linked_notes")
    linked = linked if isinstance(linked, dict) else {}
    linked_url = _public_url(linked.get("url"))
    release_url = url = _public_url(entry.get("url"))
    # Linked notes count only as this reader's capture of this page for this exact interval.
    captured = bool(linked_url) and valid_capture(linked, entry.get("from_version"), entry.get("to_version"))
    truncated = bool(entry.get("truncated") or (captured and linked.get("truncated")) or len(notes) > limit)
    saved = excerpt(entry, limit)
    shown = present(_linked_text(saved, linked), linked["versions"]) if captured else []
    ellesmere = ELLESMERE if LINK.search(notes) else ""
    if captured and linked["coverage"] == "published_interval" and shown == linked["versions"]:
        coverage, reason = "published_interval", "Publisher notes for the installed-to-target version interval were captured."
        url = linked_url
    elif captured or (notes and (not URL.search(notes) or _release_prose(notes))):
        coverage, reason = "exact_release", "Notes for the selected release were captured. Intermediate versions are not covered."
        if captured:
            url = linked_url
        elif ellesmere:
            url = linked_url or ELLESMERE
    elif linked_url or ellesmere or url or _notes_url(notes):
        coverage, reason = "external_link", "Follow the publisher link for details not captured here."
        url = linked_url or ellesmere or url or _notes_url(notes)
    else:
        coverage, reason = "uncaptured", "No readable release notes or public link were captured."
    if truncated:
        reason += " The saved text is an excerpt."
    view = {"coverage": coverage, "coverage_reason": reason, "url": url, "release_url": release_url,
            "notes": saved, "truncated": truncated}
    if shown:  # Only releases whose notes are still in the saved text are listed.
        view["versions"] = [label[:40] for label in shown[:100]]
    if captured and isinstance(linked.get("fetched_at"), str):
        view["captured_at"] = linked["fetched_at"][:40]
    return view


def with_cached_notes(home, entry):
    """Attach a stored capture of the Ellesmere page for exactly this entry's interval, if one exists.

    The capture is the one the user reviewed, so its age does not matter here; only enrich() refetches."""
    original = entry.get("notes") or ""
    url = _public_url(entry.get("url")).casefold()
    publisher = ("https://github.com/ellesmeregaming/ellesmereui", "https://www.curseforge.com/wow/addons/ellesmereui",
                 "https://curseforge.com/wow/addons/ellesmereui")
    is_ellesmere = url == ELLESMERE or any(url == root or url.startswith(root + "/") for root in publisher)
    # A changed publisher, or notes that no longer reference the page, never inherit an earlier capture.
    if not is_ellesmere or entry.get("linked_notes") or (not LINK.search(str(original)) and url != ELLESMERE):
        return entry
    try:
        linked = cached_capture(home, entry.get("from_version"), entry.get("to_version"), fresh=False)
        return attach(entry, {**linked, "url": ELLESMERE}) if linked else entry
    except (OSError, ValueError, StewardError, TypeError):
        return entry


class ChangeHistory:
    def __init__(self, library):
        self.library = library

    @property
    def path(self):
        """KG-01f: the history beside the library's current file, never a path kept from construction. record()
        binds it under the sibling lock (Library.sibling) before it saves."""
        return self.library.file.with_suffix(".change-history.json")

    def intact(self, row):
        """A saved row stays reviewable while its verified receipt file is unchanged and still describes it.

        The completed-history list rotates, so an older row is not hidden merely for leaving it. The digest
        alone only proves the receipt is unchanged; the row's addon and versions must also be that receipt's."""
        token, expected, key = row.get("receipt"), row.get("receipt_sha256"), row.get("id")
        if not isinstance(token, str) or not re.fullmatch(r"[a-f0-9]{32}", token) \
                or not isinstance(expected, str) or not re.fullmatch(r"[a-f0-9]{64}", expected) \
                or not isinstance(key, str):
            return False
        try:
            path = safe_path(self.library.home / "recovery" / token / "receipt.json")
            if not path.is_file() or path.stat().st_nlink != 1:
                return False
            raw = path.read_bytes()  # Hash and parse the same bytes.
            if sha256(raw).hexdigest() != expected:
                return False
            receipt = json.loads(raw)
            before, after = receipt["packages_before"][key], receipt["packages_after"][key]
            # Same scope record() saved: a real change, stored with its versions bounded the same way.
            return isinstance(before, dict) and isinstance(after, dict) and before != after \
                and row.get("from_version") == str(before["version"])[:200] \
                and row.get("to_version") == str(after["version"])[:200]
        except (OSError, ValueError, StewardError, KeyError, TypeError):
            return False

    def entries(self):
        try:
            path = safe_path(self.path)
            if not path.is_file() or path.stat().st_size > MAX_HISTORY_BYTES:
                return []
            document = read_json(path)
            if document.get("schema") != 1 or document.get("installation") != self.library.file.stem:
                return []
            rows = document.get("entries")
            return [row for row in rows[:MAX_ENTRIES] if isinstance(row, dict) and self.intact(row)] \
                if isinstance(rows, list) else []
        except (OSError, ValueError, StewardError, AttributeError):
            return []

    def record(self, token, entry):
        """Called after commit verification. Recheck the completed proof and scope before saving notes.

        Only a receipt the library committed as a completed change, with its recorded digest, backs a row."""
        if not isinstance(token, str) or not re.fullmatch(r"[a-f0-9]{32}", token):
            return False
        try:
            proof = next((item for item in self.library.completed_proofs(self.library.read())
                          if isinstance(item, dict) and item.get("id") == token), None)
            if not proof or not isinstance(proof.get("sha256"), str):
                return False
            verified = self.library.completed_record(token, proof["sha256"])
            if not verified:
                return False
            receipt, fingerprint = verified
            key = entry["id"]
            before, after = receipt["packages_before"][key], receipt["packages_after"][key]
            # KG-01d: this installation's receipt in any spelling of its root, with its build (recorded_target).
            if (not self.library.recorded_target(receipt) or before == after
                    or before["version"] != entry["from_version"] or after["version"] != entry["to_version"]):
                return False
            row = {"id": key, "receipt": token, "receipt_sha256": fingerprint, "installed_at": datetime.now(timezone.utc).isoformat(),
                   "name": str(entry["name"])[:160], "from_version": str(before["version"])[:200],
                   "to_version": str(after["version"])[:200], **note_coverage(with_cached_notes(self.library.home, entry))}
            with self.library.sibling(".change-history.json"), exclusive(safe_path(self.path.with_suffix(".lock"))):
                rows = self.entries()
                if any(prior.get("receipt") == token for prior in rows):
                    return True
                write_json(safe_path(self.path), {"schema": 1, "installation": self.library.file.stem,
                                                 "entries": [row, *rows][:MAX_ENTRIES]})
            return True
        except (OSError, ValueError, StewardError, KeyError, TypeError):
            return False
