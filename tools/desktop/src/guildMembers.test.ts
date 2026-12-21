import { describe, expect, it } from 'vitest';
import type { Action } from './api';
import apiSource from './api.ts?raw';
import { matrixRows } from './guildMatrix';
import { LOADING, REQUEST_REJECTED, ageFromMs, guildMembersView, type LocalPackage, type MembersView } from './guildMembers';
import source from './guildMembers.ts?raw';

const H = 3600 * 1000, DAY = 24 * H;
const mid = (n: number) => n.toString(16).padStart(2, '0').repeat(16);
type O = Record<string, unknown>;
const entry = (family: string, version: string | null, over: O = {}): O =>
  ({ family, version, managed: false, forever_compatible: true, ...(version === null ? { version_unknown_reason: 'no_version_line' } : {}), ...over });
const section = (entries: O[] | null, over: O = {}): O => ({ kind: 'addons.inventory', source: 'addon_files', confidence: 'verified',
  observed_at: '2026-12-21T12:00:00Z', age_ms: 3 * H, stale_band: 'fresh', unknown_reason: null, entries, ...over });
const sharer = (n: number, entries: O[] | null, over: O = {}, sec: O = {}): O =>
  ({ member_id: mid(n), is_self: false, sections: [section(entries, sec)], ...over });
const ready = (sharers: O[], over: O = {}): O => ({ state: 'ready', reason: null, next: null, served_at: 1, viewer_role: 'member', sharers, ...over });
const pkg = (id: string, name: string, version: string, folders: string[], family?: LocalPackage['family']): LocalPackage =>
  ({ id, name, version, folders, family });
const LOCAL = [pkg('p2', 'TestBags', '3.0', ['TestBags']), pkg('p1', 'GoldfixMaps', '', ['GoldfixMaps'])];
const localOnly = (packages: LocalPackage[] | null) => (packages ?? []).length === 0 ? [] :
  matrixRows(packages!).map(r => ({ key: r.key, label: r.name, local: true, cells: [],
    you: { text: r.cells.you.version ?? 'Unknown', meta: 'On this PC', unknown: r.cells.you.version === null } }));
const texts = (view: MembersView) => view.rows.map(r => [r.label, r.you.text, ...r.cells.map(c => c.text)]);

describe('api', () => {
  it('adds guild_matrix_view to the Action union', () => {
    const action: Action = 'guild_matrix_view';
    expect(apiSource.split('\n').find(line => line.startsWith('export type Action ='))).toContain(`'${action}'`);
  });
});

describe('M1 payload guard', () => {
  const good = () => ready([sharer(1, [entry('testbags', '1.0')]), sharer(2, [entry('goldfixmaps', '2.0')], { is_self: true })]);
  const withSharer = (over: O, sec: O = {}) => ready([sharer(1, [entry('testbags', '1.0')], over, sec)]);
  const withEntry = (over: O) => withSharer({}, { entries: [entry('testbags', '1.0', over)] });
  const BAD: [string, unknown][] = [
    ['null', null], ['array', []], ['string', 'ready'], ['symbol', Symbol('x')], ['no state', {}], ['number state', { state: 1 }],
    ['class instance', Object.assign(new (class X {})(), { state: 'off' })],
    ['served_at missing', { ...good(), served_at: undefined }], ['served_at negative', { ...good(), served_at: -1 }],
    ['served_at float', { ...good(), served_at: 1.5 }], ['served_at string', { ...good(), served_at: '1' }],
    ['served_at unsafe', { ...good(), served_at: 2 ** 53 }], ['viewer_role', { ...good(), viewer_role: 'guest' }],
    ['sharers not array', { ...good(), sharers: {} }], ['sharer not object', ready([null as never])],
    ['short id', withSharer({ member_id: mid(1).slice(1) })], ['uppercase id', withSharer({ member_id: mid(10).toUpperCase() })],
    ['non-hex id', withSharer({ member_id: 'g'.repeat(32) })], ['number id', withSharer({ member_id: 7 })],
    ['duplicate id', ready([sharer(1, []), sharer(1, [])])], ['two is_self', ready([sharer(1, [], { is_self: true }), sharer(2, [], { is_self: true })])],
    ['is_self string', withSharer({ is_self: 'true' })], ['is_self missing', withSharer({ is_self: undefined })],
    ['zero sections', withSharer({ sections: [] })], ['two sections', withSharer({ sections: [section([]), section([])] })],
    ['sections not array', withSharer({ sections: section([]) })], ['wrong kind', withSharer({}, { kind: 'addons.other' })],
    ['bad stale_band', withSharer({}, { stale_band: 'old' })], ['negative age_ms', withSharer({}, { age_ms: -1 })],
    ['string age_ms', withSharer({}, { age_ms: '5' })], ['bad source', withSharer({}, { source: 'chat' })],
    ['bad confidence', withSharer({}, { confidence: 'sure' })], ['observed_at number', withSharer({}, { observed_at: 5 })],
    ['bad unknown_reason', withSharer({}, { unknown_reason: 'gone', entries: null })],
    ['entries null, reason null', withSharer({}, { entries: null })], ['entries list, reason set', withSharer({}, { unknown_reason: 'unreadable' })],
    ['entries not array', withSharer({}, { entries: {} })],
    ['duplicate family', withSharer({}, { entries: [entry('testbags', '1'), entry('testbags', '2')] })],
    ['entry not object', withSharer({}, { entries: ['testbags'] })], ['uppercase family', withEntry({ family: 'TestBags' })],
    ['digits-only family', withEntry({ family: '123' })], ['long family', withEntry({ family: 'a'.repeat(81) })],
    ['empty version', withEntry({ version: '' })], ['long version', withEntry({ version: '1'.repeat(33) })],
    ['null version, no reason', withEntry({ version: null })], ['null version, bad reason', withEntry({ version: null, version_unknown_reason: 'gone' })],
    ['version with reason', withEntry({ version_unknown_reason: 'unreadable' })], ['managed string', withEntry({ managed: 'no' })],
    ['forever null, no reason', withEntry({ forever_compatible: null })], ['forever string', withEntry({ forever_compatible: 'yes' })],
    ['forever set with reason', withEntry({ unknown_reason: 'x' })],
    ['32-hex version', withEntry({ version: mid(5) })], ['uppercase 32-hex version', withEntry({ version: mid(5).toUpperCase() })],
    ['embedded 32-hex family', withEntry({ family: `x${mid(5)}` })],
  ];
  it('accepts a well-formed ready answer', () => {
    expect(guildMembersView(good(), LOCAL).state).toBe('ready');
    expect(guildMembersView(withEntry({ forever_compatible: null, unknown_reason: 'not_known' }), null).state).toBe('ready');
  });
  it.each(BAD)('rejects %s: retry, unreadable_answer, zero columns, local rows only', (_name, answer) => {
    const view = guildMembersView(answer, LOCAL);
    expect([view.state, view.reason, view.columns, view.showEmptyState]).toEqual(['retry', 'unreadable_answer', [], false]);
    expect(view.rows).toEqual(localOnly(LOCAL));
  });
});

describe('M2 answer -> view', () => {
  const unseen = "so other members' addons aren't shown.", retry = "Couldn't read your guild's addons. Your column stays. Try Check again.";
  const failed = "Couldn't read your guild's addons. Your column stays.";
  const key = (word: string) => `Guild addons can't be read: this PC's guild key is ${word}. See Guild pairing.`;
  const ROWS: [unknown, string, string | null, string | null, boolean, string | null][] = [
    [LOADING, 'loading', "Checking your guild's addons…", 'status', true, null],
    ...['hub_not_configured', 'not_https', 'query_in_url', 'other_off'].map(r => [{ state: 'off', reason: r }, 'off', null, null, true, null] as never),
    ...['reader_disabled', 'reader_unavailable'].map(r => [{ ...ready([sharer(1, [entry('hubonly', '7.7')])]), state: 'off', reason: r },
      'hidden', 'Guild addons from the guild hub are turned off. Your column stays.', 'notice', false, null] as never),
    [{ state: 'not_paired', reason: 'not_paired' }, 'not_paired', null, null, true, null],
    [{ state: 'key_corrupt', reason: 'key_corrupt' }, 'key', key('corrupt'), 'notice', true, null],
    [{ state: 'key_unavailable', reason: 'key_unavailable' }, 'key', key('unavailable'), 'notice', true, null],
    [{ state: 'signed_out', reason: 'auth_revoked' }, 'signed_out',
      "You're signed out of the guild hub, so other members' addons aren't shown. Pair this PC again in Guild pairing.", 'notice', false, null],
    [{ state: 'member_pending', reason: 'member_pending' }, 'pending', `Your guild membership isn't approved yet, ${unseen}`, 'notice', false, null],
    [{ state: 'member_suspended', reason: 'member_suspended' }, 'suspended', `Your guild membership is suspended, ${unseen}`, 'notice', false, null],
    [{ state: 'refused', reason: 'forget_pending' }, 'forget',
      `Leave and forget me hasn't finished, ${unseen} Finish it in Leave and forget me below.`, 'notice', false, null],
    [{ state: 'refused', reason: 'guild_closed' }, 'closed', `This guild is closed, ${unseen}`, 'notice', false, null],
    [{ state: 'refused', reason: 'matrix_too_large' }, 'too_large', "Your guild's addon list is too large to show. Your column stays.", 'error', false, null],
    ...[['refused', 'clock_invalid'], ['refused', 'other'], ['brand_new', 'forget_pending'], ['constructor', 'x'], ['__proto__', 'y']].map(([s, r]) =>
      [{ state: s, reason: r }, 'refused', 'The guild hub refused the guild addon list. Your column stays.', 'error', false, r] as never),
    ...['network_error', 'unreadable_response', 'auth_stale', 'internal_error'].map(r =>
      [{ state: 'unknown', reason: r, next: 'retry', http_status: 500 }, 'retry', retry, 'error', false, null] as never),
    [REQUEST_REJECTED, 'retry', retry, 'error', false, null],
    ...['pairing_state_unreadable', 'state_busy', 'matrix_failed'].map(r => [{ state: 'error', reason: r }, 'error', failed, 'error', false, r] as never),
    [ready([sharer(2, [entry('hubonly', '7.7')], { is_self: true })]), 'ready_alone', 'No other members share their addons yet.', 'status', false, null],
    [ready([sharer(1, [entry('hubonly', '7.7')])]), 'ready',
      "Members are listed as Member A, Member B and so on. The guild hub doesn't share names.", 'status', false, null],
  ];
  it('covers all 16 views', () => expect(new Set(ROWS.map(r => r[1])).size).toBe(16));
  it.each(ROWS)('%j -> %s', (answer, state, note, noteKind, showEmptyState, details) => {
    const view = guildMembersView(answer, LOCAL);
    expect({ state: view.state, note: view.note, noteKind: view.noteKind, showEmptyState: view.showEmptyState, details: view.details })
      .toEqual({ state, note, noteKind, showEmptyState, details });
    if (state !== 'ready') expect([view.columns, view.rows]).toEqual([[], localOnly(LOCAL)]);
    if (state === 'hidden' || state === 'ready_alone') expect(JSON.stringify(view)).not.toMatch(/hubonly|7\.7|[0-9a-f]{32}/);
  });
  it('keeps only a short code as reason, never an id', () => {
    expect(guildMembersView({ state: 'error', reason: mid(3) }, null)).toMatchObject({ reason: null, details: null });
    expect(guildMembersView({ state: 'error', reason: { x: 1 } }, null)).toMatchObject({ reason: null, details: null });
    for (const state of ['error', 'refused', 'unknown', 'off']) for (const reason of [`x${mid(3)}`, `${mid(3)}_y`, `a_${mid(3)}_b`]) {
      const view = guildMembersView({ state, reason }, LOCAL);
      expect([view.reason, view.details, JSON.stringify(view)]).toEqual([null, null, expect.not.stringMatching(/[0-9a-f]{32}/i)]);
    }
    const alone = guildMembersView(ready([sharer(1, [], { is_self: true })], { reason: `x${mid(3)}` }), null);
    expect([alone.state, alone.reason]).toEqual(['ready_alone', null]);
    expect(guildMembersView({ state: 'unknown', reason: 'network_error' }, null)).toMatchObject({ reason: 'network_error', rows: [] });
    expect(guildMembersView(REQUEST_REJECTED, null).reason).toBe('request_rejected');
  });
});

describe('M3 columns and labels', () => {
  const order = Array.from({ length: 28 }, (_, i) => (i * 11) % 28 + 1);
  const answer = ready([...order.map(n => sharer(n, [entry('testbags', `v${n}`)])), sharer(200, [entry('testbags', 'self-9'), entry('selfonly', '1')], { is_self: true })]);
  const view = guildMembersView(answer, LOCAL);
  it('drops is_self, sorts by member_id, keys member-N, labels Member A..Z, AA, AB', () => {
    expect(view.columns.map(c => c.key)).toEqual(Array.from({ length: 28 }, (_, i) => `member-${i}`));
    expect(view.columns.map(c => c.label).slice(24)).toEqual(['Member Y', 'Member Z', 'Member AA', 'Member AB']);
    expect(view.columns[0].label).toBe('Member A');
    expect(view.rows.find(r => r.label === 'TestBags')!.cells.map(c => c.text)).toEqual(Array.from({ length: 28 }, (_, i) => `v${i + 1}`));
    expect(view.rows.map(r => r.label)).toEqual(['GoldfixMaps', 'TestBags']);
    expect(JSON.stringify(view)).not.toMatch(/self-9|selfonly/);
  });
  it('never exposes a member_id', () => {
    const text = JSON.stringify(view);
    expect(text).not.toMatch(/[0-9a-f]{32}/);
    for (const n of [...order, 200]) expect(text).not.toContain(mid(n));
    expect(view.columns.every(c => Object.keys(c).join() === 'key,label,header')).toBe(true);
  });
});

describe('M4 headers and M5 cells', () => {
  it('words the age from age_ms only', () => {
    const CASES: [unknown, string][] = [[0, 'just now'], [59_999, 'just now'], [60_000, '1 min old'], [H - 1, '59 min old'], [H, '1 h old'],
      [DAY - 1, '23 h old'], [DAY, '1 day old'], [2 * DAY - 1, '1 day old'], [2 * DAY, '2 days old'], [400 * DAY, '400 days old'],
      [-1, 'age Unknown'], [1.5, 'age Unknown'], [NaN, 'age Unknown'], [Infinity, 'age Unknown'], ['5', 'age Unknown'], [null, 'age Unknown']];
    for (const [ms, words] of CASES) expect(ageFromMs(ms)).toBe(words);
  });
  const reasons = ['no_version_line', 'not_a_version_token', 'not_scanned', 'unreadable'];
  const answer = ready([
    sharer(1, [entry('testbags', '1.2'), ...reasons.map(r => entry(`r-${r}`, null, { version_unknown_reason: r }))]),
    sharer(2, [], {}, { source: null, age_ms: 2 * DAY, stale_band: 'aging' }),
    sharer(3, null, {}, { unknown_reason: 'not_in_catalog', age_ms: 5 }), sharer(4, null, {}, { unknown_reason: 'unreadable', stale_band: 'stale' })]);
  const view = guildMembersView(answer, LOCAL);
  it('heads each member column with source, age and band, or the unknown reason', () => expect(view.columns.map(c => c.header)).toEqual([
    'Addon files · 3 h old · fresh', 'Unknown (source not recorded) · 2 days old · aging', 'Unknown (not in catalog)', 'Unknown (section unreadable)']));
  it('fills every cell, never blank', () => {
    const [a, b, c, d] = ['Addon files · 3 h old', 'Unknown (source not recorded) · 2 days old', '', ''];
    const cell = (text: string, meta: string, unknown = true) => ({ text, meta, unknown });
    const unknownCells = [cell('Unknown (not in catalog)', c), cell('Unknown (section unreadable)', d)];
    const words = ['no version line', 'not a version', 'not scanned', 'unreadable'];
    expect(view.rows).toEqual([
      { ...localOnly(LOCAL)[0], cells: [cell('Not listed', a), cell('Not listed', b), ...unknownCells] },
      { ...localOnly(LOCAL)[1], cells: [cell('1.2', a, false), cell('Not listed', b), ...unknownCells] },
      ...reasons.map((r, i) => ({ key: `family:r-${r}`, label: `r-${r}`, local: false, you: cell('Not in your collection', ''),
        cells: [cell(`Unknown (${words[i]})`, a), cell('Not listed', b), ...unknownCells] }))]);
    expect(view.rows[0].you).toEqual(cell('Unknown', 'On this PC'));
    for (const row of view.rows) for (const x of [row.you, ...row.cells]) expect(x.text.trim()).not.toBe('');
  });
});

describe('rows: local first, then member-only families, deterministic multi-folder join', () => {
  const multi = (folders: string[]) => [pkg('m', 'MultiPack', '5.0', folders), pkg('t', 'TestBags', '3.0', [], { family: 'TestBags' }),
    pkg('b', 'AlphaPack', '1.0', ['Bundle'], { primary_folder: 'AlphaPrime', bundled_folders: ['AlphaExtra', 7 as never] })];
  const answer = ready([
    sharer(1, [entry('goldfixmaps', '1.0'), entry('goldfixmaps_options', '9.9'), entry('zeta', '1'), entry('testbags', '2')]),
    sharer(2, [entry('goldfixmaps_options', '3.0'), entry('alpha', '1'), entry('alphaextra', '4')]),
    sharer(3, [entry('zeta', '2')])]);
  const view = guildMembersView(answer, multi(['GoldfixMaps_Options', 'GoldfixMaps', 'goldfixmaps']));
  it('gives exactly one row for a package whose folders match two hub families, first sorted candidate per member', () => {
    expect(texts(view)).toEqual([
      ['AlphaPack', '1.0', 'Not listed', '4', 'Not listed'], ['MultiPack', '5.0', '1.0', '3.0', 'Not listed'],
      ['TestBags', '3.0', '2', 'Not listed', 'Not listed'], ['alpha', 'Not in your collection', 'Not listed', '1', 'Not listed'],
      ['zeta', 'Not in your collection', '1', 'Not listed', '2']]);
    expect(view.rows.map(r => r.key)).toEqual(['b', 'm', 't', 'family:alpha', 'family:zeta']);
    expect(view.rows.filter(r => /goldfix/.test(r.label))).toEqual([]);
    expect(view.rows.every(r => r.cells.length === view.columns.length)).toBe(true);
  });
  it('does not depend on folder, sharer or entry order', () => {
    expect(guildMembersView(answer, multi(['goldfixmaps', 'GoldfixMaps_Options']))).toEqual(view);
    const shuffled = ready([...(answer.sharers as O[])].reverse().map(s => ({ ...s, sections: [section([...((s.sections as O[])[0].entries as O[])].reverse())] })));
    expect(guildMembersView(shuffled, multi(['GoldfixMaps_Options', 'GoldfixMaps']))).toEqual(view);
  });
  it('keeps local rows in matrixRows order, also for duplicate ids, and none for null packages', () => {
    const dup = [pkg('x', 'Zed', '1', ['zeta']), pkg('x', 'Ann', '2', ['alpha']), ...LOCAL];
    const rows = guildMembersView(answer, dup).rows;
    expect(rows.slice(0, 4).map(r => [r.key, r.label])).toEqual(matrixRows(dup).map(r => [r.key, r.name]));
    expect(rows.slice(0, 4).map(r => r.you.text)).toEqual(['2', 'Unknown', '3.0', '1']);
    expect(texts(guildMembersView(answer, null)).map(r => r[0])).toEqual(['alpha', 'alphaextra', 'goldfixmaps', 'goldfixmaps_options', 'testbags', 'zeta']);
  });
});

describe('isolation, scale and purity', () => {
  const guild = (base: number, family: string, version: string) =>
    ready([1, 2, 3].map(n => sharer(base + n, [entry(family, version), entry(`${family}-x`, `${version}.1`)])));
  it('keeps two guilds apart and drops earlier columns on a later non-ready answer', () => {
    const [a, b] = [guild(0, 'alphabags', 'a-1'), guild(100, 'betamaps', 'b-9')];
    const viewA = guildMembersView(a, LOCAL), viewB = guildMembersView(b, LOCAL);
    const textA = JSON.stringify(viewA), textB = JSON.stringify(viewB);
    for (const word of ['betamaps', 'b-9', ...[101, 102, 103].map(mid)]) expect(textA).not.toContain(word);
    for (const word of ['alphabags', 'a-1', ...[1, 2, 3].map(mid)]) expect(textB).not.toContain(word);
    expect(viewA.columns).toHaveLength(3);
    const later = guildMembersView({ state: 'unknown', reason: 'network_error', next: 'retry' }, LOCAL);
    expect([later.columns, later.rows]).toEqual([[], localOnly(LOCAL)]);
    expect(guildMembersView(a, LOCAL)).toEqual(viewA);
  });
  it('handles 28 sharers x 500 entries in one pass', () => {
    const families = Array.from({ length: 500 }, (_, i) => `fam${i}`);
    const answer = ready(Array.from({ length: 28 }, (_, n) => sharer(n + 1, families.map(f => entry(f, '1.0')))));
    const started = performance.now();
    const view = guildMembersView(answer, null);
    const elapsed = performance.now() - started;
    expect(view.columns).toHaveLength(28);
    expect(view.rows.reduce((sum, r) => sum + r.cells.length, 0)).toBe(28 * 500);
    expect(elapsed).toBeLessThan(2000);
  });
  it('does not change its inputs and uses no React, clock or storage', () => {
    const freeze = <T,>(v: T): T => { if (v && typeof v === 'object') { Object.values(v).forEach(freeze); Object.freeze(v); } return v; };
    const answer = freeze(guild(0, 'alphabags', 'a-1')), packages = freeze(multi());
    const before = JSON.stringify([answer, packages]);
    expect(guildMembersView(answer, packages).state).toBe('ready');
    expect(JSON.stringify([answer, packages])).toBe(before);
    expect(source).not.toMatch(/from 'react'|Date\.|localStorage|sessionStorage|performance\.|^let /m);
    expect(source.match(/^import .*$/gm)).toEqual(["import type { Addon } from './api';", "import { matrixRows } from './guildMatrix';"]);
  });
  function multi() { return [pkg('m', 'MultiPack', '5.0', ['AlphaBags', 'AlphaBags-x'])]; }
});
