/// <reference types="vite/client" />
import app from './App.tsx?raw';
import { describe, expect, it, vi } from 'vitest';
import { issueLabel, issueName, issueText, itemCauses, prerequisiteLines } from './issues';
import { retryButton } from './jobResults';
import type { Job, JobItem } from './api';
vi.mock('@tauri-apps/api/core', () => ({ invoke: vi.fn() }));
vi.mock('@tauri-apps/api/event', () => ({ listen: vi.fn() }));

// The engine's ISSUE_ACTIONS (tools/portable_steward/issues.py): every kind and action is worded here.
const engine: Record<string, string> = {
  publisher_interaction: 'open_publisher', incompatible_artifact: 'find_compatible_release',
  ambiguous_identity: 'choose_release', changed_files: 'review_changed_files', dependency: 'review_dependencies',
  recovery_required: 'recover', user_hold: 'review_hold', stale_selection: 'refresh_updates', game_open: 'close_game',
  ownership: 'review_ownership', invalid_archive: 'review_archive', low_space: 'free_space',
  storage_unavailable: 'check_storage', unknown: 'review_details',
};

const item = (id: string, extra: Partial<JobItem> = {}) =>
  ({ id, name: id[0].toUpperCase() + id.slice(1), from_version: '1.0', to_version: '2.0', state: 'blocked', ...extra }) as JobItem;
const mixed = {
  id: 'job-9', action: 'update', state: 'failed', phase: 'blocked', completed: 1, total: 5, message: 'Updated 1 of 5 addons.',
  items: [
    item('options', { message: 'Not installed because it requires ItemRack.', issue: { kind: 'dependency', action: 'review_dependencies', message: 'Not installed because it requires ItemRack.', requires: ['itemrack'] } }),
    item('alpha', { message: 'The ZIP has no matching Forever TOC for interface 16001.', issue: { kind: 'incompatible_artifact', action: 'find_compatible_release', message: 'The ZIP has no matching Forever TOC for interface 16001.' } }),
    item('bravo', { message: 'An owned addon folder was changed or removed outside Steward.', causes: [
      { kind: 'stale_selection', action: 'refresh_updates', message: 'Bravo changed since you chose 2.0.' },
      { kind: 'changed_files', action: 'review_changed_files', message: 'An owned addon folder was changed or removed outside Steward.' }] }),
    item('itemrack', { message: 'Downloaded ZIP differs from the publisher digest.', issue: { kind: 'invalid_archive', action: 'review_archive', message: 'Downloaded ZIP differs from the publisher digest.' } }),
    item('charlie', { state: 'installed', receipt: 'r1' }),
  ],
  prerequisites: [
    { id: 'bravo', name: 'Bravo', from_version: '1.0', to_version: '2.0', kind: 'stale_selection', action: 'refresh_updates', message: 'Bravo changed since you chose 2.0.', also: ['changed_files'] },
    { id: 'alpha', name: 'Alpha', from_version: '1.0', to_version: '2.0', kind: 'incompatible_artifact', action: 'find_compatible_release', message: 'The ZIP has no matching Forever TOC for interface 16001.', also: [] },
    { id: 'itemrack', name: 'Itemrack', from_version: '1.0', to_version: '2.0', kind: 'invalid_archive', action: 'review_archive', message: 'Downloaded ZIP differs from the publisher digest.', also: [] },
    { id: 'options', name: 'Options', from_version: '1.0', to_version: '2.0', kind: 'dependency', action: 'review_dependencies', message: 'Not installed because it requires ItemRack.', also: [], requires: ['itemrack'] },
  ],
  retry: { completed: ['charlie'], verified: {}, retryable: ['options', 'itemrack'], needs_review: ['bravo'], resolve_first: ['alpha'], blocked_by: null },
} as unknown as Job;

describe('AW-07 typed update issues', () => {
  it('words every engine kind and action, never as a generic failure', () => {
    for (const [kind, action] of Object.entries(engine)) {
      expect(issueLabel[kind], kind).toBeTruthy();
      expect(issueText[action], action).toBeTruthy();
      if (kind !== 'unknown') expect(issueLabel[kind]).not.toBe(issueLabel.unknown);
    }
    expect(issueName({ kind: 'not_a_kind' })).toBe(issueLabel.unknown);
  });

  it('only the explicit user hold is worded as the user’s choice', () => {
    for (const [kind, label] of Object.entries(issueLabel)) {
      if (kind !== 'user_hold') expect(label, kind).not.toMatch(/\bhold|held|your choice\b/i);
    }
    expect(issueLabel.user_hold).toMatch(/your choice/i);
  });

  it('an incompatible file is a file check, never a claimed in-game failure', () => {
    expect(issueText.find_compatible_release).toMatch(/not a test in WoW/);
    expect(issueText.find_compatible_release).not.toMatch(/crash|broken|fails? in game|runtime/i);
  });

  it('lists every prerequisite in the engine order, first one marked, with release and evidence', () => {
    const lines = prerequisiteLines(mixed);
    expect(lines.map(line => [line.id, line.first])).toEqual([['bravo', true], ['alpha', false], ['itemrack', false], ['options', false]]);
    expect(lines[0]).toMatchObject({ release: 'Bravo 1.0 → 2.0', label: 'Selection changed', evidence: 'Bravo changed since you chose 2.0.',
      also: ['Addon files changed outside Kitguide'] });
    expect(lines[3].after).toEqual(['Itemrack']);
    expect(lines[1].evidence).toBe('The ZIP has no matching Forever TOC for interface 16001.');
    expect(prerequisiteLines({ ...mixed, prerequisites: undefined })).toEqual([]);
  });

  it('keeps every cause on one release, falling back to the recorded issue', () => {
    expect(itemCauses(mixed.items![2]).map(cause => cause.kind)).toEqual(['stale_selection', 'changed_files']);
    expect(itemCauses(mixed.items![1]).map(cause => cause.kind)).toEqual(['incompatible_artifact']);
    expect(itemCauses(mixed.items![4])).toEqual([]);
  });

  it('an empty causes list is authoritative: a restored release is not sent back to recovery', () => {
    const restored = item('alpha', { state: 'interrupted', next_action: 'retry', causes: [],
      issue: { kind: 'recovery_required', action: 'recover', message: 'Power lost before commit' } });
    expect(itemCauses(restored)).toEqual([]);
    // Older results without `causes` still show their recorded issue.
    expect(itemCauses({ ...restored, causes: undefined }).map(cause => cause.kind)).toEqual(['recovery_required']);
  });

  it('never offers retry-everything: releases that need their own action are named and left out', () => {
    const retry = retryButton(mixed, { liveGame: true, pending: false, busy: false })!;
    expect(retry.payload.keys).toEqual(['options', 'itemrack']);
    expect(retry.resolveFirst).toEqual(['Alpha']);
    expect(retry.payload.keys).not.toContain('alpha');
    expect(retry.payload.keys).not.toContain('bravo');
    expect(retry.label).not.toMatch(/\ball\b|everything/i);
  });

  it('the result card renders the ordered prerequisites and the evidence', () => {
    expect(app).toContain('What to resolve first');
    expect(app).toContain('Resolve this first');
    expect(app).toContain('{row.evidence &&');
    expect(app).not.toContain("'Update needs review'");
  });
});
