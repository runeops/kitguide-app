import { describe, expect, it, vi } from 'vitest';
const request = vi.hoisted(() => vi.fn());
vi.mock('./api', () => ({ request })); // cooldowns.ts imports it; preparing a turn must never call it
import { chatRequestForTurn, prepareTodayTurn, sha256Hex, sharedEntryFromTurn, type CoachFinding, type PreparedTurn } from './coachPack';
import { coachPrompt, sourceAge } from './coachPrompt';
import { CAP_BYTES, LEFT_OUT, contextSections, fitPrompt, type CoachContext } from './coachContext';
import { sharedEntry } from './sharedLog.ts';
import { formatGoldShort, latestGold, professionText } from './roster';
import { formatCt, type CooldownRow } from './cooldowns';
import type { GuildSharing } from './GuildSharingStatus';
import type { SkillsCharacter, SkillsView } from './skills';
import todayTemplate from '../../coach/templates/today.json';
import schema from '../../coach/pack.schema.json';
import source from './coachPack.ts?raw';

// The wording as it stood before the template moved to tools/coach, so a template edit shows up here.
const RULES = 'You are a coach for World of Warcraft: Forever. Give advice only: suggest what I could do next, and never automate gameplay or act in the game for me.';
const ASK = 'What is the next useful step for this character? Base it on the facts above, say Unknown for anything missing, and name the source and age.';
// The Copy prompt builder as it was before this slice, kept here to prove the delegated text is byte for byte the same.
function legacy(view: SkillsView, character: SkillsCharacter, nowMs: number, context?: CoachContext): string {
  const gold = latestGold(character.history);
  const professions = character.professions?.length ? character.professions.map((item, i) => `${i ? ', ' : 'Professions: '}${professionText(item)}`) : 'Professions: Unknown';
  const head = [RULES, '', `Character: ${character.display_name}`, professions, `Gold: ${gold === null ? 'Unknown' : `${formatGoldShort(gold.copper)} (${gold.date})`}`,
    `Last saved: ${character.updated === null ? 'Unknown' : formatCt(character.updated)}`, sourceAge(view, nowMs)];
  const tail = ['', ASK], twin = view.characters.filter(person => person.display_name === character.display_name).length > 1;
  return context ? fitPrompt(head, contextSections(context, character.display_name, nowMs, twin), tail) : [...head.map(line => [line].flat().join('')), ...tail].join('\n');
}

// Synthetic names and times only, noon CT on Mon, Dec 7. Each view's name is a path, which must never reach the pack.
const NOW = Date.parse('2026-12-07T18:00:00Z'), WEEK = '2026-11-30 11:00 CT';
const shaman: SkillsCharacter = { display_name: 'Testa Shaman', updated: 1796600000, professions: [{ name: 'Leatherworking', skill: 300, max: 300 }],
  history: [{ date: '2026-12-04', gold_copper: 1650000, skills: null }] };
const ghost: SkillsCharacter = { display_name: 'Testi Ghøst', updated: null, professions: null, history: null };
const VIEW: SkillsView = { found: true, name: 'C:\\Waypoint\\inbox\\profession-skills.json', generated_at: '2026-12-07T15:00:00Z', characters: [shaman, ghost], error: '' };
const row = (name: string, ready_at: number, scanned_at: string | null): CooldownRow =>
  ({ character: 'Testa Shaman', name, spell_id: 1, item_id: null, shared_group: null, ready_at, dur: null, scanned_at });
const SHARE = { state: 'sharing', reason: null, source: null, observed_at: '2026-12-07T15:00:00Z', received_at: null, expires_at: null } as GuildSharing;
const CTX: CoachContext = {
  cooldowns: { view: { found: true, name: 'c.json', generated_at: '2026-12-07T17:00:00Z', error: '', rows: [row('Salt Shaker', 1796677200, WEEK), row('Mooncloth', 0, null)] }, error: null },
  raid: { view: { found: true, name: 'r.json', generated_at: '2026-12-07T15:00:00Z', error: '', characters: [{ display_name: 'Testa Shaman',
    durability_min: { fraction: 0.5, scanned_at: '2026-11-23 02:53 CT' }, bags: null, attune_guide_steps_raw: { scanned_at: null, entries: [] }, instance_runs: null }] }, error: null },
  addons: [{ id: 'a', name: 'GoldfixMaps', version: '2.1.0' }], sharing: { view: SHARE, error: null }, guild: true };
const MISSING: CoachContext = { cooldowns: { view: null, error: '' }, raid: { view: null, error: null }, addons: null, sharing: { view: null, error: 'gone' }, guild: true };
const BIG = { ...CTX, addons: Array.from({ length: 900 }, (_, i) => ({ id: `${i}`, name: `Goldfix Addon ${i}`, version: '1.0.0' })) };
const many = { ...shaman, professions: Array.from({ length: 300 }, (_, i) => ({ name: `Testcraft, ${'Ø'.repeat(30)}, ${i}`, skill: 280, max: 300 })) };
const twins = { ...VIEW, characters: [shaman, { ...ghost, display_name: 'Testa Shaman' }] };
const CASES: [string, SkillsView, SkillsCharacter, CoachContext | undefined][] = [['no context', VIEW, shaman, undefined], ['no context, all Unknown', VIEW, ghost, undefined],
  ['full', VIEW, shaman, CTX], ['guild off', VIEW, shaman, { ...CTX, guild: false }], ['twins', twins, shaman, CTX], ['missing and failed reads', VIEW, ghost, MISSING],
  ['sections trimmed', VIEW, shaman, BIG], ['skills lines trimmed', { ...VIEW, characters: [many] }, many, CTX]];
const bytes = (text: string) => new TextEncoder().encode(text).length;
const allFrozen = (value: unknown): boolean => value === null || typeof value !== 'object' || (Object.isFrozen(value) && Object.values(value).every(allFrozen));
const turnOf = (name: string) => { const [, view, person, context] = CASES.find(([label]) => label === name)!; return prepareTodayTurn(view, person, NOW, context); };

describe('sha256Hex (FIPS 180-4)', () => {
  const webHex = async (text: string) => [...new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text)))].map(x => x.toString(16).padStart(2, '0')).join('');
  it('matches the published vectors, multi-byte UTF-8 and every padding boundary', async () => {
    expect(sha256Hex('')).toBe('e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855');
    expect(sha256Hex('abc')).toBe('ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad');
    expect(sha256Hex('abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq')).toBe('248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1');
    for (const text of ['Testi Ghøst € 😀', ...[55, 56, 63, 64, 65, 119, 120].map(n => 'ø'.repeat(n >> 1) + 'e'.repeat(n & 1)), 'x'.repeat(16384)])
      expect(sha256Hex(text)).toBe(await webHex(text));
  });
});

describe('prepareTodayTurn', () => {
  it('P1/P2/P3 and parity: Copy prompt text is byte for byte the old builder in every case, under 16 KB, with a sha256 pack_id', () => {
    for (const [label, view, person, context] of CASES) {
      const turn = prepareTodayTurn(view, person, NOW, context), { rules, brief, ask } = turn.pack.segments;
      expect([label, turn.copy_text, coachPrompt(view, person, NOW, context)]).toEqual([label, legacy(view, person, NOW, context), turn.copy_text]);
      expect([turn.copy_text, rules, ask, turn.pack.pack_id]).toEqual([[rules, brief, ask].join('\n\n'), RULES, ASK, `sha256:${sha256Hex(turn.copy_text)}`]);
      expect([bytes(turn.copy_text) <= CAP_BYTES, turn.pack.manifest.bytes, turn.chat_request]).toEqual([true, bytes(turn.copy_text), { instructions: rules, first_input: `${brief}\n\n${ask}` }]);
      expect([turn.pack.character, turn.pack.manifest.sources[0], allFrozen(turn)]).toEqual([person.display_name, { group: 'skills', line: sourceAge(view, NOW) }, true]);
      expect([label, sharedEntryFromTurn(turn)]).toEqual([label, sharedEntry(turn.copy_text, person.display_name)]);
    }
    expect(request).not.toHaveBeenCalled();
  });
  it('takes the cap, note, rules and ask from tools/coach/templates/today.json and fits the pack schema', () => {
    expect([CAP_BYTES, LEFT_OUT, todayTemplate.rules, todayTemplate.ask]).toEqual([16384, 'Some context was left out to keep this prompt under 16 KB.', RULES, ASK]);
    const { pack } = turnOf('full'), defs = schema.$defs;
    expect([pack.format, pack.schema_version, pack.intent, pack.template, Object.keys(pack), Object.keys(pack.segments), Object.keys(pack.manifest)])
      .toEqual(['kitguide-coach-pack', 1, todayTemplate.intent, todayTemplate.template, schema.required, schema.properties.segments.required, schema.properties.manifest.required]);
    expect([new RegExp(schema.properties.pack_id.pattern).test(pack.pack_id), new RegExp(schema.properties.built_at.pattern).test(pack.built_at)]).toEqual([true, true]);
    expect(pack.manifest.facts.every(fact => Object.keys(fact).join() === defs.fact.required.join() && defs.group.enum.includes(fact.group) && defs.origin.enum.includes(fact.origin))).toBe(true);
  });
  it('the manifest is built from the compiled sections: groups, origins, sources and each fact with its own save time', () => {
    const { pack } = turnOf('full');
    expect([pack.manifest.groups, pack.manifest.origins, pack.manifest.trimmed]).toEqual([['skills', 'cooldowns', 'raid_readiness', 'addons', 'guild'], ['own_addon', 'app_local', 'guild_core'], false]);
    expect(pack.manifest.facts.map(fact => [fact.id, fact.group, fact.origin, fact.observed_at])).toEqual([['S1', 'skills', 'own_addon', new Date(1796600000 * 1000).toISOString()],
      ['C1', 'cooldowns', 'own_addon', null], ['C2', 'cooldowns', 'own_addon', WEEK], ['R1', 'raid_readiness', 'own_addon', '2026-11-23 02:53 CT'],
      ['R3', 'raid_readiness', 'own_addon', null], ['A1', 'addons', 'app_local', null], ['G1', 'guild', 'guild_core', '2026-12-07T15:00:00Z']]); // C1 is Mooncloth: ready first
    expect(turnOf('full').copy_text).toContain(`- Salt Shaker: ready Mon, Dec 7, 3:00 PM CT (saved ${WEEK})`);
    expect(turnOf('guild off').pack.manifest).toMatchObject({ groups: ['skills', 'cooldowns', 'raid_readiness', 'addons'], origins: ['own_addon', 'app_local'] });
    expect(turnOf('guild off').pack.manifest.facts.map(fact => fact.id)).toEqual(['S1', 'C1', 'C2', 'R1', 'R3', 'A1']);
    expect(turnOf('twins').pack.manifest.facts.map(fact => fact.id)).toEqual(['S1', 'A1', 'G1']); // twin file facts cannot be told apart
    expect(turnOf('missing and failed reads').pack.manifest.facts).toEqual([{ id: 'S1', group: 'skills', origin: 'own_addon', observed_at: null }]);
    expect(turnOf('no context').pack.manifest).toMatchObject({ groups: ['skills'], origins: ['own_addon'], trimmed: false });
  });
  it('trimmed sections leave the manifest with their groups, origins, sources and facts; a trimmed skills list keeps skills only', () => {
    const cut = turnOf('sections trimmed').pack.manifest, head = turnOf('skills lines trimmed');
    expect([cut.trimmed, cut.groups, cut.origins, cut.sources.length, cut.facts.map(fact => fact.id)]).toEqual([true, ['skills', 'cooldowns', 'raid_readiness'], ['own_addon'], 3, ['S1', 'C1', 'C2', 'R1', 'R3']]);
    expect([head.pack.manifest.trimmed, head.pack.manifest.groups, head.pack.manifest.facts.map(fact => fact.id), head.pack.segments.brief.endsWith(LEFT_OUT)]).toEqual([true, ['skills'], ['S1'], true]);
  });
  it('a no-context prompt over 16 KB is cut like the context path instead of breaking the cap; under it the text is unchanged', () => {
    const huge = { ...shaman, professions: Array.from({ length: 900 }, (_, i) => ({ name: `Testcraft ${i}`, skill: 1, max: 300 })) }, view = { ...VIEW, characters: [huge] };
    const turn = prepareTodayTurn(view, huge, NOW);
    expect([bytes(legacy(view, huge, NOW)) > CAP_BYTES, bytes(turn.copy_text) <= CAP_BYTES, turn.pack.manifest.trimmed, turn.copy_text.endsWith(`${LEFT_OUT}\n\n${ASK}`)]).toEqual([true, true, true, true]);
    expect([turn.copy_text, sharedEntryFromTurn(turn)]).toEqual([coachPrompt(view, huge, NOW), sharedEntry(turn.copy_text, huge.display_name)]);
  });
  it('a saved name holding the 16 KB note sentence: the shared entry still matches the logged one, the manifest still says untrimmed', () => {
    const odd = { ...shaman, professions: [{ name: LEFT_OUT, skill: 1, max: 300 }] }, named = { ...shaman, display_name: `Testo ${LEFT_OUT}` };
    const oddAddon = { ...CTX, addons: [{ id: 'a', name: LEFT_OUT, version: '1.0.0' }] };
    for (const [view, person, context] of [[{ ...VIEW, characters: [odd] }, odd, undefined], [{ ...VIEW, characters: [odd] }, odd, CTX],
      [{ ...VIEW, characters: [named] }, named, CTX], [VIEW, shaman, oddAddon]] as [SkillsView, SkillsCharacter, CoachContext | undefined][]) {
      const turn = prepareTodayTurn(view, person, NOW, context), entry = sharedEntryFromTurn(turn);
      expect([turn.copy_text.includes(LEFT_OUT), turn.pack.manifest.trimmed, entry.trimmed, turn.copy_text]).toEqual([true, false, true, legacy(view, person, NOW, context)]);
      expect(entry).toEqual(sharedEntry(turn.copy_text, person.display_name));
    }
  });
  it('built_at is the UTC ISO time of now, or Unknown, with no clock read; the same inputs give the same pack', () => {
    for (const ms of [0, NOW, NOW + 0.9, -1, Date.UTC(2028, 1, 29, 23, 59, 59, 7), 253402300799999]) expect(prepareTodayTurn(VIEW, ghost, ms).pack.built_at).toBe(new Date(Math.trunc(ms)).toISOString());
    for (const ms of [NaN, Infinity, 253402300800000, -62167219200001, 8.64e15 + 1]) expect(prepareTodayTurn(VIEW, ghost, ms).pack.built_at).toBe('Unknown');
    expect(prepareTodayTurn(VIEW, shaman, NOW, CTX)).toEqual(turnOf('full'));
    expect(prepareTodayTurn(VIEW, shaman, NOW + 1, CTX).pack.pack_id).toBe(turnOf('full').pack.pack_id); // same text, same id
    expect(prepareTodayTurn(VIEW, shaman, NOW + 3600e3, CTX).pack.pack_id).not.toBe(turnOf('full').pack.pack_id);
  });
  it('is deeply frozen: a write anywhere throws in strict mode', () => {
    const turn = turnOf('full') as unknown as Record<string, any>;
    expect(() => { turn.copy_text = 'x'; }).toThrow(TypeError);
    expect(() => { turn.pack.segments.rules = 'x'; }).toThrow(TypeError);
    expect(() => { turn.pack.manifest.groups.push('guild'); }).toThrow(TypeError);
    expect(() => { turn.pack.manifest.facts[0].observed_at = null; }).toThrow(TypeError);
    expect(() => { turn.chat_request.first_input = 'x'; }).toThrow(TypeError);
    expect(() => { turn.pack.pre_diagnosis.push({}); }).toThrow(TypeError);
  });
  it('pre_diagnosis defaults to a frozen [] and keeps frozen copies of the findings given, leaving the caller\'s untouched', () => {
    expect([turnOf('full').pack.pre_diagnosis, Object.isFrozen(turnOf('full').pack.pre_diagnosis)]).toEqual([[], true]);
    const findings: CoachFinding[] = [{ id: 'cooldown-ready', severity: 'info', summary: 'Mooncloth is ready.', fact_ids: ['C1'] }, { id: 'bags-full', severity: 'warn', summary: 'Bags are full.', fact_ids: [] }];
    const before = structuredClone(findings), turn = prepareTodayTurn(VIEW, shaman, NOW, CTX, findings);
    expect([turn.pack.pre_diagnosis, turn.pack.pre_diagnosis === findings, turn.pack.pre_diagnosis[0] === findings[0], allFrozen(turn.pack.pre_diagnosis)]).toEqual([before, false, false, true]);
    (findings[0].fact_ids as string[]).push('C2'); findings.pop();
    expect([Object.isFrozen(findings), Object.isFrozen(findings[0]), turn.pack.pre_diagnosis]).toEqual([false, false, before]);
    expect(turn.copy_text).toBe(turnOf('full').copy_text); // findings never change the copied text or its id
  });
  it('a finding that does not fit the schema is refused with an error, never put in the pack; fitting ones pass in order', () => {
    const good: CoachFinding = { id: 'cooldown-ready', severity: 'info', summary: 'Mooncloth is ready.', fact_ids: ['C1'] };
    const FACT_ID = new RegExp(schema.$defs.finding.properties.fact_ids.items.pattern);
    for (const [bad, field] of [[{ fact_ids: ['X1'] }, 'fact_ids'], [{ fact_ids: ['C1', 'X1'] }, 'fact_ids'], [{ fact_ids: ['c1'] }, 'fact_ids'],
      [{ fact_ids: ['C1\n'] }, 'fact_ids'], [{ fact_ids: [1] }, 'fact_ids'], [{ fact_ids: 'C1' }, 'fact_ids'], [{ id: '' }, 'id'],
      [{ severity: 'error' }, 'severity'], [{ summary: '' }, 'summary']] as [Record<string, unknown>, string][]) {
      const finding = { ...good, ...bad } as unknown as CoachFinding;
      expect(() => prepareTodayTurn(VIEW, shaman, NOW, CTX, [good, finding])).toThrow(`pre_diagnosis[1].${field} does not fit the kitguide-coach-pack v1 schema`);
    }
    expect(() => prepareTodayTurn(VIEW, shaman, NOW, CTX, [null as unknown as CoachFinding])).toThrow('pre_diagnosis[0].id');
    // An empty slot in fact_ids (which every() skips) is refused, never spread into the pack as undefined; so is a hole in the list.
    const deleted = ['C1', 'C2']; delete deleted[1];
    for (const holes of [new Array<string>(1), Object.assign(['C1'], { length: 2 }), deleted, ['C1', , 'C2']] as string[][]) {
      expect(() => prepareTodayTurn(VIEW, shaman, NOW, CTX, [good, { ...good, fact_ids: holes }])).toThrow('pre_diagnosis[1].fact_ids does not fit');
    }
    expect(() => prepareTodayTurn(VIEW, shaman, NOW, CTX, Object.assign([good], { length: 2 }))).toThrow('pre_diagnosis[1].id does not fit');
    const fits = [good, { ...good, id: 'all', severity: 'warn', fact_ids: ['S1', 'C2', 'R3', 'A1', 'G1', 'C10'] }, { ...good, id: 'none', fact_ids: [] }] as CoachFinding[];
    const { pre_diagnosis } = prepareTodayTurn(VIEW, shaman, NOW, CTX, fits).pack;
    expect([pre_diagnosis, allFrozen(pre_diagnosis), pre_diagnosis.every(item => item.fact_ids.every(fact => FACT_ID.test(fact)))]).toEqual([fits, true, true]);
  });
});

describe('chatRequestForTurn', () => {
  it('P3: the same rules and brief; a question replaces only the closing ask, a blank one keeps it', () => {
    const turn: PreparedTurn = turnOf('full'), { rules, brief } = turn.pack.segments;
    const asked = chatRequestForTurn(turn, '  Should I craft tonight?\n');
    expect([asked, Object.isFrozen(asked)]).toEqual([{ instructions: rules, first_input: `${brief}\n\nShould I craft tonight?` }, true]);
    for (const blank of [undefined, '', '   ', '\n\t\u2028', 5 as unknown as string]) expect(chatRequestForTurn(turn, blank)).toEqual(turn.chat_request);
    expect(chatRequestForTurn(turn, 'Craft\r\nor\u2029raid?').first_input).toBe(`${brief}\n\nCraft or raid?`);
    expect(turn).toEqual(turnOf('full'));
  });
});

describe('sources', () => {
  it('coachPack.ts is pure: no clock, DOM, storage, network, timer or IPC call, and no new dependency', () => {
    expect(source).not.toMatch(/\bDate\b|\bwindow\b|document|navigator|localStorage|sessionStorage|fetch|XMLHttpRequest|WebSocket|setTimeout|setInterval|\brequest\b|invoke|from '\.\/api'/);
    expect([...source.matchAll(/^import .* from '([^']+)';$/gm)].map(m => m[1]).filter(spec => !spec.startsWith('.'))).toEqual([]);
  });
});
