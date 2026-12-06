/// <reference types="vite/client" />
import app from './App.tsx?raw';
import api from './api.ts?raw';
import { describe, expect, it } from 'vitest';
import { undoControls, undoInterruptedNotice, undoNeedsRecovery, undoRefusedNotice, undoSettingsNote } from './undoReview';
import type { UndoPreview } from './api';

const preview: UndoPreview = {id: 'r'.repeat(64), receipt: 'a'.repeat(32), action: 'update',
  addons: [{name: 'Example', from_version: '2', to_version: '1'}], folders: [{name: 'Example', action: 'replace'}]};

describe('AW-12 completed Undo controls', () => {
  it('offers the reviewed Undo only for a current review with no interrupted change', () => {
    expect(undoControls({pending: false, busy: false, preview, refused: false}))
      .toEqual({recoverFirst: false, showApply: true, applyDisabled: false, showRecheck: false, recheckDisabled: false, notice: null});
    const pending = undoControls({pending: true, busy: false, preview, refused: false});
    expect([pending.recoverFirst, pending.applyDisabled, pending.recheckDisabled]).toEqual([true, true, true]);
    expect(undoControls({pending: false, busy: true, preview, refused: false}).applyDisabled).toBe(true);
  });

  it('turns a refused apply into a stale review that only a recheck replaces', () => {
    const refused = undoControls({pending: false, busy: false, preview, refused: true});
    expect([refused.showApply, refused.showRecheck, refused.recheckDisabled]).toEqual([false, true, false]);
    expect(refused.notice).toBe(undoRefusedNotice);
    expect(refused.notice).toMatch(/not completed/);
    expect(refused.notice).toMatch(/Recheck this change/);
    // A refusal never reads as success.
    expect(refused.notice).not.toMatch(/restored|undone|success/i);
    const unreviewed = undoControls({pending: false, busy: false, preview: null, refused: false});
    expect([unreviewed.showApply, unreviewed.showRecheck, unreviewed.notice]).toEqual([false, true, null]);
  });

  it('routes a refusal to Recover whenever a journal is pending, whatever its error kind', async () => {
    // WoW opened between folder writes: the apply was refused as game_open, yet a journal is now recorded.
    // Routing takes only the journal read, so the refusal's kind cannot send the user to a re-review.
    const pending = await undoNeedsRecovery(async () => ({pending: {id: 'j'.repeat(32), folders: [], can_recover: true}}));
    expect(pending).toBe(true);
    const routed = undoControls({pending, busy: false, preview, refused: true});
    expect([routed.recoverFirst, routed.showApply, routed.showRecheck, routed.recheckDisabled]).toEqual([true, false, false, true]);
    expect(routed.notice).toBe(undoInterruptedNotice);
    expect(routed.notice).toMatch(/not completed/);
    expect(routed.notice).toMatch(/Review recovery/);
    expect(routed.notice).not.toMatch(/Recheck this change|restored|success/i);
    // The same game_open refusal with no journal is a fresh review, never Recover.
    const none = await undoNeedsRecovery(async () => ({pending: null}));
    const review = undoControls({pending: none, busy: false, preview, refused: true});
    expect([review.recoverFirst, review.showRecheck, review.notice]).toEqual([false, true, undoRefusedNotice]);
    // A refused preview with a journal pending offers Recover only.
    const preview_ = undoControls({pending: true, busy: false, preview: null, refused: false});
    expect([preview_.recoverFirst, preview_.showApply, preview_.showRecheck]).toEqual([true, false, false]);
    // A status that cannot be read sends the user to Recover, which reports it, not to a re-review.
    expect(await undoNeedsRecovery(async () => { throw new Error('engine stopped'); })).toBe(true);
  });

  it('names personal settings as outside Undo', () => {
    expect(undoSettingsNote).toMatch(/WTF and SavedVariables\) are not changed/);
  });

  it('keeps Undo, Recover and settings as separate controls and engine actions', () => {
    for (const action of ['undo_history', 'undo_preview', 'undo_apply']) expect(api).toContain(`'${action}'`);
    expect(app).toContain("request<UndoResult>('undo_apply', {receipt, expected: id})");
    expect(app).toContain("request<RecoveryResult>('recover', { expected: pending.id })");
    expect(app).toContain('>Undo a completed change</button>');
    expect(app).toContain('>Review recovery</button>');
    // The Undo flow never sends the recover action or any settings action.
    const undoFlow = app.slice(app.indexOf('function readUndoHistory'), app.indexOf('const openLink'));
    expect(undoFlow).not.toMatch(/'recover'|settings|SavedVariables|WTF/);
    // A refused apply is recorded before the error propagates, so the old review cannot be applied again.
    expect(undoFlow).toMatch(/catch \(reason\) \{ setUndoRefused\(true\); await undoRefusal\(\); throw reason; \}/);
    // A refused preview or apply reads the journal (recovery status) before routing, never the error kind.
    expect(undoFlow).toMatch(/catch \(reason\) \{ await undoRefusal\(\); throw reason; \}/);
    expect(undoFlow).toContain("undoNeedsRecovery(() => request<RecoveryStatus>('recovery_status'))");
    expect(undoFlow).not.toMatch(/game_open|recovery_required/);
    expect(app).toContain('undoControls({pending: !!data?.pending || undoInterrupted, busy, preview: undoPreview, refused: undoRefused})');
  });
});
