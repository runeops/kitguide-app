import { useCallback, useEffect, useRef, useState } from 'react';
import GuildSharingStatus, { loadSharing } from './GuildSharingStatus';
import type { GuildSharing } from './GuildSharingStatus';

// The guild matrix page, first slice: it only says what is missing and why. It reads the engine's saved sharing status
// (a read that sends nothing) and never opens HTTP itself; the matrix arrives when the guild read exists.
// While the status loads, the sharing panel's own "Checking guild sharing…" is the only loading line.
export function GuildView({ status, error, onRetry }: { status: GuildSharing | null; error: string; onRetry: () => void }) {
  return <section className="roster guild"><div className="eyebrow">Your guild</div><h1>Guild</h1>
    <p className="subtitle">Which addons your guild has, side by side. Each cell will show where it came from and how old it is.</p>
    {status === null && !error ? null : <div className="empty compact" role="status"><div className="empty-symbol" aria-hidden="true">K</div><h2>No guild matrix yet</h2>
      <p>The matrix lists addons across the members who share them. It stays empty until this PC is paired with a guild hub and you agree to share.</p>
      <button onClick={onRetry}>Check again</button></div>}
    <GuildSharingStatus status={status} error={error} />
  </section>;
}

// Reads once when it opens and again on Check again. No timer, and never the tick that sends to the hub.
export default function GuildPage() {
  const [state, setState] = useState<{ status: GuildSharing | null; error: string }>({ status: null, error: '' });
  const alive = useRef(true);
  const load = useCallback(() => void loadSharing().then(
    status => { if (alive.current) setState({ status, error: '' }); },
    reason => { if (alive.current) setState(old => ({ ...old, error: reason instanceof Error ? reason.message : String(reason) })); }), []);
  useEffect(() => { alive.current = true; load(); return () => { alive.current = false; }; }, [load]);
  return <GuildView status={state.status} error={state.error} onRetry={load} />;
}
