import type { Profession, SkillDay } from './skills';

// Pure helpers for the Alt roster (and the next slices that show gold). Nothing here reads a file or a clock.

// Gold is always shown in all three parts, "<gold>g <silver>s <copper>c": 100 copper is 1 silver and 10000 copper is
// 1 gold, so 0 is "0g 0s 0c" and 15000 is "1g 50s 0c". The engine only passes whole numbers from 0 to 2**53-1, where
// Math.floor and % are exact, so no fraction or exponent can appear.
export const formatGold = (copper: number) =>
  `${Math.floor(copper / 10000)}g ${Math.floor((copper % 10000) / 100)}s ${copper % 100}c`;

// The roster page's short form: only the non-zero parts of formatGold, in order ("165g", "1g 50s", "1s 50c", "99c"), and
// "0g" when all three are zero, so a saved 0 is still a value. Same integer arithmetic as formatGold.
export function formatGoldShort(copper: number) {
  const parts = [[Math.floor(copper / 10000), 'g'], [Math.floor((copper % 10000) / 100), 's'], [copper % 100, 'c']] as const;
  return parts.filter(([value]) => value !== 0).map(([value, unit]) => `${value}${unit}`).join(' ') || '0g';
}

// The newest saved day that has a gold value, with its date; null when no day has one (shown as Unknown). A saved 0
// is a value. Dates are ISO text, so string order is date order; the input order does not matter.
export function latestGold(history: SkillDay[] | null): { copper: number; date: string } | null {
  let newest: { copper: number; date: string } | null = null;
  for (const day of history ?? []) {
    if (day.gold_copper !== null && (newest === null || day.date > newest.date)) newest = { copper: day.gold_copper, date: day.date };
  }
  return newest;
}

// "Leatherworking 300/300"; the max is left out when it was not saved ("Tailoring 150"), never shown as 0.
export const professionText = (item: Profession) => (item.max === null ? `${item.name} ${item.skill}` : `${item.name} ${item.skill}/${item.max}`);
