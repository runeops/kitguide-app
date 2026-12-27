import { request } from './api';
import type { ChatRequest } from './coachPack';

// The renderer side of the shell's coach_chat_send action, shaped as a CoachTransport for runCoachTurn (Ring 1 coach chat).
// One call per ask: exactly the two strings of the ChatRequest, nothing added (the shell chooses the rest). The shell's
// reply (an ok answer or {ok: false, code, error}) resolves unchanged, and a rejection propagates, so the ladder
// maps both to its fixed texts. Dark: nothing calls it yet; in-app send waits for the shared log to accept an in-app route.
export function coachChatSend(chatRequest: ChatRequest): Promise<unknown> {
  return request<unknown>('coach_chat_send', { instructions: chatRequest.instructions, first_input: chatRequest.first_input });
}
