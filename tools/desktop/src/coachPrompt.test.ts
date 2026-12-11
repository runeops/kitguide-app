import { describe, expect, it, vi } from 'vitest';
const request = vi.hoisted(() => vi.fn());
vi.mock('./api', () => ({ request })); // cooldowns.ts (formatCt) imports it; the builder must never call it
import { coachPrompt, sourceAge } from './coachPrompt';
import type { SkillsCharacter, SkillsView } from './skills';
import source from './coachPrompt.ts?raw';

// Synthetic characters, the alt-roster fixture's shapes. Times print in CT with a plain or narrow space before PM.
const shaman: SkillsCharacter = { display_name: 'Testa Shaman', updated: 1796600000, professions: [{ name: 'Leatherworking', skill: 300, max: 300 },
  { name: 'Skinning', skill: 280, max: 300 }], history: [{ date: '2026-12-04', gold_copper: 1650000, skills: null }, { date: '2026-12-05', gold_copper: null, skills: null }] };
const ghost: SkillsCharacter = { display_name: 'Testi Ghøst', updated: null, professions: null, history: null };
const druid: SkillsCharacter = { display_name: 'Testo Druid', updated: 1796500000, professions: [{ name: 'Tailoring', skill: 150, max: null }],
  history: [{ date: '2026-12-06', gold_copper: 0, skills: null }] };
const view = (generated_at: string | undefined): SkillsView =>
  ({ found: true, name: 'C:\\Waypoint\\inbox\\profession-skills.json', generated_at: generated_at as string, characters: [druid, shaman, ghost], error: '' });
const NOW = Date.parse('2026-12-07T18:00:00Z');
const build = (person: SkillsCharacter, v = view('2026-12-07T15:00:00Z')) => coachPrompt(v, person, NOW).replace(/\u202f/g, ' ');
const prompt = (facts: string[]) => ['You are a coach for World of Warcraft: Forever. Give advice only: suggest what I could do next, and never automate gameplay '
  + 'or act in the game for me.', '', ...facts, 'Source: your profession skills file, 3 h old.', '',
  'What is the next useful step for this character? Base it on the facts above, say Unknown for anything missing, and name the source and age.'].join('\n');
const UNKNOWN = ['Character: Testi Ghøst', 'Professions: Unknown', 'Gold: Unknown', 'Last saved: Unknown'];

describe('coachPrompt', () => {
  it('builds the exact prompt: full data, Unknown for null or empty values, a saved 0 as 0g and no missing max', () => {
    expect(build(shaman)).toBe(prompt(['Character: Testa Shaman', 'Professions: Leatherworking 300/300, Skinning 280/300', 'Gold: 165g (2026-12-04)', 'Last saved: Sun, Dec 6, 5:33 PM CT']));
    expect(build(ghost)).toBe(prompt(UNKNOWN));
    expect(build({ ...ghost, professions: [], history: [{ date: '2026-12-06', gold_copper: null, skills: null }] })).toBe(prompt(UNKNOWN));
    expect(build(druid)).toBe(prompt(['Character: Testo Druid', 'Professions: Tailoring 150', 'Gold: 0g (2026-12-06)', 'Last saved: Sat, Dec 5, 1:46 PM CT']));
  });
  it('says age Unknown for a zone-less, empty or missing generated_at', () => {
    for (const at of ['2026-12-07T15:00:00', '', undefined])
      expect([build(druid, view(at)).split('\n')[6], sourceAge(view(at), NOW)]).toEqual(Array(2).fill('Source: your profession skills file, age Unknown.'));
    expect(sourceAge(view('2026-12-07T15:00:00Z'), NOW)).toBe('Source: your profession skills file, 3 h old.');
  });
  it('carries only the chosen character, no path, no 0, blank or N/A, and stays far under 16 KB', () => {
    for (const [person, others] of [[shaman, ['Testo', 'Ghøst']], [ghost, ['Testo', 'Shaman']], [druid, ['Shaman', 'Ghøst']]] as const) { const text = build(person);
      for (const other of others) expect(text).not.toContain(other);
      expect(text).not.toMatch(/\\|C:|inbox|\.json|Waypoint|N\/A|guild|Blizzard|verified|token|: 0?$|: Unknown \(/im);
      expect([text.split('\n').length, text.endsWith('\n')]).toEqual([9, false]); }
    expect([new TextEncoder().encode(build(shaman)).length < 2048, request.mock.calls]).toEqual([true, []]);
  });
  it('is pure: no api import, no clock, no DOM, no clipboard, no colour literal', () => {
    expect(source).not.toMatch(/from '\.\/api'|Date\.now|new Date|document|window|navigator|clipboard|localStorage|fetch\(|invoke|#[0-9a-f]{3,8}\b|\b(rgba?|hsla?)\(/i);
    expect([...source.matchAll(/^import .* from '([^']+)';$/gm)].map(m => m[1])).toEqual(['./skills', './roster', './cooldowns', './age']);
    expect(source).toContain("import type { SkillsCharacter, SkillsView } from './skills';");
  });
});
