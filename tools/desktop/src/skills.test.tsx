import { beforeEach, describe, expect, it, vi } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';

const request = vi.hoisted(() => vi.fn());
vi.mock('./api', () => ({ request }));

import { SkillList } from './SkillsSection';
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

describe('current skill', () => {
  it('shows each character with its professions, the max when saved and the update time in CT', () => {
    const markup = render([weave, hide, ghost]);
    expect(markup.indexOf('Skilla Weave')).toBeLessThan(markup.indexOf('Skilla Hide')); // file order kept
    expect(markup).toContain('Updated Sat, Dec 5, 1:46 PM CT');
    expect(cells(between(markup, 'Skilla Weave', 'Skilla Hide'))).toEqual(['Tailoring', '150', '']); // a null max is blank
    expect(cells(between(markup, 'Skilla Hide', 'Date</th>'))).toEqual(['Leatherworking', '300', '300', 'Skinning', '280', '300']);
  });
  it('shows unknown as not saved, never as 0 or an empty list', () => {
    const markup = render([ghost]);
    for (const text of ['Update time not saved.', 'No professions saved.', 'No skill history saved.']) expect(markup).toContain(text);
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
  it('shows an empty state, not a crash, when nothing was read or the file lists nothing', () => {
    expect(renderToStaticMarkup(<SkillList view={null} />)).toContain('No profession skills yet. Put the profession-skills file');
    expect(renderToStaticMarkup(<SkillList view={view([], { found: false, name: '' })} />)).toContain('No profession skills yet');
    expect(render([])).toContain('No profession skills are listed in this file.');
  });
  it('shows the reason a file was refused, and a read failure from the bridge', () => {
    const refused = renderToStaticMarkup(<SkillList view={view([], { found: false, error: 'This file needs a newer Kitguide version.' })} />);
    expect(refused).toContain('role="alert"');
    expect(refused).toContain('No profession skills are listed');
    expect(renderToStaticMarkup(<SkillList view={null} error="Profession skills could not be read: x" />)).toContain('could not be read: x');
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
