import { request } from './api';

// The skills view as the engine returns it (tools/skills_exchange.py), characters in file order. Null means not
// saved (unknown), never 0. skill_first and skill_last are a day's first and last skill as saved: a history row has
// no max. updated is a unix epoch in seconds; date is the player's local calendar day as saved.
export type Profession = { name: string; skill: number; max: number | null };
export type DaySkill = { name: string; skill_first: number; skill_last: number };
// gold_copper is the day's gold in copper as saved (an integer the engine checked), null when not saved: never 0 for
// unknown. The Skills section ignores it; the Alt roster shows the newest saved value.
export type SkillDay = { date: string; gold_copper: number | null; skills: DaySkill[] | null };
export type SkillsCharacter = { display_name: string; updated: number | null; professions: Profession[] | null; history: SkillDay[] | null };
export type SkillsView = { found: boolean; name: string; generated_at: string; characters: SkillsCharacter[]; error: string };

export const loadSkills = () => request<SkillsView>('skills_view');

export const HISTORY_DAYS = 30;
export type HistoryRow = { key: string; date: string; name: string; first: number; last: number };

// Newest day first, the newest 30 days only, then days with no saved skills left out (the window is taken first, so a
// null day never pulls an older day in); hidden counts every older day in the file, null skills or not, and is 0 only
// when no day at all has saved skills (that shows as no history saved). First and last are passed through as saved:
// nothing is computed from them or from a max. Dates are ISO text, so string order is date order.
export function historyRows(history: SkillDay[] | null): { rows: HistoryRow[]; hidden: number } {
  const days = [...(history ?? [])].sort((a, b) => (a.date < b.date ? 1 : a.date > b.date ? -1 : 0));
  const shown = days.slice(0, HISTORY_DAYS).filter(day => day.skills !== null);
  const hidden = days.some(day => day.skills !== null) ? days.slice(HISTORY_DAYS).length : 0;
  return { hidden, rows: shown.flatMap(day => (day.skills ?? []).map(skill =>
    ({ key: `${day.date}|${skill.name}`, date: day.date, name: skill.name, first: skill.skill_first, last: skill.skill_last }))) };
}
