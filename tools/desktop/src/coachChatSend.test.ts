import { beforeEach, expect, it, vi } from 'vitest';
const request = vi.hoisted(() => vi.fn());
vi.mock('./api', () => ({ request }));
import { coachChatSend } from './coachChatSend';
import source from './coachChatSend.ts?raw';
import { createCoachCard, runCoachTurn, type CoachTransport } from './coachTurnController';
import { prepareTodayTurn, type ChatRequest } from './coachPack';

const ASK: ChatRequest = Object.freeze({ instructions: 'Rules: cite facts.', first_input: 'Brief ü 漢字 🙂\n\nAsk: what next?' });
const typed: CoachTransport = coachChatSend; // the ladder's transport type
beforeEach(() => { request.mockReset(); });

it('sends exactly one coach_chat_send with only the two strings and resolves the shell reply unchanged, success or failure', async () => {
  for (const reply of [{ ok: true, text: 'Answer [S1]', answer: 'Answer [S1]', model: 'm' }, { ok: false, code: 'quota', error: 'Your usage limit is reached.' }]) {
    request.mockReset().mockResolvedValue(reply);
    const extra = { ...ASK, model: 'not-sent', previous_response_id: 'x' } as unknown as ChatRequest;
    await expect(typed(extra)).resolves.toBe(reply);
    expect(request.mock.calls).toEqual([['coach_chat_send', { instructions: ASK.instructions, first_input: ASK.first_input }]]);
    expect(Object.keys(request.mock.calls[0][1])).toEqual(['instructions', 'first_input']);
  }
});

it('a rejection propagates as is, once, with no retry, and the ladder maps it to its fixed fallback', async () => {
  const refused = Object.assign(new Error('raw shell text'), { code: 'quota' });
  request.mockRejectedValue(refused);
  await expect(coachChatSend(ASK)).rejects.toBe(refused);
  expect(request).toHaveBeenCalledTimes(1);
  const turn = prepareTodayTurn({ found: true, name: 'profession-skills.json', generated_at: '2026-12-07T15:00:00Z', error: '',
    characters: [{ display_name: 'Testa Shaman', updated: 1796600000, professions: null, history: null }] }, { display_name: 'Testa Shaman', updated: 1796600000, professions: null, history: null }, Date.parse('2026-12-07T18:00:00Z'));
  request.mockClear();
  const result = await runCoachTurn(createCoachCard(turn), { kind: 'send' }, coachChatSend);
  expect([result.status, result.reason, result.message.includes('raw shell text'), request.mock.calls]).toEqual(['copy_prompt', 'quota', false,
    [['coach_chat_send', { instructions: turn.chat_request.instructions, first_input: turn.chat_request.first_input }]]]);
});

it('the source only forwards through api.ts request: no catch, retry, model, network, timer or other import', () => {
  expect(source.match(/from '[^']*'/g)).toEqual(["from './api'", "from './coachPack'"]);
  expect(source.match(/request\b/g)).toEqual(['request', 'request']); // the import and the one call
  expect(source).not.toMatch(/catch|retry|model|fetch|XMLHttpRequest|WebSocket|invoke|setTimeout|setInterval|localStorage|\.then\(/i);
});
