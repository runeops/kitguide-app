import type { SkillsCharacter, SkillsView } from './skills';
import { ageLabel } from './age';
import { prepareTodayTurn, type CoachContext } from './coachPack';

// The coach prompt for one character, built only from that character's facts in the profession skills file. Pure: the
// caller passes now; nothing here reads a clock or the page, or copies anything. A missing value is the word Unknown, never
// 0 or blank, and the source line carries the file's age. Names and values go in as saved (the engine already rejects
// control characters, so a name cannot add a line); no other character, file name or path is included. With a context
// (slice 2a), its sections go after the Source line under the 16 KB cap (coachContext.ts); without one the text is unchanged.
// The text is the prepared turn's copy_text (coachPack.ts), the same turn In-App Chat sends, so the two cannot drift.
export const sourceAge = (view: SkillsView, nowMs: number) => `Source: your profession skills file, ${ageLabel(view.generated_at, nowMs)}.`;

export function coachPrompt(view: SkillsView, character: SkillsCharacter, nowMs: number, context?: CoachContext): string {
  return prepareTodayTurn(view, character, nowMs, context).copy_text;
}
