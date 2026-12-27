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
import { chatRequestForTurn, sharedEntryFromTurn, type ChatRequest, type PreparedTurn } from './coachPack';
import { MAX_FOLLOW_UPS, createCoachCard } from './coachTurnController';
import type { SkillsCharacter, SkillsView } from './skills';
import type { SharedEntry } from './sharedLog.ts';

const ghost: SkillsCharacter = { display_name: 'Testi Ghost', updated: null, professions: null, history: null };
const druid: SkillsCharacter = { display_name: 'Testo Druid', updated: 1796500000, professions: [{ name: 'Tailoring', skill: 150, max: null }], history: null };
const VIEW: SkillsView = { found: true, name: 'profession-skills.json', generated_at: '2026-12-07T15:00:00Z', characters: [ghost, druid], error: '' };
const at = (who: SkillsCharacter) => prepareDiagnosedTodayTurn(VIEW, who, Date.parse('2026-12-07T18:00:00Z'));
const [A, B] = [at(ghost), at(druid)];
const copy = vi.fn(), record = vi.fn((_entry: SharedEntry) => Promise.resolve() as Promise<unknown>);
type Props = Parameters<typeof CoachTodayChat>[0];
const walk = (node: ReactNode): ReactElement[] => Array.isArray(node) ? node.flatMap(walk)
  : isValidElement<{ children?: ReactNode }>(node) ? [node, ...walk(node.props.children)] : [];
const card = (turn: PreparedTurn, props: Partial<Props> = {}) => { hooks.at = 0;
  return walk(CoachTodayChat({ turn, copy, record, ...props })).find(el => el.type === CoachChatCard)!.props as CoachChatCardProps; };
const html = (turn: PreparedTurn, props: Partial<Props> = {}) => { hooks.at = 0; return renderToStaticMarkup(<CoachTodayChat turn={turn} copy={copy} record={record} {...props} />).replace(/&#x27;/g, "'"); };
const flush = () => new Promise(resolve => setTimeout(resolve, 0));
const [FAILED, UNRECORDED] = ["Couldn't copy the prompt. Select the text above and copy it.", "Copied, but Kitguide couldn't record it in What Kitguide shared."];
const fact = A.pack.manifest.facts[0].id, NOT_LOGGED = "Couldn't record this in What Kitguide shared, so nothing was sent. Use Copy prompt instead.";
const transport = vi.fn((_chat: ChatRequest) => Promise.resolve(`Train Tailoring next [${fact}].`) as Promise<unknown>), live = { canSend: true, transport };
const IN_APP = [[{ ...sharedEntryFromTurn(A), route: 'in_app' }]], settle = async () => { await flush(); await flush(); };
const later = () => { const d = {} as { done: Promise<unknown>; ok: (v?: unknown) => void }; d.done = new Promise(ok => Object.assign(d, { ok })); return d; };
beforeEach(() => { request.mockReset(); copy.mockReset().mockResolvedValue(undefined); record.mockClear(); transport.mockClear(); hooks.state = []; hooks.at = 0; hooks.effects = []; });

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

it('source: no IPC, network, timer, storage or raw HTML; the only way out is the coachChatSend default transport; the card gets canSend', () => {
  expect(source).not.toMatch(/\.\/api|request\(|invoke|fetch|XMLHttpRequest|WebSocket|setTimeout|setInterval|localStorage|sessionStorage|innerHTML|useRef/);
  expect([source.split('coachChatSend').length, ["import { coachChatSend } from './coachChatSend';", 'transport = coachChatSend }'].every(part => source.includes(part)),
    source.match(/canSend=\{[^}]*\}/g), source.match(/<CoachChatCard\b/g)?.length]).toEqual([4, true, ['canSend={canSend}'], 1]); // the import and the default only
});

it('D-033: signed in, Ask coach records the in_app entry and sends only once that resolves; busy while waiting; the answer and its citations show', async () => {
  const logged = later(); record.mockImplementationOnce(() => logged.done); card(A, live).onSend(); await flush();
  expect([record.mock.calls, transport.mock.calls, card(A, live).busy, html(A, live).includes('This card is still waiting for an answer.')]).toEqual([IN_APP, [], true, true]);
  logged.ok(); await settle(); const done = card(A, live), page = html(A, live);
  expect([transport.mock.calls, done.busy, done.result?.status, done.result?.citations?.validFactIds, request.mock.calls]).toEqual([[[A.chat_request]], false, 'answered', [fact], []]);
  for (const part of [`Train Tailoring next [${fact}].`, `Facts cited: ${fact}`]) expect(page).toContain(part);
});

it('D-033: a missing, throwing or rejecting record sends nothing; the card keeps its pre-send state, offers Copy prompt and says nothing was sent', async () => {
  const quota = () => Promise.reject(Object.assign(new Error('x'), { code: 'quota' }));
  for (const failing of [undefined, () => { throw new Error('disk'); }, quota]) {
    hooks.state = []; const props = { ...live, record: failing as Props['record'] }; card(A, props).onSend(); await settle();
    const after = card(A, props), page = html(A, props);
    expect([transport.mock.calls, request.mock.calls, after.busy, after.result?.status, after.result?.reason, after.state]).toEqual([[], [], false, 'copy_prompt', null, createCoachCard(A)]);
    expect([after.state.initial_sent, after.state.sent_pack_ids, page.includes(`<p class="notice" role="status">${NOT_LOGGED}</p>`)]).toEqual([false, [], true]);
    expect([page.includes('<button type="button" class="primary">Copy prompt</button>'), page.includes('>Ask coach</button>')]).toEqual([true, true]);
  }
});

it('a repeat send warns without a record or a send; Send again anyway records in_app first, then sends', async () => {
  card(A, live).onSend(); await settle(); record.mockClear(); transport.mockClear(); card(A, live).onSend(); await settle();
  expect([card(A, live).result?.status, record.mock.calls, transport.mock.calls]).toEqual(['repeat_warning', [], []]);
  const logged = later(); record.mockImplementationOnce(() => logged.done); card(A, live).onConfirmRepeat(); await flush();
  expect([record.mock.calls, transport.mock.calls]).toEqual([IN_APP, []]); logged.ok(); await settle();
  expect([transport.mock.calls, card(A, live).result?.status]).toEqual([[[A.chat_request]], 'answered']);
});

it('each follow-up records in_app before it sends the question; past MAX_FOLLOW_UPS nothing is recorded or sent', async () => {
  card(A, live).onSend(); await settle();
  for (let i = 1; i <= MAX_FOLLOW_UPS; i += 1) {
    record.mockClear(); transport.mockClear(); const logged = later(); record.mockImplementationOnce(() => logged.done); card(A, live).onFollowUp(`Next ${i}?`); await flush();
    expect([record.mock.calls, transport.mock.calls]).toEqual([IN_APP, []]); logged.ok(); await settle();
    expect([transport.mock.calls, card(A, live).result?.follow_ups_left]).toEqual([[[chatRequestForTurn(A, `Next ${i}?`)]], MAX_FOLLOW_UPS - i]);
  }
  record.mockClear(); transport.mockClear(); card(A, live).onFollowUp('One more?'); await settle();
  expect([card(A, live).result?.status, record.mock.calls, transport.mock.calls]).toEqual(['follow_up_limit_reached', [], []]);
});

it('signed out (canSend false, also by default): Ask coach is disabled and no handler records or sends', async () => {
  for (const props of [{ transport }, { canSend: false, transport }]) {
    const handlers = card(A, props); handlers.onSend(); handlers.onConfirmRepeat(); handlers.onFollowUp('Why?'); await settle();
    expect([handlers.canSend, record.mock.calls, transport.mock.calls, card(A, props).result, html(A, props).includes('disabled="">Ask coach')]).toEqual([false, [], [], null, true]);
  }
});

it('a second click while waiting does nothing; a reset while a send waits drops its result and frees the new card', async () => {
  const logged = later(); record.mockImplementationOnce(() => logged.done); const first = card(A, live); first.onSend(); first.onSend(); await flush();
  expect([card(A, live).busy, card(A, live).result]).toEqual([true, null]); // the second click before a re-render left the first ask alone
  const reread = { ...live, resetKey: [{}] }, fresh = card(A, reread); // a focus reread: same turn, new reads
  expect([record.mock.calls.length, fresh.busy, fresh.result]).toEqual([1, false, null]);
  logged.ok(); await settle(); expect([transport.mock.calls.length, card(A, reread).result, card(A, reread).busy]).toEqual([1, null, false]);
  card(A, reread).onSend(); await settle(); expect([record.mock.calls.length, card(A, reread).result?.status]).toEqual([2, 'answered']);
  const slow = later(); record.mockImplementationOnce(() => slow.done); card(A, reread).onConfirmRepeat(); card(B, live); slow.ok(); await settle();
  expect([card(B, live).result, card(B, live).busy, transport.mock.calls.length]).toEqual([null, false, 3]); // a character change: B's card is untouched
});

it('the default transport is coachChatSend: after the record, the shell gets exactly the two strings and its answer shows', async () => {
  request.mockResolvedValueOnce({ ok: true, text: 'Done.' }); card(A, { canSend: true }).onSend(); await settle();
  expect([record.mock.invocationCallOrder[0] < request.mock.invocationCallOrder[0], request.mock.calls[0][1], card(A, { canSend: true }).result?.answer])
    .toEqual([true, { instructions: A.chat_request.instructions, first_input: A.chat_request.first_input }, 'Done.']);
});

it('a Copy prompt click while an Ask coach log waits never hides that log\'s failure: nothing is sent and not_logged shows', async () => {
  let fail = (_e: Error) => undefined as void; record.mockImplementationOnce(() => new Promise((_ok, no) => { fail = no; }));
  card(A, live).onSend(); await flush(); card(A, live).onCopyPrompt(); await flush(); fail(new Error('disk')); await settle();
  expect([transport.mock.calls, copy.mock.calls, html(A, live).includes(`<p class="notice" role="status">${NOT_LOGGED}</p>`), card(A, live).result?.status, card(A, live).busy])
    .toEqual([[], [[A.copy_text]], true, 'copy_prompt', false]);
  copy.mockRejectedValueOnce(new Error('denied')); card(A, live).onCopyPrompt(); await settle(); // a later copy failure shows beside it, never instead
  expect([FAILED, NOT_LOGGED].map(note => html(A, live).includes(`<p class="notice" role="status">${note}</p>`))).toEqual([true, true]);
  card(A, live).onSend(); await settle(); // the next ask clears it once its own log succeeds
  expect([html(A, live).includes(NOT_LOGGED), transport.mock.calls.length, card(A, live).result?.status]).toEqual([false, 1, 'answered']);
});
