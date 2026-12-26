import { describe, expect, it, vi } from 'vitest';
const request = vi.hoisted(() => vi.fn());
vi.mock('./api', () => ({ request })); // cooldowns.ts imports it; diagnosing must never call it
import { diagnoseCoachPack, formatFindings, prepareDiagnosedTodayTurn } from './coachPreDiagnosis';
import { prepareTodayTurn, type CoachFinding, type CoachPack } from './coachPack';
import { verifyCoachCitations } from './coachCitations';
import type { CoachContext } from './coachContext';
import type { CooldownRow } from './cooldowns';
import type { RaidCharacter } from './raidReadiness';
import type { GuildSharing } from './GuildSharingStatus';
import type { SkillsCharacter, SkillsView } from './skills';
import source from './coachPreDiagnosis.ts?raw';

// Synthetic names and times only. Each view's name is a path and each error a path-like text: neither may reach a summary,
// and neither may a saved profession or cooldown name (summaries say "Profession N" and "Cooldown CN").
const NOW = Date.parse('2026-12-07T18:00:00Z'), SEC = Math.floor(NOW / 1000), HOUR = 3600e3, DAY = 24 * HOUR;
const iso = (ms: number) => new Date(ms).toISOString();
const shaman: SkillsCharacter = { display_name: 'Testa Shaman', updated: SEC - 600, professions: [{ name: 'Leatherworking', skill: 200, max: 300 }], history: null };
const ghost: SkillsCharacter = { display_name: 'Testi Ghøst', updated: null, professions: null, history: null };
const VIEW: SkillsView = { found: true, name: 'C:\\Waypoint\\inbox\\profession-skills.json', generated_at: iso(NOW - HOUR), characters: [shaman, ghost], error: '' };
const row = (name: string, ready_at: number, character = 'Testa Shaman'): CooldownRow =>
  ({ character, name, spell_id: 1, item_id: null, shared_group: null, ready_at, dur: null, scanned_at: null });
const person = (over: Partial<RaidCharacter> = {}): RaidCharacter => ({ display_name: 'Testa Shaman', durability_min: { fraction: 0.9, scanned_at: null },
  bags: { free: 10, total: 80, scanned_at: null }, attune_guide_steps_raw: null, instance_runs: null, ...over });
const cool = (rows: CooldownRow[], generated_at = iso(NOW - HOUR)) => ({ view: { found: true, name: 'C:\\Waypoint\\c.json', generated_at, error: '', rows }, error: null });
const raidOf = (characters: RaidCharacter[], generated_at = iso(NOW - HOUR)) =>
  ({ view: { found: true, name: 'C:\\Waypoint\\r.json', generated_at, error: '', characters }, error: null });
const SHARE = { state: 'sharing', reason: null, source: null, observed_at: iso(NOW - HOUR), received_at: null, expires_at: null } as GuildSharing;
const ctx = (over: Partial<CoachContext> = {}): CoachContext => ({ cooldowns: cool([]), raid: raidOf([person()]),
  addons: [{ id: 'a', name: 'GoldfixMaps', version: '2.1.0' }], sharing: { view: SHARE, error: null }, guild: true, ...over });
const ATTUNE = { scanned_at: null, entries: [{ attunement: 'Onyxia', stops: ['Testa Stop'] }] };
const BUSY = ctx({ cooldowns: cool([row('Salt Shaker', SEC + 60), row('Mooncloth', 0), row('Transmute', SEC), row('Mooncloth', 0, 'Testo Other')]),
  raid: raidOf([person({ durability_min: { fraction: 0.2, scanned_at: null }, bags: { free: 2, total: 80, scanned_at: null }, attune_guide_steps_raw: ATTUNE })]) });

const diag = (view: SkillsView, who: SkillsCharacter, context?: CoachContext, nowMs = NOW) =>
  diagnoseCoachPack(prepareTodayTurn(view, who, nowMs, context).pack, view, who, nowMs, context);
const solo = (who: SkillsCharacter, context?: CoachContext, nowMs = NOW, view = VIEW) => diag({ ...view, characters: [who] }, who, context, nowMs);
const ids = (findings: readonly CoachFinding[]) => findings.map(item => item.id);
const byId = (findings: readonly CoachFinding[], id: string) => findings.find(item => item.id === id)!;
const allFrozen = (value: unknown): boolean => value === null || typeof value !== 'object' || (Object.isFrozen(value) && Object.values(value).every(allFrozen));
const twins = { ...VIEW, characters: [shaman, { ...ghost, display_name: 'Testa Shaman' }] };
const many = { ...shaman, professions: Array.from({ length: 300 }, (_, i) => ({ name: `Testcraft, ${'Ø'.repeat(30)}, ${i}`, skill: 296, max: 300 })) };
const BIG = { ...BUSY, addons: Array.from({ length: 900 }, (_, i) => ({ id: `${i}`, name: `Goldfix Addon ${i}`, version: '1.0.0' })) };
const MISSING: CoachContext = { cooldowns: { view: null, error: 'C:\\Waypoint\\c.json: denied' }, raid: { view: null, error: null }, addons: null, sharing: { view: null, error: 'gone' }, guild: true };
const CASES: [string, SkillsView, SkillsCharacter, CoachContext | undefined][] = [['no context', VIEW, shaman, undefined], ['no context, all Unknown', VIEW, ghost, undefined],
  ['full', { ...VIEW, generated_at: iso(NOW - 3 * DAY) }, shaman, BUSY], ['guild off', VIEW, shaman, { ...BUSY, guild: false }], ['twins', twins, shaman, BUSY],
  ['missing and failed reads', VIEW, ghost, MISSING], ['sections trimmed', VIEW, shaman, BIG], ['skills lines trimmed', { ...VIEW, characters: [many] }, many, BUSY]];
const NEVER = /ready now|fresh|\b0\b|at its saved cap|close to/i;

describe('diagnoseCoachPack: skills source and save time (S1)', () => {
  it('a calm character gives no findings, with or without context', () => {
    expect([ids(diag(VIEW, shaman)), ids(diag(VIEW, shaman, ctx()))]).toEqual([[], []]);
  });
  it('older than 24 hours is stale (warn); exactly 24 hours is not', () => {
    expect(ids(solo(shaman, undefined, NOW, { ...VIEW, generated_at: iso(NOW - DAY) }))).toEqual([]);
    const stale = solo(shaman, undefined, NOW, { ...VIEW, generated_at: iso(NOW - DAY - 1) });
    expect(stale).toEqual([{ id: 'skills-stale', severity: 'warn', summary: expect.stringMatching(/more than 24 hours old \(rule of thumb\)/), fact_ids: ['S1'] }]);
  });
  it('a missing, zone-less, unparsable or future generated_at, or a non-finite now, is age Unknown, never fresh', () => {
    expect(ids(solo(shaman, undefined, NOW, { ...VIEW, generated_at: iso(NOW + 5 * 60e3) }))).toEqual([]); // the 5-minute rule of ageLabel
    for (const generated_at of [undefined, '', 'yesterday', '2026-12-07 12:00', '2026-12-07T12:00:00', iso(NOW + 5 * 60e3 + 1), 42]) {
      const found = solo(shaman, undefined, NOW, { ...VIEW, generated_at } as unknown as SkillsView);
      expect([ids(found), found[0].severity, NEVER.test(found[0].summary)]).toEqual([['skills-age-unknown'], 'info', false]);
    }
    for (const nowMs of [NaN, Infinity, -Infinity]) expect(ids(solo(shaman, undefined, nowMs))).toEqual(['skills-age-unknown']);
  });
  it('a null or non-finite updated is last save time Unknown', () => {
    expect(byId(solo({ ...shaman, updated: null }), 'skills-save-unknown')).toMatchObject({ severity: 'info', summary: expect.stringMatching(/Unknown/), fact_ids: ['S1'] });
    const { pack } = prepareTodayTurn(VIEW, shaman, NOW); // a NaN updated cannot be formatted by prepareTodayTurn, so the pack comes from a sound one
    for (const updated of [NaN, Infinity, '1796666400', undefined]) {
      const odd = { ...shaman, updated } as unknown as SkillsCharacter;
      expect(ids(diagnoseCoachPack(pack, { ...VIEW, characters: [odd] }, odd, NOW))).toEqual(['skills-save-unknown']);
    }
  });
});

describe('diagnoseCoachPack: professions (S1)', () => {
  const craft = (skill: unknown, max: unknown, name: unknown = 'Leatherworking') => ({ ...shaman, professions: [{ name, skill, max }] }) as unknown as SkillsCharacter;
  it('null or empty professions are Unknown', () => {
    for (const professions of [null, []]) expect(solo({ ...shaman, professions })).toEqual([{ id: 'professions-unknown', severity: 'info', summary: expect.stringMatching(/Unknown/), fact_ids: ['S1'] }]);
    expect(ids(solo(ghost))).toEqual(['skills-save-unknown', 'professions-unknown']);
  });
  it('at the saved cap, over it, within 5 points, and 6 points below (nothing)', () => {
    expect(solo(craft(300, 300))).toEqual([{ id: 'profession-1-at-cap', severity: 'info', summary: 'Profession 1 is at its saved cap (300 of 300).', fact_ids: ['S1'] }]);
    expect(ids(solo(craft(301, 300)))).toEqual(['profession-1-at-cap']);
    expect(solo(craft(295, 300))).toEqual([{ id: 'profession-1-near-cap', severity: 'info', summary: 'Profession 1 is close to its saved cap (295 of 300).', fact_ids: ['S1'] }]);
    expect(ids(solo(craft(294, 300)))).toEqual([]);
    const two = { ...shaman, professions: [{ name: 'Mining', skill: 10, max: 75 }, { name: 'Mining', skill: 75, max: 75 }] };
    expect(ids(solo(two))).toEqual(['profession-2-at-cap']);
  });
  it('a non-finite skill or a null or non-finite max is Unknown, never compared and never 0', () => {
    expect(solo(craft(300, null))).toEqual([{ id: 'profession-1-unknown', severity: 'info', summary: 'Profession 1: skill cap Unknown.', fact_ids: ['S1'] }]);
    for (const [skill, max, what] of [[NaN, 300, 'skill'], [Infinity, 300, 'skill'], ['300', 300, 'skill'], [null, 300, 'skill'], [300, NaN, 'skill cap'],
      [300, Infinity, 'skill cap'], [300, '300', 'skill cap'], [NaN, null, 'skill and skill cap']] as [unknown, unknown, string][]) {
      const found = solo(craft(skill, max));
      expect([ids(found), found[0].summary, NEVER.test(found[0].summary)]).toEqual([['profession-1-unknown'], `Profession 1: ${what} Unknown.`, false]);
    }
  });
  it('a saved name never reaches a summary: a profession is named by its 1-based position', () => {
    for (const name of [' Leather\r\nwork\u2028ing ', '', 7, null]) expect(solo(craft(300, 300, name))[0].summary).toBe('Profession 1 is at its saved cap (300 of 300).');
  });
});

describe('diagnoseCoachPack: cooldowns (C ids in cooldownLines order)', () => {
  it('ready_at at or before now is ready now, after now is nothing; each cites its own C id; other characters are ignored', () => {
    const found = solo(shaman, BUSY), facts = prepareTodayTurn({ ...VIEW, characters: [shaman] }, shaman, NOW, BUSY).pack.manifest.facts.map(fact => fact.id);
    expect(facts.slice(0, 4)).toEqual(['S1', 'C1', 'C2', 'C3']); // Mooncloth (0), Transmute (now), Salt Shaker (now + 60 s)
    expect(found.filter(item => item.id.startsWith('cooldown-'))).toEqual([
      { id: 'cooldown-ready-C1', severity: 'info', summary: 'Cooldown C1 is ready now.', fact_ids: ['C1'] },
      { id: 'cooldown-ready-C2', severity: 'info', summary: 'Cooldown C2 is ready now.', fact_ids: ['C2'] }]);
    expect(ids(solo(shaman, BUSY, NOW + 999))).toContain('cooldown-ready-C2'); // now is floored to the second
    expect(ids(solo(shaman, BUSY, NOW + 60e3)).filter(id => id.startsWith('cooldown-'))).toEqual(['cooldown-ready-C1', 'cooldown-ready-C2', 'cooldown-ready-C3']);
  });
  it('a null, NaN, Infinity or missing ready_at, or a non-finite now, is ready time Unknown, never ready', () => {
    const unknown = (found: readonly CoachFinding[]) => found.filter(item => item.id.startsWith('cooldown-'));
    const nulled = ctx({ cooldowns: cool([row('Mooncloth', null as unknown as number)]) });
    expect(unknown(solo(shaman, nulled))).toEqual([{ id: 'cooldown-unknown-C1', severity: 'info', summary: 'Cooldown C1: ready time Unknown.', fact_ids: ['C1'] }]);
    const { pack } = prepareTodayTurn({ ...VIEW, characters: [shaman] }, shaman, NOW, nulled); // prepareTodayTurn cannot format a NaN time
    for (const ready_at of [NaN, Infinity, -Infinity, undefined, '0']) {
      const odd = ctx({ cooldowns: cool([row('Mooncloth', ready_at as number)]) }), found = unknown(diagnoseCoachPack(pack, { ...VIEW, characters: [shaman] }, shaman, NOW, odd));
      expect([ids(found), NEVER.test(found[0].summary)]).toEqual([['cooldown-unknown-C1'], false]);
    }
    expect(unknown(solo(shaman, ctx({ cooldowns: cool([row('Mooncloth', 0)]) }), NaN)).map(item => item.id)).toEqual(['cooldown-unknown-C1']);
  });
});

describe('diagnoseCoachPack: raid readiness (R1, R2, R3)', () => {
  const raid = (over: Partial<RaidCharacter>) => solo(shaman, ctx({ raid: raidOf([person(over)]) }));
  it('durability under 50% warns citing R1; exactly 50% (and 49.5% shown as 50%) does not', () => {
    expect(raid({ durability_min: { fraction: 0.49, scanned_at: null } })).toEqual([{ id: 'raid-durability-low', severity: 'warn',
      summary: 'Lowest durability was 49% at the last save, under 50% (rule of thumb): repair before the raid.', fact_ids: ['R1'] }]);
    for (const fraction of [0.5, 0.495, 1]) expect(raid({ durability_min: { fraction, scanned_at: null } })).toEqual([]);
    expect(ids(raid({ durability_min: { fraction: 0, scanned_at: null } }))).toEqual(['raid-durability-low']); // a saved 0 stays 0
  });
  it('a non-finite or out-of-range fraction is durability Unknown', () => {
    for (const fraction of [NaN, Infinity, -0.1, 1.5, '0.2', null])
      expect(raid({ durability_min: { fraction, scanned_at: null } as never })).toEqual([{ id: 'raid-durability-unknown', severity: 'info', summary: 'Lowest durability: Unknown.', fact_ids: ['R1'] }]);
  });
  it('4 or fewer free bag slots warns citing R2; 5 does not; a non-finite or negative count is Unknown', () => {
    expect(raid({ bags: { free: 4, total: 80, scanned_at: null } })).toEqual([{ id: 'raid-bags-low', severity: 'warn',
      summary: '4 bag slots were free at the last save (4 or fewer): make room before the raid.', fact_ids: ['R2'] }]);
    expect(raid({ bags: { free: 1, total: 80, scanned_at: null } })[0].summary).toMatch(/^1 bag slot was free/);
    expect(raid({ bags: { free: 5, total: 80, scanned_at: null } })).toEqual([]);
    for (const free of [NaN, Infinity, -1, '2', null]) expect(ids(raid({ bags: { free, total: 80, scanned_at: null } as never }))).toEqual(['raid-bags-unknown']);
  });
  it('a listed attunement to-do is an unverified note citing R3; an empty list or unsaved blocks give nothing', () => {
    expect(raid({ attune_guide_steps_raw: ATTUNE })).toEqual([{ id: 'raid-attunement-todo', severity: 'info',
      summary: 'Polestar lists an attunement to-do (unverified): check it in game.', fact_ids: ['R3'] }]);
    expect(raid({ attune_guide_steps_raw: { scanned_at: null, entries: [] } })).toEqual([]);
    expect(raid({ durability_min: null, bags: null, attune_guide_steps_raw: null })).toEqual([]);
  });
});

describe('diagnoseCoachPack: context source files (S1)', () => {
  it('a failed, unread or missing read, or an unknown age, is info; older than 24 hours is warn; exactly 24 hours is nothing', () => {
    const states: [Partial<CoachContext>, string[]][] = [
      [{ cooldowns: { view: null, error: 'C:\\Waypoint\\c.json: denied' } }, ['cooldowns-source-unknown']], [{ cooldowns: { view: null, error: null } }, ['cooldowns-source-unknown']],
      [{ cooldowns: { view: { ...cool([]).view, found: false }, error: null } }, ['cooldowns-source-unknown']], [{ cooldowns: { view: { ...cool([]).view, error: 'C:\\x bad' }, error: null } }, ['cooldowns-source-unknown']],
      [{ cooldowns: cool([], 'soon') }, ['cooldowns-source-unknown']], [{ cooldowns: cool([], iso(NOW - DAY - 1)) }, ['cooldowns-source-stale']], [{ cooldowns: cool([], iso(NOW - DAY)) }, []],
      [{ raid: { view: null, error: '' } }, ['raid-source-unknown']], [{ raid: raidOf([person()], iso(NOW - 2 * DAY)) }, ['raid-source-stale']]];
    for (const [over, want] of states) {
      const found = solo(shaman, ctx(over));
      expect([ids(found), found.every(item => item.fact_ids.join() === 'S1' && !/C:|\.json|denied|bad/.test(item.summary))]).toEqual([want, true]);
    }
    expect(byId(solo(shaman, ctx({ raid: raidOf([person()], iso(NOW - 2 * DAY)) })), 'raid-source-stale').severity).toBe('warn');
    expect(ids(solo(shaman, ctx(), NaN))).toEqual(['skills-age-unknown', 'cooldowns-source-unknown', 'raid-source-unknown']);
  });
  it('a failed raid read drops its low durability finding (no R1 fact)', () => {
    const failed = { ...BUSY, raid: { view: BUSY.raid.view, error: 'denied' } };
    expect(ids(solo(shaman, failed)).filter(id => id.startsWith('raid'))).toEqual(['raid-source-unknown']);
  });
});

describe('citations and the diagnosed turn', () => {
  it('in every case each finding cites only facts in the diagnosed manifest, and a reply citing them is verified', () => {
    const seen = new Map<string, string[]>();
    for (const [label, view, who, context] of CASES) {
      const turn = prepareDiagnosedTodayTurn(view, who, NOW, context), facts = new Set(turn.pack.manifest.facts.map(fact => fact.id));
      const findings = turn.pack.pre_diagnosis;
      seen.set(label, ids(findings));
      expect([label, findings.every(item => item.fact_ids.length > 0 && item.fact_ids.every(id => facts.has(id)) && ['info', 'warn'].includes(item.severity))]).toEqual([label, true]);
      const reply = findings.map(item => `${item.summary} ${item.fact_ids.map(id => `[${id}]`).join(' ')}`).join('\n');
      expect([label, verifyCoachCitations(reply, turn).badge]).toEqual([label, findings.length ? 'verified' : 'no_citations']);
    }
    const full = ['skills-stale', 'cooldown-ready-C1', 'cooldown-ready-C2', 'raid-durability-low', 'raid-bags-low', 'raid-attunement-todo'];
    expect([seen.get('full'), seen.get('guild off'), seen.get('sections trimmed')]).toEqual([full, full.slice(1), full.slice(1)]);
    expect([seen.get('twins'), seen.get('missing and failed reads'), seen.get('no context, all Unknown')])
      .toEqual([[], ['skills-save-unknown', 'professions-unknown', 'cooldowns-source-unknown', 'raid-source-unknown'], ['skills-save-unknown', 'professions-unknown']]);
    const head = seen.get('skills lines trimmed')!; // cooldown and raid facts were cut by the 16 KB cap, so their findings are dropped
    expect([head.length, head.every(id => id.startsWith('profession-') && id.endsWith('-near-cap'))]).toEqual([300, true]);
  });
  it('keeps copy_text, pack_id, manifest and chat_request; is deterministic, deeply frozen and leaves inputs untouched', () => {
    for (const [label, view, who, context] of CASES) {
      const before = JSON.stringify([view, who, context]), plain = prepareTodayTurn(view, who, NOW, context), turn = prepareDiagnosedTodayTurn(view, who, NOW, context);
      expect([label, turn.copy_text, turn.pack.pack_id, turn.pack.manifest, turn.chat_request]).toEqual([label, plain.copy_text, plain.pack.pack_id, plain.pack.manifest, plain.chat_request]);
      const findings = diagnoseCoachPack(plain.pack, view, who, NOW, context);
      expect([turn.pack.pre_diagnosis, prepareDiagnosedTodayTurn(view, who, NOW, context), allFrozen(turn), allFrozen(findings), Object.isFrozen(findings)])
        .toEqual([findings, turn, true, true, true]);
      expect([label, JSON.stringify([view, who, context])]).toEqual([label, before]);
    }
    const found = diag(VIEW, ghost) as unknown as Record<string, any>;
    expect(() => { found.push({}); }).toThrow(TypeError);
    expect(() => { found[0].fact_ids.push('C1'); }).toThrow(TypeError);
    expect(request).not.toHaveBeenCalled();
  });
  it('saved path-like and account-like profession and cooldown names never reach a summary or formatFindings', () => {
    const PATH = 'CANARY_PATH_TEXT D:\\Waypoint\\inbox\\skills.json', ACCOUNT = 'CANARY_ACCOUNT_ID 12345678#1';
    const who = { ...shaman, professions: [{ name: PATH, skill: 300, max: 300 }, { name: ACCOUNT, skill: null as unknown as number, max: 300 }] };
    const context = ctx({ cooldowns: cool([row(PATH, null as unknown as number), row(ACCOUNT, 0)]) });
    const turn = prepareDiagnosedTodayTurn({ ...VIEW, characters: [who] }, who, NOW, context), found = turn.pack.pre_diagnosis;
    expect(found).toEqual([
      { id: 'profession-1-at-cap', severity: 'info', summary: 'Profession 1 is at its saved cap (300 of 300).', fact_ids: ['S1'] },
      { id: 'profession-2-unknown', severity: 'info', summary: 'Profession 2: skill Unknown.', fact_ids: ['S1'] },
      { id: 'cooldown-ready-C1', severity: 'info', summary: 'Cooldown C1 is ready now.', fact_ids: ['C1'] },
      { id: 'cooldown-unknown-C2', severity: 'info', summary: 'Cooldown C2: ready time Unknown.', fact_ids: ['C2'] }]);
    const text = [JSON.stringify(found), formatFindings(found)].join('\n');
    expect([/CANARY|Waypoint|skills\.json|12345678/.test(text), found.every(item => turn.pack.manifest.facts.some(fact => fact.id === item.fact_ids[0]))]).toEqual([false, true]);
  });
  it('formatFindings lists one line per finding, or one fixed line when there are none', () => {
    expect(formatFindings([])).toBe('Local findings: none.');
    expect(formatFindings(diag(VIEW, ghost))).toBe('- Note: Last save time Unknown. [S1]\n- Note: Professions Unknown. [S1]');
    expect(formatFindings(solo(shaman, BUSY)).split('\n')).toContain('- Warning: Lowest durability was 20% at the last save, under 50% (rule of thumb): repair before the raid. [R1]');
    expect(formatFindings(null as unknown as CoachFinding[])).toBe('Local findings: none.');
  });
});

describe('defensive reading', () => {
  it('a hole never reads a profession, row, raid character, attunement or fact inherited from Array.prototype', () => {
    const proto = Array.prototype as unknown as Record<number, unknown>;
    proto[0] = { name: 'Mooncloth', skill: 300, max: 300, character: 'Testa Shaman', display_name: 'Testa Shaman', ready_at: 0, spell_id: 1, item_id: null, scanned_at: null,
      durability_min: { fraction: 0.1, scanned_at: null }, bags: { free: 0, total: 80, scanned_at: null }, attune_guide_steps_raw: ATTUNE, attunement: 'Onyxia', stops: [],
      id: 'S1', group: 'skills', origin: 'own_addon', observed_at: null };
    try {
      const hole = <T,>(): T[] => new Array<T>(1);
      expect(ids(solo({ ...shaman, professions: hole() }))).toEqual([]);
      // The engine counts the inherited row as C1 (Mooncloth sorts before Transmute), so the own row cannot be matched to C2: nothing.
      const rows = [, row('Transmute', 0)] as CooldownRow[];
      expect(ids(solo(shaman, ctx({ cooldowns: cool(rows) })))).toEqual([]);
      expect(ids(solo(shaman, ctx({ raid: raidOf(hole()) })))).toEqual([]);
      expect(ids(solo(shaman, ctx({ raid: raidOf([person({ attune_guide_steps_raw: { scanned_at: null, entries: hole() } })]) })))).toEqual([]);
      const pack = prepareTodayTurn(VIEW, ghost, NOW).pack, sparse = { ...pack, manifest: { ...pack.manifest, facts: hole() } } as unknown as CoachPack;
      expect([ids(diagnoseCoachPack(pack, VIEW, ghost, NOW)).length, diagnoseCoachPack(sparse, VIEW, ghost, NOW)]).toEqual([2, []]);
    } finally {
      delete proto[0];
    }
    expect(Object.hasOwn(Array.prototype, 0)).toBe(false);
  });
  it('malformed inputs never throw; what can be read safely is still reported', () => {
    const pack = prepareTodayTurn(VIEW, ghost, NOW, ctx()).pack, boom = { display_name: 'Testi Ghøst', updated: null, history: null, get professions(): never { throw new Error('C:\\x'); } };
    const odd: unknown[][] = [[null, null, null, NaN, null], [undefined, undefined, undefined, undefined, undefined], [{}, {}, {}, NOW, {}], [5, 'x', [], NOW, 7],
      [{ manifest: { facts: 'S1' } }, VIEW, ghost, NOW], [{ manifest: { facts: [null, 5, { id: 7 }] } }, VIEW, ghost, NOW],
      [pack, { characters: 5, generated_at: 5 }, { professions: 'x', updated: '1' }, NOW, { cooldowns: null, raid: 5 }],
      [pack, VIEW, boom, NOW, { cooldowns: { view: { found: true, rows: 'x', generated_at: '' }, error: null }, raid: { view: { found: true, characters: [null, 5] }, error: null } }],
      [pack, VIEW, ghost, NOW, { get cooldowns(): never { throw new Error('x') }, raid: { view: null, error: null } }]];
    for (const args of odd) {
      const call = () => (diagnoseCoachPack as (...a: unknown[]) => readonly CoachFinding[])(...args);
      expect(call).not.toThrow();
      expect([Array.isArray(call()), Object.isFrozen(call())]).toEqual([true, true]);
    }
    expect(ids(diagnoseCoachPack(pack, VIEW, boom as unknown as SkillsCharacter, NOW))).toEqual(['skills-save-unknown']);
    expect(ids(diagnoseCoachPack(pack, VIEW, ghost, NOW, odd[8][4] as CoachContext))).toEqual(['skills-save-unknown', 'professions-unknown', 'raid-source-unknown']);
  });
  it('coachPreDiagnosis.ts is pure: no clock, page, storage, network, timer or IPC call, and no new dependency', () => {
    expect(source).not.toMatch(/Date\.now|new Date\(\s*\)|\bwindow\b|document|navigator|localStorage|sessionStorage|fetch|XMLHttpRequest|WebSocket|setTimeout|setInterval|\brequest\b|invoke|from '\.\/api'/);
    expect([...source.matchAll(/^import .* from '([^']+)';$/gm)].map(m => m[1]).filter(spec => !spec.startsWith('.'))).toEqual([]);
  });
});
