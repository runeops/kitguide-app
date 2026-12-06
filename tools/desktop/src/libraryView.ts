// AW-27: compact rows, remembered optional columns, keyboard/detail continuity and narrow layouts
// for the Updates and Collection lists. Pure helpers: no React, and no DOM globals at import time.
//
// Lifecycle × state invariants (each cell is exercised by libraryView.test.ts):
// 1 Density ('comfortable' | 'compact')
//   Stored values are read only by readStoredDensity: exactly 'comfortable' or 'compact', anything else
//   (missing, legacy, other case/whitespace, non-string, corrupted) → 'comfortable'.
//   persisted 'compact' → 'compact' after reload; getItem/setItem/storage getter throwing → read
//   fails closed to the default, write reports false; nothing throws into the UI.
// 2 Optional columns (OPTIONAL_COLUMNS allow-list; storage holds the *hidden* keys as JSON)
//   Stored values are read only by readStoredHidden and fail closed as a whole value: not a string, bad
//   JSON, not an array, any non-string, unknown, duplicate or essential key → the default (nothing
//   hidden). No entry is salvaged from an invalid value. Essential columns (name, status, version,
//   actions, select) are not in the allow-list, so no stored value can hide them. New optional columns
//   therefore default to shown. canonicalHidden is the separate in-memory tidy-up for lists the app
//   builds itself (toggleColumn, saveView); storage reads never go through it.
// 3 Keyboard & detail focus (row ids and surviving neighbours, never stale indexes)
//   open: each row's always-enabled "Details & changes" button (Enter/Space, click) is its focus target.
//   Next/Previous: over the currently shown (filtered) rows; disabled at the ends, no wrap. The ends use
//     aria-disabled, so the focused control stays focused; labels name the target or the end.
//   A RowCursor remembers the shown order from when its row was last present. Every path below
//   resolves a removed row through placeRow, which only ever picks rows from that remembered order:
//     Previous = the closest surviving row that was above it, Next = the closest surviving row that
//     was below it, focus = Next, else Previous, else null (the list heading). Rows that are new since
//     the row was last present are never picked. When the row is shown again, normal stepping resumes.
//   current row leaves the shown list while open: the detail keeps its snapshot (AW-05 release-changed
//     notice disables release actions); Next/Previous are placeRow's surviving neighbours.
//   close (Escape, ×, or an action): focus returns to the invoking control if it is still in the page,
//     else the originating row's target, else placeRow's focus neighbour, else the list heading.
//   rows removed while a row control has focus and no dialog is open: the same returnFocusId/placeRow.
// 4 Narrow layout & long versions
//   ≤1080px and ≤800px, either density, every optional column on: actions wrap inside the row and
//   never overflow horizontally. Compact rows shorten long versions in the middle; the full text stays
//   in the title, the screen-reader text, the row's accessible labels and the detail heading.
//   Comfortable rows keep AW-05 whole wrapping.
// 5 Screen readers & non-colour status
//   selection counts: one formatter (selection.ts selectionCounts, singular/plural via `plural`) in a
//   polite, atomic role=status region; hidden-by-filter choices are counted and named there.
//   row status: rowStatus() gives text plus an aria-hidden glyph; tone only adds colour.
// Must not regress: AW-05 exact selection review, stale-choice notice and row marker, release-changed
//   detail notice, existing role=status/alert regions, and the dialog's Escape/close rules.
import { elapsedAge } from './api';
import type { Addon } from './api';
import { needsAttention, plural, releaseText } from './selection';

export type Density = 'comfortable' | 'compact';
export const DENSITIES: readonly Density[] = ['comfortable', 'compact'];
export const DEFAULT_DENSITY: Density = 'comfortable';

export const OPTIONAL_COLUMNS = ['notes', 'source', 'packages'] as const;
export type OptionalColumn = typeof OPTIONAL_COLUMNS[number];
export const ESSENTIAL_COLUMNS = ['name', 'status', 'version', 'actions', 'select'] as const;
export const columnLabels: Record<OptionalColumn, string> = {
  notes: 'Change notes excerpt', source: 'Publisher name', packages: 'Package details',
};
export type LibraryView = { density: Density; hidden: readonly OptionalColumn[] };
export const DEFAULT_VIEW: LibraryView = { density: DEFAULT_DENSITY, hidden: [] };
export const STORAGE_KEYS = { density: 'addonwell.rowDensity', hidden: 'addonwell.hiddenColumns' } as const;

const isDensity = (value: unknown): value is Density => (DENSITIES as readonly unknown[]).includes(value);
const isOptionalColumn = (value: unknown): value is OptionalColumn => (OPTIONAL_COLUMNS as readonly unknown[]).includes(value);

// ---- Strict storage parsers: the only way stored values are read. Whole value valid, or the default. ----

/** Exactly 'comfortable' or 'compact'; anything else is the default. */
export function readStoredDensity(raw: unknown): Density {
  return isDensity(raw) ? raw : DEFAULT_DENSITY;
}

/**
 * A JSON array of distinct allow-listed optional keys (order carries no meaning), returned in canonical
 * order. Anything else — not a string, bad JSON, not an array, or any non-string, unknown, essential or
 * duplicate entry — is the default (nothing hidden); no entry of an invalid value is kept.
 */
export function readStoredHidden(raw: unknown): OptionalColumn[] {
  if (typeof raw !== 'string') return [];
  let value: unknown;
  try { value = JSON.parse(raw); } catch { return []; }
  if (!Array.isArray(value) || !value.every(isOptionalColumn) || new Set(value).size !== value.length) return [];
  return OPTIONAL_COLUMNS.filter(key => value.includes(key));
}

// ---- In-memory normalization: only for values the app builds itself, never for storage reads. ----

/** Tidies an app-built hidden list: allow-listed keys, once each, in canonical order. */
export function canonicalHidden(hidden: readonly unknown[]): OptionalColumn[] {
  return OPTIONAL_COLUMNS.filter(key => hidden.includes(key));
}
/** The stored form of an app-built hidden list; readStoredHidden reads it back unchanged. */
export const serializeHidden = (hidden: readonly unknown[]) => JSON.stringify(canonicalHidden(hidden));

export type StorageLike = { getItem(key: string): unknown; setItem(key: string, value: string): void };
export type SafeStore = { read(key: string): string | null; write(key: string, value: string): boolean };

/** Wraps an injectable storage getter; unavailable or throwing storage reads null and writes false. */
export function safeStore(get: () => StorageLike | null | undefined): SafeStore {
  return {
    read(key) {
      try { const value = get()?.getItem(key); return typeof value === 'string' ? value : null; } catch { return null; }
    },
    write(key, value) {
      try { const storage = get(); if (!storage) return false; storage.setItem(key, value); return true; } catch { return false; }
    },
  };
}

export function loadView(store: SafeStore): LibraryView {
  return { density: readStoredDensity(store.read(STORAGE_KEYS.density)), hidden: readStoredHidden(store.read(STORAGE_KEYS.hidden)) };
}

/** Normalizes the in-memory view before writing, so storage only ever holds values loadView reads back unchanged. */
export function saveView(store: SafeStore, view: LibraryView): LibraryView {
  const next = { density: isDensity(view.density) ? view.density : DEFAULT_DENSITY, hidden: canonicalHidden(view.hidden) };
  store.write(STORAGE_KEYS.density, next.density);
  store.write(STORAGE_KEYS.hidden, serializeHidden(next.hidden));
  return next;
}

export const shows = (view: LibraryView, column: OptionalColumn) => !view.hidden.includes(column);
export function toggleColumn(view: LibraryView, column: OptionalColumn): LibraryView {
  return { ...view, hidden: canonicalHidden(shows(view, column) ? [...view.hidden, column] : view.hidden.filter(key => key !== column)) };
}
export function tableClass(view: LibraryView): string {
  return ['addon-table', view.density === 'compact' && 'density-compact', !shows(view, 'notes') && 'no-notes'].filter(Boolean).join(' ');
}

// ---- Rows, detail navigation and focus return (by id) ----

/**
 * A row id with the shown order from when that row was last present (`order` always contains `id`).
 * There is no index: a removed row is resolved only through the surviving rows of `order` (placeRow).
 */
export type RowCursor = { id: string; order: readonly string[] };
/** origin: the row a dialog was opened from. current: the row the detail view shows (browsing only). */
export type RowFocus = { origin: RowCursor; current: RowCursor | null };

/** A cursor for `id` over the shown ids. A row that is not shown gets no known neighbours. */
export const rowCursor = (ids: readonly string[], id: string): RowCursor => ({ id, order: ids.includes(id) ? [...ids] : [id] });

const sameIds = (a: readonly string[], b: readonly string[]) => a.length === b.length && a.every((id, i) => id === b[i]);

/** Refreshes a cursor's remembered order while its row is shown; a removed row keeps its last order. Same object if unchanged. */
export function locate(ids: readonly string[], cursor: RowCursor): RowCursor {
  return !ids.includes(cursor.id) || sameIds(ids, cursor.order) ? cursor : { id: cursor.id, order: [...ids] };
}
export function trackRows(ids: readonly string[], focus: RowFocus | null): RowFocus | null {
  if (!focus) return focus;
  const origin = locate(ids, focus.origin), current = focus.current && locate(ids, focus.current);
  return origin === focus.origin && current === focus.current ? focus : { origin, current };
}

/** Where a cursor's row sits in the shown ids, or which surviving neighbours stand in for it. */
export type RowPlace = { present: boolean; index: number; previous: string | null; next: string | null; focus: string | null };

/**
 * The one resolver for detail Next/Previous and every focus return.
 * Present row: its current neighbours, and focus stays on it.
 * Removed row: previous = the closest row above it in its remembered order that is still shown, next = the
 * closest such row below it, focus = next, else previous, else null (the list heading). Rows outside the
 * remembered order (new since the row was last shown) are never chosen.
 */
export function placeRow(ids: readonly string[], cursor: RowCursor | null | undefined): RowPlace {
  if (!cursor) return { present: false, index: -1, previous: null, next: null, focus: null };
  const found = ids.indexOf(cursor.id);
  if (found >= 0) return { present: true, index: found, previous: ids[found - 1] ?? null, next: ids[found + 1] ?? null, focus: cursor.id };
  const shown = new Set(ids), at = cursor.order.indexOf(cursor.id);
  const above = at < 0 ? [] : cursor.order.slice(0, at).reverse(), below = at < 0 ? [] : cursor.order.slice(at + 1);
  const previous = above.find(id => shown.has(id)) ?? null, next = below.find(id => shown.has(id)) ?? null;
  return { present: false, index: -1, previous, next, focus: next ?? previous };
}

export type DetailNav = {
  previous: string | null; next: string | null; present: boolean; index: number; total: number; position: string;
};

/** Neighbours over the shown ids (placeRow). Disabled at the ends (no wrap). */
export function detailNav(ids: readonly string[], cursor: RowCursor | null): DetailNav {
  const total = ids.length;
  const shown = `${total} shown ${plural(total, 'addon')}`;
  const { present, index, previous, next } = placeRow(ids, cursor);
  const position = !cursor ? shown : present ? `${index + 1} of ${shown}`
    : total ? `No longer in the shown list · ${shown}` : 'No addons are shown now';
  return { previous, next, present, index, total, position };
}

export function stepLabel(direction: 'previous' | 'next', target: string | null): string {
  const word = direction === 'next' ? 'Next' : 'Previous';
  if (target) return `${word} addon: ${target}`;
  return `${word} addon: none, this is the ${direction === 'next' ? 'last' : 'first'} shown addon`;
}

/** The row's detail button: keeps its visible words and adds the full release, however the row shortens it. */
export const detailLabel = (row: Addon) => `Details & changes: ${row.name} ${releaseText(row)}`;

/** Where focus returns (placeRow): the row itself, else its surviving neighbour below, else above, else null (the list heading). */
export const returnFocusId = (ids: readonly string[], origin: RowCursor | null | undefined): string | null => placeRow(ids, origin).focus;

// ---- Non-colour status and long versions ----

export type StatusTone = 'available' | 'last-seen' | 'current' | 'attention' | 'neutral';
export type RowStatus = { text: string; icon: string; tone: StatusTone };

/** The row's status in words; the glyph is decorative and the tone only adds colour. */
export function rowStatus(row: Addon, checkedAt?: string, now = Date.now()): RowStatus {
  if (row.candidate) {
    const beta = row.candidate.beta ? ' · Beta' : '';
    if (row.status === 'Last seen') return { text: `Last seen · ${elapsedAge(row.last_seen_at || checkedAt, now)}${beta}`, icon: '◷', tone: 'last-seen' };
    return { text: `Available update${beta}`, icon: '↑', tone: 'available' };
  }
  if (row.presence_mismatches?.length) return { text: 'Folder presence changed', icon: '⚠', tone: 'attention' };
  if (row.status === 'Current') return { text: 'Up to date', icon: '✓', tone: 'current' };
  if (row.status === 'Not checked') return { text: 'Not checked yet', icon: '?', tone: 'neutral' };
  if (needsAttention(row)) return { text: row.status, icon: '!', tone: 'attention' };
  return { text: row.status || 'Status not recorded', icon: '•', tone: 'neutral' };
}

export const VERSION_LIMIT = 24;
export type VersionDisplay = { text: string; full: string; truncated: boolean };

/** Compact rows shorten long versions in the middle (start and build suffix stay); `full` is never shortened. */
export function versionDisplay(version: string | null | undefined, density: Density, limit = VERSION_LIMIT): VersionDisplay {
  const full = version || '';
  if (density !== 'compact' || full.length <= limit) return { text: full, full, truncated: false };
  const tail = Math.floor((limit - 1) / 3), head = limit - 1 - tail;
  return { text: `${full.slice(0, head)}…${full.slice(-tail)}`, full, truncated: true };
}
