import { afterEach, describe, expect, it, vi } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
const invoke = vi.hoisted(() => vi.fn());
vi.mock('@tauri-apps/api/core', () => ({ invoke }));

import GuildSharingStatus, { loadSharing, refreshSharing, tickSharing } from './GuildSharingStatus';
import type { GuildSharing } from './GuildSharingStatus';
import source from './GuildSharingStatus.tsx?raw';
// @ts-expect-error -- Vitest runs on Node; the desktop tsconfig carries no Node types (as in guildPage.test.tsx).
import { readFileSync } from 'node:fs';

const NOW = Date.parse('2027-01-15T08:00:00Z');
const base: GuildSharing = { state: 'off', reason: 'hub_not_configured', source: null, observed_at: null, received_at: null, expires_at: null };
const text = (html: string) => html.replace(/<[^>]+>/g, ' ').replace(/&#x27;/g, "'").replace(/&amp;/g, '&').replace(/\s+/g, ' ').trim();
// Lead's copy decision (2026-12-11): the read-error sentence is these two sentences for every case, with no middle part.
const [UNREAD, TODO] = ["Couldn't read the guild sharing status.", 'Try again later, or reopen Kitguide.'];
const render = (status: GuildSharing | null, error = '') => renderToStaticMarkup(<GuildSharingStatus status={status} error={error} now={NOW}/>);

afterEach(() => { invoke.mockReset(); vi.unstubAllGlobals(); });

describe('GuildSharingStatus states', () => {
  it('off: no guild hub is configured, so nothing is shared', () => {
    const html = render(base);
    expect(html).toMatch(/^<article class="panel" aria-labelledby="guild-sharing-heading">/);
    expect(text(html)).toContain('Guild sharing');
    expect(text(html)).toContain('Off. Kitguide is not connected to a guild hub, so nothing is shared.');
    expect(html).not.toContain('notice');
  });

  it('off: not paired', () => {
    expect(text(render({ ...base, state: 'not_paired', reason: 'not_paired' })))
      .toContain('Off. This PC is not paired with a guild hub, so nothing is shared.');
  });

  it('no consent', () => {
    expect(text(render({ ...base, state: 'no_consent', reason: 'no_consent' })))
      .toContain('Off. You have not agreed to share your installed addons, so nothing is shared.');
  });

  it('ready and waiting are on but not yet shared', () => {
    expect(text(render({ ...base, state: 'ready', reason: null }))).toContain('On. Kitguide shares your installed addons at its next check.');
    expect(text(render({ ...base, state: 'waiting', reason: 'upload_throttled' }))).toContain('On. The guild hub asked Kitguide to wait before sharing again.');
  });

  it('sharing shows the source and the age of what was shared', () => {
    const html = render({ ...base, state: 'sharing', reason: null, source: 'addon_files', observed_at: '2027-01-15T07:55:00.000Z',
      received_at: NOW - 4 * 60_000, expires_at: NOW + 30 * 86_400_000 });
    expect(text(html)).toContain('On. Your installed addons are shared with your guild.');
    expect(text(html)).toContain('Source: addon files · 5 min old');
  });

  it('sharing with an unknown source or age says Unknown with a reason, never blank or 0', () => {
    const html = text(render({ ...base, state: 'sharing', reason: null, source: null, observed_at: null }));
    expect(html).toContain('Source: Unknown (not recorded) · Read: Unknown (not recorded)');
    expect(html).not.toMatch(/Read 0|Source: ·/);
  });

  it('kept newer: the hub kept a newer copy, so this list is not shown as shared', () => {
    const html = text(render({ ...base, state: 'kept_newer', reason: 'kept_newer', received_at: NOW - 60_000, expires_at: NOW + 30 * 86_400_000 }));
    expect(html).toContain('On. The guild hub kept a newer addon list than the one Kitguide sent, so this one is not shared yet. Kitguide sends it again at its next check.');
    expect(html).not.toContain('are shared with your guild');
    expect(html).not.toContain('Source:');
  });

  it('an unreadable hub answer is an error notice with its meaning', () => {
    expect(text(render({ ...base, state: 'error', reason: 'unreadable_response' })))
      .toContain('Guild sharing stopped: the guild hub’s answer could not be read; Kitguide tries again later.');
  });

  it('an unexpected engine failure is an error notice with its meaning, never raw text', () => {
    const html = text(render({ ...base, state: 'error', reason: 'sharing_failed' }));
    expect(html).toContain('Guild sharing stopped: Kitguide hit an unexpected problem while sharing; it tries again at its next check.');
    expect(html).not.toContain('(sharing_failed)');
  });

  it('a busy sharing record is an error notice with its meaning, never raw text', () => {
    const html = text(render({ ...base, state: 'error', reason: 'state_busy' }));
    expect(html).toContain('Guild sharing stopped: another Kitguide window is sending right now; Kitguide tries again at its next check.');
    expect(html).not.toContain('(state_busy)');
  });

  it('signed out: a notice says the user is signed out of the guild hub and sharing stopped', () => {
    const html = render({ ...base, state: 'signed_out', reason: 'signed_out' });
    expect(html).toContain('<div class="notice" role="alert">');
    expect(text(html)).toContain('You are signed out of the guild hub. Guild sharing stopped.');
  });

  it('error: a notice with the code’s meaning, never the hub’s body text', () => {
    const html = render({ ...base, state: 'error', reason: 'guild_frozen' });
    expect(html).toContain('<div class="notice error" role="alert">');
    expect(text(html)).toContain('Guild sharing stopped: the guild is frozen.');
    expect(text(render({ ...base, state: 'error', reason: 'something_new' }))).toContain('Guild sharing stopped (something_new).');
  });

  it('a status that cannot be read is an error notice', () => {
    const html = render(null, 'Engine stopped');
    expect(html).toContain('notice error');
    expect(html.replace(/&#x27;/g, "'")).toContain(`<div class="notice error" role="alert"><span>${UNREAD} ${TODO}</span><details><summary>Details</summary>Engine stopped</details></div>`);
    expect(text(html)).toContain(`${UNREAD} ${TODO} Details Engine stopped`);
    expect(html).not.toMatch(/isn&#x27;t shown|out of date/);
    expect(html.split('<details')[0]).not.toContain('Engine stopped');
    expect(html).not.toMatch(/<details open|Checking guild sharing|could not be read:/);
  });

  it('a failed refresh with an earlier status shows the same sentence and keeps the status', () => {
    const html = render({ ...base, state: 'ready', reason: null }, 'Engine <b>stopped</b> & gone');
    const [banner, rest] = html.split('</details></div>');
    expect(text(banner)).toBe(`Guild sharing ${UNREAD} ${TODO} Details Engine &lt;b&gt;stopped&lt;/b&gt; & gone`);
    expect(banner).toContain('<summary>Details</summary>Engine &lt;b&gt;stopped&lt;/b&gt; &amp; gone');
    expect(banner.split('<details')[0]).not.toMatch(/stopped|gone/);
    expect(banner).toContain('role="alert"');
    expect(text(rest)).toBe('On. Kitguide shares your installed addons at its next check.');
  });

  it('the read-error banner uses sentence case, calm words and no raw colour', () => {
    const banner = text(render(null, 'x'));
    expect(banner.match(/\b[A-Z]{3,}\b/g)).toBeNull();
    expect(banner).not.toMatch(/!|N\/A|Addonwell|Oops/);
    expect(render(null, 'x')).toMatch(/<summary>[A-Z][a-z]*<\/summary>/);
    expect(source).not.toMatch(/#[0-9a-f]{3,8}\b|\b(rgba?|hsla?)\(/i);
    for (const name of ['GuildSharingStatus.test.tsx', 'guildPage.test.tsx']) expect(readFileSync(new URL(`./${name}`, import.meta.url), 'utf8')).not.toMatch(/#[0-9a-f]{3,8}\b|\b(rgba?|hsla?)\(/i);
  });

  it('the read-error sentence takes the error text colour, not the panel paragraph colour', () => {
    // .panel p sets its own colour, so a <p> in the banner would lose the --error-text colour of .notice.error.
    const [css, tokens] = ['style.css', 'tokens.css'].map(name => readFileSync(new URL(`./${name}`, import.meta.url), 'utf8') as string);
    expect(css).toMatch(/\.panel p\{color:/);
    const token = (name: string) => tokens.match(new RegExp(`--${name}:([^;]+);`))?.[1] ?? `missing --${name}`;
    expect(css).toContain(`.notice.error{background:${token('error-bg')};border-color:${token('error-border')};color:${token('error-text')}}`);
    for (const status of [null, { ...base, state: 'ready', reason: null }] as const) {
      const banner = render(status, 'x').split('<div class="notice error" role="alert">')[1].split('</div>')[0];
      expect(banner).toMatch(/^<span>Couldn&#x27;t read/);
      expect(banner).not.toMatch(/<p[ >]/);
    }
  });

  it('shows a loading line before the first status, and has nothing to focus or animate', () => {
    expect(text(render(null))).toContain('Checking guild sharing…');
    for (const status of [base, { ...base, state: 'signed_out' as const }, { ...base, state: 'error' as const, reason: 'x' }]) {
      expect(render(status)).not.toMatch(/<button|<progress|tabindex|animation/);
    }
  });
});

describe('Guild sharing IPC', () => {
  it('reads the status and ticks through the engine bridge only', async () => {
    const fetchSpy = vi.fn();
    vi.stubGlobal('fetch', fetchSpy);
    vi.stubGlobal('XMLHttpRequest', vi.fn());
    vi.stubGlobal('WebSocket', vi.fn());
    invoke.mockResolvedValue(base);
    await loadSharing();
    await tickSharing();
    expect(invoke.mock.calls).toEqual([
      ['request', { action: 'guild_sharing_status', payload: {} }],
      ['request', { action: 'guild_sharing_tick', payload: {} }],
    ]);
    expect(fetchSpy).not.toHaveBeenCalled();
    expect(XMLHttpRequest).not.toHaveBeenCalled();
    expect(WebSocket).not.toHaveBeenCalled();
  });

  it('refresh ticks, and falls back to reading the status when the engine refuses the tick', async () => {
    invoke.mockResolvedValueOnce({ ...base, state: 'ready', reason: null });
    expect((await refreshSharing()).state).toBe('ready');
    invoke.mockRejectedValueOnce('An action is still running. Wait for its result.').mockResolvedValueOnce(base);
    expect(await refreshSharing()).toEqual(base);
    expect(invoke.mock.calls.map(call => call[1].action)).toEqual(['guild_sharing_tick', 'guild_sharing_tick', 'guild_sharing_status']);
  });
});
