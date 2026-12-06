import { request } from './api';
import type { WaypointInbox } from './api';

// The backend decides which files are new (by sha256) and keeps the seen list. This only shows the result.
export const loadInbox = () => request<WaypointInbox>('waypoint_inbox');
// Dismiss sets aside only the open draft's file. A waiting file the user has not opened is never marked seen.
export const openFile = (inbox: WaypointInbox | null) =>
  (inbox?.files || []).find(file => file.sha256 && file.sha256 === inbox?.open_sha256) || null;
export const dismissInbox = (inbox: WaypointInbox | null) => {
  const file = openFile(inbox);
  return request<WaypointInbox>('waypoint_inbox_dismiss', { sha256: file ? [file.sha256] : [] });
};

export type StaleDraft = { id: string; reason: string };
export type ReviewResult = { message?: string; inbox?: WaypointInbox; inbox_errors?: { name: string; error: string }[]; stale_draft?: StaleDraft | null };
// Clears only that draft (the engine checks it is still stale), then reviews the inbox as usual.
export const discardStaleDraft = (revision: string, id: string) =>
  request<ReviewResult>('waypoint_inbox_review', { revision, discard_draft: id });

type Target = Pick<EventTarget, 'addEventListener' | 'removeEventListener'>;

// Scan now, when the window regains focus, and when it becomes visible. A failed scan is reported
// through onError (and the last good banner is kept), never swallowed. Returns the cleanup for useEffect.
export function watchInbox(win: Target, doc: Target & { visibilityState: DocumentVisibilityState },
  onInbox: (inbox: WaypointInbox) => void, onError: (message: string) => void): () => void {
  let disposed = false;
  const scan = () => {
    loadInbox().then(value => { if (!disposed) { onInbox(value); onError(''); } },
      reason => { if (!disposed) onError(`The Waypoint inbox could not be checked: ${reason instanceof Error ? reason.message : String(reason)}`); });
  };
  const onVisible = () => { if (doc.visibilityState === 'visible') scan(); };
  scan();
  win.addEventListener('focus', scan);
  doc.addEventListener('visibilitychange', onVisible);
  return () => { disposed = true; win.removeEventListener('focus', scan); doc.removeEventListener('visibilitychange', onVisible); };
}

export type ReviewNote = { name: string; error: string };
type Props = { inbox: WaypointInbox | null; error: string; busy: boolean; onReview: () => void; onDismiss: () => void;
  notes?: ReviewNote[]; onClearNotes?: () => void; staleDraft?: StaleDraft | null; onDiscard?: () => void };

// notes are the reasons from the last Review (rejected or empty files). Those files are already
// marked seen, so this is the one place the reason is shown; it stays until cleared or the next Review.
// staleDraft comes from the last Review: an open draft that is out of date, or whose file changed or is gone.
// It must never hold up the inbox, so it is shown even when no file is new.
export default function InboxBanner({ inbox, error, busy, onReview, onDismiss, notes = [], onClearNotes, staleDraft = null, onDiscard }: Props) {
  const failed = error ? <div className="notice error" role="alert">{error}</div> : null;
  const reviewed = notes.length ? <div className="notice" role="alert">{notes.map(note => <p key={note.name}>{note.name}: {note.error}</p>)}<button className="text-button" onClick={onClearNotes}>Got it</button></div> : null;
  const stale = staleDraft ? <div className="notice" role="alert"><p>{staleDraft.reason}</p><button className="text-button" disabled={busy} onClick={onDiscard}>Discard stale draft</button></div> : null;
  if (!inbox || inbox.count <= 0) return failed || reviewed || stale ? <>{failed}{reviewed}{stale}</> : null;
  const open = openFile(inbox);
  return <>{failed}{reviewed}{stale}<div className="notice" role="status"><strong>New Waypoint proposals ({inbox.count})</strong><button className="text-button" disabled={busy} onClick={onReview}>Review</button>{open && <><span> {open.name} is open as your draft.</span><button className="text-button" disabled={busy} title="Set that draft aside. Waiting files stay new." onClick={onDismiss}>Dismiss</button></>}{inbox.files.filter(file => file.error).map(file => <p role="alert" key={file.sha256 || file.name}>{file.name}: {file.error}</p>)}</div></>;
}
