import { describe, expect, it, vi } from 'vitest';
import { ageLabel } from './age';
import { updatable, progressPercent, itemProgressPercent, jobOutcome, jobContinuation, retryPlan, retryableItems, retryPayload, publisherProject, request, elapsedAge, updateCounts, mayAutoRefresh, heroCopy, retryHomeMove, stoppedMove } from './api';
import type { Addon, Continuation, Job, JobItem, Snapshot } from './api';
const invoke = vi.hoisted(() => vi.fn());
vi.mock('@tauri-apps/api/core', () => ({ invoke }));
describe('Visible update decisions', () => {
  it('keeps a coded engine exit readable to existing error views', async () => {
    const message = 'The engine stopped. Restart Kitguide; interrupted changes remain recoverable.';
    invoke.mockRejectedValueOnce({ code: 'engine_stopped', message });
    let caught: unknown;
    try { await request('job_status'); } catch (reason) { caught = reason; }
    expect(caught).toMatchObject({ code: 'engine_stopped', message });
    expect(String(caught)).toBe(message);
  });
  it('api.S: stoppedMove takes only the exact typed outcome; anything else is null and stays the existing error (B7)', () => {
    const ok = { code: 'home_migration_stopped', message: 'Stopped.', migration: { status: 'conflict', files: 0 } };
    expect([stoppedMove(ok), stoppedMove({ ...ok, migration: { status: 'moved_elsewhere', files: 2, extra: 'x' } })]).toEqual([ok.migration, { status: 'moved_elsewhere', files: 2 }]);
    for (const migration of [undefined, null, 'conflict', [], {}, { files: 0 }, { status: 7, files: 0 }, { status: 'conflict' }, { status: 'conflict', files: '0' },
      { status: 'conflict', files: NaN }, { status: 'conflict', files: Infinity }]) expect(stoppedMove({ ...ok, migration })).toBeNull();
    for (const reason of [null, undefined, 'home_migration_stopped', 7, new Error('Stopped.'), { ...ok, code: 'engine_stopped' }, { message: 'Stopped.', migration: ok.migration }])
      expect(stoppedMove(reason)).toBeNull();
  });
  it('api.S: request() keeps the typed outcome on a coded rejection, throws other rejections unchanged, and retryHomeMove asks the shell', async () => {
    const message = 'Stopped.', migration = { status: 'conflict', files: 0 };
    invoke.mockRejectedValueOnce({ code: 'home_migration_stopped', message, migration });
    const caught = await request('snapshot').catch(reason => reason);
    expect([caught instanceof Error, String(caught), stoppedMove(caught)]).toEqual([true, message, migration]);
    invoke.mockRejectedValueOnce({ code: 'engine_stopped', message });
    expect('migration' in await request<object>('snapshot').catch((reason: object) => reason)).toBe(false);
    for (const reason of ['Temporary error', { code: 7, message }, { code: 'home_migration_stopped', migration }]) {
      invoke.mockRejectedValueOnce(reason); expect(await request('snapshot').catch(caught => caught)).toBe(reason);
    }
    invoke.mockResolvedValueOnce(null); await retryHomeMove();
    expect(invoke.mock.lastCall).toEqual(['retry_home_move']);
  });
  it('keeps exact release links on the same saved publisher', () => {
    expect(publisherProject('https://github.com/Author/Addon/releases/tag/v2')).toBe(publisherProject('https://github.com/author/addon'));
    expect(publisherProject('https://curseforge.com/wow/addons/mastercraft/files/123')).toBe(publisherProject('https://www.curseforge.com/wow/addons/mastercraft/'));
    expect(publisherProject('https://github.com/other/addon')).not.toBe(publisherProject('https://github.com/author/addon'));
  });
  it('never treats missing or unconfirmed publisher metadata as an installable update', () => {
    expect(updatable({ status: 'Available', candidate: null } as Addon)).toBe(false);
    expect(updatable({ status: 'Check unavailable', candidate: {} } as Addon)).toBe(false);
    expect(updatable({ status: 'Available', candidate: {} } as Addon)).toBe(true);
  });
  it('shows elapsed age for last-seen candidates, including unknown timestamps', () => {
    const now = Date.parse('2026-11-26T12:00:00Z');
    expect(elapsedAge('2026-11-26T09:00:00Z', now)).toBe('3 h old');
    expect(elapsedAge('2026-11-25T12:00:00Z', now)).toBe('1 day old');
    expect(elapsedAge('invalid', now)).toBe('age Unknown');
    expect(elapsedAge('2026-11-27T12:00:00Z', now)).toBe('age Unknown');
  });
  it('reads ages in the COPY wording at every boundary, the same as the ready badge, and never says ago', () => {
    const now = Date.parse('2026-11-26T12:00:00Z');
    const at = (seconds: number) => new Date(now - seconds * 1000).toISOString();
    const cases: [number, string][] = [[0, 'just now'], [59, 'just now'], [60, '1 min old'], [300, '5 min old'], [59 * 60, '59 min old'],
      [3600, '1 h old'], [3 * 3600, '3 h old'], [23 * 3600, '23 h old'], [24 * 3600, '1 day old'], [47 * 3600, '1 day old'], [48 * 3600, '2 days old']];
    for (const [seconds, words] of cases) {
      expect(elapsedAge(at(seconds), now)).toBe(words);
      expect(ageLabel(at(seconds), now)).toBe(words);
    }
    expect(elapsedAge(at(-300), now)).toBe('just now'); // up to 5 minutes ahead is still read
    expect(elapsedAge(new Date(now + 300_001).toISOString(), now)).toBe('age Unknown');
    expect(elapsedAge(undefined, now)).toBe('age Unknown');
    const outputs = [...cases.map(([seconds]) => elapsedAge(at(seconds), now)), elapsedAge('invalid', now), elapsedAge(undefined, now)];
    for (const words of outputs) expect(words).not.toMatch(/\bago\b|\bhr\b|\b[A-Z]{2,}\b|!/);
  });
  it('counts cached candidates separately from fresh available updates', () => {
    const candidate = {} as Addon['candidate'];
    expect(updateCounts([
      {status: 'Available', candidate}, {status: 'Last seen', candidate},
      {status: 'Last seen', candidate}, {status: 'Current', candidate: null},
    ] as Addon[])).toEqual({available: 1, lastSeen: 2});
  });
  it('does not auto-refresh an uncached or disconnected collection', () => {
    const snapshot = {installation_state: 'connected', cache_state: 'saved', packages: [{}], pending: false} as Snapshot;
    expect(mayAutoRefresh(snapshot)).toBe(true);
    expect(mayAutoRefresh({...snapshot, cache_state: 'missing'})).toBe(false);
    expect(mayAutoRefresh({...snapshot, installation_state: 'unavailable'})).toBe(false);
  });
  it('never calls a disconnected saved collection up to date', () => {
    const base = {installation: 'connected', cache: 'saved', managed: 3, available: 0, lastSeen: 0, attention: 0} as const;
    expect(heroCopy(base)).toEqual({eyebrow: 'YOUR NEXT STEP', heading: 'You’re up to date'});
    const saved = heroCopy({...base, installation: 'unavailable'});
    expect(saved).toEqual({eyebrow: 'SAVED COLLECTION ONLY', heading: 'Showing saved results only'});
    expect(heroCopy({...base, installation: 'unavailable', attention: 1}).heading).not.toBe('You’re up to date');
    expect(heroCopy({...base, installation: 'unavailable', cache: 'missing'}).heading).toBe('Publisher results not cached yet');
    expect(heroCopy({...base, installation: 'unavailable', lastSeen: 2}).heading).toBe('2 updates last seen');
  });
  it('shows only measured completion, not fabricated progress', () => {
    expect(progressPercent({ phase: 'preparing', total: 10, completed: 3 } as Job)).toBeUndefined();
    expect(progressPercent({ phase: 'downloading', bytes_total: 100, bytes_done: 30 } as Job)).toBe(30);
    expect(progressPercent({ phase: 'installed', total: 4, completed: 2 } as Job)).toBe(50);
    expect(progressPercent({ state: 'failed', phase: 'installing', total: 4, completed: 2 } as Job)).toBe(50);
  });
  it('keeps unknown sizes and totals indeterminate', () => {
    expect(progressPercent({ phase: 'downloading', bytes_done: 30 } as Job)).toBeUndefined();
    expect(progressPercent({ phase: 'downloading', bytes_done: 30, bytes_total: null } as Job)).toBeUndefined();
    expect(progressPercent({ phase: 'downloading', bytes_done: 30, bytes_total: 0 } as Job)).toBeUndefined();
    expect(progressPercent({ phase: 'downloading', bytes_done: null, bytes_total: 100 } as Job)).toBeUndefined();
    expect(progressPercent({ phase: 'downloading', bytes_done: -5, bytes_total: 100 } as Job)).toBeUndefined();
    expect(progressPercent({ phase: 'downloading', bytes_done: 150, bytes_total: 100 } as Job)).toBe(100);
    expect(progressPercent({ phase: 'installing', total: 0, completed: 0 } as Job)).toBeUndefined();
    expect(progressPercent({ phase: 'installing', total: 3 } as Job)).toBeUndefined();
    const downloading = { state: 'preparing', stage: 'downloading', bytes_done: 40 } as JobItem;
    expect(itemProgressPercent(downloading)).toBeUndefined();
    expect(itemProgressPercent({ ...downloading, bytes_total: 80 })).toBe(50);
    // Bytes from an earlier download are not installation progress.
    expect(itemProgressPercent({ ...downloading, state: 'installing', bytes_total: 40 })).toBeUndefined();
    expect(itemProgressPercent({ ...downloading, state: 'untouched', archive_bytes: 40 })).toBeUndefined();
    expect(itemProgressPercent({ state: 'installed' } as JobItem)).toBe(100);
  });
  const mixed = {
    id: 'job-2', action: 'update', state: 'failed',
    items: [
      { id: 'alpha', name: 'Alpha', from_version: '1.0', to_version: '2.0', state: 'installed', receipt: 'r1', next_action: 'none' },
      { id: 'bravo', name: 'Bravo', from_version: '1.0', to_version: '2.0', state: 'blocked', next_action: 'review_details' },
      { id: 'charlie', name: 'Charlie', from_version: '1.0', to_version: '2.0', state: 'interrupted', next_action: 'none' },
      { id: 'delta', name: 'Delta', from_version: '1.0', to_version: '2.0', state: 'interrupted', next_action: 'retry' },
      { id: 'echo', name: 'Echo', from_version: '1.0', to_version: '2.0', state: 'untouched', next_action: 'refresh_updates' },
    ],
    retry: { completed: ['alpha', 'charlie'], verified: { charlie: 'r2' }, retryable: ['bravo', 'delta'], needs_review: ['echo'], blocked_by: null },
  } as unknown as Job;
  it('retries only the unfinished exact releases the engine marked retryable', () => {
    expect(retryPlan(mixed)).toEqual({ keys: ['bravo', 'delta'], completed: ['alpha', 'charlie'], needsReview: ['echo'], blockedBy: null });
    expect(retryableItems(mixed).map(item => item.id)).toEqual(['bravo', 'delta']);
    expect(retryPayload(mixed)).toEqual({ job_id: 'job-2', keys: ['bravo', 'delta'] });
    // A commit verified after an interruption is never resent, even if listed as retryable.
    const conflicting = { ...mixed, retry: { ...mixed.retry!, retryable: ['charlie', 'delta', 'ghost'] } };
    expect(retryPlan(conflicting).keys).toEqual(['delta']);
    expect(retryPayload({ ...mixed, retry: { ...mixed.retry!, retryable: [], blocked_by: 'recovery_required' } })).toBeNull();
    // Without the engine's retry view there is nothing to guess from.
    expect(retryPlan({ ...mixed, retry: undefined })).toEqual({ keys: [], completed: [], needsReview: [], blockedBy: 'unknown' });
    expect(retryPayload(null)).toBeNull();
  });
  it('keeps completed installations visible beside unfinished work', () => {
    const outcome = {
      total: 5, counts: { installed: 2, blocked: 1, untouched: 1, interrupted: 1, manual_required: 0 },
      completed: [{ id: 'alpha', receipt: 'r1' }, { id: 'charlie', receipt: 'r2', verified_after_interruption: true }],
      unfinished: [{ id: 'bravo', state: 'blocked' }, { id: 'delta', state: 'interrupted' }, { id: 'echo', state: 'untouched' }],
    };
    expect(jobOutcome({ ...mixed, outcome })).toBe(outcome);
    const derived = jobOutcome(mixed)!;
    expect(derived.counts).toEqual({ installed: 1, blocked: 1, untouched: 1, interrupted: 2, manual_required: 0 });
    expect(derived.completed).toEqual([{ id: 'alpha', name: 'Alpha', from_version: '1.0', to_version: '2.0', receipt: 'r1' }]);
    expect(derived.unfinished.map(row => [row.id, row.state])).toEqual([['bravo', 'blocked'], ['charlie', 'interrupted'], ['delta', 'interrupted'], ['echo', 'untouched']]);
    expect(jobOutcome(null)).toBeUndefined();
  });
});
describe('Install, Play and AI brief continuation', () => {
  const installed = 'Updated 1 addon. Your settings were kept.';
  const item = (id: string, state: string): JobItem => ({ id, name: id.toUpperCase(), from_version: '1', to_version: '2', state });
  const update = (fields: Partial<Job>): Job => ({ id: 'j', action: 'update', state: 'complete', phase: 'launch_finished', message: '', started: '', completed: 1, total: 1, ...fields });
  const launched = { state: 'complete', message: 'WoW Forever is running. Enjoy your adventure.', observed: true };
  it('prefers the engine continuation when the engine sent one', () => {
    const engine: Continuation = { install: { state: 'complete', message: 'From the engine', installed: 3, total: 3 },
      launch: { state: 'none', requested: false }, brief: { state: 'none', requested: false } };
    expect(jobContinuation(update({ continuation: engine, launch: { state: 'needs_attention' }, items: [] }))).toBe(engine);
    expect(jobContinuation(update({ action: 'check' }))).toBeUndefined();
    expect(jobContinuation(null)).toBeUndefined();
  });
  it('keeps a complete install separate from a Battle.net launch that needs attention', () => {
    const launch = { state: 'needs_attention', message: 'Your addons are ready. Battle.net needs attention—check sign-in or its Play button.', observed: false, play_invoked: true };
    const job = update({ items: [item('a', 'installed')], play_requested: true, launch_requested: true, launch,
      install_message: installed, message: 'Updated; game launch needs attention.',
      result: { message: 'Updated; game launch needs attention.', install_message: installed, launch, installed: 1 } });
    expect(jobContinuation(job)).toEqual({
      install: { state: 'complete', message: installed, installed: 1, total: 1 },
      launch: { state: 'needs_attention', requested: true, message: launch.message, observed: false, play_invoked: true },
      brief: { state: 'none', requested: false },
    });
  });
  it('reports a failed update as Play not attempted, never as a launch failure', () => {
    const message = 'B (2): Publisher unavailable No addons from this batch were installed.';
    const job = update({ state: 'failed', items: [item('a', 'untouched'), item('b', 'blocked')], play_requested: true, brief_requested: true,
      message, result: { message, install_message: message, failed: true } });
    const view = jobContinuation(job)!;
    expect(view.install).toEqual({ state: 'failed', message, installed: 0, total: 2 });
    expect(view.launch).toEqual({ state: 'not_attempted', requested: true, message: 'WoW was not started because the update did not finish.' });
    expect(view.brief).toEqual({ state: 'none', requested: true });
    const refused = jobContinuation(update({ state: 'failed', play_requested: true, message: 'Your collection changed.' }))!;
    expect([refused.install.state, refused.install.message, refused.launch.state]).toEqual(['failed', 'Your collection changed.', 'not_attempted']);
  });
  it('changes only the brief when the optional AI brief fails after install and Play', () => {
    const base = update({ items: [item('a', 'installed')], play_requested: true, brief_requested: true, launch: launched,
      install_message: installed, message: installed, result: { message: installed, install_message: installed, launch: launched } });
    const before = jobContinuation(base)!;
    expect(before.launch).toEqual({ state: 'complete', requested: true, message: launched.message, observed: true });
    const failed = jobContinuation({ ...base, brief: { state: 'failed', message: 'Codex is not installed' } })!;
    const sync = jobContinuation({ ...base, result: { ...base.result!, brief_error: 'The optional brief was unavailable: no Codex' } })!;
    for (const view of [failed, sync]) {
      expect(view.install).toEqual(before.install);
      expect(view.launch).toEqual(before.launch);
      expect(view.brief.state).toBe('failed');
    }
    expect(failed.brief).toEqual({ state: 'failed', requested: true, message: 'Codex is not installed' });
    expect(jobContinuation({ ...base, brief: { state: 'running' } })!.brief).toEqual({ state: 'running', requested: true });
  });
  it('never presents a restart while waiting for Battle.net as a new or finished launch', () => {
    const job = update({ state: 'interrupted', phase: 'launch_requested', items: [item('a', 'installed')], play_requested: true,
      launch_requested: true, launch: { state: 'requested' }, install_message: installed,
      message: 'The previous action stopped. Review its result or recover before retrying.' });
    const view = jobContinuation(job)!;
    expect(view.install).toEqual({ state: 'complete', message: installed, installed: 1, total: 1 });
    expect(view.launch.state).toBe('needs_attention');
    expect(view.launch.observed).toBe(false);
    const waiting = jobContinuation({ ...job, state: 'running' })!;
    expect([waiting.install.state, waiting.launch.state, waiting.launch.message]).toEqual(['complete', 'requested', 'Starting WoW Forever through Battle.net']);
  });
  it('waits for installation before Play and reports play-only updates as nothing to install', () => {
    const running = jobContinuation(update({ state: 'running', items: [item('a', 'preparing')], play_requested: true, message: 'Preparing A' }))!;
    expect(running.install).toEqual({ state: 'running', message: 'Preparing A', installed: 0, total: 1 });
    expect(running.launch).toEqual({ state: 'not_attempted', requested: true, message: 'Play starts after the selected updates finish.' });
    const playOnly = jobContinuation(update({ items: [], play_requested: true, launch: launched, install_message: 'No addon updates were selected.',
      result: { message: launched.message, install_message: 'No addon updates were selected.', launch: launched } }))!;
    expect([playOnly.install.state, playOnly.launch.state]).toEqual(['none', 'complete']);
  });
  it('reports a running job whose selected items all have receipts as install complete', () => {
    const done = jobContinuation(update({ state: 'running', phase: 'installed', items: [item('a', 'installed')], play_requested: true, message: 'Installed A' }))!;
    expect(done.install).toEqual({ state: 'complete', message: 'Installed 1 selected release.', installed: 1, total: 1 });
    expect(done.launch.state).toBe('not_attempted');
    const mid = jobContinuation(update({ state: 'running', items: [item('a', 'installed'), item('b', 'preparing')], message: 'Preparing B' }))!;
    expect(mid.install).toEqual({ state: 'running', message: 'Preparing B', installed: 1, total: 2 });
    const playOnly = jobContinuation(update({ state: 'running', items: [], play_requested: true, message: 'Starting' }))!;
    expect(playOnly.install.state).toBe('running');
  });
});
