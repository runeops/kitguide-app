import { describe, expect, it, vi } from 'vitest';
const request = vi.hoisted(() => vi.fn());
vi.mock('./api', () => ({ request })); // cooldowns.ts imports it; the controller must never call it
import { MAX_FOLLOW_UPS, createCoachCard, runCoachTurn, type CoachAction, type CoachCardState, type CoachTransport, type CoachTurnResult } from './coachTurnController';
import { chatRequestForTurn, sharedEntryFromTurn, type PreparedTurn } from './coachPack';
import { formatFindings, prepareDiagnosedTodayTurn } from './coachPreDiagnosis';
import { verifyCoachCitations } from './coachCitations';
import type { SkillsCharacter, SkillsView } from './skills';
import source from './coachTurnController.ts?raw';
import self from './coachTurnController.test.ts?raw';

// Synthetic names and times only. The ghost's turn has two findings; the shaman's turn is a second, different pack.
const NOW = Date.parse('2026-12-07T18:00:00Z'), SEC = Math.floor(NOW / 1000);
const shaman: SkillsCharacter = { display_name: 'Testa Shaman', updated: SEC - 600, professions: [{ name: 'Leatherworking', skill: 200, max: 300 }], history: null };
const ghost: SkillsCharacter = { display_name: 'Testi Ghøst', updated: null, professions: null, history: null };
const VIEW: SkillsView = { found: true, name: 'profession-skills.json', generated_at: '2026-12-07T17:00:00Z', characters: [shaman, ghost], error: '' };
const TURN = prepareDiagnosedTodayTurn(VIEW, ghost, NOW), OTHER = prepareDiagnosedTodayTurn(VIEW, shaman, NOW);
const ANSWER = 'Save once in game so the time is known [S1]. Also check [C9].';
const SEND: CoachAction = { kind: 'send' }, FOLLOW: CoachAction = { kind: 'follow_up', question: 'And then?' };
const OFFER = /Copy prompt[^.]*\.$/;
const PATH = 'CANARY_PATH_TEXT D:\\Waypoint\\inbox\\skills.json', ACCOUNT = 'CANARY_ACCOUNT_ID 12345678#1';

const counting = (reply: () => unknown) => vi.fn(async () => reply());
const ok = () => counting(() => ({ ok: true, text: ANSWER }));
const allFrozen = (value: unknown): boolean => value === null || typeof value !== 'object' || (Object.isFrozen(value) && Object.values(value).every(allFrozen));
const run = (card: CoachCardState, action: unknown, transport?: unknown) => runCoachTurn(card, action as CoachAction, transport as CoachTransport);
// The result without the card state (whose turn holds the prepared text): what the player is told.
const told = (result: CoachTurnResult) => JSON.stringify({ ...result, state: null });
const message = async (reply: () => unknown) => (await run(createCoachCard(TURN), SEND, counting(reply))).message;
async function sent(turn: PreparedTurn = TURN): Promise<CoachCardState> {
  return (await run(createCoachCard(turn), SEND, ok())).state;
}
function expectLadder(result: CoachTurnResult, turn: PreparedTurn = TURN) {
  expect(result.copy_text).toBe(turn.copy_text);
  expect([result.pack_id, result.findings, result.findings_text, allFrozen(result)])
    .toEqual([turn.pack.pack_id, turn.pack.pre_diagnosis, formatFindings(turn.pack.pre_diagnosis), true]);
}

describe('createCoachCard', () => {
  it('starts a deeply frozen card with no sends; carried pack ids are copied by own index and deduped', () => {
    expect(MAX_FOLLOW_UPS).toBe(3);
    const card = createCoachCard(TURN);
    expect(card).toEqual({ turn: TURN, follow_ups_used: 0, initial_sent: false, sent_pack_ids: [] });
    expect(card.turn).toBe(TURN);
    const ids = ['sha256:a', 'sha256:a', 7, '', 'sha256:b'] as string[], before = JSON.stringify(ids), carried = createCoachCard(TURN, ids);
    expect([carried.sent_pack_ids, allFrozen(carried), JSON.stringify(ids)]).toEqual([['sha256:a', 'sha256:b'], true, before]);
  });
});

describe('Rung 1: in-app chat', () => {
  it('a send calls the transport once with turn.chat_request and returns the answer, its citations and the shared entry', async () => {
    const transport = ok(), card = createCoachCard(TURN), result = await run(card, SEND, transport);
    expect(transport).toHaveBeenCalledTimes(1);
    expect(transport.mock.calls[0]).toEqual([TURN.chat_request]);
    expect((transport.mock.calls[0] as unknown[])[0]).toBe(TURN.chat_request);
    expect(result).toMatchObject({ status: 'answered', rung: 'in_app_chat', answer: ANSWER, reason: null, follow_ups_left: 3, message: 'In-app chat answered.' });
    expect([result.citations, result.shared]).toEqual([verifyCoachCitations(ANSWER, TURN), sharedEntryFromTurn(TURN)]);
    expect(result.state).toEqual({ turn: TURN, follow_ups_used: 0, initial_sent: true, sent_pack_ids: [TURN.pack.pack_id] });
    expectLadder(result);
    expect([allFrozen(card), card.initial_sent]).toEqual([true, false]); // the given card is never changed
  });
  it('a plain string or { text } is an answer; a typed question on send uses chatRequestForTurn', async () => {
    for (const reply of [ANSWER, { text: ANSWER }]) expect((await run(createCoachCard(TURN), SEND, counting(() => reply))).answer).toBe(ANSWER);
    const transport = ok();
    await run(createCoachCard(TURN), { kind: 'send', question: ' What first?\u2028 ' }, transport);
    expect(transport.mock.calls[0]).toEqual([chatRequestForTurn(TURN, 'What first?')]);
    const blank = ok();
    await run(createCoachCard(TURN), { kind: 'send', question: '  ' }, blank);
    expect((blank.mock.calls[0] as unknown[])[0]).toBe(TURN.chat_request);
  });
});

describe('Rung 2: Copy-Prompt with the same pack', () => {
  const CODES: [string, string][] = [['signed_out', 'signed out'], ['auth', "sign-in wasn't accepted"], ['quota', 'usage limit'], ['network', "couldn't reach ChatGPT"],
    ['timeout', 'took too long'], ['invalid_response', 'incomplete or unreadable'], ['too_large', 'too long for in-app chat'], ['store', "couldn't be read"],
    ['unsupported', 'not available on your plan'], ['cancelled', 'cancelled']];
  it('each Rust chat backend ChatError category and cancelled has its own fixed message ending in the Copy-Prompt offer, after exactly one call', async () => {
    const seen = new Set<string>();
    for (const [code, words] of CODES) {
      const transport = counting(() => ({ ok: false, code })), result = await run(createCoachCard(TURN), SEND, transport);
      expect([code, result.status, result.rung, transport.mock.calls.length, result.answer, result.citations, result.shared]).toEqual([code, 'copy_prompt', 'copy_prompt', 1, null, null, null]);
      expect(result.message).toContain(words);
      expect(result.message).toMatch(OFFER);
      expectLadder(result);
      seen.add(result.message);
    }
    expect(seen.size).toBe(CODES.length);
    expect(await message(() => ({ code: 'quota' }))).toBe(await message(() => ({ ok: false, code: 'quota' })));
  });
  it('aliases map to their category; unknown, missing, non-string and prototype-key codes give the generic message', async () => {
    const quota = await message(() => ({ code: 'quota' })), invalid = await message(() => ({ code: 'invalid_response' }));
    for (const code of ['rate_limited', 'quota_exceeded']) expect(await message(() => ({ code }))).toBe(quota);
    expect(await message(() => ({ code: 'upstream' }))).toBe(invalid);
    const generic = await message(() => ({ ok: false }));
    expect(generic).toMatch(/^In-app chat isn't available right now\./);
    for (const code of ['constructor', '__proto__', 'toString', 'hasOwnProperty', 'QUOTA', 'nope', 429, null, {}]) expect([code, await message(() => ({ ok: false, code }))]).toEqual([code, generic]);
  });
  it('a throw, a rejection, a non-answer or an empty answer is one call, no retry, then Copy-Prompt', async () => {
    const invalid = await message(() => ({ code: 'invalid_response' }));
    const replies: [string, () => unknown][] = [['null', () => null], ['number', () => 5], ['array', () => [ANSWER]], ['empty object', () => ({})], ['ok without text', () => ({ ok: true })],
      ['odd ok', () => ({ ok: 'yes', text: ANSWER })], ['empty', () => ''], ['blank', () => ' \n\t '], ['blank text', () => ({ ok: true, text: '   ' })], ['text not a string', () => ({ text: 5 })]];
    for (const [label, reply] of replies) {
      const transport = counting(reply), result = await run(createCoachCard(TURN), SEND, transport);
      expect([label, result.status, result.message, transport.mock.calls.length]).toEqual([label, 'copy_prompt', invalid, 1]);
      expectLadder(result);
    }
    const generic = await message(() => ({ ok: false }));
    const failing = [vi.fn(async () => { throw new Error(PATH); }), vi.fn(() => { throw new Error(ACCOUNT); }), vi.fn(() => Promise.reject(PATH))];
    for (const transport of failing) {
      const result = await run(createCoachCard(TURN), SEND, transport);
      expect([result.status, result.message, transport.mock.calls.length, result.state.initial_sent, result.state.sent_pack_ids]).toEqual(['copy_prompt', generic, 1, true, [TURN.pack.pack_id]]);
      expectLadder(result);
    }
    expect(await message(() => Promise.reject({ code: 'rate_limited' }))).toBe(await message(() => ({ code: 'quota' })));
  });
  it('a reply carrying a failure signal is never an answer, even with text; { ok: true, text } still is', async () => {
    const said = 'CANARY_REPLY_TEXT Access token expired', auth = await message(() => ({ code: 'auth' })), generic = await message(() => ({ ok: false }));
    const replies: [unknown, string][] = [[{ code: 'auth', text: said }, auth], [{ ok: false, text: said }, generic], [{ error: 'boom', text: said }, generic],
      [{ ok: true, code: 'auth', text: said }, auth], [{ code: undefined, text: said }, generic], [{ error: 'auth', text: said }, generic]];
    for (const [reply, words] of replies) {
      const transport = counting(() => reply), result = await run(createCoachCard(TURN), SEND, transport);
      expect([result.status, result.rung, result.message, result.answer, result.citations, result.shared, transport.mock.calls.length])
        .toEqual(['copy_prompt', 'copy_prompt', words, null, null, null, 1]);
      expect(/CANARY|Access token|boom/.test(told(result))).toBe(false);
      expectLadder(result);
    }
    expect(await run(createCoachCard(TURN), SEND, counting(() => ({ ok: true, text: 'Fine [S1]' })))).toMatchObject({ status: 'answered', answer: 'Fine [S1]' });
  });
  it('signed out, transport unavailable or no transport function: Copy-Prompt with 0 calls, and the pack id is not recorded', async () => {
    const transport = ok(), card = createCoachCard(TURN);
    const cases: [CoachAction, unknown, RegExp][] = [[{ kind: 'send', signedIn: false }, transport, /signed out/], [{ kind: 'send', transportAvailable: false }, transport, /right now/],
      [SEND, undefined, /right now/], [SEND, 'transport', /right now/], [{ kind: 'follow_up', signedIn: false }, transport, /signed out/]];
    for (const [action, given, words] of cases) {
      const result = await run(card, action, given);
      expect([result.status, result.state, result.message]).toEqual(['copy_prompt', card, expect.stringMatching(words)]);
      expectLadder(result);
    }
    expect(transport).not.toHaveBeenCalled();
  });
  it('a direct Copy-Prompt never calls the transport and keeps the card', async () => {
    const transport = ok(), card = await sent(), result = await run(card, { kind: 'copy_prompt' }, transport);
    expect([result.status, result.rung, result.state, transport.mock.calls.length]).toEqual(['copy_prompt', 'copy_prompt', card, 0]);
    expectLadder(result);
  });
  it('messages never hold error text, a code, a question, a path or a name', async () => {
    const replies = [() => { throw new Error(`${PATH} ${ACCOUNT}`); }, () => Promise.reject(new Error(ACCOUNT)), () => ({ ok: false, code: PATH }), () => ({ ok: false, code: 'quota', message: ACCOUNT })];
    for (const reply of replies) {
      const result = await run(createCoachCard(TURN), { kind: 'send', question: PATH }, vi.fn(reply));
      expect([/CANARY|Waypoint|skills\.json|12345678/.test(told(result)), /Testi|Ghøst|quota/.test(result.message)]).toEqual([false, false]);
    }
  });
});

describe('Rung 3: local findings', () => {
  it('always available, never calls the transport, and returns pre_diagnosis with formatFindings of it', async () => {
    const transport = ok();
    for (const card of [createCoachCard(TURN), await sent()]) {
      const result = await run(card, { kind: 'local_findings', signedIn: false }, transport);
      expect([result.status, result.rung, result.state, result.findings.length]).toEqual(['local_findings', 'local_findings', card, 2]);
      expectLadder(result);
    }
    expect(transport).not.toHaveBeenCalled();
  });
});

describe('pack_id repeat warning', () => {
  it('a repeat send is warned with 0 calls unless confirmRepeat is exactly true; another pack and follow-ups are not warned', async () => {
    const card = await sent(), transport = ok();
    for (const confirmRepeat of [undefined, false, 'true', 1]) {
      const result = await run(card, { kind: 'send', confirmRepeat }, transport);
      expect([result.status, result.rung, result.state, result.message]).toEqual(['repeat_warning', null, card, expect.stringMatching(/Nothing has changed since this pack was last sent/)]);
      expectLadder(result);
    }
    expect(transport).not.toHaveBeenCalled();
    const again = await run(card, { kind: 'send', confirmRepeat: true }, transport);
    expect([again.status, again.state.sent_pack_ids, transport.mock.calls.length]).toEqual(['answered', [TURN.pack.pack_id], 1]);
    const other = await run(createCoachCard(OTHER, card.sent_pack_ids), SEND, transport);
    expect([other.status, other.state.sent_pack_ids]).toEqual(['answered', [TURN.pack.pack_id, OTHER.pack.pack_id]]);
    expect((await run(card, FOLLOW, transport)).status).toBe('answered');
  });
  it('a pack id carried from earlier in the session is warned on the first send of a new card', async () => {
    const transport = ok(), result = await run(createCoachCard(TURN, [TURN.pack.pack_id]), SEND, transport);
    expect([result.status, transport.mock.calls.length, result.state.initial_sent]).toEqual(['repeat_warning', 0, false]);
  });
});

describe('bounded card: up to 3 follow-ups', () => {
  it('a follow-up before any send is refused; three follow-ups reach the transport; the fourth is refused with 0 calls', async () => {
    const transport = ok(), fresh = await run(createCoachCard(TURN), FOLLOW, transport);
    expect([fresh.status, fresh.rung, transport.mock.calls.length, fresh.message]).toEqual(['no_initial_send', null, 0, expect.stringMatching(/Send this card/)]);
    expectLadder(fresh);
    let card = await sent();
    const left: number[] = [];
    for (let i = 0; i < MAX_FOLLOW_UPS; i += 1) {
      const result = await run(card, { kind: 'follow_up', question: `Follow ${i}` }, transport);
      expect(transport.mock.calls[i]).toEqual([chatRequestForTurn(TURN, `Follow ${i}`)]);
      [card, left[i]] = [result.state, result.follow_ups_left];
    }
    expect([left, transport.mock.calls.length, card.follow_ups_used]).toEqual([[2, 1, 0], 3, 3]);
    const limit = await run(card, FOLLOW, transport);
    expect([limit.status, limit.rung, limit.state, transport.mock.calls.length, limit.message]).toEqual(['follow_up_limit_reached', null, card, 3, expect.stringMatching(/new card.*copy the prompt.*local findings/i)]);
    expectLadder(limit);
  });
  it('a failed follow-up still uses one, and a failed send still allows follow-ups', async () => {
    const failing = counting(() => ({ ok: false, code: 'network' })), first = await run(createCoachCard(TURN), SEND, failing);
    const follow = await run(first.state, FOLLOW, failing);
    expect([follow.status, follow.state.follow_ups_used, follow.follow_ups_left, failing.mock.calls.length]).toEqual(['copy_prompt', 1, 2, 2]);
  });
});

describe('in flight', () => {
  it('any action on a card awaiting the transport is busy with 0 calls; the mark clears after an answer and after a rejection', async () => {
    for (const settle of ['resolve', 'reject'] as const) {
      let finish: (value: unknown) => void = () => {};
      const transport = vi.fn(async (): Promise<unknown> => (settle === 'resolve' ? { text: ANSWER } : { ok: false, code: 'network' }))
        .mockImplementationOnce(() => new Promise((resolve, reject) => { finish = settle === 'resolve' ? resolve : reject; }));
      const card = createCoachCard(TURN), pending = run(card, SEND, transport);
      for (const kind of ['send', 'follow_up', 'copy_prompt', 'local_findings']) {
        const busy = await run(card, { kind, confirmRepeat: true }, transport);
        expect([kind, busy.status, busy.rung, busy.state, transport.mock.calls.length]).toEqual([kind, 'busy', null, card, 1]);
        expectLadder(busy);
      }
      finish({ text: ANSWER });
      const done = await pending;
      expect(done.status).toBe(settle === 'resolve' ? 'answered' : 'copy_prompt');
      expect((await run(done.state, FOLLOW, transport)).status).toBe(settle === 'resolve' ? 'answered' : 'copy_prompt');
      expect(transport).toHaveBeenCalledTimes(2);
    }
  });
});

describe('defensive reading', () => {
  it('a hole in sent_pack_ids or pre_diagnosis never reads an inherited Array.prototype element', async () => {
    const proto = Array.prototype as unknown as Record<number, unknown>;
    proto[0] = TURN.pack.pack_id;
    try {
      const ids = new Array<string>(2), transport = ok(), result = await run(createCoachCard(TURN, ids), SEND, transport);
      expect([result.status, result.state.sent_pack_ids]).toEqual(['answered', [TURN.pack.pack_id]]);
      const forged = { ...result.state, sent_pack_ids: [, 'sha256:b'] };
      expect((await run(forged as CoachCardState, SEND, transport)).status).toBe('answered');
      proto[0] = { id: 'x', severity: 'warn', summary: 'inherited', fact_ids: ['S1'] };
      const pack = Object.freeze({ ...TURN.pack, pre_diagnosis: Object.freeze(new Array(1)) }), sparse = Object.freeze({ ...TURN, pack }) as PreparedTurn;
      const local = await run(createCoachCard(sparse), { kind: 'local_findings' });
      expect([local.findings, local.findings_text]).toEqual([[], 'Local findings: none.']);
    } finally {
      delete proto[0];
    }
    expect(Object.hasOwn(Array.prototype, 0)).toBe(false);
  });
  it('a turn frozen only on top (a mutable pre_diagnosis, finding, fact list or manifest.facts) is unusable; mutating it later changes nothing', async () => {
    const [first] = TURN.pack.pre_diagnosis, list = [...TURN.pack.pre_diagnosis], finding = { ...first }, facts = [...first.fact_ids], known = [...TURN.pack.manifest.facts];
    const turnWith = (pre_diagnosis: unknown, manifest: unknown = TURN.pack.manifest) =>
      Object.freeze({ ...TURN, pack: Object.freeze({ ...TURN.pack, pre_diagnosis, manifest }) }) as unknown as PreparedTurn;
    const cases: [PreparedTurn, () => void][] = [
      [turnWith(list), () => list.push({ ...first, summary: 'Changed later.' })],
      [turnWith(Object.freeze([finding])), () => { (finding as { summary: string }).summary = 'Changed later.'; }],
      [turnWith(Object.freeze([Object.freeze({ ...first, fact_ids: facts })])), () => facts.push('S9')],
      [turnWith(TURN.pack.pre_diagnosis, Object.freeze({ ...TURN.pack.manifest, facts: known })), () => known.pop()]];
    const transport = ok();
    for (const [turn, mutate] of cases) {
      const card = createCoachCard(turn), before = await run(card, { kind: 'local_findings' });
      mutate();
      for (const result of [before, await run(card, { kind: 'local_findings' }), await run(card, SEND, transport)]) {
        expect([card.turn, result.findings, result.findings_text, result.pack_id, result.copy_text, allFrozen(result)]).toEqual([null, [], 'Local findings: none.', '', '', true]);
      }
    }
    expect([transport.mock.calls.length, (await run(createCoachCard(turnWith(Object.freeze([...TURN.pack.pre_diagnosis]))), SEND, transport)).status]).toEqual([0, 'answered']);
  });
  it('malformed cards, turns, actions and transport results never throw and give a safe frozen result', async () => {
    const boom = { get kind(): never { throw new Error(PATH); } }, transport = ok();
    const thrower = vi.fn(async () => ({ get text(): never { throw new Error(PATH); } }));
    const cards = [undefined, null, 5, 'card', {}, { turn: null }, { turn: { ...TURN } }, { turn: TURN, follow_ups_used: 'x', initial_sent: 'yes', sent_pack_ids: 'x' }];
    const actions = [undefined, null, 'send', {}, { kind: '__proto__' }, { kind: 'toString' }, boom];
    for (const card of cards) for (const action of [SEND, { kind: 'local_findings' }, FOLLOW]) {
      const result = await run(card as unknown as CoachCardState, action, transport);
      expect([result.status === 'answered' || result.status === 'copy_prompt' || result.status === 'local_findings' || result.status === 'no_initial_send', allFrozen(result)]).toEqual([true, true]);
    }
    for (const action of actions) expect([(await run(createCoachCard(TURN), action, transport)).status]).toEqual(['copy_prompt']);
    const forged = await run({ turn: TURN, follow_ups_used: 'x', initial_sent: true } as unknown as CoachCardState, FOLLOW, transport);
    expect(forged.status).toBe('follow_up_limit_reached'); // a counter that cannot be read spends no quota
    for (const bad of [null, { pack: null }, { ...TURN }]) expect(createCoachCard(bad as PreparedTurn).turn).toBe(null);
    const unused = ok(), unusable = await run(createCoachCard({ ...TURN } as PreparedTurn), SEND, unused);
    expect([unusable.status, unusable.copy_text, unusable.pack_id, unusable.findings, unused.mock.calls.length]).toEqual(['copy_prompt', '', '', [], 0]);
    expect((await run(createCoachCard(TURN), SEND, thrower)).status).toBe('copy_prompt');
  });
  it('is deterministic and leaves the turn, card, ids and action unchanged', async () => {
    const ids = ['sha256:z'], action = { kind: 'send', question: 'Why?' }, before = JSON.stringify([TURN, ids, action]);
    const [a, b] = [await run(createCoachCard(TURN, ids), action, ok()), await run(createCoachCard(TURN, ids), action, ok())];
    expect([a, allFrozen(a), JSON.stringify([TURN, ids, action])]).toEqual([b, true, before]);
    expect(request).not.toHaveBeenCalled();
  });
  it('coachTurnController.ts is pure: no network, IPC, clock, page, storage or timer call, and no new dependency', () => {
    expect(source).not.toMatch(/fetch|XMLHttpRequest|WebSocket|invoke\(|Date\.now|new Date\(|\bwindow\b|document|navigator|localStorage|sessionStorage|setTimeout|setInterval|from '\.\/api'/);
    expect([...source.matchAll(/^import .* from '([^']+)';$/gm)].map(m => m[1])).toEqual(['./coachPack', './coachPreDiagnosis', './coachCitations']);
  });
  it('neither file names a dark Rust backend module or the token store (the repo source guards scan every src *.ts file)', () => {
    const dark = /coach_(?:chat|tokens|signin)|Token[S]tore|key[r]ing|auth\.openai\.[c]om/i;
    for (const text of [source, self]) expect(text).not.toMatch(dark);
  });
});
