import { describe, expect, it, vi } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
vi.mock('./api', () => ({ request: vi.fn() }));
import { goldTrend } from './goldTrend';
import { CAPTION, GAP, GoldTrendSection, NO_GOLD } from './GoldTrendSection';
import { RosterList, goldSection } from './RosterPage';
import type { SkillDay, SkillsCharacter, SkillsView } from './skills';
import logicSource from './goldTrend.ts?raw';
import sectionSource from './GoldTrendSection.tsx?raw';
import pageSource from './RosterPage.tsx?raw';

// Synthetic Test names only. dates(n) gives n days 2026-11-01 onward with gold rising by 1 silver a day.
const day = (date: string, gold_copper: number | null): SkillDay => ({ date, gold_copper, skills: gold_copper === null ? [] : null });
const dates = (n: number) => Array.from({ length: n }, (_, i) => day(`2026-11-${String(i + 1).padStart(2, '0')}`, 100 * (i + 1)));
const who = (display_name: string, history: SkillDay[] | null): SkillsCharacter => ({ display_name, updated: null, professions: null, history });
const html = (characters: SkillsCharacter[]) => renderToStaticMarkup(<GoldTrendSection characters={characters} />).replace(/&#x27;/g, "'");
const cells = (markup: string) => markup.split('<tr>').slice(2).map(row => [...row.matchAll(/<td>([^<]*)<\/td>/g)].map(m => m[1]));
const texts = (markup: string) => [...markup.matchAll(/<(?:h2|h3|p|caption|th scope="col")>([^<]*)</g)].map(m => m[1]);
const view = (characters: SkillsCharacter[], extra: Partial<SkillsView> = {}): SkillsView => ({ found: true, name: 'profession-skills.json', generated_at: '2026-12-07T15:00:00Z', characters, error: '', ...extra });

describe('goldTrend', () => {
  it('keeps the newest 14 gold days newest first whatever the input order, and counts exactly the older ones not shown', () => {
    const twenty = dates(20), before = JSON.stringify(twenty);
    const { rows, hidden } = goldTrend([...twenty.slice(5), ...twenty.slice(0, 5)]);
    expect([rows.map(row => row.date), hidden]).toEqual([dates(20).slice(6).reverse().map(d => d.date), 6]);
    expect(JSON.stringify(twenty)).toBe(before);
    expect([goldTrend(dates(15)).hidden, goldTrend(dates(14)).hidden, goldTrend(dates(14)).rows.length]).toEqual([1, 0, 14]);
    for (const shown of [0, -1]) expect(goldTrend(dates(3), shown)).toEqual({ rows: [], hidden: 3 });
    expect(texts(html([who('Testa Shaman', dates(20))])).slice(-1)).toEqual(['6 older days are not shown.']);
    expect(texts(html([who('Testa Shaman', dates(15))])).slice(-1)).toEqual(['1 older day is not shown.']);
    expect(html([who('Testa Shaman', dates(14))])).not.toContain('older');
  });
  it('words each change against the next older gold day, also a hidden one, and the oldest is the first saved day', () => {
    const rows = (history: SkillDay[]) => cells(html([who('Testa Shaman', history)]));
    expect(rows([day('2026-12-04', 1500000), day('2026-12-05', 1650000)])).toEqual([['2026-12-05', '165g 0s 0c', 'up 15g 0s 0c'], ['2026-12-04', '150g 0s 0c', 'First saved day']]);
    expect(rows([day('2026-12-04', 12345), day('2026-12-05', 12345)])[0][2]).toBe('no change');
    expect(rows([day('2026-12-04', 220000), day('2026-12-05', 20000)])[0][2]).toBe('down 20g 0s 0c');
    expect(rows([day('2026-12-04', 9007199254740991), day('2026-12-05', 0)])[0]).toEqual(['2026-12-05', '0g 0s 0c', 'down 900719925474g 9s 91c']);
    const fifteen = rows(dates(15));
    expect([fifteen.length, fifteen[13]]).toEqual([14, ['2026-11-02', '0g 2s 0c', 'up 0g 1s 0c']]); // against the hidden 2026-11-01
    expect(goldTrend(dates(1)).rows[0].change).toEqual({ kind: 'first' });
  });
  it('skips a day without gold: not a row, not hidden, and the next newer day compares to the last day with gold', () => {
    expect(goldTrend([day('2026-12-03', 500000), day('2026-12-04', null), day('2026-12-05', 450000)])).toEqual({ hidden: 0,
      rows: [{ date: '2026-12-05', copper: 450000, change: { kind: 'down', copper: 50000 } }, { date: '2026-12-03', copper: 500000, change: { kind: 'first' } }] });
    expect(goldTrend([...dates(14), day('2026-12-01', null)]).hidden).toBe(0);
    expect(cells(html([who('Testu Mage', [day('2026-12-06', 0)])]))).toEqual([['2026-12-06', '0g 0s 0c', 'First saved day']]);
  });
  it('says No gold saved yet, with no table, for no history, an empty one or only days without gold, and leaves the others as they are', () => {
    for (const history of [null, [], [day('2026-12-04', null)]]) {
      expect(goldTrend(history)).toEqual({ rows: [], hidden: 0 });
      expect(texts(html([who('Testi Ghost', history)]))).toEqual(['Gold trend', GAP, 'Testi Ghost', NO_GOLD]);
    }
    const markup = html([who('Testi Ghost', null), who('Testu Mage', [day('2026-12-06', 0)])]);
    expect(texts(markup)).toEqual(['Gold trend', GAP, 'Testi Ghost', NO_GOLD, 'Testu Mage', CAPTION, 'Date', 'Gold', 'Change']);
    expect(markup.match(/<table/g)).toHaveLength(1);
  });
});
describe('GoldTrendSection', () => {
  it('says once that played time is not shown, shows dates as saved, and draws no chart', () => {
    expect([GAP, CAPTION]).toEqual(["Played time isn't in your Waypoint files yet.", 'Dates are the days Mastercraft saved.']);
    for (const characters of [[who('Testa Shaman', dates(20)), who('Testi Ghost', null)], [who('Testi Ghost', null)]]) {
      const markup = html(characters);
      expect(markup.split(`<p>${GAP}</p>`)).toHaveLength(2);
      expect(markup.match(/played/gi)).toEqual(['Played']);
      expect(markup).not.toMatch(/<svg|<canvas|<progress|<meter|progressbar|<details|<button|tabindex|style=|!|N\/A|Unknown|Addonwell|>\s*<\/(p|td)>/i);
      expect(markup).not.toMatch(/level|last seen|character/i); // landed E2E blocks: alt-roster absent, since-yesterday "Character" end
    }
  });
  it('keeps headings, caption and column headers sentence case and reuses the roster table and panel classes', () => {
    const markup = html([who('Testa Shaman', dates(20))]);
    for (const text of texts(markup).filter(t => !t.startsWith('Testa')).map(t => t.replace(/Mastercraft|Waypoint/g, n => n.toLowerCase()))) expect(text).toBe(text[0] + text.slice(1).toLowerCase());
    expect(markup).toContain('<div class="panel"><h3>Testa Shaman</h3><table class="cooldown-table roster-table"><caption>');
    expect([...markup.matchAll(/class="([^"]*)"/g)].map(m => m[1]).filter(c => c !== 'panel' && c !== 'cooldown-table roster-table')).toEqual([]);
  });
});
describe('Alt roster page', () => {
  const list = (below?: ReturnType<typeof goldSection>) => renderToStaticMarkup(<RosterList view={view([who('Testa Shaman', dates(2))])} error="" onRetry={() => {}} below={below} />);
  it('renders the section at the end of the page, below the table, and without it the markup is as before', () => {
    const page = list(goldSection({ view: view([who('Testa Shaman', dates(2))]), error: '' }));
    expect(page).toMatch(/<\/table><section><h2>Gold trend<\/h2>.*<\/section><\/section>$/);
    expect(page.replace(/<section><h2>Gold trend.*<\/section>(?=<\/section>$)/, '')).toBe(list());
    expect(list()).toBe(renderToStaticMarkup(<RosterList view={view([who('Testa Shaman', dates(2))])} error="" onRetry={() => {}} />));
  });
  it('fills the section only for a loaded view with characters and no error', () => {
    const testi = who('Testi Ghost', null);
    expect(goldSection({ view: view([testi]), error: '' })).toMatchObject({ type: GoldTrendSection, props: { characters: [testi] } });
    for (const state of [{ view: null, error: '' }, { view: null, error: 'gone' }, { view: view([testi]), error: 'gone' }, { view: view([]), error: '' },
      { view: view([testi], { error: 'This file needs a newer Kitguide version.' }), error: '' }, { view: view([], { found: false }), error: '' }]) expect(goldSection(state)).toBeUndefined();
  });
  it('adds no load, timer, action, date parsing, colour literal or component library', () => {
    for (const source of [logicSource, sectionSource]) {
      for (const word of ['loadSkills', 'request(', 'fetch(', 'XMLHttpRequest', 'WebSocket', 'setInterval', 'setTimeout', 'useEffect', 'useState', 'onClick', 'Date(', 'Date.parse', 'recharts', '@tanstack']) expect(source).not.toContain(word);
      expect(source).not.toMatch(/#[0-9a-f]{3,8}\b|\b(rgba?|hsla?)\(|<svg|<canvas|<progress|<meter/i);
    }
    expect(pageSource.match(/loadSkills\(\)/g)).toHaveLength(1);
    expect(pageSource).not.toMatch(/#[0-9a-f]{3,8}\b|\b(rgba?|hsla?)\(/i);
  });
});
