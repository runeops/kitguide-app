import { describe, expect, it, vi } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import { DetailNav, LibraryViewOptions, StatusText, VersionText } from './LibraryControls';
import { DEFAULT_VIEW, columnLabels, detailNav, rowCursor } from './libraryView';
vi.mock('@tauri-apps/api/core', () => ({ invoke: vi.fn() }));
vi.mock('@tauri-apps/api/event', () => ({ listen: vi.fn() }));

const longVersion = 'v11.0.2-forever-release-candidate-build-20261126-with-an-unusually-long-label';
const ids = ['alpha', 'bravo', 'charlie'];
const names = new Map([['alpha', 'Alpha'], ['bravo', 'Bravo'], ['charlie', 'Charlie']]);
const nav = (id: string, list = ids) => renderToStaticMarkup(<DetailNav nav={detailNav(list, rowCursor(ids, id))} name={names.get(id)!} names={names} blocked={false} onStep={() => {}} />);

describe('AW-27 LibraryControls', () => {
  it('keeps the end buttons focusable with aria-disabled and names the target or the end', () => {
    const first = nav('alpha');
    expect(first).toContain('aria-disabled="true" aria-label="Previous addon: none, this is the first shown addon"');
    expect(first).toContain('aria-disabled="false" aria-label="Next addon: Bravo"');
    expect(first).not.toMatch(/<button[^>]* disabled=""/);
    expect(first).toContain('role="status" aria-atomic="true">Alpha · 1 of 3 shown addons</span>');
    const last = nav('charlie');
    expect(last).toContain('aria-label="Previous addon: Bravo"');
    expect(last).toContain('aria-disabled="true" aria-label="Next addon: none, this is the last shown addon"');
    const removed = nav('bravo', ['alpha', 'charlie']);
    expect(removed).toContain('Bravo · No longer in the shown list · 2 shown addons');
    expect(removed).toContain('aria-label="Previous addon: Alpha"');
    expect(removed).toContain('aria-label="Next addon: Charlie"');
    const blocked = renderToStaticMarkup(<DetailNav nav={detailNav(ids, rowCursor(ids, 'bravo'))} name="Bravo" names={names} blocked onStep={() => {}} />);
    expect(blocked.match(/aria-disabled="true"/g)).toHaveLength(2);
  });

  it('names the surviving original neighbours of a removed row, not the rows at its old index', () => {
    const before = ['alpha', 'bravo', 'charlie', 'delta', 'echo', 'foxtrot'];
    const six = new Map(before.map(id => [id, id[0].toUpperCase() + id.slice(1)]));
    const render = (list: string[]) => renderToStaticMarkup(<DetailNav nav={detailNav(list, rowCursor(before, 'delta'))} name="Delta" names={six} blocked={false} onStep={() => {}} />);
    const thinned = render(['charlie', 'echo', 'foxtrot']);
    expect(thinned).toContain('aria-disabled="false" aria-label="Previous addon: Charlie"');
    expect(thinned).toContain('aria-disabled="false" aria-label="Next addon: Echo"');
    expect(thinned).not.toContain('Foxtrot');
    const unrelated = render(['xray', 'yankee']);
    expect(unrelated).toContain('aria-disabled="true" aria-label="Previous addon: none, this is the first shown addon"');
    expect(unrelated).toContain('aria-disabled="true" aria-label="Next addon: none, this is the last shown addon"');
    expect(unrelated).toContain('Delta · No longer in the shown list · 2 shown addons');
  });

  it('shortens a compact version visually and keeps the full text for screen readers', () => {
    const compact = renderToStaticMarkup(<VersionText version={longVersion} density="compact" />);
    expect(compact).toContain(`<span class="sr-only">${longVersion}</span>`);
    expect(compact).toContain(`aria-hidden="true" title="${longVersion}"`);
    expect(renderToStaticMarkup(<VersionText version={longVersion} density="comfortable" />)).toBe(longVersion);
  });

  it('states status in words with a decorative glyph', () => {
    const html = renderToStaticMarkup(<StatusText status={{ text: 'Choose manually', icon: '!', tone: 'attention' }} />);
    expect(html).toBe('<small class="row-status attention" data-tone="attention"><span aria-hidden="true">! </span>Choose manually</small>');
  });

  it('offers only optional columns and both densities', () => {
    const html = renderToStaticMarkup(<LibraryViewOptions view={{ ...DEFAULT_VIEW, hidden: ['notes'] }} onChange={() => {}} />);
    for (const label of Object.values(columnLabels)) expect(html).toContain(label);
    expect(html.match(/type="checkbox"/g)).toHaveLength(3);
    expect(html.match(/type="radio"/g)).toHaveLength(2);
    expect(html).toContain('Name, version, status, selection and actions always stay visible.');
  });
});
