"""Bounded publisher-linked changelogs, independent of optional AI and installation.

Adapters only read registered public pages explicitly referenced by release notes.
They never evaluate publisher scripts as Python or follow arbitrary embedded URLs.
"""
from datetime import datetime, timezone
from pathlib import Path
import json
import re
import tempfile
import time

from addon_files import StewardError, read_json, safe_path, write_json
from addon_workflow import identity

READER_VERSION = 1
ELLESMERE = "https://ellesmereui.com/patch-notes"
LINK = re.compile(r"https://(?:www\.)?ellesmereui\.com/patch-notes/?(?=$|[\s\]\)<>.,;!])", re.I)
LIMIT = 48000
CACHE_SECONDS = 6 * 60 * 60

# Read the site's rendered release cards, not navigation, advertisements or scripts.
PAGE = r"""({url:location.href, title:document.title,
 rows:[...document.querySelectorAll('#pnList .pn-release')].slice(0,100).map(a=>({
 version:a.querySelector('.pn-ver')?.textContent.trim(),
 notes:[...a.querySelectorAll('.pn-sec')].map(s=>s.innerText).join('\n').slice(0,48000)})),
 more:[...document.querySelectorAll('button')].some(b=>b.textContent.trim()==='Show older releases')})"""
OLDER = "[...document.querySelectorAll('button')].find(b=>b.textContent.trim()==='Show older releases')?.click()"


def version(value):
    value = str(value or '').strip().lstrip('vV')
    if not re.fullmatch(r"\d+(?:\.\d+){1,3}", value):
        return None
    parts = tuple(map(int, value.split('.')))
    return parts + (0,) * (4 - len(parts))


def select(rows, start, end):
    """Include the target and intervening published cards; never later releases.

    Every labeled card counts, even one with empty notes: a published release whose notes are missing
    never makes an interval look complete, and an empty copy of a version label is still a duplicate."""
    start, end = version(start), version(end)
    labeled = [r for r in rows if isinstance(r, dict) and version(r.get('version')) is not None
               and isinstance(r.get('notes'), str)]
    bounded = (end is not None and start is not None and start < end
               and any(version(r['version']) == start for r in labeled))
    window = [r for r in labeled
              if (start < version(r['version']) <= end if bounded else version(r['version']) == end)]
    targets = [r for r in window if version(r['version']) == end]
    if end is None or not any(r['notes'].strip() for r in targets):
        raise StewardError("The linked page did not identify notes for this exact version. Open the publisher page.")
    # A duplicate version is ambiguous; it must not silently combine multiple products.
    if len({version(r['version']) for r in window}) != len(window):
        raise StewardError("The linked page lists this version more than once. Open the publisher page.")
    # A published release with no notes leaves a known gap, so only the exact target is claimed.
    complete = bounded and all(r['notes'].strip() for r in window)
    chosen = sorted(window if complete else targets, key=lambda r: version(r['version']))
    blocks = ['Version ' + r['version'] + '\n' + r['notes'] for r in chosen]
    older = ''.join(block + '\n\n' for block in blocks[:-1])
    notes = fit_target(older, blocks[-1], LIMIT)
    labels = [r['version'] for r in chosen]
    # fit_target keeps the target and drops the oldest intervening releases first. A release dropped from
    # the saved text is not evidence, so the capture lists only what remains and no longer claims the interval.
    kept = present(notes, labels[:-1]) + labels[-1:]
    return {'url': ELLESMERE, 'notes': notes, 'versions': kept,
            'coverage': 'published_interval' if complete and kept == labels else 'target_release_only',
            'reader_version': READER_VERSION,
            'truncated': len(older) + len(blocks[-1]) > LIMIT or any(len(r['notes']) >= LIMIT for r in chosen)}


def present(text, labels):
    """The labels whose notes still start a whole block in text: at its start or after a blank line.

    The label must be followed by its line break, so 9.9 never matches a block for 9.9.1."""
    return [label for label in labels
            if re.search(r'(?:\A|\n\n)Version ' + re.escape(label) + r'\n', text)]


OMITTED = '[Earlier release notes omitted from this excerpt.]\n\n'


def fit_target(older, target, limit, lead='', attribution=''):
    """lead + attribution + older + target within limit, never dropping the selected target first.

    older holds the intervening releases oldest first, each ending in a blank line. When the text is
    too long the attribution and target are kept, then the lead (the release's own notes), then the
    newest whole intervening releases; the oldest intervening material is dropped first and marked."""
    if len(lead) + len(attribution) + len(older) + len(target) <= limit:
        return lead + attribution + older + target
    marker = OMITTED if older else ''
    room = limit - len(attribution) - len(marker)
    if room <= 0:
        return (attribution + target)[:limit]
    target = target[:room]
    room -= len(target)
    lead = lead[:room]
    room -= len(lead)
    kept = older
    if len(older) > room:
        tail = older[len(older) - room:] if room > 0 else ''
        cut = tail.find('\n\nVersion ')  # Start at a whole release, never mid-release.
        kept = tail[cut + 2:] if cut >= 0 else ''
    return lead + attribution + (marker if kept != older else '') + kept + target


def valid_capture(linked, start, end):
    """True only for this reader's capture of this page for this exact installed-to-target interval.

    A cache from another reader, another page, another target, or an interval it does not bound is
    not evidence for this release, however recently it was written."""
    if not isinstance(linked, dict) or linked.get('reader_version') != READER_VERSION:
        return False
    if str(linked.get('url', '')).rstrip('/') != ELLESMERE or not isinstance(linked.get('notes'), str) \
            or not linked['notes'].strip():
        return False
    labels = linked.get('versions')
    if not isinstance(labels, list) or not labels or not all(isinstance(v, str) for v in labels):
        return False
    parsed, start, end = [version(v) for v in labels], version(start), version(end)
    if end is None or None in parsed or len(set(parsed)) != len(parsed) or max(parsed) != end:
        return False
    if linked.get('coverage') == 'published_interval':
        return start is not None and start < end and all(start < v <= end for v in parsed)
    # A target-only capture may keep some newer intervening releases whose older neighbors were dropped,
    # but it always includes the target and never anything outside the installed-to-target interval.
    return linked.get('coverage') == 'target_release_only' and end in parsed \
        and (parsed == [end] or all((start is None or start < v) and v <= end for v in parsed))


def attach(row, linked):
    """Keep the release's own notes and append the separately attributed linked capture."""
    return {**row, 'linked_notes': linked, 'status': 'captured',
            'truncated': bool(row.get('truncated')) or bool(linked.get('truncated')),
            'notes': (str(row.get('notes', '')) + '\n\nPublisher patch notes: ' + ELLESMERE
                      + '\nCoverage: ' + linked['coverage'] + '\n' + linked['notes'])}


def cache_path(home, start, end):
    return Path(home) / 'publisher-notes' / (identity([READER_VERSION, ELLESMERE, start, end]) + '.json')


def cached_capture(home, start, end, fresh=True):
    """A valid capture for this exact interval, or None.

    With fresh (reading notes again), an expired cache is not fresh evidence and is refetched. Without it
    (keeping notes the user already read with a selection or its history), the stored capture still
    describes this exact interval however old the file is."""
    try:
        cache = safe_path(cache_path(home, start, end))
        if not cache.is_file() or cache.stat().st_size > 8 * LIMIT:
            return None
        if fresh and time.time() - cache.stat().st_mtime >= CACHE_SECONDS:
            return None
        linked = read_json(cache)
    except (OSError, ValueError, StewardError):
        return None
    return linked if valid_capture(linked, start, end) else None


def read_ellesmere(home, start, end):
    from portable_steward.publisher_browser import detect, firefox_session, is_challenge, Chromium
    available = detect()
    preference = Path(home) / 'browser-preference.json'
    preferred = read_json(preference).get('browser') if preference.exists() else None
    if preferred:
        available = [b for b in available if b['name'] == preferred]
    if not available:
        raise StewardError('No supported browser is available to read the linked notes. Open the publisher page.')
    browser = available[0]  # Never change browsers in response to a verification page.
    scratch = Path(home) / 'publisher-scratch'
    scratch.mkdir(parents=True, exist_ok=True)

    def collect(evaluate, headers=lambda: None):
        deadline, clicks, previous = time.monotonic() + 25, 0, -1
        while time.monotonic() < deadline:
            page = evaluate(PAGE) or {}
            if page.get('url') in (None, '', 'about:blank'):
                time.sleep(.3); continue
            if page.get('url', '').rstrip('/') != ELLESMERE:
                raise StewardError('The patch-notes page redirected. Open the publisher link to continue.')
            rows = page.get('rows') or []
            if rows:
                if (version(start) is None or any(version(r.get('version')) == version(start) for r in rows)
                        or not page.get('more') or clicks >= 20):
                    return select(rows, start, end)
                if len(rows) != previous:
                    evaluate(OLDER); previous = len(rows); clicks += 1
            elif is_challenge(headers(), page.get('text', ''), page.get('title', '')):
                # AW-CF-S0: the shared classifier: `cf-mitigated` (Chromium) first, then the page itself.
                raise StewardError('The publisher requires browser verification. Open the linked patch-notes page.')
            time.sleep(.3)
        raise StewardError('The linked notes could not be read in time. Open the publisher page.')

    with tempfile.TemporaryDirectory(prefix='notes-', dir=scratch, ignore_cleanup_errors=True) as temp:
        if browser['family'] == 'firefox':
            with firefox_session(browser) as (command, session):
                command('POST', f'/session/{session}/url', {'url': ELLESMERE})
                result = collect(lambda js: command('POST', f'/session/{session}/execute/sync',
                                                     {'script': 'return ' + js, 'args': []}))
        else:
            session = Chromium(browser, Path(temp) / 'profile')
            try:
                session.call('Page.navigate', {'url': ELLESMERE}, page=True)
                result = collect(lambda js: session.call('Runtime.evaluate', {'expression': js, 'returnByValue': True}, page=True).get('result', {}).get('value'),
                                 lambda: session.documents[-1]['headers'] if session.documents else None)
            finally:
                session.close()
    return result | {'browser': browser['name'], 'fetched_at': datetime.now(timezone.utc).isoformat(),
                     'reader_version': READER_VERSION}


def enrich(entries, home, progress):
    """Keep original release notes and attach separately attributed linked notes."""
    result = []
    for original in entries:
        row = dict(original)
        if not LINK.search(str(row.get('notes', ''))) and str(row.get('url', '')).rstrip('/') != ELLESMERE:
            result.append(row); continue
        if valid_capture(row.get('linked_notes'), row.get('from_version'), row.get('to_version')):
            result.append(row); continue  # Notes saved with the selection are already attached.
        progress('reading_notes', message=f"Reading linked patch notes for {row.get('name', 'addon')}")
        try:
            # Only a recent capture of this page for this exact interval is reused; anything else is refetched.
            linked = cached_capture(home, row.get('from_version'), row.get('to_version'))
            if linked is None:
                linked = read_ellesmere(home, row.get('from_version'), row.get('to_version'))
                if not valid_capture(linked, row.get('from_version'), row.get('to_version')):
                    raise StewardError('The linked page did not identify notes for this exact version. Open the publisher page.')
                write_json(cache_path(home, row.get('from_version'), row.get('to_version')), linked)
            row = attach(row, linked)
        except (StewardError, OSError, ValueError, KeyError, TypeError) as error:
            row['linked_notes'] = {'url': ELLESMERE, 'status': 'unavailable',
                                   'message': str(error) if isinstance(error, StewardError) else
                                   'The linked notes are unavailable. Open the publisher page or retry.',
                                   'reader_version': READER_VERSION}
        result.append(row)
    return result
