import type { SkillsCharacter } from './skills';
import { formatGoldShort } from './roster';
import { changeText, sinceDay } from './sinceDay';

// Levels, quests and kills are in no Waypoint file yet, so the section says so instead of leaving a silent gap.
export const GAP = "Levels, quests and kills aren't in your Waypoint files yet.";
export const NOTHING = 'Nothing to compare yet. Your profession skills file has fewer than two saved days here.';

// One panel: the two newest saved days, named by date, and what changed between them. Read-only, from props only.
function Since({ person }: { person: SkillsCharacter }) {
  const since = sinceDay(person.history);
  if (since === null) return <div className="panel"><h3>{person.display_name}</h3><p>{NOTHING}</p></div>;
  const { gold, skills } = since;
  return <div className="panel"><h3>{person.display_name}</h3><p>{`Between ${since.from} and ${since.to}`}</p>
    <p>{gold.kind === 'unknown' ? `Gold: Unknown for ${gold.date}` : `Gold: ${changeText(gold.from, gold.to, formatGoldShort)}`}</p>
    {skills.kind === 'unknown' ? <p>{`Profession skills: Unknown for ${skills.date}`}</p>
      : skills.changes.length === 0 ? <p>No profession skill changes.</p>
      : skills.changes.map(change => <p key={change.name}>{`${change.name} ${changeText(change.from, change.to)}`}</p>)}</div>;
}

// Shown on the Alt roster above the table, from the skills view the page already loaded. No load, timer or action.
export function SinceDaySection({ characters }: { characters: SkillsCharacter[] }) {
  return <section><h2>Since your previous saved day</h2><p>{GAP}</p>
    {characters.map((person, index) => <Since key={`${index}|${person.display_name}`} person={person} />)}</section>;
}
