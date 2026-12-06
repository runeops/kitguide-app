/// <reference types="vite/client" />
import app from './App.tsx?raw';
import source from './libraryView.ts?raw';
import focusHook from './useRowFocus.ts?raw';
// @ts-expect-error -- Vitest runs on Node; the desktop tsconfig carries no Node types (same as jobResults.test.ts).
import { readFileSync } from 'node:fs';
import { describe, expect, it, vi } from 'vitest';
import {
  DEFAULT_VIEW, DENSITIES, ESSENTIAL_COLUMNS, OPTIONAL_COLUMNS, STORAGE_KEYS, VERSION_LIMIT, canonicalHidden, detailLabel, detailNav,
  loadView, locate, placeRow, readStoredDensity, readStoredHidden, returnFocusId, rowCursor, rowStatus, safeStore, saveView,
  serializeHidden, shows, stepLabel, tableClass, toggleColumn, trackRows, versionDisplay,
} from './libraryView';
import type { LibraryView, OptionalColumn, RowFocus, StorageLike } from './libraryView';
import { selectionCounts, selectionState, shownRows, toggleRow } from './selection';
import type { Selection, SelectionPage } from './selection';
import type { Addon, Release } from './api';
vi.mock('@tauri-apps/api/core', () => ({ invoke: vi.fn() }));
vi.mock('@tauri-apps/api/event', () => ({ listen: vi.fn() }));
const css: string = readFileSync(new URL('./style.css', import.meta.url), 'utf8');

// ---- One shared fixture: a shown list with a very long version and every row status. ----
const NOW = Date.parse('2026-11-27T12:00:00Z');
const longVersion = 'v11.0.2-forever-release-candidate-build-20261126-with-an-unusually-long-label';
const release = (version: string, extra: Partial<Release> = {}): Release =>
  ({ id: `${version}-file`, version, name: `${version}.zip`, beta: false, notes: '', changelog_url: '', url: '', ...extra });
const addon = (id: string, extra: Partial<Addon> = {}): Addon => ({
  id, name: id[0].toUpperCase() + id.slice(1), version: '1.0', source: `https://github.com/author/${id}`, folders: [id],
  status: 'Available', reason: '', notes: '', changelog_url: '', candidate: release('2.0'), ...extra,
});
const packages: Addon[] = [
  addon('alpha'),
  addon('bravo', { status: 'Last seen', last_seen_at: '2026-11-27T09:00:00Z', candidate: release(longVersion) }),
  addon('charlie', { status: 'Available', candidate: release('3.0-beta', { beta: true }) }),
  addon('delta', { status: 'Current', candidate: null, version: longVersion }),
  addon('echo', { status: 'Choose manually', candidate: null }),
  addon('foxtrot', { status: 'Check unavailable', candidate: null }),
  addon('golf', { status: 'Current', candidate: null, presence_mismatches: [{ folder: 'Golf', state: 'missing' }] }),
  addon('hotel', { status: 'Not checked', candidate: null }),
  addon('india', { status: '', candidate: null }),
  addon('juliet', { status: 'Some future status', candidate: null }),
];
const shown = (page: SelectionPage = 'collection', search = '', list = packages) => shownRows(page, list, search).map(row => row.id);
const ids = shown();

/** A Map-backed Storage fake; `mode` makes it throw or return non-strings like a corrupted or locked store. */
function fakeStorage(initial: Record<string, unknown> = {}, mode: 'ok' | 'get-throws' | 'set-throws' = 'ok') {
  const data = new Map(Object.entries(initial));
  const storage: StorageLike & { data: Map<string, unknown> } = {
    data,
    getItem(key) { if (mode === 'get-throws') throw new Error('SecurityError'); return data.has(key) ? data.get(key) : null; },
    setItem(key, value) { if (mode === 'set-throws') throw new Error('QuotaExceededError'); data.set(key, value); },
  };
  return storage;
}

describe('AW-27 density and optional columns fail closed', () => {
  it('empty or missing storage gives the comfortable default with every optional column shown', () => {
    expect(loadView(safeStore(() => fakeStorage()))).toEqual(DEFAULT_VIEW);
    expect(loadView(safeStore(() => null))).toEqual(DEFAULT_VIEW);
    expect(loadView(safeStore(() => undefined))).toEqual(DEFAULT_VIEW);
    expect(tableClass(DEFAULT_VIEW)).toBe('addon-table');
    for (const column of OPTIONAL_COLUMNS) expect(shows(DEFAULT_VIEW, column)).toBe(true);
  });

  it('density: only the exact stored values are accepted, anything else reads as comfortable', () => {
    for (const raw of ['Compact', ' compact', 'compact ', 'COMPACT', 'dense', '', '"compact"', '1', null, undefined, 1, 0, true, {}, ['compact']]) {
      expect(readStoredDensity(raw)).toBe('comfortable');
      const store = safeStore(() => fakeStorage({ [STORAGE_KEYS.density]: raw }));
      expect(loadView(store).density).toBe('comfortable');
    }
    expect(readStoredDensity('compact')).toBe('compact');
    expect(readStoredDensity('comfortable')).toBe('comfortable');
  });

  it('hidden columns fail closed as a whole value: any invalid part means nothing is hidden', () => {
    const cases: [unknown, string[]][] = [
      // Partial corruption: one bad entry voids the whole stored value; valid entries are not salvaged.
      ['["notes",7,"unknown"]', []], ['["notes","notes"]', []], ['["name"]', []], ['["notes","name"]', []],
      ['["notes",null]', []], ['["bogus","notes","notes","source"]', []], ['["Notes","NOTES"," notes"]', []],
      ['[1,null,{},[]]', []], ['[["notes"]]', []],
      // Not an array, not JSON, or not a string at all.
      ['{"0":"notes"}', []], ['{"notes":true}', []], ['"notes"', []], ['notes', []], ['["notes"', []], ['["notes",', []],
      ['not json', []], ['null', []], ['42', []], ['', []], [7, []], [null, []], [undefined, []], [['notes'], []],
      // Valid: distinct allow-listed keys in any order, read back in canonical order.
      ['["notes"]', ['notes']], ['[]', []], ['["packages","notes"]', ['notes', 'packages']],
      ['["notes","source","packages"]', ['notes', 'source', 'packages']],
    ];
    for (const [raw, expected] of cases) {
      expect(readStoredHidden(raw), String(raw)).toEqual(expected);
      expect(loadView(safeStore(() => fakeStorage({ [STORAGE_KEYS.hidden]: raw }))).hidden).toEqual(expected);
    }
  });

  it('storage reads never go through the lenient in-memory normalization', () => {
    // The in-memory tidy-up keeps what it can; the storage parser does not.
    expect(canonicalHidden(['notes', 7, 'unknown'])).toEqual(['notes']);
    expect(readStoredHidden('["notes",7,"unknown"]')).toEqual([]);
    const load = source.slice(source.indexOf('export function loadView'), source.indexOf('export function saveView'));
    expect(load).toContain('readStoredDensity(store.read(STORAGE_KEYS.density))');
    expect(load).toContain('readStoredHidden(store.read(STORAGE_KEYS.hidden))');
    expect(load).not.toMatch(/canonicalHidden|isDensity|JSON\.parse/);
    const strict = source.slice(source.indexOf('export function readStoredHidden'), source.indexOf('// ---- In-memory normalization'));
    expect(strict).not.toContain('canonicalHidden');
  });

  it('no stored value can hide an essential column', () => {
    for (const key of ESSENTIAL_COLUMNS) expect(OPTIONAL_COLUMNS as readonly string[]).not.toContain(key);
    const attempt = JSON.stringify([...ESSENTIAL_COLUMNS, 'checkbox', 'update', 'Update']);
    expect(readStoredHidden(attempt)).toEqual([]);
    for (const key of ESSENTIAL_COLUMNS) expect(readStoredHidden(JSON.stringify(['notes', key]))).toEqual([]);
    const view = loadView(safeStore(() => fakeStorage({ [STORAGE_KEYS.hidden]: attempt, [STORAGE_KEYS.density]: 'compact' })));
    expect(view).toEqual({ density: 'compact', hidden: [] });
    expect(canonicalHidden([...ESSENTIAL_COLUMNS, ...OPTIONAL_COLUMNS])).toEqual([...OPTIONAL_COLUMNS]);
    // The App renders name, version, status, selection and actions without consulting the view.
    const row = app.slice(app.indexOf('{rows.map(row => <article'), app.indexOf('</article>)}'));
    expect(row.match(/shows\(libraryView, '(\w+)'\)/g)?.map(match => match.split("'")[1]).sort()).toEqual(['notes', 'packages', 'source']);
    // Each optional guard wraps exactly its own element, so nothing essential sits inside one.
    expect(row).toContain("{shows(libraryView, 'source') && <small title={row.source}>{sourceLabel(row.source)}</small>}");
    expect(row).toContain("{shows(libraryView, 'packages') && <AddonModules modules={row.modules || []} family={row.family} folders={row.folders}/>}");
    expect(row).toMatch(/\{shows\(libraryView, 'notes'\) && <div className="changes"><p>[^<]*<\/p><\/div>\}/);
    for (const essential of ['aria-label={checkboxLabel(row, selected)}', '<strong>{row.name}</strong>', '<StatusText status={rowStatus(row, data.checked_at)} />',
      'aria-label={updateRowLabel(row)}', 'aria-label={detailLabel(row)}', 'Edit publisher URL']) expect(row).toContain(essential);
  });

  it('throwing or unavailable storage never throws: reads fall back, writes report failure', () => {
    const throwingGetter = safeStore(() => { throw new Error('localStorage is disabled'); });
    expect(loadView(throwingGetter)).toEqual(DEFAULT_VIEW);
    expect(throwingGetter.write('x', 'y')).toBe(false);
    expect(loadView(safeStore(() => fakeStorage({ [STORAGE_KEYS.density]: 'compact' }, 'get-throws')))).toEqual(DEFAULT_VIEW);
    const readOnly = fakeStorage({}, 'set-throws');
    const store = safeStore(() => readOnly);
    const compact: LibraryView = { density: 'compact', hidden: ['notes'] };
    expect(() => saveView(store, compact)).not.toThrow();
    expect(saveView(store, compact)).toEqual(compact);
    expect(store.write('x', 'y')).toBe(false);
    expect(safeStore(() => null).write('x', 'y')).toBe(false);
  });

  it('persisted compact rows and hidden columns round-trip through a reload', () => {
    const storage = fakeStorage();
    const store = safeStore(() => storage);
    let view: LibraryView = DEFAULT_VIEW;
    view = toggleColumn(view, 'packages');
    view = toggleColumn(view, 'notes');
    view = saveView(store, { ...view, density: 'compact' });
    expect(storage.data.get(STORAGE_KEYS.density)).toBe('compact');
    expect(storage.data.get(STORAGE_KEYS.hidden)).toBe('["notes","packages"]');
    const reloaded = loadView(safeStore(() => storage));
    expect(reloaded).toEqual({ density: 'compact', hidden: ['notes', 'packages'] });
    expect(tableClass(reloaded)).toBe('addon-table density-compact no-notes');
    expect(shows(reloaded, 'source')).toBe(true);
    // Showing a column again is remembered too; saving normalizes a malformed in-memory view.
    expect(loadView(safeStore(() => storage))).toEqual(reloaded);
    saveView(store, toggleColumn(reloaded, 'notes'));
    expect(loadView(store).hidden).toEqual(['packages']);
    saveView(store, { density: 'wide' as never, hidden: ['notes', 'notes', 'name' as never] });
    expect(loadView(store)).toEqual({ density: 'comfortable', hidden: ['notes'] });
    expect(serializeHidden(['source', 'bogus', 'source'])).toBe('["source"]');
  });

  it('every view saveView writes is read back identically by the strict parsers', () => {
    const subsets = OPTIONAL_COLUMNS.reduce<OptionalColumn[][]>((all, key) => [...all, ...all.map(set => [...set, key])], [[]]);
    expect(subsets).toHaveLength(2 ** OPTIONAL_COLUMNS.length);
    for (const density of DENSITIES) for (const hidden of subsets) for (const order of [hidden, [...hidden].reverse()]) {
      const storage = fakeStorage();
      const saved = saveView(safeStore(() => storage), { density, hidden: order });
      expect(saved).toEqual({ density, hidden });
      expect(readStoredDensity(storage.data.get(STORAGE_KEYS.density))).toBe(saved.density);
      expect(readStoredHidden(storage.data.get(STORAGE_KEYS.hidden))).toEqual(saved.hidden);
      expect(loadView(safeStore(() => storage))).toEqual(saved);
      // Saving what was loaded writes the very same strings.
      const again = fakeStorage();
      saveView(safeStore(() => again), loadView(safeStore(() => storage)));
      expect(again.data).toEqual(storage.data);
    }
  });
});

describe('AW-27 detail Next/Previous over the shown rows', () => {
  const at = (id: string) => rowCursor(ids, id);

  it('steps by id at the start, middle and end, disabled at the ends with no wrap', () => {
    const start = detailNav(ids, at('alpha'));
    expect(start).toMatchObject({ previous: null, next: 'bravo', present: true, index: 0, total: 10, position: '1 of 10 shown addons' });
    const middle = detailNav(ids, at('echo'));
    expect(middle).toMatchObject({ previous: 'delta', next: 'foxtrot', position: '5 of 10 shown addons' });
    const end = detailNav(ids, at('juliet'));
    expect(end).toMatchObject({ previous: 'india', next: null, position: '10 of 10 shown addons' });
    expect(stepLabel('previous', null)).toBe('Previous addon: none, this is the first shown addon');
    expect(stepLabel('next', null)).toBe('Next addon: none, this is the last shown addon');
    expect(stepLabel('next', 'Bravo')).toBe('Next addon: Bravo');
    expect(detailNav(['alpha'], rowCursor(['alpha'], 'alpha')).position).toBe('1 of 1 shown addon');
    expect(detailNav(ids, null)).toMatchObject({ previous: null, next: null, present: false });
  });

  it('follows the filtered list, not a stale index', () => {
    const filtered = shown('updates');           // Available/Last seen first, then rows needing attention.
    expect(filtered).toEqual(['alpha', 'bravo', 'charlie', 'echo', 'foxtrot']);
    const cursor = rowCursor(ids, 'echo');       // Index 4 in the full Collection list.
    expect(detailNav(filtered, cursor)).toMatchObject({ previous: 'charlie', next: 'foxtrot', index: 3 });
    const reordered = [...ids].reverse();
    expect(detailNav(reordered, cursor)).toMatchObject({ previous: 'foxtrot', next: 'delta' });
  });

  it('resolves neighbours when the current row is filtered or refreshed out while the detail is open', () => {
    let focus: RowFocus | null = { origin: rowCursor(ids, 'charlie'), current: rowCursor(ids, 'delta') };
    const without = ids.filter(id => id !== 'delta');
    focus = trackRows(without, focus)!;
    expect(focus.current).toEqual({ id: 'delta', order: ids });  // Keeps the order it was last shown in.
    expect(detailNav(without, focus.current)).toMatchObject({ present: false, previous: 'charlie', next: 'echo',
      position: 'No longer in the shown list · 9 shown addons' });
    // The removed row was last: Previous is its closest surviving row above, Next is off.
    expect(detailNav(['alpha', 'bravo'], rowCursor(ids, 'juliet'))).toMatchObject({ previous: 'bravo', next: null });
    // The removed row was first.
    expect(detailNav(['bravo', 'charlie'], rowCursor(ids, 'alpha'))).toMatchObject({ previous: null, next: 'bravo' });
    // Nothing left to show.
    expect(detailNav([], focus.current)).toMatchObject({ previous: null, next: null, total: 0, position: 'No addons are shown now' });
  });

  it('tracks positions while rows stay shown and returns the same state when nothing moved', () => {
    const focus: RowFocus = { origin: rowCursor(ids, 'echo'), current: null };
    expect(trackRows(ids, focus)).toBe(focus);
    expect(trackRows(ids, null)).toBeNull();
    const reordered = ['echo', ...ids.filter(id => id !== 'echo')];
    const moved = trackRows(reordered, focus)!;
    expect(moved.origin).toEqual({ id: 'echo', order: reordered });
    expect(trackRows([...reordered], moved)).toBe(moved);  // Equal order, new array: unchanged.
    const cursor = rowCursor(ids, 'gone');
    expect(cursor).toEqual({ id: 'gone', order: ['gone'] });  // Not shown: no known neighbours.
    expect(locate(ids, cursor)).toBe(cursor);
  });
});

describe('AW-27 a removed row resolves by its surviving original neighbours, never by a stale index', () => {
  // One fixture: [A..F] with D's details open (current) after opening from D (origin).
  const before = ['a', 'b', 'c', 'd', 'e', 'f'];
  const open = (): RowFocus => ({ origin: rowCursor(before, 'd'), current: rowCursor(before, 'd') });
  /** What each path sees after a refresh: the App's trackRows runs after the render that shows the new list. */
  const after = (list: string[], focus = open()) => {
    const nav = detailNav(list, focus.current);
    const closed = returnFocusId(list, focus.origin);  // Dialog close.
    const tracked = trackRows(list, focus)!;
    return { nav, closed, tracked, place: placeRow(list, focus.current) };
  };

  it('earlier and later rows removed with D: Previous is C, Next is E, focus goes to E (below first)', () => {
    const { nav, closed, place } = after(['c', 'e', 'f']);
    expect(nav).toMatchObject({ present: false, previous: 'c', next: 'e', index: -1, position: 'No longer in the shown list · 3 shown addons' });
    expect(closed).toBe('e');
    expect(place.focus).toBe('e');
    // The stale index (3) would have pointed past the list's end at F; nothing resolves to F here.
    expect([nav.previous, nav.next, closed]).not.toContain('f');
  });

  it('only rows above removed, only rows below removed, and both sides thinned', () => {
    expect(after(['e', 'f'])).toMatchObject({ nav: { previous: null, next: 'e' }, closed: 'e' });
    expect(after(['a', 'b', 'c'])).toMatchObject({ nav: { previous: 'c', next: null }, closed: 'c' });
    expect(after(['a', 'f'])).toMatchObject({ nav: { previous: 'a', next: 'f' }, closed: 'f' });
    expect(after(['b'])).toMatchObject({ nav: { previous: 'b', next: null }, closed: 'b' });
  });

  it('new rows are never chosen ahead of a surviving original neighbour', () => {
    expect(after(['c', 'x', 'y', 'e'])).toMatchObject({ nav: { previous: 'c', next: 'e' }, closed: 'e' });
    expect(after(['x', 'a', 'y'])).toMatchObject({ nav: { previous: 'a', next: null }, closed: 'a' });
    // A survivor that moved keeps its original side.
    expect(after(['f', 'x', 'b'])).toMatchObject({ nav: { previous: 'b', next: 'f' }, closed: 'f' });
  });

  it('all original neighbours gone but unrelated new rows shown: no neighbour, focus goes to the list heading', () => {
    const { nav, closed } = after(['x', 'y', 'z']);
    expect(nav).toMatchObject({ present: false, previous: null, next: null, position: 'No longer in the shown list · 3 shown addons' });
    expect(closed).toBeNull();
  });

  it('empty list: no neighbours, no focus target', () => {
    const { nav, closed } = after([]);
    expect(nav).toMatchObject({ previous: null, next: null, total: 0, position: 'No addons are shown now' });
    expect(closed).toBeNull();
  });

  it('while removed, later refreshes keep the original order; when D reappears normal stepping resumes', () => {
    let focus = after(['c', 'e', 'f']).tracked;
    expect(focus).toEqual(open());  // Removed: the remembered order is not replaced by the new list.
    focus = after(['e', 'x', 'f'], focus).tracked;
    expect(detailNav(['e', 'x', 'f'], focus.current)).toMatchObject({ previous: null, next: 'e' });
    const back = ['x', 'd', 'b'];
    expect(detailNav(back, focus.current)).toMatchObject({ present: true, previous: 'x', next: 'b', index: 1, position: '2 of 3 shown addons' });
    expect(returnFocusId(back, focus.origin)).toBe('d');
    focus = trackRows(back, focus)!;
    expect(focus.current).toEqual({ id: 'd', order: back });  // Refreshed while shown, so the next removal uses it.
    expect(detailNav(['x', 'b'], focus.current)).toMatchObject({ previous: 'x', next: 'b' });
  });

  it('a row still present resolves exactly as before: its own neighbours and itself', () => {
    expect(placeRow(before, rowCursor(before, 'd'))).toEqual({ present: true, index: 3, previous: 'c', next: 'e', focus: 'd' });
    expect(placeRow(['d', 'a'], rowCursor(before, 'd'))).toEqual({ present: true, index: 0, previous: null, next: 'a', focus: 'd' });
    expect(placeRow(before, null)).toEqual({ present: false, index: -1, previous: null, next: null, focus: null });
  });

  it('the no-dialog focus-loss path uses the same resolver over the order its row was last shown in', () => {
    // useRowFocus: onFocus takes rowCursor(shown, id); each list change while focus stays runs locate; when the
    // focused control is removed (focus falls to <body>) it calls returnFocusId on the remembered cursor.
    let focused = rowCursor(before, 'd');
    focused = locate(['b', 'c', 'd', 'e', 'f'], focused);           // A refresh while D keeps focus.
    expect(returnFocusId(['c', 'e', 'f'], focused)).toBe('e');      // D removed: its surviving neighbour below.
    expect(returnFocusId(['a', 'c', 'x'], focused)).toBe('c');      // Nothing below survived: above.
    expect(returnFocusId(['a', 'x'], focused)).toBeNull();          // A was dropped from the remembered order.
    // The hook routes every focus decision through returnFocusId/locate and never reads an index.
    expect(focusHook).toContain('const id = returnFocusId(shown.current, origin);');
    expect(focusHook).toContain('else focused.current = locate(ids, last);');
    expect(focusHook).toContain('focused.current = id ? rowCursor(shown.current, id) : null;');
    for (const text of [focusHook, source]) expect(text).not.toMatch(/\.index\b(?!Of)/);
  });
});

describe('AW-27 focus returns to the originating row', () => {
  it('prefers the originating row, then its surviving neighbour (below, else above), then the list heading', () => {
    const origin = rowCursor(ids, 'echo');
    expect(returnFocusId(ids, origin)).toBe('echo');
    // After Next/Previous the origin is still the row the detail was opened from.
    const focus: RowFocus = { origin, current: rowCursor(ids, 'juliet') };
    expect(returnFocusId(ids, focus.origin)).toBe('echo');
    // Originating row filtered out: its closest surviving neighbour below, else above.
    const without = ids.filter(id => id !== 'echo');
    expect(returnFocusId(without, trackRows(without, focus)!.origin)).toBe('foxtrot');
    expect(returnFocusId(['alpha', 'bravo'], origin)).toBe('bravo');
    // A cursor with no remembered neighbours never lands on whatever row is first.
    expect(returnFocusId(['alpha', 'bravo'], rowCursor(['alpha', 'bravo'], 'gone'))).toBeNull();
    // Empty list or no row origin: null, so focus goes to the list heading.
    expect(returnFocusId([], origin)).toBeNull();
    expect(returnFocusId(ids, null)).toBeNull();
  });

  it('the App records the origin once per dialog flow, restores focus on close and never disables the row target', () => {
    expect(app).toContain('if (!dialog.current?.open) { previousFocus.current = document.activeElement as HTMLElement; dialog.current?.showModal(); }');
    expect(app).toContain('listFocus.restore(previousFocus.current, rowFocus?.origin ?? null);');
    expect(app).toContain('<h1 ref={listFocus.heading} tabIndex={-1}>');
    const target = app.match(/<button className="text-button" ref=\{listFocus\.register\(row\.id\)\}[^>]*>/)?.[0];
    expect(target).toBeDefined();
    expect(target).not.toContain('disabled');
    // Every dialog opened from a row records that row.
    expect(app).toContain('function add(row?: Addon) { if (row) fromRow(row);');
    expect(app).toContain("onClick={() => {fromRow(row);setChosenAddon(row);setUrl(row.source);");
    expect(app).toContain('onClick={() => showDetail(row)}>Details & changes</button>');
    expect(app).toContain('<DetailNav nav={nav} name={chosenAddon.name} names={rowNames} blocked={foreground}');
    // The AW-05 release-changed notice still guards the release actions in the detail view.
    expect(app.match(/disabled=\{busy \|\| chosenReleaseChanged\}/g)).toHaveLength(3);
  });
});

describe('AW-27 selection announcements', () => {
  const view = (selection: Selection, page: SelectionPage, search = '') => {
    const rows = shownRows(page, packages, search);
    return selectionCounts(selectionState(page, packages, rows, selection), page);
  };
  const choose = (...names: string[]) => names.reduce<Selection>((selection, id) => toggleRow(selection, packages.find(row => row.id === id)!), new Map());

  it('uses one formatter with correct singular and plural forms', () => {
    expect(view(new Map(), 'updates')).toBe('0 selected for update · 3 updates shown · 0 selected outside the current filter');
    expect(view(choose('alpha'), 'updates', 'alpha')).toBe('1 selected for update · 1 update shown · 0 selected outside the current filter');
    expect(view(choose('alpha', 'bravo', 'charlie'), 'updates')).toBe('3 selected for update · 3 updates shown · 0 selected outside the current filter');
    expect(view(new Map(), 'updates', 'zzz')).toBe('0 selected for update · 0 updates shown · 0 selected outside the current filter');
  });

  it('counts hidden-by-filter choices on both pages', () => {
    expect(view(choose('alpha', 'bravo'), 'updates', 'charlie')).toBe('2 selected for update · 1 update shown · 2 selected outside the current filter');
    expect(view(choose('delta'), 'collection', 'alpha')).toBe('0 selected for update · 1 update shown · 0 selected outside the current filter · 1 collection addon selected (1 outside the current filter)');
    expect(view(choose('alpha', 'delta', 'echo'), 'collection')).toBe('1 selected for update · 3 updates shown · 0 selected outside the current filter · 3 collection addons selected (0 outside the current filter)');
  });

  it('is announced politely and atomically from the shared formatter', () => {
    expect(app).toContain('<small className="selection-count" role="status" aria-live="polite" aria-atomic="true">{selectionCounts(selection, listPage)}');
    expect(app).not.toMatch(/updates shown|collection addons selected/);
  });
});

describe('AW-27 status in words, not colour alone', () => {
  const status = (id: string) => rowStatus(packages.find(row => row.id === id)!, '2026-11-27T08:00:00Z', NOW);

  it('maps every status value to text with a decorative glyph', () => {
    expect(status('alpha')).toEqual({ text: 'Available update', icon: '↑', tone: 'available' });
    expect(status('bravo')).toEqual({ text: 'Last seen · 3 hr ago', icon: '◷', tone: 'last-seen' });
    expect(status('charlie')).toEqual({ text: 'Available update · Beta', icon: '↑', tone: 'available' });
    expect(status('delta')).toEqual({ text: 'Up to date', icon: '✓', tone: 'current' });
    expect(status('echo')).toEqual({ text: 'Choose manually', icon: '!', tone: 'attention' });
    expect(status('foxtrot')).toEqual({ text: 'Check unavailable', icon: '!', tone: 'attention' });
    expect(status('golf')).toEqual({ text: 'Folder presence changed', icon: '⚠', tone: 'attention' });
    expect(status('hotel')).toEqual({ text: 'Not checked yet', icon: '?', tone: 'neutral' });
    expect(status('india')).toEqual({ text: 'Status not recorded', icon: '•', tone: 'neutral' });
    expect(status('juliet')).toEqual({ text: 'Some future status', icon: '•', tone: 'neutral' });
    // A Last seen row with no recorded time falls back to the check time, then to an honest unknown.
    const lastSeen = { ...packages[1], last_seen_at: undefined };
    expect(rowStatus(lastSeen, '2026-11-27T11:30:00Z', NOW).text).toBe('Last seen · 30 min ago');
    expect(rowStatus(lastSeen, undefined, NOW).text).toBe('Last seen · age unknown');
  });

  it('every row in the fixture has readable status text, and tones that share a colour differ in words', () => {
    const all = packages.map(row => rowStatus(row, undefined, NOW));
    for (const value of all) expect(value.text.trim().length).toBeGreaterThan(2);
    const attention = all.filter(value => value.tone === 'attention').map(value => value.text);
    expect(new Set(attention).size).toBe(attention.length);
    // The inline status strings now live only in rowStatus.
    expect(app).not.toContain("'Up to date'");
    expect(app).not.toContain("'Available update'");
  });
});

describe('AW-27 long versions and narrow layouts', () => {
  it('compact rows shorten long versions in the middle and keep the full text', () => {
    const shortened = versionDisplay(longVersion, 'compact');
    expect(shortened.truncated).toBe(true);
    expect(shortened.text).toHaveLength(VERSION_LIMIT);
    expect(shortened.text.startsWith('v11.0.2-forever')).toBe(true);
    expect(shortened.text.endsWith('-label')).toBe(true);
    expect(shortened.text).toContain('…');
    expect(shortened.full).toBe(longVersion);
    expect(versionDisplay(longVersion, 'comfortable')).toEqual({ text: longVersion, full: longVersion, truncated: false });
    expect(versionDisplay('2.0', 'compact')).toEqual({ text: '2.0', full: '2.0', truncated: false });
    expect(versionDisplay('x'.repeat(VERSION_LIMIT), 'compact').truncated).toBe(false);
    expect(versionDisplay(undefined, 'compact')).toEqual({ text: '', full: '', truncated: false });
  });

  it('the row accessible labels and the detail heading carry the full version', () => {
    const bravo = packages[1], delta = packages[3];
    expect(detailLabel(bravo)).toBe(`Details & changes: Bravo 1.0 → ${longVersion}`);
    expect(detailLabel(delta)).toBe(`Details & changes: Delta ${longVersion}`);
    expect(app).toContain('<div className="version" title={releaseText(row)}>');
    expect(app).toContain('<h3>{chosenAddon.name} · {releaseText(chosenAddon)}</h3>');
  });

  it('keeps row actions wrapping inside the row at every breakpoint', () => {
    const rules = css.slice(css.indexOf('/* AW-27:'));
    expect(rules).toContain('.row-action{display:flex;flex-wrap:wrap;');
    expect(rules).toContain('.addon-row>*{min-width:0}');
    expect(rules).toMatch(/@media\(max-width:1080px\)\{\.addon-table\.no-notes \.table-head,\.addon-table\.no-notes \.addon-row\{grid-template-columns:/);
    expect(rules).toMatch(/@media\(max-width:800px\)\{\.addon-table\.no-notes \.addon-row\{grid-template-columns:1fr 105px\}/);
    // The base ≤800px rule still puts the actions on their own full-width line.
    expect(css).toContain('.row-action{grid-column:1/-1!important}');
    // Nothing in the AW-27 rules clips row content horizontally.
    expect(rules).not.toMatch(/\.addon-row[^{]*\{[^}]*(overflow(-x)?:hidden|white-space:nowrap)/);
  });
});
