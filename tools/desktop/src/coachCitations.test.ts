import { describe, expect, it, vi } from 'vitest';
const request = vi.hoisted(() => vi.fn());
vi.mock('./api', () => ({ request })); // cooldowns.ts imports it; checking citations must never call it
import { extractCitationIds, verifyCoachCitations, type VerifiedCoachReply } from './coachCitations';
import { prepareTodayTurn, type PreparedTurn } from './coachPack';
import type { CoachContext } from './coachContext';
import type { CooldownRow } from './cooldowns';
import type { GuildSharing } from './GuildSharingStatus';
import type { SkillsCharacter, SkillsView } from './skills';
import schema from '../../coach/pack.schema.json';
import source from './coachCitations.ts?raw';

// Synthetic names and times only. The full turn holds S1, C1, C2, R1, R3, A1 and G1; with guild off it has no G1.
const NOW = Date.parse('2026-12-07T18:00:00Z');
const shaman: SkillsCharacter = { display_name: 'Testa Shaman', updated: 1796600000, professions: [{ name: 'Leatherworking', skill: 300, max: 300 }],
  history: [{ date: '2026-12-04', gold_copper: 1650000, skills: null }] };
const VIEW: SkillsView = { found: true, name: 'profession-skills.json', generated_at: '2026-12-07T15:00:00Z', characters: [shaman], error: '' };
const row = (name: string, ready_at: number, scanned_at: string | null): CooldownRow =>
  ({ character: 'Testa Shaman', name, spell_id: 1, item_id: null, shared_group: null, ready_at, dur: null, scanned_at });
const SHARE = { state: 'sharing', reason: null, source: null, observed_at: '2026-12-07T15:00:00Z', received_at: null, expires_at: null } as GuildSharing;
const CTX: CoachContext = {
  cooldowns: { view: { found: true, name: 'c.json', generated_at: '2026-12-07T17:00:00Z', error: '', rows: [row('Salt Shaker', 1796677200, '2026-11-30 11:00 CT'), row('Mooncloth', 0, null)] }, error: null },
  raid: { view: { found: true, name: 'r.json', generated_at: '2026-12-07T15:00:00Z', error: '', characters: [{ display_name: 'Testa Shaman',
    durability_min: { fraction: 0.5, scanned_at: '2026-11-23 02:53 CT' }, bags: null, attune_guide_steps_raw: { scanned_at: null, entries: [] }, instance_runs: null }] }, error: null },
  addons: [{ id: 'a', name: 'GoldfixMaps', version: '2.1.0' }], sharing: { view: SHARE, error: null }, guild: true };
const FULL = prepareTodayTurn(VIEW, shaman, NOW, CTX), NO_GUILD = prepareTodayTurn(VIEW, shaman, NOW, { ...CTX, guild: false });
const turnWith = (facts: unknown) => ({ pack: { manifest: { facts } } }) as unknown as PreparedTurn;
const NONE: VerifiedCoachReply = { citedFactIds: [], validFactIds: [], unknownFactIds: [], totalCitations: 0, unknownCount: 0, hasCitations: false, allCitationsValid: true, badge: 'no_citations' };

describe('verifyCoachCitations', () => {
  it('a reply citing facts in the turn is verified', () => {
    expect(FULL.pack.manifest.facts.map(fact => fact.id)).toEqual(['S1', 'C1', 'C2', 'R1', 'R3', 'A1', 'G1']);
    expect(verifyCoachCitations('Train first [S1], then craft Salt Shaker [C2].', FULL)).toEqual({ citedFactIds: ['S1', 'C2'], validFactIds: ['S1', 'C2'],
      unknownFactIds: [], totalCitations: 2, unknownCount: 0, hasCitations: true, allCitationsValid: true, badge: 'verified' });
    expect(verifyCoachCitations('[S1] [C1] [C2] [R1] [R3] [A1] [G1]', FULL).validFactIds).toEqual(['S1', 'C1', 'C2', 'R1', 'R3', 'A1', 'G1']);
  });
  it('an id not in the turn, or from a trimmed section, is unknown and makes the reply unverified', () => {
    expect(verifyCoachCitations('Craft [C2], and [C9] is ready too.', FULL)).toEqual({ citedFactIds: ['C2', 'C9'], validFactIds: ['C2'],
      unknownFactIds: ['C9'], totalCitations: 2, unknownCount: 1, hasCitations: true, allCitationsValid: false, badge: 'unverified' });
    expect(NO_GUILD.pack.manifest.facts.map(fact => fact.id)).not.toContain('G1');
    expect(verifyCoachCitations('Your guild is sharing [G1].', NO_GUILD)).toMatchObject({ validFactIds: [], unknownFactIds: ['G1'], unknownCount: 1, badge: 'unverified' });
    expect(verifyCoachCitations('[S10] [C20] [R2] [A2] [G2]', FULL)).toMatchObject({ validFactIds: [], unknownFactIds: ['S10', 'C20', 'R2', 'A2', 'G2'], badge: 'unverified' });
  });
  it('no citations, an empty, whitespace or non-string reply gives no_citations', () => {
    for (const reply of ['Craft Salt Shaker tonight.', '', '   \n\t\r\n', undefined, null, 5, {}, ['[S1]'], new String('[S1]')])
      expect(verifyCoachCitations(reply as string, FULL)).toEqual(NONE);
  });
  it('repeats count toward totalCitations, appear once and keep first-seen order', () => {
    expect(verifyCoachCitations('[C2] then [C9] then [S1], again [C2] [C9] [C2].', FULL)).toEqual({ citedFactIds: ['C2', 'C9', 'S1'], validFactIds: ['C2', 'S1'],
      unknownFactIds: ['C9'], totalCitations: 6, unknownCount: 1, hasCitations: true, allCitationsValid: false, badge: 'unverified' });
  });
  it('sparse or malformed facts and malformed turns never throw and never make a hole valid', () => {
    const holes: unknown[] = [{ id: 'S1' }, , { id: 'C2' }]; const deleted = [{ id: 'S1' }, { id: 'C1' }]; delete deleted[1];
    const inherited = Object.create({ id: 'C1' }), odd = [null, 7, 'C1', ['C1'], { id: 1 }, { id: 'c1' }, { id: 'C1\n' }, { id: 'X1' }, inherited, { id: 'S1' }];
    const cases: [unknown, string[]][] = [[holes, ['S1', 'C2']], [new Array(3), []], [Object.assign([{ id: 'S1' }], { length: 3 }), ['S1']], [deleted, ['S1']],
      [odd, ['S1']], [{ 0: { id: 'S1' }, length: 1 }, []], ['S1', []], [null, []], [undefined, []]];
    for (const [facts, valid] of cases) expect([facts, verifyCoachCitations('[S1] [C1] [C2] [undefined]', turnWith(facts)).validFactIds]).toEqual([facts, valid]);
    const trap = { pack: { manifest: { get facts(): unknown { throw new Error('boom'); } } } };
    for (const turn of [null, undefined, 0, 'turn', {}, { pack: null }, { pack: {} }, { pack: { manifest: 'm' } }, { pack: { manifest: null } }, trap])
      expect(verifyCoachCitations('[S1] [C2]', turn as unknown as PreparedTurn)).toMatchObject({ validFactIds: [], unknownFactIds: ['S1', 'C2'], badge: 'unverified' });
  });
  it('a hole never reads a fact inherited from Array.prototype', () => {
    const proto = Array.prototype as unknown as Record<number, unknown>;
    proto[0] = { id: 'S1' };
    proto[2] = { id: 'G1' };
    try {
      const holes: unknown[] = [, { id: 'C2' }], padded = Object.assign([, { id: 'C2' }], { length: 3 }), deleted = [{ id: 'S1' }, { id: 'C2' }];
      delete deleted[0];
      for (const facts of [holes, padded, deleted, new Array(3)])
        expect(verifyCoachCitations('[S1] [G1]', turnWith(facts))).toMatchObject({ validFactIds: [], unknownFactIds: ['S1', 'G1'], unknownCount: 2, badge: 'unverified' });
      expect(verifyCoachCitations('[S1] [C2]', turnWith(holes))).toMatchObject({ validFactIds: ['C2'], unknownFactIds: ['S1'], badge: 'unverified' });
    } finally {
      delete proto[0];
      delete proto[2];
    }
    expect(Object.hasOwn(Array.prototype, 0) || Object.hasOwn(Array.prototype, 2)).toBe(false);
  });
  it('the result and its arrays are frozen; the reply and turn are not changed; the same input gives the same result', () => {
    const facts = [{ id: 'S1' }, { id: 'C2' }], turn = turnWith(facts), before = structuredClone(facts);
    const result = verifyCoachCitations('[S1] [C9]', turn) as unknown as Record<string, any>;
    expect([Object.isFrozen(result), Object.isFrozen(result.citedFactIds), Object.isFrozen(result.validFactIds), Object.isFrozen(result.unknownFactIds)]).toEqual([true, true, true, true]);
    expect(() => { result.badge = 'verified'; }).toThrow(TypeError);
    expect(() => { result.unknownFactIds.pop(); }).toThrow(TypeError);
    expect([facts, Object.isFrozen(facts), verifyCoachCitations('[S1] [C9]', turn)]).toEqual([before, false, result]);
    expect(verifyCoachCitations('[S1] [G1]', FULL)).toEqual(verifyCoachCitations('[S1] [G1]', prepareTodayTurn(VIEW, shaman, NOW, CTX)));
    expect(Object.isFrozen(verifyCoachCitations('', FULL).citedFactIds)).toBe(true);
    expect(request).not.toHaveBeenCalled();
  });
});

describe('extractCitationIds', () => {
  it('returns every citation in order, repeats kept; ids follow the schema fact id pattern, case-sensitive', () => {
    expect(extractCitationIds('[S1] then [C2] and [R1], [A1], [G1], [C2], [C10]')).toEqual(['S1', 'C2', 'R1', 'A1', 'G1', 'C2', 'C10']);
    for (const text of ['[c2]', '[X1]', '[C]', '[ C2 ]', '[C2 ]', '[ C2]', '[C2', 'C2]', '[C-2]', '[C2a]', '[SC1]', '[1]', '[C\n2]', '[C2\n]', '[C２]', '(C2)', '{C2}'])
      expect([text, extractCitationIds(text)]).toEqual([text, []]);
    expect(extractCitationIds('[[C2]] [Tip: [S1]] Ünïcødé 😀[A1]')).toEqual(['C2', 'S1', 'A1']);
    expect(schema.$defs.fact.properties.id.pattern).toBe(schema.$defs.finding.properties.fact_ids.items.pattern); // the two schema homes agree
  });
  it('an empty, whitespace or non-string reply gives []', () => {
    for (const reply of ['', ' ', '\r\n\t', undefined, null, 42, { text: '[S1]' }]) expect(extractCitationIds(reply as string)).toEqual([]);
  });
  it('skips fenced code: backticks or tildes, a longer closing fence, an unclosed fence, CRLF and lone CR', () => {
    expect(extractCitationIds('[S1]\n```ts\nx = [C9]\n```\n[C2]')).toEqual(['S1', 'C2']);
    expect(extractCitationIds('[S1]\r\n  ~~~~\r\n[C9]\r\n~~~\r\n``` \r\n[C8]\r\n~~~~~ \r\n[C2]\r\n')).toEqual(['S1', 'C2']); // ~~~ and ``` do not close ~~~~
    expect(extractCitationIds('[S1]\r````\r[C9]\r````\r[C2]')).toEqual(['S1', 'C2']);
    expect(extractCitationIds('[S1]\n```\n[C9]\n``` not a close\n[C8]')).toEqual(['S1']); // unclosed runs to the end
    expect(extractCitationIds('\t~~~\n[C9]')).toEqual([]);
    expect(extractCitationIds('```x``` is inline code [C2]\n``[S1]``')).toEqual(['C2']); // a backtick fence never has a backtick after it
  });
  it('skips inline code spans of N backticks up to the next run of exactly N; an unmatched run is literal', () => {
    expect(extractCitationIds('Use `[C9]` here [C2]')).toEqual(['C2']);
    expect(extractCitationIds('``a ` [C9] b`` [S1] ```[C8]``` [A1]')).toEqual(['S1', 'A1']);
    expect(extractCitationIds('`multi\n[C9] line` [S1]\r\n`also\r\n[C8]` [G1]')).toEqual(['S1', 'G1']);
    expect(extractCitationIds('an unmatched `` run [S1] then `[C9]` [A1]')).toEqual(['S1', 'A1']); // `` has no partner of two, so it is literal
    expect(extractCitationIds('``` [S1] ``')).toEqual(['S1']);
    expect(extractCitationIds('`[C9]\n```\n[C8]\n```\n[S1]`')).toEqual(['C9', 'S1']); // a span cannot cross a fence, so these backticks are literal
  });
  it('skips a link or image whose label is one citation; a space before ( still counts', () => {
    expect(extractCitationIds('[C9](https://example.com) ![C8](x.png) [C7][ref] [C2] (see) [S1]. [R1]: done')).toEqual(['C2', 'S1', 'R1']);
    expect(extractCitationIds('[see [C2]](https://example.com) [C2]!(x)')).toEqual(['C2', 'C2']);
  });
  it('skips a citation directly after a backslash', () => {
    expect(extractCitationIds('\\[C9] and [C2] and \\\\[C8] and \\ [S1]')).toEqual(['C2', 'S1']);
  });
  it('stays fast on a huge reply full of unmatched backtick runs', () => {
    const text = Array.from({ length: 20000 }, (_, i) => '`'.repeat(1 + (i % 50)) + ' [S1] ').join('');
    expect(extractCitationIds(text).length).toBeGreaterThan(0);
  });
  it('returns every one of a huge number of citations without overflowing the stack', () => {
    const many = 200000, oneBlock = '[S1] '.repeat(many) + '[C9]';
    const ids = extractCitationIds(oneBlock);
    expect([ids.length, ids[0], ids[many - 1], ids[many]]).toEqual([many + 1, 'S1', 'S1', 'C9']);
    expect(verifyCoachCitations(oneBlock, FULL)).toMatchObject({ citedFactIds: ['S1', 'C9'], totalCitations: many + 1, badge: 'unverified' });
    expect(extractCitationIds(('[A1] '.repeat(many) + '\n```\n[C9]\n```\n').repeat(2)).length).toBe(2 * many); // across fence-split blocks
  });
});

describe('sources', () => {
  it('coachCitations.ts is pure, reads the fact id pattern from the schema, and imports only the schema and coachPack types', () => {
    expect(source).not.toMatch(/\bDate\b|\bwindow\b|document|navigator|localStorage|sessionStorage|fetch|XMLHttpRequest|WebSocket|setTimeout|setInterval|\brequest\b|invoke/);
    expect(source).toContain('$defs.fact.properties.id.pattern');
    expect(source).not.toContain('SCRAG');
    expect(source).not.toMatch(/\(\s*\.\.\.|\.apply\(/); // no list spread into call arguments: a huge reply would overflow the stack
    expect([...source.matchAll(/^import (.*) from '([^']+)';$/gm)].map(m => [m[1].startsWith('type '), m[2]])).toEqual([[false, '../../coach/pack.schema.json'], [true, './coachPack']]);
  });
});
