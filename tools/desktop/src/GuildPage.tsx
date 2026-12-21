import { useCallback, useEffect, useRef, useState } from 'react';
import GuildPairing from './GuildPairing.tsx';
import GuildConsent from './GuildConsent.tsx';
import GuildForget from './GuildForget.tsx';
import GuildSharingStatus, { loadSharing } from './GuildSharingStatus';
import type { GuildSharing } from './GuildSharingStatus';
import GuildMembers from './GuildMembers.tsx';
import type { Addon } from './api';

// The guild matrix page. It reads the engine's saved sharing status (a read that sends nothing) and never opens HTTP itself.
// While the status loads, the sharing panel's own "Checking guild sharing…" is the only loading line; the matrix shows throughout.
export function GuildView({ status, error, onRetry, packages, now = Date.now() }: { status: GuildSharing | null; error: string; onRetry: () => void; packages: Addon[] | null; now?: number }) {
  return <section className="roster guild"><div className="eyebrow">Your guild</div><h1>Guild</h1>
    <p className="subtitle">Which addons your guild has, side by side.</p>
    <GuildPairing />
    <GuildMembers packages={packages} status={status} now={now} settled={status !== null || !!error} onCheckSharing={onRetry} />
    <GuildSharingStatus status={status} error={error} />
    <GuildConsent />
    <GuildForget />
  </section>;
}

// Reads once when it opens and again on Check again. No timer, and never the tick that sends to the hub.
export default function GuildPage({ packages }: { packages: Addon[] | null }) {
  const [state, setState] = useState<{ status: GuildSharing | null; error: string }>({ status: null, error: '' });
  const alive = useRef(true);
  const load = useCallback(() => void loadSharing().then(
    status => { if (alive.current) setState({ status, error: '' }); },
    reason => { if (alive.current) setState(old => ({ ...old, error: reason instanceof Error ? reason.message : String(reason) })); }), []);
  useEffect(() => { alive.current = true; load(); return () => { alive.current = false; }; }, [load]);
  return <GuildView status={state.status} error={state.error} onRetry={load} packages={packages} />;
}
