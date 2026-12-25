import { describe, expect, it, vi } from 'vitest';
const request = vi.hoisted(() => vi.fn());
vi.mock('./api', () => ({ request })); // cooldowns.ts (formatCt) imports it; the builder must never call it
import { coachPrompt, sourceAge } from './coachPrompt';
import { CAP_BYTES, LEFT_OUT, type CoachContext } from './coachContext';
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
    expect([...source.matchAll(/^import .* from '([^']+)';$/gm)].map(m => m[1])).toEqual(['./skills', './roster', './cooldowns', './age', './coachContext']);
    expect(source).toContain("import type { SkillsCharacter, SkillsView } from './skills';");
  });
  // C1: the context sections sit between the skills Source line and the blank line before the closing question.
  const none = { view: null, error: null }, slice1 = () => build(shaman).split('\n');
  const context: CoachContext = { cooldowns: none, raid: { view: null, error: 'x' }, addons: null, sharing: none, guild: true };
  const withContext = (person: SkillsCharacter, change: Partial<CoachContext> = {}, v = view('2026-12-07T15:00:00Z')) =>
    coachPrompt(v, person, NOW, { ...context, ...change }).replace(/\u202f/g, ' ').split('\n');
  it('C1: with no context is exactly the slice 1 text; with context the sections go after Source in order and the closing question stays last', () => {
    expect(coachPrompt(view('2026-12-07T15:00:00Z'), shaman, NOW, undefined).replace(/\u202f/g, ' ')).toBe(build(shaman));
    expect(withContext(shaman)).toEqual([...slice1().slice(0, 7),
      '', "Cooldowns: Unknown (your cooldowns file isn't read yet).", 'Source: your profession cooldowns file (not read yet), age Unknown.',
      '', "Raid readiness: Unknown (your raid readiness file couldn't be read).", 'Source: your raid readiness file (unavailable), age Unknown.',
      '', "Your addons: Unknown (your collection isn't loaded).", 'Source: your collection on this PC (not loaded), age Unknown.', '', 'Guild:',
      'Guild sharing: Unknown (sharing status not loaded)', "Your addon list: Unknown (your collection isn't loaded)",
      'Source: your guild sharing status (not read yet), age Unknown, and your collection on this PC (not loaded), age Unknown.', ...slice1().slice(7)]);
    expect(withContext(shaman, { guild: false }).slice(-3)).toEqual(['Source: your collection on this PC (not loaded), age Unknown.', ...slice1().slice(7)]);
  });
  it('T10 F6/C23: a display name saved twice in the skills file makes both file sections Unknown (more than one character has this name)', () => {
    const cooldowns = { view: { found: true, name: 'c.json', generated_at: '2026-12-07T17:00:00Z', error: '', rows: [{ character: 'Testa Shaman', name: 'Salt Shaker',
      spell_id: 1, item_id: null, shared_group: null, ready_at: 0, dur: null }] }, error: null };
    const raid = { view: { found: true, name: 'r.json', generated_at: '2026-12-07T15:00:00Z', error: '', characters: [{ display_name: 'Testa Shaman',
      durability_min: { fraction: 0.5, scanned_at: null }, bags: null, attune_guide_steps_raw: null, instance_runs: null }] }, error: null };
    const twins = { ...view('2026-12-07T15:00:00Z'), characters: [shaman, druid, { ...ghost, display_name: 'Testa Shaman' }] };
    for (const person of [shaman, twins.characters[2]]) expect(withContext(person, { cooldowns, raid }, twins).slice(8, 14)).toEqual([
      'Cooldowns: Unknown (more than one character has this name).', 'Source: your profession cooldowns file, 1 h old.', '',
      'Raid readiness: Unknown (more than one character has this name).', 'Source: your raid readiness file, 3 h old.', '']);
    expect(withContext(shaman, { cooldowns, raid }).slice(8, 14)).toEqual(['Cooldowns:', '- Salt Shaker: Ready (save time Unknown)', 'Source: your profession cooldowns file, 1 h old.', '',
      'Raid readiness:', 'Durability: 50% (save time Unknown)']);
  });
  it('C6/C22: the whole prompt stays within 16 KB: sections drop first, then the slice 1 lines are cut, keeping the Source line, note and question', () => {
    const big = Array.from({ length: 900 }, (_, i) => ({ id: `${i}`, name: `Goldfix Addon ${i}`, version: '1.0.0' })); // about 20 KB of addon lines
    const capped = withContext(shaman, { addons: big });
    expect([capped.slice(-3), capped.includes('Your addons:'), capped.includes('Guild:'), capped.slice(0, 7)]).toEqual([[LEFT_OUT, ...slice1().slice(7)], false, false, slice1().slice(0, 7)]);
    expect(new TextEncoder().encode(capped.join('\n')).length).toBeLessThanOrEqual(CAP_BYTES);
    const many = { ...shaman, professions: Array.from({ length: 300 }, (_, i) => ({ name: `Testcraft, ${'Ø'.repeat(30)}, ${i}`, skill: 280, max: 300 })) }; // about 22 KB of slice 1
    const cut = withContext(many), n = cut[3].split(' 280/300').length - 1; // names hold ", ": the cut is still after a whole entry
    expect([new TextEncoder().encode(cut.join('\n')).length <= CAP_BYTES, cut.slice(0, 3), cut.slice(-5), cut[3], n > 100])
      .toEqual([true, slice1().slice(0, 3), [slice1()[6], '', LEFT_OUT, ...slice1().slice(7)], `Professions: ${many.professions.slice(0, n).map(p => `${p.name} 280/300`).join(', ')}`, true]);
  });
});
