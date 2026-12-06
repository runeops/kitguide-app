import type { BriefSource, ChangeNote, NoteCoverage as Coverage } from './api';

export const coverageLabels: Record<Coverage, string> = {
  exact_release: 'Notes for this release only',
  published_interval: 'Publisher notes for the installed-to-target interval',
  external_link: 'Publisher link only',
  uncaptured: 'No publisher notes captured',
};

export type CoverageNote = Pick<ChangeNote, 'notes' | 'url' | 'coverage' | 'coverage_reason' | 'truncated' | 'versions' | 'captured_at'>;

const ellesmereLink = /https:\/\/(?:www\.)?ellesmereui\.com\/patch-notes/i;
const isCoverage = (value: unknown): value is Coverage =>
  typeof value === 'string' && Object.prototype.hasOwnProperty.call(coverageLabels, value);

/** The engine's classification is authoritative. Without a known one, claim no more than the text shows:
 * a link with a few words is a link, not release notes, and only the engine can bound an interval. */
export function noteCoverage(note: CoverageNote): Coverage {
  if (isCoverage(note.coverage)) return note.coverage;
  const text = (note.notes ?? '').trim();
  const prose = text.replace(/https?:\/\/\S+/gi, ' ').replace(/[^\p{L}\p{N}]+/gu, ' ').trim();
  const linkOnly = ellesmereLink.test(text) || (/https?:\/\//i.test(text) && prose.length < 40);
  if (text && !linkOnly) return 'exact_release';
  return text || note.url ? 'external_link' : 'uncaptured';
}

const escapeRegExp = (value: string) => value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

/** The listed versions whose notes are still a whole block of the saved text: at its start, after a blank
 * line, or right after the publisher attribution's Coverage line. 9.9 never matches a block for 9.9.1.
 * Without saved text there is nothing to check against, so the engine's list is shown as recorded. */
export function coveredVersions(versions: string[] | undefined, notes?: string): string[] {
  const labels = Array.isArray(versions) ? versions.filter((label): label is string => typeof label === 'string') : [];
  if (typeof notes !== 'string') return labels;
  const text = notes.replace(/\r\n/g, '\n');
  return labels.filter(label => new RegExp(`(?:^|\\n\\n|\\nCoverage: [a-z_]+\\n)Version ${escapeRegExp(label)}\\n`).test(text));
}

export function NoteCoverage({note}: {note: CoverageNote}) {
  const coverage = noteCoverage(note);
  const captured = note.captured_at ? new Date(note.captured_at) : null;
  // A saved row may list a release its excerpt dropped; only releases still in the text are advertised.
  const covers = coverage === 'published_interval' ? coveredVersions(note.versions, note.notes ?? '') : [];
  return <>
    <small className="note-coverage">{coverageLabels[coverage]}{note.truncated && ' · Excerpt'}</small>
    {!!covers.length && <small className="note-coverage">Covers {covers.join(', ')}</small>}
    {note.coverage_reason && coverage === note.coverage && <small className="note-coverage">{note.coverage_reason}</small>}
    {captured && !Number.isNaN(captured.getTime()) && <small className="note-coverage">Saved from the publisher page {captured.toLocaleDateString()}</small>}
  </>;
}

const publicLink = (value?: string) => typeof value === 'string' && /^https:\/\/[^\s\\]+$/i.test(value) ? value : '';

/** The sources an optional AI brief was written from, so its prose always points back at the publisher notes. */
export function BriefSources({sources, onOpen}: {sources?: BriefSource[]; onOpen: (url: string) => void}) {
  if (!sources?.length) return null;
  return <section aria-label="AI brief sources">
    <h3>Sources</h3>
    <ul className="change-history">{sources.map((source, index) => {
      const url = publicLink(source.url) || publicLink(source.release_url);
      const coverage = isCoverage(source.coverage) ? source.coverage : null;
      // Sources carry no saved text; the engine lists only the versions still in the excerpt it read.
      const covers = coverage === 'published_interval' ? coveredVersions(source.versions) : [];
      return <li key={index}>
        <strong>{source.name || 'Addon'}</strong>{(source.from_version || source.to_version) && ` · ${source.from_version || 'unknown'} → ${source.to_version || 'unknown'}`}
        <small className="note-coverage">{coverage ? coverageLabels[coverage] : 'Coverage not recorded'}</small>
        {!!covers.length && <small className="note-coverage">Covers {covers.join(', ')}</small>}
        {url && <button className="text-button" onClick={() => onOpen(url)}>{url} ↗</button>}
      </li>;
    })}</ul>
  </section>;
}
