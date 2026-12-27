import AdoptionEditor from './AdoptionEditor';
import AddonModules, { countsText, recipeCountsText } from './AddonModules';
import ErrorNotice from './ErrorNotice';
import ProfessionsPanel from './ProfessionsPanel';
import ReadyBadge from './ReadyBadge.tsx'; // explicit: './ReadyBadge' would find readyBadge.ts first on Windows
import RaidReadinessPage from './RaidReadinessPage';
import RosterPage from './RosterPage';
import TodayPage from './TodayPage';
import GuildPage from './GuildPage';
import FeatureEditor from './FeatureEditor';
import GuildSharingStatus, { useGuildSharing } from './GuildSharingStatus';
import { HomeMigrationBanner, HomeMigrationNotice } from './HomeMigrationNotice';
import { UpdateNotice, updateCheckSuppressed } from './updateNotice';
import InboxBanner, { discardStaleDraft, dismissInbox, watchInbox } from './InboxBanner';
import type { ReviewResult, StaleDraft } from './InboxBanner';
import { observeJobPoll } from './jobPolling';
import { BriefSources, NoteCoverage } from './noteCoverage';
import { useCallback, useEffect, useRef, useState } from 'react';
import { request, chooseGame, importZip, openPublisher, resumeUpdate, saveCollection, readCollection, onProgress, onCloseDeferred, updatable, publisherProject, updateCounts, mayAutoRefresh, heroCopy } from './api';
import { batchLabel, checkboxLabel, clearSelection, currentRelease, dropStale, hiddenChoices, hiddenNames, hiddenSearchText, isSelected, isStale, needsAttention, reconcileSelection, releaseChanged, releaseText, removeLabel, removePayload, removeSelectedText, reviewFor, selectAllAvailable, selectShown, selectionCounts, selectionState, shownRows, sourceLabel, toggleRow, updatePayload, updateRowLabel, updateSelectedText } from './selection';
import type { ReviewEntry, Selection } from './selection';
import { cancelButton, completedIds, continuationLines, deferButton, importRowLabel, isWaiting, jobHeadline, manualDownloadOnly, manualImport, manualSteps, outcomeSummary, progressBarProps, retryButton, statusChip, verificationLabel, waitingNote } from './jobResults';
import { issueName, issueText, itemCauses, prerequisiteLines } from './issues';
import { detailLabel, detailNav, loadView, rowCursor, rowStatus, safeStore, saveView, shows, tableClass, trackRows } from './libraryView';
import type { LibraryView, RowFocus } from './libraryView';
import { DetailNav, LibraryViewOptions, StatusText, VersionText } from './LibraryControls';
import { useRowFocus } from './useRowFocus';
import { undoControls, undoNeedsRecovery, undoSettingsNote } from './undoReview';
import { retryHomeMove, stoppedMove, type HomeMigration } from './api';
import type { Addon, BriefSource, Job, JobNotes, ChangeHistory, ChangeNote, UpdateIssue, Snapshot, Resolved, Plan, RecipePreview, PreparedCollection, SourceDiscovery, WaypointInbox, StorageSummary, StorageTotal, RecoveryFolder, RecoveryResult, RecoveryStatus, UndoEntry, UndoFolder, UndoHistory, UndoPreview, UndoResult } from './api';

type Page = 'updates' | 'collection' | 'settings' | 'features' | 'professions' | 'raid';
type Modal = 'add' | 'remove' | 'import' | 'changes' | 'discovery' | 'source' | 'history' | 'recovery' | 'undo' | null;
const undoFolderText: Record<UndoFolder['action'], string> = {
  restore: 'Restore this folder from the retained copy.',
  replace: 'Replace this folder with its retained version.',
  remove: 'Remove this folder added by the original update.',
};
const time = (value?: string) => value ? new Date(value).toLocaleString([], { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' }) : 'Not checked yet';
const bytes = (value: number) => value >= 1048576 ? `${(value / 1048576).toFixed(1)} MB` : `${Math.ceil(value / 1024)} KB`;
const isActive = (job: Job | null) => job?.state === 'queued' || job?.state === 'running';
const briefActive = (job: Job | null) => job?.brief?.state === 'running' || job?.brief?.state === 'queued';

const recoveryFolderText: Record<RecoveryFolder['state'], string> = {
  previous: 'Its current state matches the record from before the change.',
  replacement: 'The folder matches the replacement from the interrupted change.',
  awaiting_restore: 'The folder is missing. Its previous files are available for recovery.',
  blocked: 'Kitguide couldn’t verify the folder or the files needed for recovery.',
};

function storageSize(value: number) {
  const units = ['bytes', 'KiB', 'MiB', 'GiB', 'TiB'];
  const unit = Math.min(units.length - 1, Math.floor(Math.log(Math.max(1, value)) / Math.log(1024)));
  const size = value / 1024 ** unit;
  return `${size.toLocaleString(undefined, { maximumFractionDigits: unit ? 1 : 0 })} ${value === 1 ? 'byte' : units[unit]}`;
}

function storageTotal(total: StorageTotal, singular: string, plural: string) {
  if (!total.complete && !total.count && !total.bytes) return 'Total unavailable';
  const count = `${total.count.toLocaleString()} ${total.count === 1 ? singular : plural}`;
  return `${storageSize(total.bytes)} · ${count}${total.complete ? '' : ' counted (partial total)'}`;
}

function StoragePanel({disabled}: {disabled: boolean}) {
  const [summary, setSummary] = useState<StorageSummary | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(false);

  async function check() {
    setLoading(true);
    setError(false);
    setSummary(null);
    try {
      setSummary(await request<StorageSummary>('storage_summary'));
    } catch {
      setError(true);
    } finally {
      setLoading(false);
    }
  }

  return <article className="panel">
    <h2>Kitguide storage</h2>
    <p>See how much room saved downloads and recovery copies use.</p>
    <button disabled={disabled || loading} onClick={() => void check()}>Check storage</button>
    <div className="storage-result" role="status">
      {loading && <p>Counting saved downloads and recovery copies…</p>}
      {error && <p>Couldn’t read the storage totals. Try checking again.</p>}
      {summary && <dl>
        <dt>Saved download archives</dt><dd>{storageTotal(summary.archives, 'archive', 'archives')}</dd>
        <dt>Retained recovery copies</dt><dd>{storageTotal(summary.recovery, 'entry', 'entries')}</dd>
      </dl>}
    </div>
  </article>;
}

export default function App() {
  const [data, setData] = useState<Snapshot | null>(null);
  const [page, setPage] = useState<Page | 'roster' | 'guild' | 'today'>('updates'); // 'roster', 'guild' and 'today' sit here: the Page line above is pinned by readyBadge.test
  const [foreground, setForeground] = useState(false);
  const [starting, setStarting] = useState(false);
  const [connected, setConnected] = useState(false);
  const [message, setMessage] = useState('');
  const [error, setError] = useState('');
  const [homeStopped, setHomeStopped] = useState<HomeMigration | null>(null); // a stopped app ID move: the engine answers nothing else
  const [job, setJob] = useState<Job | null>(null);
  const [stoppedJobId, setStoppedJobId] = useState<string | null>(null);
  const [lastUpdate, setLastUpdate] = useState<Job | null>(null);
  const [jobNotes, setJobNotes] = useState<{id: string; data: JobNotes} | null>(null);
  const [selected, setSelected] = useState<Selection>(new Map());
  const [search, setSearch] = useState('');
  const [modal, setModal] = useState<Modal>(null);
  const [url, setUrl] = useState('');
  const [beta, setBeta] = useState(false);
  const [resolved, setResolved] = useState<Resolved | null>(null);
  const [plan, setPlan] = useState<Plan | null>(null);
  // The exact Collection choices a Remove selected confirmation was opened for, named in that dialog.
  const [removing, setRemoving] = useState<ReviewEntry[]>([]);
  const [chosenAddon, setChosenAddon] = useState<Addon | null>(null);
  const [recipe, setRecipe] = useState('');
  const [sharedVersions, setSharedVersions] = useState(false);
  const [importPreview, setImportPreview] = useState<RecipePreview | null>(null);
  const [importSelection, setImportSelection] = useState<Set<number>>(new Set());
  const [prepared, setPrepared] = useState<PreparedCollection | null>(null);
  const [discovery, setDiscovery] = useState<SourceDiscovery | null>(null);
  const [brief, setBrief] = useState(false);
  const [briefText, setBriefText] = useState('');
  const [briefSources, setBriefSources] = useState<BriefSource[]>([]);
  const [linkedChanges, setLinkedChanges] = useState<ChangeNote | null>(null);
  const [history, setHistory] = useState<ChangeHistory | null>(null);
  const [historyError, setHistoryError] = useState('');
  const [recovery, setRecovery] = useState<RecoveryStatus | null>(null);
  const [recoveryConfirmed, setRecoveryConfirmed] = useState(false);
  const [recoveryResult, setRecoveryResult] = useState<RecoveryResult | null>(null);
  const [undoHistory, setUndoHistory] = useState<UndoHistory | null>(null);
  const [undoEntry, setUndoEntry] = useState<UndoEntry | null>(null);
  const [undoPreview, setUndoPreview] = useState<UndoPreview | null>(null);
  const [undoResult, setUndoResult] = useState<{result: UndoResult; receivedAt: string} | null>(null);
  const [undoActivity, setUndoActivity] = useState('');
  const [undoRefused, setUndoRefused] = useState(false);
  // AW-12: read from the journal after a refused review or apply, so Recover never depends on the error kind.
  const [undoInterrupted, setUndoInterrupted] = useState(false);
  const undoReviewHeading = useRef<HTMLHeadingElement>(null);
  useEffect(() => { if (undoEntry || undoPreview) undoReviewHeading.current?.focus(); }, [undoEntry, undoPreview]);
  const [elapsed, setElapsed] = useState(0);
  const [inbox, setInbox] = useState<WaypointInbox | null>(null);
  const [inboxError, setInboxError] = useState('');
  const [inboxErrors, setInboxErrors] = useState<{name: string; error: string}[]>([]);
  const [staleDraft, setStaleDraft] = useState<StaleDraft | null>(null);
  const [planReload, setPlanReload] = useState(0);
  // AW-27: remembered row layout, and the row a dialog was opened from (plus the row the detail view shows).
  const [viewStore] = useState(() => safeStore(() => window.localStorage));
  const [libraryView, setLibraryView] = useState<LibraryView>(() => loadView(viewStore));
  const [rowFocus, setRowFocus] = useState<RowFocus | null>(null);
  const dialog = useRef<HTMLDialogElement>(null);
  const lock = useRef(false);
  const jobRef = useRef<Job | null>(null);
  const snapshotRef = useRef<Snapshot | null>(null);
  const operationRevision = useRef(0);
  const previousFocus = useRef<HTMLElement | null>(null);
  // A batch waiting for WoW holds the installation: the engine refuses other changes until it finishes or is cancelled.
  const busy = foreground || starting || isActive(job) || isWaiting(job);
  const guildSharing = useGuildSharing(busy);

  const featureBusy = useCallback((value: boolean) => {
    if (value) {
      if (lock.current || isActive(jobRef.current)) throw new Error('Wait for the current Kitguide action to finish.');
      operationRevision.current++;
    }
    lock.current = value;
    setForeground(value);
  }, []);

  async function refresh() {
    const snapshot = await request<Snapshot>('snapshot');
    const scope = snapshotRef.current;
    const sameInstallation = scope?.game?.path === snapshot.game?.path;
    snapshotRef.current = snapshot;
    setData(snapshot);
    setConnected(true);
    setLastUpdate(snapshot.last_update || null);
    if (!sameInstallation) setSelected(clearSelection());
    else {
      const installed = new Set(isActive(jobRef.current) && snapshot.job?.action === 'update' && !isActive(snapshot.job)
        ? snapshot.job.items?.filter(item => item.state === 'installed').map(item => item.id) : []);
      // A refreshed candidate or eligibility change invalidates that choice (null); nothing is added or substituted.
      setSelected(old => reconcileSelection(old, snapshot.packages, installed));
    }
    return snapshot;
  }
  function observe(value: Job | null) {
    jobRef.current = value;
    setJob(value);
  }
  async function run<T>(operation: () => Promise<T>, done?: (result: T) => void) {
    if (lock.current || isActive(jobRef.current)) return;
    operationRevision.current++;
    lock.current = true; setForeground(true); setError(''); setMessage('');
    try { const result = await operation(); done?.(result); observe((await refresh()).job); }
    catch (reason) { setError(String(reason)); try { observe((await refresh()).job); } catch { /* Keep the original actionable error. */ } }
    finally { lock.current = false; setForeground(false); }
  }
  async function submitJob(operation: () => Promise<Job | null>) {
    if (lock.current || isActive(jobRef.current)) return;
    operationRevision.current++;
    lock.current = true; setStarting(true); setError(''); setMessage('');
    try {
      const value = await operation();
      if (!value) return;
      if (!isActive(value)) await refresh();
      observe(value);
    } catch (reason) {
      setError(String(reason));
      try { observe((await refresh()).job); } catch { /* Keep the original actionable error. */ }
    } finally { lock.current = false; setStarting(false); }
  }
  function startJob(action: 'check' | 'update', payload: object = {}) {
    return submitJob(() => request<Job>('start_job', {action, payload}));
  }
  async function readJobNotes(id: string) {
    try { setJobNotes({id, data: await request<JobNotes>('job_notes', {job_id: id})}); }
    catch (reason) { setError(String(reason)); }
  }
  useEffect(() => watchInbox(window, document, setInbox, setInboxError), []);
  async function reviewInbox(discard?: string) {
    await run(async () => {
      const current = await request<{revision: string}>('feature_snapshot');
      return discard ? discardStaleDraft(current.revision, discard) : request<ReviewResult>('waypoint_inbox_review', {revision: current.revision});
    }, value => {
      if (value.inbox) { setInbox(value.inbox); setInboxError(''); }
      setInboxErrors(value.inbox_errors || []);
      setStaleDraft(value.stale_draft || null);
      setPlanReload(token => token + 1);
      setPage('features');
      if (value.message) setMessage(value.message);
    });
  }
  useEffect(() => {
    let disposed = false;
    const listeners = [onProgress(value => {
      if (value.action !== 'check' && value.action !== 'update' && lock.current) setJob(value);
    }), onCloseDeferred(setError)];
    void (async () => {
      const snapshot = await refresh();
      if (disposed) return;
      observe(snapshot.job);
      const lastAttempt = snapshot.last_attempt_at || snapshot.checked_at;
      const checkIsStale = !lastAttempt || !Number.isFinite(Date.parse(lastAttempt))
        || Date.now() - Date.parse(lastAttempt) > 60 * 60 * 1000;
      const canRefresh = (!snapshot.job || (snapshot.job.action === 'check' && snapshot.job.state === 'complete'))
        && (!snapshot.last_update || snapshot.last_update.state === 'complete');
      if (mayAutoRefresh(snapshot) && canRefresh && checkIsStale) await startJob('check');
    })().catch(reason => { if (disposed) return; const move = stoppedMove(reason); if (move) setHomeStopped(move); else setError(String(reason)); });
    return () => {
      disposed = true;
      for (const listener of listeners) void listener.then(stop => stop()).catch(() => {});
    };
  }, []);
  useEffect(() => {
    setElapsed(job ? Math.max(0, Math.floor((Date.now() - Date.parse(job.started)) / 1000)) : 0);
    if ((!isActive(job) || stoppedJobId === job?.id) && !foreground) return;
    const timer = window.setInterval(() => setElapsed(job ? Math.max(0, Math.floor((Date.now() - Date.parse(job.started)) / 1000)) : 0), 1000);
    return () => window.clearInterval(timer);
  }, [job?.id, job?.state, foreground, stoppedJobId]);
  useEffect(() => {
    let disposed = false;
    let polling = false;
    let lastRefresh = Date.now();
    const timer = window.setInterval(async () => {
      if (lock.current || polling || !snapshotRef.current) return;
      // A waiting batch is polled like an active job, so committing and its result show promptly.
      const active = isActive(jobRef.current) || isWaiting(jobRef.current);
      if (!active && !briefActive(jobRef.current) && (document.hidden || Date.now() - lastRefresh < 15000)) return;
      polling = true;
      const revision = operationRevision.current;
      const observedJob = jobRef.current;
      try {
        await observeJobPoll(request<Job | null>, async value => {
          if (disposed || lock.current || operationRevision.current !== revision) return;
          if (isActive(value) || (isWaiting(value) && isWaiting(jobRef.current))) observe(value);
          else if (active || Date.now() - lastRefresh >= 15000) {
            lock.current = true;
            try {
              observe((await refresh()).job);
              lastRefresh = Date.now();
            } finally { lock.current = false; }
          } else observe(value);
        }, () => {
          if (disposed || !active || !observedJob || lock.current || operationRevision.current !== revision) return;
          window.clearInterval(timer);
          setStoppedJobId(observedJob.id);
        });
      } finally { polling = false; }
    }, 850);
    return () => { disposed = true; window.clearInterval(timer); };
  }, []);
  const packages = data?.packages || [];
  const liveGame = data?.installation_state === 'connected';
  const undoView = undoControls({pending: !!data?.pending || undoInterrupted, busy, preview: undoPreview, refused: undoRefused});
  const updates = packages.filter(updatable);
  const {available: availableCount, lastSeen: lastSeenCount} = updateCounts(updates);
  const attention = packages.filter(needsAttention);
  const hero = heroCopy({installation: data?.installation_state, cache: data?.cache_state, managed: packages.length, available: availableCount, lastSeen: lastSeenCount, attention: attention.length});
  const listPage = page === 'collection' ? 'collection' : 'updates';
  const rows = shownRows(listPage, packages, search);
  // AW-05: counts, review, accessible labels and the Update Selected payload all derive from this one state.
  const selection = selectionState(listPage, packages, rows, selected);
  const { picked: pickedUpdates, selectedRows, stale: staleChoices, selectable: selectableRows } = selection;
  // Updates names hidden selected updates; Collection names every hidden choice Remove selected would submit.
  const hiddenSelected = hiddenChoices(selection, listPage);
  const review = reviewFor(selection, rows);
  const chosenReleaseChanged = releaseChanged(chosenAddon, packages);
  const chosenCurrent = currentRelease(chosenAddon, packages);
  // AW-27: detail Next/Previous and focus return resolve by row id over the rows shown right now; a removed
  // row resolves to its surviving original neighbours (libraryView placeRow), never by a stale index.
  const rowIds = rows.map(row => row.id);
  const rowNames = new Map(rows.map(row => [row.id, row.name]));
  const listFocus = useRowFocus(rowIds);
  const nav = detailNav(rowIds, rowFocus?.current ?? null);
  useEffect(() => setRowFocus(old => trackRows(rowIds, old)), [rowIds.join('\n')]);
  useEffect(() => {
    if (modal) {
      // Only the first dialog in a flow records the invoker; switching dialogs keeps it.
      if (!dialog.current?.open) { previousFocus.current = document.activeElement as HTMLElement; dialog.current?.showModal(); }
      return;
    }
    dialog.current?.close();
    listFocus.restore(previousFocus.current, rowFocus?.origin ?? null);
    previousFocus.current = null;
    setRowFocus(null);
  }, [modal]);
  /** Records the row a dialog flow starts from; a flow that is already open keeps its origin. */
  function fromRow(row: Addon, browse = false) {
    const at = rowCursor(rowIds, row.id);
    setRowFocus(old => modal && old ? { ...old, current: browse ? at : null } : { origin: at, current: browse ? at : null });
  }
  /** Opens a row's details, or steps to another shown row; a pending read stays with the addon it was started for. */
  function showDetail(row: Addon | undefined) {
    if (!row || (modal && foreground)) return;
    fromRow(row, true);
    setChosenAddon(row); setBriefText(''); setBriefSources([]); setLinkedChanges(null); setModal('changes');
  }
  function changeView(next: LibraryView) { setLibraryView(saveView(viewStore, next)); }
  function add(row?: Addon) { if (row) fromRow(row); setError(''); setMessage(''); setUrl(row?.source || ''); setChosenAddon(row || null); setResolved(null); setPlan(null); setBeta(false); setModal('add'); }
  // KG-UX-manual-zip: the direct "Import downloaded ZIP" of an update result or an addon row. The same review-first
  // import as the add dialog's "Already downloaded it? Import ZIP" (api.importZip, no other route), in the add dialog
  // chosen for this addon: nothing installs until the reviewed plan is installed there. `fromList` records the row as
  // the focus origin; from a result card, the card's own button takes focus back when the dialog closes.
  function importDownloaded(row: Addon, source: string, fromList = false) {
    if (fromList) fromRow(row);
    setError(''); setMessage(''); setChosenAddon(row); setUrl(source); setResolved(null); setPlan(null); setBeta(false); setModal('add');
    void run(() => importZip(source, row.id), value => { if (value) setPlan(value); });
  }
  const openSuggestedInstall = useCallback((url: string) => {
    setError(''); setMessage(''); setChosenAddon(null); setResolved(null); setPlan(null); setBeta(false); setUrl(url); setModal('add');
  }, []);
  const publisherChanged = !!chosenAddon && publisherProject(url) !== publisherProject(chosenAddon.source);
  async function savePublisher() {
    if (!chosenAddon) return;
    const saved = await request<{source:string; message:string}>('switch_source', {key:chosenAddon.id, source:url});
    setChosenAddon({...chosenAddon, source:saved.source});
    setResolved(null); setPlan(null); setError('');
    setMessage('Publisher saved. Future updates use this source. Your installed files are unchanged.');
  }
  async function findReleases() {
    setPlan(null); setResolved(null);
    await run(async () => {
      if (publisherChanged) await savePublisher();
      return request<Resolved>('resolve', {url, beta});
    }, setResolved);
  }
  const noteRelease = chosenAddon?.candidate || chosenAddon;
  const displayedNote = linkedChanges ?? (noteRelease && {notes: noteRelease.notes,
    url: noteRelease.notes_url ?? noteRelease.changelog_url, coverage: noteRelease.note_coverage,
    truncated: noteRelease.note_excerpt});
  function close() { if (!foreground || modal === 'changes' || modal === 'history') setModal(null); }

  function checkRecovery() {
    setRecovery(null);
    setRecoveryConfirmed(false);
    void run(() => request<RecoveryStatus>('recovery_status'), setRecovery);
  }

  function openRecovery() {
    setRecoveryResult(null);
    setModal('recovery');
    checkRecovery();
  }

  function recover() {
    const pending = recovery?.pending;
    if (busy || !pending?.can_recover || !recoveryConfirmed) return;
    setRecovery(null);
    setRecoveryResult(null);
    void run(async () => {
      try {
        setRecoveryResult(await request<RecoveryResult>('recover', { expected: pending.id }));
      } finally {
        setRecoveryConfirmed(false);
      }
      return request<RecoveryStatus>('recovery_status');
    }, setRecovery);
  }

  function readUndoHistory() {
    setUndoHistory(null);
    setUndoEntry(null);
    setUndoPreview(null);
    setUndoResult(null);
    setUndoRefused(false);
    setUndoInterrupted(false);
    setUndoActivity('Loading completed changes…');
    void run(() => request<UndoHistory>('undo_history'), setUndoHistory);
  }

  function openUndo() {
    setModal('undo');
    readUndoHistory();
  }

  function reviewUndo(entry: UndoEntry) {
    setUndoEntry(entry);
    setUndoPreview(null);
    setUndoRefused(false);
    setUndoInterrupted(false);
    setUndoActivity('Checking the files and ownership records needed for undo…');
    void run(async () => {
      try { return await request<UndoPreview>('undo_preview', {receipt: entry.receipt}); }
      catch (reason) { await undoRefusal(); throw reason; }
    }, setUndoPreview);
  }

  async function undoRefusal() {
    setUndoInterrupted(await undoNeedsRecovery(() => request<RecoveryStatus>('recovery_status')));
  }

  function applyUndo() {
    if (busy || data?.pending || !undoPreview) return;
    const {receipt, id} = undoPreview;
    setUndoPreview(null);
    setUndoActivity('Undoing the completed change…');
    void run(async () => {
      try { return await request<UndoResult>('undo_apply', {receipt, expected: id}); }
      catch (reason) { setUndoRefused(true); await undoRefusal(); throw reason; }
    }, result => {
      setUndoResult({result, receivedAt: new Date().toISOString()});
    });
  }
  const openLink = (value: string) => void openPublisher(value).catch(reason => setError(String(reason)));
  async function readHistory() {
    setHistory(null);
    setHistoryError('');
    setModal('history');
    try { setHistory(await request<ChangeHistory>('change_history')); }
    catch (reason) { setHistoryError(String(reason)); }
  }
  function issueAction(issue: UpdateIssue, releaseUrl?: string) {
    if (issue.action === 'open_publisher' && releaseUrl) return <button onClick={() => openLink(releaseUrl)}>Open publisher ↗</button>;
    if (issue.action === 'refresh_updates' || issue.action === 'find_compatible_release') return <button disabled={busy || !liveGame} onClick={() => void startJob('check')}>Check updates again</button>;
    if (issue.action === 'recover') return <button disabled={busy || !liveGame} onClick={openRecovery}>Review recovery</button>;
    return null;
  }
  function cancelPrepared(jobId: string) {
    void run(() => request<Job>('cancel_update', {job_id: jobId}), value => setMessage(value.result?.message || 'Cancelled the prepared updates.'));
  }
  async function update(choices: Addon[], play = false) {
    if (!data || !liveGame || data.pending || (!choices.length && !play)) return;
    await startJob('update', updatePayload(choices, data.fingerprint, play, brief));
  }
  function importCollection() { setSharedVersions(false); setRecipe(''); setImportPreview(null); setPrepared(null); setImportSelection(new Set()); setModal('import'); }

  // The update result the cards show: the current job when it is an update, else the last one (manualDownloadOnly).
  const latestUpdate = job?.action === 'update' ? job : lastUpdate;
  const visibleJobs = [job, lastUpdate?.id !== job?.id && job?.action !== 'update' ? lastUpdate : null]
    .filter((value): value is Job => !!value && (isActive(value) || value.action === 'update'
      || ['failed', 'interrupted', 'attention'].includes(value.state)));

  return <div className="app">
    <aside className="sidebar">
      <a href="#" className="brand" onClick={e => { e.preventDefault(); setPage('updates'); }} aria-label="Kitguide home"><span className="brand-mark">K</span><span>Kitguide</span></a>
      <div className="game-label"><span className="status-dot" />WoW Forever<small>{data?.installation_state === 'unavailable' ? 'Installation unavailable' : data?.game ? `Build ${data.game.build}` : 'Choose your installation'}</small></div>
      <nav aria-label="Main navigation">
        <button className={page === 'updates' ? 'active' : ''} onClick={() => setPage('updates')}><span>↻</span> Updates <b>{updates.length || ''}</b></button>
        <button className={page === 'collection' ? 'active' : ''} onClick={() => setPage('collection')}><span>▦</span> Collection <b>{packages.length || ''}</b></button>
        <button className={page === 'professions' ? 'active' : ''} onClick={() => setPage('professions')}><span>⚒</span> Professions <ReadyBadge /></button>
        <button className={page === 'raid' ? 'active' : ''} onClick={() => setPage('raid')}><span>⚔</span> Raid readiness</button>
        <button className={page === 'guild' ? 'active' : ''} onClick={() => setPage('guild')}><span>◈</span> Guild</button>
        <button className={page === 'today' ? 'active' : ''} onClick={() => setPage('today')}><span>◷</span> Today</button>
        <button className={page === 'roster' ? 'active' : ''} onClick={() => setPage('roster')}><span>☰</span> Alt roster</button>
        <button className={page === 'settings' || page === 'features' ? 'active' : ''} onClick={() => setPage('settings')}><span>⚙</span> Tools & settings</button>
      </nav>
      <footer><small>Kitguide{data?.version ? ` ${data.version}` : ''} · Windows preview</small></footer>
    </aside>
    <main>
      <header className="topbar"><span /><div className="actions"><button disabled={busy || !liveGame} onClick={() => add()}>＋ Add addon</button><button disabled={busy || !liveGame} onClick={() => void startJob('check')}>↻ Check for updates</button></div></header>
      <HomeMigrationBanner migration={homeStopped} onRetry={() => void retryHomeMove().then(() => window.location.reload(), reason => setError(String(reason)))} />
      <HomeMigrationNotice migration={data?.migration} />
      <ErrorNotice error={error} onDismiss={() => setError('')}/>
      <UpdateNotice suppressed={updateCheckSuppressed(connected, homeStopped)} />
      {message && <div className="notice success" role="status">{message}</div>}
      <InboxBanner inbox={inbox} error={homeStopped ? '' : inboxError} busy={busy} notes={inboxErrors} onClearNotes={() => setInboxErrors([])} staleDraft={staleDraft} onDiscard={() => staleDraft && void reviewInbox(staleDraft.id)} onReview={() => void reviewInbox()} onDismiss={() => void run(() => dismissInbox(inbox), value => { setInbox(value); setInboxError(''); setInboxErrors([]); setStaleDraft(null); })} />
      {data?.installation_state === 'unavailable' && <div className="notice error" role="alert"><strong>WoW installation unavailable.</strong> Showing saved collection and publisher results only. No game folders were checked. {data.startup_error} <button onClick={() => void run(chooseGame)}>Choose installation</button></div>}
      {data?.startup_error && data.installation_state !== 'unavailable' && <div className="notice error">{data.startup_error} <button onClick={() => void run(chooseGame)}>Choose installation</button></div>}
      {data?.game && data.cache_state === 'missing' && <div className="notice" role="status">No publisher results are cached yet. Saved installed records are shown; check for updates when the installation is connected.</div>}
      {data?.presence_mismatch_count != null && data.presence_mismatch_count > 0 && <div className="notice error" role="alert">{data.presence_mismatch_count} owned addon {data.presence_mismatch_count === 1 ? 'folder has' : 'folders have'} a presence mismatch. Review the affected rows before changing addons. Folder presence does not verify file contents.</div>}
      {data?.pending && <div className="notice error"><strong>An interrupted change needs recovery.</strong> <button disabled={busy || !liveGame} onClick={openRecovery}>Review recovery</button></div>}

      {starting && !isActive(job) && <p role="status" className="notice">Starting the requested action…</p>}
      {visibleJobs.map(value => {
        const stopped = value.id === stoppedJobId;
        const active = isActive(value) && !stopped;
        const lines = continuationLines(value, active);
        const summary = active ? undefined : outcomeSummary(value);
        const manual = active ? [] : manualSteps(value);
        const committed = completedIds(value);
        const retry = active ? null : retryButton(value, {liveGame, pending: !!data?.pending, busy});
        const defer = active ? null : deferButton(value, {liveGame, pending: !!data?.pending, busy});
        const cancel = stopped ? null : cancelButton(value, {busy: foreground || starting});
        const note = stopped ? null : waitingNote(value);
        const prerequisites = active ? [] : prerequisiteLines(value);
        const actionLabel = active ? 'Action progress' : value.action === 'update' ? 'Last update result' : 'Last action result';
        return <section className="progress-card" key={value.id} aria-label={actionLabel}>
          <div><strong role={stopped ? 'alert' : 'status'}>{stopped ? 'The engine stopped. Reopen Kitguide to review the job and check whether recovery is needed.' : jobHeadline(value, active)}</strong>
            <span>{active ? `${elapsed}s elapsed` : statusChip(value)}</span></div>
          {active && <progress {...progressBarProps(value)} aria-label={value.phase === 'downloading' ? 'Current download' : 'Overall progress'} />}
          <small>{value.total > 0 ? `${value.completed} of ${value.total} addons` : active ? 'Waiting for measured progress' : ''}</small>
          {active && value.phase === 'downloading' && value.bytes_done != null && <small className="download-progress">{bytes(value.bytes_done)}{value.bytes_total ? ` of ${bytes(value.bytes_total)}` : ' downloaded'}</small>}
          {summary && <div className="job-summary" role="group" aria-label="Per-addon update results">
            <p className="job-outcome"><strong>{summary.headline}</strong></p>
            {summary.completed.length > 0 && <><h3>Installed</h3><ul>{summary.completed.map(row => <li key={row.id}>
              <span>{row.label}</span>
              {row.verifiedAfterInterruption && <small> · Verified after the interruption</small>}
              {row.receipt && <small> · Receipt {row.receipt}</small>}
            </li>)}</ul></>}
            {summary.unfinished.length > 0 && <><h3>Not finished</h3><ul>{summary.unfinished.map(row => <li key={row.id}>
              <span>{row.label}</span><small> · {row.state}</small>
            </li>)}</ul></>}
          </div>}
          {manual.length > 0 && <div className="manual-steps" role="group" aria-label="Publisher downloads this update is waiting for">{manual.map(step =>
            <div className="manual-step" key={step.id} data-resume={step.resume}>
              <p className="job-outcome"><strong>{step.name}{step.version && ` ${step.version}`}</strong> · {step.resume === 'needs_review' ? 'Chosen release changed' : 'Waiting for your download'}</p>
              <dl className="manual-identity">
                <dt>Release page</dt><dd>{step.page || 'Not recorded'}</dd>
                <dt>Expected file</dt><dd>{step.file || 'Not named by the publisher'}{step.size != null && ` · ${bytes(step.size)}`}</dd>
                <dt>Publisher SHA-256</dt><dd>{step.sha256 ? <code>{step.sha256}</code> : 'Not published'}</dd>
                {verificationLabel(step.verification) && <><dt>Import check</dt><dd>{verificationLabel(step.verification)}</dd></>}
              </dl>
              <p className="job-outcome">{step.note}</p>
              {step.lastAttempt && <p className="job-outcome" role="status">Last import: {step.lastAttempt}</p>}
              <div className="actions">
                {step.page && <button onClick={() => openLink(step.page!)}>Open release page ↗</button>}
                {step.resume === 'ready' && <button className="primary" disabled={busy || !liveGame || data?.pending} onClick={() => void submitJob(() => resumeUpdate(value.id, step.id))}>Import downloaded ZIP & resume</button>}
                {manualImport(step, value) === 'review' && (() => {
                  const target = packages.find(candidate => candidate.id === step.id);
                  const source = value.items?.find(item => item.id === step.id)?.source;
                  return <button disabled={busy || !liveGame || data?.pending || !target || !source} title={target && source ? undefined : 'Kitguide cannot match this result to an addon in your collection, so its ZIP cannot be imported from here.'} aria-label={importRowLabel(step.name)} onClick={() => { if (target && source) importDownloaded(target, source); }}>Import downloaded ZIP</button>;
                })()}
                {step.resume === 'needs_review' && <button disabled={busy || !liveGame} onClick={() => void startJob('check')}>Check updates again</button>}
              </div>
            </div>)}</div>}
          {note && <p className="job-outcome" role="status">{note}</p>}
          {cancel && <div className="retry-row">
            <button disabled={cancel.disabled} aria-describedby={`cancel-${value.id}`} onClick={() => cancelPrepared(cancel.payload.job_id)}>{cancel.label}</button>
            <small id={`cancel-${value.id}`}>Nothing has been written to your AddOns folder. Cancelling keeps it that way, and you can update again later.</small>
          </div>}
          {prerequisites.length > 0 && <div className="job-prerequisites" role="group" aria-label="What to resolve, in order">
            <h3>What to resolve first</h3>
            <ol>{prerequisites.map(row => <li key={row.id} data-first={row.first || undefined} data-kind={row.kind}>
              <p className="job-outcome"><strong>{row.release}</strong> · {row.label}{row.first && ' · Resolve this first'}</p>
              {row.evidence && <p className="job-outcome">{row.evidence}</p>}
              {row.guidance && <p className="job-outcome">{row.guidance}</p>}
              {row.after.length > 0 && <small>Resolve {row.after.join(', ')} before this release.</small>}
              {row.also.length > 0 && <small>Also recorded: {row.also.join(', ')}.</small>}
              <div className="actions">{issueAction(row, value.items?.find(item => item.id === row.id)?.release_url)}</div>
            </li>)}</ol>
          </div>}
          {value.issue && !prerequisites.length && <p className="job-outcome">{issueName(value.issue)}. {issueText[value.issue.action]}{value.issue.message && value.issue.message !== jobHeadline(value, active) && ` ${value.issue.message}`} {issueAction(value.issue)}</p>}
          {defer && <div className="retry-row">
            <button className="retry-button" disabled={defer.disabled} aria-describedby={`defer-${value.id}`}
              onClick={() => void startJob('update', defer.payload)}>{defer.label}</button>
            <small id={`defer-${value.id}`}>Downloads and checks the selected updates now in Kitguide’s private storage, without touching your AddOns folder. They install after WoW and other addon managers close. Play does not start automatically.</small>
          </div>}
          {lines.length > 0 && <div className="job-continuation" role="group" aria-label="Install, Play and AI brief results">{lines.map(line =>
            <p className="job-outcome" key={line.key} data-continuation={line.key} data-attention={line.attention || undefined}><strong>{line.label}</strong> · {line.text}</p>)}</div>}
          {value.brief?.text && <button className="text-button" onClick={() => { setBriefText(value.brief!.text!); setBriefSources(value.brief!.sources ?? []); setChosenAddon(null); setModal('changes'); }}>Read AI brief</button>}
          {!!value.items?.length && <details className="job-items">
          <summary>Addon progress and results ({value.items.length})</summary>
          {value.action === 'update' && jobNotes?.id !== value.id && <button className="text-button" onClick={() => void readJobNotes(value.id)}>Read saved release notes</button>}
          <ul>{value.items.map(item => {
            const notes = jobNotes?.id === value.id && jobNotes.data.entries.find(entry => entry.id
              ? entry.id === item.id
              : entry.name === item.name && entry.to_version === item.to_version && entry.url === item.release_url);
            return <li key={item.id}>
              <strong>{item.name}</strong><span>{item.from_version}{item.to_version && ` → ${item.to_version}`}</span>
              <span>{committed.has(item.id) && item.state !== 'installed' ? 'installed (verified after the interruption)' : (itemCauses(item)[0] && issueName(itemCauses(item)[0])) || item.state.replaceAll('_', ' ')}{item.message && ` · ${item.message}`}</span>
              {(item.bytes_done != null || item.elapsed_seconds != null) && <small>
                {item.bytes_done != null && `${bytes(item.bytes_done)}${item.bytes_total ? ` of ${bytes(item.bytes_total)}` : ' downloaded'}`}
                {item.bytes_done != null && item.elapsed_seconds != null && ' · '}
                {item.elapsed_seconds != null && `${item.elapsed_seconds}s elapsed`}
              </small>}
              {!committed.has(item.id) && itemCauses(item).map((cause, index) => (index > 0 || (cause.message && cause.message !== item.message))
                && <small key={cause.kind}>{issueName(cause)}{cause.message && ` · ${cause.message}`}</small>)}
              {!committed.has(item.id) && itemCauses(item)[0] && issueText[itemCauses(item)[0].action] && <p>{issueText[itemCauses(item)[0].action]}</p>}
              <div className="actions">
                {!committed.has(item.id) && itemCauses(item)[0] && issueAction(itemCauses(item)[0], item.release_url)}
                {item.release_url && itemCauses(item)[0]?.action !== 'open_publisher' && <button className="text-button" onClick={() => openLink(item.release_url!)}>Publisher release ↗</button>}
              </div>
              {(notes || item.receipt) && <details><summary>Release notes and receipt</summary>
                {notes && <><NoteCoverage note={notes}/>{notes.notes && <p className="release-notes">{notes.notes}</p>}
                  {notes.url && notes.url !== item.release_url && <button className="text-button" onClick={() => openLink(notes.url)}>Open publisher notes ↗</button>}</>}
                {item.receipt && <small>Installation receipt {item.receipt}</small>}
              </details>}
            </li>;
          })}</ul></details>}
          {retry && <div className="retry-row">
            <button className="retry-button" disabled={retry.disabled} aria-describedby={`retry-${value.id}`}
              onClick={() => void submitJob(() => request<Job>('retry_update', retry.payload))}>{retry.label}</button>
            <small id={`retry-${value.id}`}>Retries only {retry.names.join(', ')}.{committed.size > 0 && ' Installed addons keep their receipts.'}{retry.needsReview > 0 && ` ${retry.needsReview} changed ${retry.needsReview === 1 ? 'release needs' : 'releases need'} a fresh check before updating.`}{retry.resolveFirst.length > 0 && ` Not retried until their own cause is resolved: ${retry.resolveFirst.join(', ')}.`}</small>
          </div>}
        </section>;
      })}

      {homeStopped ? null : !connected && !error ? <p role="status">Opening the saved collection…</p>
      : page === 'professions' ? <ProfessionsPanel /> // Reads only the Waypoint inbox folder, so it needs no game installation.
      : page === 'raid' ? <RaidReadinessPage /> // Read-only like Professions; it needs no game installation either.
      : page === 'guild' ? <GuildPage packages={data?.packages ?? null} /> // Reads only the saved sharing status and shows your loaded collection, so it needs no game installation.
      : page === 'roster' ? <RosterPage /> // Reads only the skills file, so it needs no game installation.
      : page === 'today' ? <TodayPage packages={data?.game ? data.packages : null} /> // Reads only its inbox files and the saved sharing status, so Today opens with no game selected; no installation chosen is Unknown, not an empty collection.
      : !data?.game ? <section className="welcome"><div className="eyebrow">WELCOME TO KITGUIDE</div><h1>Your adventures.<br />Your addons.</h1><p>Bring your own collection. We’ll keep the changes clear and the updates simple.</p><button className="primary large" disabled={busy} onClick={() => void run(chooseGame)}>Choose WoW installation <span>→</span></button><div className="welcome-details"><div><b>1</b><strong>Choose your game</strong><span>Your WoW Forever folder.</span></div><div><b>2</b><strong>Add what you love</strong><span>Paste a GitHub or CurseForge link.</span></div><div><b>3</b><strong>Update & play</strong><span>Clear changes, settings kept.</span></div></div><small>No bundled addons. No account required. AI is optional.</small></section>
      : page === 'features' ? <section><button className="text-button" onClick={() => setPage('settings')}>Back to Tools & settings</button><h1>Feature owners</h1><p className="subtitle">One job, a clear owner. Pair addons when they have different roles. Export the plan, or import a Waypoint file you moved yourself.</p><FeatureEditor onBusy={featureBusy} onInstall={openSuggestedInstall} reloadToken={planReload} /></section>
      : page === 'settings' ? <section><div className="eyebrow">MAKE IT YOURS</div><h1>Tools & settings</h1><p className="subtitle">The details are here when you need them.</p><div className="settings-grid">
        <article className="panel"><h2>Game installation</h2><p className="path">{data.game.path}</p><p>WoW Forever · {liveGame ? data.game.build : 'Installation unavailable'}</p><button disabled={busy} onClick={() => void run(chooseGame)}>Change installation</button><small>Other collections and saved settings remain separate.</small></article>
        <article className="panel"><h2>Publisher downloads</h2><label>Background browser<select aria-label="Background browser" disabled={busy} value={data.browser_preference || ''} onChange={event => void run(() => request('browser_preference', {browser:event.target.value}))}><option value="">Automatic</option>{data.browsers.map(name => <option key={name}>{name}</option>)}</select></label><p>Chrome, Edge and Firefox are detected automatically. Publisher checks and downloads use a separate background session.</p><small>If a publisher needs interaction, open its exact release page and import the ZIP. Your personal browser profile stays unchanged.</small></article>
        <article className="panel"><h2>Collection sharing</h2><p>Share addon links and version preferences. Character settings and addon files stay private.</p><div className="actions"><button disabled={busy || !liveGame} onClick={() => void run(saveCollection, () => setMessage('Collection export finished.'))}>Export collection</button><button disabled={busy || !liveGame} onClick={importCollection}>Import collection</button></div></article>
        <article className="panel"><h2>Feature owners</h2><p>Choose who handles each job, pair complementary addons, or start with an optional Codex draft. You can also export the plan and import a Waypoint file.</p><button disabled={busy || !liveGame} onClick={() => setPage('features')}>Edit feature plan</button></article>
        <article className="panel"><h2>Waypoint inbox</h2><p className="path">{inbox?.path || 'Downloads\\Waypoint'}</p><p>New proposal files dropped in this folder show a banner. Kitguide only reads them. Create the folder here when you want it.</p><button disabled={busy} onClick={() => void run(() => request<WaypointInbox & {created?: boolean}>('waypoint_inbox_create'), value => { setInbox(value); setMessage(value.created ? 'Waypoint inbox folder created.' : 'Waypoint inbox folder is ready.'); })}>Create inbox folder</button></article>
        <article className="panel"><h2>Optional AI brief</h2><p>{data.codex_available ? 'Codex CLI is available. Your own ChatGPT sign-in is used.' : 'Addons work without Codex. Connect your own Codex CLI to enable update summaries.'}</p><p>Only public publisher notes are included. Your addon settings and personal logs stay here.</p><button onClick={() => openLink('https://developers.openai.com/codex/cli/')}>Codex setup ↗</button></article>
        <article className="panel"><h2>Recovery</h2><p>{data.pending ? 'An interrupted addon change needs review.' : 'No interrupted addon changes are recorded.'}</p><button disabled={busy || !liveGame} onClick={openRecovery}>Review recovery</button></article>
        <article className="panel"><h2>Completed changes</h2><p>Review a recent addon update or removal and restore the previous version.</p><button disabled={busy || !liveGame} onClick={openUndo}>Undo a completed change</button><small>{undoSettingsNote}</small></article>
        <GuildSharingStatus {...guildSharing} />
        <StoragePanel key={data.game.path} disabled={busy} />
      </div></section>
      : <>
        <div className="title-row"><div><h1 ref={listFocus.heading} tabIndex={-1}>{page === 'updates' ? 'Ready for your next adventure.' : 'Your collection'}</h1><p className="subtitle">{page === 'updates' ? 'See what’s changing. Update together. Get back to playing.' : 'All your addons, with a clear view of where updates come from.'}</p></div><button onClick={() => void readHistory()}>Installed change history</button></div>
        <section className="update-hero">
          <div><span className="eyebrow">{hero.eyebrow}</span><h2>{hero.heading}</h2><p>{packages.length ? `${countsText(data.counts, packages.length)}${lastSeenCount ? ` · ${lastSeenCount} last seen` : ''}${attention.length ? ` · ${attention.length} need a publisher check` : ''}` : 'Add an addon by link, or import a friend’s collection.'}</p><small>{data.checked_at ? `${data.checked_at_confirmed ? 'Last complete publisher check' : 'Last recorded publisher check'} ${time(data.checked_at)}` : 'No complete publisher check yet'}{data.last_attempt_at && data.last_attempt_at !== data.checked_at ? ` · Last attempt ${time(data.last_attempt_at)}` : ''}</small></div>
          <div className="hero-actions"><button className="primary large" disabled={busy || !liveGame || data.pending} onClick={() => void update(updates, true)}>{updates.length ? 'Update All & Play' : 'Play WoW Forever'} <span>▶</span></button>
          {attention.length > 0 && <small>Updates the checked releases. Other publishers still need a manual check.</small>}
          <label className="checkbox"><input type="checkbox" checked={brief} disabled={!data.codex_available || busy} onChange={e => setBrief(e.target.checked)} /> Include AI change brief <span title="Optional. Requires your own Codex CLI sign-in.">ⓘ</span></label></div>
        </section>
        {packages.length === 0 ? <section className="empty"><div className="empty-symbol">＋</div><h2>Your collection starts here</h2><p>Choose your addons. Kitguide doesn’t preselect any for you.</p>{data.external.length > 0 && <p><button disabled={busy || !liveGame} onClick={() => { setDiscovery(null); setModal('discovery'); void run(() => request<SourceDiscovery>('discover_existing'), setDiscovery); }}>Match {data.external.length} existing addon folders</button></p>}<div className="actions"><button className="primary" disabled={busy || !liveGame} onClick={() => add()}>Add by publisher link</button><button disabled={busy || !liveGame} onClick={importCollection}>Import collection</button></div></section>
        : <><div className="collection-toolbar"><label className="search"><span>⌕</span><input placeholder="Find an addon or publisher…" aria-label="Search addons" value={search} onChange={e => setSearch(e.target.value)} /></label><LibraryViewOptions view={libraryView} onChange={changeView} /><div className="actions">
          <button disabled={!updates.length} onClick={() => setSelected(old => selectAllAvailable(old, packages))}>Select all available</button>
          <button disabled={!selectableRows.length} onClick={() => setSelected(old => selectShown(old, listPage, rows))}>Select shown</button>
          <button disabled={!selected.size} onClick={() => setSelected(clearSelection())}>Clear</button>
          <button disabled={busy || !liveGame || !updates.length || data.pending} aria-label={batchLabel('Update All', review.all)} onClick={() => void update(updates)}>Update All ({updates.length})</button>
          <button disabled={busy || !liveGame || !selection.canUpdateSelected || data.pending} aria-label={batchLabel('Update Selected', review.selected)} onClick={() => void update(pickedUpdates)}>{updateSelectedText(selection)}</button>
          {page === 'collection' && <button disabled={busy || !liveGame || !selectedRows.length || data.pending || staleChoices.length > 0} aria-label={removeLabel(review.remove)} onClick={() => { setPlan(null); setRemoving(review.remove); setModal('remove'); void run(() => request<Plan>('remove_plan', removePayload(selection)), setPlan); }}>{removeSelectedText(selection)}</button>}
        </div><small className="selection-count" role="status" aria-live="polite" aria-atomic="true">{selectionCounts(selection, listPage)}{hiddenSelected.length > 0 && <> · Outside the filter: {hiddenNames(selection, listPage)}</>}</small>
        {staleChoices.length > 0 && <div className="notice selection-count stale-notice" role="alert"><p><strong>{staleChoices.length} selected {staleChoices.length === 1 ? 'release changed' : 'releases changed'}:</strong> {staleChoices.map(choice => choice.missing ? `${choice.name} (no longer in this collection)` : choice.name).join(', ')}. Update Selected stays off until you review each current release and select it again from its row, or drop the changed choices.</p>
          <button onClick={() => setSelected(old => dropStale(old, packages))}>Drop changed choices</button></div>}
        {(review.selected.length > 0 || review.all.length > 0 || (listPage === 'collection' && review.remove.length > 0)) && <details className="selection-review">
          <summary>Review exact updates · {review.selected.length} selected · {review.all.length} available{listPage === 'collection' && ` · ${review.remove.length} chosen for removal`}</summary>
          <p>Each button installs exactly the releases listed for it. There is no further confirmation step.</p>
          <h3>Update Selected ({review.selected.length})</h3>
          {review.selected.length ? <ul aria-label="Releases Update Selected installs">{review.selected.map(entry => <li key={entry.id} data-update-key={entry.id}>
            <strong>{entry.name}</strong> <span>{entry.release}</span> <small>{entry.source}{entry.file && ` · ${entry.file}`}{entry.hidden && ' · Hidden by the current filter'}</small>
          </li>)}</ul> : <p>{staleChoices.length ? 'Changed choices are not included. Review them first.' : 'Nothing selected.'}</p>}
          <h3>Update All ({review.all.length})</h3>
          <ul aria-label="Releases Update All installs">{review.all.map(entry => <li key={entry.id} data-update-key={entry.id}>
            <strong>{entry.name}</strong> <span>{entry.release}</span> <small>{entry.source}{entry.file && ` · ${entry.file}`}</small>
          </li>)}</ul>
          {listPage === 'collection' && <><h3>Remove selected ({review.remove.length})</h3>
          <p>Remove selected submits exactly these addons, including ones with no update, and asks you to confirm them first.</p>
          {review.remove.length ? <ul aria-label="Addons Remove selected removes">{review.remove.map(entry => <li key={entry.id} data-remove-key={entry.id}>
            <strong>{entry.name}</strong> <span>{entry.release}</span> <small>{entry.source}{entry.hidden && ' · Hidden by the current filter'}</small>
          </li>)}</ul> : <p>Nothing selected.</p>}</>}
        </details>}
        </div>
        {rows.length ? <div className={tableClass(libraryView)} {...listFocus.listProps}><div className="table-head"><span>ADDON</span><span>VERSION</span>{shows(libraryView, 'notes') && <span>CHANGES</span>}<span>ACTION</span></div>{rows.map(row => <article className={isStale(selected, row) ? 'addon-row stale-choice' : 'addon-row'} key={row.id} data-row-id={row.id}>
          <div className="addon-name"><input type="checkbox" aria-label={checkboxLabel(row, selected)} disabled={page === 'updates' && !updatable(row)} checked={isSelected(selected, row)} onChange={() => setSelected(old => toggleRow(old, row))} /><span className="addon-icon" aria-hidden="true">{row.name.charAt(0)}</span><div><strong>{row.name}</strong>{shows(libraryView, 'source') && <small title={row.source}>{sourceLabel(row.source)}</small>}{shows(libraryView, 'packages') && <AddonModules modules={row.modules || []} family={row.family} folders={row.folders}/>}</div></div>
          <div className="version" title={releaseText(row)}>{isStale(selected, row) && <small className="stale-note">Chosen release changed · not selected</small>}{row.candidate ? <><span><VersionText version={row.version} density={libraryView.density} /></span><b>→ <VersionText version={row.candidate.version} density={libraryView.density} /></b></> : <b><VersionText version={row.version || 'Installed'} density={libraryView.density} /></b>}<StatusText status={rowStatus(row, data.checked_at)} /></div>
          {shows(libraryView, 'notes') && <div className="changes"><p>{(row.candidate ? row.candidate.notes : row.notes).slice(0, 170) || 'No readable publisher changelog has been captured.'}</p></div>}
          <div className="row-action">{row.presence_mismatches?.map(item => <small key={item.folder} className="notice">Owned folder {item.folder}: {item.state === 'missing' ? 'missing' : item.state === 'linked' ? 'now a link' : 'not a directory'}. This is a folder presence observation, not a file-integrity check.</small>)}{updatable(row) ? <button disabled={busy || !liveGame || data.pending} aria-label={updateRowLabel(row)} onClick={() => void update([row])}>Update</button> : <button disabled={busy || !liveGame} onClick={() => add(row)}>{row.status === 'Current' ? 'Choose release' : 'Choose release / ZIP'}</button>}{manualDownloadOnly(row, latestUpdate) && <button disabled={busy || !liveGame || data.pending} aria-label={importRowLabel(row.name)} onClick={() => importDownloaded(row, row.source, true)}>Import downloaded ZIP</button>}<button className="text-button" ref={listFocus.register(row.id)} aria-label={detailLabel(row)} onClick={() => showDetail(row)}>Details & changes</button><button className="text-button" disabled={busy || !liveGame} onClick={() => {fromRow(row);setChosenAddon(row);setUrl(row.source);setBeta(false);setResolved(null);setPlan(null);setError('');setMessage('');setModal('source');}}>Edit publisher URL</button>{row.issue ? <><small>{issueName(row.issue)}. {row.issue.message || row.reason}</small>
            {issueAction(row.issue, row.candidate?.changelog_url || row.source)}</> : row.reason && <small>{row.reason}</small>}</div>
        </article>)}</div> : <section className="empty compact"><h2>{search ? 'No matching addons' : 'Nothing waiting to update'}</h2><p>{search ? 'Try another name or clear your search.' : 'Your managed collection is ready for another adventure.'}</p>{hiddenSelected.length > 0 && <p>{hiddenSearchText(selection, listPage)}</p>}</section>}</>}
        {page === 'collection' && data.external.length > 0 && <details className="panel external"><summary>{data.external.length} existing addon folders found outside this collection</summary><p>These are left intact. Adopt selected addons without reinstalling their files or changing saved settings.</p><button disabled={busy} onClick={() => { setDiscovery(null); setModal('discovery'); void run(() => request<SourceDiscovery>('discover_existing'), setDiscovery); }}>Match existing addons to publishers</button></details>}
      </>}
    </main>

    <dialog ref={dialog} onCancel={e => { e.preventDefault(); close(); }} aria-labelledby="dialog-title">
      <div className="dialog-head"><div><span className="eyebrow">YOUR CHOICES, CLEARLY</span><h2 id="dialog-title">{modal === 'add' ? chosenAddon ? `Choose a release for ${chosenAddon.name}` : 'Add an addon' : modal === 'remove' ? 'Remove selected addons' : modal === 'import' ? 'Import a collection' : modal === 'source' ? 'Change update publisher' : modal === 'discovery' ? 'Bring your existing addons' : modal === 'history' ? 'Installed change history' : modal === 'recovery' ? 'Review recovery' : modal === 'undo' ? 'Undo a completed change' : 'What’s changing'}</h2></div><button aria-label="Close dialog" disabled={foreground && modal !== 'changes' && modal !== 'history'} onClick={close}>×</button></div>
      {error && <div role="alert" className="notice error">{error}</div>}
      {message && <p role="status" className="notice">{message}</p>}
      {foreground && job && <div className="dialog-progress" role="status"><strong>{job.message}</strong><progress {...progressBarProps(job)} aria-label="Action progress" /></div>}
      {modal === 'discovery' && <AdoptionEditor onAdopted={()=>void startJob('check')}/>}
      {modal === 'source' && chosenAddon && <><p>Choose GitHub or CurseForge for {chosenAddon.name}. The next update uses this source; your current files stay in place.</p><label className="field">Publisher URL<input autoFocus disabled={busy} value={url} onChange={e=>{setUrl(e.target.value);setMessage('');setError('');}}/></label><button className="primary" disabled={busy || !url.trim()} onClick={()=>void run(async()=>{await savePublisher();setModal('add');return request<Resolved>('resolve',{url,beta});},setResolved)}>Save & retry</button></>}
      {modal === 'add' && <><p>Paste a GitHub or CurseForge link. Publisher pages open in your usual browser when needed.</p><form onSubmit={e => { e.preventDefault(); void findReleases(); }}><label className="field">Publisher URL<input autoFocus disabled={busy} value={url} onChange={e => { setUrl(e.target.value); setResolved(null); setPlan(null); setMessage(''); setError(''); }} placeholder="https://github.com/author/addon" required /></label><div className="actions"><label className="checkbox"><input type="checkbox" disabled={busy} checked={beta} onChange={e => { setBeta(e.target.checked); setResolved(null); }} /> Show beta releases</label><button type="submit" className="primary" disabled={busy || !url.trim()}>{publisherChanged ? 'Save & retry' : 'Find releases'}</button>{chosenAddon && <button type="button" disabled={busy || !url.trim() || !publisherChanged} onClick={() => void run(savePublisher)}>Save publisher</button>}</div>{publisherChanged && <p className="notice">This link changes the update publisher for {chosenAddon?.name}. Save it here to use it for future updates; installed files stay in place.</p>}</form>
        {resolved?.manual && <div className="panel"><h3>Download from the publisher</h3><p>{resolved.message}</p><ol><li>Open the release page and choose the Forever ZIP.</li><li>Import that ZIP here. We’ll inspect it before installation.</li></ol><div className="actions"><button onClick={() => openLink(resolved.url || url)}>Open publisher ↗</button><button className="primary" disabled={busy || publisherChanged} onClick={() => void run(() => importZip(url, chosenAddon?.id), value => { if (value) setPlan(value); })}>Import downloaded ZIP</button></div></div>}
        {resolved && !resolved.manual && <div className="release-list">{resolved.releases.map(asset => <article className="panel" key={asset.id}><div className="split"><h3>{asset.version} {asset.beta && <span className="badge">Beta</span>}</h3><button className="primary" disabled={busy || data?.pending || publisherChanged || !!asset.download_blocker} onClick={() => void run(() => request<{message: string}>('install', { url, beta, asset_id: asset.id, package_id: chosenAddon?.id }), value => { setMessage(value.message); setModal(null); })}>Install this release</button></div><small>{asset.name}{asset.size ? ` · ${bytes(asset.size)}` : ''}</small>{asset.download_blocker && <p role="status">{asset.download_blocker}</p>}<p className="release-notes">{asset.notes || 'This publisher did not provide readable release notes.'}</p><button className="text-button" onClick={() => openLink(asset.changelog_url)}>Publisher changelog ↗</button></article>)}</div>}
        {!resolved?.manual && url.trim() && <button disabled={busy || publisherChanged} className="text-button" onClick={() => void run(() => importZip(url, chosenAddon?.id), value => { if (value) setPlan(value); })}>Already downloaded it? Import ZIP</button>}
        {plan && <div className="panel"><h3>{plan.name} · {plan.version}</h3><p>Includes {plan.folders.join(', ')}. Your saved settings are kept.</p><button className="primary" disabled={busy || data?.pending} onClick={() => void run(() => request<{message: string}>('apply', { plan_id: plan.id }), value => { setMessage(value.message); setModal(null); })}>Install reviewed ZIP</button></div>}
      </>}
      {modal === 'remove' && <><p>You chose {removing.length} {removing.length === 1 ? 'addon' : 'addons'} to remove:</p><ul aria-label="Addons this removes">{removing.map(entry => <li key={entry.id} data-remove-key={entry.id}><strong>{entry.name}</strong> {entry.release}{entry.hidden && ' · Hidden by the current filter'}</li>)}</ul></>}
      {modal === 'remove' && plan && <><p>This removes {plan.folders.length} owned addon folders and stops tracking their updates.</p><p><strong>{plan.folders.join(', ')}</strong></p><p>Your saved settings and unrelated addons are kept.</p><div className="actions"><button onClick={close} disabled={busy}>Keep addons</button><button className="danger" disabled={busy} onClick={() => void run(() => request<{message: string}>('apply', { plan_id: plan.id }), value => { setMessage(value.message); setSelected(new Map()); setModal(null); })}>Remove selected addons</button></div></>}
      {modal === 'undo' && <>
        {foreground && !undoResult && <p role="status">{undoActivity}</p>}
        <p>{undoSettingsNote}</p>
        {undoView.recoverFirst && <div className="notice"><p>Recover the interrupted change before undoing a completed change.</p><button disabled={busy} onClick={openRecovery}>Review recovery</button></div>}
        {undoResult ? <>
          <div className="notice success undo-result" role="status">
            <strong>{undoResult.result.message}</strong>
            <p>{undoResult.result.completed_at ? 'Completed' : 'Result received'} <time dateTime={undoResult.result.completed_at ?? undoResult.receivedAt}>{new Date(undoResult.result.completed_at ?? undoResult.receivedAt).toLocaleString()}</time></p>
            <small>Receipt {undoResult.result.receipt}</small>
          </div>
          <button disabled={busy} onClick={readUndoHistory}>Review another change</button>
        </> : undoEntry ? <>
          <h3 ref={undoReviewHeading} tabIndex={-1}>{undoEntry.action === 'remove' ? 'Undo removal' : 'Undo update'}</h3>
          <p className="undo-receipt">Original receipt {undoEntry.receipt}</p>
          <dl className="recovery-folders">
            {(undoPreview?.addons ?? undoEntry.addons).map((addon, index) => <div key={index}>
              <dt>{addon.name}</dt>
              <dd>Current version {addon.from_version ?? 'removed'} → Restore version {addon.to_version}</dd>
            </div>)}
          </dl>
          {undoView.notice && <div className="notice" role="status"><p>{undoView.notice}</p></div>}
          {undoView.showApply && undoPreview && <>
            <h3>Folder changes when you undo</h3>
            <dl className="recovery-folders">{undoPreview.folders.map(folder => <div key={folder.name}>
              <dt>{folder.name}</dt><dd>{undoFolderText[folder.action]}</dd>
            </div>)}</dl>
          </>}
          <div className="actions">
            <button disabled={busy} onClick={readUndoHistory}>Back to completed changes</button>
            {undoView.showRecheck && <button disabled={undoView.recheckDisabled} onClick={() => reviewUndo(undoEntry)}>Recheck this change</button>}
            {undoView.showApply && undoPreview && <button className="danger" disabled={undoView.applyDisabled} onClick={applyUndo}>{undoPreview.action === 'remove' ? 'Undo removal' : 'Undo update'}</button>}
          </div>
        </> : <>
          {undoHistory?.entries.length === 0 && <p>No recent verified updates or removals are recorded.</p>}
          {!!undoHistory?.entries.length && <ul className="undo-history">
            {undoHistory.entries.map(entry => <li key={entry.receipt}>
              <div>
                <strong>{entry.action === 'remove' ? 'Removed' : 'Updated'} {entry.addons.map(addon => addon.name).join(', ')}</strong>
                {entry.completed_at && <time dateTime={entry.completed_at}>{new Date(entry.completed_at).toLocaleString()}</time>}
              </div>
              <button disabled={busy} onClick={() => reviewUndo(entry)} aria-label={`Review ${entry.action} for ${entry.addons.map(addon => addon.name).join(', ')}`}>Review change</button>
            </li>)}
          </ul>}
          {!undoHistory && !foreground && <button disabled={busy} onClick={readUndoHistory}>Recheck completed changes</button>}
        </>}
      </>}
      {modal === 'recovery' && <>
        {foreground && !recovery && <p role="status">{recoveryResult ? 'Checking the recovery record…' : recoveryConfirmed ? 'Recovering the interrupted change…' : 'Checking recovery details…'}</p>}
        {recoveryResult && <p className="notice success" role="status">{recoveryResult.message}
          {recovery?.last_recovered?.id !== recoveryResult.receipt && <small>Receipt {recoveryResult.receipt}</small>}
        </p>}
        {recovery && !recovery.pending && <p>No interrupted addon change is pending.</p>}
        {recovery?.pending && <>
          <p>Kitguide recorded an interrupted write. The change is still pending and its final commit is unverified.</p>
          {recovery.pending.started_at && <p>Started <time dateTime={recovery.pending.started_at}>{new Date(recovery.pending.started_at).toLocaleString()}</time></p>}
          {recovery.pending.folders.length > 0 && <><h3>Affected folders</h3>
            <dl className="recovery-folders">{recovery.pending.folders.map(folder => <div key={folder.name}>
              <dt>{folder.name}</dt><dd>{recoveryFolderText[folder.state]}</dd>
            </div>)}</dl></>}
          {recovery.pending.can_recover ? <>
            <p>Recovery rolls back the interrupted change, including newly added folders, and restores the previous ownership records.</p>
            <p>Close WoW and any other addon updaters before continuing. Battle.net can stay open.</p>
            <label className="checkbox recovery-confirmation"><input type="checkbox" disabled={busy} checked={recoveryConfirmed} onChange={e => setRecoveryConfirmed(e.target.checked)} /> Restore the previous addon files and ownership records for this change.</label>
          </> : <p className="notice error" role="status">Recovery is blocked. Check the affected folders above, close WoW and other addon updaters, then recheck.</p>}
        </>}
        {recovery?.last_recovered && <div className="panel recovery-receipt">
          <h3>Latest verified recovery</h3>
          <p>Recovered <time dateTime={recovery.last_recovered.recovered_at}>{new Date(recovery.last_recovered.recovered_at).toLocaleString()}</time></p>
          {recovery.last_recovered.folders.length > 0 && <p>Verified folders: {recovery.last_recovered.folders.join(', ')}</p>}
          <small>Receipt {recovery.last_recovered.id}</small>
        </div>}
        <div className="actions">
          <button disabled={busy} onClick={checkRecovery}>Recheck recovery</button>
          {recovery?.pending?.can_recover && <button className="primary" disabled={busy || !recoveryConfirmed} onClick={recover}>Recover previous files</button>}
        </div>
      </>}
      {modal === 'history' && <>
        {historyError ? <p role="alert">{historyError}</p> : !history ? <p role="status">Reading saved notes…</p> : history.entries.length === 0 ? <p>No completed updates have been recorded for this installation yet.</p> :
          <ul className="change-history">{history.entries.map(entry => <li key={entry.receipt}>
            <details>
              <summary><strong>{entry.name}</strong> · {entry.from_version} → {entry.to_version} · {new Date(entry.installed_at).toLocaleDateString()}</summary>
              <NoteCoverage note={entry}/>
              {entry.notes && <p className="release-notes">{entry.notes}</p>}
              <div className="actions">
                {entry.url && <button className="text-button" onClick={() => openLink(entry.url)}>Open publisher notes ↗</button>}
                {entry.release_url && entry.release_url !== entry.url && <button className="text-button" onClick={() => openLink(entry.release_url!)}>Publisher release ↗</button>}
              </div>
            </details>
          </li>)}</ul>}
      </>}
      {modal === 'changes' && <>{briefText ? <><p className="release-notes">{briefText}</p><BriefSources sources={briefSources} onOpen={openLink}/></> : chosenAddon && <>{chosenReleaseChanged && <div className="notice" role="alert"><p>This release changed while the details were open. {chosenCurrent ? `The current release is ${releaseText(chosenCurrent)} from ${sourceLabel(chosenCurrent.source)}${chosenCurrent.candidate ? '' : ', with no update available'}.` : 'This addon is no longer in the collection.'}{selected.has(chosenAddon.id) && ' Your earlier choice for it is no longer selected.'} Review the current release before changing it.</p>{chosenCurrent && <button onClick={() => { setChosenAddon(chosenCurrent); setLinkedChanges(null); }}>Review the current release</button>}</div>}{rowFocus?.current && <DetailNav nav={nav} name={chosenAddon.name} names={rowNames} blocked={foreground} onStep={id => showDetail(rows.find(row => row.id === id))} />}<h3>{chosenAddon.name} · {releaseText(chosenAddon)}</h3><small>{sourceLabel(chosenAddon.source)}{chosenAddon.candidate?.name && ` · ${chosenAddon.candidate.name}`}</small><p className="detail-status"><StatusText status={rowStatus(chosenAddon, data?.checked_at)} /></p><AddonModules modules={chosenAddon.modules || []} family={chosenAddon.family} folders={chosenAddon.folders}/>{displayedNote && <><NoteCoverage note={displayedNote}/><p className="release-notes">{displayedNote.notes}</p></>}{linkedChanges?.linked_notes?.message && <p role="status">{linkedChanges.linked_notes.message}</p>}<div className="actions"><button disabled={busy || chosenReleaseChanged} onClick={() => void run(() => request<ChangeNote>('read_changes',{key:chosenAddon.id}),setLinkedChanges)}>Read linked patch notes</button>{linkedChanges?.linked_notes?.url && <button onClick={() => openLink(linkedChanges.linked_notes!.url)}>Linked publisher notes ↗</button>}<button onClick={() => openLink(displayedNote?.url || chosenAddon.source)}>Open publisher changelog ↗</button><button disabled={busy || chosenReleaseChanged} onClick={() => add(chosenAddon)}>Choose a different release</button><button disabled={busy || chosenReleaseChanged} onClick={()=>{setUrl(chosenAddon.source);setModal('source');}}>Change update publisher</button></div></>}</>}
      {modal === 'import' && <><p>Paste a shared collection or one publisher link per line. Existing addons stay unchanged.</p><textarea autoFocus rows={6} aria-label="Collection or publisher links" value={recipe} onChange={e => { setRecipe(e.target.value); setImportPreview(null); setPrepared(null); }} placeholder="https://github.com/author/addon&#10;https://www.curseforge.com/wow/addons/addon" /><div className="actions"><button disabled={busy} onClick={() => void run(readCollection, value => { if (value) { setRecipe(value); setImportPreview(null); setPrepared(null); } })}>Choose collection file</button><button className="primary" disabled={busy || !recipe.trim()} onClick={() => void run(() => request<RecipePreview>('preview_collection', { recipe }), value => { setImportPreview(value); setPrepared(null); setImportSelection(new Set(value.rows.flatMap((row, i) => row.status === 'missing' ? [i] : []))); })}>Preview additions</button></div>
        {importPreview && <div className="panel">
          {importPreview.counts && <p className="muted">{recipeCountsText(importPreview.counts)}</p>}
          {importPreview.rows.map((row, index) => <label className="import-row" key={index}>
            <input type="checkbox" checked={importSelection.has(index)} disabled={busy || row.status !== 'missing'} onChange={() => {
              setPrepared(null);
              setImportSelection(old => { const next = new Set(old); next.has(index) ? next.delete(index) : next.add(index); return next; });
            }} />
            <strong>{row.name}</strong>
            <small>{[
              row.status === 'missing' ? 'New addition' : row.status === 'already_installed' ? 'Already installed' : 'Needs review',
              row.family && `Package family: ${row.family}`,
              row.installed_version && `Installed ${row.installed_version}`,
              row.shared_version && `Shared ${row.shared_version}`,
              row.reason,
            ].filter(Boolean).join(' · ')}</small>
          </label>)}
          <label><input type="checkbox" checked={sharedVersions} disabled={busy} onChange={event => { setSharedVersions(event.target.checked); setPrepared(null); }} /> Require the exact shared versions</label>
          <p className="muted">If an exact shared release is missing or unavailable, that addon needs review.</p>
          <button disabled={busy || !importSelection.size} className="primary" onClick={() => void run(() => request<PreparedCollection>('prepare_collection', { recipe, indices: [...importSelection], shared_versions: sharedVersions }), setPrepared)}>Prepare {importSelection.size} additions</button>
        </div>}
        {prepared && <div className="panel"><h3>{prepared.plans.length} additions ready</h3>{prepared.counts && prepared.plans.length > 0 && <p className="muted">{countsText(prepared.counts, prepared.plans.length, 'prepared package')}</p>}{prepared.plans.map(row => <p key={row.plan}>{row.name} · {row.version}</p>)}<button className="primary" disabled={busy || !prepared.plans.length} onClick={() => void run(() => request<{message: string}>('apply_collection', { plans: prepared.plans.map(row => row.plan) }), value => { setMessage(value.message); setModal(null); })}>Install prepared additions</button>{prepared.attention.map((row, i) => <div className="notice" key={i}><strong>{row.name}</strong><p>{row.reason}</p>{row.url && <button className="text-button" onClick={() => openLink(row.url)}>Open publisher ↗</button>}{!sharedVersions && !row.family && row.url && <button onClick={() => { setUrl(row.url); setResolved(null); setPlan(null); setChosenAddon(null); setModal('add'); }}>Choose release / import ZIP</button>}</div>)}</div>}
      </>}
    </dialog>
  </div>;
}
