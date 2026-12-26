import { chatRequestForTurn, sharedEntryFromTurn, type ChatRequest, type CoachFinding, type PreparedTurn } from './coachPack';
import { formatFindings } from './coachPreDiagnosis';
import { verifyCoachCitations, type VerifiedCoachReply } from './coachCitations';

// One coach card through the single fallback ladder (Ring 1, Innovations #2 and #4). Dark: nothing calls it yet.
// - Rung 1 in_app_chat: a send or follow-up awaits the injected transport exactly once. No automatic retry, no tool loop.
//   Rung 2 copy_prompt: signed out, no transport, or any failure (thrown, rejected, non-ok, empty or unreadable answer)
//   gives a fixed plain-English reason; copy_text and pack_id are always the prepared turn's own, never rebuilt.
//   Rung 3 local_findings: pack.pre_diagnosis and formatFindings of it, always available, transport never called.
// - Quota sparing: a send of a pack_id already sent needs confirmRepeat === true; a pack_id is recorded when the transport
//   is invoked. A card allows MAX_FOLLOW_UPS follow-ups after an initial send that reached the transport (follow-ups are
//   never repeat-warned). One call is one explicit player action; the caller passes back the latest returned state.
// - While a turn awaits the transport, any action on a card holding that turn is busy (the module's only state is that
//   WeakSet of turns, cleared in finally). Failure codes are the Rust chat backend's ChatError categories plus aliases, looked
//   up in a Map, so a prototype key is an unknown code. Messages are fixed strings: never error text, a code, a path, a
//   name or any input value.
// - Pure apart from awaiting the transport: no network, IPC, clock, page, storage or timer call. Reads are own properties
//   and own array indexes (a hole never reads Array.prototype); a turn is usable only when deeply frozen as prepareTodayTurn
//   returns it. Malformed input never throws; inputs are never changed; every state and result is deeply frozen.
export const MAX_FOLLOW_UPS = 3;
export type CoachCardState = Readonly<{ turn: PreparedTurn | null; follow_ups_used: number; initial_sent: boolean; sent_pack_ids: readonly string[] }>;
export type CoachTransport = (request: ChatRequest) => Promise<unknown>;
export type CoachAction = Readonly<{ kind: 'send' | 'follow_up' | 'copy_prompt' | 'local_findings'; signedIn?: boolean; transportAvailable?: boolean;
  confirmRepeat?: boolean; question?: string }>;
export type CoachTurnStatus = 'answered' | 'copy_prompt' | 'local_findings' | 'repeat_warning' | 'follow_up_limit_reached' | 'no_initial_send' | 'busy';
export type CoachFailure = 'signed_out' | 'auth' | 'quota' | 'network' | 'timeout' | 'invalid_response' | 'too_large' | 'store' | 'unsupported' | 'cancelled' | 'unavailable';
export type CoachTurnResult = Readonly<{ status: CoachTurnStatus; rung: 'in_app_chat' | 'copy_prompt' | 'local_findings' | null; reason: CoachFailure | null;
  message: string; pack_id: string; copy_text: string; findings: readonly CoachFinding[]; findings_text: string; follow_ups_left: number;
  answer: string | null; citations: VerifiedCoachReply | null; shared: Readonly<ReturnType<typeof sharedEntryFromTurn>> | null; state: CoachCardState }>;

const CATEGORIES: CoachFailure[] = ['signed_out', 'auth', 'quota', 'network', 'timeout', 'invalid_response', 'too_large', 'store', 'unsupported', 'cancelled'];
const FAILURES = new Map<string, CoachFailure>([...CATEGORIES.map(code => [code, code] as [string, CoachFailure]),
  ['rate_limited', 'quota'], ['quota_exceeded', 'quota'], ['upstream', 'invalid_response']]);
const OFFER = ' Use Copy prompt to ask ChatGPT yourself with the same pack.';
const REASON: Record<CoachFailure, string> = { signed_out: "You're signed out of in-app chat.", auth: "Your ChatGPT sign-in wasn't accepted.",
  quota: 'Your ChatGPT usage limit is reached for now.', network: "The app couldn't reach ChatGPT.", timeout: 'ChatGPT took too long to answer.',
  invalid_response: "ChatGPT's answer was incomplete or unreadable.", too_large: 'This pack is too long for in-app chat.',
  store: "Your saved sign-in couldn't be read.", unsupported: 'In-app chat is not available on your plan.', cancelled: 'The chat request was cancelled.',
  unavailable: "In-app chat isn't available right now." };
const SAID = { answered: 'In-app chat answered.', copy_prompt: 'Copy prompt to ask ChatGPT yourself with the same pack.',
  local_findings: 'Local findings, worked out without a model.', busy: 'This card is still waiting for an answer.',
  repeat_warning: 'Nothing has changed since this pack was last sent. Send it again anyway, use Copy prompt, or read the local findings.',
  no_initial_send: 'Send this card before asking a follow-up. Copy prompt and the local findings still work.',
  follow_up_limit_reached: `This card has used all ${MAX_FOLLOW_UPS} follow-ups. Start a new card, copy the prompt, or read the local findings.` };

const inFlight = new WeakSet<object>();
const text = (value: unknown): value is string => typeof value === 'string';
const isObject = (value: unknown): value is object => value !== null && typeof value === 'object';
// An own property, or undefined; a getter that throws reads as undefined.
function read(value: unknown, key: string): unknown {
  try { return isObject(value) && Object.prototype.hasOwnProperty.call(value, key) ? (value as Record<string, unknown>)[key] : undefined; } catch { return undefined; }
}
// The own elements in order; a hole is skipped and a read that throws ends the list.
function own(list: unknown): unknown[] {
  const out: unknown[] = [];
  try { if (Array.isArray(list)) for (let i = 0; i < list.length; i += 1) if (Object.prototype.hasOwnProperty.call(list, i)) out.push(list[i]); } catch { /* what was read stands */ }
  return out;
}
// True when the value and every own nested object and array are frozen and hold only data properties (a getter or a
// still-open nested array could change what a frozen state shows). A cycle is checked once.
function deepFrozen(value: unknown, seen = new Set<object>()): boolean {
  if (!isObject(value) || seen.has(value)) return true;
  seen.add(value);
  return Object.isFrozen(value) && Reflect.ownKeys(value).every(key => {
    const slot = Object.getOwnPropertyDescriptor(value, key);
    return slot !== undefined && 'value' in slot && deepFrozen(slot.value, seen);
  });
}
function deepFreeze<T>(value: T): T {
  if (isObject(value)) { Object.values(value).forEach(deepFreeze); Object.freeze(value); }
  return value;
}

// The turn when it is a deeply frozen PreparedTurn with the parts the ladder reads, else null (so a state never freezes a
// caller's object and never holds one that is still changing, down to each finding and fact).
function usable(turn: unknown): PreparedTurn | null {
  try {
    const pack = read(turn, 'pack'), chat = read(turn, 'chat_request'), segments = read(pack, 'segments'), manifest = read(pack, 'manifest'), id = read(pack, 'pack_id');
    const fit = deepFrozen(turn) && [turn, pack, chat, segments, manifest].every(isObject) && text(read(turn, 'copy_text')) && text(id) && id !== ''
      && text(read(chat, 'instructions')) && text(read(chat, 'first_input')) && ['rules', 'brief', 'ask'].every(key => text(read(segments, key)))
      && Array.isArray(read(manifest, 'groups')) && Array.isArray(read(manifest, 'sources'));
    return fit ? turn as PreparedTurn : null;
  } catch { return null; }
}
function findingsOf(turn: PreparedTurn | null): readonly CoachFinding[] {
  return Object.freeze(own(read(read(turn, 'pack'), 'pre_diagnosis')).flatMap(item => {
    const id = read(item, 'id'), severity = read(item, 'severity'), summary = read(item, 'summary');
    if (!text(id) || !text(summary) || (severity !== 'info' && severity !== 'warn')) return [];
    return [Object.freeze({ id, severity, summary, fact_ids: Object.freeze(own(read(item, 'fact_ids')).filter(text)) })];
  }));
}

const state = (turn: PreparedTurn | null, used: number, initial: boolean, ids: unknown): CoachCardState => Object.freeze({ turn, follow_ups_used: used,
  initial_sent: initial, sent_pack_ids: Object.freeze([...new Set(own(ids).filter((id): id is string => text(id) && id !== ''))]) });
// A counter that cannot be read counts as used up, so a forged card spends no quota.
function cardOf(card: unknown): CoachCardState {
  const used = read(card, 'follow_ups_used');
  return state(usable(read(card, 'turn')), typeof used === 'number' && Number.isInteger(used) && used >= 0 && used <= MAX_FOLLOW_UPS ? used : MAX_FOLLOW_UPS,
    read(card, 'initial_sent') === true, read(card, 'sent_pack_ids'));
}

export function createCoachCard(turn: PreparedTurn, sentPackIds?: readonly string[]): CoachCardState {
  return state(usable(turn), 0, false, sentPackIds);
}

function result(status: CoachTurnStatus, rung: CoachTurnResult['rung'], message: string, next: CoachCardState, answer?: string, reason?: CoachFailure): CoachTurnResult {
  const { turn } = next, findings = findingsOf(turn), answered = turn !== null && answer !== undefined;
  let shared: CoachTurnResult['shared'] = null;
  try { if (answered) shared = deepFreeze(sharedEntryFromTurn(turn)); } catch { /* a manifest that cannot be read shares nothing */ }
  return Object.freeze({ status, rung, reason: reason ?? null, message, pack_id: turn ? turn.pack.pack_id : '', copy_text: turn ? turn.copy_text : '', findings,
    findings_text: formatFindings(findings), follow_ups_left: MAX_FOLLOW_UPS - next.follow_ups_used, answer: answered ? answer : null,
    citations: answered ? verifyCoachCitations(answer, turn) : null, shared, state: next });
}
const fallback = (next: CoachCardState, reason: CoachFailure) => result('copy_prompt', 'copy_prompt', REASON[reason] + OFFER, next, undefined, reason);
function failureOf(value: unknown): CoachFailure {
  const code = read(value, 'code');
  return (text(code) && FAILURES.get(code)) || 'unavailable';
}
// An own key; a check that throws counts as present, so an unreadable reply is a failure, never an answer.
function has(value: object, key: string): boolean {
  try { return Object.prototype.hasOwnProperty.call(value, key); } catch { return true; }
}
// A failure signal wins over any text: { ok: false } or an own code or error is that failure (its text is never shown).
// Otherwise a string, { ok: true, text } or { text } is an answer when it is not blank; anything else is invalid_response.
function outcome(reply: unknown): { answer: string } | { failure: CoachFailure } {
  const plain = isObject(reply) && !Array.isArray(reply), ok = plain ? read(reply, 'ok') : undefined;
  if (plain && (ok === false || has(reply, 'code') || has(reply, 'error'))) return { failure: failureOf(reply) };
  const said = text(reply) ? reply : plain && (ok === true || ok === undefined) ? read(reply, 'text') : undefined;
  return text(said) && said.trim() !== '' ? { answer: said } : { failure: 'invalid_response' };
}

export async function runCoachTurn(card: CoachCardState, action: CoachAction, transport?: CoachTransport): Promise<CoachTurnResult> {
  try {
    const now = cardOf(card), { turn } = now, kind = read(action, 'kind'), question = read(action, 'question');
    if (turn && inFlight.has(turn)) return result('busy', null, SAID.busy, now);
    if (kind === 'local_findings') return result('local_findings', 'local_findings', SAID.local_findings, now);
    if (kind === 'copy_prompt') return result('copy_prompt', 'copy_prompt', SAID.copy_prompt, now);
    if (kind !== 'send' && kind !== 'follow_up') return fallback(now, 'unavailable');
    if (read(action, 'signedIn') === false) return fallback(now, 'signed_out');
    if (!turn || read(action, 'transportAvailable') === false || typeof transport !== 'function') return fallback(now, 'unavailable');
    const follow = kind === 'follow_up';
    if (follow && !now.initial_sent) return result('no_initial_send', null, SAID.no_initial_send, now);
    if (follow && now.follow_ups_used >= MAX_FOLLOW_UPS) return result('follow_up_limit_reached', null, SAID.follow_up_limit_reached, now);
    if (!follow && now.sent_pack_ids.includes(turn.pack.pack_id) && read(action, 'confirmRepeat') !== true) return result('repeat_warning', null, SAID.repeat_warning, now);
    const asked = text(question) && question.trim() !== '' ? question : undefined;
    const request = follow || asked !== undefined ? chatRequestForTurn(turn, asked) : turn.chat_request;
    const next = state(turn, now.follow_ups_used + (follow ? 1 : 0), true, [...now.sent_pack_ids, turn.pack.pack_id]);
    let reply: unknown;
    inFlight.add(turn);
    try { reply = await transport(request); } catch (error) { return fallback(next, failureOf(error)); } finally { inFlight.delete(turn); }
    const got = outcome(reply);
    return 'answer' in got ? result('answered', 'in_app_chat', SAID.answered, next, got.answer) : fallback(next, got.failure);
  } catch {
    return fallback(state(null, MAX_FOLLOW_UPS, false, []), 'unavailable');
  }
}
