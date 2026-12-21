import { useCallback, useEffect, useRef, useState } from 'react';
import GuildPairing from './GuildPairing.tsx';
import GuildConsent from './GuildConsent.tsx';
import GuildForget from './GuildForget.tsx';
import GuildSharingStatus, { loadSharing } from './GuildSharingStatus';
import type { GuildSharing } from './GuildSharingStatus';
import type { Addon } from './api';
import { COLUMNS, matrixRows, shareHeader } from './guildMatrix';

// The matrix, one column so far: You, from the collection the App already loaded (a prop, never a new request).
// Under the You header, one line from the saved sharing status says whether your guild has your list and how old it is.
function Matrix({ packages, status, now }: { packages: Addon[] | null; status: GuildSharing | null; now: number }) {
  return <section className="guild-matrix" aria-labelledby="guild-matrix-heading"><h2 id="guild-matrix-heading">Addons side by side</h2>
    <p>Each cell shows where it came from. Under You, the header says whether your guild has your list and how old it is.</p>
    {/* KA-26 (Ring 1): the core fingerprint goes here, above the table. */}
    {packages === null ? <p>Your collection isn't loaded, so your column is Unknown.</p>
      : packages.length === 0 ? <p>No addons in your collection yet. Your column fills in when you add addons on the Collection page.</p>
      : <table className="cooldown-table roster-table"><thead><tr><th scope="col">Addon</th>{COLUMNS.map(c => <th key={c.id} scope="col">{c.label}<small>{shareHeader(status, now)}</small></th>)}</tr></thead>
        <tbody>{matrixRows(packages).map(row => <tr key={row.key}><th scope="row">{row.name}</th>{COLUMNS.map(c => { const cell = row.cells[c.id];
          return <td key={c.id} className={cell.version === null ? 'unknown' : undefined}>{cell.version ?? 'Unknown'}<small>{cell.source}</small></td>; })}</tr>)}</tbody></table>}
  </section>;
}

// The guild matrix page. It reads the engine's saved sharing status (a read that sends nothing) and never opens HTTP itself.
// While the status loads, the sharing panel's own "Checking guild sharing…" is the only loading line; the matrix shows throughout.
export function GuildView({ status, error, onRetry, packages, now = Date.now() }: { status: GuildSharing | null; error: string; onRetry: () => void; packages: Addon[] | null; now?: number }) {
  return <section className="roster guild"><div className="eyebrow">Your guild</div><h1>Guild</h1>
    <p className="subtitle">Which addons your guild has, side by side.</p>
    <GuildPairing />
    {status === null && !error ? null : <div className="empty compact" role="status"><div className="empty-symbol" aria-hidden="true">K</div><h2>No other members yet</h2>
      <p>Only your column is filled in until this PC is paired with a guild hub and sharing is on.</p>
      <button onClick={onRetry}>Check again</button></div>}
    <Matrix packages={packages} status={status} now={now} />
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
