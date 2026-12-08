import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
const request = vi.hoisted(() => vi.fn());
vi.mock('./api', () => ({ request }));
import ReadyBadge, { ReadyCount } from './ReadyBadge.tsx';
import { badgeFor, badgeText, readyCount, watchCooldowns } from './readyBadge.ts';
import type { CooldownRow, CooldownsView } from './cooldowns';
import appSource from './App.tsx?raw';
import ageSource from './age.ts?raw';
import logicSource from './readyBadge.ts?raw';
import badgeSource from './ReadyBadge.tsx?raw';

const NOW = 1796666400; // 2026-12-07T18:00:00Z
const row = (character: string, ready_at: number): CooldownRow => ({ character, name: `Cooldown ${ready_at}`, spell_id: 1, item_id: null, shared_group: null, ready_at, dur: 3600 });
const view = (rows: CooldownRow[], extra: Partial<CooldownsView> = {}): CooldownsView =>
  ({ found: true, name: 'profession-cooldowns.json', generated_at: '2026-12-07T15:00:00Z', rows, error: '', ...extra });
const render = (value: CooldownsView | null) => renderToStaticMarkup(<ReadyCount view={value} nowMs={NOW * 1000} />);
const TAIL = 'From your cooldowns file, 3 h old. Cooldowns you used since are not counted.';
const settle = () => vi.advanceTimersByTimeAsync(0);
function harness() {
  const win = new EventTarget(), state = { view: null as CooldownsView | null, now: 0, views: [] as (CooldownsView | null)[] };
  const stop = watchCooldowns(win, value => { state.view = value; state.views.push(value); }, now => { state.now = now; });
  const focus = () => win.dispatchEvent(new Event('focus'));
  return { focus, state, stop, shown: () => renderToStaticMarkup(<ReadyCount view={state.view} nowMs={state.now} />) };
}
beforeEach(() => { request.mockReset(); vi.useFakeTimers({ now: NOW * 1000 }); });
afterEach(() => vi.useRealTimers());

describe('the ready count', () => {
  it('counts rows ready at 0, at now and before now, not one second after, and counts rows not characters', () => {
    expect(readyCount([row('Testa Shaman', 0), row('Testa Shaman', NOW), row('Testo Druid', NOW - 1), row('Testo Druid', NOW + 1)], NOW)).toBe(3);
    expect(render(view([row('Testa Shaman', 0), row('Testa Shaman', NOW - 60)]))).toBe(`<b title="2 cooldowns ready. ${TAIL}" aria-label="2 cooldowns ready. ${TAIL}">2</b>`);
  });
  it('shows nothing for no rows, only future rows, no view, no file, an error, or rows that are not a list', () => {
    for (const value of [view([]), view([row('Testa Shaman', NOW + 1)]), null, view([row('Testa Shaman', 0)], { found: false }),
      view([row('Testa Shaman', 0)], { error: 'The cooldowns file could not be read.' }), view(null as unknown as CooldownRow[])]) {
      expect(render(value)).toBe('');
      expect(badgeFor(value, NOW * 1000)).toBeNull();
    }
    expect(badgeText(0, '2026-12-07T15:00:00Z', NOW * 1000)).toBeNull();
  });
  it('says cooldown for exactly 1 and cooldowns otherwise, ends with the age and the not-counted sentence, and never shouts', () => {
    expect(badgeText(1, '2026-12-07T15:00:00Z', NOW * 1000)).toBe(`1 cooldown ready. ${TAIL}`);
    expect(badgeText(3, '2026-12-07T15:00:00Z', NOW * 1000)).toBe(`3 cooldowns ready. ${TAIL}`);
    expect(badgeText(2, 'not a time', NOW * 1000)).toBe('2 cooldowns ready. From your cooldowns file, age Unknown. Cooldowns you used since are not counted.');
    expect(badgeText(1, '2026-12-07T17:59:30Z', NOW * 1000)).toBe('1 cooldown ready. From your cooldowns file, just now. Cooldowns you used since are not counted.');
    for (const count of [1, 2, 10000]) expect(badgeText(count, '', NOW * 1000)).not.toMatch(/!|\p{Extended_Pictographic}|Professions|Raid readiness/u);
  });
  it('renders nothing before the first load, so a slow load leaves the nav as it was', () => expect(renderToStaticMarkup(<ReadyBadge />)).toBe(''));
});
describe('loading and the clock', () => {
  it('loads on start and on each focus, follows the new rows, and stops listening after cleanup', async () => {
    request.mockResolvedValueOnce(view([row('Testa Shaman', 0)])).mockResolvedValueOnce(view([row('Testa Shaman', 0), row('Testo Druid', NOW - 5)]));
    const w = harness(); await settle();
    expect(w.shown()).toContain('>1</b>');
    w.focus(); await settle();
    expect(w.shown()).toContain('>2</b>');
    expect(request.mock.calls).toEqual([['cooldowns_view'], ['cooldowns_view']]);
    w.stop(); w.focus(); await settle();
    expect(request).toHaveBeenCalledTimes(2);
  });
  it('shows nothing and no error text when the load fails or finds no file, and ignores a late older reply', async () => {
    let late: (value: CooldownsView) => void = () => {};
    request.mockRejectedValueOnce(new Error('engine stopped')).mockResolvedValueOnce(view([], { found: false }))
      .mockReturnValueOnce(new Promise(resolve => { late = resolve; })).mockResolvedValueOnce(view([row('Testa Shaman', 0)]));
    const w = harness(); await settle();
    expect([w.state.view, w.shown()]).toEqual([null, '']);
    w.focus(); await settle();
    expect(w.shown()).toBe('');
    w.focus();
    w.focus(); await settle();
    late(view([row('Testa Shaman', 0), row('Testo Druid', 0), row('Testi Ghost', 0)]));
    await settle(); expect(w.shown()).toContain('>1</b>');
    expect(w.state.views.map(value => value?.rows.length ?? null)).toEqual([null, 0, 1]);
    w.stop();
  });
  it('counts a cooldown 30 s ahead only after the 60 s tick, and leaves no timer after cleanup', async () => {
    request.mockResolvedValue(view([row('Testa Shaman', NOW + 30)]));
    const w = harness(); await settle();
    expect([vi.getTimerCount(), w.shown()]).toEqual([1, '']);
    await vi.advanceTimersByTimeAsync(59_999);
    expect(w.shown()).toBe('');
    await vi.advanceTimersByTimeAsync(1);
    expect([w.state.now, w.shown()]).toEqual([(NOW + 60) * 1000, expect.stringContaining('>1</b>')]);
    w.stop();
    expect(vi.getTimerCount()).toBe(0);
    await vi.advanceTimersByTimeAsync(120_000);
    expect(w.state.now).toBe((NOW + 60) * 1000);
  });
});
describe('the nav and the design rules', () => {
  it('puts the badge after the Professions label and leaves every other nav line and the Page union as they were', () => {
    const line = (label: string) => appSource.split('\n').find(text => text.includes(`</span> ${label}`))?.trim();
    expect(line('Professions')).toBe(`<button className={page === 'professions' ? 'active' : ''} onClick={() => setPage('professions')}><span>⚒</span> Professions <ReadyBadge /></button>`);
    expect(line('Raid readiness')).toBe(`<button className={page === 'raid' ? 'active' : ''} onClick={() => setPage('raid')}><span>⚔</span> Raid readiness</button>`);
    expect(line('Updates')).toContain('Updates <b>{updates.length || \'\'}</b></button>');
    expect(appSource).toContain("type Page = 'updates' | 'collection' | 'settings' | 'features' | 'professions' | 'raid';");
    expect(appSource.match(/<ReadyBadge \/>/g)).toHaveLength(1);
    // './ReadyBadge' would resolve to readyBadge.ts first on a case-insensitive disk (Windows), so both imports name the extension.
    expect(appSource).toContain("import ReadyBadge from './ReadyBadge.tsx';");
    expect(badgeSource).toContain("from './readyBadge.ts';");
  });
  it('uses no colour literal, no network, no write action and exactly one timer, and keeps the existing nav count style', () => {
    const sources = [ageSource, logicSource, badgeSource];
    for (const source of sources)
      expect(source).not.toMatch(/#[0-9a-f]{3,8}\b|\b(?:rgba?|hsla?)\(|fetch\(|XMLHttpRequest|WebSocket|setTimeout|localStorage|style=|className|start_job|_save|_write|request\(/i);
    expect(sources.join('\n').match(/setInterval\(/g)).toHaveLength(1);
    expect(logicSource).toContain('setInterval(() => onTick(Date.now()), 60_000)');
  });
});
