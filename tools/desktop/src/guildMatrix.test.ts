import { describe, expect, it } from 'vitest';
import { COLUMNS, bandOf, matrixRows, shareHeader } from './guildMatrix';
import type { GuildSharing } from './GuildSharingStatus';
import source from './guildMatrix.ts?raw';

const pkg = (id: string, name: string, version: unknown) => ({ id, name, version: version as string });
const you = (version: string | null) => ({ you: { version, source: 'On this PC' } });

describe('matrixRows', () => {
  it('has one column, You', () => expect(COLUMNS).toEqual([{ id: 'you', label: 'You' }]));
  it('gives one row per package keyed by id, sorted by name then key, each on this PC', () => {
    const input = [pkg('c', 'TestBags', '3.0.1'), pkg('b', 'GoldfixTimers', '1.4.2'), pkg('z', 'GoldfixMaps', '2.1.0'), pkg('a', 'GoldfixMaps', '2.0.0')];
    const rows = matrixRows(input);
    expect(rows).toEqual([{ key: 'a', name: 'GoldfixMaps', cells: you('2.0.0') }, { key: 'z', name: 'GoldfixMaps', cells: you('2.1.0') },
      { key: 'b', name: 'GoldfixTimers', cells: you('1.4.2') }, { key: 'c', name: 'TestBags', cells: you('3.0.1') }]);
    expect(matrixRows([...input].reverse())).toEqual(rows);
    expect(matrixRows([])).toEqual([]);
  });
  it('trims the version; an empty, blank or missing version is null (Unknown)', () => {
    const rows = matrixRows([pkg('a', 'A', ' 1.0 '), pkg('b', 'B', ''), pkg('c', 'C', '  '), pkg('d', 'D', null), pkg('e', 'E', 7)]);
    expect(rows.map(row => row.cells.you.version)).toEqual(['1.0', null, null, null, null]);
  });
  it('does not change its input', () => {
    const input = Object.freeze([Object.freeze(pkg('b', 'Zed', ' 1 ')), Object.freeze(pkg('a', 'Ann', ''))]);
    const before = JSON.stringify(input);
    expect(() => matrixRows(input as never)).not.toThrow();
    expect(JSON.stringify(input)).toBe(before);
  });
  it('is pure: no React, only type imports from api, no member text and no colour literal', () => {
    expect(source).not.toMatch(/from 'react'/);
    expect(source.match(/^import .*$/gm)).toEqual(["import { ageLabel } from './age';", "import type { Addon } from './api';",
      "import type { GuildSharing } from './GuildSharingStatus';"]);
    expect(source).not.toMatch(/Member/);
    expect(source).not.toMatch(/#[0-9a-f]{3,8}\b|\b(rgba?|hsla?)\(/i);
  });
});

const H = 3600 * 1000, DAY = 24 * H, NOW = Date.parse('2026-12-07T18:00:00Z');
const sharing = (observed_at: unknown): GuildSharing =>
  ({ state: 'sharing', reason: null, source: 'addon_files', observed_at: observed_at as string, received_at: null, expires_at: null });
const UNREAD = 'Shared · Unknown (read time not recorded)';

describe('bandOf', () => {
  it('is fresh up to 24 h, aging up to 7 days, stale after, boundaries inclusive', () => {
    expect([0, DAY, DAY + 1000, 7 * DAY, 7 * DAY + 1000].map(bandOf)).toEqual(['fresh', 'fresh', 'aging', 'aging', 'stale']);
  });
});

describe('shareHeader', () => {
  it('is Unknown with its reason before the status loads', () => expect(shareHeader(null, NOW)).toBe('Unknown (sharing status not loaded)'));
  it('is Not shared for every state but sharing, whatever the read time', () => {
    for (const state of ['off', 'not_paired', 'no_consent', 'ready', 'waiting', 'kept_newer', 'signed_out', 'error', 'later_state'])
      expect(shareHeader({ ...sharing('2026-12-07T15:00:00Z'), state } as GuildSharing, NOW)).toBe('Not shared');
  });
  it('says the age and the band for a readable read time, in any zone', () => {
    expect(shareHeader(sharing('2026-12-07T15:00:00Z'), NOW)).toBe('Shared · 3 h old · fresh');
    expect(shareHeader(sharing('2026-12-08T05:00:00+14:00'), NOW)).toBe('Shared · 3 h old · fresh');
    expect(shareHeader(sharing('2026-12-06T18:00:00Z'), NOW)).toBe('Shared · 1 day old · fresh');
    expect(shareHeader(sharing('2026-12-06T17:59:59Z'), NOW)).toBe('Shared · 1 day old · aging');
    expect(shareHeader(sharing('2026-11-30T18:00:00Z'), NOW)).toBe('Shared · 7 days old · aging');
    expect(shareHeader(sharing('2026-11-30T17:59:59Z'), NOW)).toBe('Shared · 7 days old · stale');
    expect(shareHeader(sharing('2000-01-01T00:00:00Z'), NOW)).toMatch(/^Shared · \d+ days old · stale$/);
  });
  it('a read time up to 5 minutes ahead is just now and fresh; further ahead is Unknown', () => {
    expect(shareHeader(sharing('2026-12-07T18:05:00Z'), NOW)).toBe('Shared · just now · fresh');
    expect(shareHeader(sharing('2026-12-07T18:05:01Z'), NOW)).toBe(UNREAD);
  });
  it('a missing, empty, zone-less, garbage or wrong-type read time, or a bad now, is Unknown with its reason', () => {
    for (const at of [null, undefined, '', '2026-12-07T15:00:00', 'garbage', 1765120000000, '2027-12-07T15:00:00Z'])
      expect(shareHeader(sharing(at), NOW)).toBe(UNREAD);
    expect(shareHeader(sharing('2026-12-07T15:00:00Z'), NaN)).toBe(UNREAD);
  });
  it('never says 0, blank, N/A or a negative age', () => {
    const states = ['off', 'sharing'].map(state => ({ ...sharing('2026-12-07T15:00:00Z'), state }) as GuildSharing);
    const out = [null, ...states, ...['2026-12-07T18:04:00Z', '', 'x', '1999-01-01T00:00:00Z'].map(sharing)].map(s => shareHeader(s, NOW));
    for (const line of out) expect(line).toMatch(/^(Not shared|Unknown \([a-z ]+\)|Shared · (Unknown \([a-z ]+\)|(just now|\d+ (min|h|days?) old) · (fresh|aging|stale)))$/);
    expect(out.join('|')).not.toMatch(/(^|\D)0 |N\/A|-\d/);
  });
});
