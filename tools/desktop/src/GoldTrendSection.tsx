import type { SkillsCharacter } from './skills';
import { formatGoldShort } from './roster';
import { goldTrend } from './goldTrend';
import type { GoldChange } from './goldTrend';

// Played time is in no Waypoint file yet, so the section says so instead of leaving a silent gap.
export const GAP = "Played time isn't in your Waypoint files yet.";
export const NO_GOLD = 'No gold saved yet.';
export const CAPTION = 'Dates are the days Mastercraft saved.';

// The change is a word plus the difference of two saved amounts, never a colour or a sign alone.
const changeText = (change: GoldChange) =>
  (change.kind === 'first' ? 'First saved day' : change.kind === 'same' ? 'no change' : `${change.kind} ${formatGoldShort(change.copper)}`);

// One panel: the newest saved days with gold in a plain table, and how many older ones are not shown. From props only.
function Trend({ person }: { person: SkillsCharacter }) {
  const { rows, hidden } = goldTrend(person.history);
  if (rows.length === 0) return <div className="panel"><h3>{person.display_name}</h3><p>{NO_GOLD}</p></div>;
  return <div className="panel"><h3>{person.display_name}</h3><table className="cooldown-table roster-table"><caption>{CAPTION}</caption>
    <thead><tr><th scope="col">Date</th><th scope="col">Gold</th><th scope="col">Change</th></tr></thead>
    <tbody>{rows.map((row, index) => <tr key={`${index}|${row.date}`}><td>{row.date}</td><td>{formatGoldShort(row.copper)}</td><td>{changeText(row.change)}</td></tr>)}</tbody></table>
    {hidden > 0 && <p>{hidden === 1 ? '1 older day is not shown.' : `${hidden} older days are not shown.`}</p>}</div>;
}

// Shown on the Alt roster below the table, from the skills view the page already loaded. No load, timer or action.
export function GoldTrendSection({ characters }: { characters: SkillsCharacter[] }) {
  return <section><h2>Gold trend</h2><p>{GAP}</p>
    {characters.map((person, index) => <Trend key={`${index}|${person.display_name}`} person={person} />)}</section>;
}
