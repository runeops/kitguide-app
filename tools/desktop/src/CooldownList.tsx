import { useCallback, useEffect, useRef, useState } from 'react';
import { cooldownLines, loadCooldowns } from './cooldowns';
import type { CooldownsView } from './cooldowns';

type Props = { view: CooldownsView | null; error?: string; nowSeconds: number; onRetry?: () => void };

// Read-only list. It starts nothing in the game and writes nothing; the file is read by the engine.
export function CooldownList({ view, error = '', nowSeconds, onRetry }: Props) {
  const problem = error || view?.error || '';
  const lines = view && !problem ? cooldownLines(view.rows, nowSeconds) : []; // a failed or refused read hides earlier rows
  return <section className="cooldowns" aria-label="Profession cooldowns">
    {problem && <div className="notice error" role="alert">{problem}</div>}
    {lines.length === 0 ? (problem ? null : view === null ? <p role="status">Reading your profession cooldowns file.</p>
      : view.found ? <p role="status">No profession cooldowns are listed in this file.</p>
      : <div className="empty compact" role="status"><div className="empty-symbol" aria-hidden="true">K</div><h2>No profession cooldowns yet</h2><p>Kitguide has no saved profession cooldowns for your characters on this PC yet.</p><button onClick={onRetry}>Check again</button></div>)
      : <table className="cooldown-table"><thead><tr><th scope="col">Character</th><th scope="col">Cooldown</th><th scope="col">Ready at</th></tr></thead>
        <tbody>{lines.map(line => <tr key={line.key} className={line.ready ? 'ready' : ''}><td>{line.character}</td><td>{line.name}</td><td>{line.readyAt}</td></tr>)}</tbody></table>}
  </section>;
}

// The Cooldowns section of the Professions panel. It loads its own data when it opens and when the window
// regains focus. The panel passes the clock, so a time that has passed turns to Ready on its own.
// Nothing here acts on the game.
export default function CooldownsSection({ nowSeconds }: { nowSeconds: number }) {
  const [view, setView] = useState<CooldownsView | null>(null);
  const [error, setError] = useState('');
  const alive = useRef(true);
  const load = useCallback(() => {
    loadCooldowns().then(value => { if (alive.current) { setView(value); setError(''); } },
      reason => { if (alive.current) setError(`Profession cooldowns could not be read: ${reason instanceof Error ? reason.message : String(reason)}`); });
  }, []);
  useEffect(() => {
    alive.current = true;
    load();
    window.addEventListener('focus', load);
    return () => { alive.current = false; window.removeEventListener('focus', load); };
  }, [load]);
  return <CooldownList view={view} error={error} nowSeconds={nowSeconds} onRetry={load} />;
}
