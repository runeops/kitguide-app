/// <reference types="vite/client" />
import app from './App.tsx?raw';
import { describe, expect, it, vi } from 'vitest';
import {
  batchLabel, checkboxLabel, clearSelection, dropStale, hiddenChoices, hiddenNames, hiddenSearchText, isSelected, isStale,
  reconcileSelection, releaseChanged, removeLabel, removePayload, removeSelectedText, reviewFor, selectAllAvailable, selectShown,
  selectionCounts, selectionIdentity, selectionState, shownRows, sourceLabel, staleChoices, toggleRow, updatePayload,
  updateRowLabel, updateSelectedText,
} from './selection';
import type { Selection, SelectionPage } from './selection';
import type { Addon, Release } from './api';
vi.mock('@tauri-apps/api/core', () => ({ invoke: vi.fn() }));
vi.mock('@tauri-apps/api/event', () => ({ listen: vi.fn() }));

const release = (version: string, extra: Partial<Release> = {}): Release =>
  ({ id: `${version}-file`, version, name: `${version}.zip`, beta: false, notes: '', changelog_url: '', url: '', ...extra });
const addon = (id: string, extra: Partial<Addon> = {}): Addon => ({
  id, name: id[0].toUpperCase() + id.slice(1), version: '1.0', source: `https://github.com/author/${id}`, folders: [id],
  status: 'Available', reason: '', notes: '', changelog_url: '', candidate: release('2.0'), ...extra,
});
const longVersion = 'v11.0.2-forever-release-candidate-build-20261126-with-an-unusually-long-label';
const alpha = addon('alpha');
// A CurseForge publisher whose download goes through the manual/browser route still joins the same exact selection.
const bravo = addon('bravo', { source: 'https://www.curseforge.com/wow/addons/bravo-tools', candidate: release('3.1', { provider: 'curseforge', name: 'Bravo-3.1.zip' }) });
const charlie = addon('charlie', { candidate: release(longVersion, { tag: 'release-candidate' }) });
// Not eligible: up to date, or needing a manual publisher check. The desktop has no user-hold field (that is AW-24).
const current = addon('delta', { status: 'Current', candidate: null });
const manualCheck = addon('echo', { status: 'Choose manually', candidate: null });
const packages = [alpha, bravo, charlie, current, manualCheck];

function view(selection: Selection, page: SelectionPage = 'updates', search = '', list = packages) {
  const rows = shownRows(page, list, search);
  const state = selectionState(page, list, rows, selection);
  return { rows, state, review: reviewFor(state, rows) };
}
const ids = (rows: { id: string }[]) => rows.map(row => row.id);
const choose = (...rows: Addon[]) => rows.reduce<Selection>((selection, row) => toggleRow(selection, row), new Map());

describe('AW-05 exact selection through filters', () => {
  it('changing the search never adds ids or substitutes a release into an existing choice', () => {
    const selection = choose(alpha);
    for (const search of ['', 'bra', 'zzz', 'curseforge', 'ALPHA']) {
      const { state } = view(selection, 'updates', search);
      expect(ids(state.picked)).toEqual(['alpha']);
      expect([...selection.entries()]).toEqual([['alpha', selectionIdentity(alpha)]]);
    }
    // A selection never changes as a side effect of computing the view.
    expect(selection.size).toBe(1);
  });

  it('Select shown adds only visible eligible rows and keeps hidden choices', () => {
    const selected = selectShown(choose(charlie), 'updates', shownRows('updates', packages, 'bravo'));
    expect([...selected.keys()].sort()).toEqual(['bravo', 'charlie']);
    expect(selected.get('charlie')).toBe(selectionIdentity(charlie));
    const { state } = view(selected, 'updates', 'bravo');
    expect(ids(state.hidden)).toEqual(['charlie']);
    // The attention row is shown on Updates but is not selectable there.
    expect([...selectShown(new Map(), 'updates', shownRows('updates', packages, '')).keys()]).not.toContain('echo');
  });

  it('Select all available never includes ineligible rows, regardless of filter', () => {
    const all = selectAllAvailable(new Map(), packages);
    expect([...all.keys()]).toEqual(['alpha', 'bravo', 'charlie']);
    expect(all.has('delta')).toBe(false);
    expect(all.has('echo')).toBe(false);
    // Collection-page "Select shown" can choose an up-to-date row for removal, but it is never submitted as an update.
    const collection = selectShown(new Map(), 'collection', shownRows('collection', packages, 'delta'));
    const { state } = view(collection, 'collection', 'delta');
    expect(ids(state.selectedRows)).toEqual(['delta']);
    expect(state.picked).toEqual([]);
    expect(state.canUpdateSelected).toBe(false);
  });

  it('a Collection choice with no update stays selected and named when a search hides it, and only Remove submits it', () => {
    const selection = selectShown(new Map(), 'collection', shownRows('collection', packages, 'delta'));
    expect([...selection.keys()]).toEqual(['delta']);
    const { rows, state, review } = view(selection, 'collection', 'alpha');
    expect(ids(rows)).toEqual(['alpha']);
    // Still selected and named as hidden on Collection.
    expect(ids(state.selectedRows)).toEqual(['delta']);
    expect(ids(state.hiddenRows)).toEqual(['delta']);
    expect(ids(hiddenChoices(state, 'collection'))).toEqual(['delta']);
    expect(hiddenNames(state, 'collection')).toBe('Delta 1.0');
    expect(hiddenSearchText(state, 'collection')).toBe('1 selected addon is hidden by this search and still selected: Delta 1.0.');
    expect(selectionCounts(state, 'collection')).toBe('0 selected for update · 1 update shown · 0 selected outside the current filter · 1 collection addon selected (1 outside the current filter)');
    expect(review.remove).toEqual([expect.objectContaining({ id: 'delta', name: 'Delta', release: '1.0', hidden: true })]);
    expect(removeSelectedText(state)).toBe('Remove selected (1 · 1 hidden by filter)');
    expect(removeLabel(review.remove)).toBe('Remove selected, 1 addon: Delta 1.0 (hidden by filter)');
    expect(removePayload(state)).toEqual({ keys: ['delta'] });
    // Never an update: not picked, not counted as a hidden update, not in the payload.
    expect(state.picked).toEqual([]);
    expect(state.hidden).toEqual([]);
    expect(review.selected).toEqual([]);
    expect(updateSelectedText(state)).toBe('Update Selected (0)');
    expect(updatePayload(state.picked, 'fp').keys).toEqual([]);
    expect(hiddenChoices(state, 'updates')).toEqual([]);
    expect(hiddenSearchText(state, 'updates')).toBe('');
  });

  it('Collection names hidden updates and hidden up-to-date choices together; Update Selected counts only the updates', () => {
    const selection = choose(alpha, current);
    const { state, review } = view(selection, 'collection', 'bravo');
    expect(ids(state.hidden)).toEqual(['alpha']);
    expect(ids(state.hiddenRows)).toEqual(['alpha', 'delta']);
    expect(updateSelectedText(state)).toBe('Update Selected (1 · 1 hidden by filter)');
    expect(hiddenNames(state, 'collection')).toBe('Alpha 1.0 → 2.0, Delta 1.0');
    expect(hiddenNames(state, 'updates')).toBe('Alpha 1.0 → 2.0');
    expect(ids(review.remove)).toEqual(removePayload(state).keys);
    expect(updatePayload(state.picked, 'fp').keys).toEqual(['alpha']);
  });

  it('Clear clears the selection only; the filter and its rows are unchanged', () => {
    const before = view(choose(alpha, bravo), 'updates', 'bra');
    const after = view(clearSelection(), 'updates', 'bra');
    expect(ids(after.rows)).toEqual(ids(before.rows));
    expect(after.state.picked).toEqual([]);
  });

  it('keeps counts honest and submits exactly the hidden choices when everything is filtered out', () => {
    const selection = choose(alpha, charlie);
    const { rows, state, review } = view(selection, 'updates', 'no such addon');
    expect(rows).toEqual([]);
    expect(selectionCounts(state, 'updates')).toBe('2 selected for update · 0 updates shown · 2 selected outside the current filter');
    expect(updateSelectedText(state)).toBe('Update Selected (2 · 2 hidden by filter)');
    expect(state.canUpdateSelected).toBe(true);
    expect(review.selected.map(entry => [entry.id, entry.hidden])).toEqual([['alpha', true], ['charlie', true]]);
    expect(updatePayload(state.picked, 'fp-1').keys).toEqual(['alpha', 'charlie']);
  });
});

describe('AW-05 refreshed candidates and holds', () => {
  const refreshed = [alpha, { ...bravo, candidate: release('3.2', { provider: 'curseforge' }) }, charlie, current, manualCheck];

  it('a refreshed candidate invalidates that choice and disables Update Selected until it is reviewed', () => {
    const selection = reconcileSelection(choose(alpha, bravo), refreshed);
    expect(selection.get('bravo')).toBeNull();
    expect(selection.get('alpha')).toBe(selectionIdentity(alpha));
    const { state, review } = view(selection, 'updates', '', refreshed);
    expect(state.stale).toEqual([{ id: 'bravo', name: 'Bravo', missing: false }]);
    expect(state.canUpdateSelected).toBe(false);
    expect(ids(review.selected)).toEqual(['alpha']);
    expect(isStale(selection, refreshed[1])).toBe(true);
    expect(isSelected(selection, refreshed[1])).toBe(false);
    expect(checkboxLabel(refreshed[1], selection)).toBe('Select Bravo again: the chosen release changed. Now 1.0 → 3.2 from CurseForge · bravo-tools');
  });

  it('bulk selection never re-chooses a changed release; only its own row or dropping it does', () => {
    const selection = reconcileSelection(choose(alpha, bravo), refreshed);
    expect(selectAllAvailable(selection, refreshed).get('bravo')).toBeNull();
    expect(selectShown(selection, 'updates', shownRows('updates', refreshed, '')).get('bravo')).toBeNull();
    const dropped = dropStale(selection, refreshed);
    expect([...dropped.keys()]).toEqual(['alpha']);
    expect(view(dropped, 'updates', '', refreshed).state.canUpdateSelected).toBe(true);
    const rechosen = toggleRow(selection, refreshed[1]);
    expect(rechosen.get('bravo')).toBe(selectionIdentity(refreshed[1]));
    expect(updatePayload(view(rechosen, 'updates', '', refreshed).state.picked, 'fp-2').keys).toEqual(['alpha', 'bravo']);
  });

  it('an eligibility change (now current, or removed) is stale too, and installed choices are forgotten', () => {
    const later = [{ ...alpha, status: 'Current', candidate: null }, bravo];
    const selection = reconcileSelection(choose(alpha, bravo, charlie), later, new Set(['bravo']));
    expect([...selection.entries()]).toEqual([['alpha', null], ['charlie', null]]);
    expect(staleChoices(selection, later)).toEqual([
      { id: 'alpha', name: 'Alpha', missing: false }, { id: 'charlie', name: 'charlie', missing: true }]);
  });

  it('reading notes or details refreshes without dropping or widening an unchanged selection', () => {
    const selection = choose(alpha, charlie);
    const again = reconcileSelection(selection, packages.map(row => ({ ...row, notes: 'Read just now' })));
    expect([...again.entries()]).toEqual([...selection.entries()]);
  });

  it('details opened before an eligibility or candidate change report the release changed', () => {
    expect(releaseChanged(bravo, packages)).toBe(false);
    expect(releaseChanged(bravo, refreshed)).toBe(true);
    expect(releaseChanged(alpha, [{ ...alpha, status: 'Check unavailable' }])).toBe(true);
    expect(releaseChanged(alpha, [])).toBe(true);
    expect(releaseChanged(null, packages)).toBe(false);
  });
});

describe('AW-05 review, accessible labels and submitted keys agree', () => {
  it('lists the same ids, names, versions and sources as the payload, including a manual route', () => {
    const selection = choose(alpha, bravo, charlie);
    const { state, review } = view(selection, 'updates', 'alpha');
    const payload = updatePayload(state.picked, 'collection-fingerprint', false, true);
    expect(payload).toEqual({ keys: ['alpha', 'bravo', 'charlie'], fingerprint: 'collection-fingerprint', play: false, brief: true });
    expect(ids(review.selected)).toEqual(payload.keys);
    const label = batchLabel('Update Selected', review.selected);
    expect(label).toBe(`Update Selected, 3 addons: Alpha 1.0 → 2.0 from GitHub · author/alpha; Bravo 1.0 → 3.1 from CurseForge · bravo-tools; Charlie 1.0 → ${longVersion} from GitHub · author/charlie`);
    for (const entry of review.selected) {
      expect(label).toContain(`${entry.name} ${entry.release} from ${entry.source}`);
      expect(checkboxLabel(state.picked.find(row => row.id === entry.id)!, selection)).toContain(`${entry.release} from ${entry.source}`);
    }
    expect(review.selected.find(entry => entry.id === 'bravo')).toMatchObject({ file: 'Bravo-3.1.zip', hidden: true });
    expect(ids(review.all)).toEqual(updatePayload(state.updates, 'collection-fingerprint').keys);
    expect(batchLabel('Update All', review.all)).toContain('Charlie');
  });

  it('keeps long version labels whole and names the exact source', () => {
    const entry = reviewFor(view(choose(charlie)).state, []).selected[0];
    expect(entry.release).toBe(`1.0 → ${longVersion}`);
    expect(entry.file).toBe(`${longVersion}.zip · tag release-candidate`);
    expect(updateRowLabel(charlie)).toBe(`Update Charlie 1.0 → ${longVersion} from GitHub · author/charlie`);
    expect(sourceLabel('https://www.curseforge.com/wow/addons/deadly-boss-mods')).toBe('CurseForge · deadly-boss-mods');
    expect(sourceLabel('Local ZIP')).toBe('Imported ZIP');
    expect(checkboxLabel(current, new Map())).toBe('Select Delta 1.0 from GitHub · author/delta, no update chosen');
  });

  it('every filter, sort and recheck sequence submits exactly the reviewed ids', () => {
    let selection: Selection = new Map();
    selection = selectShown(selection, 'updates', shownRows('updates', packages, 'alp'));
    selection = selectShown(selection, 'updates', shownRows('updates', packages, 'zzz'));
    selection = toggleRow(selection, charlie);
    const reordered = [...packages].reverse();
    selection = reconcileSelection(selection, reordered);
    const { state, review } = view(selection, 'collection', 'charlie', reordered);
    expect(new Set(updatePayload(state.picked, 'fp').keys)).toEqual(new Set(['alpha', 'charlie']));
    expect(ids(review.selected)).toEqual(updatePayload(state.picked, 'fp').keys);
  });
});

describe('AW-05 App wiring', () => {
  it('derives the toolbar, review and payload from the shared selection module', () => {
    expect(app).not.toMatch(/const selectionIdentity = /);
    expect(app).toContain("const selection = selectionState(listPage, packages, rows, selected);");
    expect(app).toContain("await startJob('update', updatePayload(choices, data.fingerprint, play, brief));");
    expect(app).toContain("disabled={busy || !liveGame || !selection.canUpdateSelected || data.pending} aria-label={batchLabel('Update Selected', review.selected)} onClick={() => void update(pickedUpdates)}");
    expect(app).toContain("aria-label={batchLabel('Update All', review.all)} onClick={() => void update(updates)}");
    expect(app).toContain('setSelected(old => reconcileSelection(old, snapshot.packages, installed));');
    expect(app).toContain("setSelected(old => selectShown(old, listPage, rows))");
    expect(app).toContain("setSelected(old => selectAllAvailable(old, packages))");
    expect(app).toContain("setSelected(clearSelection())");
  });

  it('marks stale choices on the row and in the notice, and names hidden choices', () => {
    expect(app).toContain("className={isStale(selected, row) ? 'addon-row stale-choice' : 'addon-row'}");
    expect(app).toContain('Chosen release changed · not selected');
    expect(app).toContain('aria-label={checkboxLabel(row, selected)}');
    expect(app).toContain('Drop changed choices');
    expect(app).toContain('const hiddenSelected = hiddenChoices(selection, listPage);');
    expect(app).toContain('Outside the filter: {hiddenNames(selection, listPage)}');
    expect(app).toContain('{hiddenSelected.length > 0 && <p>{hiddenSearchText(selection, listPage)}</p>}');
    expect(app).toContain('data-update-key={entry.id}');
  });

  it('reviews and confirms the exact Collection removal, naming hidden addons with no update', () => {
    // The review opens for a removal-only selection, and lists every key Remove selected submits.
    expect(app).toContain("(listPage === 'collection' && review.remove.length > 0)) && <details className=\"selection-review\">");
    expect(app).toContain('data-remove-key={entry.id}');
    expect(app).toContain("{entry.hidden && ' · Hidden by the current filter'}");
    expect(app).toContain("aria-label={removeLabel(review.remove)} onClick={() => { setPlan(null); setRemoving(review.remove); setModal('remove'); void run(() => request<Plan>('remove_plan', removePayload(selection)), setPlan); }}>{removeSelectedText(selection)}</button>");
    expect(app).not.toContain("request<Plan>('remove_plan', { keys: selectedRows.map(");
    // The confirmation names the addons it was opened for, not only their folders.
    expect(app).toContain("{modal === 'remove' && <><p>You chose {removing.length}");
    expect(app).toContain('<ul aria-label="Addons this removes">{removing.map(entry =>');
  });

  it('keeps release-changing actions disabled while changed details are open', () => {
    expect(app).toContain('const chosenReleaseChanged = releaseChanged(chosenAddon, packages);');
    expect(app.match(/disabled=\{busy \|\| chosenReleaseChanged\}/g)).toHaveLength(3);
    expect(app).toContain('This release changed while the details were open.');
  });
});
