import { beforeEach, describe, expect, it, vi } from 'vitest';
import { isValidElement, type ReactElement, type ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
// @ts-expect-error -- Vitest runs on Node; the desktop tsconfig carries no Node types (as in libraryView.test.ts).
import { readFileSync } from 'node:fs';
const request = vi.hoisted(() => vi.fn()); // loadSkills sends request('skills_view'); nothing else may be sent
vi.mock('./api', () => ({ request }));
// No DOM here, so the hooks run on a stand-in: state slots in call order (reset per render), one ref, effects run by hand.
const hooks = vi.hoisted(() => ({ state: [] as unknown[], at: 0, ref: null as { current: unknown } | null, effects: [] as (() => () => void)[] }));
vi.mock('react', async real => ({ ...(await real<object>()), useCallback: (fn: unknown) => fn,
  useRef: (value: unknown) => (hooks.ref ??= { current: value }), useEffect: (fn: () => () => void) => { hooks.effects.push(fn); },
  useState: (init: unknown) => { const i = hooks.at++; if (!(i in hooks.state)) hooks.state[i] = init;
    return [hooks.state[i], (next: unknown) => { hooks.state[i] = typeof next === 'function' ? (next as (old: unknown) => unknown)(hooks.state[i]) : next; }]; } }));
import TodayPage, { TodayView } from './TodayPage';
import { coachPrompt } from './coachPrompt';
import type { SkillsCharacter, SkillsView } from './skills';
import pageSource from './TodayPage.tsx?raw';
import promptSource from './coachPrompt.ts?raw';
import appSource from './App.tsx?raw';
const shaman: SkillsCharacter = { display_name: 'Testa Shaman', updated: 1796600000, professions: [{ name: 'Skinning', skill: 280, max: 300 }], history: null };
const druid: SkillsCharacter = { display_name: 'Testo Druid', updated: 1796500000, professions: [{ name: 'Tailoring', skill: 150, max: null }], history: null };
const ghost: SkillsCharacter = { display_name: 'Testi Ghost', updated: null, professions: null, history: null };
const view = (characters: SkillsCharacter[], extra: Partial<SkillsView> = {}): SkillsView =>
  ({ found: true, name: 'profession-skills.json', generated_at: '2026-12-07T15:00:00Z', characters, error: '', ...extra });
const NOW = Date.parse('2026-12-07T18:00:00Z');
const FULL = view([shaman, druid, ghost]); // file order, not sorted
const retry = vi.fn(), copy = vi.fn();
type Props = { view: SkillsView | null; error?: string; copy?: (text: string) => Promise<unknown> };
const shown = ({ error = '', ...props }: Props) => { hooks.at = 0; return TodayView({ error, onRetry: retry, now: NOW, copy, ...props }); };
const markup = ({ error = '', ...props }: Props) => { hooks.at = 0; return renderToStaticMarkup(<TodayView error={error} onRetry={retry} now={NOW} copy={copy} {...props} />).replace(/&#x27;/g, "'"); };
type Found = ReactElement<{ children?: ReactNode; onClick?: () => void; onChange?: (event: object) => void; value?: unknown }>;
const find = (node: ReactNode, type: string): Found[] => Array.isArray(node) ? node.flatMap(n => find(n, type))
  : isValidElement<{ children?: ReactNode }>(node) ? [...(node.type === type ? [node as Found] : []), ...find(node.props.children, type)] : [];
const flush = () => new Promise(resolve => setTimeout(resolve, 0));
const HEAD = '<section class="today roster"><div class="eyebrow">Coach</div><h1>Today</h1><p class="subtitle">Copy a coach prompt for one character '
  + 'and paste it into ChatGPT or another chatbot. Kitguide sends nothing itself.</p>';
const [COPIED, FAILED] = ['Copied. Paste it into ChatGPT or another chatbot.', "Couldn't copy the prompt. Select the text above and copy it."];
const EMPTY = (heading: string, sentence: string) => `${HEAD}<div class="empty compact" role="status"><div class="empty-symbol" aria-hidden="true">K</div>`
  + `<h2>${heading}</h2><p>${sentence}</p><button>Check again</button></div></section>`;
const ERROR = (reason: string) => `${HEAD}<div class="notice error" role="alert"><p>Couldn't read your profession skills file. The coach prompt isn't shown. `
  + `Try again.</p><details><summary>Details</summary>${reason}</details><button>Try again</button></div></section>`;
beforeEach(() => { request.mockReset(); retry.mockReset(); copy.mockReset(); hooks.state = []; hooks.at = 0; hooks.ref = null; hooks.effects = []; });
describe('TodayView', () => {
  it('lists the characters in file order, the first chosen, with its exact prompt read-only and the copy button', () => {
    expect(markup({ view: FULL })).toBe(`${HEAD}<label class="field">Character<select><option value="0" selected="">Testa Shaman</option><option value="1">Testo Druid</option>`
      + `<option value="2">Testi Ghost</option></select></label><textarea readOnly="" aria-label="Coach prompt">${coachPrompt(FULL, shaman, NOW)}</textarea><button class="primary">Copy coach prompt</button></section>`);
  });
  it('changing the character changes the prompt (by index, so a repeated name keeps its own facts) and clears the copy result', async () => {
    const twins = view([druid, { ...shaman, display_name: 'Testo Druid' }, druid]); // the last has the same prompt as the first
    find(shown({ view: twins }), 'button')[0].props.onClick!(); await flush();
    expect([markup({ view: twins }).includes(COPIED), markup({ view: view([ghost]) }).includes(COPIED)]).toEqual([true, false]); // a reload that changes the prompt hides it
    find(shown({ view: twins }), 'select')[0].props.onChange!({ target: { value: '2' } });
    expect([markup({ view: twins }).match(/Copied|role="status"/), markup({ view: twins }).includes('<option value="2" selected="">')]).toEqual([null, true]);
    find(shown({ view: twins }), 'select')[0].props.onChange!({ target: { value: '1' } });
    expect([find(shown({ view: twins }), 'textarea')[0].props.value, copy.mock.calls.length]).toEqual([coachPrompt(twins, twins.characters[1], NOW), 1]);
  });
  it('copies exactly the shown text once per click, and says so; a rejected, throwing or missing clipboard is the failure text', async () => {
    const outcomes: [((text: string) => Promise<unknown>) | undefined, string][] = [[() => Promise.resolve(), COPIED], [() => Promise.reject(new Error('denied')), FAILED],
      [() => { throw new Error('no clipboard'); }, FAILED], [undefined, FAILED]];
    vi.stubGlobal('navigator', {}); // a WebView with no clipboard API: the default copy must fail quietly
    for (const [result, line] of outcomes) {
      hooks.state = []; const spy = vi.fn(result);
      const page = shown({ view: FULL, copy: result && spy });
      expect(() => find(page, 'button')[0].props.onClick!()).not.toThrow(); await flush();
      if (result) expect(spy.mock.calls).toEqual([[find(page, 'textarea')[0].props.value]]);
      expect(markup({ view: FULL, copy: result && spy })).toContain(`</button><p role="status">${line}</p></section>`);
    }
    vi.stubGlobal('navigator', { clipboard: { writeText: copy.mockResolvedValue(undefined) } });
    hooks.state = []; find(shown({ view: FULL, copy: undefined }), 'button')[0].props.onClick!(); await flush();
    expect(copy.mock.calls).toEqual([[coachPrompt(FULL, shaman, NOW)]]); vi.unstubAllGlobals();
  });
  it('shows the loading line, the three-part error banner and the two K empty states, each with its one action', () => {
    expect(markup({ view: null })).toBe(`${HEAD}<p role="status">Reading your profession skills file.</p></section>`);
    expect(markup({ view: null, error: 'engine stopped' })).toBe(ERROR('engine stopped'));
    expect(markup({ view: view([], { found: false, error: 'This file is not a valid profession skills file.' }) })).toBe(ERROR('This file is not a valid profession skills file.'));
    expect(markup({ view: view([], { found: false }) })).toBe(EMPTY('No profession skills file yet', 'The coach prompt comes from the profession-skills file Waypoint saves in your Waypoint inbox folder.'));
    expect(markup({ view: view([]) })).toBe(EMPTY('No characters yet', 'Your profession skills file lists no characters.'));
    for (const [v, error] of [[null, 'x'], [view([]), ''], [view([], { found: false }), '']] as const) find(shown({ view: v, error }), 'button')[0].props.onClick!();
    expect(retry).toHaveBeenCalledTimes(3);
  });
  it('uses sentence case and calm words, Unknown for missing values, and never copies on open, a change or a retry', () => {
    for (const v of [null, FULL, view([ghost]), view([]), view([], { found: false })]) {
      const html = (markup({ view: v }) + markup({ view: v, error: 'x' })).replace(/<textarea[^]*?<\/textarea>/g, ''); // the prompt is data, pinned above
      for (const label of html.match(/<(h[12]|button[^>]*|summary|div class="eyebrow"|label[^>]*)>[^<]+/g) ?? []) expect(label.split('>')[1]).toMatch(/^[A-Z][^A-Z]*$/);
      expect(html.replace(/<[^>]+>/g, ' ').replace(/ChatGPT/g, '')).not.toMatch(/!|N\/A|Addonwell|\b[A-Z]{2,}\b/);
    }
    expect(markup({ view: view([ghost]) })).toContain('Professions: Unknown\nGold: Unknown\nLast saved: Unknown');
    find(shown({ view: FULL }), 'select')[0].props.onChange!({ target: { value: '2' } }); expect(copy).not.toHaveBeenCalled();
  });
});
describe('TodayPage', () => {
  it('reads skills_view on open, focus and Try again only, never copies, and ignores a late result after closing', async () => {
    const listeners: Record<string, () => void> = {};
    vi.stubGlobal('navigator', { clipboard: { writeText: copy } });
    vi.stubGlobal('window', { addEventListener: (name: string, fn: () => void) => { listeners[name] = fn; }, removeEventListener: (name: string) => { delete listeners[name]; } });
    const page = () => { hooks.at = 0; return TodayPage() as ReactElement<Props & { onRetry: () => void }>; };
    request.mockResolvedValueOnce(FULL).mockRejectedValueOnce(new Error('gone')).mockResolvedValueOnce(view([]));
    expect(page().props.view).toBeNull(); const stop = hooks.effects[0](); await flush();
    expect(page().props.view).toBe(FULL);
    listeners.focus(); await flush();
    expect([page().props.view, page().props.error]).toEqual([FULL, 'gone']);
    page().props.onRetry(); stop(); await flush(); // closed before the read came back
    expect([page().props.view, page().props.error, listeners.focus]).toEqual([FULL, 'gone', undefined]);
    expect(request.mock.calls).toEqual([['skills_view'], ['skills_view'], ['skills_view']]);
    expect(copy).not.toHaveBeenCalled(); vi.unstubAllGlobals();
  });
});
describe('sources, nav and style', () => {
  it('the new sources write nothing but the one clipboard call, set no timer and hold no colour literal', () => {
    const banned = /CVar|Config\.wtf|WTF|SavedVariables|AddOns|localStorage|sessionStorage|cookie|fetch\(|XMLHttpRequest|WebSocket|invoke|request\(|setTimeout|setInterval/i;
    for (const source of [pageSource, promptSource]) expect(source).not.toMatch(new RegExp(`${banned.source}|sign.?in|token|#[0-9a-f]{3,8}\\b|\\b(rgba?|hsla?)\\(`, 'i'));
    expect(pageSource.match(/clipboard|writeText/g)).toEqual(['clipboard', 'writeText']);
  });
  it('App adds Today directly before Alt roster and its route before the welcome check, leaving the Page line', () => {
    // A Windows checkout may turn App.tsx into CRLF, so the two-line nav pin reads it with line endings made LF.
    for (const raw of [appSource, appSource.replace(/\r?\n/g, '\r\n')]) {
      const source = raw.replace(/\r\n/g, '\n'), at = (line: string) => source.indexOf(line);
      const nav = "<button className={page === 'today' ? 'active' : ''} onClick={() => setPage('today')}><span>◷</span> Today</button>\n        <button className={page === 'roster' ?";
      for (const line of ["type Page = 'updates' | 'collection' | 'settings' | 'features' | 'professions' | 'raid';", "import TodayPage from './TodayPage';"]) expect(source).toContain(line);
      expect(at('</span> Guild</button>')).toBeGreaterThan(-1);
      expect(at(nav)).toBeGreaterThan(at('</span> Guild</button>'));
      expect([at(": page === 'roster' ? <RosterPage />"), at(": page === 'today' ? <TodayPage />"), at(': !data?.game ? <section className="welcome">')]
        .every((n, i, all) => n > -1 && (i === 0 || n > all[i - 1]))).toBe(true);
    }
  });
  it('styles only the picker and the prompt box, with tokens and a visible focus', () => {
    const css: string = readFileSync(new URL('./style.css', import.meta.url), 'utf8'), rules = (source: string) => source.split(/\r?\n/).filter(line => line.includes('.today'));
    expect(rules(css)).toEqual(['.today select{background:var(--field);border:1px solid var(--border);border-radius:var(--radius-md);color:var(--text);padding:var(--space-2)}'
      + '.today select:focus-visible{outline:2px solid var(--gold)}.today textarea{min-height:calc(var(--space-7) * 5)}']);
    expect(rules(css.replace(/\r?\n/g, '\r\n'))).toEqual(rules(css));
    expect(rules(css).join('')).not.toMatch(/#[0-9a-f]{3,8}\b|\b(rgba?|hsla?)\(|outline:none/i);
  });
});
