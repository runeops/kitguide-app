import { beforeEach, expect, it, vi } from 'vitest';
import { isValidElement, type ReactElement, type ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
// @ts-expect-error -- Vitest runs on Node; the desktop tsconfig carries no Node types (as in libraryView.test.ts).
import { readFileSync } from 'node:fs';
const request = vi.hoisted(() => vi.fn()); vi.mock('./api', () => ({ request, elapsedAge: () => '3 h old' }));
// No DOM here, so the hooks run on a stand-in as in GuildForget.test.tsx: state slots and refs in call order, effects run by hand.
const hooks = vi.hoisted(() => ({ state: [] as unknown[], refs: [] as { current: unknown }[], at: 0, ref: 0, effects: [] as (() => () => void)[] }));
vi.mock('react', async real => ({ ...(await real<object>()), useRef: (value: unknown) => (hooks.refs[hooks.ref++] ??= { current: value }), useEffect: (fn: () => () => void) => { hooks.effects.push(fn); },
  useState: (init: unknown) => { const i = hooks.at++; if (!(i in hooks.state)) hooks.state[i] = init;
    return [hooks.state[i], (next: unknown) => { hooks.state[i] = typeof next === 'function' ? (next as (old: unknown) => unknown)(hooks.state[i]) : next; }]; } }));
import GuildMembers from './GuildMembers.tsx';
import { GuildView } from './GuildPage';
import type { Addon } from './api';
import source from './GuildMembers.tsx?raw';

const NOW = Date.parse('2026-12-07T18:00:00Z'), check = vi.fn();
const PKGS = [{ id: 'b'.repeat(32), name: 'TestBags', version: '3.0.1', folders: ['TestBags'] }, { id: 'a'.repeat(32), name: 'GoldfixMaps', version: ' ', folders: ['GoldfixMaps'] }] as unknown as Addon[];
const INTRO = '<section class="guild-matrix" aria-labelledby="guild-matrix-heading"><h2 id="guild-matrix-heading">Addons side by side</h2>'
  + '<p>Each cell shows where it came from. Under You, the header says whether your guild has your list and how old it is.</p>';
const EMPTY = '<div class="empty compact" role="status"><div class="empty-symbol" aria-hidden="true">K</div><h2>No other members yet</h2>'
  + '<p>Only your column is filled in until this PC is paired with a guild hub and sharing is on.</p><button>Check again</button></div>';
const YOU = '<table class="cooldown-table roster-table"><thead><tr><th scope="col">Addon</th><th scope="col">You<small>Unknown (sharing status not loaded)</small></th></tr></thead>'
  + '<tbody><tr><th scope="row">GoldfixMaps</th><td class="unknown">Unknown<small>On this PC</small></td></tr><tr><th scope="row">TestBags</th><td>3.0.1<small>On this PC</small></td></tr></tbody></table></section>';
const KILL = '<p class="notice" role="status">Guild addons from the guild hub are turned off. Your column stays.</p>';
type El = ReactElement<{ children?: ReactNode; onClick?: () => void }>;
const walk = (node: ReactNode): El[] => Array.isArray(node) ? node.flatMap(walk) : isValidElement<{ children?: ReactNode }>(node) ? [node as El, ...walk(node.props.children)] : [];
const reset = () => { hooks.at = 0; hooks.ref = 0; };
const props = (settled = true, packages: Addon[] | null = PKGS) => ({ packages, status: null, now: NOW, settled, onCheckSharing: check });
const html = (settled = true, packages: Addon[] | null = PKGS) => { reset(); return renderToStaticMarkup(<GuildMembers {...props(settled, packages)} />).replace(/&#x27;/g, "'"); };
const button = () => { reset(); return walk(GuildMembers(props())).find(el => el.type === 'button'); };
const flush = () => new Promise(resolve => setTimeout(resolve, 0));
const later = () => { const d = {} as { done: Promise<unknown>; ok: (v: unknown) => void }; d.done = new Promise(ok => Object.assign(d, { ok })); return d; };
const opened = async (answer: unknown, packages: Addon[] | null = PKGS) => { hooks.state = []; hooks.refs = []; hooks.effects = []; request.mockReset();
  if (answer instanceof Error) request.mockRejectedValueOnce(answer); else request.mockResolvedValueOnce(answer);
  html(true, packages); hooks.effects[0](); await flush(); return html(true, packages); };
const sent = () => request.mock.calls.map(call => call[0]);
// A synthetic ready answer: 32-hex member ids, one is_self sharer, others sorted by id into Member A, B, C.
const entry = (family: string, version: string | null) => ({ family, version, managed: true, forever_compatible: true, ...(version === null ? { version_unknown_reason: 'no_version_line' } : {}) });
const section = (stale_band: string, age_ms: number, entries: object[]) => ({ kind: 'addons.inventory', source: 'addon_files', observed_at: '2026-12-07T17:00:00Z', confidence: 'verified', age_ms, stale_band, unknown_reason: null, entries });
const sharer = (id: string, is_self: boolean, s: object) => ({ member_id: id.repeat(32 / id.length), is_self, sections: [s] });
const ready = (sharers: object[]) => ({ state: 'ready', reason: null, served_at: NOW, viewer_role: 'member', sharers });
const GUILD_A = ready([sharer('9f', false, section('stale', 9 * 86400000, [entry('testbags', '3.0.0'), entry('goldfixquests', '1.0.0')])), sharer('0e', true, section('fresh', 0, [entry('goldfixmaps', '2.1.0')])),
  sharer('1c', false, section('fresh', 180000, [entry('goldfixmaps', '2.1.0'), entry('testbags', '3.0.1')])), sharer('5d', false, section('aging', 2 * 86400000, [entry('goldfixmaps', null)]))]);
const GUILD_B = ready([sharer('7b', false, section('fresh', 60000, [entry('testtracker', '8.8.8'), entry('goldfixmaps', '4.4.4')]))]);
const S = (line: string) => `<p role="status">${line}</p>`, N = (line: string) => `<p class="notice" role="status">${line}</p>`;
const E = (line: string, details = '', again = false) => `<div class="notice error" role="alert"><span>${line}</span>${details && `<details><summary>Details</summary>${details}</details>`}${again ? '<button>Check again</button>' : ''}</div>`;
const UNSEEN = "so other members' addons aren't shown.", STAYS = "Couldn't read your guild's addons. Your column stays.";
beforeEach(() => { request.mockReset(); check.mockReset(); hooks.state = []; hooks.refs = []; hooks.effects = []; reset(); });

it('the mount reads guild_matrix_view once, shows the loading note until it answers, and the empty state only once sharing settled', async () => {
  const read = later(); request.mockReturnValueOnce(read.done);
  expect(html(false)).toBe(`${INTRO}${S("Checking your guild's addons…")}${YOU}`);
  expect(html()).toBe(`${EMPTY}${INTRO}${S("Checking your guild's addons…")}${YOU}`);
  hooks.effects[0](); expect(sent()).toEqual(['guild_matrix_view']);
  read.ok({ state: 'off', reason: 'hub_not_configured', next: null }); await flush();
  expect([html(), html(false), sent()]).toEqual([`${EMPTY}${INTRO}${YOU}`, `${INTRO}${YOU}`, ['guild_matrix_view']]); // production off: today's page
  button()!.props.onClick!(); expect([check.mock.calls.length, sent()]).toEqual([1, ['guild_matrix_view']]); // the empty state reloads sharing only
  expect(await opened({ state: 'off', reason: 'hub_not_configured' }, null)).toBe(`${EMPTY}${INTRO}<p>Your collection isn't loaded, so your column is Unknown.</p></section>`);
  expect(await opened({ state: 'off', reason: 'hub_not_configured' }, [])).toBe(`${EMPTY}${INTRO}<p>No addons in your collection yet. Your column fills in when you add addons on the Collection page.</p></section>`);
});

it('every non-ready state: its note by kind, Details only with details, Check again only on retry, the empty state only where the model keeps it', async () => {
  const cases: [unknown, string, boolean][] = [[{ state: 'off', reason: 'hub_not_configured' }, '', true], [{ state: 'not_paired', reason: 'not_paired' }, '', true],
    [{ state: 'off', reason: 'reader_disabled' }, KILL, false], [{ state: 'off', reason: 'reader_unavailable' }, KILL, false],
    [{ state: 'key_corrupt', reason: 'key_corrupt' }, N("Guild addons can't be read: this PC's guild key is corrupt. See Guild pairing."), true],
    [{ state: 'key_unavailable', reason: 'key_unavailable' }, N("Guild addons can't be read: this PC's guild key is unavailable. See Guild pairing."), true],
    [{ state: 'signed_out', reason: 'auth_invalid' }, N(`You're signed out of the guild hub, ${UNSEEN} Pair this PC again in Guild pairing.`), false],
    [{ state: 'member_pending', reason: 'member_pending' }, N(`Your guild membership isn't approved yet, ${UNSEEN}`), false],
    [{ state: 'member_suspended', reason: 'member_suspended' }, N(`Your guild membership is suspended, ${UNSEEN}`), false],
    [{ state: 'refused', reason: 'forget_pending' }, N(`Leave and forget me hasn't finished, ${UNSEEN} Finish it in Leave and forget me below.`), false],
    [{ state: 'refused', reason: 'guild_closed' }, N(`This guild is closed, ${UNSEEN}`), false],
    [{ state: 'refused', reason: 'matrix_too_large' }, E("Your guild's addon list is too large to show. Your column stays."), false],
    [{ state: 'refused', reason: 'rate_limited' }, E('The guild hub refused the guild addon list. Your column stays.', 'rate_limited'), false],
    [{ state: 'error', reason: 'state_busy' }, E(STAYS, 'state_busy'), false], [{ state: 'unknown', reason: 'x' }, E(`${STAYS} Try Check again.`, '', true), false],
    ['not an answer', E(`${STAYS} Try Check again.`, '', true), false], [new Error('engine stopped'), E(`${STAYS} Try Check again.`, '', true), false],
    [ready([sharer('0e', true, section('fresh', 0, []))]), S('No other members share their addons yet.'), false]];
  for (const [answer, note, empty] of cases) {
    const shown = await opened(answer);
    expect(shown).toBe(`${empty ? EMPTY : ''}${INTRO}${note}${YOU}`);
    expect(shown).not.toMatch(/guild-matrix-scroll|Member|engine stopped/);
  }
});

it('ready with other sharers: the keyboard-scroll region, Member A, B, C with source, age and band, and a cell under every column', async () => {
  const shown = await opened(GUILD_A), meta = (age: string) => `<small>Addon files · ${age}</small>`;
  expect(shown).toBe(`${INTRO}${S("Members are listed as Member A, Member B and so on. The guild hub doesn't share names.")}`
    + '<div class="guild-matrix-scroll" tabindex="0" role="region" aria-label="Guild addon matrix"><table class="cooldown-table roster-table"><thead><tr><th scope="col">Addon</th>'
    + '<th scope="col">You<small>Unknown (sharing status not loaded)</small></th><th scope="col">Member A<small>Addon files · 3 min old · fresh</small></th>'
    + '<th scope="col">Member B<small>Addon files · 2 days old · aging</small></th><th scope="col">Member C<small>Addon files · 9 days old · stale</small></th></tr></thead><tbody>'
    + `<tr><th scope="row">GoldfixMaps</th><td class="unknown">Unknown<small>On this PC</small></td><td>2.1.0${meta('3 min old')}</td><td class="unknown">Unknown (no version line)${meta('2 days old')}</td><td class="unknown">Not listed${meta('9 days old')}</td></tr>`
    + `<tr><th scope="row">TestBags</th><td>3.0.1<small>On this PC</small></td><td>3.0.1${meta('3 min old')}</td><td class="unknown">Not listed${meta('2 days old')}</td><td>3.0.0${meta('9 days old')}</td></tr>`
    + `<tr><th scope="row">goldfixquests</th><td class="unknown">Not in your collection</td><td class="unknown">Not listed${meta('3 min old')}</td><td class="unknown">Not listed${meta('2 days old')}</td><td>1.0.0${meta('9 days old')}</td></tr>`
    + '</tbody></table></div></section>');
  expect([shown.match(/[0-9a-f]{32}/i), shown.includes('No other members yet'), button()]).toEqual([null, false, undefined]); // no id, no empty state, no button
  expect(await opened(GUILD_A, [])).toContain('<tbody><tr><th scope="row">goldfixmaps</th><td class="unknown">Not in your collection</td>'); // members' rows with no local addons
  const unloaded = await opened(GUILD_A, null); // the snapshot is still pending: the note stays, the member columns still show, every You cell is Unknown
  expect(unloaded).toContain(`<p>Your collection isn't loaded, so your column is Unknown.</p><div class="guild-matrix-scroll" tabindex="0" role="region" aria-label="Guild addon matrix">`);
  expect(unloaded).toContain(`<tr><th scope="row">goldfixmaps</th><td class="unknown">Unknown</td><td>2.1.0${meta('3 min old')}</td>`);
  expect([unloaded.includes('>Member C<'), unloaded.includes('Not in your collection'), unloaded.match(/[0-9a-f]{32}/i)]).toEqual([true, false, null]);
});

it('cross-tenant: one guild shows none of another guild\'s members, families or versions, and a later non-ready answer drops every member column', async () => {
  const a = await opened(GUILD_A), b = await opened(GUILD_B);
  for (const leak of ['testtracker', '8.8.8', '4.4.4', '7b'.repeat(16)]) expect(a).not.toContain(leak);
  for (const leak of ['goldfixquests', '3.0.0', '>Member B<', '1c'.repeat(16)]) expect(b).not.toContain(leak);
  request.mockResolvedValueOnce({ state: 'refused', reason: 'guild_closed' }); hooks.effects[0](); await flush(); // remounted on the same state
  expect(html()).toBe(`${INTRO}${N(`This guild is closed, ${UNSEEN}`)}${YOU}`);
});

it('Check again re-reads only on retry; one read at a time, a StrictMode replay sends nothing more, post-unmount answers are dropped', async () => {
  expect(await opened(new Error('busy'))).toContain('<button>Check again</button>');
  const [again, late] = [later(), later()]; request.mockReturnValueOnce(again.done);
  button()!.props.onClick!(); button()!.props.onClick!(); expect(sent()).toEqual(['guild_matrix_view', 'guild_matrix_view']); // in flight: nothing more
  again.ok(GUILD_A); await flush(); expect(html()).toContain('Member C');
  const fresh = () => { hooks.state = []; hooks.refs = []; hooks.effects = []; request.mockReset(); html(); }, first = later();
  fresh(); request.mockReturnValueOnce(first.done); hooks.effects[0]()(); hooks.effects[0](); // StrictMode: mount, clean up, mount again
  expect(sent()).toEqual(['guild_matrix_view']); // the replay re-arms the mount flag only; the pending read is not sent twice
  first.ok(GUILD_A); await flush(); expect(html()).toContain('>Member C<'); // and its answer still lands
  fresh(); request.mockReturnValueOnce(late.done); hooks.effects[0]()(); late.ok(GUILD_A); await flush(); // closed before the answer came back
  expect([html().includes('Member'), sent()]).toEqual([false, ['guild_matrix_view']]);
  request.mockResolvedValueOnce({ state: 'unknown' }); hooks.effects[0](); await flush(); // the dropped read freed the guard: a later mount reads again
  expect([html().includes('<button>Check again</button>'), sent()]).toEqual([true, ['guild_matrix_view', 'guild_matrix_view']]);
});

it('a foreign shared hook slot and ref (as in guildPage.test.tsx) read as loading and send nothing', () => {
  hooks.state = [{ status: null, note: null, busy: false }]; hooks.refs = [{ current: { alive: true, run: 0, busy: false } }];
  expect(html()).toBe(`${EMPTY}${INTRO}${S("Checking your guild's addons…")}${YOU}`);
  hooks.effects[0](); expect(sent()).toEqual([]);
});

it('the kill switch on the Guild tab: one notice, no empty state, the You column and every card once', async () => {
  request.mockImplementation(async (action: string) => action === 'guild_matrix_view' ? { state: 'off', reason: 'reader_disabled' } : null);
  const page = () => { reset(); return renderToStaticMarkup(<GuildView status={null} error="x" onRetry={check} packages={PKGS} now={NOW} />).replace(/&#x27;/g, "'"); };
  page(); for (const effect of hooks.effects) effect(); await flush(); const shown = page();
  expect([shown.split(KILL).length, shown.includes('No other members yet'), shown.includes(YOU.replace('</section>', ''))]).toEqual([2, false, true]);
  for (const card of ['>Addons side by side</h2>', '>Guild sharing</h2>']) expect(shown.split(card)).toHaveLength(2);
});

it('the source sets no timer, keeps no cache, has no colour literal, one request and the KA-26 slot; the new style line is tokens only', () => {
  expect(source).not.toMatch(/setTimeout|setInterval|useCallback|useMemo|useReducer|useContext|localStorage|sessionStorage|#[0-9a-f]{3,8}\b|\b(rgba?|hsla?)\(|style=|row\.key|col\.key/i);
  expect([source.match(/request\(/g), source.match(/from '[^']*'/g)]).toEqual([["request("], ["from 'react'", "from './api'", "from './GuildSharingStatus'", "from './guildMatrix'", "from './guildMembers'"]]);
  expect(source).toContain('{/* KA-26 (Ring 1): the core fingerprint goes here, above the table. */}');
  const css: string = readFileSync(new URL('./style.css', import.meta.url), 'utf8'), lines = css.split(/\r?\n/).filter(line => line.includes('.guild-matrix-scroll'));
  expect(lines).toEqual(['.guild-matrix-scroll{overflow-x:auto;max-width:100%}.guild-matrix-scroll:focus-visible{outline:2px solid var(--gold);outline-offset:2px}'
    + '.guild-matrix-scroll table{min-width:max-content}.guild-matrix-scroll th,.guild-matrix-scroll td{white-space:nowrap}']);
  expect(lines.join('')).not.toMatch(/#[0-9a-f]{3,8}\b|\b(rgba?|hsla?)\(|animation|transition/i);
  expect(css).toContain('@media(prefers-reduced-motion:reduce){*{animation:none!important;scroll-behavior:auto!important}}');
});
