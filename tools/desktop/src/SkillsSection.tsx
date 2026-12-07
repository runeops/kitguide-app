import { useEffect, useState } from 'react';
import { formatCt } from './cooldowns';
import { HISTORY_DAYS, historyRows, loadSkills } from './skills';
import type { SkillsCharacter, SkillsView } from './skills';

// One character: the current skill of each profession (with its max when saved) and each day's first and last
// skill exactly as saved. Nothing is computed from them.
function CharacterSkills({ person }: { person: SkillsCharacter }) {
  const { rows, hidden } = historyRows(person.history);
  return <section className="skills-character" aria-label={`Skills of ${person.display_name}`}>
    <h3>{person.display_name}</h3>
    <p className="subtitle">{person.updated === null ? 'Update time not saved.' : `Updated ${formatCt(person.updated)}`}</p>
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
export function SkillList({ view, error = '' }: { view: SkillsView | null; error?: string }) {
  const people = view?.characters ?? [];
  const problem = error || view?.error || '';
  return <section className="skills" aria-label="Profession skills">
    {problem && <div className="notice error" role="alert">{problem}</div>}
    {people.length === 0
      ? <p role="status">{view?.found || problem ? 'No profession skills are listed in this file.' : 'No profession skills yet. Put the profession-skills file from Waypoint in your Waypoint inbox folder.'}</p>
      : people.map((person, index) => <CharacterSkills key={`${index}|${person.display_name}`} person={person} />)}
  </section>;
}

// The Skills section of the Professions panel. Like Cooldowns, it loads its own data when it opens and when the
// window regains focus. It needs no clock and adds no timer. Nothing here acts on the game.
export default function SkillsSection() {
  const [view, setView] = useState<SkillsView | null>(null);
  const [error, setError] = useState('');
  useEffect(() => {
    let disposed = false;
    const load = () => {
      loadSkills().then(value => { if (!disposed) { setView(value); setError(''); } },
        reason => { if (!disposed) setError(`Profession skills could not be read: ${reason instanceof Error ? reason.message : String(reason)}`); });
    };
    load();
    window.addEventListener('focus', load);
    return () => { disposed = true; window.removeEventListener('focus', load); };
  }, []);
  return <SkillList view={view} error={error} />;
}
