import { describe, expect, it } from 'vitest';
import { ageLabel } from './age';
const MADE = '2026-12-07T17:00:00Z';
const at = (seconds: number) => Date.parse(MADE) + seconds * 1000;
describe('ageLabel', () => {
  it('uses the COPY age wording at every boundary', () => {
    for (const [seconds, label] of [[0, 'just now'], [59, 'just now'], [60, '1 min old'], [720, '12 min old'], [3599, '59 min old'],
      [3600, '1 h old'], [10800, '3 h old'], [86399, '23 h old'], [86400, '1 day old'], [172799, '1 day old'],
      [172800, '2 days old'], [86400 * 400, '400 days old']] as const) expect(ageLabel(MADE, at(seconds))).toBe(label);
  });
  it('reads up to 5 minutes ahead as just now, and further ahead, empty, missing or unparseable as age Unknown', () => {
    expect([ageLabel(MADE, at(-300)), ageLabel(MADE, at(-301)), ageLabel(MADE, at(-86400))]).toEqual(['just now', 'age Unknown', 'age Unknown']);
    for (const value of [undefined, '', ' ', 'soon', '1', 'Dec 7, 2026', '2026-12-07', '2026-12-07T17:00:00', '2026-13-40T17:00:00Z', 7 as unknown as string])
      expect(ageLabel(value, at(60))).toBe('age Unknown');
    expect(ageLabel(MADE, Number.NaN)).toBe('age Unknown');
  });
  it('accepts an explicit offset and fractional seconds', () =>
    expect([ageLabel('2026-12-07T11:00:00-06:00', at(7200)), ageLabel('2026-12-07T17:00:00.500Z', at(61))]).toEqual(['2 h old', '1 min old']));
});
