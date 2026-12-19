import type { SkillsCharacter, SkillsView } from './skills';
import { formatGoldShort, latestGold, professionText } from './roster';
import { formatCt } from './cooldowns';
import { ageLabel } from './age';
import { contextSections, fitPrompt, type CoachContext } from './coachContext';

// The coach prompt for one character, built only from that character's facts in the profession skills file. Pure: the
// caller passes now; nothing here reads a clock or the page, or copies anything. A missing value is the word Unknown, never
// 0 or blank, and the source line carries the file's age. Names and values go in as saved (the engine already rejects
// control characters, so a name cannot add a line); no other character, file name or path is included. With a context
// (slice 2a), its sections go after the Source line under the 16 KB cap (coachContext.ts); without one the text is unchanged.
export const sourceAge = (view: SkillsView, nowMs: number) => `Source: your profession skills file, ${ageLabel(view.generated_at, nowMs)}.`;

export function coachPrompt(view: SkillsView, character: SkillsCharacter, nowMs: number, context?: CoachContext): string {
  const gold = latestGold(character.history);
  const professions = character.professions?.length ? character.professions.map((item, i) => `${i ? ', ' : 'Professions: '}${professionText(item)}`) : 'Professions: Unknown';
  const head = ['You are a coach for World of Warcraft: Forever. Give advice only: suggest what I could do next, and never automate gameplay or act in the game for me.',
    '',
    `Character: ${character.display_name}`,
    professions,
    `Gold: ${gold === null ? 'Unknown' : `${formatGoldShort(gold.copper)} (${gold.date})`}`,
    `Last saved: ${character.updated === null ? 'Unknown' : formatCt(character.updated)}`,
    sourceAge(view, nowMs)];
  const tail = ['', 'What is the next useful step for this character? Base it on the facts above, say Unknown for anything missing, and name the source and age.'];
  const twin = view.characters.filter(person => person.display_name === character.display_name).length > 1;
  return context ? fitPrompt(head, contextSections(context, character.display_name, nowMs, twin), tail) : [...head.map(line => [line].flat().join('')), ...tail].join('\n');
}
