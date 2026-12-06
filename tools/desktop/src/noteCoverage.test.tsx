import { describe, expect, it } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import { BriefSources, NoteCoverage, coverageLabels, coveredVersions, noteCoverage } from './noteCoverage';
import type { CoverageNote } from './noteCoverage';

// The Python engine classifies coverage (tests/test_change_history.py, tests/test_public_changelogs.py).
// The display must repeat that classification and, without one, never claim more than the saved text.
const ELLESMERE = 'https://ellesmereui.com/patch-notes';
const RELEASE = 'https://github.com/example/addon/releases/tag/v3';
const render = (note: CoverageNote) => renderToStaticMarkup(<NoteCoverage note={note}/>);

describe('NoteCoverage', () => {
  it('shows the engine classification for each coverage kind', () => {
    const cases: CoverageNote[] = [
      {notes: 'Fixed the map', url: RELEASE, coverage: 'exact_release', coverage_reason: 'Intermediate versions are not covered.'},
      {notes: 'Version 2.0\nA\n\nVersion 3.0\nB', url: ELLESMERE, coverage: 'published_interval', versions: ['2.0', '3.0']},
      {notes: `See ${ELLESMERE}`, url: ELLESMERE, coverage: 'external_link'},
      {notes: '', url: '', coverage: 'uncaptured'},
    ];
    for (const note of cases) {
      expect(noteCoverage(note)).toBe(note.coverage);
      expect(render(note)).toContain(coverageLabels[note.coverage!]);
    }
    expect(render(cases[0])).toContain('Intermediate versions are not covered.');
    expect(render(cases[1])).toContain('Covers 2.0, 3.0');
  });

  it('never relabels engine coverage, even when the text looks like more', () => {
    const linkOnly = {notes: 'Version 2.0\nLots of text that looks like notes', url: ELLESMERE, coverage: 'external_link' as const};
    expect(noteCoverage(linkOnly)).toBe('external_link');
    const exact = {notes: 'Version 2.0\nA\n\nVersion 3.0\nB', url: RELEASE, coverage: 'exact_release' as const, versions: ['3.0']};
    expect(render(exact)).not.toContain(coverageLabels.published_interval);
    expect(render(exact)).not.toContain('Covers');
  });

  it('marks an excerpt and never promotes a latest-release excerpt to an interval', () => {
    const excerpt = {notes: 'x'.repeat(7000), url: RELEASE, coverage: 'exact_release' as const, truncated: true};
    expect(render(excerpt)).toContain(`${coverageLabels.exact_release} · Excerpt`);
    const unclassified = {notes: 'Latest release notes\n'.repeat(400), url: RELEASE, truncated: true};
    expect(noteCoverage(unclassified)).toBe('exact_release');
    expect(render(unclassified)).toContain('· Excerpt');
    expect(render(unclassified)).not.toContain(coverageLabels.published_interval);
  });

  it('without an engine classification, treats a link-only note as a link, not release notes', () => {
    expect(noteCoverage({notes: `Read patch notes: ${ELLESMERE}.`, url: RELEASE})).toBe('external_link');
    expect(noteCoverage({notes: `Fixed bugs and more at ${ELLESMERE}`, url: RELEASE})).toBe('external_link');
    expect(noteCoverage({notes: 'Full changelog: https://github.com/example/addon/compare/v2...v3', url: RELEASE})).toBe('external_link');
    expect(noteCoverage({notes: '', url: RELEASE})).toBe('external_link');
    expect(noteCoverage({notes: '', url: ''})).toBe('uncaptured');
    expect(noteCoverage({notes: 'Fixed the world map tooltip and the quest tracker scaling.', url: RELEASE})).toBe('exact_release');
  });

  it('ignores an unknown coverage value instead of rendering a blank or invented label', () => {
    const forged = {notes: `See ${ELLESMERE}`, url: ELLESMERE, coverage: 'complete_changelog' as never,
      coverage_reason: 'Every skipped version is covered.', versions: ['1.0', '2.0', '3.0']};
    expect(noteCoverage(forged)).toBe('external_link');
    const html = render(forged);
    expect(html).toContain(coverageLabels.external_link);
    expect(html).not.toContain('Every skipped version');
    expect(html).not.toContain('Covers');
  });

  it('never advertises a release that a saved excerpt dropped, keeping the engine label', () => {
    // An already-saved history row from before the engine checked its excerpt.
    const saved = {notes: `See ${ELLESMERE}\n\nPublisher patch notes: ${ELLESMERE}\nCoverage: published_interval\n`
      + '[Earlier release notes omitted from this excerpt.]\n\nVersion 3.0\nTarget notes',
      url: ELLESMERE, coverage: 'published_interval' as const, versions: ['2.0', '3.0'], truncated: true};
    const html = render(saved);
    expect(html).toContain(coverageLabels.published_interval);
    expect(html).toContain('Covers 3.0<');
    expect(html).not.toContain('2.0');
    // A block right after the attribution counts, and a version never matches a longer one's block.
    const whole = {...saved, notes: `Publisher patch notes: ${ELLESMERE}\nCoverage: published_interval\nVersion 9.9.1\nA\n\nVersion 9.9.2\nB`,
      versions: ['9.9', '9.9.1', '9.9.2']};
    expect(render(whole)).toContain('Covers 9.9.1, 9.9.2<');
    expect(coveredVersions(['9.9', '9.9.1'], 'Version 9.9.1\nA')).toEqual(['9.9.1']);
    expect(coveredVersions(['2.0'], 'mentions Version 2.0\nin passing')).toEqual([]);
  });

  it('shows when saved notes were captured, for offline review', () => {
    const html = render({notes: 'A', url: ELLESMERE, coverage: 'published_interval', versions: ['3.0'], captured_at: '2026-11-26T00:00:00+00:00'});
    expect(html).toContain('Saved from the publisher page');
    expect(render({notes: 'A', url: RELEASE, coverage: 'exact_release', captured_at: 'not a date'})).not.toContain('Saved from');
  });
});

describe('BriefSources', () => {
  const sources = (value: Parameters<typeof BriefSources>[0]['sources']) =>
    renderToStaticMarkup(<BriefSources sources={value} onOpen={() => undefined}/>);

  it('lists each source the brief was written from, with versions, coverage and its public link', () => {
    const html = sources([
      {name: 'EllesmereUI', from_version: '1.0', to_version: '3.0', coverage: 'published_interval', versions: ['2.0', '3.0'],
       url: ELLESMERE, release_url: 'https://github.com/EllesmereGaming/EllesmereUI/releases/tag/3.0'},
      {name: 'Example', from_version: '1', to_version: '3', coverage: 'exact_release', url: '', release_url: RELEASE},
    ]);
    expect(html).toContain('Sources');
    expect(html).toContain('EllesmereUI');
    expect(html).toContain('1.0 → 3.0');
    expect(html).toContain(coverageLabels.published_interval);
    expect(html).toContain('Covers 2.0, 3.0');
    expect(html).toContain(`${ELLESMERE} ↗`);
    expect(html).toContain(coverageLabels.exact_release);
    expect(html).toContain(`${RELEASE} ↗`);  // Falls back to the release page when no notes page was captured.
  });

  it('renders nothing without sources and never shows a non-public link or invented coverage', () => {
    expect(sources(undefined)).toBe('');
    expect(sources([])).toBe('');
    const html = sources([{name: 'Local', to_version: '2', coverage: 'complete_changelog' as never, versions: ['1', '2'], url: 'file:///C:/AddOns'}]);
    expect(html).toContain('Coverage not recorded');
    expect(html).not.toContain('Covers');
    expect(html).not.toContain('file:');
  });
});
