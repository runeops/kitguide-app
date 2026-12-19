import { describe, expect, it, vi } from 'vitest';
const request = vi.hoisted(() => vi.fn());
vi.mock('./api', () => ({ request })); // cooldowns.ts and raidReadiness.ts import it; the builder must never call it
import { CAP_BYTES, LEFT_OUT, contextSections, fitPrompt, type CoachContext } from './coachContext';
import type { CooldownRow, CooldownsView } from './cooldowns';
import type { RaidCharacter, RaidReadinessView } from './raidReadiness';
import source from './coachContext.ts?raw';

// Synthetic: the baseline names and times, noon CT on Mon, Dec 7. Each view's name is a path, which must never reach the prompt.
const NOW = Date.parse('2026-12-07T18:00:00Z');
const row = (character: string, name: string, ready_at: number): CooldownRow => ({ character, name, spell_id: 1, item_id: null, shared_group: null, ready_at, dur: null });
const COOL: CooldownsView = { found: true, name: 'C:\\Waypoint\\inbox\\profession-cooldowns.json', generated_at: '2026-12-07T17:00:00Z', error: '',
  rows: [row('Testa Shaman', 'Salt Shaker', 1796677200), row('Testo Druid', 'Mooncloth', 0), row('Testa Shaman', 'Transmute: Arcanite', 1796664600)] };
const shaman: RaidCharacter = { display_name: 'Testa Shaman', durability_min: { fraction: 0.83, scanned_at: '2026-11-23 02:53 CT' }, bags: { free: 0, total: 68, scanned_at: null },
  attune_guide_steps_raw: { scanned_at: '2026-11-23 03:09 CT', entries: [{ attunement: 'molten-core:core-a', stops: [] }, { attunement: 'onyxias-lair:drakefire-a', stops: ['q6402'] }] }, instance_runs: null };
const druid: RaidCharacter = { display_name: 'Testo Druid', durability_min: { fraction: 0, scanned_at: null }, bags: null, attune_guide_steps_raw: { scanned_at: null, entries: [] }, instance_runs: null };
const RAID: RaidReadinessView = { found: true, name: 'C:\\Waypoint\\inbox\\raid-readiness.json', generated_at: '2026-12-07T15:00:00Z', characters: [shaman, druid], error: '' };
const OFF = { state: 'off' as const, reason: null, source: null, observed_at: null, received_at: null, expires_at: null };
const CTX: CoachContext = { cooldowns: { view: COOL, error: '' }, raid: { view: RAID, error: '' }, sharing: { view: OFF, error: '' },
  addons: [{ id: 'b', name: 'TestBags', version: ' ' }, { id: 'a', name: 'GoldfixMaps', version: '2.1.0' }] };
const build = (context: CoachContext, name = 'Testa Shaman') => contextSections(context, name, NOW).map(s => s.map(line => line.replace(/\u202f/g, ' ')));
const ADDONS = ['Your addons:', '- GoldfixMaps: 2.1.0', '- TestBags: Unknown', 'Source: your collection on this PC.'];
const GUILD = (sharing: string, list = 'Your addon list: 2 addons on this PC') => ['Guild:', `Guild sharing: ${sharing}`, list, 'Source: your guild sharing status and your collection on this PC.'];
const [COOL_SOURCE, RAID_SOURCE] = ['Source: your profession cooldowns file, 1 h old.', 'Source: your raid readiness file, 3 h old.'];
const GONE = (state: string) => [`Source: your profession cooldowns file (${state}), age Unknown.`, `Source: your raid readiness file (${state}), age Unknown.`];
const UNLOADED = 'Source: your collection on this PC (not loaded), age Unknown.';

describe('contextSections', () => {
  it('builds cooldowns, raid readiness, your addons and guild for the chosen character only, in order, each with its source and age', () => {
    expect(build(CTX)).toEqual([['Cooldowns:', '- Transmute: Arcanite: Ready', '- Salt Shaker: ready Mon, Dec 7, 3:00 PM CT', COOL_SOURCE],
      ['Raid readiness:', 'Durability: 83% (saved 2026-11-23 02:53 CT)', 'Bags: 0 of 68 free (save time Unknown)',
        'Attunements: molten-core:core-a, onyxias-lair:drakefire-a (saved 2026-11-23 03:09 CT)', RAID_SOURCE], ADDONS, GUILD('Not shared')]);
    expect(build(CTX, 'Testo Druid').slice(0, 2)).toEqual([['Cooldowns:', '- Mooncloth: Ready', COOL_SOURCE], // a saved 0 stays 0
      ['Raid readiness:', 'Durability: 0% (save time Unknown)', 'Bags: Unknown (not saved)', 'Attunements: none listed (save time Unknown)', RAID_SOURCE]]);
    expect(build({ ...CTX, raid: { view: { ...RAID, characters: [{ ...druid, attune_guide_steps_raw: null }] }, error: '' } }, 'Testo Druid')[1][3]).toBe('Attunements: Unknown (not saved)');
    const text = build(CTX).flat().join('\n');
    expect(text).not.toMatch(/Testo|Mooncloth|\\|C:|Waypoint|inbox|\.json|N\/A|Blizzard|verified|token|<|: $/im);
    expect(request).not.toHaveBeenCalled();
  });
  it('says Unknown with a reason for a file not read, unreadable, missing, empty or without the character; guild off leaves Guild out', () => {
    const cases: [Partial<CoachContext>, string, string[], string[]][] = [
      [{ cooldowns: { view: null, error: '' }, raid: { view: null, error: '' } }, 'Testa Shaman', ["Cooldowns: Unknown (your cooldowns file isn't read yet).", GONE('not read yet')[0]], ["Raid readiness: Unknown (your raid readiness file isn't read yet).", GONE('not read yet')[1]]],
      [{ cooldowns: { view: COOL, error: 'engine stopped at C:\\x' }, raid: { view: { ...RAID, error: 'bad file' }, error: '' } }, 'Testa Shaman',
        ["Cooldowns: Unknown (your cooldowns file couldn't be read).", GONE('unavailable')[0]], ["Raid readiness: Unknown (your raid readiness file couldn't be read).", GONE('unavailable')[1]]],
      [{ cooldowns: { view: { ...COOL, found: false }, error: '' }, raid: { view: { ...RAID, found: false }, error: '' } }, 'Testa Shaman',
        ['Cooldowns: Unknown (there is no cooldowns file yet).', GONE('not found')[0]], ['Raid readiness: Unknown (there is no raid readiness file yet).', GONE('not found')[1]]],
      [{ cooldowns: { view: { ...COOL, rows: [] }, error: '' }, raid: { view: { ...RAID, characters: [], generated_at: '2026-12-07T15:00:00' }, error: '' } }, 'Testa Shaman',
        ['Cooldowns: none listed.', COOL_SOURCE], ['Raid readiness: none listed.', 'Source: your raid readiness file, age Unknown.']],
      [{}, 'Testi Ghost', ["Cooldowns: Unknown (this character isn't in your cooldowns file).", COOL_SOURCE], ["Raid readiness: Unknown (this character isn't in your raid readiness file).", RAID_SOURCE]]];
    for (const [change, name, cooldowns, raid] of cases) expect(build({ ...CTX, ...change }, name).slice(0, 2)).toEqual([cooldowns, raid]);
    // C7b: every section, read or not, ends with its source and an age (an age in words, Unknown, or the Guild line's own age).
    const states: Partial<CoachContext>[] = [...cases.map(c => c[0]), { addons: null }, { sharing: { view: null, error: 'x' } }, { sharing: { view: null, error: '' } }];
    for (const change of states) for (const section of build({ ...CTX, ...change })) {
      expect(section.at(-1)).toMatch(/^Source: your [^]*(\d+ h old|age Unknown)[^]*\.$|^Source: your guild sharing status and your collection on this PC\.$|^Source: your collection on this PC\.$/);
    }
    const guildGone = (sharing: string, list: string, collection: string) => ['Guild:', `Guild sharing: ${sharing}`, list,
      `Source: your guild sharing status (unavailable), age Unknown, and ${collection}.`];
    expect(build({ ...CTX, addons: null, sharing: { view: OFF, error: 'gone' } }).slice(2)).toEqual([["Your addons: Unknown (your collection isn't loaded).", UNLOADED],
      guildGone("Unknown (your guild sharing status couldn't be read)", "Your addon list: Unknown (your collection isn't loaded)", UNLOADED.slice(8, -1))]);
    expect(build({ ...CTX, addons: [], sharing: { view: null, error: '' } }).slice(2)).toEqual([['Your addons: none in your collection.', 'Source: your collection on this PC.'],
      guildGone('Unknown (sharing status not loaded)', 'Your addon list: 0 addons on this PC', 'your collection on this PC')]);
    expect(build({ ...CTX, addons: null })[3]).toEqual(GUILD('Not shared', "Your addon list: Unknown (your collection isn't loaded)").map(line =>
      line.replace('your collection on this PC.', UNLOADED.slice(8))));
    expect(build({ ...CTX, addons: CTX.addons!.slice(1), sharing: { view: { ...OFF, state: 'sharing', observed_at: '2026-12-07T15:00:00Z' }, error: '' } })[3])
      .toEqual(GUILD('Shared · 3 h old · fresh', 'Your addon list: 1 addon on this PC'));
    expect(build({ ...CTX, sharing: null }).map(s => s[0])).toEqual(['Cooldowns:', 'Raid readiness:', 'Your addons:']);
  });
});
describe('fitPrompt (16 KB cap)', () => {
  const bytes = (text: string) => new TextEncoder().encode(text).length;
  const head = ['Character: Testi Ghøst', 'Source: your profession skills file, 3 h old.'], tail = ['', 'What next?'];
  const [cool, addons, guild] = [['Cooldowns:', 'a'], ['Your addons:', 'c'], ['Guild:', 'g'.repeat(200)]];
  const raidOf = (size: number) => ['Raid readiness:', 'ø'.repeat(Math.floor(size / 2)) + 'e'.repeat(size % 2)]; // ø is 2 bytes, 1 character
  const join = (sections: string[][], note: boolean) => [...head, ...sections.flatMap(s => ['', ...s]), ...(note ? ['', LEFT_OUT] : []), ...tail].join('\n');
  it('keeps a prompt of exactly 16384 UTF-8 bytes, and over it drops whole sections from the end with one note line, never a slice 1 line', () => {
    const size = CAP_BYTES - bytes(join([cool, raidOf(0), addons, guild], false));
    const exact = fitPrompt(head, [cool, raidOf(size), addons, guild], tail);
    expect([exact, bytes(exact), exact.length < CAP_BYTES]).toEqual([join([cool, raidOf(size), addons, guild], false), CAP_BYTES, true]);
    expect(fitPrompt(head, [cool, raidOf(size + 1), addons, guild], tail)).toBe(join([cool, raidOf(size + 1), addons], true)); // Guild first
    // Dropping Guild frees 209 bytes and the note costs 60: 160 over still needs Your addons (16 more) dropped, not Raid readiness.
    expect(fitPrompt(head, [cool, raidOf(size + 160), addons, guild], tail)).toBe(join([cool, raidOf(size + 160)], true)); // then Your addons
    expect(fitPrompt(head, [cool, raidOf(CAP_BYTES), addons, guild], tail)).toBe(join([cool], true)); // then Raid readiness
    const rest = ['', '', LEFT_OUT, ...tail].join('\n'), full = 'x'.repeat(CAP_BYTES - bytes(rest)); // with the note and no section: exactly 16384
    expect(fitPrompt([full], [['Cooldowns:', 'a'.repeat(100)], addons], tail)).toBe(full + rest); // then Cooldowns, slice 1 lines whole
    expect(LEFT_OUT).toBe('Some context was left out to keep this prompt under 16 KB.');
  });
  it('last resort: slice 1 lines alone over 16 KB are cut at a UTF-8 character boundary, keeping the note and the closing question', () => {
    const rest = ['', '', LEFT_OUT, ...tail].join('\n');
    for (const shift of Array.from({ length: 9 }, (_, i) => 'e'.repeat(i))) { // every alignment of the 9-byte ø€😀 run against the cut
      const long = [head[0], `Professions: ${shift}${'ø€😀'.repeat(2000)}`], text = fitPrompt(long, [cool, addons, guild], tail);
      const valid = new TextDecoder('utf-8', { fatal: true }).decode(new TextEncoder().encode(text));
      expect([valid === text, text.includes('�'), text.endsWith(rest), long.join('\n').startsWith(text.slice(0, -rest.length))]).toEqual([true, false, true, true]);
      expect(bytes(text)).toBeLessThanOrEqual(CAP_BYTES); expect(bytes(text)).toBeGreaterThan(CAP_BYTES - 4);
    }
  });
  it('is pure: no api import, no clock, no DOM, no storage, no colour literal', () => {
    expect(source).not.toMatch(/from '\.\/api'|Date\.now|new Date|document|window|navigator|clipboard|localStorage|fetch\(|invoke|#[0-9a-f]{3,8}\b|\b(rgba?|hsla?)\(/i);
    expect(source).toContain("import type { GuildSharing } from './GuildSharingStatus';");
  });
});
