import { useCallback, useEffect, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import { formatCt } from './cooldowns';
import { loadSkills } from './skills';
import type { SkillsCharacter, SkillsView } from './skills';
import { formatGoldShort, latestGold, professionText } from './roster';
import { SinceDaySection } from './SinceDaySection';
import { GoldTrendSection } from './GoldTrendSection';

// Level and a login time are in no Waypoint file yet, so the page says so instead of leaving a silent gap (not on the
// empty roster screen, which names no Waypoint file).
export const NOTE = "Level and last seen aren't in your Waypoint files yet. Last saved is when Mastercraft last saved the character, not when you last played it.";
type RosterState = { view: SkillsView | null; error: string };

const cell = (text: string | null) => (text === null ? <td className="unknown">Unknown</td> : <td>{text}</td>);

// One character: everything as saved in the skills file. Gold is the newest day with gold, its saved date muted beside it.
function Row({ person }: { person: SkillsCharacter }) {
  const gold = latestGold(person.history);
  return <tr><td>{person.display_name}</td>
    {gold === null ? cell(null) : <td>{`${formatGoldShort(gold.copper)} `}<small>{gold.date}</small></td>}
    {cell(person.updated === null ? null : formatCt(person.updated))}
    {cell(person.professions === null ? null : person.professions.map(professionText).join(', '))}</tr>;
}

// Read-only page. Characters stay in file order: nothing is sorted, filtered or capped. extra (the Since section) sits
// after the note, above the table; below (the Gold trend section) ends the page. Without them the markup is as before.
export function RosterList({ view, error, onRetry, extra, below }: { view: SkillsView | null; error: string; onRetry: () => void; extra?: ReactNode; below?: ReactNode }) {
  const problem = error || view?.error || '';
  const empty = view !== null && view.characters.length === 0;
  return <section className="roster"><div className="eyebrow">Your alts</div><h1>Alt roster</h1>
    <p className="subtitle">Read from your profession skills file. Kitguide only reads your saved character data and never acts in the game.</p>
    {empty && !problem ? null : <p>{NOTE}</p>}{extra}
    {problem ? <div className="notice error" role="alert"><p>Couldn't read your profession skills file. The roster isn't shown. Try again.</p>
      <details><summary>Details</summary>{problem}</details><button onClick={onRetry}>Try again</button></div>
      : view === null ? <p role="status">Reading your profession skills file.</p>
      : empty ? <div className="empty compact" role="status"><div className="empty-symbol" aria-hidden="true">K</div><h2>No characters yet</h2>
        <p>{view.found ? 'Your profession skills file lists no characters.' : 'Kitguide has no saved data for your characters on this PC yet, so the roster is empty.'}</p>
        <button onClick={onRetry}>Check again</button></div>
      : <table className="cooldown-table roster-table"><thead><tr><th scope="col">Character</th><th scope="col">Gold</th><th scope="col">Last saved</th>
        <th scope="col">Professions</th></tr></thead><tbody>{view.characters.map((person, index) => <Row key={`${index}|${person.display_name}`} person={person} />)}</tbody></table>}{below}
  </section>;
}

// The Since and Gold trend sections only for a loaded view with characters and no error; the page's own states cover the rest.
const loaded = (view: SkillsView | null, error: string): view is SkillsView => view !== null && !error && !view.error && view.characters.length > 0;
export const sinceSection = ({ view, error }: RosterState) => (loaded(view, error) ? <SinceDaySection characters={view.characters} /> : undefined);
export const goldSection = ({ view, error }: RosterState) => (loaded(view, error) ? <GoldTrendSection characters={view.characters} /> : undefined);

export function loadRoster(show: (patch: Partial<RosterState>) => void) {
  return loadSkills().then(view => show({ view, error: '' }), reason => show({ error: reason instanceof Error ? reason.message : String(reason) }));
}

// Loads when it opens, when the window regains focus and on Check again, like the Skills section. No timer.
export default function RosterPage() {
  const [state, setState] = useState<RosterState>({ view: null, error: '' });
  const alive = useRef(true);
  const load = useCallback(() => void loadRoster(patch => { if (alive.current) setState(old => ({ ...old, ...patch })); }), []);
  useEffect(() => {
    alive.current = true;
    load();
    window.addEventListener('focus', load);
    return () => { alive.current = false; window.removeEventListener('focus', load); };
  }, [load]);
  return <RosterList view={state.view} error={state.error} onRetry={load} extra={sinceSection(state)} below={goldSection(state)} />;
}
