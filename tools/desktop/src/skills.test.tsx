import { beforeEach, describe, expect, it, vi } from 'vitest';
import { isValidElement, type ReactElement, type ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

const request = vi.hoisted(() => vi.fn());
vi.mock('./api', () => ({ request }));
// No DOM here: SkillsSection runs on hook stand-ins (as in todayPage.test), its effects run by hand. SkillList has no hooks.
const effects = vi.hoisted(() => [] as (() => unknown)[]);
vi.mock('react', async real => ({ ...(await real<object>()), useCallback: (fn: unknown) => fn, useRef: (current: unknown) => ({ current }),
  useEffect: (fn: () => unknown) => { effects.push(fn); }, useState: (init: unknown) => [init, () => {}] }));

import SkillsSection, { SkillList } from './SkillsSection';
import sectionSource from './SkillsSection.tsx?raw';
import logicSource from './skills.ts?raw';
import { historyRows, loadSkills } from './skills';
import type { SkillDay, SkillsCharacter, SkillsView } from './skills';

// Shaped like the vendored kitguide-data skills/v1 example, as the engine returns it. Synthetic names only.
const hide: SkillsCharacter = { display_name: 'Skilla Hide', updated: 1796600000,
  professions: [{ name: 'Leatherworking', skill: 300, max: 300 }, { name: 'Skinning', skill: 280, max: 300 }],
  history: [{ date: '2026-12-03', gold_copper: 1500000, skills: null },
    { date: '2026-12-04', gold_copper: 1650000, skills: [{ name: 'Leatherworking', skill_first: 240, skill_last: 255 }, { name: 'Skinning', skill_first: 280, skill_last: 280 }] },
    { date: '2026-12-05', gold_copper: null, skills: [{ name: 'Leatherworking', skill_first: 255, skill_last: 250 }] }] };
const weave: SkillsCharacter = { display_name: 'Skilla Weave', updated: 1796500000, professions: [{ name: 'Tailoring', skill: 150, max: null }], history: null };
const ghost: SkillsCharacter = { display_name: 'Skilla Ghost', updated: null, professions: null, history: null };
const view = (characters: SkillsCharacter[], extra: Partial<SkillsView> = {}): SkillsView =>
  ({ found: true, name: 'profession-skills.json', generated_at: '2026-12-07T15:00:00Z', characters, error: '', ...extra });
const render = (characters: SkillsCharacter[]) => renderToStaticMarkup(<SkillList view={view(characters)} />);
const between = (markup: string, from: string, to: string) => markup.slice(markup.indexOf(from), to ? markup.indexOf(to) : undefined);
const cells = (markup: string) => [...markup.matchAll(/<td>([^<]*)<\/td>/g)].map(match => match[1]);
type Button = ReactElement<{ onClick: () => void; children: ReactNode }>;
const buttons = (node: ReactNode): Button[] => Array.isArray(node) ? node.flatMap(buttons)
  : isValidElement<{ children?: ReactNode }>(node) ? (node.type === 'button' ? [node as Button] : buttons(node.props.children)) : [];
const SECTION = '<section class="skills" aria-label="Profession skills">';
const MISSING = '<div class="empty compact" role="status"><div class="empty-symbol" aria-hidden="true">K</div><h2>No profession skills yet</h2>'
  + '<p>Kitguide has no saved profession skills for your characters on this PC yet.</p><button>Check again</button></div>';

describe('current skill', () => {
  it('shows each character with its professions, the max when saved and the update time in CT', () => {
    const markup = render([weave, hide, ghost]);
    expect(markup.indexOf('Skilla Weave')).toBeLessThan(markup.indexOf('Skilla Hide')); // file order kept
    expect(markup).toContain('Updated Sat, Dec 5, 1:46 PM CT');
    expect(cells(between(markup, 'Skilla Weave', 'Skilla Hide'))).toEqual(['Tailoring', '150', '']); // a null max is blank
    expect(cells(between(markup, 'Skilla Hide', 'Date</th>'))).toEqual(['Leatherworking', '300', '300', 'Skinning', '280', '300']);
  });
  it('shows unknown as Unknown, never as 0 or an empty list', () => {
    const markup = render([ghost]);
    for (const text of ['Updated: Unknown.', 'No professions saved.', 'No skill history saved.']) expect(markup).toContain(text);
    expect(markup).not.toContain('<table');
    expect(markup).not.toMatch(/>0</);
    expect(render([{ ...ghost, history: [{ date: '2026-12-03', gold_copper: 1, skills: null }] }])).toContain('No skill history saved.'); // no day with skills
    expect(render([{ ...ghost, history: Array.from({ length: 31 }, (_, i) => ({ date: `2026-03-${String(i + 1).padStart(2, '0')}`, gold_copper: 1, skills: null })) }])).toMatch(/No skill history saved\.<\/p><\/section>/);
  });
  it('shows the update time in CT on both sides of a clock change and the date as saved, whatever the machine zone', () => {
    for (const zone of ['UTC', 'Pacific/Kiritimati', 'America/Los_Angeles']) {
      vi.stubEnv('TZ', zone);
      const at = (updated: number) => render([{ ...ghost, updated }]);
      expect(at(1772956740)).toContain('Updated Sun, Mar 8, 1:59 AM CT');
      expect(at(1772956800)).toContain('Updated Sun, Mar 8, 3:00 AM CT');
      expect(at(1793514600)).toContain('Updated Sun, Nov 1, 1:30 AM CT');
      expect(at(1793518200)).toContain('Updated Sun, Nov 1, 1:30 AM CT');
      expect(cells(render([{ ...ghost, history: [{ date: '2026-03-08', gold_copper: null, skills: [{ name: 'Mining', skill_first: 1, skill_last: 2 }] }] }]))[0]).toBe('2026-03-08');
    }
    vi.unstubAllEnvs();
  });
});

describe('skill history', () => {
  it('shows first then last as saved, newest day first, with no max and no gain or delta', () => {
    const markup = render([hide]);
    expect(cells(between(markup, 'Date</th>', ''))).toEqual(['2026-12-05', 'Leatherworking', '255', '250', '2026-12-04', 'Leatherworking', '240', '255',
      '2026-12-04', 'Skinning', '280', '280']); // last below first and last equal to first stay as saved; max 300 never appears
    expect(markup).not.toContain('2026-12-03'); // a day whose skills are null is left out
    expect(markup).not.toMatch(/gain|loss|delta|[+−]|>-/i);
    expect(historyRows(hide.history).rows.every(row => !('max' in row))).toBe(true);
  });
  it('shows only the newest 30 days with a plain note when more exist', () => {
    const day = (n: number): SkillDay => ({ date: `2026-01-${String(n).padStart(2, '0')}`, gold_copper: null, skills: [{ name: 'Mining', skill_first: n, skill_last: n }] });
    const month = Array.from({ length: 31 }, (_, i) => day(i + 1));
    const { rows, hidden } = historyRows([{ date: '2025-12-31', gold_copper: 1, skills: null }, ...month]); // an older null day counts as not shown
    expect([rows.length, rows[0].date, rows[29].date, hidden]).toEqual([30, '2026-01-31', '2026-01-02', 2]);
    expect(render([{ ...ghost, history: [{ date: '2025-12-31', gold_copper: 1, skills: null }, ...month.slice(1)] }])).toContain('</table><p class="subtitle">1 older day is not shown.');
    expect(render([{ ...ghost, history: month.slice(1) }])).not.toContain('not shown');
    const nullNewest = historyRows([...month.slice(1), { date: '2026-02-01', gold_copper: 1, skills: null }]); // 31 days, the newest with null skills
    expect([nullNewest.rows.length, nullNewest.rows.at(-1)?.date, nullNewest.hidden]).toEqual([29, '2026-01-03', 1]); // 01-02 is outside the window
    const quiet = [day(1), ...Array.from({ length: 30 }, (_, i) => ({ date: `2026-02-${String(i + 1).padStart(2, '0')}`, gold_copper: 1, skills: null }))];
    expect(render([{ ...ghost, history: quiet }])).toMatch(/No skills saved in the newest 30 days\.<\/p><p class="subtitle">1 older day is not shown\./);
  });
});

describe('SkillList', () => {
  beforeEach(() => request.mockReset());
  it('shows the loading line, the K missing state or the listed sentence, not a crash, when nothing was read or the file lists nothing', () => {
    expect(renderToStaticMarkup(<SkillList view={null} />)).toBe(`${SECTION}<p role="status">Reading your profession skills file.</p></section>`);
    const missing = renderToStaticMarkup(<SkillList view={view([], { found: false, name: '' })} />);
    expect(missing).toBe(`${SECTION}${MISSING}</section>`);
    expect(missing).not.toMatch(/waypoint|\bbox\b|inbox|kitguide data|owner/i);
    expect(buttons(SkillList({ view: view([], { found: false }) })).map(button => button.props.children)).toEqual(['Check again']);
    expect(render([])).toBe(`${SECTION}<p role="status">No profession skills are listed in this file.</p></section>`); // found, empty: no button
  });
  it('shows the reason a file was refused, and a read failure from the bridge, with only the banner', () => {
    const refused = renderToStaticMarkup(<SkillList view={view([], { found: false, error: 'This file needs a newer Kitguide version.' })} />);
    expect(refused).toBe(`${SECTION}<div class="notice error" role="alert">This file needs a newer Kitguide version.</div></section>`);
    const failed = renderToStaticMarkup(<SkillList view={null} error="Profession skills could not be read: x" />);
    expect(failed).toContain('could not be read: x');
    for (const html of [refused, failed]) expect(html).not.toMatch(/empty compact|listed in this file|Check again|Reading your/);
  });
  it('a reread that fails or is refused after a good read shows only the banner, never the earlier characters', () => {
    for (const [v, error, reason] of [[view([hide, weave]), 'Profession skills could not be read: x', 'could not be read: x'],
      [view([hide, weave], { error: 'This file needs a newer Kitguide version.' }), '', 'needs a newer Kitguide version']] as const) {
      const html = renderToStaticMarkup(<SkillList view={v} error={error} />);
      expect(html).toContain(reason);
      expect(html).not.toMatch(/Skilla|<table|skills-character|empty compact|listed in this file|Check again|Reading your/);
    }
  });
  it('Check again is a native button that re-reads the skills view through the section\'s own load', async () => {
    const listeners: Record<string, () => void> = {};
    vi.stubGlobal('window', { addEventListener: (name: string, fn: () => void) => { listeners[name] = fn; }, removeEventListener: () => {} });
    request.mockResolvedValue(view([], { found: false }));
    effects.length = 0;
    const page = SkillsSection() as ReactElement<Parameters<typeof SkillList>[0]>;
    effects.forEach(run => run());
    expect([page.type, request.mock.calls]).toEqual([SkillList, [['skills_view']]]);
    const [again] = buttons(SkillList({ ...page.props, view: view([], { found: false }) }));
    again.props.onClick();
    expect(request.mock.calls).toEqual([['skills_view'], ['skills_view']]);
    listeners.focus();
    expect(request.mock.calls).toHaveLength(3);
    await Promise.resolve(); vi.unstubAllGlobals();
  });
  it('only ever asks the bridge for the read-only view', async () => {
    request.mockResolvedValue(view([]));
    await loadSkills();
    expect(request.mock.calls).toEqual([['skills_view']]);
  });
  it('never uses fetch, XMLHttpRequest, WebSocket, a timer, gold or a write action', () => {
    for (const source of [sectionSource, logicSource]) {
      for (const word of ['fetch(', 'XMLHttpRequest', 'WebSocket', 'localStorage', 'setInterval', 'setTimeout', 'Math.', 'tailwind', 'shadcn', 'start_job', 'waypoint_inbox_']) expect(source).not.toContain(word);
    }
    expect(sectionSource).not.toMatch(/gold/i); // only the type in skills.ts names gold_copper; the section never shows it
  });
});
