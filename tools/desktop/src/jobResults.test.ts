/// <reference types="vite/client" />
import app from './App.tsx?raw';
// @ts-expect-error -- Vitest runs on Node; the desktop tsconfig carries no Node types. A `?raw` CSS import is emptied by Vitest's CSS handling.
import { readFileSync } from 'node:fs';
import { describe, expect, it, vi } from 'vitest';
import { canResumeManual, continuationLines, jobHeadline, manualSteps, manualVerification, outcomeSummary, progressBarProps, retryButton, statusChip, verificationLabel } from './jobResults';
import type { Job, JobItem } from './api';
vi.mock('@tauri-apps/api/core', () => ({ invoke: vi.fn() }));
vi.mock('@tauri-apps/api/event', () => ({ listen: vi.fn() }));

const items = [
  { id: 'alpha', name: 'Alpha', from_version: '1.0', to_version: '2.0', state: 'installed', receipt: 'r1', next_action: 'none' },
  { id: 'bravo', name: 'Bravo', from_version: '1.0', to_version: '2.0', state: 'blocked', next_action: 'review_details' },
  { id: 'charlie', name: 'Charlie', from_version: '1.0', to_version: '2.0', state: 'interrupted', next_action: 'none' },
  { id: 'delta', name: 'Delta', from_version: '1.0', to_version: '2.0', state: 'manual_required', manual_import_available: true,
    release_file: 'Delta-2.0.zip', release_sha256: 'cd'.repeat(32), next_action: 'open_publisher' },
  { id: 'echo', name: 'Echo', from_version: '1.0', to_version: '2.0', state: 'untouched', next_action: 'refresh_updates' },
] as JobItem[];
const mixed = {
  id: 'job-7', action: 'update', state: 'failed', phase: 'installed', completed: 2, total: 5,
  message: 'Updated 2 of 5 addons. 3 other selected releases still need attention.', items,
  outcome: {
    total: 5, counts: { installed: 2, blocked: 1, untouched: 1, interrupted: 0, manual_required: 1 },
    completed: [
      { id: 'alpha', name: 'Alpha', from_version: '1.0', to_version: '2.0', receipt: 'r1' },
      { id: 'charlie', name: 'Charlie', from_version: '1.0', to_version: '2.0', receipt: 'r2', verified_after_interruption: true },
    ],
    unfinished: [
      { id: 'bravo', name: 'Bravo', from_version: '1.0', to_version: '2.0', state: 'blocked' },
      { id: 'delta', name: 'Delta', from_version: '1.0', to_version: '2.0', state: 'manual_required' },
      { id: 'echo', name: 'Echo', from_version: '1.0', to_version: '2.0', state: 'untouched' },
    ],
  },
  retry: { completed: ['alpha'], verified: { charlie: 'r2' }, retryable: ['alpha', 'bravo', 'charlie', 'delta'], needs_review: ['echo'], blocked_by: null },
} as unknown as Job;
const ready = { liveGame: true, pending: false, busy: false };
const atomicity = /all (selected )?updates (were )?installed|selection (completed|succeeded)|all[- ]or[- ]nothing|atomic|every (selected )?(addon|update)/i;

describe('Finished update presentation', () => {
  it('lists completed names and receipts beside unfinished work', () => {
    const summary = outcomeSummary(mixed)!;
    expect(summary.headline).toBe('Installed 2 of 5 addons · 3 not finished');
    expect(summary.completed).toEqual([
      { id: 'alpha', label: 'Alpha 1.0 → 2.0', receipt: 'r1', verifiedAfterInterruption: false },
      { id: 'charlie', label: 'Charlie 1.0 → 2.0', receipt: 'r2', verifiedAfterInterruption: true },
    ]);
    expect(summary.unfinished.map(row => [row.id, row.state])).toEqual([
      ['bravo', 'Blocked'], ['delta', 'Manual download needed'], ['echo', 'Not started']]);
    // A legacy result without a retained outcome is summarized from item states.
    const legacy = outcomeSummary({ ...mixed, outcome: undefined })!;
    expect(legacy.completed.map(row => row.id)).toEqual(['alpha']);
    expect(legacy.unfinished.map(row => row.id)).toEqual(['bravo', 'charlie', 'delta', 'echo']);
  });
  it('renders the summary in the progress card, not only inside the collapsed list', () => {
    // The slice must start at the render guard itself, so a disabled guard
    // (e.g. `{false && summary && …}`) or a summary that is never computed fails.
    const card = app.slice(app.indexOf('{visibleJobs.map(value => {'), app.indexOf('<details className="job-items">'));
    expect(card).toContain('const summary = active ? undefined : outcomeSummary(value);');
    const open = '{summary && <div className="job-summary"';
    expect(app.split(open)).toHaveLength(2);
    const section = card.indexOf('<section className="progress-card"');
    expect(section).toBeGreaterThan(-1);
    const start = card.indexOf(open);
    expect(start).toBeGreaterThan(section);
    const block = card.slice(start);
    expect(block).toContain('summary.completed.map');
    expect(block).toContain('summary.unfinished.map');
    expect(block).toContain('row.receipt');
    expect(block).not.toContain('<details');
    expect(block).not.toContain('</details>');
  });
  it('never promises whole-selection atomicity', () => {
    const complete = { ...mixed, state: 'complete', outcome: { ...mixed.outcome!, unfinished: [], completed: mixed.outcome!.completed, total: 2 } };
    for (const job of [mixed, complete, { ...mixed, outcome: undefined }]) {
      const summary = outcomeSummary(job)!;
      expect(summary.headline).not.toMatch(atomicity);
      expect(summary.headline).toMatch(/^Installed \d+ of \d+ addons?/);
    }
    expect(outcomeSummary(complete)!.headline).toBe('Installed 2 of 2 addons');
    expect(retryButton(mixed, ready)!.label).not.toMatch(atomicity);
  });
  it('has no summary while a job runs or for non-update jobs', () => {
    expect(outcomeSummary({ ...mixed, state: 'running' })).toBeUndefined();
    expect(outcomeSummary({ ...mixed, action: 'check' })).toBeUndefined();
    expect(outcomeSummary(null)).toBeUndefined();
  });
});

describe('Retry button', () => {
  it('submits only the engine retry payload, skipping installed and verified items', () => {
    const retry = retryButton(mixed, ready)!;
    expect(retry.payload).toEqual({ job_id: 'job-7', keys: ['bravo', 'delta'] });
    expect(retry.label).toBe('Retry 2 unfinished updates');
    expect(retry.names).toEqual(['Bravo', 'Delta']);
    expect(retry.payload.keys).not.toContain('alpha');
    expect(retry.payload.keys).not.toContain('charlie');
    // needs_review is not retryable; it is reported separately.
    expect(retry.payload.keys).not.toContain('echo');
    expect(retry.needsReview).toBe(1);
    expect(retry.disabled).toBe(false);
    const single = retryButton({ ...mixed, retry: { ...mixed.retry!, retryable: ['bravo'] } }, ready)!;
    expect(single.label).toBe('Retry 1 unfinished update');
  });
  it('offers nothing without a retryable set', () => {
    expect(retryButton({ ...mixed, retry: undefined }, ready)).toBeNull();
    expect(retryButton({ ...mixed, retry: { ...mixed.retry!, retryable: [], blocked_by: 'recovery_required' } }, ready)).toBeNull();
    expect(retryButton({ ...mixed, retry: { ...mixed.retry!, retryable: ['alpha', 'charlie'] } }, ready)).toBeNull();
    expect(retryButton({ ...mixed, state: 'running' }, ready)).toBeNull();
    expect(retryButton(null, ready)).toBeNull();
  });
  it('is disabled when disconnected, pending recovery or busy', () => {
    expect(retryButton(mixed, { ...ready, liveGame: false })!.disabled).toBe(true);
    expect(retryButton(mixed, { ...ready, pending: true })!.disabled).toBe(true);
    expect(retryButton(mixed, { ...ready, busy: true })!.disabled).toBe(true);
  });
  it('offers manual ZIP resume only on an unfinished manual step', () => {
    expect(canResumeManual(mixed, items[3])).toBe(true);
    expect(canResumeManual(mixed, { ...items[3], manual_import_available: false })).toBe(false);
    const committed = { ...mixed, outcome: { ...mixed.outcome!, completed: [...mixed.outcome!.completed, { id: 'delta', receipt: 'r3' }] } };
    expect(canResumeManual(committed, items[3])).toBe(false);
    expect(canResumeManual({ ...mixed, state: 'running' }, items[3])).toBe(false);
    expect(canResumeManual(mixed, items[0])).toBe(false);
  });
});

describe('AW-06 manual publisher step', () => {
  const sha = 'ab'.repeat(32);
  const page = 'https://github.com/example/delta/releases/tag/2.0';
  const delta = { ...items[3], release_url: page, release_file: 'Delta-2.0.zip', release_sha256: sha, release_size: 2048,
    issue: { kind: 'publisher_interaction', action: 'open_publisher', message: 'GitHub returned HTTP 404.' }, message: 'GitHub returned HTTP 404.' } as JobItem;
  const waiting = { ...mixed, items: [items[0], items[1], items[2], delta, items[4]] } as Job;
  const step = (job: Job) => manualSteps(job).find(row => row.id === 'delta');

  it('names the exact release page, file, size and publisher SHA-256 recorded with the job', () => {
    expect(manualSteps(waiting)).toEqual([{ id: 'delta', name: 'Delta', version: '2.0', page, file: 'Delta-2.0.zip', sha256: sha,
      size: 2048, resume: 'ready', note: expect.any(String), lastAttempt: null, verification: 'publisher_sha256' }]);
    expect(step(waiting)!.note).toMatch(/Download Delta-2\.0\.zip from the release page/);
    expect(step(waiting)!.note).toMatch(/file name can differ/);
    expect(step(waiting)!.note).toMatch(/installs only Delta 2\.0, and does not start WoW/);
    expect(canResumeManual(waiting, delta)).toBe(true);
  });
  it('keeps the original identity but offers no import once the release changed', () => {
    const changed = { ...waiting, retry: { ...waiting.retry!, retryable: ['bravo'], needs_review: ['delta', 'echo'] } } as Job;
    expect(step(changed)).toMatchObject({ resume: 'needs_review', page, file: 'Delta-2.0.zip', sha256: sha, version: '2.0' });
    expect(step(changed)!.note).toMatch(/neither this ZIP nor a newer one is accepted/);
    expect(canResumeManual(changed, delta)).toBe(false);
  });
  it('offers no verified import without a publisher SHA-256', () => {
    const unsigned = { ...waiting, items: [{ ...delta, manual_import_available: false, release_sha256: null }] } as Job;
    expect(step(unsigned)).toMatchObject({ resume: 'unverifiable', sha256: null, page });
    expect(step(unsigned)!.note).toMatch(/no SHA-256/);
    expect(canResumeManual(unsigned, delta)).toBe(false);
  });
  it('reports a changed unsigned release as needing review, not as waiting for a download', () => {
    const unsignedDelta = { ...delta, manual_import_available: false, release_sha256: null } as JobItem;
    const staleUnsigned = { ...waiting, items: [unsignedDelta],
      retry: { ...waiting.retry!, retryable: ['bravo'], needs_review: ['delta', 'echo'] } } as Job;
    expect(step(staleUnsigned)).toMatchObject({ resume: 'needs_review', name: 'Delta', version: '2.0', page,
      file: 'Delta-2.0.zip', sha256: null, size: 2048 });
    expect(step(staleUnsigned)!.note).toMatch(/Delta 2\.0 changed on the publisher/);
    expect(step(staleUnsigned)!.note).not.toMatch(/no SHA-256/);
    expect(canResumeManual(staleUnsigned, unsignedDelta)).toBe(false);
  });
  it('waits for recovery or a retry view before importing, and never on running or committed work', () => {
    const recovery = { ...waiting, retry: { ...waiting.retry!, retryable: [], needs_review: [], blocked_by: 'recovery_required' } } as Job;
    expect(step(recovery)).toMatchObject({ resume: 'unavailable', note: 'Recover the interrupted change before importing this ZIP.' });
    expect(step({ ...waiting, retry: undefined })!.resume).toBe('unavailable');
    expect(manualSteps({ ...waiting, state: 'running' })).toEqual([]);
    const committed = { ...waiting, outcome: { ...waiting.outcome!, completed: [...waiting.outcome!.completed, { id: 'delta', receipt: 'r3' }] } } as Job;
    expect(manualSteps(committed)).toEqual([]);
  });
  // AW-CF-S0: a CurseForge file has no publisher SHA-256. The engine may still offer a resume with the
  // user's selected ZIP of the exact released name; the copy never claims a publisher checksum.
  it('offers a CurseForge resume by exact file name and says it is not verified against a publisher checksum', () => {
    const cfPage = 'https://www.curseforge.com/wow/addons/delta/files/22';
    const cf = { ...delta, release_url: cfPage, release_sha256: null, release_size: null, manual_verification: 'user_selected_zip' } as JobItem;
    const cfJob = { ...waiting, items: [cf] } as Job;
    expect(step(cfJob)).toMatchObject({ resume: 'ready', sha256: null, page: cfPage, file: 'Delta-2.0.zip', verification: 'user_selected_zip' });
    const note = step(cfJob)!.note;
    expect(note).toMatch(/cannot verify your download against a publisher checksum/);
    expect(note).toMatch(/accepts only a ZIP named exactly Delta-2\.0\.zip, letter for letter/);
    // The name is matched exactly, never case-insensitively: the copy says a variant is refused.
    expect(note).toMatch(/renamed, recapitalised or browser-numbered “\(1\)” copy is refused/);
    expect(note).not.toMatch(/case-insensitive|any capitali[sz]ation/i);
    expect(note).toMatch(/installs only Delta 2\.0, and does not start WoW/);
    expect(note).not.toMatch(/SHA-256 matches|file name can differ/);
    expect(canResumeManual(cfJob, cf)).toBe(true);
    expect(verificationLabel('user_selected_zip')).toMatch(/not verified against a publisher checksum/);
    expect(verificationLabel('publisher_sha256')).toMatch(/publisher SHA-256/);
    expect(verificationLabel(null)).toBeNull();
  });
  it('fails closed on an unknown or missing verification, and reads older records by their SHA-256 only', () => {
    for (const odd of [{ manual_verification: 'whatever' }, { manual_verification: null }, { release_file: undefined }]) {
      const item = { ...delta, ...odd } as unknown as JobItem;
      expect(step({ ...waiting, items: [item] } as Job)!.resume).toBe('unverifiable');
      expect(canResumeManual({ ...waiting, items: [item] } as Job, item)).toBe(false);
    }
    expect(manualVerification({ ...delta, manual_verification: undefined })).toBe('publisher_sha256');
    expect(manualVerification({ ...delta, manual_verification: undefined, release_sha256: null })).toBeNull();
    expect(manualVerification({ ...delta, manual_import_available: false, manual_verification: 'user_selected_zip' })).toBeNull();
  });
  it('labels the import check on the card from the step, never from a hard-coded checksum claim', () => {
    const block = app.slice(app.indexOf('<dl className="manual-identity">'), app.indexOf('</dl>', app.indexOf('<dl className="manual-identity">')));
    expect(block).toMatch(/verificationLabel\(step\.verification\)/);
    expect(block).toContain('Import check');
  });
  it('shows why the last import was refused separately from the publisher reason', () => {
    const wrong = { ...delta, issue: { kind: 'invalid_archive', action: 'review_archive' },
      message: 'This ZIP does not match the selected publisher release. Choose the exact downloaded ZIP.' } as JobItem;
    expect(step({ ...waiting, items: [wrong] } as Job)).toMatchObject({ resume: 'ready', lastAttempt: wrong.message });
  });
  it('renders one import action on the progress card, outside the collapsed list', () => {
    const card = app.slice(app.indexOf('{visibleJobs.map(value => {'), app.indexOf('<details className="job-items">'));
    expect(card).toContain('const manual = active ? [] : manualSteps(value);');
    expect(app.split('Import downloaded ZIP & resume')).toHaveLength(2);
    const open = '{manual.length > 0 && <div className="manual-steps"';
    expect(card.indexOf(open)).toBeGreaterThan(card.indexOf('<section className="progress-card"'));
    const block = card.slice(card.indexOf(open));
    expect(block).toMatch(/\{step\.resume === 'ready' && <button className="primary"[^\n]*resumeUpdate\(value\.id, step\.id\)[^\n]*Import downloaded ZIP & resume/);
    for (const label of ['Release page', 'Expected file', 'Publisher SHA-256', 'Open release page']) expect(block).toContain(label);
    expect(app).not.toContain('canResumeManual(');
  });
});

describe('Install, Play and AI brief presentation', () => {
  const installed = 'Updated 1 addon. Your settings were kept.';
  const ok = (id: string): JobItem => ({ id, name: id.toUpperCase(), from_version: '1', to_version: '2', state: 'installed', receipt: `r-${id}` });
  const update = (fields: Partial<Job>): Job => ({ id: 'j', action: 'update', state: 'complete', phase: 'launch_finished', message: '', started: '', completed: 1, total: 1, ...fields });
  const launched = { state: 'complete', message: 'WoW Forever is running. Enjoy your adventure.', observed: true };
  const byKey = (job: Job, active = false) => Object.fromEntries(continuationLines(job, active).map(line => [line.key, line]));
  const failedUpdate = /update (failed|did not finish)|install(ation)? (failed|needs attention)|did not install/i;

  it('keeps a successful install visible when Play needs attention, and does not say Finished', () => {
    const launch = { state: 'needs_attention', message: 'Your addons are ready. Battle.net needs attention—check sign-in or its Play button.', observed: false, play_invoked: true };
    const job = update({ items: [ok('a')], play_requested: true, launch_requested: true, launch, install_message: installed,
      message: 'Updated; game launch needs attention.', result: { message: 'Updated; game launch needs attention.', install_message: installed, launch, installed: 1 } });
    const lines = byKey(job);
    expect(Object.keys(lines)).toEqual(['install', 'launch']);
    expect(lines.install).toEqual({ key: 'install', label: 'Install complete', text: installed, attention: false });
    expect(lines.launch).toEqual({ key: 'launch', label: 'Play needs attention', text: launch.message, attention: true });
    expect(statusChip(job)).toBe('Play needs attention');
    expect(statusChip(job)).not.toBe('Finished');
    // A launch headline at the top does not hide the install line.
    const playHeadline = update({ ...job, result: { ...job.result!, message: launch.message } });
    expect(jobHeadline(playHeadline, false)).toBe(launch.message);
    expect(byKey(playHeadline).install.text).toBe(installed);
    for (const line of continuationLines(job, false)) expect(line.text).not.toMatch(failedUpdate);
  });

  it('keeps install and Play visible when the AI brief fails, and does not say Finished', () => {
    const base = update({ items: [ok('a')], play_requested: true, brief_requested: true, launch: launched, install_message: installed,
      message: launched.message, result: { message: launched.message, install_message: installed, launch: launched } });
    expect(statusChip(base)).toBe('Finished');
    for (const job of [{ ...base, brief: { state: 'failed', message: 'Codex is not installed.' } },
                       { ...base, result: { ...base.result!, brief_error: 'The optional brief was unavailable: no Codex.' } },
                       { ...base, brief: { state: 'interrupted', message: 'Kitguide restarted.' } }]) {
      const lines = byKey(job);
      expect(lines.install).toMatchObject({ label: 'Install complete', text: installed, attention: false });
      expect(lines.launch).toMatchObject({ label: 'Play', text: launched.message, attention: false });
      expect(lines.brief).toMatchObject({ label: 'AI brief needs attention', attention: true });
      expect(lines.brief.text).toMatch(/Your install and Play results are unchanged\.$/);
      expect(lines.brief.text).not.toMatch(failedUpdate);
      expect(statusChip(job)).toBe('AI brief needs attention');
    }
    const both = { ...base, launch: { state: 'needs_attention', message: 'Battle.net needs attention.' }, result: { ...base.result!, launch: { state: 'needs_attention', message: 'Battle.net needs attention.' } },
      brief: { state: 'failed', message: 'Codex is not installed.' } };
    expect(statusChip(both)).toBe('Play and AI brief need attention');
    expect(byKey({ ...base, brief: { state: 'running' } }).brief).toMatchObject({ text: 'Preparing the optional AI brief…', attention: false });
    expect(statusChip({ ...base, brief: { state: 'running' } })).toBe('Preparing AI brief');
    expect(byKey({ ...base, brief: { state: 'complete', text: 'Brief' } }).brief).toMatchObject({ label: 'AI brief ready', attention: false });
    expect(statusChip({ ...base, brief: { state: 'complete', text: 'Brief' } })).toBe('Finished');
  });

  it('reports a failed update that never launched as Play not started, not a launch failure', () => {
    const message = 'B (2): Publisher unavailable No addons from this batch were installed.';
    const job = update({ state: 'failed', items: [{ ...ok('a'), state: 'untouched' }, { ...ok('b'), state: 'blocked' }], play_requested: true, brief_requested: true,
      message, result: { message, install_message: message, failed: true } });
    const lines = byKey(job);
    expect(lines.install).toEqual({ key: 'install', label: 'Install needs attention', text: message, attention: true });
    expect(lines.launch).toEqual({ key: 'launch', label: 'Play not started', text: 'WoW was not started because the update did not finish.', attention: false });
    expect(lines.launch.label).not.toMatch(/needs attention|fail/i);
    expect(lines.brief).toMatchObject({ label: 'AI brief', text: 'Not prepared because the update did not finish.', attention: false });
    expect(statusChip(job)).toBe('Update needs attention');
    // An update that never asked for Play or a brief gets neither line.
    const quiet = update({ ...job, play_requested: false, brief_requested: false });
    expect(Object.keys(byKey(quiet))).toEqual(['install']);
    expect(Object.keys(byKey(update({ items: [ok('a')], install_message: installed })))).toEqual(['install']);
  });

  it('presents a restart while waiting for Battle.net as a complete install whose Play needs attention', () => {
    const restart = 'The previous action stopped. Review its result or recover before retrying.';
    const job = update({ state: 'interrupted', phase: 'launch_requested', items: [ok('a')], play_requested: true,
      launch_requested: true, launch: { state: 'requested' }, install_message: installed, message: restart });
    const lines = byKey(job);
    expect(lines.install).toEqual({ key: 'install', label: 'Install complete', text: installed, attention: false });
    expect(lines.launch).toMatchObject({ label: 'Play needs attention', attention: true });
    expect(lines.launch.text).toMatch(/stopped before it could confirm WoW started/);
    expect(statusChip(job)).toBe('Play needs attention');
    expect(statusChip(job)).not.toMatch(/Stopped before completion|Finished/);
    // The generic restart text would read as if the install stopped, so the install leads.
    expect(jobHeadline(job, false)).toBe(installed);
    // A genuinely interrupted install is still reported as stopped.
    const cut = update({ state: 'interrupted', items: [ok('a'), { ...ok('b'), state: 'interrupted' }], play_requested: true, message: restart });
    expect(statusChip(cut)).toBe('Stopped before completion');
    expect(byKey(cut).install).toMatchObject({ label: 'Install did not finish', attention: true });
    expect(byKey(cut).launch.label).toBe('Play not started');
    expect(jobHeadline(cut, false)).toBe(restart);
  });

  it('does not say Finished after a restart between the last receipt and the launch record', () => {
    // play_requested is saved with the first report; launch_requested and the launch record are not yet saved.
    const restart = 'The previous action stopped. Review its result or recover before retrying.';
    const job = update({ state: 'interrupted', phase: 'installed', completed: 2, total: 2, items: [ok('a'), ok('b')],
      play_requested: true, message: restart });
    expect(job.launch_requested).toBeUndefined();
    expect(job.launch).toBeUndefined();
    const lines = byKey(job);
    expect(Object.keys(lines)).toEqual(['install', 'launch']);
    expect(lines.install).toEqual({ key: 'install', label: 'Install complete', text: 'Installed 2 selected releases.', attention: false });
    expect(lines.launch).toEqual({ key: 'launch', label: 'Play not started', text: 'WoW was not started. Use Play when you are ready.', attention: false });
    expect(lines.launch.label).not.toMatch(/needs attention|fail/i);
    for (const line of continuationLines(job, false)) expect(line.text).not.toMatch(failedUpdate);
    expect(statusChip(job)).toBe('Play not started');
    expect(statusChip(job)).not.toMatch(/Finished|Stopped before completion|Update needs attention/);
    expect(jobHeadline(job, false)).toBe('Installed 2 selected releases.');
    // A brief problem on top of it keeps both visible in the chip.
    const withBrief = { ...job, brief: { state: 'interrupted', message: 'Kitguide restarted.' } } as Job;
    expect(statusChip(withBrief)).toBe('Play not started · AI brief needs attention');
  });

  it('does not say Finished or still waiting after a restart between the Play record and the brief record', () => {
    const restart = 'The previous action stopped. Review its result or recover before retrying.';
    const job = update({ state: 'interrupted', phase: 'launch_finished', items: [ok('a')], play_requested: true, launch_requested: true,
      brief_requested: true, launch: launched, install_message: installed, message: restart });
    expect(job.brief).toBeUndefined();
    const lines = byKey(job);
    expect(Object.keys(lines)).toEqual(['install', 'launch', 'brief']);
    expect(lines.install).toEqual({ key: 'install', label: 'Install complete', text: installed, attention: false });
    expect(lines.launch).toEqual({ key: 'launch', label: 'Play', text: launched.message, attention: false });
    expect(lines.brief).toMatchObject({ label: 'AI brief not started', attention: false });
    expect(lines.brief.text).not.toMatch(/waiting|will be prepared|prepared after/i);
    for (const line of continuationLines(job, false)) expect(line.text).not.toMatch(failedUpdate);
    expect(statusChip(job)).toBe('AI brief not started');
    expect(statusChip(job)).not.toMatch(/Finished|Stopped before completion|Update needs attention|Play/);
    expect(jobHeadline(job, false)).toBe(installed);
    // A complete job that requested a brief but had no notes to summarize still reads Finished.
    expect(statusChip({ ...job, state: 'complete' })).toBe('Finished');
    // Play that also never ran keeps both visible, and a failed install keeps its own chip.
    const noLaunch = update({ ...job, launch_requested: false, launch: undefined });
    expect(statusChip(noLaunch)).toBe('Play and AI brief not started');
    expect(statusChip(update({ ...job, state: 'failed', items: [{ ...ok('a'), state: 'blocked' }], install_message: undefined }))).toBe('Update needs attention');
  });

  it('does not say Finished or still waiting when the live engine stops between the Play record and the brief record', () => {
    // The retained job still reads 'running'; App.tsx marks the card inactive once the engine dies.
    const job = update({ state: 'running', phase: 'launch_finished', items: [ok('a')], play_requested: true, launch_requested: true,
      brief_requested: true, launch: launched, install_message: installed, message: launched.message });
    expect(job.brief).toBeUndefined();
    const lines = byKey(job, false);
    expect(Object.keys(lines)).toEqual(['install', 'launch', 'brief']);
    expect(lines.install).toEqual({ key: 'install', label: 'Install complete', text: installed, attention: false });
    expect(lines.launch).toEqual({ key: 'launch', label: 'Play', text: launched.message, attention: false });
    expect(lines.brief).toMatchObject({ label: 'AI brief not started', attention: false });
    expect(lines.brief.text).toMatch(/stopped before preparing/);
    expect(lines.brief.text).not.toMatch(/waiting|will be prepared|prepared after/i);
    for (const line of continuationLines(job, false)) expect(line.text).not.toMatch(failedUpdate);
    expect(statusChip(job)).toBe('AI brief not started');
    expect(statusChip(job, false)).toBe('AI brief not started');
    expect(statusChip(job)).not.toMatch(/Finished|Stopped before completion|Update needs attention|Play/);
    // While the engine is still live the same job is only waiting for its brief.
    const live = byKey(job, true);
    expect(live.brief).toMatchObject({ label: 'AI brief', text: 'Waiting to prepare the optional AI brief.', attention: false });
    expect(live.install).toMatchObject({ label: 'Install complete', attention: false });
    expect(live.launch).toMatchObject({ label: 'Play', attention: false });
    expect(statusChip(job, true)).not.toMatch(/not started/);
    // A complete job that requested a brief but had no notes still reads Finished.
    expect(statusChip({ ...job, state: 'complete' })).toBe('Finished');
    expect(byKey({ ...job, state: 'complete' }).brief.label).toBe('AI brief');
  });

  it('shows live Play and brief lines while the job runs without a duplicate install line', () => {
    const running = update({ state: 'running', phase: 'downloading', items: [{ ...ok('a'), state: 'preparing' }], play_requested: true, brief_requested: true, message: 'Preparing A' });
    const lines = byKey(running, true);
    expect(Object.keys(lines)).toEqual(['launch', 'brief']);
    expect(lines.launch).toMatchObject({ label: 'Play', text: 'Play starts after the selected updates finish.', attention: false });
    expect(lines.brief.text).toBe('Prepared after the selected updates finish.');
    const waiting = update({ state: 'running', phase: 'launch_requested', items: [ok('a')], play_requested: true, launch: { state: 'requested' }, install_message: installed, message: 'Starting WoW' });
    expect(byKey(waiting, true).install).toMatchObject({ label: 'Install complete', text: installed });
    expect(byKey(waiting, true).launch).toMatchObject({ label: 'Play', text: 'Starting WoW Forever through Battle.net', attention: false });
    // If the engine stops while still waiting, Play is not presented as starting.
    expect(byKey(waiting, false).launch).toMatchObject({ label: 'Play needs attention', attention: true });
    expect(statusChip(waiting)).toBe('Play needs attention');
    expect(jobHeadline(running, true)).toBe('Preparing A');
  });

  it('keeps the old chip for non-update jobs', () => {
    const check = { ...update({}), action: 'check' };
    expect(continuationLines(check, false)).toEqual([]);
    expect(statusChip({ ...check, state: 'complete' })).toBe('Finished');
    expect(statusChip({ ...check, state: 'interrupted' })).toBe('Stopped before completion');
    expect(statusChip({ ...check, state: 'failed' })).toBe('Needs attention');
    expect(jobHeadline({ ...check, message: 'Checked', result: { message: 'Checked 3' } }, false)).toBe('Checked 3');
  });

  it('renders the chip, headline and three lines in the progress card from the helpers', () => {
    const card = app.slice(app.indexOf('{visibleJobs.map(value => {'), app.indexOf('<details className="job-items">'));
    expect(card).toContain('const lines = continuationLines(value, active);');
    expect(card).toContain(": jobHeadline(value, active)}</strong>");
    expect(card).toContain('<span>{active ? `${elapsed}s elapsed` : statusChip(value)}</span>');
    // "Finished" is never gated on the job state alone in the card.
    expect(card).not.toMatch(/state === 'complete' \? 'Finished'/);
    expect(card).not.toContain("'Finished'");
    expect(card).not.toContain("'Stopped before completion'");
    // The lines block sits directly behind its own render guard, so `{false && …}` fails.
    const open = '{lines.length > 0 && <div className="job-continuation" role="group" aria-label="Install, Play and AI brief results">{lines.map(line =>';
    expect(app.split(open)).toHaveLength(2);
    const start = card.indexOf(open);
    expect(start).toBeGreaterThan(card.indexOf('<section className="progress-card"'));
    expect(card.slice(start)).toMatch(/^\{lines\.length > 0 && <div[^]*?key=\{line\.key\}[^]*?\{line\.label\}<\/strong> · \{line\.text\}/);
    // The raw launch/brief wiring is gone; the AI brief button stays behind its own guard.
    expect(card).not.toMatch(/value\.result\?\.launch|value\.install_message|briefActive\(value\)/);
    expect(app.split("{value.brief?.text && <button className=\"text-button\" onClick={() => { setBriefText(value.brief!.text!);")).toHaveLength(2);
  });

  it('lays out only the headline row as a space-between row and stacks the result lines', () => {
    const css: string = readFileSync(new URL('./style.css', import.meta.url), 'utf8');
    const rules = css.replace(/\s+/g, '');
    expect(rules).toContain('.progress-card{');
    // Only the headline + chip row (the card's first child div) is a horizontal space-between row.
    expect(rules).toContain('.progress-card>div:first-child{display:flex;justify-content:space-between;');
    expect(rules).not.toMatch(/\.progress-card>div\{/);
    expect(rules).not.toMatch(/\.progress-card>div(?!:first-child)[^{,]*\{[^}]*display:flex/);
    // Header-chip typography and right alignment stay on the headline row's span.
    expect(rules).not.toMatch(/\.progress-card>div\s*span/);
    expect(rules.match(/\.progress-card>div:first-childspan\{/g)).toHaveLength(2);
    // Install, Play and AI brief stack as separate lines.
    expect(rules).toMatch(/\.job-continuation\{[^}]*display:flex;[^}]*flex-direction:column/);
    // The headline row is still the card's first child.
    expect(app).toMatch(/<section className="progress-card"[^>]*>\s*<div><strong /);
  });
});

describe('Progress bar props', () => {
  it('omits value when the percent is unknown so the bar is indeterminate', () => {
    for (const job of [
      { state: 'running', phase: 'preparing', completed: 0, total: 3 },
      { state: 'running', phase: 'downloading', bytes_done: 40, bytes_total: null },
      { state: 'running', phase: 'downloading', bytes_done: 40 },
      { state: 'running', phase: 'installing', completed: 0, total: 0 },
    ] as Job[]) {
      const props = progressBarProps(job);
      expect(props).toEqual({ max: 100 });
      expect('value' in props).toBe(false);
    }
  });
  it('keeps a measured percent', () => {
    expect(progressBarProps({ state: 'running', phase: 'downloading', bytes_done: 30, bytes_total: 120 } as Job)).toEqual({ max: 100, value: 25 });
    expect(progressBarProps({ state: 'running', phase: 'installing', completed: 0, total: 4 } as Job)).toEqual({ max: 100, value: 0 });
    expect(progressBarProps({ state: 'complete', phase: 'installed' } as Job)).toEqual({ max: 100, value: 100 });
  });
  it('wires both bars through the props helper', () => {
    const bars = app.match(/<progress [^>]*>/g) || [];
    expect(bars).toHaveLength(2);
    for (const bar of bars) {
      expect(bar).toMatch(/\{\.\.\.progressBarProps\((value|job)\)\}/);
      expect(bar).not.toMatch(/value=/);
    }
    // Each bar sits directly behind its own render guard, so disabling a guard fails.
    expect(app.split('{active && <progress {...progressBarProps(value)}')).toHaveLength(2);
    expect(app.split('{foreground && job && <div className="dialog-progress" role="status"><strong>{job.message}</strong><progress {...progressBarProps(job)}')).toHaveLength(2);
  });
});
