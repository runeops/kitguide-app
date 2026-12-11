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
import pageSource from './GuildPage.tsx?raw';
import appSource from './App.tsx?raw';

const base: GuildSharing = { state: 'off', reason: 'hub_not_configured', source: null, observed_at: null, received_at: null, expires_at: null };
const HEAD = '<section class="roster guild"><div class="eyebrow">Your guild</div><h1>Guild</h1><p class="subtitle">Which addons your guild has, side by side. Each cell will show where it came from and how old it is.</p>';
const SENTENCE = 'The matrix lists addons across the members who share them. It stays empty until this PC is paired with a guild hub and you agree to share.';
const EMPTY = `<div class="empty compact" role="status"><div class="empty-symbol" aria-hidden="true">K</div><h2>No guild matrix yet</h2><p>${SENTENCE}</p><button>Check again</button></div>`;
const PANEL = '<article class="panel" aria-labelledby="guild-sharing-heading"><h2 id="guild-sharing-heading">Guild sharing</h2>';
const retry = vi.fn();
const view = (status: GuildSharing | null, error = '') => <GuildView status={status} error={error} onRetry={retry} />;
const markup = (status: GuildSharing | null, error = '') => renderToStaticMarkup(view(status, error)).replace(/&#x27;/g, "'");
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
type Shown = ReactElement<{ status: GuildSharing | null; error: string; onRetry: () => void }>;

beforeEach(() => { request.mockReset(); retry.mockReset(); hooks.state = []; hooks.ref = null; hooks.effects = []; });

describe('GuildView', () => {
  it('while loading shows only the heading and the panel, whose own line is the one loading line', () => {
    const html = markup(null);
    expect(html).toBe(`${HEAD}${PANEL}<p>Checking guild sharing…</p></article></section>`);
    expect(html).not.toContain('class="empty');
    expect(buttons(view(null))).toEqual([]);
  });
  it('once loaded shows the K empty state, then the panel with its own sentence for the state', () => {
    for (const [status, sentence] of LOADED) {
      const html = markup(status);
      expect(html.startsWith(`${HEAD}${EMPTY}${PANEL}`)).toBe(true);
      expect(text(html.split(PANEL)[1])).toContain(sentence);
    }
  });
  it('on a failed read shows the empty state and the panel error notice', () => {
    const html = markup(null, 'engine stopped');
    expect(html.startsWith(`${HEAD}${EMPTY}${PANEL}`)).toBe(true);
    expect(html).toContain(`${PANEL}<div class="notice error" role="alert"><span>Couldn't read the guild sharing status. The guild sharing status isn't shown. `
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
    for (const html of [markup(null), markup(base), markup(null, 'x'), ...LOADED.map(([status]) => markup(status))]) {
      expect(text(html).match(/\b[A-Z]{3,}\b/g)).toBeNull(); // K is the only capital-only word, and it is one letter
      expect(text(html)).not.toMatch(/!|N\/A|Addonwell/);
    }
  });
});

describe('GuildPage', () => {
  it('reads the saved status on open and on Check again, never ticks, keeps a failure as the error and ignores a late result', async () => {
    const shown = () => GuildPage() as Shown;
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
  });
});

describe('sources, nav and style', () => {
  it('the page sends nothing, sets no timer and has no colour literal', () => {
    for (const word of ['fetch(', 'XMLHttpRequest', 'WebSocket', 'setInterval', 'setTimeout', 'tickSharing', 'refreshSharing', 'useGuildSharing', 'request(']) expect(pageSource).not.toContain(word);
    expect(pageSource).not.toMatch(/#[0-9a-f]{3,8}\b|\b(rgba?|hsla?)\(/i);
  });
  it('App adds the Guild button between Raid readiness and Alt roster and the route after Raid, leaving the Page line', () => {
    const at = (line: string) => appSource.indexOf(line);
    const nav = "<button className={page === 'guild' ? 'active' : ''} onClick={() => setPage('guild')}><span>◈</span> Guild</button>";
    const route = ": page === 'guild' ? <GuildPage /> // Reads only the saved sharing status, so it needs no game installation.";
    expect(appSource).toContain("type Page = 'updates' | 'collection' | 'settings' | 'features' | 'professions' | 'raid';");
    expect(appSource).toContain("import GuildPage from './GuildPage';");
    expect(appSource).toContain("useState<Page | 'roster' | 'guild'>('updates')");
    expect([at('</span> Raid readiness</button>'), at(nav), at('</span> Alt roster</button>')].every((n, i, all) => n > -1 && (i === 0 || n > all[i - 1]))).toBe(true);
    expect([at(": page === 'raid' ? <RaidReadinessPage />"), at(route), at(": page === 'roster' ? <RosterPage />"), at(': !data?.game ? <section className="welcome">')]
      .every((n, i, all) => n > -1 && (i === 0 || n > all[i - 1]))).toBe(true);
  });
  it('the guild style rule spaces the empty state from the panel with a token only', () => {
    const css: string = readFileSync(new URL('./style.css', import.meta.url), 'utf8');
    // A Windows checkout (core.autocrlf) gives CRLF, so split on either ending; the CRLF copy proves it.
    const rules = (text: string) => text.split(/\r?\n/).filter(line => line.includes('.guild'));
    const guild = rules(css);
    expect(guild).toEqual(['.guild .empty{margin-bottom:var(--space-4)}']);
    expect(rules(css.replace(/\r?\n/g, '\r\n'))).toEqual(guild);
    expect(guild.join('')).not.toMatch(/#[0-9a-f]{3,8}\b|\b(rgba?|hsla?)\(/i);
  });
});
