import type {AddonFamily, AddonModule, CollectionCounts} from './AddonModules';
import { invoke } from '@tauri-apps/api/core';
import { listen } from '@tauri-apps/api/event';

type NotePreview = {note_coverage?: NoteCoverage; note_excerpt?: boolean; notes_url?: string};
export type Release = NotePreview & { id: number | string; version: string; name: string; beta: boolean; size?: number; download_blocker?: string; notes: string; changelog_url: string; url: string; provider?: string; project_id?: string | number; tag?: string; sha256?: string; sha1?: string; md5?: string; flavour?: string; game_version?: string };
export type PresenceMismatch = {folder: string; state: 'missing' | 'not_directory' | 'linked'};
export type Addon = NotePreview & { id: string; name: string; version: string; source: string; folders: string[]; status: string; reason: string; notes: string; changelog_url: string; candidate: Release | null; issue?: UpdateIssue; last_seen_at?: string; modules?: AddonModule[]; family?: AddonFamily | null; presence_mismatches?: PresenceMismatch[] | null };
export type LaunchResult = { state: string; message?: string; observed?: boolean; already_running?: boolean; play_invoked?: boolean; needs_attention?: boolean };
export type NoteCoverage = 'exact_release' | 'published_interval' | 'external_link' | 'uncaptured';
// The public sources an optional AI brief was written from, as the engine recorded them.
export type BriefSource = {name?: string; from_version?: string; to_version?: string; coverage?: NoteCoverage; url?: string; release_url?: string; versions?: string[]};
export type ChangeNote = {id?: string; name: string; from_version: string; to_version: string; url: string; notes: string; coverage?: NoteCoverage; coverage_reason?: string; truncated?: boolean; release_url?: string; versions?: string[]; captured_at?: string; linked_notes?: {url: string; message?: string; coverage?: string}};
export type JobNotes = { entries: ChangeNote[] };
export type ChangeHistory = { entries: (ChangeNote & {id: string; receipt: string; installed_at: string})[] };
// defer_available: WoW itself is open, so this selection can be prepared now and installed after WoW closes.
// AW-07: kind names the cause, action the one next action, message the original evidence. requires
// names the providers (job item ids) a dependency waits for.
export type UpdateIssue = {kind: string; action: string; message?: string; defer_available?: boolean; requires?: string[]};
// One entry of the engine's ordered list of what to resolve; the first entry is resolved first.
export type Prerequisite = {id: string; name?: string | null; from_version?: string | null; to_version?: string | null; kind: string; action: string; message?: string | null; also: string[]; requires?: string[]};
export type StorageTotal = {bytes: number; count: number; complete: boolean};
export type StorageSummary = {archives: StorageTotal; recovery: StorageTotal};
export type RecoveryFolder = {name: string; state: 'previous' | 'replacement' | 'awaiting_restore' | 'blocked'};
export type RecoveryReceipt = {id: string; recovered_at: string; folders: string[]};
export type RecoveryStatus = {
  pending: {id: string; started_at: string | null; folders: RecoveryFolder[]; can_recover: boolean} | null;
  last_recovered: RecoveryReceipt | null;
};
export type RecoveryResult = {message: string; receipt: string};
export type UndoAddon = {name: string; from_version: string | null; to_version: string};
export type UndoEntry = {receipt: string; action: 'update' | 'remove'; completed_at: string | null; addons: UndoAddon[]};
export type UndoHistory = {entries: UndoEntry[]};
export type UndoFolder = {name: string; action: 'restore' | 'replace' | 'remove'};
export type UndoPreview = Pick<UndoEntry, 'receipt' | 'action' | 'addons'> & {id: string; folders: UndoFolder[]};
export type UndoResult = RecoveryResult & {completed_at?: string};
export type UpdateResult = { message: string; install_message?: string; launch?: LaunchResult; installed?: number; outcome?: JobOutcome; failed?: boolean; cancelled?: boolean; brief?: string; brief_error?: string };
// A batch prepared in Kitguide's private storage while WoW was open. 'waiting' writes nothing to the game;
// 'committing' installs after require_closed passed; Play and the AI brief are never started for it.
export type Deferred = { state: 'preparing' | 'waiting' | 'committing' | 'cancelled' | 'finished'; keys?: string[]; play_skipped?: boolean; brief_skipped?: boolean; resumed?: boolean };
export type UpdateSelection = { keys: string[]; fingerprint: string };
// 'none' means the exact release is committed; 'retry' means nothing blocked this release itself.
// Other values are UpdateIssue actions such as 'recover', 'refresh_updates' or 'open_publisher'.
export type NextAction = 'none' | 'retry' | UpdateIssue['action'];
// AW-CF-S0: how a hand-downloaded ZIP may resume an exact release. The engine decides; this only labels it.
export type ManualVerification = 'publisher_sha256' | 'user_selected_zip';
export type JobItem = { id: string; name: string; from_version?: string; to_version?: string; state: string; stage?: string; message?: string; source?: string; release_id?: number | string; release_url?: string; release_file?: string; release_sha256?: string | null; release_size?: number | null; candidate_identity?: string; manual_import_available?: boolean; manual_verification?: ManualVerification | null; manual_zip?: { verification: ManualVerification; file_name: string; local_sha256: string }; bytes_done?: number | null; bytes_total?: number | null; archive_bytes?: number; elapsed_seconds?: number; receipt?: string; issue?: UpdateIssue; causes?: UpdateIssue[]; next_action?: NextAction | null };
export type OutcomeState = 'installed' | 'blocked' | 'untouched' | 'interrupted' | 'manual_required';
type OutcomeRelease = { id: string; name?: string; from_version?: string; to_version?: string };
// Per-package results; transactions are per package, so a selection is never all-or-nothing.
export type JobOutcome = {
  total: number;
  counts: Record<OutcomeState, number> & Record<string, number>;
  completed: (OutcomeRelease & { receipt?: string | null; verified_after_interruption?: boolean })[];
  unfinished: (OutcomeRelease & { state: string; next_action?: NextAction | null })[];
};
export type RetryBlocker = 'not_unfinished' | 'installation_unavailable' | 'unreadable' | 'recovery_required' | 'different_installation' | 'nothing_unfinished' | 'resolve_first';
// The engine's read-only retry view. retryable is exactly what retry_update accepts now.
// resolve_first releases have a recorded cause a retry cannot clear; they are never retryable.
export type RetryEligibility = { completed: string[]; verified: Record<string, string>; retryable: string[]; needs_review: string[]; resolve_first?: string[]; blocked_by: RetryBlocker | null };
export type Job = { id: string; state: string; action: string; phase: string; message: string; started: string; finished?: string; completed: number; total: number; bytes_done?: number | null; bytes_total?: number | null; package?: string; items?: JobItem[]; issue?: UpdateIssue; launch?: LaunchResult; install_message?: string; result?: UpdateResult; outcome?: JobOutcome; retry?: RetryEligibility; prerequisites?: Prerequisite[]; brief?: { state: string; text?: string; message?: string; sources?: BriefSource[] }; play_requested?: boolean; brief_requested?: boolean; launch_requested?: boolean; continuation?: Continuation; selection?: UpdateSelection; deferred?: Deferred; waiting_on?: string };
// Installation, Play and the optional AI brief as three separate results. The engine rebuilds
// this on every read; installation never comes from the launcher or the brief.
export type InstallState = 'none' | 'running' | 'waiting' | 'complete' | 'failed' | 'interrupted' | 'cancelled';
export type LaunchState = 'none' | 'not_attempted' | 'requested' | 'complete' | 'needs_attention';
export type BriefState = 'none' | 'running' | 'complete' | 'failed' | 'interrupted';
export type Continuation = {
  install: { state: InstallState; message?: string | null; installed: number; total: number };
  launch: { state: LaunchState; requested: boolean; message?: string | null; observed?: boolean; already_running?: boolean; play_invoked?: boolean; deferred?: boolean };
  brief: { state: BriefState; requested: boolean; message?: string };
};
// The engine's copy of the old app ID's folder (--migrate-from); the last five come in its stopped reply. HomeMigrationNotice.tsx shows it.
export type HomeMigration = { status: 'migrated' | 'already_migrated' | 'nothing_to_migrate' | 'same_folder' | 'conflict' | 'refused_link' | 'verify_failed' | 'old_app_running' | 'failed'; files: number };
export type Snapshot = { version: string; game: { path: string; build: string | null } | null; installation_state: 'not_selected' | 'connected' | 'unavailable'; cache_state: 'missing' | 'saved'; presence_mismatch_count: number | null; packages: Addon[]; counts?: CollectionCounts; external: { folder: string; name: string; version: string }[]; pending: boolean; fingerprint: string; checked_at?: string; checked_at_confirmed?: boolean; last_attempt_at?: string; job: Job | null; last_update?: Job | null; startup_error: string; migration?: HomeMigration | null; browsers: string[]; browser_preference?: string | null; codex_available: boolean };
export type Resolved = { intent: { source: string }; releases: Release[]; manual: boolean; message?: string; url?: string };
export type Plan = { id: string; name?: string; version?: string; folders: string[]; bytes?: number };
export type RecipePreview = { rows: { name: string; url: string; status: "missing" | "already_installed" | "needs_review"; channel: string; family?: string; installed_version?: string | null; shared_version?: string; reason?: string }[]; counts?: {projects: number; packages: number; installed_folders: number} };
export type PreparedCollection = { plans: { plan: string; name: string; version: string; folders?: string[] }[]; attention: { name: string; url: string; reason: string; family?: string | null }[]; counts?: CollectionCounts };
export type DiscoveredAddon = AddonModule & {version: string; sources: string[]; preferred: string | null; curseforge_id?: number; evidence: string; manager: string | null; linked_source?: string; status: string};
export type SourceDiscovery = {message: string; rows: DiscoveredAddon[]; groups?: {id:string; name:string; modules:DiscoveredAddon[]; evidence:string}[]};
export type Action = 'storage_summary' | 'change_history' | 'snapshot' | 'start_job' | 'job_status' | 'job_notes' | 'retry_update' | 'cancel_update' | 'browser_preference' | 'check' | 'resolve' | 'read_changes' | 'install' | 'apply' | 'remove_plan' | 'recovery_status' | 'recover' | 'update' | 'export_collection' | 'preview_collection' | 'prepare_collection' | 'apply_collection' | 'discover_existing' | 'link_existing' | 'adoption_plan' | 'switch_source' | 'feature_snapshot' | 'feature_save' | 'feature_draft' | 'feature_accept' | 'feature_undo' | 'feature_export' | 'feature_import' | 'waypoint_inbox' | 'cooldowns_view' | 'skills_view' | 'raid_readiness_view' | 'waypoint_inbox_dismiss' | 'waypoint_inbox_review' | 'waypoint_inbox_create' | 'guild_sharing_status' | 'guild_sharing_tick' | 'guild_pairing_status' | 'guild_pairing_begin_url' | 'guild_pairing_pair' | 'guild_pairing_check' | 'guild_pairing_clear_key' | 'guild_consent_status' | 'guild_consent_preview' | 'guild_consent_grant' | 'guild_consent_revoke' | 'guild_consent_check' | 'guild_forget_status' | 'guild_forget' | 'guild_forget_clear_local' | 'guild_matrix_view' | 'coach_shared_log_append' | 'coach_shared_log_view' | 'coach_chat_send' | 'coach_signin_status' | 'coach_signin_start' | 'coach_signin_disconnect' | 'coach_signin_manage_usage';
// open_sha256 is the banner file behind the open draft ("" when none). It is the only file Dismiss sets aside.
export type WaypointInbox = { count: number; path: string; open_sha256: string; files: { name: string; error: string; sha256: string }[] };
export async function request<T>(action: Action | 'undo_history' | 'undo_preview' | 'undo_apply', payload: object = {}): Promise<T> {
  try {
    return await invoke<T>('request', { action, payload });
  } catch (reason) {
    if (reason && typeof reason === 'object' && 'code' in reason && typeof reason.code === 'string'
        && 'message' in reason && typeof reason.message === 'string') {
      const { code, message } = reason;
      throw Object.assign(new Error(message), { code, toString: () => message }, 'migration' in reason && { migration: reason.migration });
    }
    throw reason;
  }
}
// The stopped move's typed outcome, from the shell's home_migration_stopped rejection; null for any other reason (B7).
export function stoppedMove(reason: unknown): HomeMigration | null {
  if (!reason || typeof reason !== 'object' || !('code' in reason) || reason.code !== 'home_migration_stopped' || !('migration' in reason)) return null;
  const { status, files } = (reason.migration && typeof reason.migration === 'object' ? reason.migration : {}) as Record<string, unknown>;
  return typeof status === 'string' && typeof files === 'number' && Number.isFinite(files) ? { status: status as HomeMigration['status'], files } : null;
}
// Only from the banner's Try again click: the shell ends the stopped engine, so the next request starts one that moves again.
export const retryHomeMove = (): Promise<void> => invoke('retry_home_move');
export const chooseGame = (): Promise<Snapshot | null> => invoke('choose_game');
export const importZip = (source: string, packageId?: string): Promise<Plan | null> => invoke('import_zip', { source, packageId: packageId || null });
export const resumeUpdate = (jobId: string, packageId: string): Promise<Job | null> => invoke('resume_update', { jobId, packageId });
export const openPublisher = (url: string): Promise<void> => invoke('open_publisher', { url });
export const saveCollection = (): Promise<unknown> => invoke('save_collection');
export const readCollection = (): Promise<string | null> => invoke('read_collection');
export const saveFeaturePlan = (): Promise<{ saved: boolean; files: number }> => invoke('save_feature_plan');
export const readWaypointFile = (): Promise<string | null> => invoke('read_waypoint_file');
export const onProgress = (handler: (job: Job) => void) => listen<Job>('operation-progress', e => handler(e.payload));
export const onCloseDeferred = (handler: (text: string) => void) => listen<string>('close-deferred', e => handler(e.payload));

// Presentation only; the shared backend validates and saves the actual identity.
export function publisherProject(value: string): string {
  try {
    const url = new URL(value.trim());
    const parts = url.pathname.split('/').filter(Boolean);
    if (url.hostname === 'github.com' && parts.length >= 2) return `github:${parts.slice(0,2).join('/').toLowerCase()}`;
    if (['curseforge.com', 'www.curseforge.com'].includes(url.hostname) && parts[0] === 'wow' && parts[1] === 'addons' && parts[2]) return `curseforge:${parts[2].toLowerCase()}`;
  } catch { /* The backend supplies the validation message when submitted. */ }
  return value.trim();
}

export function updatable(addon: Addon): boolean {
  return !!addon.candidate && ['Available', 'Last seen'].includes(addon.status);
}
export function updateCounts(addons: Addon[]): {available: number; lastSeen: number} {
  return {
    available: addons.filter(row => row.candidate && row.status === 'Available').length,
    lastSeen: addons.filter(row => row.candidate && row.status === 'Last seen').length,
  };
}
export function mayAutoRefresh(snapshot: Snapshot): boolean {
  return snapshot.installation_state === 'connected' && snapshot.cache_state === 'saved'
    && snapshot.packages.length > 0 && !snapshot.pending;
}
export function heroCopy(state: {installation: Snapshot['installation_state'] | undefined; cache: Snapshot['cache_state'] | undefined; managed: number; available: number; lastSeen: number; attention: number}): {eyebrow: string; heading: string} {
  const {installation, cache, managed, available, lastSeen, attention} = state;
  if (available) return {eyebrow: 'NEW CHANGES AWAIT', heading: `${available} ${available === 1 ? 'update' : 'updates'} available`};
  if (lastSeen) return {eyebrow: 'CACHED RESULTS TO REVIEW', heading: `${lastSeen} ${lastSeen === 1 ? 'update' : 'updates'} last seen`};
  if (!managed) return {eyebrow: 'START YOUR COLLECTION', heading: 'A clean start'};
  if (cache === 'missing') return {eyebrow: 'PUBLISHER RESULTS NOT CACHED', heading: 'Publisher results not cached yet'};
  if (installation === 'unavailable') return {eyebrow: 'SAVED COLLECTION ONLY', heading: 'Showing saved results only'};
  return {eyebrow: 'YOUR NEXT STEP', heading: attention ? 'A few publishers need a look' : 'You’re up to date'};
}
export function elapsedAge(value?: string, now = Date.now()): string {
  const observed = value ? Date.parse(value) : NaN;
  if (!Number.isFinite(observed) || observed - now > 5 * 60 * 1000) return 'age Unknown';
  const seconds = Math.max(0, Math.floor((now - observed) / 1000));
  if (seconds < 60) return 'just now';
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min old`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} h old`;
  return `${Math.floor(seconds / 86400)} ${seconds < 172800 ? 'day' : 'days'} old`;
}
// A percentage only from a measured amount and a known positive total. Anything else is
// indeterminate (undefined): never estimated from a publisher size, elapsed time or an ETA.
function knownPercent(done: unknown, total: unknown): number | undefined {
  if (typeof done !== 'number' || typeof total !== 'number' || !Number.isFinite(done) || !Number.isFinite(total)
      || total <= 0 || done < 0) return undefined;
  return Math.min(100, Math.floor(done / total * 100));
}
export function progressPercent(job: Job): number | undefined {
  if (job.state === 'complete') return 100;
  if (job.phase === 'downloading') return knownPercent(job.bytes_done, job.bytes_total);
  if (['installed', 'installing', 'checked'].includes(job.phase)) return knownPercent(job.completed, job.total);
  return undefined;
}
export function itemProgressPercent(item: JobItem): number | undefined {
  if (item.state === 'installed') return 100;
  if (item.state === 'preparing' && item.stage === 'downloading') return knownPercent(item.bytes_done, item.bytes_total);
  return undefined;
}
// The retained outcome. Older payloads without one are summarized from item states alone.
export function jobOutcome(job: Job | null | undefined): JobOutcome | undefined {
  if (job?.outcome || !job?.items) return job?.outcome;
  const counts: JobOutcome['counts'] = {installed: 0, blocked: 0, untouched: 0, interrupted: 0, manual_required: 0};
  const outcome: JobOutcome = {total: job.items.length, counts, completed: [], unfinished: []};
  for (const {id, name, from_version, to_version, state, receipt, next_action} of job.items) {
    counts[state] = (counts[state] || 0) + 1;
    if (state === 'installed') outcome.completed.push({id, name, from_version, to_version, receipt});
    else outcome.unfinished.push({id, name, from_version, to_version, state, next_action});
  }
  return outcome;
}
// Retry only what the engine marked retryable. Without its retry view nothing is offered,
// so completed receipts (including commits verified after an interruption) are never resent.
export function retryPlan(job: Job | null | undefined): {keys: string[]; completed: string[]; needsReview: string[]; blockedBy: RetryBlocker | 'unknown' | null} {
  const retry = job?.retry;
  if (!job || !retry) return {keys: [], completed: [], needsReview: [], blockedBy: 'unknown'};
  const done = new Set([...retry.completed, ...Object.keys(retry.verified || {})]);
  const listed = new Set((job.items || []).filter(item => item.state !== 'installed').map(item => item.id));
  return {keys: retry.retryable.filter(id => listed.has(id) && !done.has(id)), completed: [...done],
          needsReview: retry.needs_review.filter(id => !done.has(id)), blockedBy: retry.blocked_by};
}
export function retryableItems(job: Job | null | undefined): JobItem[] {
  const keys = new Set(retryPlan(job).keys);
  return (job?.items || []).filter(item => keys.has(item.id));
}
export function retryPayload(job: Job | null | undefined): {job_id: string; keys: string[]} | null {
  const {keys} = retryPlan(job);
  return job && keys.length ? {job_id: job.id, keys} : null;
}
export const deferredPlayMessage = 'Kitguide does not start WoW after updates that waited for it to close. Use Play when you are ready.';
const launchStates: readonly string[] = ['none', 'not_attempted', 'requested', 'complete', 'needs_attention'];
const briefStates: readonly string[] = ['none', 'running', 'complete', 'failed', 'interrupted'];
// The engine continuation when present. Older payloads derive the same shape from
// install_message, result.launch and brief, using the engine's rules: a launch that was never
// attempted is not a launch failure, and Play or the brief never change the install state.
export function jobContinuation(job: Job | null | undefined): Continuation | undefined {
  if (!job || job.action !== 'update') return undefined;
  if (job.continuation) return job.continuation;
  const result: Partial<UpdateResult> = job.result || {};
  const record = result.launch || job.launch;
  const outcome = jobOutcome(job);
  const total = outcome?.total || 0, installed = outcome?.counts.installed || 0;
  const installMessage = result.install_message || job.install_message;
  const running = job.state === 'running';
  let install: Continuation['install'];
  if (job.state === 'waiting') {
    install = {state: 'waiting', message: job.message, installed, total};
  } else if (job.deferred?.state === 'cancelled') {
    install = {state: 'cancelled', message: installMessage || job.message, installed, total};
  // Verified receipts for every selected item make the install final before its message is stored.
  } else if (running && !installMessage && !(total > 0 && installed === total)) {
    install = {state: 'running', message: job.message, installed, total};
  } else {
    const finished = !!installMessage || job.state === 'complete';
    const interrupted = job.state === 'interrupted' || !!outcome?.unfinished.some(row => row.state === 'interrupted');
    const state: InstallState = !total ? (finished ? 'none' : job.state === 'interrupted' ? 'interrupted' : 'failed')
      : installed === total ? 'complete' : interrupted ? 'interrupted' : 'failed';
    let message = installMessage;
    if (!message && state === 'complete') message = `Installed ${installed} selected ${installed === 1 ? 'release' : 'releases'}.`;
    if (!message && !record) message = result.message || job.message;
    install = {state, message, installed, total};
  }
  let launch: Continuation['launch'];
  if (!(job.play_requested || job.launch_requested || record) && job.deferred?.play_skipped) {
    launch = {state: 'not_attempted', requested: false, deferred: true, message: deferredPlayMessage};
  } else if (!(job.play_requested || job.launch_requested || record)) {
    launch = {state: 'none', requested: false};
  } else if (!record || !launchStates.includes(record.state)) {
    launch = {state: 'not_attempted', requested: true, message: running ? 'Play starts after the selected updates finish.'
      : ['complete', 'none'].includes(install.state) ? 'WoW was not started. Use Play when you are ready.'
      : 'WoW was not started because the update did not finish.'};
  } else {
    const {observed, already_running, play_invoked} = record;
    launch = {state: record.state as LaunchState, requested: true, message: record.message,
              ...(observed !== undefined && {observed}), ...(already_running !== undefined && {already_running}),
              ...(play_invoked !== undefined && {play_invoked})};
    if (record.state === 'requested') {
      if (running) launch.message ||= 'Starting WoW Forever through Battle.net';
      else Object.assign(launch, {state: 'needs_attention', observed: false,
        message: 'Kitguide stopped before it could confirm WoW started. Use Play again if the game is not open.'});
    }
  }
  let brief: Continuation['brief'];
  if (job.brief && briefStates.includes(job.brief.state)) {
    brief = {state: job.brief.state as BriefState, requested: true, ...(job.brief.message && {message: job.brief.message})};
  } else if (result.brief_error) {
    brief = {state: 'failed', requested: true, message: result.brief_error};
  } else if (typeof result.brief === 'string') {
    brief = {state: 'complete', requested: true};
  } else {
    brief = {state: 'none', requested: !!job.brief_requested};
  }
  return {install, launch, brief};
}
