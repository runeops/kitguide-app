import { jobContinuation, jobOutcome, progressPercent, retryPayload, retryPlan, retryableItems } from './api';
import type { Addon, Continuation, Job, JobItem, JobOutcome, ManualVerification, UpdateSelection } from './api';

// Presentation for a finished update result. Each package commits on its own, so copy
// here reports per-addon results and never implies the whole selection succeeded together.

const unfinishedLabel: Record<string, string> = {
  blocked: 'Blocked', untouched: 'Not started', interrupted: 'Interrupted',
  manual_required: 'Manual download needed',
};

type Release = { id: string; name?: string | null; from_version?: string | null; to_version?: string | null };
const releaseLabel = ({ id, name, from_version, to_version }: Release) =>
  `${name || id}${from_version || to_version ? ` ${from_version || '?'} → ${to_version || '?'}` : ''}`;

export type OutcomeSummary = {
  headline: string;
  completed: { id: string; label: string; receipt?: string; verifiedAfterInterruption: boolean }[];
  unfinished: { id: string; label: string; state: string }[];
};

// A batch waiting for WoW to close has no result yet: it is neither active nor finished.
export const isWaiting = (job: Job | null | undefined): boolean => !!job && job.action === 'update' && job.state === 'waiting';
const finishedUpdate = (job: Job | null | undefined): job is Job =>
  !!job && job.action === 'update' && job.state !== 'queued' && job.state !== 'running' && job.state !== 'waiting';
const cancelledBatch = (job: Job) => job.deferred?.state === 'cancelled' || !!job.result?.cancelled;

export const DEFER_LABEL = 'Prepare now & finish when WoW closes';
export type DeferButton = { label: string; payload: UpdateSelection & { play: boolean; brief: boolean; defer_until_closed: true }; disabled: boolean };

// Offered only when the engine says WoW itself blocked a fresh update (issue.defer_available), never
// from process names in the message. It resubmits the same selection and flags with the explicit option.
export function deferButton(job: Job | null | undefined, state: { liveGame: boolean; pending: boolean; busy: boolean }): DeferButton | null {
  if (!job || job.action !== 'update' || job.state !== 'failed' || job.issue?.kind !== 'game_open' || !job.issue.defer_available) return null;
  const selection = job.selection;
  if (!selection?.keys?.length || !selection.fingerprint) return null;
  return {
    label: DEFER_LABEL,
    payload: { keys: [...selection.keys], fingerprint: selection.fingerprint, play: !!job.play_requested, brief: !!job.brief_requested, defer_until_closed: true },
    disabled: state.busy || !state.liveGame || state.pending,
  };
}

// Shown on a waiting card: a batch resumed after Kitguide reopened, and the blocker it is waiting on.
export function waitingNote(job: Job | null | undefined): string | null {
  if (!isWaiting(job)) return null;
  const resumed = job!.deferred?.resumed ? 'Kitguide reopened and is still waiting for WoW to close. ' : '';
  const open = job!.waiting_on?.split('Open:')[1]?.trim();
  const blocker = open ? `Still open: ${open}.` : job!.waiting_on || '';
  return (resumed + blocker).trim() || null;
}

export type CancelButton = { label: string; payload: { job_id: string }; disabled: boolean };
// Cancel belongs to a batch that is still waiting; once committing starts it is no longer offered.
export function cancelButton(job: Job | null | undefined, state: { busy: boolean }): CancelButton | null {
  if (!isWaiting(job)) return null;
  return { label: 'Cancel prepared updates', payload: { job_id: job!.id }, disabled: state.busy };
}

// Rendered in the progress card itself, never only inside the collapsed per-addon list.
export function outcomeSummary(job: Job | null | undefined): OutcomeSummary | undefined {
  if (!finishedUpdate(job)) return undefined;
  const outcome: JobOutcome | undefined = jobOutcome(job);
  if (!outcome || !outcome.total) return undefined;
  const done = outcome.completed.length;
  const open = outcome.unfinished.length;
  const noun = outcome.total === 1 ? 'addon' : 'addons';
  return {
    headline: `Installed ${done} of ${outcome.total} ${noun}${open ? ` · ${open} not finished` : ''}`,
    completed: outcome.completed.map(row => ({
      id: row.id, label: releaseLabel(row), ...(row.receipt ? { receipt: row.receipt } : {}),
      verifiedAfterInterruption: !!row.verified_after_interruption,
    })),
    unfinished: outcome.unfinished.map(row => ({
      id: row.id, label: releaseLabel(row), state: unfinishedLabel[row.state] || row.state.replaceAll('_', ' '),
    })),
  };
}

export function completedIds(job: Job | null | undefined): Set<string> {
  return new Set(jobOutcome(job)?.completed.map(row => row.id) || []);
}

// resolveFirst names the releases whose own cause must be resolved first; the retry never includes them.
export type RetryButton = { payload: { job_id: string; keys: string[] }; label: string; names: string[]; disabled: boolean; needsReview: number; resolveFirst: string[] };

// Shown only for the engine's retryable set. No retry view, recovery pending in the result,
// or nothing retryable means no button: non-installed leftovers are never guessed at.
export function retryButton(job: Job | null | undefined, state: { liveGame: boolean; pending: boolean; busy: boolean }): RetryButton | null {
  if (!finishedUpdate(job)) return null;
  const payload = retryPayload(job);
  if (!payload) return null;
  const count = payload.keys.length;
  return {
    payload,
    label: `Retry ${count} unfinished ${count === 1 ? 'update' : 'updates'}`,
    names: retryableItems(job).map(item => item.name || item.id),
    disabled: state.busy || !state.liveGame || state.pending,
    needsReview: retryPlan(job).needsReview.length,
    resolveFirst: (job.items || []).filter(item => job.retry?.resolve_first?.includes(item.id)).map(item => item.name || item.id),
  };
}

// A manual publisher download that the original exact selection is waiting on. Every identity field
// comes from the job item the engine recorded from the reviewed candidate; a refresh never rewrites
// it. `resume` is 'ready' only when the engine's retry view still lists this exact release.
export type ManualResume = 'ready' | 'needs_review' | 'unverifiable' | 'unavailable';
export type ManualStep = {
  id: string; name: string; version: string | null; page: string | null; file: string | null;
  sha256: string | null; size: number | null; resume: ManualResume; note: string; lastAttempt: string | null;
  verification: ManualVerification | null;
};

// The verification the engine recorded for this item (AW-CF-S0), read back the way the engine reads it:
// an item saved before the field existed could only resume by its publisher SHA-256. Anything else is none.
export function manualVerification(item: JobItem): ManualVerification | null {
  if (!item.manual_import_available) return null;
  if (item.manual_verification !== undefined)
    return item.manual_verification === 'publisher_sha256' || item.manual_verification === 'user_selected_zip' ? item.manual_verification : null;
  return /^[a-f0-9]{64}$/.test(item.release_sha256 || '') ? 'publisher_sha256' : null;
}

export const verificationLabel = (verification: ManualVerification | null): string | null =>
  verification === 'publisher_sha256' ? 'Must match the publisher SHA-256'
    : verification === 'user_selected_zip' ? 'Your selected ZIP: exact file name and every content check, not verified against a publisher checksum'
      : null;

const manualBlocked: Partial<Record<string, string>> = {
  recovery_required: 'Recover the interrupted change before importing this ZIP.',
  installation_unavailable: 'Connect this WoW installation before importing this ZIP.',
  different_installation: 'Choose the installation from this update before importing this ZIP.',
};

// Whether the engine's current retry view lists this release, so an import of it can apply now.
const listed = (plan: ReturnType<typeof retryPlan>, id: string) => plan.keys.includes(id);
// Why an import cannot apply now. Names no button: the card shows none for such a step.
const heldNote = (plan: ReturnType<typeof retryPlan>) => manualBlocked[plan.blockedBy || ''] || 'Refresh these results before importing this ZIP.';

export function manualSteps(job: Job | null | undefined): ManualStep[] {
  if (!finishedUpdate(job) || !['failed', 'interrupted', 'manual_required'].includes(job.state)) return [];
  const done = completedIds(job);
  const plan = retryPlan(job);
  return (job.items || []).filter(item => item.state === 'manual_required' && !done.has(item.id)).map(item => {
    const label = `${item.name || item.id}${item.to_version ? ` ${item.to_version}` : ''}`;
    const file = item.release_file || null;
    const verification = file ? manualVerification(item) : null;
    let resume: ManualResume, note: string;
    // A changed release outranks a missing SHA-256: the step no longer applies, signed or not.
    if (plan.needsReview.includes(item.id)) {
      resume = 'needs_review';
      note = `${label} changed on the publisher or in your collection since you chose it. This download no longer applies: `
        + 'neither this ZIP nor a newer one is accepted here. Check for updates and review the current release.';
    } else if (!verification) {
      resume = 'unverifiable';
      // Names the button only when the card shows it: the same condition as manualImport's 'review'.
      note = 'The publisher gives no SHA-256 for this file, so Kitguide cannot confirm that a downloaded copy is this exact release. '
        + (listed(plan, item.id)
          ? 'Download the ZIP from the release page and choose “Import downloaded ZIP” below to review it separately before '
            + 'anything is installed, or retry the download later.'
          : heldNote(plan));
    } else if (plan.keys.includes(item.id) && verification === 'publisher_sha256') {
      resume = 'ready';
      note = `Download ${file || 'the release ZIP'} from the release page, then import it here. Kitguide accepts it only if its SHA-256 matches; `
        + `the file name can differ. It gets the same checks as an automatic download, installs only ${label}, and does not start WoW.`;
    } else if (plan.keys.includes(item.id)) {
      resume = 'ready';
      note = `Download ${file} from the release page, then import it here. The publisher gives no SHA-256 for this file, so Kitguide `
        + `cannot verify your download against a publisher checksum. It accepts only a ZIP named exactly ${file}, letter for letter `
        + '(a renamed, recapitalised or browser-numbered “(1)” copy is refused), gives it the same checks '
        + `as an automatic download, records it as your selected ZIP with a SHA-256 computed on this PC, installs only ${label}, and does not start WoW.`;
    } else {
      resume = 'unavailable';
      note = heldNote(plan);
    }
    // The publisher's own reason is the original prerequisite; anything else is why the last import was refused.
    const lastAttempt = item.issue && item.issue.kind !== 'publisher_interaction' ? item.message || item.issue.message || null : null;
    return { id: item.id, name: item.name || item.id, version: item.to_version || null, page: item.release_url || null, file,
      sha256: item.release_sha256 || null, size: typeof item.release_size === 'number' ? item.release_size : null, resume, note, lastAttempt,
      verification };
  });
}

// KG-UX-manual-zip: the one import a waiting step of `job` offers. 'resume' is "Import downloaded ZIP & resume" (the
// engine accepts the hand-downloaded file for this exact release). 'review' is "Import downloaded ZIP", the separate
// review-first import (api.importZip) for a release whose downloaded copy Kitguide cannot verify, offered only while
// the engine's current retry view still lists that exact release: 'unverifiable' is decided before the retry view,
// so without this an unverifiable step would still offer it after a check or change the engine could not compare
// (recovery pending, another installation, unreadable). A changed release ('needs_review') or one that cannot be
// imported now ('unavailable') offers neither.
export type ManualImport = 'resume' | 'review' | null;
export function manualImport(step: Pick<ManualStep, 'id' | 'resume'>, job: Job | null | undefined): ManualImport {
  if (step.resume === 'ready') return 'resume';
  return step.resume === 'unverifiable' && listed(retryPlan(job), step.id) ? 'review' : null;
}

// KG-UX-manual-zip: whether an addon row's way forward is a ZIP the user downloads from the publisher, so the row
// offers "Import downloaded ZIP" beside Update / Choose release. Two signals, both rebuilt by the engine on every
// snapshot read, so neither outlives a later check or job:
// - The latest update result (the current job when it is an update, else last_update) still waits for this row's
//   publisher download: its manual step imports (manualImport). Both read the engine's retry view, recomputed
//   against the current check and collection on each read: after a later check that sees another release, or once
//   this addon changed by any route (such as this very import), the step is 'needs_review'; while recovery, another
//   installation or an unreadable state holds it, the release is not listed and nothing imports. A later update job replaces
//   last_update, so an older job's step is never read. A blocked item (a typed cause such as low space) is no
//   manual step at all; a file name the background download refused is a manual step like any other.
// - row.issue 'publisher_interaction': the saved publisher check itself needs the publisher page (status "Choose
//   manually"; the engine's default cause there). A later check replaces it, and an installed change clears it.
// Not used: row.status or row.candidate. An updatable row reads the same before and after a failed download.
export function manualDownloadOnly(row: Pick<Addon, 'id' | 'issue'>, latestUpdate: Job | null | undefined): boolean {
  if (row.issue?.kind === 'publisher_interaction') return true;
  return manualSteps(latestUpdate).some(step => step.id === row.id && manualImport(step, latestUpdate) !== null);
}

// The accessible name of a direct import button: the visible label first, then the addon it is for.
export const importRowLabel = (name: string) => `Import downloaded ZIP for ${name}`;

// Import-and-resume belongs to an unfinished manual step, never a completed receipt or a changed release.
export function canResumeManual(job: Job, item: JobItem): boolean {
  return item.state === 'manual_required' && !!manualVerification(item)
    && manualSteps(job).some(step => step.id === item.id && step.resume === 'ready');
}

// Install, Play and the optional AI brief are separate results (jobContinuation). Play or the
// brief needing attention never relabels the install, and the install never hides behind them.

const installDone = (c: Continuation) => c.install.state === 'complete' || c.install.state === 'none';
// 'requested' outside a live job means the engine stopped before it could confirm the launch.
const playNeedsAttention = (c: Continuation, active: boolean) =>
  c.launch.state === 'needs_attention' || (c.launch.state === 'requested' && !active);
const briefNeedsAttention = (c: Continuation) => c.brief.state === 'failed' || c.brief.state === 'interrupted';
// A requested brief with no record on a job that stopped (for example a restart after Play was
// recorded but before the brief was saved) will never be prepared by that job. A card is stopped
// whenever it is no longer active and the job is not complete: that covers a persisted
// interrupted/failed state and a retained 'running' job whose live engine died. A complete job
// that skipped the brief (no notes to summarize) is not stopped, so it still reads Finished.
const jobStopped = (job: Job, active: boolean) => !active && job.state !== 'complete';
const briefNotStarted = (c: Continuation, stopped: boolean) =>
  stopped && c.brief.requested && c.brief.state === 'none' && installDone(c);

// The chip for a card that is no longer active. "Finished" only when install is complete (or had
// nothing to install), Play is complete or was not requested, and the brief is ready or not
// running. A failed or stopped install keeps its own chip, so Play that never ran there is not
// reported separately; after a complete install, requested Play that never ran (for example a
// restart before the launch was recorded) reads "Play not started", and a requested brief that a
// stopped job never started reads "AI brief not started", never "Finished". The card only shows
// the chip once it is inactive, so `active` defaults to false.
export function statusChip(job: Job, active = false): string {
  if (isWaiting(job)) return 'Waiting for WoW to close';
  if (job.action === 'update' && cancelledBatch(job)) return 'Cancelled before installing';
  const c = jobContinuation(job);
  if (!c) return job.state === 'interrupted' ? 'Stopped before completion' : job.state === 'complete' ? 'Finished' : 'Needs attention';
  if (c.install.state === 'failed') return 'Update needs attention';
  if (c.install.state === 'interrupted' || c.install.state === 'running') return 'Stopped before completion';
  const play = playNeedsAttention(c, active), brief = briefNeedsAttention(c);
  const playNotStarted = c.launch.requested && c.launch.state === 'not_attempted';
  const briefUnstarted = briefNotStarted(c, jobStopped(job, active));
  if (play && brief) return 'Play and AI brief need attention';
  if (play) return briefUnstarted ? 'Play needs attention · AI brief not started' : 'Play needs attention';
  if (playNotStarted) return brief ? 'Play not started · AI brief needs attention' : briefUnstarted ? 'Play and AI brief not started' : 'Play not started';
  if (brief) return 'AI brief needs attention';
  if (briefUnstarted) return 'AI brief not started';
  if (c.brief.state === 'running') return 'Preparing AI brief';
  return 'Finished';
}

// The card's primary line. A job that stopped after its install finished (for example while
// waiting for Battle.net) has no final result, and its generic restart message would read as if
// the install itself stopped, so the install message leads instead.
export function jobHeadline(job: Job, active: boolean): string {
  const c = active ? undefined : jobContinuation(job);
  if (c && installDone(c) && !job.result?.message && c.install.message) return c.install.message;
  return job.result?.message || job.message;
}

export type ContinuationLine = { key: 'install' | 'launch' | 'brief'; label: string; text: string; attention: boolean };

export function installLine(c: Continuation, active: boolean): ContinuationLine | null {
  const { state, message, installed, total } = c.install;
  // While installing, the headline and progress bar already carry the live install status.
  if (state === 'running' && active) return null;
  const counted = total ? `Installed ${installed} of ${total} selected ${total === 1 ? 'release' : 'releases'}.` : '';
  const line = (label: string, text: string | null | undefined, attention: boolean): ContinuationLine =>
    ({ key: 'install', label, text: text || counted || 'Review the per-addon results.', attention });
  if (state === 'waiting') return line('Prepared, not installed yet', 'Nothing in your AddOns folder has changed yet. '
    + 'Keep Kitguide open to finish automatically when WoW and other addon managers close. If you close Kitguide, the prepared updates keep waiting and finish the next time it opens with WoW closed. Battle.net can stay open.', false);
  if (state === 'cancelled') return line('Install cancelled', message || 'No addons from this batch were installed.', false);
  if (state === 'complete') return line('Install complete', message, false);
  if (state === 'none') return line('Install', message || 'No addon updates were selected.', false);
  if (state === 'failed') return line('Install needs attention', message, true);
  return line('Install did not finish', message, true);
}

export function launchLine(c: Continuation, active: boolean): ContinuationLine | null {
  const { state, requested, message } = c.launch;
  // Updates that never asked to launch get no Play line, so no launch failure is invented.
  if (state === 'none' && !requested) return null;
  const line = (label: string, text: string, attention = false): ContinuationLine => ({ key: 'launch', label, text, attention });
  if (playNeedsAttention(c, active)) return line('Play needs attention', state === 'requested'
    ? 'Kitguide stopped before it could confirm WoW started. Use Play again if the game is not open.'
    : message || 'WoW Forever could not be confirmed as started. Use Play again if the game is not open.', true);
  if (state === 'complete') return line('Play', message || 'WoW Forever started.');
  if (state === 'requested') return line('Play', message || 'Starting WoW Forever through Battle.net');
  if (state === 'not_attempted' && c.install.state === 'running') return line('Play', message || 'Play starts after the selected updates finish.');
  // Not attempted is not a launch failure: Play simply did not run.
  return line('Play not started', message || (installDone(c) ? 'WoW was not started. Use Play when you are ready.'
    : 'WoW was not started because the update did not finish.'));
}

export function briefLine(c: Continuation, stopped = false): ContinuationLine | null {
  const { state, requested, message } = c.brief;
  if (state === 'none' && !requested) return null;
  const line = (label: string, text: string, attention = false): ContinuationLine => ({ key: 'brief', label, text, attention });
  if (state === 'running') return line('AI brief', 'Preparing the optional AI brief…');
  if (state === 'complete') return line('AI brief ready', 'The optional AI brief is ready.');
  if (briefNeedsAttention(c)) return line('AI brief needs attention',
    `${message || 'The optional AI brief could not be prepared.'} Your install and Play results are unchanged.`, true);
  if (c.install.state === 'running') return line('AI brief', 'Prepared after the selected updates finish.');
  if (briefNotStarted(c, stopped)) return line('AI brief not started',
    'Kitguide stopped before preparing the optional AI brief. Your install and Play results are unchanged.');
  return line('AI brief', installDone(c) ? 'Waiting to prepare the optional AI brief.'
    : 'Not prepared because the update did not finish.');
}

// Install, Play and AI brief lines in that order; absent results are left out.
export function continuationLines(job: Job, active: boolean): ContinuationLine[] {
  const c = jobContinuation(job);
  if (!c) return [];
  return [installLine(c, active), launchLine(c, active), briefLine(c, jobStopped(job, active))].filter((line): line is ContinuationLine => !!line);
}

// Without a measured percent the bar has no value attribute, so it renders indeterminate.
export function progressBarProps(job: Job): { max: number; value?: number } {
  const value = progressPercent(job);
  return typeof value === 'number' && Number.isFinite(value) ? { max: 100, value } : { max: 100 };
}
