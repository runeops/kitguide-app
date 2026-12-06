// AW-05: one exact selection shared by the Updates and Collection pages.
// Pure helpers so the review, accessible labels and submitted keys come from one source.
import { updatable } from './api';
import type { Addon } from './api';

export type SelectionPage = 'updates' | 'collection';
/** Package id → identity of the exact release the user chose; `null` once that release changed. */
export type Selection = ReadonlyMap<string, string | null>;
export type StaleChoice = { id: string; name: string; missing: boolean };
export type ReviewEntry = { id: string; name: string; from: string; to: string; release: string; source: string; file: string; hidden: boolean };

export function selectionIdentity(row: Addon): string {
  const { version, source, candidate } = row;
  return JSON.stringify([version, source, updatable(row), candidate && [
    candidate.provider, candidate.id, candidate.project_id, candidate.version, candidate.tag, candidate.name,
    candidate.url, candidate.size, candidate.sha256, candidate.sha1, candidate.md5, candidate.beta, candidate.flavour, candidate.game_version,
  ]]);
}

export const isSelected = (selection: Selection, row: Addon) => selection.get(row.id) === selectionIdentity(row);
/** Chosen earlier, but the displayed release or eligibility is no longer the one that was chosen. */
export const isStale = (selection: Selection, row: Addon) => selection.has(row.id) && !isSelected(selection, row);
export const needsAttention = (row: Addon) => ['Choose manually', 'Check unavailable'].includes(row.status);

/** Rows displayed for a page and search. Filtering only hides rows; it never edits the selection. */
export function shownRows(page: SelectionPage, packages: Addon[], search: string): Addon[] {
  const base = page === 'updates' ? [...packages.filter(updatable), ...packages.filter(needsAttention)] : packages;
  const needle = search.toLowerCase();
  return base.filter(row => `${row.name} ${row.source}`.toLowerCase().includes(needle));
}

export function staleChoices(selection: Selection, packages: Addon[]): StaleChoice[] {
  const byId = new Map(packages.map(row => [row.id, row]));
  return [...selection.keys()].flatMap(id => {
    const row = byId.get(id);
    return row && isSelected(selection, row) ? [] : [{ id, name: row?.name ?? id, missing: !row }];
  });
}

export function selectionState(page: SelectionPage, packages: Addon[], rows: Addon[], selection: Selection) {
  const shown = new Set(rows.map(row => row.id));
  const updates = packages.filter(updatable);
  const picked = updates.filter(row => isSelected(selection, row));
  const stale = staleChoices(selection, packages);
  const selectedRows = packages.filter(row => isSelected(selection, row));
  return {
    updates,
    picked,
    /** Every current choice, including Collection rows with no update; this is what Remove selected submits. */
    selectedRows,
    shownUpdates: rows.filter(updatable),
    /** Hidden selected *updates* only: what "Update Selected (N · M hidden by filter)" counts. */
    hidden: picked.filter(row => !shown.has(row.id)),
    /** Every hidden current choice, updatable or not: what Collection names before Remove selected. */
    hiddenRows: selectedRows.filter(row => !shown.has(row.id)),
    stale,
    selectable: rows.filter(row => page === 'collection' || updatable(row)),
    /** Update Selected is offered only while every choice still matches the displayed release. */
    canUpdateSelected: picked.length > 0 && stale.length === 0,
  };
}
export type SelectionState = ReturnType<typeof selectionState>;

/**
 * Adds rows that are still eligible as displayed. A changed (stale) choice is never re-chosen in bulk:
 * the user re-chooses it from its own row, or drops it, so no new release is substituted unseen.
 */
export function selectRows(selection: Selection, choices: Addon[]): Map<string, string | null> {
  const next = new Map(selection);
  for (const row of choices) if (!selection.has(row.id)) next.set(row.id, selectionIdentity(row));
  return next;
}
export const selectAllAvailable = (selection: Selection, packages: Addon[]) => selectRows(selection, packages.filter(updatable));
export const selectShown = (selection: Selection, page: SelectionPage, rows: Addon[]) =>
  selectRows(selection, rows.filter(row => page === 'collection' || updatable(row)));

/** One row's checkbox: chooses exactly its displayed release, or removes a current choice. */
export function toggleRow(selection: Selection, row: Addon): Map<string, string | null> {
  const next = new Map(selection);
  if (isSelected(selection, row)) next.delete(row.id);
  else next.set(row.id, selectionIdentity(row));
  return next;
}
export const clearSelection = () => new Map<string, string | null>();
/** Removes only the changed choices; current choices stay exactly as reviewed. */
export function dropStale(selection: Selection, packages: Addon[]): Map<string, string | null> {
  const stale = new Set(staleChoices(selection, packages).map(choice => choice.id));
  return new Map([...selection].filter(([id]) => !stale.has(id)));
}

/** After a refresh: keep matching choices, invalidate changed ones (null), forget ones this job installed. */
export function reconcileSelection(selection: Selection, packages: Addon[], installed: ReadonlySet<string> = new Set()): Selection {
  if (!selection.size) return selection;
  const current = new Map(packages.map(row => [row.id, selectionIdentity(row)]));
  const next = new Map<string, string | null>();
  for (const [id, identity] of selection) {
    if (!installed.has(id)) next.set(id, identity !== null && current.get(id) === identity ? identity : null);
  }
  return next;
}

/** The engine payload: exactly the reviewed keys, bound to the collection fingerprint they were reviewed against. */
export function updatePayload(choices: Addon[], fingerprint: string, play = false, brief = false) {
  return { keys: choices.map(row => row.id), fingerprint, play, brief };
}

/** The remove_plan payload: exactly the current choices the Collection review names, hidden or shown. */
export function removePayload(state: SelectionState) {
  return { keys: state.selectedRows.map(row => row.id) };
}

/** True when the release a details view was opened for is no longer the displayed one (candidate or eligibility). */
export function releaseChanged(chosen: Addon | null, packages: Addon[]): boolean {
  return !!chosen && !packages.some(row => row.id === chosen.id && selectionIdentity(row) === selectionIdentity(chosen));
}
export const currentRelease = (chosen: Addon | null, packages: Addon[]) => chosen && packages.find(row => row.id === chosen.id) || null;

export function sourceLabel(source: string): string {
  let url: URL;
  try { url = new URL(source); } catch { return 'Imported ZIP'; }
  const parts = url.pathname.split('/').filter(Boolean);
  if (url.hostname === 'github.com') return parts.length >= 2 ? `GitHub · ${parts[0]}/${parts[1]}` : 'GitHub';
  if (url.hostname.endsWith('curseforge.com')) {
    const slug = parts[0] === 'wow' && parts[1] === 'addons' ? parts[2] : undefined;
    return slug ? `CurseForge · ${slug}` : 'CurseForge';
  }
  return 'Imported ZIP';
}

export function releaseText(row: Addon): string {
  const from = row.version || 'Installed';
  return row.candidate ? `${from} → ${row.candidate.version}` : from;
}

export function reviewEntry(row: Addon, shown?: ReadonlySet<string>): ReviewEntry {
  const file = row.candidate ? [row.candidate.name, row.candidate.tag && row.candidate.tag !== row.candidate.version ? `tag ${row.candidate.tag}` : '']
    .filter(Boolean).join(' · ') : '';
  return { id: row.id, name: row.name, from: row.version || 'Installed', to: row.candidate?.version ?? '', release: releaseText(row),
    source: sourceLabel(row.source), file, hidden: !!shown && !shown.has(row.id) };
}

export function reviewFor(state: SelectionState, rows: Addon[]) {
  const shown = new Set(rows.map(row => row.id));
  return { selected: state.picked.map(row => reviewEntry(row, shown)), all: state.updates.map(row => reviewEntry(row, shown)),
    remove: state.selectedRows.map(row => reviewEntry(row, shown)) };
}

const entryText = (entry: ReviewEntry) => `${entry.name} ${entry.release} from ${entry.source}`;
export function batchLabel(action: 'Update Selected' | 'Update All', entries: ReviewEntry[]): string {
  if (!entries.length) return `${action}: nothing to update`;
  return `${action}, ${entries.length} ${entries.length === 1 ? 'addon' : 'addons'}: ${entries.map(entryText).join('; ')}`;
}
export function updateSelectedText(state: SelectionState): string {
  return `Update Selected (${state.picked.length}${state.hidden.length ? ` · ${state.hidden.length} hidden by filter` : ''})`;
}
/** AW-27: the one singular/plural rule for list counts. */
export const plural = (count: number, singular: string, plurals = `${singular}s`) => count === 1 ? singular : plurals;
/** The selection live region's text (AW-27: announced politely; one formatter for both list pages). */
export function selectionCounts(state: SelectionState, page: SelectionPage): string {
  const shown = state.shownUpdates.length, rows = state.selectedRows.length;
  return `${state.picked.length} selected for update · ${shown} ${plural(shown, 'update')} shown · ${state.hidden.length} selected outside the current filter`
    + (page === 'collection' ? ` · ${rows} collection ${plural(rows, 'addon')} selected (${state.hiddenRows.length} outside the current filter)` : '');
}
/** Hidden choices this page names: Updates names hidden updates; Collection names every hidden choice Remove selected would submit. */
export const hiddenChoices = (state: SelectionState, page: SelectionPage) => page === 'collection' ? state.hiddenRows : state.hidden;
export const hiddenNames = (state: SelectionState, page: SelectionPage) =>
  hiddenChoices(state, page).map(row => `${row.name} ${releaseText(row)}`).join(', ');
export function hiddenSearchText(state: SelectionState, page: SelectionPage): string {
  const count = hiddenChoices(state, page).length;
  if (!count) return '';
  const noun = page === 'collection' ? count === 1 ? 'addon is' : 'addons are' : count === 1 ? 'update is' : 'updates are';
  return `${count} selected ${noun} hidden by this search and still selected: ${hiddenNames(state, page)}.`;
}
export function removeSelectedText(state: SelectionState): string {
  return `Remove selected (${state.selectedRows.length}${state.hiddenRows.length ? ` · ${state.hiddenRows.length} hidden by filter` : ''})`;
}
export function removeLabel(entries: ReviewEntry[]): string {
  if (!entries.length) return 'Remove selected: nothing selected';
  return `Remove selected, ${entries.length} ${entries.length === 1 ? 'addon' : 'addons'}: ${entries.map(entry => `${entry.name} ${entry.release}${entry.hidden ? ' (hidden by filter)' : ''}`).join('; ')}`;
}

export function checkboxLabel(row: Addon, selection: Selection): string {
  const entry = reviewEntry(row);
  if (isStale(selection, row)) return `Select ${row.name} again: the chosen release changed. Now ${entry.release} from ${entry.source}`;
  return updatable(row) ? `Select ${row.name} update ${entry.release} from ${entry.source}` : `Select ${row.name} ${entry.release} from ${entry.source}, no update chosen`;
}
export const updateRowLabel = (row: Addon) => `Update ${entryText(reviewEntry(row))}`;
