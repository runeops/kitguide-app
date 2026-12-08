import { describe, expect, it, vi } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
vi.mock('./api', () => ({ request: vi.fn() }));
import { changeText, sinceDay } from './sinceDay';
import { GAP, NOTHING, SinceDaySection } from './SinceDaySection';
import { RosterList, sinceSection } from './RosterPage';
import type { SkillDay, SkillsCharacter, SkillsView } from './skills';
import logicSource from './sinceDay.ts?raw';
import sectionSource from './SinceDaySection.tsx?raw';
import pageSource from './RosterPage.tsx?raw';

// Synthetic Test names only. Testa's days are listed out of order on purpose: only the two newest by date count.
const day = (date: string, gold_copper: number | null, skills: [string, number, number][] | null): SkillDay =>
  ({ date, gold_copper, skills: skills && skills.map(([name, skill_first, skill_last]) => ({ name, skill_first, skill_last })) });
const testa: SkillsCharacter = { display_name: 'Testa Shaman', updated: 1796600000, professions: null, history: [day('2026-12-05', 1650000,
  [['Leatherworking', 255, 300]]), day('2026-12-01', 900000, null), day('2026-12-04', 1500000, [['Leatherworking', 240, 255], ['Skinning', 271, 280]])] };
const testo: SkillsCharacter = { display_name: 'Testo Druid', updated: null, professions: null,
  history: [day('2026-12-05', 500000, [['Tailoring', 140, 150]]), day('2026-12-06', null, [['Tailoring', 150, 150]])] };
const testu: SkillsCharacter = { display_name: 'Testu Mage', updated: null, professions: null, history: [day('2026-12-06', 0, null)] };
const testi: SkillsCharacter = { display_name: 'Testi Ghost', updated: null, professions: null, history: null };
const html = (characters: SkillsCharacter[]) => renderToStaticMarkup(<SinceDaySection characters={characters} />).replace(/&#x27;/g, "'");
const lines = (markup: string) => [...markup.matchAll(/<(?:h2|h3|p)>([^<]*)</g)].map(m => m[1]);
const panel = (person: SkillsCharacter) => lines(html([person])).slice(3); // after the heading, the sentence and the name
const two = (older: SkillDay, newer: SkillDay) => panel({ ...testi, history: [older, newer] });
const view = (characters: SkillsCharacter[], extra: Partial<SkillsView> = {}): SkillsView => ({ found: true, name: 'profession-skills.json', generated_at: '2026-12-07T15:00:00Z', characters, error: '', ...extra });

describe('sinceDay', () => {
  it('compares the two newest days by date whatever the file order, without changing the input, and names both dates', () => {
    const before = JSON.stringify(testa.history);
    expect(sinceDay(testa.history)).toMatchObject({ from: '2026-12-04', to: '2026-12-05' });
    expect(JSON.stringify(testa.history)).toBe(before);
    expect(sinceDay([day('2026-12-05', 1, null), day('2026-12-01', 2, null)])).toMatchObject({ from: '2026-12-01', to: '2026-12-05' });
    expect(panel(testa)[0]).toBe('Between 2026-12-04 and 2026-12-05'); // not adjacent to 12-01, never called yesterday
    expect(two(day('2026-12-01', 1, null), day('2026-12-05', 1, null))[0]).toBe('Between 2026-12-01 and 2026-12-05');
  });
  it('shows gold as from, to and a worded change through formatGold, and Unknown across a null day', () => {
    const gold = (a: number | null, b: number | null) => two(day('2026-12-04', a, null), day('2026-12-05', b, null))[1];
    expect(gold(1500000, 1650000)).toBe('Gold: 150g 0s 0c to 165g 0s 0c, up 15g 0s 0c');
    expect(gold(1650000, 1500000)).toBe('Gold: 165g 0s 0c to 150g 0s 0c, down 15g 0s 0c');
    expect(gold(12345, 12345)).toBe('Gold: 1g 23s 45c to 1g 23s 45c, no change');
    expect(gold(0, 0)).toBe('Gold: 0g 0s 0c to 0g 0s 0c, no change'); // a saved 0 is a value, not Unknown
    expect(gold(9007199254740991, 0)).toBe('Gold: 900719925474g 9s 91c to 0g 0s 0c, down 900719925474g 9s 91c');
    expect(gold(1500000, null)).toBe('Gold: Unknown for 2026-12-05');
    expect(gold(null, 1500000)).toBe('Gold: Unknown for 2026-12-04'); // never taken from an older day
    expect(gold(null, null)).toBe('Gold: Unknown for 2026-12-05');
    expect(sinceDay([day('2026-12-03', 7, null), day('2026-12-04', null, null), day('2026-12-05', 9, null)])!.gold).toEqual({ kind: 'unknown', date: '2026-12-04' });
  });
  it('lists only skills saved on both days whose last value differs, with up or down, never skill_first', () => {
    expect(panel(testa).slice(2)).toEqual(['Leatherworking 255 to 300, up 45']); // Skinning is on one day only
    expect(html([testa])).not.toMatch(/Skinning|240|271|280/);
    const skills = (older: [string, number, number][], newer: [string, number, number][]) => two(day('2026-12-04', null, older), day('2026-12-05', null, newer)).slice(2);
    expect(skills([['Alchemy', 1, 200], ['Mining', 2, 90]], [['Alchemy', 3, 180], ['Mining', 4, 95]])).toEqual(['Alchemy 200 to 180, down 20', 'Mining 90 to 95, up 5']);
    expect(skills([['mining', 1, 50]], [['Mining', 1, 75]])).toEqual(['No profession skill changes.']); // case-sensitive as saved
    expect(skills([['Zz', 1, 1], ['Aa', 1, 1]], [['Zz', 1, 2], ['Aa', 1, 2]])).toEqual(['Zz 1 to 2, up 1', 'Aa 1 to 2, up 1']); // newer day's order
    expect(changeText(300, 255)).toBe('300 to 255, down 45');
  });
  it('says Unknown for a day with no skills, keeps gold, and says no changes when both match', () => {
    expect(two(day('2026-12-04', 1, [['Tailoring', 1, 5]]), day('2026-12-05', 2, null)))
      .toEqual(['Between 2026-12-04 and 2026-12-05', 'Gold: 0g 0s 1c to 0g 0s 2c, up 0g 0s 1c', 'Profession skills: Unknown for 2026-12-05']);
    expect(two(day('2026-12-04', 1, null), day('2026-12-05', 2, [['Tailoring', 1, 5]]))[2]).toBe('Profession skills: Unknown for 2026-12-04');
    expect(panel(testo)).toEqual(['Between 2026-12-05 and 2026-12-06', 'Gold: Unknown for 2026-12-06', 'No profession skill changes.']);
  });
  it('says there is nothing to compare for fewer than two days, and leaves the other characters as they are', () => {
    for (const history of [null, [], [day('2026-12-06', 0, null)]]) { expect(sinceDay(history)).toBeNull(); expect(panel({ ...testu, history })).toEqual([NOTHING]); }
    expect(lines(html([testu, testa, testi]))).toEqual(['Since your previous saved day', GAP, 'Testu Mage', NOTHING, 'Testa Shaman',
      'Between 2026-12-04 and 2026-12-05', 'Gold: 150g 0s 0c to 165g 0s 0c, up 15g 0s 0c', 'Leatherworking 255 to 300, up 45', 'Testi Ghost', NOTHING]);
  });
});
describe('SinceDaySection', () => {
  it('says once, in a plain sentence, that levels, quests and kills are not shown, and names them nowhere else', () => {
    expect(GAP).toBe("Levels, quests and kills aren't in your Waypoint files yet.");
    for (const characters of [[testa, testo, testu, testi], [testu, testi]]) {
      const markup = html(characters);
      expect(markup.split(`<p>${GAP}</p>`)).toHaveLength(2);
      expect(markup.match(/\b(levels?|quests?|kills?|yesterday)\b/gi)).toEqual(['Levels', 'quests', 'kills']);
      expect(markup).not.toMatch(/<details|Character|!|N\/A|Addonwell|>\s*<\/p>|>0</); // no line may start an E2E "Character" block
    }
  });
  it('keeps headings sentence case and shows numbers only as saved or as a difference of two saved numbers', () => {
    const markup = html([testa, testo, testu, testi]);
    for (const [, text] of markup.matchAll(/<(?:h1|h2|button|th[^>]*|div class="eyebrow")>([^<]*)</g)) expect(text).toBe(text[0] + text.slice(1).toLowerCase());
    expect(markup.match(/<h3>[^<]*<\/h3>/g)).toEqual(['Testa Shaman', 'Testo Druid', 'Testu Mage', 'Testi Ghost'].map(name => `<h3>${name}</h3>`));
    expect(markup.match(/<div class="panel">/g)).toHaveLength(4);
    expect(markup).not.toMatch(/<table|<button|tabindex|empty-symbol|style=/i); // panels only: no table, no action, no empty state
    expect(markup.match(/\b\d+\b/g)!.filter(n => !/^(2026|12|0[1-6]|0|150|165|15|255|300|45)$/.test(n))).toEqual([]);
  });
});
describe('Alt roster page', () => {
  const list = (extra?: ReturnType<typeof sinceSection>) => renderToStaticMarkup(<RosterList view={view([testa])} error="" onRetry={() => {}} extra={extra} />);
  it('renders the section after the note and above the table, and without it the markup is as before', () => {
    const page = list(sinceSection({ view: view([testa]), error: '' }));
    expect(page.indexOf('</p><section><h2>Since your previous saved day</h2>')).toBeGreaterThan(page.indexOf('<p>Level and last seen'));
    expect(page.indexOf('</section><table')).toBeGreaterThan(0);
    expect(page.replace(/<section>.*?<\/section>/, '')).toBe(list());
    expect(list()).toContain('played it.</p><table class="cooldown-table roster-table">'); // the note is followed directly by the table
  });
  it('fills the section only for a loaded view with characters and no error', () => {
    expect(sinceSection({ view: view([testi]), error: '' })).toMatchObject({ type: SinceDaySection, props: { characters: [testi] } });
    for (const state of [{ view: null, error: '' }, { view: null, error: 'gone' }, { view: view([testa]), error: 'gone' }, { view: view([]), error: '' },
      { view: view([testa], { error: 'This file needs a newer Kitguide version.' }), error: '' }, { view: view([], { found: false }), error: '' }]) expect(sinceSection(state)).toBeUndefined();
  });
  it('adds no load, timer, action, colour literal or component library, and the page still reads the skills view once per load', () => {
    for (const source of [logicSource, sectionSource]) {
      for (const word of ['loadSkills', 'request(', 'fetch(', 'XMLHttpRequest', 'WebSocket', 'setInterval', 'setTimeout', 'useEffect', 'useState', 'onClick', '.skill_first', 'new Date', 'Date.']) expect(source).not.toContain(word);
      expect(source).not.toMatch(/#[0-9a-f]{3,8}\b|\b(rgba?|hsla?)\(|<progress|<meter|progressbar|className="(?!panel")/i);
    }
    expect(pageSource.match(/loadSkills\(\)/g)).toHaveLength(1);
    expect(pageSource).not.toMatch(/#[0-9a-f]{3,8}\b|\b(rgba?|hsla?)\(/i);
  });
});
