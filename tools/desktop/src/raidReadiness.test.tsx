import { beforeEach, describe, expect, it, vi } from 'vitest';
import { isValidElement, type ReactElement, type ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

const request = vi.hoisted(() => vi.fn());
vi.mock('./api', () => ({ request }));
// No DOM here: RaidReadinessPage runs on hook stand-ins (as in todayPage.test), its effects run by hand. The lists have no hooks.
const effects = vi.hoisted(() => [] as (() => unknown)[]);
vi.mock('react', async real => ({ ...(await real<object>()), useCallback: (fn: unknown) => fn, useRef: (current: unknown) => ({ current }),
  useEffect: (fn: () => unknown) => { effects.push(fn); }, useState: (init: unknown) => [init, () => {}] }));

import RaidReadinessPage, { RaidReadinessList, loadPage } from './RaidReadinessPage';
import type { PageState } from './RaidReadinessPage';
import pageSource from './RaidReadinessPage.tsx?raw';
import logicSource from './raidReadiness.ts?raw';
import sectionSource from './SkillsSection.tsx?raw';
import { SkillList } from './SkillsSection';
import appSource from './App.tsx?raw';
import exampleText from '../../../contract/waypoint-v1/examples/raid-readiness.json?raw';
import { PROFESSION_SECTIONS } from './ProfessionsPanel';
import { durabilityPercent } from './raidReadiness';
import type { RaidCharacter, RaidReadinessView } from './raidReadiness';
import type { CooldownRow, CooldownsView } from './cooldowns';

// The vendored raid-readiness/v1 example (synthetic names) as the engine returns it: source, time_basis, status and
// the CT texts dropped, nothing else changed.
const pick = (block: Record<string, unknown> | null, keys: string[]) => (block === null ? null : Object.fromEntries(keys.map(key => [key, block[key]])));
const [testa, testo]: RaidCharacter[] = JSON.parse(exampleText).characters.map((c: Record<string, any>) => ({
  display_name: c.display_name, durability_min: pick(c.durability_min, ['fraction', 'scanned_at']), bags: pick(c.bags, ['free', 'total', 'scanned_at']),
  attune_guide_steps_raw: pick(c.attune_guide_steps_raw, ['scanned_at', 'entries']),
  instance_runs: c.instance_runs && { scanned_at: c.instance_runs.scanned_at, runs: c.instance_runs.runs.map((r: RaidCharacter) => pick(r as never, ['name', 'entered', 'left', 'level', 'xp'])) } }));
const NOW = 1796730000;
const row = (character: string, name: string, ready_at: number): CooldownRow => ({ character, name, spell_id: ready_at + 1, item_id: null, shared_group: null, ready_at, dur: 3600 });
const cooldowns: CooldownsView = { found: true, name: 'profession-cooldowns.json', generated_at: '2026-12-07T15:00:00Z', error: '',
  rows: [row('Testa Shaman', 'Transmute: Arcanite', NOW + 7200), row('Testa Shaman', 'Mooncloth', 0), row('Other Name', 'Salt Shaker', 0), row('testa shaman', 'Case Copy', 0)] };
const view = (characters: RaidCharacter[], extra: Partial<RaidReadinessView> = {}): RaidReadinessView =>
  ({ found: true, name: 'raid-readiness.json', generated_at: '2026-12-07T15:00:00Z', characters, error: '', ...extra });
const state = (characters: RaidCharacter[], extra: Partial<PageState> = {}): PageState => ({ view: view(characters), cooldowns, error: '', cooldownsError: '', ...extra });
const render = (characters: RaidCharacter[], extra: Partial<PageState> = {}) => renderToStaticMarkup(<RaidReadinessList state={state(characters, extra)} nowSeconds={NOW} />);
const between = (markup: string, from: string, to: string) => markup.slice(markup.indexOf(from), markup.indexOf(to, markup.indexOf(from)));
const todoBlock = (markup: string) => between(markup, '<section class="raid-todo"', '</section>');
const text = (markup: string) => markup.replace(/<[^>]*>/g, ' ');
const cells = (markup: string) => [...markup.matchAll(/<td>([^<]*)<\/td>/g)].map(match => match[1]);
const nulls = (person: RaidCharacter, extra: Partial<RaidCharacter>): RaidCharacter => ({ ...testo, display_name: person.display_name, ...extra });

describe('a character', () => {
  it('shows every field of the vendored example, and each null block of the second character as Unknown', () => {
    const markup = render([testa, testo]);
    for (const text of ['<h2>Testa Shaman</h2>', 'Lowest durability: 83% (lowest equipped slot)', 'Saved 2026-11-23 02:53 CT', 'Bags: 29/68 free',
      'Polestar to-do, unverified', 'blackrock-spire:seal-a', 'Blackrock Depths', 'Saved 2026-11-23 03:09 CT', 'Mooncloth']) expect(markup).toContain(text);
    const second = markup.slice(markup.indexOf('<h2>Testo Druid</h2>'));
    for (const text of ['Durability: Unknown.', 'Bags: Unknown.', '<h3>Polestar to-do, unverified</h3><p>Unknown.</p>', '<h3>Instance runs</h3><p>Unknown.</p>', 'No cooldowns listed.']) expect(second).toContain(text);
    expect(second).not.toMatch(/<table|<li/);
    expect(text(second)).not.toMatch(/\d/); // never 0, 0% or an empty list
  });
  it('shows durability as a whole percent of the saved fraction, and bags as free/total as saved, with no bar or status', () => {
    for (const [fraction, percent] of [[0, 0], [0.004, 0], [0.834, 83], [0.836, 84], [0.5, 50], [1, 100]]) {
      expect(durabilityPercent(fraction)).toBe(percent);
      expect(render([nulls(testa, { durability_min: { fraction, scanned_at: null } })])).toContain(`Lowest durability: ${percent}% (lowest equipped slot)<small class="subtitle"> Saved: Unknown.`);
    }
    expect(render([nulls(testa, { bags: { free: 0, total: 16, scanned_at: null } })])).toContain('<p>Bags: 0/16 free<small');
    expect(render([testa])).not.toMatch(/<progress|<meter|progressbar|class="(?:ok|warn|bad|low|danger)/);
  });
});

describe('Unknown is Unknown', () => {
  it('says Unknown, never not saved, 0 or N/A, for an all-null character and an all-null profession row', () => {
    const ghost: RaidCharacter = { display_name: 'Testi Ghost', durability_min: null, bags: null, attune_guide_steps_raw: null, instance_runs: null };
    const undated = nulls(testa, { durability_min: { fraction: 0.9, scanned_at: null }, bags: { free: 20, total: 68, scanned_at: null },
      attune_guide_steps_raw: { scanned_at: null, entries: [] }, instance_runs: { scanned_at: null, runs: [] } });
    const raid = text(render([ghost, undated]));
    const card = text(render([ghost]).slice(render([ghost]).indexOf('<article')));
    const skills = text(renderToStaticMarkup(<SkillList view={{ found: true, name: 'profession-skills.json', generated_at: '2026-12-07T15:00:00Z', error: '',
      characters: [{ display_name: 'Skilla Ghost', updated: null, professions: null, history: null }] }} />));
    for (const words of [/Durability: Unknown\./, /Bags: Unknown\./, /Polestar to-do, unverified\s+Unknown\./, /Instance runs\s+Unknown\./]) expect(card).toMatch(words);
    const ghostCard = render([ghost]);
    expect(todoBlock(ghostCard)).toBe('<section class="raid-todo" aria-label="Polestar to-do"><h3>Polestar to-do, unverified</h3><p>Unknown.</p>');
    expect(between(ghostCard, '<h3>Instance runs</h3>', '<h3>Cooldowns</h3>')).toBe('<h3>Instance runs</h3><p>Unknown.</p>');
    expect(ghostCard).not.toMatch(/Polestar to-do: Unknown|Instance runs: Unknown/); // the heading is not repeated in the body
    expect(raid.match(/Saved: Unknown\./g)).toHaveLength(4); // each saved time: durability, bags, to-do and runs
    for (const words of ['Updated: Unknown.', 'No professions saved.', 'No skill history saved.']) expect(skills).toContain(words);
    for (const page of [raid, skills]) expect(page).not.toMatch(/not saved|N\/A/i);
    expect(card).not.toMatch(/\d|\b[A-Z]{2,}\b|!/); // never 0, no all caps, no exclamation point
    for (const source of [pageSource, sectionSource]) expect(source).not.toMatch(/not saved|#[0-9a-f]{3,8}\b|\b(?:rgba?|hsla?)\(/i);
  });
});

describe('Polestar to-do', () => {
  const lettersOnly = nulls(testa, { attune_guide_steps_raw: { scanned_at: null, entries: [{ attunement: 'alpha', stops: ['bravo', 'charlie'] }, { attunement: 'delta', stops: [] }] } });
  const emptyOnly = nulls(testa, { attune_guide_steps_raw: { scanned_at: '2026-11-23 03:09 CT', entries: [{ attunement: 'molten-core:core-a', stops: [] }] } });
  it('is labelled exactly and is never shown as progress, for every fixture', () => {
    for (const person of [testa, testo, lettersOnly, emptyOnly]) {
      const block = todoBlock(render([person]));
      expect(block).toContain('<h3>Polestar to-do, unverified</h3>');
      expect(block).not.toMatch(/<progress|<meter|progressbar|checkbox|%|✓|✔|✅|\bdone\b|remaining|complete|step|\bof\b|\d+\s*\/\s*\d+/i);
    }
    expect(text(todoBlock(render([lettersOnly])))).not.toMatch(/\d/); // no count of entries or stops of any kind
  });
  it('shows the saved keys and stops as text in saved order, and a saved empty stops list adds nothing', () => {
    const block = todoBlock(render([testa]));
    const order = ['blackrock-spire:seal-a', 'q4903, i12344, q4903', 'molten-core:core-a', 'onyxias-lair:drakefire-a', 'q6402, q6403, q6501, q6502'].map(text => block.indexOf(text));
    expect(order.every((index, i) => index > -1 && (i === 0 || index > order[i - 1]))).toBe(true);
    expect(block).toContain('<li><code>molten-core:core-a</code> <span></span></li>');
    expect(todoBlock(render([emptyOnly]))).toContain('<ul><li><code>molten-core:core-a</code> <span></span></li></ul><p class="subtitle">Saved 2026-11-23 03:09 CT</p>');
    expect(todoBlock(render([testo]))).toContain('<h3>Polestar to-do, unverified</h3><p>Unknown.</p>');
    expect(pageSource).not.toMatch(/entries\.length|stops\.length|\.reduce\(/);
  });
});

describe('instance runs', () => {
  it('lists runs in saved order with CT times, still in for an open run, and level and xp as saved', () => {
    const markup = render([testa]);
    expect(cells(between(markup, '<h3>Instance runs</h3>', '</table>'))).toEqual(['Blackrock Spire', 'Sun, Nov 22, 5:26 PM CT', 'Sun, Nov 22, 6:56 PM CT', '57', '48210',
      'Blackrock Depths', 'Sun, Nov 22, 11:00 PM CT', 'still in', '58', '0']);
  });
  it('is right on both sides of the clock changes whatever the machine zone, and leaves an unknown level or xp blank', () => {
    const run = (entered: number, left: number | null) => ({ name: 'Zul', entered, left, level: null, xp: null });
    for (const zone of ['UTC', 'Pacific/Kiritimati', 'America/Los_Angeles']) {
      vi.stubEnv('TZ', zone);
      const markup = render([nulls(testa, { instance_runs: { scanned_at: null, runs: [run(1772956740, 1772956800), run(1793514600, 1793518200), run(1793518200, null)] } })]);
      expect(cells(between(markup, '<h3>Instance runs</h3>', '</table>'))).toEqual(['Zul', 'Sun, Mar 8, 1:59 AM CT', 'Sun, Mar 8, 3:00 AM CT', '', '', 'Zul', 'Sun, Nov 1, 1:30 AM CT', 'Sun, Nov 1, 1:30 AM CT', '', '',
        'Zul', 'Sun, Nov 1, 1:30 AM CT', 'still in', '', '']);
    }
    vi.unstubAllEnvs();
  });
});

describe('cooldowns', () => {
  it('joins the existing cooldowns view by display_name, soonest first, Ready or a CT time', () => {
    const markup = render([testa, testo]);
    expect(cells(between(markup, 'Ready at</th>', '</table>'))).toEqual(['Mooncloth', 'Ready', 'Transmute: Arcanite', 'Tue, Dec 8, 7:40 AM CT']);
    expect(markup).not.toMatch(/Salt Shaker|Case Copy/); // another name, or the same name in other case, is not joined
    expect(render([testa], { cooldowns: null })).toContain('<h3>Cooldowns</h3><p>No cooldowns listed.</p>');
  });
});

describe('page', () => {
  beforeEach(() => request.mockReset());
  const page = (value: Partial<PageState>) => renderToStaticMarkup(<RaidReadinessList state={{ view: null, cooldowns: null, error: '', cooldownsError: '', ...value }} nowSeconds={NOW} />);
  const HEAD = '<section><div class="eyebrow">RAID READINESS</div><h1>Raid readiness</h1><p class="subtitle">Read from your saved character data. Kitguide only reads it and never acts in the game.</p>';
  const MISSING = '<div class="empty compact" role="status"><div class="empty-symbol" aria-hidden="true">K</div><h2>No raid readiness yet</h2>'
    + '<p>Kitguide has no saved raid readiness data for your characters on this PC yet.</p><button>Check again</button></div>';
  const missing = view([], { found: false, name: '', generated_at: '' });
  type Button = ReactElement<{ onClick: () => void; children: ReactNode }>;
  const buttons = (node: ReactNode): Button[] => Array.isArray(node) ? node.flatMap(buttons)
    : isValidElement<{ children?: ReactNode }>(node) ? (node.type === 'button' ? [node as Button] : buttons(node.props.children)) : [];
  it('shows the loading line, the K missing state or the listed sentence, not a crash, and each reason a read failed', () => {
    expect(page({})).toBe(`${HEAD}<p role="status">Reading your raid readiness file.</p></section>`);
    expect(page({ view: missing })).toBe(`${HEAD}${MISSING}</section>`);
    expect(page({ view: missing }).slice(HEAD.length)).not.toMatch(/waypoint|\bbox\b|inbox|kitguide data|owner/i);
    expect(buttons(RaidReadinessList({ state: { view: missing, cooldowns: null, error: '', cooldownsError: '' }, nowSeconds: NOW })).map(b => b.props.children)).toEqual(['Check again']);
    expect(page({ view: view([]) })).toBe(`${HEAD}<p role="status">No raid readiness is listed in this file.</p></section>`); // found, empty: no button
    const refused = page({ view: view([], { found: false, error: 'This file needs a newer Kitguide version.' }), cooldownsError: 'Profession cooldowns could not be read: x' });
    expect(refused.match(/role="alert"/g)).toHaveLength(2);
    expect(refused).toBe(`${HEAD}<div class="notice error" role="alert">This file needs a newer Kitguide version.</div><div class="notice error" role="alert">Profession cooldowns could not be read: x</div></section>`);
    const failed = page({ error: 'Raid readiness could not be read: y' });
    expect(failed).toContain('could not be read: y');
    for (const html of [refused, failed]) expect(html).not.toMatch(/empty compact|listed in this file|Check again|Reading your/);
    expect(page({ view: missing, cooldownsError: 'Profession cooldowns could not be read: x' })).toContain(`</div>${MISSING}`); // a cooldowns failure alone keeps it
  });
  it('a reread that fails or is refused after a good read shows only the banner, never the earlier cards, notices or cooldowns', () => {
    for (const extra of [{ error: 'Raid readiness could not be read: y' }, { view: view([testa, testo], { error: 'This file needs a newer Kitguide version.' }) }]) {
      const html = render([testa, testo], extra);
      expect(html.slice(HEAD.length)).toMatch(/^<div class="notice error" role="alert">[^<]+<\/div><\/section>$/);
    }
    const stale = render([testa], { cooldownsError: 'Profession cooldowns could not be read: x' }); // the cards stay; the old cooldown rows do not
    expect(stale).toContain('<div class="notice error" role="alert">Profession cooldowns could not be read: x</div>');
    expect(stale).toContain('<h3>Cooldowns</h3><p>No cooldowns listed.</p>');
    expect(stale).not.toMatch(/Mooncloth|Transmute/);
    expect(render([testa], { cooldowns: { ...cooldowns, error: 'This file needs a newer Kitguide version.' } })).not.toMatch(/Mooncloth|Transmute/);
  });
  it('Check again is a native button that re-reads both views through the page\'s own load', async () => {
    const listeners: Record<string, () => void> = {};
    vi.stubGlobal('window', { addEventListener: (name: string, fn: () => void) => { listeners[name] = fn; }, removeEventListener: () => {} });
    request.mockImplementation((action: string) => Promise.resolve(action === 'cooldowns_view' ? cooldowns : missing));
    effects.length = 0;
    const shown = RaidReadinessPage() as ReactElement<Parameters<typeof RaidReadinessList>[0]>;
    effects.forEach(run => run());
    const calls = () => request.mock.calls.map(call => call[0]).sort();
    expect([shown.type, calls()]).toEqual([RaidReadinessList, ['cooldowns_view', 'raid_readiness_view']]);
    const [again] = buttons(RaidReadinessList({ ...shown.props, state: { ...shown.props.state, view: missing } }));
    again.props.onClick();
    expect(calls()).toEqual(['cooldowns_view', 'cooldowns_view', 'raid_readiness_view', 'raid_readiness_view']);
    listeners.focus();
    expect(request.mock.calls).toHaveLength(6);
    await Promise.resolve(); vi.unstubAllGlobals();
  });
  it('loads both read-only views on its own, so a failure of one never hides the other', async () => {
    for (const failing of ['raid_readiness_view', 'cooldowns_view']) {
      request.mockReset();
      request.mockImplementation((action: string) => (action === failing ? Promise.reject(new Error('gone')) : Promise.resolve(action === 'cooldowns_view' ? cooldowns : view([testa]))));
      const patches: Partial<PageState>[] = [];
      await loadPage(patch => patches.push(patch));
      const merged = Object.assign({}, ...patches) as PageState;
      expect(request.mock.calls.map(call => call[0]).sort()).toEqual(['cooldowns_view', 'raid_readiness_view']);
      expect(failing === 'cooldowns_view' ? [merged.view?.characters.length, merged.cooldownsError] : [merged.cooldowns?.rows.length, merged.error])
        .toEqual(failing === 'cooldowns_view' ? [1, 'Profession cooldowns could not be read: gone'] : [4, 'Raid readiness could not be read: gone']);
    }
  });
  it('is its own top-level page, opened from the nav with no game selected, and the Professions sections are unchanged', () => {
    const at = (text: string) => appSource.indexOf(text);
    expect(appSource).toContain("| 'professions' | 'raid';");
    expect(appSource).toContain("onClick={() => setPage('raid')}><span>⚔</span> Raid readiness</button>");
    expect([at('Opening the saved collection'), at(": page === 'raid' ? <RaidReadinessPage />")].every(index => index > -1 && index < at(': !data?.game ? <section className="welcome">'))).toBe(true);
    expect(PROFESSION_SECTIONS.map(section => section.id)).toEqual(['cooldowns', 'skills']);
  });
  it('never uses fetch, XMLHttpRequest, WebSocket, a timer or a write action', () => {
    for (const source of [pageSource, logicSource]) {
      for (const word of ['fetch(', 'XMLHttpRequest', 'WebSocket', 'localStorage', 'setInterval', 'setTimeout', '<progress', '<meter', 'tailwind', 'shadcn', 'start_job', 'waypoint_inbox_']) expect(source).not.toContain(word);
    }
  });
});
