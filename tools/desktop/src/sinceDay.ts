import type { SkillDay } from './skills';

// Pure helper for the "Since your previous saved day" section of the Alt roster. Nothing here reads a file or a clock.

export type SinceDay = {
  from: string; to: string;
  gold: { kind: 'unknown'; date: string } | { kind: 'known'; from: number; to: number };
  skills: { kind: 'unknown'; date: string } | { kind: 'known'; changes: { name: string; from: number; to: number }[] };
};

// The two newest saved days by date (ISO text, so string order is date order; the input order does not matter), or
// null when fewer than two are saved. They need not be adjacent calendar days. Nothing is computed across a null:
// gold or skills is Unknown for the first day (newer first) that did not save it. A skill change is a name saved on
// both days whose skill_last differs, in the newer day's saved order; skill_first is not used.
export function sinceDay(history: SkillDay[] | null): SinceDay | null {
  const days = [...(history ?? [])].sort((a, b) => (a.date < b.date ? -1 : a.date > b.date ? 1 : 0));
  if (days.length < 2) return null;
  const [older, newer] = days.slice(-2);
  const goldGap = [newer, older].find(day => day.gold_copper === null);
  const skillGap = [newer, older].find(day => day.skills === null);
  const before = new Map((older.skills ?? []).map(skill => [skill.name, skill.skill_last]));
  return {
    from: older.date, to: newer.date,
    gold: goldGap ? { kind: 'unknown', date: goldGap.date } : { kind: 'known', from: older.gold_copper!, to: newer.gold_copper! },
    skills: skillGap ? { kind: 'unknown', date: skillGap.date } : { kind: 'known', changes: newer.skills!
      .filter(skill => before.has(skill.name) && before.get(skill.name) !== skill.skill_last)
      .map(skill => ({ name: skill.name, from: before.get(skill.name)!, to: skill.skill_last })) },
  };
}

// "255 to 300, up 45", "300 to 255, down 45", "0g 0s 0c to 0g 0s 0c, no change": the change is a word plus the
// whole-number difference, never a colour or a sign alone.
export function changeText(from: number, to: number, show: (value: number) => string = String) {
  const change = to > from ? `up ${show(to - from)}` : to < from ? `down ${show(from - to)}` : 'no change';
  return `${show(from)} to ${show(to)}, ${change}`;
}
