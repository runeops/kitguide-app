import { describe, expect, it, vi } from 'vitest';
const request = vi.hoisted(() => vi.fn());
vi.mock('./api', () => ({ request })); // cooldowns.ts and raidReadiness.ts import it; the builder must never call it
import { CAP_BYTES, LEFT_OUT, contextSections, failedReads, fitPrompt, type CoachContext, type Read } from './coachContext';
import type { CooldownRow, CooldownsView } from './cooldowns';
import type { RaidCharacter, RaidReadinessView } from './raidReadiness';
import type { GuildSharing } from './GuildSharingStatus';
import source from './coachContext.ts?raw';

// Synthetic: the baseline names and times, noon CT on Mon, Dec 7. Each view's name is a path, which must never reach the prompt.
const NOW = Date.parse('2026-12-07T18:00:00Z');
const row = (character: string, name: string, ready_at: number, scanned_at?: string | null): CooldownRow =>
  ({ character, name, spell_id: 1, item_id: null, shared_group: null, ready_at, dur: null, ...(scanned_at === undefined ? {} : { scanned_at }) });
const COOL: CooldownsView = { found: true, name: 'C:\\Waypoint\\inbox\\profession-cooldowns.json', generated_at: '2026-12-07T17:00:00Z', error: '',
  rows: [row('Testa Shaman', 'Salt Shaker', 1796677200, '2026-12-07 10:40 CT'), row('Testo Druid', 'Mooncloth', 0, null), row('Testa Shaman', 'Transmute: Arcanite', 1796664600, '2026-12-07 08:30 CT')] };
const shaman: RaidCharacter = { display_name: 'Testa Shaman', durability_min: { fraction: 0.83, scanned_at: '2026-11-23 02:53 CT' }, bags: { free: 0, total: 68, scanned_at: null },
  attune_guide_steps_raw: { scanned_at: '2026-11-23 03:09 CT', entries: [{ attunement: 'molten-core:core-a', stops: [] }, { attunement: 'onyxias-lair:drakefire-a', stops: ['q6402'] }] },
  instance_runs: { scanned_at: null, runs: [{ name: 'Testrun Keep', entered: 1796600000, left: null, level: null, xp: null }] } }; // instance_runs never goes in
const druid: RaidCharacter = { display_name: 'Testo Druid', durability_min: { fraction: 0, scanned_at: null }, bags: null, attune_guide_steps_raw: { scanned_at: null, entries: [] }, instance_runs: null };
const RAID: RaidReadinessView = { found: true, name: 'C:\\Waypoint\\inbox\\raid-readiness.json', generated_at: '2026-12-07T15:00:00Z', characters: [shaman, druid], error: '' };
const SHARE = (state: string, observed_at: string | null = null, reason: string | null = null) =>
  ({ state, reason, source: null, observed_at, received_at: null, expires_at: null }) as GuildSharing;
const ok = <T,>(view: T): Read<T> => ({ view, error: null });
const CTX: CoachContext = { cooldowns: ok(COOL), raid: ok(RAID), sharing: ok(SHARE('off')), guild: true,
  addons: [{ id: 'b', name: 'TestBags', version: ' ' }, { id: 'a', name: 'GoldfixMaps', version: '2.1.0' }] };
const build = (change: Partial<CoachContext> = {}, name = 'Testa Shaman', twin = false) =>
  contextSections({ ...CTX, ...change }, name, NOW, twin).map(section => section.map(line => line.replace(/\u202f/g, ' ')));
const [COOL_SOURCE, RAID_SOURCE] = ['Source: your profession cooldowns file, 1 h old.', 'Source: your raid readiness file, 3 h old.'];
const GONE = (note: string) => [`Source: your profession cooldowns file (${note}), age Unknown.`, `Source: your raid readiness file (${note}), age Unknown.`];
const UNKNOWN = (reason: (file: string) => string, sources: string[]) =>
  [[`Cooldowns: Unknown (${reason('cooldowns')}).`, sources[0]], [`Raid readiness: Unknown (${reason('raid readiness')}).`, sources[1]]];
const COLLECTION = 'your collection on this PC, age Unknown';
const GUILD = (sharing: string, status: string, list = 'Your addon list: 2 addons on this PC', collection = COLLECTION) =>
  ['Guild:', `Guild sharing: ${sharing}`, list, `Source: your guild sharing status${status}, and ${collection}.`];
const UNREAD_GUILD = "Unknown (your guild sharing status couldn't be read)";
const NAMED = ['off', 'not_paired', 'no_consent', 'ready', 'waiting', 'kept_newer', 'signed_out'];

// Every state of every source (matrix F1-F8, A1-A3, G1-G7), for the sweeps of C14, C15, C17, C18 and C19.
const SWEEP: Partial<CoachContext>[] = [{}, { cooldowns: { view: COOL, error: 'gone' }, raid: { view: null, error: '' } },
  { cooldowns: ok({ ...COOL, error: 'bad' }), raid: ok({ ...RAID, found: false, error: 'bad' }) }, { cooldowns: { view: null, error: null }, raid: { view: null, error: null } },
  { cooldowns: ok({ ...COOL, found: false }), raid: ok({ ...RAID, found: false }) }, { cooldowns: ok({ ...COOL, rows: [] }), raid: ok({ ...RAID, characters: [] }) },
  { cooldowns: ok({ ...COOL, generated_at: '2026-11-28T17:00:00Z' }), raid: ok({ ...RAID, generated_at: '2026-12-07T18:06:00Z' }) },
  { addons: null }, { addons: [] }, { sharing: { view: SHARE('sharing'), error: 'gone' } }, { sharing: { view: null, error: '' } }, { sharing: { view: null, error: null } },
  ...[...NAMED, 'error', 'paused'].map(state => ({ sharing: ok(SHARE(state, null, 'state_busy')) })),
  ...[null, 'not a time', '2026-12-07T15:00:00Z', '2026-12-05T15:00:00Z', '2026-12-07T19:00:00Z'].map(at => ({ sharing: ok(SHARE('sharing', at)) }))];
const everyState = () => SWEEP.flatMap(change => ['Testa Shaman', 'Testo Druid', 'Testi Ghost'].flatMap(name =>
  [false, true].map(twin => ({ change, sections: build(change, name, twin) }))));

describe('contextSections: cooldowns and raid readiness (F1-F8, C15)', () => {
  it('T1 F7: the chosen character only, soonest first, a saved 0 as 0, Polestar to-do label, no instance runs, each with its source and age', () => {
    expect(build().slice(0, 2)).toEqual([['Cooldowns:', '- Transmute: Arcanite: Ready (saved 2026-12-07 08:30 CT)', '- Salt Shaker: ready Mon, Dec 7, 3:00 PM CT (saved 2026-12-07 10:40 CT)', COOL_SOURCE],
      ['Raid readiness:', 'Durability: 83% (saved 2026-11-23 02:53 CT)', 'Bags: 0 of 68 free (save time Unknown)',
        'Attunement to-do (Polestar, unverified): molten-core:core-a, onyxias-lair:drakefire-a (saved 2026-11-23 03:09 CT)', RAID_SOURCE]]);
    expect(build({}, 'Testo Druid').slice(0, 2)).toEqual([['Cooldowns:', '- Mooncloth: Ready (save time Unknown)', COOL_SOURCE], ['Raid readiness:', 'Durability: 0% (save time Unknown)',
      'Bags: Unknown (not saved)', 'Attunement to-do (Polestar, unverified): none listed (save time Unknown)', RAID_SOURCE]]);
    expect(build({ raid: ok({ ...RAID, characters: [{ ...druid, attune_guide_steps_raw: null }] }) }, 'Testo Druid')[1][3])
      .toBe('Attunement to-do (Polestar, unverified): Unknown (not saved)');
    expect(build().flat().join('\n')).not.toMatch(/Testo|Mooncloth|Testrun|\\|C:|Waypoint|inbox|\.json|N\/A|Blizzard|verified\b(?!\))|token|<|: $/im);
    expect(request).not.toHaveBeenCalled();
  });
  it('T1 F1-F5: rejected (empty message or an earlier view), view error, not read, not found and nothing saved each say Unknown with a reason', () => {
    const cases: [Partial<CoachContext>, string, string[][]][] = [
      [SWEEP[1], 'Testa Shaman', UNKNOWN(x => `your ${x} file couldn't be read`, GONE('unavailable'))],
      [SWEEP[2], 'Testa Shaman', UNKNOWN(x => `your ${x} file couldn't be read`, GONE('unavailable'))],
      [SWEEP[3], 'Testa Shaman', UNKNOWN(x => `your ${x} file isn't read yet`, GONE('not read yet'))],
      [SWEEP[4], 'Testa Shaman', UNKNOWN(x => `there is no ${x} file yet`, GONE('not found'))],
      [SWEEP[5], 'Testa Shaman', UNKNOWN(x => `your ${x} file has nothing saved for this character`, [COOL_SOURCE, RAID_SOURCE])],
      [{}, 'Testi Ghost', UNKNOWN(x => `your ${x} file has nothing saved for this character`, [COOL_SOURCE, RAID_SOURCE])],
      [{ cooldowns: ok({ ...COOL, rows: COOL.rows.slice(1, 2) }), raid: ok({ ...RAID, characters: [{ ...shaman, durability_min: null, bags: null, attune_guide_steps_raw: null }] }) },
        'Testa Shaman', UNKNOWN(x => `your ${x} file has nothing saved for this character`, [COOL_SOURCE, RAID_SOURCE])]];
    for (const [change, name, expected] of cases) expect(build(change, name).slice(0, 2)).toEqual(expected);
    // C15: no state of any source says a file section is an empty list.
    for (const { sections } of everyState()) expect(sections.flat().filter(line => /^(Cooldowns|Raid readiness): none/.test(line))).toEqual([]);
  });
  it('F9: each cooldown line shows its own save time, so a 7-day-old fact in a 1 h old file is not shown as fresh', () => {
    const week = '2026-11-30 11:00 CT', bad = { ...row('Testa Shaman', 'Odd', 0), scanned_at: 1796600000 } as unknown as CooldownRow;
    expect(build({ cooldowns: ok({ ...COOL, rows: [row('Testa Shaman', 'Salt Shaker', 0, week), row('Testa Shaman', 'Mooncloth', 1796677200, week)] }) })[0])
      .toEqual(['Cooldowns:', `- Salt Shaker: Ready (saved ${week})`, `- Mooncloth: ready Mon, Dec 7, 3:00 PM CT (saved ${week})`, COOL_SOURCE]);
    const unknown = [row('Testa Shaman', 'A', 0, null), row('Testa Shaman', 'B', 0), row('Testa Shaman', 'C', 0, ''), row('Testa Shaman', 'D', 0, ' '), bad];
    expect(build({ cooldowns: ok({ ...COOL, rows: unknown }) })[0].slice(1, -1)).toEqual(['A', 'B', 'C', 'D', 'Odd'].map(n => `- ${n}: Ready (save time Unknown)`));
    // Equal sort keys keep the file order, and each line keeps its own row's time (all these rows share spell_id 1).
    const twins = [row('Testa Shaman', 'Same', 0, '2026-12-01 01:00 CT'), row('Testa Shaman', 'Same', 0, '2026-12-02 02:00 CT'), row('Testa Shaman', 'Early', 0, '2026-12-03 03:00 CT')];
    expect(build({ cooldowns: ok({ ...COOL, rows: twins }) })[0].slice(1, -1)).toEqual(['- Early: Ready (saved 2026-12-03 03:00 CT)',
      '- Same: Ready (saved 2026-12-01 01:00 CT)', '- Same: Ready (saved 2026-12-02 02:00 CT)']);
  });
  it('T1 F8: an old file shows its real age; a generated_at over 5 minutes ahead is age Unknown', () => {
    expect(build(SWEEP[6]).map(section => section.at(-1)).slice(0, 2)).toEqual(['Source: your profession cooldowns file, 9 days old.', 'Source: your raid readiness file, age Unknown.']);
  });
});

describe('contextSections: your addons and guild (A1-A3, G1-G7, C16)', () => {
  it('T2: collection not loaded, empty, or listed with Unknown (no version saved), always with source and age Unknown', () => {
    expect(build({ addons: null })[2]).toEqual(["Your addons: Unknown (your collection isn't loaded).", 'Source: your collection on this PC (not loaded), age Unknown.']);
    expect(build({ addons: [] })[2]).toEqual(['Your addons: none in your collection.', `Source: ${COLLECTION}.`]);
    expect(build()[2]).toEqual(['Your addons:', '- GoldfixMaps: 2.1.0', '- TestBags: Unknown (no version saved)', `Source: ${COLLECTION}.`]);
  });
  it('T3: Shared only for sharing, Not shared only for the seven named states, error and any other state Unknown with the banner', () => {
    const failed = (sharing: Read<GuildSharing>) => failedReads({ ...CTX, sharing });
    for (const state of NAMED) expect([build({ sharing: ok(SHARE(state)) })[3], failed(ok(SHARE(state)))]).toEqual([GUILD('Not shared', ', age Unknown'), []]);
    expect(build({ sharing: ok(SHARE('sharing', '2026-12-07T15:00:00Z')) })[3]).toEqual(GUILD('Shared · 3 h old · fresh', ', 3 h old'));
    expect(build({ sharing: ok(SHARE('sharing', '2026-12-05T15:00:00Z')) })[3]).toEqual(GUILD('Shared · 2 days old · aging', ', 2 days old'));
    for (const at of [null, 'not a time', '2026-12-07T19:00:00Z'])
      expect(build({ sharing: ok(SHARE('sharing', at)) })[3]).toEqual(GUILD('Shared · Unknown (read time not recorded)', ', age Unknown'));
    expect([build({ sharing: { view: null, error: null } })[3], failed({ view: null, error: null })]).toEqual([GUILD('Unknown (sharing status not loaded)', ' (not read yet), age Unknown'), []]);
    const cases: [Read<GuildSharing>, string][] = [[{ view: SHARE('sharing'), error: 'gone' }, 'gone'], [{ view: null, error: '' }, ''],
      [ok(SHARE('error', null, 'state_busy')), 'state_busy'], [ok(SHARE('error')), 'error'], [ok(SHARE('paused')), 'paused']];
    for (const [sharing, reason] of cases)
      expect([build({ sharing })[3], failed(sharing)]).toEqual([GUILD(UNREAD_GUILD, ' (unavailable), age Unknown'), [{ what: 'guild sharing status', reason }]]);
    expect(build({ addons: null })[3]).toEqual(GUILD('Not shared', ', age Unknown', "Your addon list: Unknown (your collection isn't loaded)", 'your collection on this PC (not loaded), age Unknown'));
    expect(build({ addons: CTX.addons!.slice(1) })[3][2]).toBe('Your addon list: 1 addon on this PC');
    expect(build({ guild: false, sharing: { view: null, error: 'gone' } }).map(section => section[0])).toEqual(['Cooldowns:', 'Raid readiness:', 'Your addons:']);
  });
});

describe('one classifier and every line (C14, C17-C19)', () => {
  it('T4: every section ends with its source and an age, every Unknown has a reason, and control characters collapse to one space', () => {
    for (const { sections } of everyState()) for (const section of sections) {
      expect(section.at(-1)).toMatch(/^Source: your [^\n]*(just now|\d+ min old|\d+ h old|\d+ days? old|age Unknown)\.$/);
      expect(section.slice(0, -1).filter(line => line.startsWith('Source'))).toEqual([]);
      for (const line of section) expect(line.replace(/(age|save time) Unknown/g, '')).not.toMatch(/Unknown(?! \()/);
    }
    const dirty = build({ cooldowns: ok({ ...COOL, rows: [row('Testa Shaman', 'Salt\r\n\tShaker\u0085', 0, '2026-12-07\n08:30 CT')] }), addons: [{ id: 'a', name: 'Test\nBags', version: '1.0\u0000\u0001' }],
      raid: ok({ ...RAID, characters: [{ ...shaman, attune_guide_steps_raw: { scanned_at: '2026-11-23\u2028 03:09 CT', entries: [{ attunement: 'molten\u2029core', stops: [] }] } }] }) });
    expect([dirty[0][1], dirty[1][3], dirty[2][1]]).toEqual(['- Salt Shaker : Ready (saved 2026-12-07 08:30 CT)', 'Attunement to-do (Polestar, unverified): molten core (saved 2026-11-23  03:09 CT)', '- Test Bags: 1.0 ']);
    expect(dirty.flat().join('')).not.toMatch(/[\p{Cc}\u2028\u2029]/u);
  });
  it('T5: a read is in failedReads exactly when its section says couldn\'t be read, whatever Include guild data says', () => {
    for (const { change, sections } of everyState()) {
      const context = { ...CTX, ...change }, guild = build({ ...change, guild: true })[3], what = failedReads(context).map(read => read.what);
      expect(what).toEqual([['cooldowns file', sections[0]], ['raid readiness file', sections[1]], ['guild sharing status', guild]]
        .filter(([, section]) => (section as string[]).some(line => line.includes("couldn't be read"))).map(([name]) => name));
      expect(failedReads({ ...context, guild: false })).toEqual(failedReads(context));
    }
    expect(failedReads({ ...CTX, ...SWEEP[1] })).toEqual([{ what: 'cooldowns file', reason: 'gone' }, { what: 'raid readiness file', reason: '' }]);
    expect(failedReads({ ...CTX, ...SWEEP[2] })).toEqual([{ what: 'cooldowns file', reason: 'bad' }, { what: 'raid readiness file', reason: 'bad' }]);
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
    const rest = ['', '', LEFT_OUT, ...tail].join('\n'), full = 'x'.repeat(CAP_BYTES - bytes(rest + head[1]) - 1); // with the note and no section: exactly 16384
    expect(fitPrompt([full, head[1]], [['Cooldowns:', 'a'.repeat(100)], addons], tail)).toBe(`${full}\n${head[1]}${rest}`); // then Cooldowns, slice 1 lines whole
    expect(LEFT_OUT).toBe('Some context was left out to keep this prompt under 16 KB.');
  });
  it('T6 last resort: slice 1 lines over 16 KB are cut back to a whole entry on a UTF-8 boundary; the Source line, note and closing question stay', () => {
    const rest = `\n${[head[1], '', LEFT_OUT, ...tail].join('\n')}`;
    for (const shift of Array.from({ length: 11 }, (_, i) => 'e'.repeat(i))) { // every alignment of the 11-byte "ø€😀, " entry against the cut
      const entries = [`Professions: ${shift}ø€😀`, ...Array<string>(1999).fill(', ø€😀'), ', end'], body = `${head[0]}\n${entries.join('')}`, text = fitPrompt([head[0], entries, head[1]], [cool, addons, guild], tail);
      const valid = new TextDecoder('utf-8', { fatal: true }).decode(new TextEncoder().encode(text)), kept = text.slice(0, -rest.length);
      expect([valid === text, text.includes('\ufffd'), text.endsWith(rest), body.startsWith(kept), /^(, |\n)/.test(body.slice(kept.length))]).toEqual([true, false, true, true, true]);
      expect(bytes(text)).toBeLessThanOrEqual(CAP_BYTES); expect(bytes(text)).toBeGreaterThan(CAP_BYTES - 16);
    }
    const named = Array.from({ length: 400 }, (_, i) => `${i ? ', ' : 'Professions: '}T, ${'e'.repeat(40)} 250`), kept = fitPrompt([head[0], named, head[1]], [cool], tail).slice(0, -rest.length);
    expect([kept.endsWith(' 250'), fitPrompt([head[0], `Character: ${'Testa, Shaman '.repeat(1300)}`, head[1]], [cool], tail)]).toEqual([true, `${head[0]}${rest}`]); // ", " in a name is no cut point; a plain line is whole or out
  });
  it('is pure: no api import, no clock, no DOM, no storage, no colour literal', () => {
    expect(source).not.toMatch(/from '\.\/api'|Date\.now|new Date|document|window|navigator|clipboard|localStorage|fetch\(|invoke|#[0-9a-f]{3,8}\b|\b(rgba?|hsla?)\(/i);
    expect(source).toContain("import type { GuildSharing } from './GuildSharingStatus';");
  });
});
