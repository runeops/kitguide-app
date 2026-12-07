import { useEffect, useState } from 'react';
import { cooldownLines, loadCooldowns } from './cooldowns';
import type { CooldownsView } from './cooldowns';

type Props = { view: CooldownsView | null; error?: string; nowSeconds: number };

// Read-only list. It starts nothing in the game and writes nothing; the file is read by the engine.
export function CooldownList({ view, error = '', nowSeconds }: Props) {
  const lines = view ? cooldownLines(view.rows, nowSeconds) : [];
  const problem = error || view?.error || '';
  return <section className="cooldowns" aria-label="Profession cooldowns">
    {problem && <div className="notice error" role="alert">{problem}</div>}
    {lines.length === 0
      ? <p role="status">{view?.found || problem ? 'No profession cooldowns are listed in this file.' : 'No profession cooldowns yet. Put the cooldowns file from Waypoint in your Waypoint inbox folder.'}</p>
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
  useEffect(() => {
    let disposed = false;
    const load = () => {
      loadCooldowns().then(value => { if (!disposed) { setView(value); setError(''); } },
        reason => { if (!disposed) setError(`Profession cooldowns could not be read: ${reason instanceof Error ? reason.message : String(reason)}`); });
    };
    load();
    window.addEventListener('focus', load);
    return () => { disposed = true; window.removeEventListener('focus', load); };
  }, []);
  return <CooldownList view={view} error={error} nowSeconds={nowSeconds} />;
}
