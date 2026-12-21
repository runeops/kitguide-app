import { beforeEach, describe, expect, it, vi } from 'vitest';
import { isValidElement } from 'react';
import type { ReactElement, ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
// @ts-expect-error -- Vitest runs on Node; the desktop tsconfig carries no Node types (as in libraryView.test.ts).
import { readFileSync } from 'node:fs';

const request = vi.hoisted(() => vi.fn());
vi.mock('./api', () => ({ request, elapsedAge: () => '3 h old' }));
// No DOM here, so GuildPage's hooks run on a one-component stand-in: one state slot, one ref, effects run by hand.
const hooks = vi.hoisted(() => ({ state: [] as unknown[], ref: null as { current: unknown } | null, effects: [] as (() => () => void)[] }));
vi.mock('react', async real => ({ ...(await real<object>()), useCallback: (fn: unknown) => fn,
  useRef: (value: unknown) => (hooks.ref ??= { current: value }), useEffect: (fn: () => () => void) => { hooks.effects.push(fn); },
  useState: (init: unknown) => { if (!hooks.state.length) hooks.state.push(init);
    return [hooks.state[0], (next: unknown) => { hooks.state[0] = typeof next === 'function' ? next(hooks.state[0]) : next; }]; } }));

import GuildPage, { GuildView } from './GuildPage';
import type { GuildSharing } from './GuildSharingStatus';
import type { Addon } from './api';
import pageSource from './GuildPage.tsx?raw';
import membersSource from './GuildMembers.tsx?raw';
import appSource from './App.tsx?raw';

const base: GuildSharing = { state: 'off', reason: 'hub_not_configured', source: null, observed_at: null, received_at: null, expires_at: null };
const HEAD = '<section class="roster guild"><div class="eyebrow">Your guild</div><h1>Guild</h1><p class="subtitle">Which addons your guild has, side by side.</p>';
const SENTENCE = 'Only your column is filled in until this PC is paired with a guild hub and sharing is on.';
const EMPTY = `<div class="empty compact" role="status"><div class="empty-symbol" aria-hidden="true">K</div><h2>No other members yet</h2><p>${SENTENCE}</p><button>Check again</button></div>`;
const PANEL = '<article class="panel" aria-labelledby="guild-sharing-heading"><h2 id="guild-sharing-heading">Guild sharing</h2>';
const INTRO = '<section class="guild-matrix" aria-labelledby="guild-matrix-heading"><h2 id="guild-matrix-heading">Addons side by side</h2>'
  + '<p>Each cell shows where it came from. Under You, the header says whether your guild has your list and how old it is.</p>'
  + '<p role="status">Checking your guild\'s addons…</p>'; // 13b: the shared hook slot reads as the matrix read still loading
const [NOT_LOADED, NO_ADDONS] = ["<p>Your collection isn't loaded, so your column is Unknown.</p></section>",
  '<p>No addons in your collection yet. Your column fills in when you add addons on the Collection page.</p></section>'];
const PKGS = [{ id: 'b2', name: 'TestBags', version: '3.0.1' }, { id: 'a1', name: 'GoldfixMaps', version: ' ' }] as unknown as Addon[];
const ROWS = '<tbody><tr><th scope="row">GoldfixMaps</th><td class="unknown">Unknown<small>On this PC</small></td></tr>'
  + '<tr><th scope="row">TestBags</th><td>3.0.1<small>On this PC</small></td></tr></tbody></table></section>';
// The You header line comes from the saved sharing status at a fixed now; the rows never depend on it.
const NOW = Date.parse('2026-12-07T18:00:00Z');
const table = (line: string) => `<table class="cooldown-table roster-table"><thead><tr><th scope="col">Addon</th><th scope="col">You<small>${line}</small></th></tr></thead>${ROWS}`;
// The page with the matrix section swapped for [matrix], and the section itself (whose children KA-26 will add to).
const cut = (html: string): [string, string] => { const found = html.match(/<section class="guild-matrix"[^]*?<\/section>(?=<article class="panel")/)?.[0] ?? '';
  return [html.replace(found, '[matrix]'), found]; };
const retry = vi.fn();
const view = (status: GuildSharing | null, error = '', packages: Addon[] | null = null) => <GuildView status={status} error={error} onRetry={retry} packages={packages} now={NOW} />;
const markup = (status: GuildSharing | null, error = '', packages: Addon[] | null = null) => renderToStaticMarkup(view(status, error, packages)).replace(/&#x27;/g, "'");
const text = (html: string) => html.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim();
function buttons(node: ReactNode): ReactElement<{ onClick: () => void; children: ReactNode }>[] { // like roster.test
  if (Array.isArray(node)) return node.flatMap(buttons);
  if (!isValidElement<{ children?: ReactNode }>(node)) return [];
  if (node.type === 'button') return [node as ReactElement<{ onClick: () => void; children: ReactNode }>];
  if (typeof node.type === 'function') return buttons((node.type as (props: object) => ReactNode)(node.props));
  return buttons(node.props.children);
}
const LOADED: [GuildSharing, string][] = [[base, 'Off. Kitguide is not connected to a guild hub, so nothing is shared.'],
  [{ ...base, state: 'not_paired', reason: 'not_paired' }, 'Off. This PC is not paired with a guild hub, so nothing is shared.'],
  [{ ...base, state: 'no_consent', reason: 'no_consent' }, 'Off. You have not agreed to share your installed addons, so nothing is shared.'],
  [{ ...base, state: 'sharing', reason: null, source: 'addon_files', observed_at: '2026-12-07T15:00:00Z' }, 'On. Your installed addons are shared with your guild.']];
const flush = () => new Promise(resolve => setTimeout(resolve, 0));
type Shown = ReactElement<{ status: GuildSharing | null; error: string; onRetry: () => void; packages: Addon[] | null }>;

beforeEach(() => { request.mockReset(); retry.mockReset(); hooks.state = []; hooks.ref = null; hooks.effects = []; });

describe('GuildView', () => {
  it('while loading shows only the heading and the panel, whose own line is the one loading line', () => {
    const html = markup(null);
    expect(cut(html)[0]).toBe(`${HEAD}[matrix]${PANEL}<p>Checking guild sharing…</p></article></section>`);
    expect(html).not.toContain('class="empty');
    expect(buttons(view(null))).toEqual([]);
  });
  it('once loaded shows the K empty state, then the panel with its own sentence for the state', () => {
    for (const [status, sentence] of LOADED) {
      const html = markup(status);
      expect(cut(html)[0].startsWith(`${HEAD}${EMPTY}[matrix]${PANEL}`)).toBe(true);
      expect(text(html.split(PANEL)[1])).toContain(sentence);
    }
  });
  it('on a failed read shows the empty state and the panel error notice', () => {
    const html = markup(null, 'engine stopped');
    expect(cut(html)[0].startsWith(`${HEAD}${EMPTY}[matrix]${PANEL}`)).toBe(true);
    expect(html).toContain(`${PANEL}<div class="notice error" role="alert"><span>Couldn't read the guild sharing status. `
      + 'Try again later, or reopen Kitguide.</span><details><summary>Details</summary>engine stopped</details></div></article>');
    expect(html.split('<details')[0]).not.toContain('engine stopped');
    expect(html).not.toMatch(/Checking guild sharing|could not be read:/);
  });
  it('has one button, Check again, wired to onRetry', () => {
    for (const [status, error] of [[base, ''], [null, 'x']] as const) {
      const found = buttons(view(status, error));
      expect(found.map(button => button.props.children)).toEqual(['Check again']);
      expect(found[0].props.onClick).toBe(retry);
    }
  });
  it('uses sentence case and calm words on every visible string', () => {
    for (const html of [markup(null), markup(base), markup(null, 'x'), ...LOADED.map(([status]) => markup(status)), markup(base, '', []), markup(null, '', PKGS), markup(LOADED[3][0], '', PKGS)]) {
      expect(text(html).match(/\b[A-Z]{3,}\b/g)).toBeNull(); // K is the only capital-only word, and it is one letter
      expect(text(html)).not.toMatch(/!|N\/A|Addonwell|Member/);
      for (const head of html.match(/<(h[12]|th scope="col"|button|summary)[^>]*>[^<]+/g) ?? []) expect(head.split('>')[1]).toMatch(/^[A-Z][^A-Z]*$/);
      for (const line of html.match(/<th scope="col">[^<]*<small>[^<]+/g) ?? []) expect(line.split('<small>')[1]).toMatch(/^[A-Z][^A-Z]*$/);
    }
  });
  it('shows the matrix under the empty state in every state: not loaded, no addons, or one You row per addon sorted by name', () => {
    const UNLOADED = 'Unknown (sharing status not loaded)';
    for (const [status, error, line] of [[null, '', UNLOADED], [base, '', 'Not shared'], [null, 'x', UNLOADED], [LOADED[1][0], '', 'Not shared'],
      [LOADED[3][0], '', 'Shared · 3 h old · fresh'], [{ ...LOADED[3][0], observed_at: '2026-12-07T15:00:00' }, '', 'Shared · Unknown (read time not recorded)']] as const) {
      expect(cut(markup(status, error))[1]).toBe(`${INTRO}${NOT_LOADED}`);
      expect(cut(markup(status, error, []))[1]).toBe(`${INTRO}${NO_ADDONS}`);
      const section = cut(markup(status, error, PKGS))[1];
      expect(section.startsWith(INTRO) && section.endsWith(table(line))).toBe(true); // KA-26 may add a block between the two
    }
    expect(text(markup(base, '', PKGS))).not.toMatch(/(^| )0( |$)|N\/A|Member/);
  });
  it('without a now prop, uses the current time', () => {
    const fresh = { ...LOADED[3][0], observed_at: new Date().toISOString() };
    expect(renderToStaticMarkup(<GuildView status={fresh} error="" onRetry={retry} packages={PKGS} />)).toContain('You<small>Shared · just now · fresh</small>');
  });
});

describe('GuildPage', () => {
  it('reads the saved status on open and on Check again, never ticks, keeps a failure as the error and ignores a late result', async () => {
    const shown = () => GuildPage({ packages: PKGS }) as Shown;
    request.mockResolvedValueOnce(base);
    expect([shown().props.status, shown().props.error]).toEqual([null, '']);
    const stop = hooks.effects[0]();
    await flush();
    expect([shown().props.status, shown().props.error]).toEqual([base, '']);
    request.mockRejectedValueOnce(new Error('gone'));
    shown().props.onRetry();
    await flush();
    expect([shown().props.status, shown().props.error]).toEqual([base, 'gone']);
    request.mockResolvedValueOnce(LOADED[1][0]);
    shown().props.onRetry();
    stop(); // closed before the read came back
    await flush();
    expect([shown().props.status, shown().props.error]).toEqual([base, 'gone']);
    expect(request.mock.calls).toEqual([['guild_sharing_status'], ['guild_sharing_status'], ['guild_sharing_status']]);
    expect(shown().props.packages).toBe(PKGS); // the matrix comes from the prop, with no request of its own
  });
});

describe('sources, nav and style', () => {
  it('the page sends nothing, sets no timer and has no colour literal', () => {
    for (const word of ['fetch(', 'XMLHttpRequest', 'WebSocket', 'setInterval', 'setTimeout', 'tickSharing', 'refreshSharing', 'useGuildSharing', 'request(']) expect(pageSource).not.toContain(word);
    expect(pageSource).not.toMatch(/#[0-9a-f]{3,8}\b|\b(rgba?|hsla?)\(/i);
    expect(membersSource).toContain('{/* KA-26 (Ring 1): the core fingerprint goes here, above the table. */}');
    expect(pageSource.replace(/GuildMembers/g, '')).not.toMatch(/Member|fingerprint=|core_/); // 13b: only its import and render line
    expect(pageSource.match(/useState\b/g)).toHaveLength(2); // the import and GuildPage's one state slot
  });
  it('slice 9b adds only the Guild pairing import and its one render line, between the subtitle and the empty state', () => { // a Windows checkout may be CRLF
    for (const line of ["import GuildPairing from './GuildPairing.tsx';", '<GuildPairing />']) expect(pageSource.split(line)).toHaveLength(2);
    expect(pageSource.replace(/\r\n/g, '\n')).toContain('side by side.</p>\n    <GuildPairing />\n    <GuildMembers ');
    expect(pageSource.match(/GuildPairing/g)).toHaveLength(3);
  });
  it('slice 13b adds only the GuildMembers import and its one render line, between Guild pairing and the sharing panel', () => {
    for (const line of ["import GuildMembers from './GuildMembers.tsx';", '<GuildMembers ']) expect(pageSource.split(line)).toHaveLength(2);
    expect(pageSource.replace(/\r\n/g, '\n')).toContain('onCheckSharing={onRetry} />\n    <GuildSharingStatus status={status} error={error} />');
    expect(pageSource.match(/GuildMembers/g)).toHaveLength(3);
  });
  it('slice 10b adds only the Guild consent import and its one render line, last in the section after the sharing panel', () => {
    for (const line of ["import GuildConsent from './GuildConsent.tsx';", '<GuildConsent />']) expect(pageSource.split(line)).toHaveLength(2);
    expect(pageSource.replace(/\r\n/g, '\n')).toContain('<GuildSharingStatus status={status} error={error} />\n    <GuildConsent />\n    <GuildForget />\n  </section>;');
    expect(pageSource.match(/GuildConsent/g)).toHaveLength(3);
  });
  it('slice 11b adds only the Leave and forget me import and its one render line, last in the section directly after Guild consent', () => {
    for (const line of ["import GuildForget from './GuildForget.tsx';", '<GuildForget />']) expect(pageSource.split(line)).toHaveLength(2);
    expect(pageSource.replace(/\r\n/g, '\n')).toContain("import GuildConsent from './GuildConsent.tsx';\nimport GuildForget from './GuildForget.tsx';\n");
    expect(pageSource.match(/GuildForget/g)).toHaveLength(3);
  });
  it('the old empty state, subtitle and matrix sentences are gone from the page and the guild scenarios', () => {
    const scenario = (id: string): string => readFileSync(new URL(`../../../tests/fixtures/e2e/${id}/scenario.json`, import.meta.url), 'utf8');
    for (const source of [pageSource, membersSource, scenario('guild-matrix-library'), scenario('guild-matrix-empty')])
      expect(source).not.toMatch(/No guild matrix yet|members who share them|Each cell will show|Only your own column|Other members appear/);
  });
  it('App adds the Guild button between Raid readiness and Alt roster and the route after Raid, leaving the Page line', () => {
    const at = (line: string) => appSource.indexOf(line);
    const nav = "<button className={page === 'guild' ? 'active' : ''} onClick={() => setPage('guild')}><span>◈</span> Guild</button>";
    const route = ": page === 'guild' ? <GuildPage packages={data?.packages ?? null} /> // Reads only the saved sharing status and shows your loaded collection, so it needs no game installation.";
    expect(appSource).toContain("type Page = 'updates' | 'collection' | 'settings' | 'features' | 'professions' | 'raid';");
    expect(appSource).toContain("import GuildPage from './GuildPage';");
    expect(appSource).toContain("useState<Page | 'roster' | 'guild' | 'today'>('updates')");
    expect([at('</span> Raid readiness</button>'), at(nav), at('</span> Alt roster</button>')].every((n, i, all) => n > -1 && (i === 0 || n > all[i - 1]))).toBe(true);
    expect([at(": page === 'raid' ? <RaidReadinessPage />"), at(route), at(": page === 'roster' ? <RosterPage />"), at(': !data?.game ? <section className="welcome">')]
      .every((n, i, all) => n > -1 && (i === 0 || n > all[i - 1]))).toBe(true);
  });
  it('the guild style rules space the empty state and the matrix and mute the source and header lines, with tokens only', () => {
    const css: string = readFileSync(new URL('./style.css', import.meta.url), 'utf8');
    // A Windows checkout (core.autocrlf) gives CRLF, so split on either ending; the CRLF copy proves it.
    const rules = (text: string) => text.split(/\r?\n/).filter(line => line.includes('.guild'));
    const guild = rules(css);
    expect(guild).toEqual(['.guild .empty{margin-bottom:var(--space-4)}', '.guild-matrix{margin-bottom:var(--space-4)}.guild-matrix td small,.guild-matrix th small{display:block;color:var(--muted);font-weight:400}'
      + '.guild-matrix tbody th{color:var(--text);font-size:var(--text-md)}',
      '.guild-matrix-scroll{overflow-x:auto;max-width:100%}.guild-matrix-scroll:focus-visible{outline:2px solid var(--gold);outline-offset:2px}'
      + '.guild-matrix-scroll table{min-width:max-content}.guild-matrix-scroll th,.guild-matrix-scroll td{white-space:nowrap}']);
    expect(rules(css.replace(/\r?\n/g, '\r\n'))).toEqual(guild);
    expect(guild.join('')).not.toMatch(/#[0-9a-f]{3,8}\b|\b(rgba?|hsla?)\(/i);
  });
});
