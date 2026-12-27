import { beforeEach, describe, expect, it, vi } from 'vitest';
import { isValidElement, type ReactElement, type ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
// @ts-expect-error -- Vitest runs on Node; the desktop tsconfig carries no Node types (as in libraryView.test.ts).
import { readdirSync, readFileSync } from 'node:fs';
const request = vi.hoisted(() => vi.fn()); // the four load calls send their view actions; nothing else may be sent
vi.mock('./api', () => ({ request }));
// No DOM here, so the hooks run on a stand-in: state slots in call order (reset per render), one ref, effects run by hand.
const hooks = vi.hoisted(() => ({ state: [] as unknown[], at: 0, ref: null as { current: unknown } | null, effects: [] as (() => () => void)[] }));
vi.mock('react', async real => ({ ...(await real<object>()), useCallback: (fn: unknown) => fn,
  useRef: (value: unknown) => (hooks.ref ??= { current: value }), useEffect: (fn: () => () => void) => { hooks.effects.push(fn); },
  useState: (init: unknown) => { const i = hooks.at++; if (!(i in hooks.state)) hooks.state[i] = init;
    return [hooks.state[i], (next: unknown) => { hooks.state[i] = typeof next === 'function' ? (next as (old: unknown) => unknown)(hooks.state[i]) : next; }]; } }));
// The real compiler, watched: a render's prepareTodayTurn calls are counted (coachPrompt calls it too, so tests clear it first).
vi.mock('./coachPack', async real => { const pack = await real<typeof import('./coachPack')>(); return { ...pack, prepareTodayTurn: vi.fn(pack.prepareTodayTurn) }; });
import TodayPage, { TodayView } from './TodayPage';
import { prepareTodayTurn, sharedEntryFromTurn } from './coachPack';
import { diagnoseCoachPack } from './coachPreDiagnosis';
import CoachSignin from './CoachSignin.tsx';
import CoachTodayChat from './CoachTodayChat.tsx';
import { coachPrompt } from './coachPrompt';
import type { SkillsCharacter, SkillsView } from './skills';
import { LEFT_OUT, type CoachContext } from './coachContext';
import type { GuildSharing } from './GuildSharingStatus';
import contextSource from './coachContext.ts?raw';
import pageSource from './TodayPage.tsx?raw';
import promptSource from './coachPrompt.ts?raw';
import appSource from './App.tsx?raw';
import sharedSource from './sharedLog.ts?raw';
import sharedViewSource from './SharedLog.tsx?raw';
import { sharedEntry, type SharedEntry, type SharedRecord, type SharedView } from './sharedLog.ts';
const shaman: SkillsCharacter = { display_name: 'Testa Shaman', updated: 1796600000, professions: [{ name: 'Skinning', skill: 280, max: 300 }], history: null };
const druid: SkillsCharacter = { display_name: 'Testo Druid', updated: 1796500000, professions: [{ name: 'Tailoring', skill: 150, max: null }], history: null };
const ghost: SkillsCharacter = { display_name: 'Testi Ghost', updated: null, professions: null, history: null };
const view = (characters: SkillsCharacter[], extra: Partial<SkillsView> = {}): SkillsView =>
  ({ found: true, name: 'profession-skills.json', generated_at: '2026-12-07T15:00:00Z', characters, error: '', ...extra });
const NOW = Date.parse('2026-12-07T18:00:00Z');
const FULL = view([shaman, druid, ghost]); // file order, not sorted
const retry = vi.fn(), copy = vi.fn();
type Context = Omit<CoachContext, 'guild'>;
type Props = { view: SkillsView | null; error?: string; copy?: (text: string) => Promise<unknown>; context?: Context; log?: { view: SharedView | null; error: string | null };
  record?: (entry: SharedEntry) => Promise<unknown>; signedIn?: boolean; signin?: ReactNode };
const entryOf = (v: SkillsView, who: SkillsCharacter, context?: CoachContext) => sharedEntryFromTurn(prepareTodayTurn(v, who, NOW, context)); // what a copy of that prompt records
const SHARING: GuildSharing = { state: 'off', reason: null, source: null, observed_at: null, received_at: null, expires_at: null };
const CTX: Context = { cooldowns: { view: null, error: null }, raid: { view: null, error: null }, addons: [{ id: 'a', name: 'GoldfixMaps', version: '2.1.0' }], sharing: { view: SHARING, error: null } };
const DOWN: Context = { ...CTX, cooldowns: { view: null, error: 'gone' }, sharing: { view: null, error: 's' } };
const shown = ({ error = '', ...props }: Props) => { hooks.at = 0; return TodayView({ error, onRetry: retry, now: NOW, copy, ...props }); };
const markup = ({ error = '', ...props }: Props) => { hooks.at = 0; return renderToStaticMarkup(<TodayView error={error} onRetry={retry} now={NOW} copy={copy} {...props} />).replace(/&#x27;/g, "'"); };
type Found = ReactElement<{ children?: ReactNode; onClick?: () => void; onChange?: (event: object) => void; value?: unknown }>;
const find = (node: ReactNode, type: unknown): Found[] => Array.isArray(node) ? node.flatMap(n => find(n, type))
  : isValidElement<{ children?: ReactNode }>(node) ? [...(node.type === type ? [node as Found] : []), ...find(node.props.children, type)] : [];
const flush = () => new Promise(resolve => setTimeout(resolve, 0));
const HEAD = '<section class="today roster"><div class="eyebrow">Coach</div><h1>Today</h1><p class="subtitle">Copy a coach prompt for one character '
  + 'and paste it into ChatGPT or another chatbot. Kitguide sends nothing itself.</p>';
const NO_DETAILS = 'No details were given.';
const CARD = '<div><h2>Coach</h2><p><button type="button" class="primary" disabled="">Ask coach</button></p><p class="notice" role="status">In-app chat isn\'t available right now. '
  + 'Use Copy prompt to ask ChatGPT yourself with the same pack.</p><p><button type="button" class="primary">Copy prompt</button><button type="button">Show local findings</button></p></div>'; // the Coach chat card, send closed
const bare = (html: string) => html.replace(/<div class="shared-log">[^]*<\/section>$/, '</section>'); // the page without What Kitguide shared
const [COPIED, FAILED] = ['Copied. Paste it into ChatGPT or another chatbot.', "Couldn't copy the prompt. Select the text above and copy it."];
const EMPTY = (heading: string, sentence: string) => `${HEAD}<div class="empty compact" role="status"><div class="empty-symbol" aria-hidden="true">K</div>`
  + `<h2>${heading}</h2><p>${sentence}</p><button>Check again</button></div></section>`;
const MISSING = ['No character data yet', 'Kitguide has no saved data for your characters on this PC yet, so there is no coach prompt to copy.'] as const;
const ERROR = (reason: string) => `${HEAD}<div class="notice error" role="alert"><p>Couldn't read your profession skills file. The coach prompt isn't shown. `
  + `Try again.</p><details><summary>Details</summary>${reason}</details><button>Try again</button></div></section>`;
beforeEach(() => { request.mockReset(); retry.mockReset(); copy.mockReset(); hooks.state = []; hooks.at = 0; hooks.ref = null; hooks.effects = []; });
describe('TodayView', () => {
  it('lists the characters in file order, the first chosen, with its exact prompt read-only and the copy button', () => {
    expect(markup({ view: FULL })).toBe(`${HEAD}<label class="field">Character<select><option value="0" selected="">Testa Shaman</option><option value="1">Testo Druid</option>`
      + `<option value="2">Testi Ghost</option></select></label><textarea readOnly="" aria-label="Coach prompt">${coachPrompt(FULL, shaman, NOW)}</textarea><button class="primary">Copy coach prompt</button>${CARD}</section>`);
  });
  it('changing the character changes the prompt (by index, so a repeated name keeps its own facts) and clears the copy result', async () => {
    const twins = view([druid, { ...shaman, display_name: 'Testo Druid' }, druid]); // the last has the same prompt as the first
    find(shown({ view: twins }), 'button')[0].props.onClick!(); await flush();
    expect([markup({ view: twins }).includes(COPIED), markup({ view: view([ghost]) }).includes(COPIED)]).toEqual([true, false]); // a reload that changes the prompt hides it
    find(shown({ view: twins }), 'select')[0].props.onChange!({ target: { value: '2' } });
    expect([markup({ view: twins }).replace(CARD, '').match(/Copied|role="status"/), markup({ view: twins }).includes('<option value="2" selected="">')]).toEqual([null, true]);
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
      expect(markup({ view: FULL, copy: result && spy })).toContain(`</button><p role="status">${line}</p>${CARD}</section>`);
    }
    vi.stubGlobal('navigator', { clipboard: { writeText: copy.mockResolvedValue(undefined) } });
    hooks.state = []; find(shown({ view: FULL, copy: undefined }), 'button')[0].props.onClick!(); await flush();
    expect(copy.mock.calls).toEqual([[coachPrompt(FULL, shaman, NOW)]]); vi.unstubAllGlobals();
  });
  it('shows the loading line, the three-part error banner and the two K empty states, each with its one action', () => {
    expect(markup({ view: null })).toBe(`${HEAD}<p role="status">Reading your profession skills file.</p></section>`);
    expect(markup({ view: null, error: 'engine stopped' })).toBe(ERROR('engine stopped'));
    expect(markup({ view: view([], { found: false, error: 'This file is not a valid profession skills file.' }) })).toBe(ERROR('This file is not a valid profession skills file.'));
    expect(markup({ view: view([], { found: false }) })).toBe(EMPTY(...MISSING));
    expect(markup({ view: view([]) })).toBe(EMPTY('No characters yet', 'Your profession skills file lists no characters.'));
    for (const [v, error] of [[null, 'x'], [view([]), ''], [view([], { found: false }), '']] as const) find(shown({ view: v, error }), 'button')[0].props.onClick!();
    expect(retry).toHaveBeenCalledTimes(3);
  });
  it('a missing file is the K box with the one-sentence copy, one native Check again button and no Waypoint, box or inbox words', () => {
    const html = markup({ view: view([], { found: false }) }), k = html.slice(html.indexOf('<div class="empty compact"'));
    expect(k).toBe(`<div class="empty compact" role="status"><div class="empty-symbol" aria-hidden="true">K</div><h2>${MISSING[0]}</h2><p>${MISSING[1]}</p><button>Check again</button></div></section>`);
    expect(k).not.toMatch(/waypoint|\bbox\b|inbox|kitguide data|owner/i);
    const found = find(shown({ view: view([], { found: false }) }), 'button');
    expect(found.map(button => button.props.children)).toEqual(['Check again']);
    found[0].props.onClick!(); expect(retry).toHaveBeenCalledTimes(1);
  });
  it('uses sentence case and calm words, Unknown for missing values, and never copies on open, a change or a retry', () => {
    for (const v of [null, FULL, view([ghost]), view([]), view([], { found: false })]) for (const context of [undefined, DOWN]) {
      const html = (markup({ view: v, context }) + markup({ view: v, error: 'x', context })).replace(/<textarea[^]*?<\/textarea>/g, ''); // the prompt is data, pinned above
      for (const label of html.match(/<(h[12]|button[^>]*|summary|div class="eyebrow"|label[^>]*)>[^<]+/g) ?? []) expect(label.split('>')[1]).toMatch(/^[A-Z][^A-Z]*$/);
      expect(html.replace(/<[^>]+>/g, ' ').replace(/ChatGPT|16 KB/g, '').split(MISSING[1]).join(MISSING[1].replace(' on this PC', '')))
        .not.toMatch(/!|N\/A|Addonwell|\b[A-Z]{2,}\b/); // 16 KB: the unit, as in the prompt's note; only the ruled missing-file sentence may say PC
    }
    expect(markup({ view: view([ghost]) })).toContain('Professions: Unknown\nGold: Unknown\nLast saved: Unknown');
    find(shown({ view: FULL }), 'select')[0].props.onChange!({ target: { value: '2' } }); expect(copy).not.toHaveBeenCalled();
  });
  it('W1/C9: Include guild data is on by default and kept only in the page; off leaves Guild out; Copy copies exactly the shown text', async () => {
    const box = () => find(shown({ view: FULL, context: CTX }), 'textarea')[0].props.value as string;
    expect(markup({ view: FULL, context: CTX })).toContain('</select></label><label class="checkbox"><input type="checkbox" checked=""/>Include guild data</label><textarea');
    expect([box(), box().includes('\nGuild:\n'), markup({ view: FULL, context: CTX }).replace(CARD, '').includes('notice')]).toEqual([coachPrompt(FULL, shaman, NOW, { ...CTX, guild: true }), true, false]);
    find(shown({ view: FULL, context: CTX }), 'input')[0].props.onChange!({});
    expect([box(), box().includes('Guild:'), markup({ view: FULL, context: CTX }).includes('<input type="checkbox"/>Include guild data')])
      .toEqual([coachPrompt(FULL, shaman, NOW, { ...CTX, guild: false }), false, true]);
    find(shown({ view: FULL, context: CTX }), 'button')[0].props.onClick!(); await flush();
    expect(copy.mock.calls).toEqual([[box()]]);
    expect(markup({ view: FULL })).not.toContain('Include guild data'); // no context passed: the slice 1 page exactly
  });
  it('T7 F1/F2/G1/G6/G7/W2: a failed context read is a banner with Try again above the prompt, guild too while the switch is off; prompt and Copy stay', async () => {
    const BAD = { found: false, name: 'c.json', generated_at: '', rows: [], error: 'This file is not a valid profession cooldowns file.' };
    const banner = (files: string, reason: string, off: string) => `${HEAD}<div class="notice error" role="alert"><p>Couldn't read your ${files}. Those sections say Unknown in the prompt (or are `
      + `omitted when the 16 KB limit is reached${off}). Try again.</p><details><summary>Details</summary>${reason}</details><button>Try again</button></div><label class="field">`;
    const cases: [Partial<Context>, string, string][] = [[{ cooldowns: { view: null, error: 'engine stopped' } }, 'cooldowns file', 'engine stopped'],
      [{ cooldowns: { view: BAD, error: null } }, 'cooldowns file', BAD.error], [{ raid: { view: null, error: 'raid gone' } }, 'raid readiness file', 'raid gone'],
      [{ sharing: { view: null, error: 'hub gone' } }, 'guild sharing status', 'hub gone'],
      [{ sharing: { view: { ...SHARING, state: 'error', reason: 'state_unreadable' }, error: null } }, 'guild sharing status', 'state_unreadable'],
      [{ sharing: { view: { ...SHARING, state: 'paused' as GuildSharing['state'] }, error: null } }, 'guild sharing status', 'paused'],
      [{ ...DOWN, raid: { view: null, error: 'r' } }, 'cooldowns file and your raid readiness file and your guild sharing status', 'gone r s']];
    for (const [change, files, reason] of cases) for (const on of [true, false]) {
      hooks.state = []; retry.mockReset(); copy.mockReset().mockResolvedValue(undefined); const context = { ...CTX, ...change };
      if (!on) find(shown({ view: FULL, context }), 'input')[0].props.onChange!({});
      expect(markup({ view: FULL, context })).toContain(banner(files, reason, !on && files.endsWith('guild sharing status') ? ', or while guild data is off' : ''));
      const page = shown({ view: FULL, context }), [again, copyButton] = find(page, 'button'), text = coachPrompt(FULL, shaman, NOW, { ...context, guild: on });
      again.props.onClick!(); copyButton.props.onClick!(); await flush();
      expect([retry.mock.calls.length, copy.mock.calls, find(page, 'textarea')[0].props.value, text.includes('\nGuild:\n')]).toEqual([1, [[text]], text, on]);
    }
  });
  it('C14/C6: a failed section the 16 KB cap leaves out is still listed, and the banner does not claim it says Unknown in the prompt', () => {
    const huge = view([{ ...shaman, professions: Array.from({ length: 900 }, (_, i) => ({ name: `Testcraft ${i}`, skill: 1, max: 300 })) }]);
    const html = markup({ view: huge, context: DOWN }), text = coachPrompt(huge, huge.characters[0], NOW, { ...DOWN, guild: true });
    expect([new TextEncoder().encode(text).length <= 16384, text.includes(LEFT_OUT), /\n(Cooldowns|Guild):|couldn't be read/.test(text)]).toEqual([true, true, false]);
    expect(html).toContain("<p>Couldn't read your cooldowns file and your guild sharing status. Those sections say Unknown in the prompt (or are omitted when the 16 KB limit is reached). Try again.</p>");
  });
  it('T9 C21: no context banner while skills is loading, failed, missing or has no characters', () => {
    expect(markup({ view: null, context: DOWN })).toBe(`${HEAD}<p role="status">Reading your profession skills file.</p></section>`);
    expect(markup({ view: null, error: 'engine stopped', context: DOWN })).toBe(ERROR('engine stopped'));
    expect(markup({ view: view([]), context: DOWN })).toBe(EMPTY('No characters yet', 'Your profession skills file lists no characters.'));
    expect(markup({ view: view([], { found: false }), context: DOWN }))
      .toBe(EMPTY(...MISSING));
  });
  it('S1: the optional sign-in block sits after the copy area and before What Kitguide shared in every Today state; absent, nothing changes', () => {
    const log = { view: { entries: [], skipped: 0, older: false }, error: null }, block = <p>Block</p>;
    for (const [v, error] of [[FULL, ''], [null, ''], [null, 'x'], [view([]), ''], [view([], { found: false }), '']] as const) for (const shared of [log, undefined])
      expect(markup({ view: v, error, log: shared, signin: block })).toBe(markup({ view: v, error, log: shared }).replace(shared ? '<div class="shared-log">' : /<\/section>$/, `<p>Block</p>${shared ? '<div class="shared-log">' : '</section>'}`));
  });
  const FINDINGS = (...items: string[]) => `<section aria-labelledby="today-findings"><h2 id="today-findings">Local findings</h2><ul>${items.map(item => `<li>${item}</li>`).join('')}</ul></section>`;
  it('L1: Local findings show each Warning or Note, summary and fact ids as plain text after the copy area; none, or no character, adds nothing', () => {
    const stale = view([shaman], { generated_at: '2026-12-05T15:00:00Z' }), gone = "isn't read yet, so its facts are Unknown. [S1]";
    const cases: [Props, string[]][] = [[{ view: view([druid]) }, ['Note: Profession 1: skill cap Unknown. [S1]']],
      [{ view: view([ghost]) }, ['Note: Last save time Unknown. [S1]', 'Note: Professions Unknown. [S1]']],
      [{ view: FULL, context: CTX }, [`Note: Your cooldowns file ${gone}`, `Note: Your raid readiness file ${gone}`]],
      [{ view: stale }, ['Warning: The profession skills file is more than 24 hours old (rule of thumb), so skill levels may be out of date. [S1]']]];
    for (const [props, items] of cases) {
      expect(markup(props)).toMatch(new RegExp(`Copy coach prompt</button>${FINDINGS(...items).replace(/[()[\]]/g, '\\$&')}${CARD}</section>$`));
      const block = find(shown(props), 'section')[1]; // [0] is the page itself
      expect([find(block, 'li').map(li => li.props.children), find(block, 'button')]).toEqual([items, []]); // one plain string each, no button
    }
    expect(markup({ view: FULL })).not.toContain('Local findings'); // Testa Shaman, fresh file, no context: no findings
    const log = { view: { entries: [], skipped: 0, older: false }, error: null };
    for (const [v, error] of [[null, ''], [null, 'x'], [view([]), ''], [view([], { found: false }), ''], [view([ghost]), 'x']] as const)
      expect(markup({ view: v, error, context: DOWN, log, signin: <p>Block</p> })).not.toContain('Local findings');
  });
  it('L2/L3: findings sit before the sign-in block and What Kitguide shared; text, copy and record equal the plain turn; nothing is sent', async () => {
    const log = { view: { entries: [], skipped: 0, older: false }, error: null }, html = markup({ view: view([ghost]), context: DOWN, log, signin: <p>Block</p> });
    const at = ['Copy coach prompt</button>', 'Local findings', '<p>Block</p>', '<div class="shared-log">'].map(part => html.indexOf(part));
    expect(at.every((n, i) => n > -1 && (i === 0 || n > at[i - 1]))).toBe(true);
    const record = vi.fn((_entry: SharedEntry) => Promise.resolve() as Promise<unknown>);
    for (const [v, context] of [[view([druid]), undefined], [view([ghost]), DOWN], [FULL, CTX]] as [SkillsView, Context | undefined][]) {
      hooks.state = []; record.mockClear(); copy.mockReset().mockResolvedValue(undefined);
      const plain = prepareTodayTurn(v, v.characters[0], NOW, context && { ...context, guild: true }), page = shown({ view: v, context, record });
      expect(markup({ view: v, context, record })).toContain('Local findings');
      find(page, 'button').find(button => button.props.children === 'Copy coach prompt')!.props.onClick!(); await flush();
      expect([find(page, 'textarea')[0].props.value, copy.mock.calls, record.mock.calls]).toEqual([plain.copy_text, [[plain.copy_text]], [[sharedEntryFromTurn(plain)]]]);
    }
    expect(request).not.toHaveBeenCalled();
  });
  it('C1: the Coach chat card shows only with a turn, after Local findings and before the sign-in block, with the shown turn and the page\'s copy and record; nothing is sent', () => {
    const log = { view: { entries: [], skipped: 0, older: false }, error: null }, html = markup({ view: view([ghost]), context: DOWN, log, signin: <p>Block</p> });
    const at = ['Copy coach prompt</button>', 'Local findings', CARD, '<p>Block</p>', '<div class="shared-log">'].map(part => html.indexOf(part));
    expect(at.every((n, i) => n > -1 && (i === 0 || n > at[i - 1]))).toBe(true);
    for (const [v, error] of [[null, ''], [null, 'x'], [view([]), ''], [view([], { found: false }), ''], [FULL, 'x']] as const)
      expect([markup({ view: v, error, context: DOWN, log, signin: <p>Block</p> }).includes('<h2>Coach</h2>'), find(shown({ view: v, error }), CoachTodayChat)]).toEqual([false, []]);
    const record = vi.fn((_entry: SharedEntry) => Promise.resolve() as Promise<unknown>), page = shown({ view: FULL, context: CTX, record });
    const chat = find(page, CoachTodayChat) as unknown as ReactElement<{ turn: { copy_text: string }; copy: unknown; record: unknown }>[];
    expect([chat.length, chat[0].props.turn.copy_text === find(page, 'textarea')[0].props.value, chat[0].props.copy, chat[0].props.record]).toEqual([1, true, copy, record]);
    expect([request.mock.calls, copy.mock.calls, record.mock.calls]).toEqual([[], [], []]);
  });
  it('C3: a reread with the same facts and a switch between identical rows reset the card and its turn; a notice or log re-render keeps it', async () => {
    const twins = view([druid, druid]), log = { view: { entries: [], skipped: 0, older: false }, error: null }, same = { view: twins, context: CTX };
    type Card = { onLocalFindings: () => void; result: { status: string } | null; state: { turn: { pack: object } } };
    const card = (props: Props) => { const chat = (find(shown(props), CoachTodayChat)[0] as unknown as ReactElement<Parameters<typeof CoachTodayChat>[0]>).props;
      return [chat.turn, (CoachTodayChat(chat) as ReactElement<{ children: ReactElement<Card>[] }>).props.children[0].props] as const; };
    const found = async (props: Props) => { card(props)[1].onLocalFindings(); await flush(); return card(props)[1].result?.status; };
    expect(await found(same)).toBe('local_findings'); find(shown(same), 'button')[0].props.onClick!(); await flush(); // the page's Copy: a notice
    expect([markup(same).includes(COPIED), card({ ...same, log })[1].result?.status]).toEqual([true, 'local_findings']); // and a log update
    for (const reread of [{ view: { ...twins }, context: CTX }, { view: twins, context: { ...CTX, cooldowns: { ...CTX.cooldowns } } }, same]) { // focus rereads
      const [turn, after] = card(reread); expect([after.result, after.state.turn === turn]).toEqual([null, true]); expect(await found(reread)).toBe('local_findings'); }
    const before = card(same)[1].state.turn; find(shown(same), 'select')[0].props.onChange!({ target: { value: '1' } }); const [turn, after] = card(same);
    expect([JSON.stringify(turn.pack) === JSON.stringify(before.pack), after.result, after.state.turn === turn, request.mock.calls]).toEqual([true, null, true, []]);
  });
});
describe('TodayPage', () => {
  it('S2: keeps TodayView as its root and passes the sign-in block, which sends nothing until it mounts itself', () => {
    const page = TodayPage({ packages: null }) as ReactElement<{ signin?: ReactElement<{ onStatus?: unknown }> }>;
    expect([page.type, page.props.signin?.type, Object.keys(page.props.signin?.props ?? {}), typeof page.props.signin?.props.onStatus, request.mock.calls])
      .toEqual([TodayView, CoachSignin, ['onStatus'], 'function', []]);
  });
  it('S4: CoachSignin reports signed in only for signed_in; TodayPage carries it into TodayView and the card\'s canSend (false until then); nothing is sent or recorded', () => {
    const onStatus = vi.fn();
    for (const shown of [null, 'signed_out', 'sign_in_again', 'unknown', 'signed_in'] as const) {
      hooks.state = [shown && { shown, note: '', alert: false }]; hooks.at = 0; hooks.effects = []; CoachSignin({ onStatus }); hooks.effects[1](); } // [0] is the mount read
    expect([onStatus.mock.calls, request.mock.calls]).toEqual([[[false], [false], [false], [false], [true]], []]);
    hooks.state = []; hooks.ref = null; type Page = ReactElement<{ signedIn: boolean; signin: ReactElement<{ onStatus: (on: boolean) => void }> }>;
    const page = () => { hooks.at = 0; return TodayPage({ packages: null }) as Page; }, record = vi.fn();
    const was = page().props.signedIn; page().props.signin.props.onStatus(true); const now = page().props.signedIn; page().props.signin.props.onStatus(false);
    expect([was, now, page().props.signedIn]).toEqual([false, true, false]);
    const canSend = (signedIn?: boolean) => { hooks.state = []; return (find(shown({ view: FULL, record, ...(signedIn === undefined ? {} : { signedIn }) }), CoachTodayChat)[0].props as { canSend?: boolean }).canSend; };
    expect([canSend(), canSend(false), canSend(true), request.mock.calls, record.mock.calls]).toEqual([false, false, true, [], []]);
  });
  it('S5: the subtitle tells a signed-in player Ask coach sends in the app; signed out it stays the copy-only line', () => {
    const subtitle = (signedIn?: boolean) => { hooks.state = []; return markup({ view: null, ...(signedIn === undefined ? {} : { signedIn }) }).match(/<p class="subtitle">[^<]*<\/p>/)?.[0]; };
    expect([subtitle(), subtitle(false), subtitle(true)]).toEqual([HEAD.slice(HEAD.indexOf('<p ')), HEAD.slice(HEAD.indexOf('<p ')), '<p class="subtitle">Ask your coach in the app '
      + 'with your ChatGPT sign-in, or copy the prompt to paste into another chatbot. Nothing is sent until you ask.</p>']);
    expect(subtitle(true)).not.toContain('sends nothing itself');
  });
  it('C8/T8/C20/C21: reads the four views on open, focus and Try again only, never the tick or a copy; an empty rejection still fails; a late result is ignored', async () => {
    const listeners: Record<string, () => void> = {}, packages = [{ id: 'a', name: 'GoldfixMaps', version: '2.1.0' }];
    vi.stubGlobal('navigator', { clipboard: { writeText: copy } });
    vi.stubGlobal('window', { addEventListener: (name: string, fn: () => void) => { listeners[name] = fn; }, removeEventListener: (name: string) => { delete listeners[name]; } });
    const page = () => { hooks.at = 0; return TodayPage({ packages }) as ReactElement<Props & { onRetry: () => void }>; };
    const apart = <T,>(fn: (props: Props) => T) => { const props = page().props, keep = hooks.state; hooks.state = []; try { return fn(props); } finally { hooks.state = keep; } }; // the view's own slots
    const fail = (reason: unknown) => ({ fail: reason }), answers: Record<string, unknown> = { skills_view: FULL, cooldowns_view: fail(new Error('')), raid_readiness_view: fail(''), guild_sharing_status: SHARING,
      coach_shared_log_view: { entries: [], skipped: 0, older: false } };
    request.mockImplementation((action: string) => { const a = answers[action] as { fail?: unknown }; return a && typeof a === 'object' && 'fail' in a ? Promise.reject(a.fail) : Promise.resolve(a); });
    expect(page().props.view).toBeNull(); const stop = hooks.effects[0](); await flush();
    expect([page().props.view, page().props.context]).toEqual([FULL, { cooldowns: { view: null, error: NO_DETAILS }, raid: { view: null, error: NO_DETAILS }, addons: packages, sharing: { view: SHARING, error: null } }]);
    const html = apart(markup); // T8: both empty rejections fail; the prompt stays with Unknown in their sections
    expect([html.includes("<p>Couldn't read your cooldowns file and your raid readiness file. Those sections say Unknown in the prompt (or are omitted when the 16 KB limit is reached). Try again.</p>"),
      html.includes("Cooldowns: Unknown (your cooldowns file couldn't be read)."), html.includes('Copy coach prompt')]).toEqual([true, true, true]);
    apart(props => find(shown(props), 'button')[0].props.onClick!()); await flush(); // the banner's Try again reads all four again
    answers.skills_view = fail(new Error('gone')); listeners.focus(); await flush();
    expect([page().props.view, page().props.error, bare(apart(markup))]).toEqual([FULL, 'gone', ERROR('gone')]); // C21: only the skills banner
    answers.skills_view = view([]); apart(props => find(shown(props), 'button')[0].props.onClick!()); await flush(); // its Try again reads all four too
    expect(bare(apart(markup))).toBe(EMPTY('No characters yet', 'Your profession skills file lists no characters.'));
    answers.skills_view = FULL; page().props.onRetry(); stop(); await flush(); // closed before the reads came back
    expect([page().props.view, page().props.error, listeners.focus]).toEqual([view([]), '', undefined]);
    expect(request.mock.calls).toEqual(Array(5).fill([['skills_view'], ['cooldowns_view'], ['raid_readiness_view'], ['guild_sharing_status'], ['coach_shared_log_view']]).flat());
    expect(copy).not.toHaveBeenCalled(); vi.unstubAllGlobals();
  });
  it('SK1/SK5: an empty skills_view rejection is the error banner, on the first read and after a good one (the old prompt is not kept)', async () => {
    vi.stubGlobal('window', { addEventListener: () => undefined, removeEventListener: () => undefined });
    const page = () => { hooks.at = 0; return TodayPage({ packages: null }) as ReactElement<Props & { onRetry: () => void }>; };
    const html = () => { const props = page().props, keep = hooks.state; hooks.state = []; try { return bare(markup(props)); } finally { hooks.state = keep; } };
    for (const empty of [new Error(''), '']) {
      hooks.state = []; hooks.effects = []; let skills: () => Promise<unknown> = () => Promise.reject(empty);
      request.mockImplementation((action: string) => (action === 'skills_view' ? skills() : Promise.resolve(SHARING)));
      page(); hooks.effects[0](); await flush();
      expect([page().props.error, html()]).toEqual([NO_DETAILS, ERROR(NO_DETAILS)]); // SK1: not left on the loading line
      skills = () => Promise.resolve(FULL); page().props.onRetry(); await flush();
      expect(html()).toContain('Copy coach prompt');
      skills = () => Promise.reject(empty); page().props.onRetry(); await flush();
      expect([page().props.view, html()]).toEqual([FULL, ERROR(NO_DETAILS)]); // SK5: the old prompt is hidden
    }
    vi.unstubAllGlobals();
  });
});
describe('What Kitguide shared', () => {
  const REC: SharedRecord = { v: 1, at: '2026-12-07T18:00:00Z', route: 'copy_prompt', character: 'Testa\n Shaman', groups: ['skills', 'cooldowns', 'guild'], guild_included: true,
    sources: [{ group: 'skills', line: 'Source: <b>a</b>\u0007\r\nb.' }], trimmed: true, bytes: 812 }, OK = { entries: [], skipped: 0, older: false };
  const INTRO = '<div class="shared-log"><h2>What Kitguide shared</h2><small>Each coach prompt you copy is recorded here, on this PC only.</small>';
  const block = (view: SharedView | null, error: string | null = null) => { const html = markup({ view: FULL, log: { view, error } }); return html.slice(html.indexOf('<div class="shared-log">'), -'</section>'.length); };
  const SKIPPED = (n: number) => n === 1 ? '<p>1 unreadable line in the log was skipped.</p>' : `<p>${n} unreadable lines in the log were skipped.</p>`;
  const ITEM = `<li><div>${new Date(REC.at).toLocaleString()} · Copied coach prompt · Testa Shaman</div><div>Included: Profession skills, Cooldowns, Guild · Some context was left out (16 KB limit) · 812 bytes</div>`
    + '<small>Source: &lt;b&gt;a&lt;/b&gt; b.</small></li>';
  it('U1-U6/U8/U9: loading, empty, the list newest first as text on one line, skipped and older notes, no Clear or Delete', () => {
    expect(block(null)).toBe(`${INTRO}<p role="status">Reading what Kitguide shared.</p></div>`);
    expect(block(OK)).toBe(`${INTRO}<p>Nothing shared yet. After you copy a coach prompt, it is listed here.</p></div>`);
    const plain = { ...REC, character: 'Testo Druid', groups: ['skills'] as SharedRecord['groups'], sources: [], trimmed: false, bytes: 90 };
    expect(block({ entries: [REC, plain], skipped: 0, older: false })).toBe(`${INTRO}<ul>${ITEM}<li><div>${new Date(REC.at).toLocaleString()} · Copied coach prompt · Testo Druid</div>`
      + '<div>Included: Profession skills · 90 bytes</div></li></ul></div>');
    for (const n of [1, 3]) expect(block({ entries: [REC], skipped: n, older: false })).toBe(`${INTRO}<ul>${ITEM}</ul>${SKIPPED(n)}</div>`);
    expect(block({ entries: [], skipped: 2, older: false })).toBe(`${INTRO}<p role="status">No readable entries in the log.</p>${SKIPPED(2)}</div>`); // U5, not "Nothing shared yet"
    expect(block({ entries: [REC], skipped: 0, older: true })).toBe(`${INTRO}<ul>${ITEM}</ul><small>Older entries are kept in the log file but aren't shown here.</small></div>`);
    expect(new Date(REC.at).toLocaleString()).not.toContain('T18:00:00Z'); // the PC's local time, not the stored text
    for (const view of [null, OK, { entries: [REC], skipped: 1, older: true }]) expect(block(view)).not.toMatch(/<button|<a |Clear|Delete|Export/i);
  });
  it('R5: each entry shows its route label as plain text, Copied coach prompt or In-app chat; the label comes from ROUTE_LABELS', () => {
    const chat: SharedRecord = { ...REC, route: 'in_app', character: '<i>Testo</i> Druid', groups: ['skills'], sources: [], trimmed: false, bytes: 90 };
    const CHAT = `<li><div>${new Date(REC.at).toLocaleString()} · In-app chat · &lt;i&gt;Testo&lt;/i&gt; Druid</div><div>Included: Profession skills · 90 bytes</div></li>`;
    expect(block({ entries: [chat, REC, chat], skipped: 0, older: false })).toBe(`${INTRO}<ul>${CHAT}${ITEM}${CHAT}</ul></div>`);
    expect([sharedViewSource.match(/Copied coach prompt|In-app chat|dangerouslySetInnerHTML|innerHTML/g), sharedViewSource.match(/ROUTE_LABELS\[entry\.route\]/g)?.length]).toEqual([null, 1]);
  });
  it('U2b: no entries, nothing skipped, older true says older entries are not shown, never "Nothing shared yet" or "No readable entries"', () => {
    const older = block({ entries: [], skipped: 0, older: true });
    expect(older).toBe(`${INTRO}<p role="status">No recent entries to show; older entries aren't shown.</p><small>Older entries are kept in the log file but aren't shown here.</small></div>`);
    expect(older).not.toMatch(/Nothing shared yet|No readable entries/);
    expect(block({ entries: [], skipped: 2, older: true })).toBe(`${INTRO}<p role="status">No readable entries in the log.</p>${SKIPPED(2)}`
      + '<small>Older entries are kept in the log file but aren\'t shown here.</small></div>'); // U5 with older true stays U5
  });
  it('U7/U8: a failed read is the banner with one-line Details and no button; the prompt and Copy stay, and a failed skills read keeps the log', () => {
    expect(block(null, 'engine\nstopped')).toBe(`${INTRO}<div class="notice error" role="alert"><p>Couldn't read what Kitguide shared. The list isn't shown. Your copies still work.</p>`
      + '<details><summary>Details</summary>engine stopped</details></div></div>');
    expect(markup({ view: FULL, log: { view: null, error: 'x' } })).toContain('<button class="primary">Copy coach prompt</button>');
    for (const [v, error] of [[null, ''], [null, 'gone'], [view([]), ''], [view([], { found: false }), '']] as const)
      expect(markup({ view: v, error, log: { view: OK, error: null } })).toMatch(new RegExp(`</(p|div)>${INTRO}<p>Nothing shared yet[^]*</div></section>$`));
  });
  it('W1-W4: only a successful copy records, once, the entry of the turn it copied at click time; a failed record keeps Copied and adds a notice', async () => {
    const record = vi.fn(() => Promise.resolve()), props = () => ({ view: FULL, context: CTX, record, log: { view: OK, error: null } });
    const NOTICE = `<p class="notice" role="status">Copied, but Kitguide couldn't record it in What Kitguide shared.</p>`;
    copy.mockResolvedValue(undefined);
    find(shown(props()), 'select')[0].props.onChange!({ target: { value: '1' } }); find(shown(props()), 'input')[0].props.onChange!({}); // W3
    for (const [v, error] of [[view([]), ''], [null, 'x']] as const) find(shown({ ...props(), view: v, error }), 'button')[0].props.onClick!();
    await flush(); expect([record.mock.calls.length, copy.mock.calls.length, retry.mock.calls.length]).toEqual([0, 0, 2]);
    const text = find(shown(props()), 'textarea')[0].props.value as string; find(shown(props()), 'button')[0].props.onClick!(); await flush();
    expect([record.mock.calls, text === coachPrompt(FULL, druid, NOW, { ...CTX, guild: false })]).toEqual([[[entryOf(FULL, druid, { ...CTX, guild: false })]], true]); // W1
    for (const failing of [() => Promise.reject(new Error('denied')), () => { throw new Error('none'); }, null]) { // W2: rejected, throwing, no clipboard API
      vi.stubGlobal('navigator', {}); if (failing) copy.mockImplementationOnce(failing); find(shown({ ...props(), copy: failing ? copy : undefined }), 'button')[0].props.onClick!(); await flush(); vi.unstubAllGlobals(); }
    expect([record.mock.calls.length, markup(props()).includes(FAILED)]).toEqual([1, true]);
    record.mockImplementationOnce(() => Promise.reject(new Error('disk'))); find(shown(props()), 'button')[0].props.onClick!(); await flush(); await flush(); // W4
    expect([record.mock.calls.length, markup(props()).includes(`<p role="status">${COPIED}</p>${NOTICE}`)]).toEqual([2, true]);
    let late = () => undefined as void; copy.mockImplementationOnce(() => new Promise((_, reject) => { late = () => reject(new Error('late')); })); find(shown(props()), 'button')[0].props.onClick!();
    expect([markup(props()).includes('couldn\'t record'), record.mock.calls.length]).toEqual([false, 2]); late(); await flush(); // cleared by the next click, never retried; the order chain is shared, so settle it
  });
  it('W1/W5/W6/U10: records chain in click order, each appending the entry it was given as is, and the log is read again after each settles; a failed re-read drops the list; a late older read never wins', async () => {
    vi.stubGlobal('window', { addEventListener: () => undefined, removeEventListener: () => undefined });
    const page = () => { hooks.at = 0; return TodayPage({ packages: null }) as ReactElement<Props & { onRetry: () => void }>; };
    let release = () => undefined as void, logView: () => Promise<unknown> = () => Promise.resolve(OK);
    const appends = [() => new Promise((_, reject) => { release = () => reject(new Error('disk')); }), () => Promise.resolve({ logged: true })];
    request.mockImplementation((action: string) => action === 'coach_shared_log_append' ? appends.shift()!() : action === 'coach_shared_log_view' ? logView() : Promise.resolve(null));
    const logCalls = () => request.mock.calls.filter(([action]) => String(action).startsWith('coach_shared_log'));
    page(); const unmount = hooks.effects[0](); await flush();
    expect([page().props.log, logCalls()]).toEqual([{ view: OK, error: null }, [['coach_shared_log_view']]]);
    const [one, two] = [entryOf(FULL, shaman), entryOf(FULL, druid, { ...CTX, guild: false })], first = page().props.record!(one), second = page().props.record!(two); await flush();
    expect(logCalls().length).toBe(2); // the second waits for the first
    logView = () => Promise.resolve({ ...OK, entries: [REC] }); release();
    await expect(first).rejects.toThrow('disk'); await second; await flush();
    expect(logCalls()).toEqual([['coach_shared_log_view'], ['coach_shared_log_append', one], ['coach_shared_log_view'],
      ['coach_shared_log_append', two], ['coach_shared_log_view']]);
    expect(page().props.log).toEqual({ view: { ...OK, entries: [REC] }, error: null });
    logView = () => Promise.reject(new Error('')); page().props.onRetry(); await flush(); const dropped = page().props.log;
    const reads: ((answer: unknown) => void)[] = []; logView = () => new Promise((resolve, reject) => reads.push(a => a instanceof Error ? reject(a) : resolve(a)));
    page().props.onRetry(); page().props.onRetry(); reads[1](OK); await flush(); reads[0](new Error('late')); await flush(); const kept = page().props.log; // a late older read never wins
    page().props.onRetry(); page().props.onRetry(); reads[3](new Error('new')); await flush(); reads[2]({ ...OK, entries: [REC] }); await flush();
    expect([dropped, kept, page().props.log]).toEqual([{ view: null, error: NO_DETAILS }, { view: OK, error: null }, { view: null, error: 'new' }]);
    let views = 0; const holds: (() => void)[] = []; logView = () => Promise.resolve({ ...OK, skipped: views++ }); appends.push(...[3, 4].map(() => () => new Promise(resolve => holds.push(() => resolve({ logged: true }))))); // W5/W6 across a remount
    const third = page().props.record!(entryOf(FULL, shaman, { ...CTX, guild: true })); unmount(); hooks.state = []; hooks.ref = null; hooks.effects = []; page(); hooks.effects[0](); const fourth = page().props.record!(entryOf(FULL, druid)); await flush();
    const waiting = holds.length; holds[0](); await flush(); const between = page().props.log; holds[1](); await third; await fourth; await flush(); // the open page reads the log again after the record from before the remount
    expect([waiting, between, logCalls().slice(-5).map(([action, entry]) => entry?.character ?? action), page().props.log]).toEqual([1, { view: { ...OK, skipped: 1 }, error: null },
      ['coach_shared_log_view', 'Testa Shaman', 'coach_shared_log_view', 'Testo Druid', 'coach_shared_log_view'], { view: { ...OK, skipped: 2 }, error: null }]); vi.unstubAllGlobals();
  });
  it('W4-W6: records keep click order when a later copy settles first, and an earlier record failure never re-shows the notice after a newer click', async () => {
    const record = vi.fn((_entry: SharedEntry) => Promise.resolve() as Promise<unknown>), props = () => ({ view: FULL, record, log: { view: OK, error: null } }), click = () => find(shown(props()), 'button')[0].props.onClick!();
    for (const remount of [false, true]) { const answers: (() => void)[] = []; hooks.state = []; record.mockClear(); copy.mockImplementation(() => new Promise<void>(resolve => answers.push(resolve))); click(); if (remount) hooks.state = []; find(shown(props()), 'select')[0].props.onChange!({ target: { value: '1' } }); click();
      answers[1](); await flush(); const early = [...record.mock.calls]; answers[0](); await flush(); expect([early, record.mock.calls]).toEqual([[], [[entryOf(FULL, shaman)], [entryOf(FULL, druid)]]]); } // W6: the second click's copy settled first, also with a fresh TodayView (leaving Today and coming back) between the clicks
    let fail = () => undefined as void; copy.mockReset().mockResolvedValue(undefined); record.mockImplementationOnce(() => new Promise((_, reject) => { fail = () => reject(new Error('disk')); }));
    click(); await flush(); click(); await flush(); const waiting = record.mock.calls.length; fail(); await flush(); // W4/W5: the first record fails after the second click
    expect([waiting, record.mock.calls.length, markup(props()).includes("couldn't record"), markup(props()).includes(COPIED)]).toEqual([3, 4, false, true]);
  });
  it('W6/C2: a card Copy prompt after a page Copy whose copy is still pending records after it, in click order', async () => {
    const record = vi.fn((_entry: SharedEntry) => Promise.resolve() as Promise<unknown>), props = () => ({ view: FULL, record }), answers: (() => void)[] = [];
    copy.mockImplementation(() => new Promise<void>(resolve => answers.push(resolve))); find(shown(props()), 'button')[0].props.onClick!();
    find(shown(props()), 'select')[0].props.onChange!({ target: { value: '1' } }); const page = shown(props()); // hooks.at now follows TodayView's slots
    const chat = find(page, CoachTodayChat)[0] as unknown as ReactElement<Parameters<typeof CoachTodayChat>[0]>;
    (CoachTodayChat(chat.props) as ReactElement<{ children: ReactElement<{ onCopyPrompt: () => void }>[] }>).props.children[0].props.onCopyPrompt(); // the card, first in the fragment
    answers[1](); await flush(); const early = [...record.mock.calls]; answers[0](); await flush();
    expect([copy.mock.calls.length, early, record.mock.calls]).toEqual([2, [], [[entryOf(FULL, shaman)], [sharedEntryFromTurn(chat.props.turn)]]]);
    expect(chat.props.turn.pack.character).toBe('Testo Druid');
  });
  it('P1: builds one diagnosed PreparedTurn per render (the plain turn, then with findings), shows and copies its copy_text byte for byte as coachPrompt, and records its entry (no context, guild on and off, failed reads, trimmed)', async () => {
    const huge = view([{ ...shaman, professions: Array.from({ length: 900 }, (_, i) => ({ name: `Testcraft ${i}`, skill: 1, max: 300 })) }]), spy = vi.mocked(prepareTodayTurn);
    const record = vi.fn((_entry: SharedEntry) => Promise.resolve() as Promise<unknown>);
    const cases: [SkillsView, Context | undefined, boolean][] = [[FULL, undefined, true], [FULL, CTX, true], [FULL, CTX, false], [FULL, DOWN, true], [FULL, DOWN, false], [huge, DOWN, true]];
    for (const [v, context, on] of cases) {
      hooks.state = []; record.mockClear(); copy.mockReset().mockResolvedValue(undefined); if (!on) find(shown({ view: v, context }), 'input')[0].props.onChange!({});
      spy.mockClear(); const page = shown({ view: v, context, record }), calls = spy.mock.calls.map(call => [...call]), turn = spy.mock.results[0]?.value;
      const full = context && { ...context, guild: on }, text = coachPrompt(v, v.characters[0], NOW, full);
      find(page, 'button').find(button => button.props.children === 'Copy coach prompt')!.props.onClick!(); await flush();
      expect([calls, turn?.copy_text, find(page, 'textarea')[0].props.value, copy.mock.calls, record.mock.calls, text.includes(LEFT_OUT)])
        .toEqual([[[v, v.characters[0], NOW, full], [v, v.characters[0], NOW, full, diagnoseCoachPack(turn!.pack, v, v.characters[0], NOW, full)]], text, text, [[text]], [[sharedEntryFromTurn(turn!)]], v === huge]);
      expect(spy.mock.results[1].value.copy_text).toBe(text); // the diagnosed turn the page shows: plain turn 0, then turn 1 with its findings
      expect(record.mock.calls[0][0]).toEqual(entryOf(v, v.characters[0], full));
    }
    spy.mockClear(); for (const [v, error] of [[null, ''], [null, 'x'], [view([]), ''], [view([], { found: false }), '']] as const) shown({ view: v, error, context: CTX });
    expect(spy).not.toHaveBeenCalled(); // no characters, no turn: nothing to show, copy or record
  });
  it('P2: the recorded entry is the turn captured at click time; switching the character or the guild data before the copy settles changes nothing', async () => {
    const record = vi.fn((_entry: SharedEntry) => Promise.resolve() as Promise<unknown>), props = () => ({ view: FULL, context: CTX, record, log: { view: OK, error: null } });
    const clicked = { ...CTX, guild: true };
    for (const change of ['character', 'guild', 'both'] as const) {
      hooks.state = []; record.mockClear(); let settle = () => undefined as void; copy.mockReset().mockImplementation(() => new Promise<void>(resolve => { settle = resolve; }));
      find(shown(props()), 'button')[0].props.onClick!();
      if (change !== 'guild') find(shown(props()), 'select')[0].props.onChange!({ target: { value: '1' } });
      if (change !== 'character') find(shown(props()), 'input')[0].props.onChange!({});
      const later = find(shown(props()), 'textarea')[0].props.value; settle(); await flush();
      expect([copy.mock.calls, record.mock.calls, later === coachPrompt(FULL, shaman, NOW, clicked)]).toEqual([[[coachPrompt(FULL, shaman, NOW, clicked)]], [[entryOf(FULL, shaman, clicked)]], false]);
    }
  });
});
describe('sources, nav and style', () => {
  it('the new sources write nothing but the one clipboard call, read only the four views, set no timer and hold no colour literal', () => {
    const banned = /CVar|Config\.wtf|WTF|SavedVariables|AddOns|localStorage|sessionStorage|cookie|fetch\(|XMLHttpRequest|WebSocket|invoke|request\(|setTimeout|setInterval/i;
    expect(promptSource).not.toMatch(new RegExp(`${banned.source}|sign.?in|token|#[0-9a-f]{3,8}\\b|\\b(rgba?|hsla?)\\(`, 'i'));
    // C10: Today and the context builder carry the field name "addons", so the game folder AddOns is matched with its case there.
    // K2: Today may import the log modules, and sharedLog may call request only with the two log actions.
    const logCalls = sharedSource.replace(/request<[^>]*>\('coach_shared_log_(append|view)'/g, '');
    // S3: Today may name the sign-in block only in its import, the optional prop and its one placement, plus the signed-in subtitle; each exactly once.
    const page = ["import CoachSignin from './CoachSignin.tsx';", 'signin?: ReactNode', ', signin }', '{signin}', 'signin={<CoachSignin onStatus={setSignedIn} />}', 'with your ChatGPT sign-in,']
      .reduce((rest, part) => rest.split(part).length === 2 ? rest.replace(part, '') : `${rest} sign-in part not found once`, pageSource);
    for (const source of [page, contextSource, logCalls, sharedViewSource]) expect([source.match(new RegExp(`${banned.source.replace('AddOns|', '')}|_tick|tickSharing|refreshSharing|useGuildSharing|sign.?in|token|#[0-9a-f]{3,8}\\b|\\b(rgba?|hsla?)\\(`, 'i')), source.match(/AddOns|Interface\\/)]).toEqual([null, null]);
    expect(pageSource.match(/clipboard|writeText/g)).toEqual(['clipboard', 'writeText']);
    expect([...new Set(pageSource.match(/\bload[A-Z]\w*/g))]).toEqual(['loadSkills', 'loadCooldowns', 'loadRaidReadiness', 'loadSharing', 'loadSharedLog']);
    // The shared entry comes from the compiled turn, never by reading headings back out of the copied text; sharedEntry stays for its own tests.
    expect([pageSource.match(/\bsharedEntry\w*|\bprepare\w*TodayTurn\(|from '\.\/coach(Pack|PreDiagnosis)[^']*'/g), typeof sharedEntry]).toEqual([['sharedEntryFromTurn', "from './coachPack'",
      "from './coachPreDiagnosis'", 'prepareDiagnosedTodayTurn(', 'sharedEntryFromTurn'], 'function']);
    expect(pageSource).not.toMatch(/dangerouslySetInnerHTML|innerHTML/); // the local findings are plain React text
    expect([pageSource.match(/from '\.\/[sS]haredLog\.tsx?'/g), sharedSource.match(/request\b/g)?.length, (sharedSource + sharedViewSource).match(/clipboard|writeText/)])
      .toEqual([["from './sharedLog.ts'", "from './SharedLog.tsx'"], 3, null]);
  });
  it('every relative import finds the same file on a case-insensitive Windows disk, where ./SharedLog would load sharedLog.ts', () => {
    const files: string[] = readdirSync(new URL('./', import.meta.url)), exts = ['', '.mjs', '.js', '.mts', '.ts', '.jsx', '.tsx', '.json'];
    const find = (spec: string, same: (a: string, b: string) => boolean) => exts.map(ext => files.find(f => same(f, spec + ext))).find(Boolean);
    const specs: string[] = files.filter(f => /\.tsx?$/.test(f)).flatMap(f => [...readFileSync(new URL(`./${f}`, import.meta.url), 'utf8').matchAll(/from '\.\/([^'/?]+)/g)].map(m => m[1]));
    expect(specs).toContain('SharedLog.tsx');
    expect(specs.filter(spec => find(spec, (a, b) => a === b) !== find(spec, (a, b) => a.toLowerCase() === b.toLowerCase()))).toEqual([]);
  });
  it('App adds Today directly before Alt roster and its route before the welcome check, leaving the Page line', () => {
    // A Windows checkout may turn App.tsx into CRLF, so the two-line nav pin reads it with line endings made LF.
    for (const raw of [appSource, appSource.replace(/\r?\n/g, '\r\n')]) {
      const source = raw.replace(/\r\n/g, '\n'), at = (line: string) => source.indexOf(line);
      const nav = "<button className={page === 'today' ? 'active' : ''} onClick={() => setPage('today')}><span>◷</span> Today</button>\n        <button className={page === 'roster' ?";
      for (const line of ["type Page = 'updates' | 'collection' | 'settings' | 'features' | 'professions' | 'raid';", "import TodayPage from './TodayPage';"]) expect(source).toContain(line);
      expect(at('</span> Guild</button>')).toBeGreaterThan(-1);
      expect(at(nav)).toBeGreaterThan(at('</span> Guild</button>'));
      expect([at(": page === 'roster' ? <RosterPage />"), at(": page === 'today' ? <TodayPage packages={data?.game ? data.packages : null} />"), at(': !data?.game ? <section className="welcome">')]
        .every((n, i, all) => n > -1 && (i === 0 || n > all[i - 1]))).toBe(true);
    }
  });
  it('K3: styles only the picker, the prompt box, the guild checkbox and the shared log list, with tokens and a visible focus', () => {
    const css: string = readFileSync(new URL('./style.css', import.meta.url), 'utf8'), rules = (source: string) => source.split(/\r?\n/).filter(line => line.includes('.today'));
    expect(rules(css)).toEqual(['.today select{background:var(--field);border:1px solid var(--border);border-radius:var(--radius-md);color:var(--text);padding:var(--space-2)}'
      + '.today select:focus-visible{outline:2px solid var(--gold)}.today textarea{min-height:calc(var(--space-7) * 5)}', '.today .checkbox{margin:var(--space-3) 0}',
      '.today .shared-log{margin-top:var(--space-6)}.today .shared-log ul{list-style:none;margin:var(--space-3) 0;padding:0}.today .shared-log li{margin-bottom:var(--space-3)}.today .shared-log small{display:block}']);
    expect(rules(css.replace(/\r?\n/g, '\r\n'))).toEqual(rules(css));
    expect(rules(css).join('')).not.toMatch(/#[0-9a-f]{3,8}\b|\b(rgba?|hsla?)\(|outline:none/i);
  });
});
