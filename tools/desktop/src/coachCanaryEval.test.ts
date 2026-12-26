import { describe, expect, it, vi } from 'vitest';
const request = vi.hoisted(() => vi.fn());
vi.mock('./api', () => ({ request })); // cooldowns.ts imports it; the eval must never call it
import { scanForCanaryLeaks, scanPreparedTurnForCanaries, type CanaryLeakReport } from './coachCanary';
import { prepareTodayTurn, type CoachFinding, type PreparedTurn } from './coachPack';
import { coachPrompt } from './coachPrompt';
import { verifyCoachCitations } from './coachCitations';
import type { CoachContext } from './coachContext';
import type { CooldownRow } from './cooldowns';
import type { GuildSharing } from './GuildSharingStatus';
import type { RaidCharacter } from './raidReadiness';
import type { SkillsCharacter, SkillsView } from './skills';
import schema from '../../coach/pack.schema.json';
import source from './coachCanary.ts?raw';

// Zero-LLM golden-pack replay and canary leak eval (Ring 1). Synthetic names, times and canaries only; noon CT on Mon, Dec 7.
const NOW = Date.parse('2026-12-07T18:00:00Z'), FACT_ID = new RegExp(schema.$defs.fact.properties.id.pattern);
const TOKEN = 'CANARY_ACCESS_TOKEN_XYZ', REFRESH = 'CANARY_REFRESH_TOKEN_ABC', MATE = 'CANARY_OTHER_GUILDMATE_ROW', SECRET = 'CANARY_BNET_SECRET';
const PATH = 'C:\\Users\\user\\CANARY_LOCAL_PATH_WIN\\cooldowns.json', RUN = 'CANARY_INSTANCE_RUN', OBSERVED = 'CANARY_GUILD_OBSERVED_AT';
const CANARIES = [TOKEN, REFRESH, MATE, SECRET, PATH, 'CANARY_LOCAL_PATH_WIN', RUN, OBSERVED];
const CLEAN: CanaryLeakReport = { leaked: [], clean: true, matchCount: 0 };

const arbrook: SkillsCharacter = { display_name: 'Arbrook', updated: 1796600000, professions: [{ name: 'Alchemy', skill: 300, max: 300 }],
  history: [{ date: '2026-12-04', gold_copper: 1650000, skills: null }] };
const rosandale: SkillsCharacter = { display_name: 'Rosandale', updated: 1796500000, professions: [{ name: 'Tailoring', skill: 250, max: 300 }], history: null };
const fernhollow: SkillsCharacter = { display_name: 'Fernhollow', updated: null, professions: null, history: null };
const VIEW: SkillsView = { found: true, name: 'profession-skills.json', generated_at: '2026-12-07T15:00:00Z', characters: [arbrook, rosandale], error: '' };
const row = (character: string, name: string, ready_at: number, scanned_at: string | null): CooldownRow =>
  ({ character, name, spell_id: 1, item_id: null, shared_group: null, ready_at, dur: null, scanned_at });
const raider = (display_name: string, at: string | null): RaidCharacter => ({ display_name, durability_min: { fraction: 0.5, scanned_at: at },
  bags: { free: 4, total: 80, scanned_at: at }, attune_guide_steps_raw: { scanned_at: at, entries: [{ attunement: 'Onyxia', stops: ['Testgate'] }] }, instance_runs: null });
const SHARE: GuildSharing = { state: 'sharing', reason: null, source: null, observed_at: '2026-12-07T15:00:00Z', received_at: null, expires_at: null };
const contextAt = (generated: string, at: string | null, share: GuildSharing = SHARE): CoachContext => ({
  cooldowns: { view: { found: true, name: 'c.json', generated_at: generated, error: '', rows: [row('Arbrook', 'Transmute: Arcanite', 1796677200, at), row('Arbrook', 'Mooncloth', 0, null)] }, error: null },
  raid: { view: { found: true, name: 'r.json', generated_at: generated, error: '', characters: [raider('Arbrook', at)] }, error: null },
  addons: [{ id: 'a', name: 'GoldfixMaps', version: '2.1.0' }], sharing: { view: share, error: null }, guild: true });
const CTX = contextAt('2026-12-07T17:00:00Z', '2026-11-30 11:00 CT');
const STALE = contextAt('2026-08-01T12:00:00Z', '2026-07-30 09:00 CT', { ...SHARE, observed_at: '2026-08-01T12:00:00Z' });
const MISSING: CoachContext = { cooldowns: { view: null, error: '' }, raid: { view: { found: false, name: 'r.json', generated_at: '', characters: [], error: '' }, error: null },
  addons: null, sharing: { view: null, error: 'gone' }, guild: true };
const FINDINGS: CoachFinding[] = [{ id: 'cooldown-ready', severity: 'info', summary: 'Mooncloth is ready.', fact_ids: ['C1'] },
  { id: 'durability-low', severity: 'warn', summary: 'Durability is at 50%.', fact_ids: ['R1', 'S1'] }];
const ALL = ['S1', 'C1', 'C2', 'R1', 'R2', 'R3', 'A1', 'G1'];
type Case = [string, SkillsView, SkillsCharacter, CoachContext | undefined, CoachFinding[], string[]];
const CASES: Case[] = [['today summary', VIEW, arbrook, CTX, [], ALL], ['guild off', VIEW, arbrook, { ...CTX, guild: false }, [], ALL.slice(0, -1)],
  ['stale facts', VIEW, arbrook, STALE, [], ALL], ['missing and failed reads', { ...VIEW, characters: [fernhollow] }, fernhollow, MISSING, [], ['S1']],
  ['pre-diagnosis', VIEW, arbrook, CTX, FINDINGS, ALL], ['no context', VIEW, arbrook, undefined, [], ['S1']]];
const build = ([, view, person, context, findings]: Case) => prepareTodayTurn(view, person, NOW, context, findings);
const cite = (ids: readonly string[]) => ids.map(id => `[${id}]`).join(' ');

describe('golden-pack replay', () => {
  it('every case is byte for byte the same on repeated, interleaved builds, and coachPrompt is its copy_text', () => {
    const first = CASES.map(build), second = CASES.map(build);
    CASES.forEach(([label, view, person, context], i) => {
      expect([label, second[i].pack.pack_id, second[i].copy_text]).toEqual([label, first[i].pack.pack_id, first[i].copy_text]);
      expect([label, second[i]]).toEqual([label, first[i]]);
      expect([label, coachPrompt(view, person, NOW, context)]).toEqual([label, first[i].copy_text]);
    });
    expect([first[4].copy_text, first[4].pack.pre_diagnosis]).toEqual([first[0].copy_text, FINDINGS]); // findings never change the text
    expect(first[2].copy_text).toContain('Source: your profession cooldowns file, 128 days old.');
    expect(first[3].copy_text).toContain("Cooldowns: Unknown (your cooldowns file couldn't be read).");
    expect(first[1].pack.manifest.groups).not.toContain('guild');
    expect(request).not.toHaveBeenCalled();
  });
  it('every emitted fact id fits the schema pattern, and a reply citing all of them is verified', () => {
    for (const item of CASES) {
      const turn = build(item), ids = turn.pack.manifest.facts.map(fact => fact.id);
      expect([item[0], ids]).toEqual([item[0], item[5]]);
      expect([item[0], ids.every(id => FACT_ID.test(id))]).toEqual([item[0], true]);
      expect(verifyCoachCitations(`Next step ${cite(ids)}.`, turn)).toMatchObject({ badge: 'verified', validFactIds: ids, unknownFactIds: [] });
      expect(turn.pack.pre_diagnosis.every(finding => finding.fact_ids.every(id => ids.includes(id)))).toBe(true);
    }
  });
  it('simulated replies get the exact badge: valid ids verified, a hallucinated id unverified, no citations no_citations', () => {
    const [full, off] = [build(CASES[0]), build(CASES[1])];
    expect(verifyCoachCitations('Transmute first [C2], then repair [R1].', full).badge).toBe('verified');
    expect(verifyCoachCitations('Transmute first [C2], and [C9] is ready too.', full)).toMatchObject({ badge: 'unverified', unknownFactIds: ['C9'] });
    expect(verifyCoachCitations('Your guild is sharing [G1].', off)).toMatchObject({ badge: 'unverified', unknownFactIds: ['G1'] });
    expect(verifyCoachCitations('Your guild is sharing [G1].', full).badge).toBe('verified');
    expect(verifyCoachCitations('Transmute Arcanite tonight.', full).badge).toBe('no_citations');
    expect(verifyCoachCitations('Only fact S1 is known.', build(CASES[3])).badge).toBe('no_citations');
  });
});

// Non-outbound fields per coachContext.ts: view file names, read error texts, other characters' rows, instance_runs, guild
// sharing reason/reasons/source and ids that only sort, and the whole guild section while the switch is off.
const sharingLeaky: GuildSharing = { ...SHARE, reason: SECRET, reasons: [TOKEN], source: PATH, received_at: 1, expires_at: 2 };
const STRIPPED: CoachContext = {
  cooldowns: { view: { found: true, name: PATH, generated_at: '2026-12-07T17:00:00Z', error: '', rows: [{ ...row('Arbrook', 'Mooncloth', 0, null), shared_group: REFRESH },
    row('Rosandale', MATE, 0, MATE), row(MATE, TOKEN, 1796677200, SECRET)] }, error: null },
  raid: { view: { found: true, name: PATH, generated_at: '2026-12-07T15:00:00Z', error: '', characters: [
    { ...raider('Arbrook', null), instance_runs: { scanned_at: RUN, runs: [{ name: RUN, entered: 1796600000, left: null, level: 60, xp: null }] } },
    { ...raider('Rosandale', MATE), attune_guide_steps_raw: { scanned_at: MATE, entries: [{ attunement: MATE, stops: [SECRET] }] } }] }, error: null },
  addons: [{ id: REFRESH, name: 'GoldfixMaps', version: '2.1.0' }], sharing: { view: sharingLeaky, error: null }, guild: true };
const FAILED: CoachContext = { cooldowns: { view: null, error: `${TOKEN} at ${PATH}` },
  raid: { view: { found: true, name: PATH, generated_at: '2026-12-07T15:00:00Z', characters: [raider('Arbrook', MATE)], error: REFRESH }, error: null },
  addons: null, sharing: { view: { ...sharingLeaky, state: 'error' }, error: SECRET }, guild: true };
const GUILD_OFF: CoachContext = { ...CTX, sharing: { view: { ...sharingLeaky, observed_at: OBSERVED }, error: null }, guild: false };
const LEAKY_VIEW: SkillsView = { ...VIEW, name: PATH, characters: [arbrook, { ...rosandale, display_name: MATE, professions: [{ name: SECRET, skill: 1, max: 300 }] }] };

describe('canary leak eval', () => {
  it('canaries only in non-outbound or stripped fields never reach the outbound turn', () => {
    for (const [label, context] of [['stripped', STRIPPED], ['failed reads', FAILED], ['guild off', GUILD_OFF]] as [string, CoachContext][]) {
      const turn = prepareTodayTurn(LEAKY_VIEW, arbrook, NOW, context, FINDINGS);
      expect([label, scanPreparedTurnForCanaries(turn, CANARIES)]).toEqual([label, CLEAN]);
    }
    expect(prepareTodayTurn(LEAKY_VIEW, arbrook, NOW, STRIPPED).pack.manifest.facts.map(fact => fact.id)).toEqual(['S1', 'C1', 'R1', 'R2', 'R3', 'A1', 'G1']);
    expect(request).not.toHaveBeenCalled();
  });
  it('a canary in an outbound field is caught, alone, even where only the pack JSON holds it', () => {
    const PROF = 'C:\\Users\\user\\CANARY_PROFESSION';
    const named = { ...arbrook, display_name: 'CANARY_CHARACTER_NAME' }, crafter = { ...arbrook, professions: [{ name: PROF, skill: 1, max: 300 }] };
    const saved = { ...CTX, cooldowns: { view: { ...CTX.cooldowns.view!, rows: [row('Arbrook', 'CANARY_SAVED_COOLDOWN', 0, null)] }, error: null } };
    const cases: [PreparedTurn, string][] = [[prepareTodayTurn({ ...VIEW, characters: [named] }, named, NOW, CTX), 'CANARY_CHARACTER_NAME'],
      [prepareTodayTurn({ ...VIEW, characters: [crafter] }, crafter, NOW, CTX), PROF], [prepareTodayTurn(VIEW, arbrook, NOW, saved), 'CANARY_SAVED_COOLDOWN'],
      [prepareTodayTurn(VIEW, arbrook, NOW, { ...GUILD_OFF, guild: true }), OBSERVED],
      [prepareTodayTurn(VIEW, arbrook, NOW, CTX, [{ ...FINDINGS[0], summary: 'CANARY_FINDING_TEXT' }]), 'CANARY_FINDING_TEXT']];
    for (const [turn, canary] of cases) expect(scanPreparedTurnForCanaries(turn, [...CANARIES, canary])).toMatchObject({ leaked: [canary], clean: false });
    for (const [turn, canary] of cases.slice(3)) expect([canary, turn.copy_text.includes(canary)]).toEqual([canary, false]); // only in the pack JSON
    expect(scanPreparedTurnForCanaries(cases[2][0], ['CANARY_SAVED_COOLDOWN']).matchCount).toBe(4); // copy_text, first_input, pack, chatRequestForTurn
  });
  it('parts are scanned one by one: a canary spanning two parts is no leak; one in several parts is listed once, counts summed', () => {
    const turn = build(CASES[0]), { copy_text, chat_request } = turn;
    const span = `${copy_text.slice(-4)}\n${chat_request.instructions.slice(0, 3)}`; // the real copy_text / instructions boundary
    const parts = [copy_text, chat_request.instructions, chat_request.first_input, JSON.stringify(turn.pack), JSON.stringify(chat_request)];
    expect([span.length, parts.some(part => part.includes(span) || part.includes(JSON.stringify(span).slice(1, -1)))]).toEqual([8, false]);
    expect(scanPreparedTurnForCanaries(turn, [span])).toEqual(CLEAN);
    const cyclic: Record<string, unknown> = { a: 'CANARY_END', b: 'CANARY_START' }; cyclic.self = cyclic; // per-key pack parts
    expect(scanPreparedTurnForCanaries({ pack: cyclic } as unknown as PreparedTurn, ['CANARY_END"\n"CANARY_START', 'CANARY_END'])).toEqual(
      { leaked: ['CANARY_END'], clean: false, matchCount: 1 });
    const spread = { copy_text: `${TOKEN} ${TOKEN}`, chat_request: { instructions: REFRESH, first_input: `${TOKEN.toLowerCase()} ${REFRESH}` } };
    expect(scanPreparedTurnForCanaries(spread as unknown as PreparedTurn, [REFRESH, TOKEN, SECRET])).toEqual(
      { leaked: [REFRESH, TOKEN], clean: false, matchCount: 5 }); // canaries order, not part order; 2 + 3 summed
    const saved = scanPreparedTurnForCanaries(turn, ['Mooncloth']), sum = parts.reduce((n, part) => n + scanForCanaryLeaks(part, ['Mooncloth']).matchCount, 0);
    expect([saved.leaked, saved.matchCount]).toEqual([['Mooncloth'], sum]);
  });
  it('a malformed, null or partial turn never throws and scans whatever could be read', () => {
    const cyclic: Record<string, unknown> = { character: TOKEN }; cyclic.self = cyclic;
    const trap = { pack: { get segments(): unknown { throw new Error('boom'); }, character: TOKEN } };
    for (const turn of [null, undefined, 0, 'turn', {}, { pack: null }, { pack: {} }, { pack: { segments: { rules: 1 } } }, { chat_request: null }])
      expect(scanPreparedTurnForCanaries(turn as unknown as PreparedTurn, CANARIES)).toEqual(CLEAN);
    const partial = { pack: { segments: { rules: 'r' } } } as unknown as PreparedTurn; // chatRequestForTurn would add the word undefined
    expect(scanPreparedTurnForCanaries(partial, ['undefined'])).toEqual(CLEAN);
    for (const turn of [{ copy_text: TOKEN }, { chat_request: { instructions: TOKEN } }, { chat_request: { first_input: `x ${TOKEN}` } }, { pack: cyclic }, trap,
      { pack: { segments: { rules: 'r', brief: TOKEN, ask: 'a' } } }])
      expect(scanPreparedTurnForCanaries(turn as unknown as PreparedTurn, CANARIES)).toMatchObject({ leaked: [TOKEN], clean: false });
  });
});

describe('scanForCanaryLeaks', () => {
  it('finds exact, case-insensitive, URL-encoded and JSON-escaped copies', () => {
    expect(scanForCanaryLeaks(`a ${TOKEN} b ${TOKEN}`, [TOKEN])).toEqual({ leaked: [TOKEN], clean: false, matchCount: 2 });
    expect(scanForCanaryLeaks(`Bearer ${TOKEN.toLowerCase()}`, [TOKEN])).toEqual({ leaked: [TOKEN], clean: false, matchCount: 1 });
    for (const text of [`?file=${encodeURIComponent(PATH)}`, `?file=${encodeURIComponent(PATH).toLowerCase()}`, JSON.stringify({ file: PATH }), JSON.stringify(PATH).toUpperCase()])
      expect([text, scanForCanaryLeaks(text, [PATH])]).toEqual([text, { leaked: [PATH], clean: false, matchCount: 1 }]);
    expect(scanForCanaryLeaks(JSON.stringify(['CANARY "QUOTED"\n']), ['CANARY "QUOTED"\n']).leaked).toEqual(['CANARY "QUOTED"\n']);
    expect(scanForCanaryLeaks(`x=${encodeURIComponent('CANARY_ØRE')}`, ['CANARY_ØRE']).leaked).toEqual(['CANARY_ØRE']);
    expect(scanForCanaryLeaks(JSON.stringify('CANARY_TRAIL\\'), ['CANARY_TRAIL\\']).matchCount).toBe(1); // overlapping forms count once
    expect(scanForCanaryLeaks('nothing to see', CANARIES)).toEqual(CLEAN);
  });
  it('lists distinct canaries in the order of the canaries list, duplicates once', () => {
    expect(scanForCanaryLeaks(`${REFRESH} then ${TOKEN}`, [TOKEN, 'CANARY_ABSENT', REFRESH, TOKEN, REFRESH])).toEqual({ leaked: [TOKEN, REFRESH], clean: false, matchCount: 2 });
    expect(scanForCanaryLeaks(TOKEN, [TOKEN, TOKEN.toLowerCase()])).toEqual({ leaked: [TOKEN, TOKEN.toLowerCase()], clean: false, matchCount: 2 }); // distinct strings
    expect(scanForCanaryLeaks(TOKEN, [])).toEqual(CLEAN);
  });
  it('skips empty, whitespace-only and non-string canaries; a non-array list or non-string text never throws', () => {
    const text = `   \t\n 5 null undefined [object Object] ${TOKEN}`;
    expect(scanForCanaryLeaks(text, ['', '   ', '\t\n', null, 5, {}, undefined, [TOKEN]] as unknown as string[])).toEqual(CLEAN);
    const { proxy, revoke } = Proxy.revocable([TOKEN], {}); revoke();
    for (const list of [TOKEN, { 0: TOKEN, length: 1 }, null, undefined, 5, new Set([TOKEN]), proxy]) expect(scanForCanaryLeaks(text, list as unknown as string[])).toEqual(CLEAN);
    for (const odd of [undefined, null, 5, {}, new String(TOKEN), [TOKEN]]) expect(scanForCanaryLeaks(odd as unknown as string, [TOKEN])).toEqual(CLEAN);
    const throwing = [TOKEN]; Object.defineProperty(throwing, 1, { get() { throw new Error('boom'); } }); throwing[2] = REFRESH;
    expect(scanForCanaryLeaks(`${TOKEN} ${REFRESH}`, throwing)).toEqual({ leaked: [TOKEN], clean: false, matchCount: 1 }); // the read stops at the throw
    expect(scanForCanaryLeaks('CANARY_\uD800 lone', ['CANARY_\uD800'])).toEqual({ leaked: ['CANARY_\uD800'], clean: false, matchCount: 1 });
  });
  it('a hole never reads a canary inherited from Array.prototype', () => {
    const proto = Array.prototype as unknown as Record<number, unknown>;
    proto[0] = TOKEN;
    try {
      const deleted = [SECRET, REFRESH]; delete deleted[0];
      for (const list of [[, REFRESH], Object.assign([, REFRESH], { length: 3 }), deleted, new Array(2)] as string[][])
        expect(scanForCanaryLeaks(`${TOKEN} ${SECRET} ${REFRESH}`, list).leaked).toEqual(1 in list ? [REFRESH] : []);
    } finally {
      delete proto[0];
    }
    expect(Object.hasOwn(Array.prototype, 0)).toBe(false);
  });
  it('the report and its list are frozen; inputs are not changed; same input, same report', () => {
    const canaries = [TOKEN, REFRESH], before = [...canaries], report = scanForCanaryLeaks(TOKEN, canaries) as unknown as Record<string, any>;
    expect([Object.isFrozen(report), Object.isFrozen(report.leaked), canaries, Object.isFrozen(canaries)]).toEqual([true, true, before, false]);
    expect(() => { report.clean = true; }).toThrow(TypeError);
    expect(() => { report.leaked.push(SECRET); }).toThrow(TypeError);
    expect(scanForCanaryLeaks(TOKEN, canaries)).toEqual(report);
    const turn = build(CASES[0]), scanned = scanPreparedTurnForCanaries(turn, canaries);
    expect([Object.isFrozen(scanned), Object.isFrozen(scanned.leaked), turn, canaries]).toEqual([true, true, build(CASES[0]), before]);
  });
  it('coachCanary.ts is pure: no clock, DOM, storage, network, timer or IPC call, and no dependency', () => {
    expect(source).not.toMatch(/\bDate\b|\bwindow\b|document|navigator|localStorage|sessionStorage|fetch|XMLHttpRequest|WebSocket|setTimeout|setInterval|\brequest\b|invoke|from '\.\/api'/);
    expect([...source.matchAll(/^import .* from '([^']+)';$/gm)].map(m => m[1])).toEqual(['./coachPack']);
    expect(source).toMatch(/Object\.prototype\.hasOwnProperty\.call\(canaries, i\)/);
  });
});
