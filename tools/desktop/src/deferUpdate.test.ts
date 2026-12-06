/// <reference types="vite/client" />
import app from './App.tsx?raw';
import { describe, expect, it, vi } from 'vitest';
import { jobContinuation } from './api';
import { DEFER_LABEL, cancelButton, continuationLines, deferButton, isWaiting, jobHeadline, outcomeSummary, retryButton, statusChip, waitingNote } from './jobResults';
import type { Job } from './api';
vi.mock('@tauri-apps/api/core', () => ({ invoke: vi.fn() }));
vi.mock('@tauri-apps/api/event', () => ({ listen: vi.fn() }));

// Hotfix 3: "Prepare now & finish when WoW closes".
const ready = { liveGame: true, pending: false, busy: false };
const selection = { keys: ['alpha', 'bravo'], fingerprint: 'reviewed-fingerprint' };
const refused = {
  id: 'job-open', action: 'update', state: 'failed', phase: 'blocked', completed: 0, total: 2, started: '', selection,
  message: 'Exit WoW and other addon managers first. Open: Wow.exe', play_requested: true, brief_requested: true,
  issue: { kind: 'game_open', action: 'close_game', message: 'Exit WoW and other addon managers first. Open: Wow.exe', defer_available: true },
  items: [
    { id: 'alpha', name: 'Alpha', from_version: '1.0', to_version: '2.0', state: 'queued' },
    { id: 'bravo', name: 'Bravo', from_version: '1.0', to_version: '2.0', state: 'queued' },
  ],
} as unknown as Job;
const waitingMessage = "Prepared 2 updates in Kitguide's private storage. Nothing in your AddOns folder has changed yet. They install when WoW and other addon managers close.";
const waiting = {
  id: 'job-wait', action: 'update', state: 'waiting', phase: 'waiting_for_game', completed: 0, total: 2, started: '',
  message: waitingMessage, play_requested: false, brief_requested: false, selection,
  deferred: { state: 'waiting', keys: ['alpha', 'bravo'], play_skipped: true, brief_skipped: true, resumed: false },
  waiting_on: 'Exit WoW and other addon managers first. Open: Wow.exe',
  items: [
    { id: 'alpha', name: 'Alpha', from_version: '1.0', to_version: '2.0', state: 'prepared' },
    { id: 'bravo', name: 'Bravo', from_version: '1.0', to_version: '2.0', state: 'prepared' },
  ],
} as unknown as Job;
const cancelledMessage = 'Cancelled the prepared updates before installing. No addons from this batch were installed.';
const cancelled = {
  ...waiting, id: 'job-cancel', state: 'failed', phase: 'cancelled', message: cancelledMessage,
  deferred: { ...waiting.deferred!, state: 'cancelled' },
  result: { message: cancelledMessage, install_message: cancelledMessage, installed: 0, failed: true, cancelled: true },
  items: waiting.items!.map(item => ({ ...item, state: 'untouched', next_action: 'retry' })),
  retry: { completed: [], verified: {}, retryable: ['alpha', 'bravo'], needs_review: [], blocked_by: null },
} as unknown as Job;
const dishonest = /finished|you(’|')re up to date|installed successfully|wow (forever )?(is running|started)|enjoy your adventure|updated \d/i;

describe('Prepare now & finish when WoW closes', () => {
  it('uses the exact label and resubmits the same selection and flags with the explicit option', () => {
    const defer = deferButton(refused, ready)!;
    expect(DEFER_LABEL).toBe('Prepare now & finish when WoW closes');
    expect(defer.label).toBe('Prepare now & finish when WoW closes');
    expect(defer.payload).toEqual({ keys: ['alpha', 'bravo'], fingerprint: 'reviewed-fingerprint', play: true, brief: true, defer_until_closed: true });
    expect(defer.disabled).toBe(false);
    expect(deferButton(refused, { ...ready, busy: true })!.disabled).toBe(true);
    expect(deferButton(refused, { ...ready, liveGame: false })!.disabled).toBe(true);
  });
  it('is offered only when the engine marks WoW itself as open', () => {
    // A competing manager alone has no defer_available; the UI never parses process names.
    const manager = { ...refused, issue: { ...refused.issue!, defer_available: undefined, message: 'Open: Wow.exe' } } as Job;
    expect(deferButton(manager, ready)).toBeNull();
    expect(deferButton({ ...refused, issue: { ...refused.issue!, kind: 'stale_selection' } }, ready)).toBeNull();
    expect(deferButton({ ...refused, selection: undefined }, ready)).toBeNull();
    expect(deferButton({ ...refused, state: 'running' }, ready)).toBeNull();
    expect(deferButton({ ...refused, action: 'check' }, ready)).toBeNull();
  });
  it('renders the defer button behind its own guard on the job card', () => {
    const card = app.slice(app.indexOf('{visibleJobs.map(value => {'), app.indexOf('<details className="job-items">'));
    expect(card).toContain('const defer = active ? null : deferButton(value, {liveGame, pending: !!data?.pending, busy});');
    expect(card).toContain("onClick={() => void startJob('update', defer.payload)}>{defer.label}</button>");
    expect(app.split('{defer && <div className="retry-row">')).toHaveLength(2);
    expect(card).toContain("onClick={() => cancelPrepared(cancel.payload.job_id)}>{cancel.label}</button>");
    expect(app).toContain("request<Job>('cancel_update', {job_id: jobId})");
  });
});

describe('A batch waiting for WoW to close', () => {
  it('is neither active nor finished, and never reads as installed, finished or played', () => {
    expect(isWaiting(waiting)).toBe(true);
    expect(statusChip(waiting)).toBe('Waiting for WoW to close');
    expect(jobHeadline(waiting, false)).toBe(waitingMessage);
    expect(outcomeSummary(waiting)).toBeUndefined();
    expect(retryButton({ ...waiting, retry: cancelled.retry }, ready)).toBeNull();
    const c = jobContinuation(waiting)!;
    expect(c.install.state).toBe('waiting');
    expect(c.launch).toMatchObject({ state: 'not_attempted', requested: false, deferred: true });
    const lines = continuationLines(waiting, false);
    expect(lines.map(line => line.label)).toEqual(['Prepared, not installed yet', 'Play not started']);
    for (const text of [statusChip(waiting), jobHeadline(waiting, false), ...lines.map(line => `${line.label} ${line.text}`)]) {
      expect(text).not.toMatch(dishonest);
    }
    expect(lines[0].text).toContain('Nothing in your AddOns folder has changed yet.');
    expect(lines[0].text).toContain('Battle.net can stay open.');
    expect(lines[1].text).toContain('Use Play when you are ready.');
  });
  it('offers Cancel only while waiting', () => {
    expect(cancelButton(waiting, { busy: false })).toEqual({ label: 'Cancel prepared updates', payload: { job_id: 'job-wait' }, disabled: false });
    expect(cancelButton(waiting, { busy: true })!.disabled).toBe(true);
    expect(cancelButton({ ...waiting, state: 'running', deferred: { ...waiting.deferred!, state: 'committing' } }, { busy: false })).toBeNull();
    expect(cancelButton(cancelled, { busy: false })).toBeNull();
  });
  it('names what it waits on and says when it resumed after a reload', () => {
    expect(waitingNote(waiting)).toBe('Still open: Wow.exe.');
    const reloaded = { ...waiting, deferred: { ...waiting.deferred!, resumed: true }, waiting_on: undefined } as Job;
    expect(waitingNote(reloaded)).toBe('Kitguide reopened and is still waiting for WoW to close.');
    expect(statusChip(reloaded)).toBe('Waiting for WoW to close');
    expect(waitingNote(cancelled)).toBeNull();
  });
  it('treats a waiting batch as busy and polls it', () => {
    expect(app).toContain('const busy = foreground || starting || isActive(job) || isWaiting(job);');
    expect(app).toContain('const active = isActive(jobRef.current) || isWaiting(jobRef.current);');
  });
});

describe('A cancelled waiting batch', () => {
  it('reads as cancelled before installing, never as finished, and stays retryable', () => {
    expect(statusChip(cancelled)).toBe('Cancelled before installing');
    expect(jobHeadline(cancelled, false)).toBe(cancelledMessage);
    const lines = continuationLines(cancelled, false);
    expect(lines[0]).toMatchObject({ key: 'install', label: 'Install cancelled', text: cancelledMessage });
    for (const text of [statusChip(cancelled), ...lines.map(line => `${line.label} ${line.text}`)]) {
      expect(text).not.toMatch(dishonest);
    }
    expect(outcomeSummary(cancelled)!.headline).toBe('Installed 0 of 2 addons · 2 not finished');
    expect(retryButton(cancelled, ready)!.payload).toEqual({ job_id: 'job-cancel', keys: ['alpha', 'bravo'] });
  });
  it('a finished deferred commit never claims Play started', () => {
    const done = { ...waiting, state: 'complete', message: 'Updated 2 addons. Your settings were kept.',
      deferred: { ...waiting.deferred!, state: 'finished' },
      result: { message: 'Updated 2 addons. Your settings were kept.', install_message: 'Updated 2 addons. Your settings were kept.', installed: 2 },
      items: waiting.items!.map(item => ({ ...item, state: 'installed', receipt: 'r' })) } as unknown as Job;
    const launch = continuationLines(done, false).find(line => line.key === 'launch')!;
    expect(launch.label).toBe('Play not started');
    expect(launch.text).not.toMatch(/is running|started\./i);
    expect(statusChip(done)).toBe('Finished');
  });
});
