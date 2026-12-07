import { beforeEach, describe, expect, it, vi } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';

const request = vi.hoisted(() => vi.fn());
vi.mock('./api', () => ({ request }));

import { CooldownList } from './CooldownList';
import { PROFESSION_SECTIONS, ProfessionsView } from './ProfessionsPanel';
import panelSource from './ProfessionsPanel.tsx?raw';
import listSource from './CooldownList.tsx?raw';
import logicSource from './cooldowns.ts?raw';
import appSource from './App.tsx?raw';
import { cooldownLines, formatCt, loadCooldowns } from './cooldowns';
import type { CooldownRow, CooldownsView } from './cooldowns';

const row = (character: string, name: string, ready_at: number, extra: Partial<CooldownRow> = {}): CooldownRow =>
  ({ character, name, spell_id: 100, item_id: null, shared_group: null, ready_at, dur: 3600, ...extra });
const view = (rows: CooldownRow[], extra: Partial<CooldownsView> = {}): CooldownsView =>
  ({ found: true, name: 'profession-cooldowns.json', generated_at: '2026-12-07T15:00:00Z', rows, error: '', ...extra });

const NOW = 1796730000; // Mon 2026-12-07 14:00 CT... any fixed instant works; rows are placed around it.

describe('formatCt', () => {
  it('shows Central time with a CT label in winter and summer', () => {
    expect(formatCt(1768500000)).toBe('Thu, Jan 15, 12:00 PM CT'); // CST
    expect(formatCt(1784134800)).toBe('Wed, Jul 15, 12:00 PM CT'); // CDT
  });
  it('is right on both sides of the spring-forward and fall-back changes', () => {
    expect(formatCt(1772956740)).toBe('Sun, Mar 8, 1:59 AM CT');
    expect(formatCt(1772956800)).toBe('Sun, Mar 8, 3:00 AM CT');
    expect(formatCt(1793514600)).toBe('Sun, Nov 1, 1:30 AM CT'); // CDT, first 1:30
    expect(formatCt(1793518200)).toBe('Sun, Nov 1, 1:30 AM CT'); // CST, second 1:30, one hour later
  });
  it('does not depend on the zone of the machine', () => {
    for (const zone of ['Asia/Tokyo', 'UTC', 'America/Los_Angeles']) {
      vi.stubEnv('TZ', zone);
      expect(formatCt(1784134800)).toBe('Wed, Jul 15, 12:00 PM CT');
    }
    vi.unstubAllEnvs();
  });
});

describe('cooldownLines', () => {
  it('sorts soonest first, ties by name then character, whatever the input order or ids', () => {
    const lines = cooldownLines([row('Zed', 'B', NOW + 50, { spell_id: 3 }), row('Amy', 'B', NOW + 50, { spell_id: 107 }),
      row('Amy', 'B', NOW + 50, { spell_id: 100 }), row('Amy', 'A', NOW + 50), row('Amy', 'Late', NOW + 900), row('Amy', 'Soon', NOW + 10)], NOW);
    expect(lines.map(line => `${line.character}:${line.name}`)).toEqual(['Amy:Soon', 'Amy:A', 'Amy:B', 'Amy:B', 'Zed:B', 'Amy:Late']);
    expect(lines.slice(2, 4).map(line => line.key)).toEqual(['Amy|107', 'Amy|100']); // equal on all three keys: engine order kept
    const odd = cooldownLines([row('Amy', '\u{1F600}', NOW), row('Amy', '\uE000', NOW), row('\u{1F600}', 'A', NOW), row('\uE000', 'A', NOW)], NOW);
    expect(odd.map(line => `${line.character}:${line.name}`)).toEqual(['\uE000:A', '\u{1F600}:A', 'Amy:\uE000', 'Amy:\u{1F600}']); // code points, as Python sorts
  });
  it('shows Ready for zero, for a past time and for exactly now, and a time for the future', () => {
    const lines = cooldownLines([row('Amy', 'Zero', 0), row('Amy', 'Past', NOW - 1), row('Amy', 'Now', NOW), row('Amy', 'Later', NOW + 1)], NOW);
    expect(lines.map(line => line.ready)).toEqual([true, true, true, false]);
    expect(lines.map(line => line.readyAt).slice(0, 3)).toEqual(['Ready', 'Ready', 'Ready']);
    expect(lines[3].readyAt).toMatch(/ CT$/);
  });
  it('keeps a spell and an item with the same id apart', () => {
    expect(new Set(cooldownLines([row('Amy', 'S', NOW + 1, { spell_id: 5 }), row('Amy', 'I', NOW + 2, { spell_id: null, item_id: 5 })], NOW).map(l => l.key)).size).toBe(2);
  });
});

describe('CooldownList', () => {
  beforeEach(() => request.mockReset());
  it('renders character, cooldown and ready-at from a cooldowns/v1 file', () => {
    const markup = renderToStaticMarkup(<CooldownList nowSeconds={NOW} view={view([
      row('Saltwright', 'Salt Shaker', 1796700000 + 100000, { spell_id: null, item_id: 15846 }),
      row('Alchemia', 'Transmute: Iron to Gold', 0), row('Alchemia', 'Transmute: Arcanite', 1796760000 + 100000)])} />);
    for (const text of ['Alchemia', 'Saltwright', 'Salt Shaker', 'Transmute: Arcanite', 'Ready', ' CT<']) expect(markup).toContain(text);
    expect(markup.indexOf('Iron to Gold')).toBeLessThan(markup.indexOf('Salt Shaker'));
    expect(markup.indexOf('Salt Shaker')).toBeLessThan(markup.indexOf('Arcanite'));
    expect(markup).toContain('scope="col"');
  });
  it('shows an empty state, not a crash, when nothing was read or the file lists nothing', () => {
    expect(renderToStaticMarkup(<CooldownList nowSeconds={NOW} view={null} />)).toContain('No profession cooldowns yet');
    expect(renderToStaticMarkup(<CooldownList nowSeconds={NOW} view={view([], { found: false, name: '', generated_at: '' })} />)).toContain('No profession cooldowns yet');
    const empty = renderToStaticMarkup(<CooldownList nowSeconds={NOW} view={view([])} />);
    expect(empty).toContain('No profession cooldowns are listed');
    expect(empty).not.toContain('<table');
  });
  it('shows the reason a file was refused, and keeps the empty state', () => {
    const markup = renderToStaticMarkup(<CooldownList nowSeconds={NOW} view={view([], { found: false, error: 'This file needs a newer Kitguide version.' })} />);
    expect(markup).toContain('role="alert"');
    expect(markup).toContain('needs a newer Kitguide version');
    expect(markup).toContain('No profession cooldowns are listed');
  });
  it('shows a read failure from the bridge', () => {
    expect(renderToStaticMarkup(<CooldownList nowSeconds={NOW} view={null} error="Profession cooldowns could not be read: x" />)).toContain('could not be read: x');
  });
  it('only ever asks the bridge for the read-only view', async () => {
    request.mockResolvedValue(view([]));
    await loadCooldowns();
    expect(request.mock.calls).toEqual([['cooldowns_view']]);
  });
});

describe('Professions panel', () => {
  it('renders Cooldowns then Skills, each under its own heading with its own empty state', () => {
    expect(PROFESSION_SECTIONS.map(section => [section.id, section.title])).toEqual([['cooldowns', 'Cooldowns'], ['skills', 'Skills']]);
    const markup = renderToStaticMarkup(<ProfessionsView sections={PROFESSION_SECTIONS} nowSeconds={NOW} />);
    expect(markup).toContain('<h1>Professions</h1>');
    expect(markup.match(/<h2/g)).toHaveLength(2);
    const order = ['>Cooldowns</h2>', 'aria-label="Profession cooldowns"', 'No profession cooldowns yet', '>Skills</h2>',
      'aria-label="Profession skills"', 'No profession skills yet'].map(text => markup.indexOf(text));
    expect(order.every((index, i) => index > -1 && (i === 0 || index > order[i - 1]))).toBe(true);
  });
  it('shows each registered section under its own heading, in registry order', () => {
    const Other = ({ nowSeconds }: { nowSeconds: number }) => <p>other {nowSeconds}</p>;
    const markup = renderToStaticMarkup(<ProfessionsView nowSeconds={NOW} sections={[...PROFESSION_SECTIONS, { id: 'other', title: 'Other', Component: Other }]} />);
    expect(markup.match(/<h2/g)).toHaveLength(3);
    expect(markup.indexOf('>Skills</h2>')).toBeLessThan(markup.indexOf('>Other</h2>'));
    expect(markup).toContain(`other ${NOW}`);
  });
  it('opens the Professions page without a game installation: it is chosen before the welcome screen', () => {
    const at = (text: string) => appSource.indexOf(text);
    expect([at('Opening the saved collection'), at(": page === 'professions' ? <ProfessionsPanel />")].every(index => index > -1
      && index < at(': !data?.game ? <section className="welcome">'))).toBe(true);
  });
});

describe('read-only boundary', () => {
  it('never uses fetch, XMLHttpRequest, WebSocket or a write action, and adds no theme or framework', () => {
    for (const source of [logicSource, listSource, panelSource]) {
      for (const word of ['fetch(', 'XMLHttpRequest', 'WebSocket', 'localStorage', 'tailwind', 'shadcn', 'start_job', 'waypoint_inbox_']) expect(source).not.toContain(word);
    }
  });
});
