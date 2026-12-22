import { beforeEach, describe, expect, it, vi } from 'vitest';
import { isValidElement } from 'react';
import type { ReactElement, ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
// @ts-expect-error -- Vitest runs on Node; the desktop tsconfig carries no Node types (as in libraryView.test.ts).
import { readFileSync } from 'node:fs';

const request = vi.hoisted(() => vi.fn());
vi.mock('./api', () => ({ request }));

import { NOTE, RosterList, loadRoster } from './RosterPage';
import { formatGold, formatGoldShort, latestGold, professionText } from './roster';
import { PROFESSION_SECTIONS } from './ProfessionsPanel';
import type { SkillsCharacter, SkillsView } from './skills';
import pageSource from './RosterPage.tsx?raw';
import logicSource from './roster.ts?raw';
import appSource from './App.tsx?raw';

// The vendored kitguide-data skills/v1 example as skills_view returns it (gold_copper kept). Synthetic names only.
const weave: SkillsCharacter = { display_name: 'Skilla Weave', updated: 1796500000, professions: [{ name: 'Tailoring', skill: 150, max: null }], history: null };
const hide: SkillsCharacter = { display_name: 'Skilla Hide', updated: 1796600000,
  professions: [{ name: 'Leatherworking', skill: 300, max: 300 }, { name: 'Skinning', skill: 280, max: 300 }],
  history: [{ date: '2026-12-03', gold_copper: 1500000, skills: null },
    { date: '2026-12-04', gold_copper: 1650000, skills: [{ name: 'Leatherworking', skill_first: 240, skill_last: 255 }, { name: 'Skinning', skill_first: 280, skill_last: 280 }] },
    { date: '2026-12-05', gold_copper: null, skills: [{ name: 'Leatherworking', skill_first: 255, skill_last: 300 }] }] };
const ghost: SkillsCharacter = { display_name: 'Skilla Ghost', updated: null, professions: null, history: null };
const view = (characters: SkillsCharacter[], extra: Partial<SkillsView> = {}): SkillsView =>
  ({ found: true, name: 'profession-skills.json', generated_at: '2026-12-07T15:00:00Z', characters, error: '', ...extra });
const retry = vi.fn();
const list = (v: SkillsView | null, error = '') => <RosterList view={v} error={error} onRetry={retry} />;
const markup = (v: SkillsView | null, error = '') => renderToStaticMarkup(list(v, error));
const rows = (html: string) => html.split('<tr>').slice(1).map(row => [...row.matchAll(/<t[dh][^>]*>([^<]*)<\/t[dh]>/g)].map(m => m[1]));
const decode = (html: string) => html.replace(/&#x27;/g, "'");
function buttons(node: ReactNode): ReactElement<{ onClick: () => void; children: ReactNode }>[] { // like InboxBanner.test
  if (Array.isArray(node)) return node.flatMap(buttons);
  if (!isValidElement<{ children?: ReactNode }>(node)) return [];
  if (node.type === 'button') return [node as ReactElement<{ onClick: () => void; children: ReactNode }>];
  if (typeof node.type === 'function') return buttons((node.type as (props: object) => ReactNode)(node.props));
  return buttons(node.props.children);
}
const STATES: [string, SkillsView | null, string][] = [['loading', null, ''], ['data', view([weave, hide, ghost]), ''],
  ['not found', view([], { found: false, name: '', generated_at: '' }), ''], ['no characters', view([]), ''],
  ['bridge error', null, 'engine stopped: C:\\x'], ['refused file', view([], { found: false, error: 'This file needs a newer Kitguide version.' }), '']];

describe('roster helpers', () => {
  it('formats gold in all three parts with integer arithmetic, up to 2**53-1', () => {
    const cases: [number, string][] = [[0, '0g 0s 0c'], [1, '0g 0s 1c'], [99, '0g 0s 99c'], [100, '0g 1s 0c'], [9999, '0g 99s 99c'],
      [10000, '1g 0s 0c'], [15000, '1g 50s 0c'], [1650000, '165g 0s 0c'], [9007199254740991, '900719925474g 9s 91c']];
    for (const [copper, text] of cases) expect(formatGold(copper)).toBe(text);
  });
  it('formats short gold with only the non-zero parts, 0 as 0g, with the same integer arithmetic', () => {
    const cases: [number, string][] = [[0, '0g'], [1, '1c'], [99, '99c'], [100, '1s'], [150, '1s 50c'], [9999, '99s 99c'], [10000, '1g'],
      [15000, '1g 50s'], [15050, '1g 50s 50c'], [1650000, '165g'], [9007199254740991, '900719925474g 9s 91c']];
    for (const [copper, text] of cases) expect(formatGoldShort(copper)).toBe(text);
  });
  it('takes the newest day that has gold, keeps 0 as a value and gives null when no day has gold', () => {
    expect(latestGold(hide.history)).toEqual({ copper: 1650000, date: '2026-12-04' }); // not the null 2026-12-05 day
    expect(latestGold([...hide.history!].reverse())).toEqual({ copper: 1650000, date: '2026-12-04' });
    expect(latestGold([{ date: '2026-12-06', gold_copper: 0, skills: null }])).toEqual({ copper: 0, date: '2026-12-06' });
    for (const history of [null, [], [hide.history![2]]]) expect(latestGold(history)).toBeNull();
  });
  it('shows a profession as name skill/max, and name skill when max is not saved', () => {
    expect(hide.professions!.map(professionText)).toEqual(['Leatherworking 300/300', 'Skinning 280/300']);
    expect(professionText(weave.professions![0])).toBe('Tailoring 150');
  });
});

describe('RosterList', () => {
  beforeEach(() => { retry.mockReset(); request.mockReset(); });
  it('shows one row per character in file order with gold, last saved in CT and professions, and Unknown for the rest', () => {
    expect(rows(markup(view([weave, hide, ghost])).replace(/<\/?small>/g, ''))).toEqual([['Character', 'Gold', 'Last saved', 'Professions'],
      ['Skilla Weave', 'Unknown', 'Sat, Dec 5, 1:46 PM CT', 'Tailoring 150'],
      ['Skilla Hide', '165g 2026-12-04', 'Sun, Dec 6, 5:33 PM CT', 'Leatherworking 300/300, Skinning 280/300'],
      ['Skilla Ghost', 'Unknown', 'Unknown', 'Unknown']]);
    const html = markup(view([ghost, { ...weave, professions: [{ name: 'Mining', skill: 0, max: 300 }] }]));
    expect(html.match(/<td class="unknown">Unknown<\/td>/g)).toHaveLength(4); // muted through a class, never 0 or blank
    expect(html).not.toMatch(/<td[^>]*><\/td>|>0<|N\/A/);
    expect(html).toContain('<td>Mining 0/300</td>'); // a saved 0 is a value
    expect(markup(view([hide]))).toContain('<td>165g <small>2026-12-04</small></td>'); // the muted date after the amount
    expect(markup(view([{ ...ghost, history: [{ date: '2026-12-06', gold_copper: 0, skills: null }] }]))).toContain('<td>0g <small>2026-12-06</small></td>');
    expect(html).not.toContain('<small>'); // Unknown carries no date
  });
  it('shows last saved through formatCt on both sides of a clock change, whatever the machine zone', () => {
    for (const zone of ['UTC', 'Pacific/Kiritimati', 'America/Los_Angeles']) {
      vi.stubEnv('TZ', zone);
      const at = (updated: number) => rows(markup(view([{ ...ghost, updated }])))[1][2];
      expect([at(1772956740), at(1772956800), at(1793514600), at(1793518200)]).toEqual(['Sun, Mar 8, 1:59 AM CT', 'Sun, Mar 8, 3:00 AM CT',
        'Sun, Nov 1, 1:30 AM CT', 'Sun, Nov 1, 1:30 AM CT']);
    }
    vi.unstubAllEnvs();
  });
  it('says plainly, once in every state but an empty roster, that level and last seen are not shown, and nowhere else names them', () => {
    expect(NOTE).toBe("Level and last seen aren't in your Waypoint files yet. Last saved is when Mastercraft last saved the character, not when you last played it.");
    for (const [label, v, error] of STATES) {
      const html = decode(markup(v, error)), empty = label === 'not found' || label === 'no characters';
      expect(html.split(`<p>${NOTE}</p>`), label).toHaveLength(empty ? 1 : 2); // a plain paragraph, exactly once; none on an empty roster
      expect(html.match(/level|last seen/gi), label).toEqual(empty ? null : ['Level', 'last seen']); // only inside the note
      if (empty) expect(html, label).not.toMatch(/waypoint/i); // the empty roster screen names no Waypoint file
      expect(html.indexOf(NOTE), label).toBeLessThan(html.indexOf('<details') >>> 0);
      expect(html, label).not.toMatch(/!|N\/A|Addonwell/);
      const labels = [...html.matchAll(/<(?:div class="eyebrow"|h1|h2|button|th scope="col")>([^<]*)</g)].map(m => m[1]);
      for (const text of labels) expect(text, label).toBe(text[0] + text.slice(1).toLowerCase()); // sentence case, never all caps
    }
    expect(markup(null)).toContain('<div class="eyebrow">Your alts</div><h1>Alt roster</h1><p class="subtitle">Read from your profession skills file. '
      + 'Kitguide only reads your saved character data and never acts in the game.</p>');
  });
  it('has a header of exactly Character, Gold, Last saved and Professions, and no Level column', () => {
    const html = markup(view([hide]));
    expect([...html.matchAll(/<th scope="col">([^<]*)<\/th>/g)].map(m => m[1])).toEqual(['Character', 'Gold', 'Last saved', 'Professions']);
    expect(html.match(/<th[ >]/g)).toHaveLength(4);
  });
  it('offers one Check again action when the file is missing or lists no characters', () => {
    const missing = markup(view([], { found: false, name: '', generated_at: '' }));
    const k = missing.slice(missing.indexOf('<div class="empty compact"'));
    expect(k).toBe('<div class="empty compact" role="status"><div class="empty-symbol" aria-hidden="true">K</div><h2>No characters yet</h2>'
      + '<p>Kitguide has no saved data for your characters on this PC yet, so the roster is empty.</p><button>Check again</button></div></section>');
    expect(k).not.toMatch(/waypoint|\bbox\b|inbox|kitguide data|owner/i);
    expect(markup(view([]))).toContain('<h2>No characters yet</h2><p>Your profession skills file lists no characters.</p>');
    for (const v of [view([], { found: false }), view([])]) {
      const found = buttons(list(v));
      expect(found.map(button => button.props.children)).toEqual(['Check again']);
      found[0].props.onClick();
    }
    expect(retry).toHaveBeenCalledTimes(2);
    for (const v of [view([], { found: false }), view([])]) { // PATTERNS empty state: a serif K glyph above the heading
      expect(markup(v)).toContain('<div class="empty compact" role="status"><div class="empty-symbol" aria-hidden="true">K</div><h2>');
    }
    expect(markup(null)).toContain('<p role="status">Reading your profession skills file.</p>');
    expect(buttons(list(null))).toEqual([]);
  });
  it('shows a failure as a three-part banner with the raw reason only behind Details', () => {
    for (const [, v, error] of STATES.slice(4)) {
      const html = decode(markup(v, error)), reason = error || v!.error;
      expect(html).toContain(`<div class="notice error" role="alert"><p>Couldn't read your profession skills file. The roster isn't shown. Try again.</p><details><summary>Details</summary>${reason}</details>`);
      expect(html.split('<details>')[0]).not.toContain(reason);
      expect(html).not.toContain('<table');
      const found = buttons(list(v, error));
      expect(found.map(button => button.props.children)).toEqual(['Try again']);
      found[0].props.onClick();
    }
    expect(retry).toHaveBeenCalledTimes(2);
  });
  it('reads only the skills view, and keeps the reason of a failed read for Details', async () => {
    const patches: object[] = [];
    request.mockResolvedValueOnce(view([hide])).mockRejectedValueOnce(new Error('gone'));
    await loadRoster(patch => patches.push(patch));
    await loadRoster(patch => patches.push(patch));
    expect(request.mock.calls).toEqual([['skills_view'], ['skills_view']]);
    expect(patches).toEqual([{ view: view([hide]), error: '' }, { error: 'gone' }]);
  });
});

describe('page, nav and design rules', () => {
  it('is a top-level page after Raid readiness that opens with no game selected, leaving the existing nav and routes as they were', () => {
    const at = (text: string) => appSource.indexOf(text);
    expect(appSource).toContain("type Page = 'updates' | 'collection' | 'settings' | 'features' | 'professions' | 'raid';");
    expect(appSource).toContain("<button className={page === 'roster' ? 'active' : ''} onClick={() => setPage('roster')}><span>☰</span> Alt roster</button>");
    expect(at('</span> Raid readiness</button>')).toBeLessThan(at('</span> Alt roster</button>'));
    expect(at(": page === 'roster' ? <RosterPage />")).toBeGreaterThan(at(": page === 'raid' ? <RaidReadinessPage />"));
    expect(at(": page === 'roster' ? <RosterPage />")).toBeLessThan(at(': !data?.game ? <section className="welcome">'));
    expect(PROFESSION_SECTIONS.map(section => section.id)).toEqual(['cooldowns', 'skills']);
  });
  it('uses no network, timer, write action, colour literal or component library', () => {
    const css: string = readFileSync(new URL('./style.css', import.meta.url), 'utf8');
    const roster = css.split('\n').filter(line => line.includes('.roster'));
    expect(roster.length).toBeGreaterThan(0);
    expect(css).toContain('.roster .empty-symbol{color:var(--gold-text);font-family:var(--font-serif)}');
    // PATTERNS guild table: rows on --surface, sticky header on --surface-raised, row hover on --surface-raised, 1 px --border lines.
    expect(css).toContain('.roster-table{background:var(--surface);border:1px solid var(--border)}');
    expect(css).toContain('.roster-table thead th{position:sticky;top:0;background:var(--surface-raised);');
    expect(css).toContain('.roster-table tbody tr:hover{background:var(--surface-raised)}');
    for (const source of [pageSource, logicSource, roster.join('\n')]) {
      for (const word of ['fetch(', 'XMLHttpRequest', 'WebSocket', 'localStorage', 'setInterval', 'setTimeout', 'start_job', 'waypoint_inbox_', 'tailwind', 'shadcn', '@base-ui', 'recharts', '@tanstack', 'sonner', 'number-flow']) expect(source).not.toContain(word);
      expect(source).not.toMatch(/#[0-9a-f]{3,8}\b|\b(rgba?|hsla?)\(/i);
    }
    expect(pageSource).not.toMatch(/<progress|<meter|progressbar/);
  });
});
