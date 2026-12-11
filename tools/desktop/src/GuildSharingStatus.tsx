import { useEffect, useRef, useState } from 'react';
import { elapsedAge, request } from './api';

// KG-producer-on-a: the guild sharing status. The engine decides everything; this only shows its typed status.
// The UI never opens HTTP: it asks the engine over the desktop bridge (api.ts), and the engine's Gate is the only
// code that may reach the hub. In this slice the Gate has no allowed hub, so the status is "off".
export type GuildSharingState = 'off' | 'not_paired' | 'no_consent' | 'ready' | 'waiting' | 'sharing' | 'kept_newer' | 'signed_out' | 'error';
export type GuildSharing = {
  state: GuildSharingState;
  reason: string | null; // a typed code, never text from the hub
  reasons?: string[];
  source: string | null;
  observed_at: string | null; // when the shared addon files were read (RFC 3339)
  received_at: number | null; // the hub's clock, epoch ms
  expires_at: number | null;
};

// The engine allows one hub attempt per 15-minute slot; ticking more often only keeps a slot from being missed.
export const TICK_MS = 5 * 60 * 1000;
export const loadSharing = () => request<GuildSharing>('guild_sharing_status');
export const tickSharing = () => request<GuildSharing>('guild_sharing_tick');
// The engine refuses a tick while another action runs; the saved status is shown instead until the next tick.
export async function refreshSharing(): Promise<GuildSharing> {
  try { return await tickSharing(); } catch { return loadSharing(); }
}

// One tick when the app opens, then every 5 minutes (the engine sends at most once per 15-minute slot). While
// another Kitguide action is busy, the status is read instead.
export function useGuildSharing(busy: boolean): { status: GuildSharing | null; error: string } {
  const [status, setStatus] = useState<GuildSharing | null>(null);
  const [error, setError] = useState('');
  const busyRef = useRef(busy);
  busyRef.current = busy;
  useEffect(() => {
    let disposed = false;
    const run = () => {
      (busyRef.current ? loadSharing() : refreshSharing()).then(
        value => { if (!disposed) { setStatus(value); setError(''); } },
        reason => { if (!disposed) setError(reason instanceof Error ? reason.message : String(reason)); });
    };
    run();
    const timer = window.setInterval(run, TICK_MS);
    return () => { disposed = true; window.clearInterval(timer); };
  }, []);
  return { status, error };
}

const SOURCES: Record<string, string> = { addon_files: 'addon files' };
const STOPPED: Record<string, string> = {
  consent_required: 'the guild hub has no consent from you for this',
  guild_frozen: 'the guild is frozen',
  guild_closed: 'the guild is closed',
  member_pending: 'your guild membership is not approved yet',
  member_suspended: 'your guild membership is suspended',
  invalid_document: 'the addon list did not pass the share format check, so nothing was sent',
  library_unavailable: 'your addon collection could not be read',
  network_error: 'the guild hub could not be reached; Kitguide tries again later',
  internal_error: 'the guild hub had an error; Kitguide tries again later',
  state_unreadable: 'Kitguide could not read its own sharing record',
  state_busy: 'another Kitguide window is sending right now; Kitguide tries again at its next check',
  unreadable_response: 'the guild hub’s answer could not be read; Kitguide tries again later',
  sharing_failed: 'Kitguide hit an unexpected problem while sharing; it tries again at its next check',
};
const SUMMARY: Record<GuildSharingState, string> = {
  off: 'Off. Kitguide is not connected to a guild hub, so nothing is shared.',
  not_paired: 'Off. This PC is not paired with a guild hub, so nothing is shared.',
  no_consent: 'Off. You have not agreed to share your installed addons, so nothing is shared.',
  ready: 'On. Kitguide shares your installed addons at its next check.',
  waiting: 'On. The guild hub asked Kitguide to wait before sharing again.',
  sharing: 'On. Your installed addons are shared with your guild.',
  // The hub kept a newer copy than the one sent (its "kept_newer" result): never shown as shared.
  kept_newer: 'On. The guild hub kept a newer addon list than the one Kitguide sent, so this one is not shared yet. Kitguide sends it again at its next check.',
  signed_out: 'Off. Signed out of the guild hub.',
  error: 'Stopped.',
};

function body(status: GuildSharing, now: number) {
  if (status.state === 'signed_out') {
    return <div className="notice" role="alert">You are signed out of the guild hub. Guild sharing stopped. Pair this PC again to share.</div>;
  }
  if (status.state === 'error') {
    const reason = status.reason || 'unknown';
    return <div className="notice error" role="alert">{STOPPED[reason] ? `Guild sharing stopped: ${STOPPED[reason]}.` : `Guild sharing stopped (${reason}).`}</div>;
  }
  const summary = <p>{SUMMARY[status.state] || SUMMARY.off}</p>;
  if (status.state !== 'sharing') return summary;
  // Every shown value carries its source and age; unknown is said, never blank or 0 (KITGUIDE hard rule 10).
  const source = status.source && SOURCES[status.source] ? SOURCES[status.source] : 'Unknown (not recorded)';
  const age = status.observed_at && Number.isFinite(Date.parse(status.observed_at)) ? elapsedAge(status.observed_at, now) : 'Read: Unknown (not recorded)';
  return <>{summary}<small>Source: {source} · {age}</small></>;
}

export default function GuildSharingStatus({ status, error, now = Date.now() }: { status: GuildSharing | null; error: string; now?: number }) {
  return <article className="panel" aria-labelledby="guild-sharing-heading">
    <h2 id="guild-sharing-heading">Guild sharing</h2>
    {error && <div className="notice error" role="alert"><span>Couldn't read the guild sharing status. {status ? 'The guild sharing panel may be out of date.' : 'The guild sharing status isn\'t shown.'} Try again later, or reopen Kitguide.</span>
      <details><summary>Details</summary>{error}</details></div>}
    {status ? body(status, now) : !error && <p>Checking guild sharing…</p>}
  </article>;
}
