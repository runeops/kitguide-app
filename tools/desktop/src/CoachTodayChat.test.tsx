import { beforeEach, expect, it, vi } from 'vitest';
import { isValidElement, type ReactElement, type ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
const request = vi.hoisted(() => vi.fn()); // nothing on this card may reach the shell
vi.mock('./api', () => ({ request }));
// No DOM here, so the hooks run on a stand-in as in todayPage.test.tsx: state slots in call order, effects kept to run by hand.
const hooks = vi.hoisted(() => ({ state: [] as unknown[], at: 0, effects: [] as (() => () => void)[] }));
vi.mock('react', async real => ({ ...(await real<object>()), useEffect: (fn: () => () => void) => { hooks.effects.push(fn); },
  useState: (init: unknown) => { const i = hooks.at++; if (!(i in hooks.state)) hooks.state[i] = init;
    return [hooks.state[i], (next: unknown) => { hooks.state[i] = typeof next === 'function' ? (next as (old: unknown) => unknown)(hooks.state[i]) : next; }]; } }));
import CoachTodayChat, { inCopyOrder } from './CoachTodayChat.tsx';
import CoachChatCard, { type CoachChatCardProps } from './CoachChatCard.tsx';
import source from './CoachTodayChat.tsx?raw';
import { prepareDiagnosedTodayTurn } from './coachPreDiagnosis';
import { sharedEntryFromTurn, type PreparedTurn } from './coachPack';
import type { SkillsCharacter, SkillsView } from './skills';
import type { SharedEntry } from './sharedLog.ts';

const ghost: SkillsCharacter = { display_name: 'Testi Ghost', updated: null, professions: null, history: null };
const druid: SkillsCharacter = { display_name: 'Testo Druid', updated: 1796500000, professions: [{ name: 'Tailoring', skill: 150, max: null }], history: null };
const VIEW: SkillsView = { found: true, name: 'profession-skills.json', generated_at: '2026-12-07T15:00:00Z', characters: [ghost, druid], error: '' };
const at = (who: SkillsCharacter) => prepareDiagnosedTodayTurn(VIEW, who, Date.parse('2026-12-07T18:00:00Z'));
const [A, B] = [at(ghost), at(druid)];
const copy = vi.fn(), record = vi.fn((_entry: SharedEntry) => Promise.resolve() as Promise<unknown>);
type Props = { turn: PreparedTurn; copy?: (text: string) => Promise<unknown>; record?: (entry: SharedEntry) => Promise<unknown> };
const walk = (node: ReactNode): ReactElement[] => Array.isArray(node) ? node.flatMap(walk)
  : isValidElement<{ children?: ReactNode }>(node) ? [node, ...walk(node.props.children)] : [];
const card = (turn: PreparedTurn, props: Partial<Props> = {}) => { hooks.at = 0;
  return walk(CoachTodayChat({ turn, copy, record, ...props })).find(el => el.type === CoachChatCard)!.props as CoachChatCardProps; };
const html = (turn: PreparedTurn, props: Partial<Props> = {}) => { hooks.at = 0; return renderToStaticMarkup(<CoachTodayChat turn={turn} copy={copy} record={record} {...props} />).replace(/&#x27;/g, "'"); };
const flush = () => new Promise(resolve => setTimeout(resolve, 0));
const [FAILED, UNRECORDED] = ["Couldn't copy the prompt. Select the text above and copy it.", "Copied, but Kitguide couldn't record it in What Kitguide shared."];
beforeEach(() => { request.mockReset(); copy.mockReset().mockResolvedValue(undefined); record.mockClear(); hooks.state = []; hooks.at = 0; hooks.effects = []; });

it('renders the card for the turn with canSend false: Ask coach disabled, the unavailable notice, Copy prompt primary; send handlers reach nothing', async () => {
  const props = card(A);
  expect([props.canSend, props.state.turn, props.result, A.pack.pre_diagnosis.length > 0]).toEqual([false, A, null, true]);
  expect(html(A)).toContain('<p><button type="button" class="primary" disabled="">Ask coach</button></p><p class="notice" role="status">In-app chat isn\'t available right now. '
    + 'Use Copy prompt to ask ChatGPT yourself with the same pack.</p><p><button type="button" class="primary">Copy prompt</button><button type="button">Show local findings</button></p>');
  props.onSend(); props.onConfirmRepeat(); props.onFollowUp('What next?'); await flush();
  expect([card(A).result, request.mock.calls, copy.mock.calls, record.mock.calls]).toEqual([null, [], [], []]);
});

it('Copy prompt copies the turn\'s own copy_text and records its entry only after the copy succeeds', async () => {
  let settle = () => undefined as void; copy.mockImplementation(() => new Promise<void>(resolve => { settle = resolve; }));
  card(A).onCopyPrompt(); await flush();
  expect([copy.mock.calls, record.mock.calls, card(A).result?.status, card(A).result?.copy_text]).toEqual([[[A.copy_text]], [], 'copy_prompt', A.copy_text]);
  settle(); await flush();
  expect([record.mock.calls, html(A).includes(FAILED)]).toEqual([[[sharedEntryFromTurn(A)]], false]);
  copy.mockResolvedValue(undefined); record.mockImplementationOnce(() => Promise.reject(new Error('disk'))); card(A).onCopyPrompt(); await flush(); await flush();
  expect([record.mock.calls.length, html(A).includes(`<p class="notice" role="status">${UNRECORDED}</p>`)]).toEqual([2, true]);
});

it('a rejected, throwing or missing clipboard records nothing and says the copy failed', async () => {
  vi.stubGlobal('navigator', {});
  for (const failing of [() => Promise.reject(new Error('denied')), () => { throw new Error('none'); }, null]) {
    hooks.state = []; copy.mockReset(); if (failing) copy.mockImplementation(failing);
    expect(() => card(A, { copy: failing ? copy : undefined }).onCopyPrompt()).not.toThrow(); await flush();
    expect([record.mock.calls, html(A, { copy: failing ? copy : undefined }).includes(`<p class="notice" role="status">${FAILED}</p>`)]).toEqual([[], true]);
  }
  vi.stubGlobal('navigator', { clipboard: { writeText: copy.mockReset().mockResolvedValue(undefined) } });
  hooks.state = []; card(A, { copy: undefined }).onCopyPrompt(); await flush();
  expect([copy.mock.calls, record.mock.calls]).toEqual([[[A.copy_text]], [[sharedEntryFromTurn(A)]]]); vi.unstubAllGlobals();
});

it('Show local findings shows the turn\'s findings as text, without a send', async () => {
  card(A).onLocalFindings(); await flush();
  const result = card(A).result!, page = html(A);
  expect([result.status, result.findings.map(item => item.summary), request.mock.calls]).toEqual(['local_findings', A.pack.pre_diagnosis.map(item => item.summary), []]);
  for (const item of A.pack.pre_diagnosis) expect(page).toContain(item.summary);
});

it('a turn change resets the card, also back to the first turn; a late result for another turn or after unmount is dropped', async () => {
  card(A).onLocalFindings(); await flush();
  expect(card(at(ghost)).result?.status).toBe('local_findings'); // the same pack rebuilt on a re-render keeps its card
  expect([card(B).result, card(B).state.turn, card(A).result]).toEqual([null, B, null]);
  card(A).onLocalFindings(); card(B); await flush(); // settles after the switch
  expect([card(B).result, card(A).result]).toEqual([null, null]);
  card(A); const stop = hooks.effects[hooks.effects.length - 1](); stop(); card(A).onLocalFindings(); await flush();
  expect(card(A).result).toBeNull();
  expect(request).not.toHaveBeenCalled();
});

it('a finding that copy_text leaves out (the skills file just past 24 hours on a focus reread) resets the card; a later re-render of that turn keeps it', async () => {
  const day = Date.parse('2026-12-08T15:00:00Z'), [fresh, stale, again] = [0, 1000, 2000].map(ms => prepareDiagnosedTodayTurn(VIEW, druid, day + ms));
  const stales = (turn: PreparedTurn) => turn.pack.pre_diagnosis.some(item => item.id === 'skills-stale');
  expect([fresh.pack.pack_id === stale.pack.pack_id, stales(fresh), stales(stale), stale.pack.built_at === again.pack.built_at]).toEqual([true, false, true, false]);
  card(fresh).onLocalFindings(); await flush();
  expect([card(fresh).result?.status, card(stale).result, card(stale).state.turn]).toEqual(['local_findings', null, stale]);
  card(stale).onLocalFindings(); await flush();
  expect(card(again).result?.findings.map(item => item.id)).toEqual(stale.pack.pre_diagnosis.map(item => item.id));
});

it('a card copy that settles first still records after an earlier click whose copy is pending, on the page\'s one chain', async () => {
  let settle = () => undefined as void; inCopyOrder(new Promise<void>(resolve => { settle = resolve; }), () => record(sharedEntryFromTurn(B))); // the page's earlier click
  card(A).onCopyPrompt(); await flush(); const early = [...record.mock.calls]; settle(); await flush();
  expect([early, record.mock.calls]).toEqual([[], [[sharedEntryFromTurn(B)], [sharedEntryFromTurn(A)]]]);
});

it('only the latest click\'s failure shows: an earlier copy or record that fails after a later click has started shows nothing', async () => {
  const answers: [() => void, (e: Error) => void][] = []; copy.mockImplementation(() => new Promise<void>((ok, no) => { answers.push([ok, no]); }));
  card(A).onCopyPrompt(); card(A).onCopyPrompt(); answers[1][0](); await flush(); answers[0][1](new Error('late')); await flush(); await flush();
  let fail = (_e: Error) => undefined as void; record.mockImplementationOnce(() => new Promise((_ok, no) => { fail = no; })); copy.mockReset().mockResolvedValue(undefined);
  card(A).onCopyPrompt(); await flush(); card(A).onCopyPrompt(); fail(new Error('disk')); await flush(); await flush();
  expect([html(A).includes(FAILED), html(A).includes(UNRECORDED), record.mock.calls.length]).toEqual([false, false, 3]);
});

it('source: no transport, IPC, network, timer, storage or raw HTML; the card is mounted with canSend false', () => {
  expect(source).not.toMatch(/coachChatSend|\.\/api|request\(|invoke|fetch|XMLHttpRequest|WebSocket|setTimeout|setInterval|localStorage|sessionStorage|innerHTML|useRef/);
  expect([source.match(/canSend=\{[^}]*\}/g), source.match(/<CoachChatCard\b/g)?.length]).toEqual([['canSend={false}'], 1]);
});
