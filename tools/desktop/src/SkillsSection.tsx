import { useCallback, useEffect, useRef, useState } from 'react';
import { formatCt } from './cooldowns';
import { HISTORY_DAYS, historyRows, loadSkills } from './skills';
import type { SkillsCharacter, SkillsView } from './skills';

// One character: the current skill of each profession (with its max when saved) and each day's first and last
// skill exactly as saved. Nothing is computed from them.
function CharacterSkills({ person }: { person: SkillsCharacter }) {
  const { rows, hidden } = historyRows(person.history);
  return <section className="skills-character" aria-label={`Skills of ${person.display_name}`}>
    <h3>{person.display_name}</h3>
    <p className="subtitle">{person.updated === null ? 'Updated: Unknown.' : `Updated ${formatCt(person.updated)}`}</p>
    {person.professions === null
      ? <p>No professions saved.</p>
      : <table className="cooldown-table"><thead><tr><th scope="col">Profession</th><th scope="col">Skill</th><th scope="col">Max</th></tr></thead>
        <tbody>{person.professions.map(item => <tr key={item.name}><td>{item.name}</td><td>{item.skill}</td><td>{item.max ?? ''}</td></tr>)}</tbody></table>}
    {rows.length === 0
      ? <p>{hidden > 0 ? `No skills saved in the newest ${HISTORY_DAYS} days.` : 'No skill history saved.'}</p>
      : <table className="cooldown-table"><thead><tr><th scope="col">Date</th><th scope="col">Profession</th><th scope="col">First</th><th scope="col">Last</th></tr></thead>
        <tbody>{rows.map(row => <tr key={row.key}><td>{row.date}</td><td>{row.name}</td><td>{row.first}</td><td>{row.last}</td></tr>)}</tbody></table>}
    {hidden > 0 && <p className="subtitle">{hidden} older {hidden === 1 ? 'day is' : 'days are'} not shown.</p>}
  </section>;
}

// Read-only list. It starts nothing in the game and writes nothing; the file is read by the engine.
export function SkillList({ view, error = '', onRetry }: { view: SkillsView | null; error?: string; onRetry?: () => void }) {
  const problem = error || view?.error || '';
  const people = problem ? [] : view?.characters ?? []; // a failed or refused read hides characters from an earlier read
  return <section className="skills" aria-label="Profession skills">
    {problem && <div className="notice error" role="alert">{problem}</div>}
    {people.length === 0
      ? (problem ? null : view === null ? <p role="status">Reading your profession skills file.</p>
      : view.found ? <p role="status">No profession skills are listed in this file.</p>
      : <div className="empty compact" role="status"><div className="empty-symbol" aria-hidden="true">K</div><h2>No profession skills yet</h2><p>Kitguide has no saved profession skills for your characters on this PC yet.</p><button onClick={onRetry}>Check again</button></div>)
      : people.map((person, index) => <CharacterSkills key={`${index}|${person.display_name}`} person={person} />)}
  </section>;
}

// The Skills section of the Professions panel. Like Cooldowns, it loads its own data when it opens and when the
// window regains focus. It needs no clock and adds no timer. Nothing here acts on the game.
export default function SkillsSection() {
  const [view, setView] = useState<SkillsView | null>(null);
  const [error, setError] = useState('');
  const alive = useRef(true);
  const load = useCallback(() => {
    loadSkills().then(value => { if (alive.current) { setView(value); setError(''); } },
      reason => { if (alive.current) setError(`Profession skills could not be read: ${reason instanceof Error ? reason.message : String(reason)}`); });
  }, []);
  useEffect(() => {
    alive.current = true;
    load();
    window.addEventListener('focus', load);
    return () => { alive.current = false; window.removeEventListener('focus', load); };
  }, [load]);
  return <SkillList view={view} error={error} onRetry={load} />;
}
