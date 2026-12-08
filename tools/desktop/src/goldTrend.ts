import type { SkillDay } from './skills';

// Pure helper for the "Gold trend" section of the Alt roster. Nothing here reads a file or a clock.

export type GoldChange = { kind: 'first' } | { kind: 'same' } | { kind: 'up' | 'down'; copper: number };
export type GoldRow = { date: string; copper: number; change: GoldChange };

// Only days that saved gold count (a saved 0 is a value; a null day is neither a row nor hidden). Newest first by
// date (ISO text, so string order is date order; the input order does not matter and the input is not changed). Each
// row's change is against the next older day with gold, shown or hidden; the oldest one is the first saved day.
// hidden is the exact number of days with gold older than the rows shown. Dates are never parsed.
export function goldTrend(history: SkillDay[] | null, shown = 14): { rows: GoldRow[]; hidden: number } {
  const days = (history ?? []).flatMap(day => (day.gold_copper === null ? [] : [{ date: day.date, copper: day.gold_copper }]))
    .sort((a, b) => (a.date < b.date ? 1 : a.date > b.date ? -1 : 0));
  const rows = days.slice(0, Math.max(0, shown)).map((day, index): GoldRow => {
    const older = days[index + 1];
    const change: GoldChange = older === undefined ? { kind: 'first' } : day.copper === older.copper ? { kind: 'same' }
      : day.copper > older.copper ? { kind: 'up', copper: day.copper - older.copper } : { kind: 'down', copper: older.copper - day.copper };
    return { ...day, change };
  });
  return { rows, hidden: days.length - rows.length };
}
