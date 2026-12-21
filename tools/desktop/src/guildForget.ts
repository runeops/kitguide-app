// Ring 0 slice 11b: the Leave and forget me block's pure helper, one function per closed table: readStatus (4.1), view (4.2),
// settle with proves (4.3). A reply is trusted only with its known words; a rejection's text, a code alone and a file name are never shown.
export type ForgetAction = 'guild_forget_status' | 'guild_forget' | 'guild_forget_clear_local';
export type Outcome = { reply: unknown } | { reason: unknown };
export type Receipt = { receipt_id: string; at: number };
export type Status = { configured: boolean; paired: boolean; key: 'none' | 'present' | 'corrupt' | 'unavailable'; pending: boolean | 'unreadable'; receipt: Receipt | null };
export type Note = { text: string; alert: boolean };
// ask: the confirmation that is open. clear: the last answer offers Clear this PC only. receipt: the receipt a guild_forget answer gave, kept for this visit.
export type Forget = { status: Status | null; note: Note | null; busy: boolean; ask: 'forget' | 'clear' | null; clear: boolean; receipt: Receipt | null };
export type View = { head: string | null; pending: Note | null; receipt: Receipt | null; leave: boolean; retry: boolean; clear: boolean; again: boolean };
export const START: Forget = { status: null, note: null, busy: false, ask: null, clear: false, receipt: null };

// The lines the block shows from the status it read. unpaired and unavailable are the real engine's defaults, so they avoid the words other Guild scenarios forbid.
export const LINE = {
  ready: 'Leaving asks the guild hub to forget you, then clears your guild data on this PC.',
  unpaired: "This PC is not paired with a guild hub, so Kitguide can't ask the guild hub to forget you from here.",
  leftover: "This PC's guild pairing is missing or can't be read, but its device key is still here, so Kitguide can't ask the guild hub to forget you. You can clear this PC only.",
  no_hub: "Kitguide is not connected to a guild hub, so it can't ask the guild hub to forget you. You can clear this PC only.",
  pending: "You asked to leave and be forgotten, but the guild hub hasn't confirmed yet.",
  unreadable: "Kitguide can't read its saved leave and forget me state on this PC, so a request to the guild hub may still be owed. Clear this PC only clears it.",
  receipt: 'You left your guild and the guild hub forgot you.',
  corrupt: "The saved guild key on this PC can't be read, so Kitguide can't ask the guild hub to forget you. You can clear this PC only.",
  unavailable: "Kitguide can't reach Windows Credential Manager, so it can't check this PC's guild key. Try again later, or reopen Kitguide.",
};
// What the confirmations say before anything is sent (D-025).
export const FORGET = { lead: 'This removes, on the guild hub and on this PC:', discord: 'Copies already posted to Discord are not recalled.',
  items: ['Your shared addon list, guild consents and contact opt-ins', "This PC's device key and guild pairing", 'Your Discord link and verified badge on the guild hub'],
  backup: "For up to 7 days your data can still be recovered from the guild hub's backups, then it is gone for good." };
export const CLEAR = "Clear this PC only removes your saved guild data and this PC's device key from this PC. It does not contact the guild hub, so the guild hub may still hold your data.";
export const DONE = {
  forgotten: 'The guild hub confirmed it. Your guild data on this PC is cleared.',
  forgotten_unrecognized: 'The guild hub no longer recognizes this PC, so there is no receipt. Your guild data on this PC was cleared.',
  pending: "The guild hub hasn't confirmed yet, so you are not forgotten there yet. Sharing is off on this PC. Try again later, or clear this PC only.",
  cleared_local: "Your guild data is cleared on this PC only. The guild hub wasn't contacted, so it may still hold your data.",
  cleared_rest: 'Your guild data on this PC is now cleared.',
  unshown: "The receipt the guild hub gave can't be shown.",
  note_it: "This receipt isn't saved on this PC, so note it now.",
  rejected: "Kitguide couldn't do this right now. Another Kitguide action may still be running, so wait for its result, then try again.",
};
// What each typed code means and what to do. A code not listed gets the generic sentence.
export const SAID: Record<string, string> = {
  hub_not_configured: "Kitguide isn't connected to a guild hub, so nothing was sent. Sharing is off on this PC. You can clear this PC only.",
  not_paired: 'This PC is not paired with a guild hub, so there was nothing to ask the guild hub to forget.',
  key_corrupt: "The saved guild key on this PC can't be read, so the guild hub couldn't be asked. You can clear this PC only.",
  key_unavailable: "Kitguide couldn't reach Windows Credential Manager, so the guild key on this PC can't be used. Try again, or reopen Kitguide.",
  confirm_required: "Nothing was sent because leaving wasn't confirmed. Try again and confirm.",
  state_busy: 'Another Kitguide window is using the guild hub right now. Try again in a moment.',
  forget_state_unreadable: "Kitguide can't read its saved leave and forget me state on this PC, so nothing was sent to the guild hub.",
  hub: "The guild hub didn't accept this, so you are not forgotten there yet. Try again later, ask a guild officer, or clear this PC only.",
  gate: "Kitguide can't reach the guild hub from here right now, so nothing was sent. Try again later, or clear this PC only.",
  error: "Kitguide couldn't finish this on this PC. Try again, or reopen Kitguide.",
};
// The engine's logical item names (forget.WIPE, then the key), in its order, as plain words. Any other name is OTHER, never echoed.
export const ITEM: Record<string, string> = { 'guild-sharing-consent.json': 'your saved sharing consent', 'guild-consent-pending.json': 'the pending sharing turn-off',
  'guild-sharing-state.json': 'the saved sharing status', 'guild-pairing.json': 'the saved guild pairing', 'guild-forget-pending.json': 'the pending leave and forget me',
  'guild-forget-receipt.json': 'the leave and forget me receipt', device_key: "this PC's device key" };
const OTHER = 'another saved guild file', AGAIN = 'Clear this PC only tries again.', list = (items: string[]) => new Intl.ListFormat('en').format(items);
const HUB: Record<string, string> = { forgotten: 'The guild hub forgot you, but ', unrecognized: 'The guild hub no longer recognizes this PC, but ' };
const OFFERS = ['pending', 'hub_not_configured', 'key_corrupt', 'hub', 'gate'], LOCAL = ['confirm_required', 'state_busy', 'not_paired'];
const KEYS = ['none', 'present', 'corrupt', 'unavailable'], REFUSALS = ['hub_not_configured', 'not_paired', 'key_corrupt', 'key_unavailable'];

const fields = (value: unknown) => (value && typeof value === 'object' && !Array.isArray(value) ? value : {}) as Record<string, unknown>;
const replyOf = (outcome: Outcome | null) => (outcome && 'reply' in outcome ? outcome.reply : null);
const onlyReceipt = (r: Record<string, unknown>) => Array.isArray(r.failed) && r.failed.length === 1 && r.failed[0] === 'guild-forget-receipt.json';
// 8.64e15 is the last epoch ms a Date can show, so toISOString never throws.
export const receiptOf = (id: unknown, at: unknown): Receipt | null => typeof id === 'string' && /^[0-9a-f]{32}$/.test(id) && Number.isSafeInteger(at)
  && (at as number) >= 0 && (at as number) <= 8.64e15 ? { receipt_id: id, at: at as number } : null;

// 4.1: a Status exactly when V1 to V7 hold, else null. reason and extra top-level keys are not read.
export function readStatus(reply: unknown): Status | null {
  if (!reply || typeof reply !== 'object' || Array.isArray(reply)) return null; // V1
  const { state, configured, paired, key, pending_forget: pending, receipt: saved } = reply as Record<string, unknown>, r = fields(saved);
  const receipt = saved === null ? null : saved === r && Object.keys(r).length === 3 && r.kind === 'self_forget' ? receiptOf(r.receipt_id, r.at) ?? undefined : undefined; // V6
  if (!(state === 'ready' ? configured === true : state === 'off' && configured === false) || typeof paired !== 'boolean' || !KEYS.includes(key as string) // V2 V3 V4
    || !(typeof pending === 'boolean' || pending === 'unreadable') || receipt === undefined || (paired && (key !== 'present' || receipt))) return null; // V5 V6 V7
  return { configured: state === 'ready', paired, key: key as Status['key'], pending, receipt };
}

// 4.2: what the block shows. kept is the receipt in memory; offers is the last answer's Clear this PC only offer.
export function view(status: Status | null, kept: Receipt | null, offers = false): View {
  const receipt = kept ?? status?.receipt ?? null;
  if (!status) return { head: null, pending: null, receipt, leave: false, retry: false, clear: offers, again: true };
  const { paired, configured, key, pending } = status, linked = paired && configured;
  const head = paired ? (configured ? LINE.ready : LINE.no_hub) : key !== 'none' ? LINE[key === 'present' ? 'leftover' : key] : receipt && pending === false ? LINE.receipt : LINE.unpaired;
  return { head, receipt, pending: pending === true ? { text: LINE.pending, alert: false } : pending === 'unreadable' ? { text: LINE.unreadable, alert: true } : null,
    leave: linked && pending === false, retry: linked && pending === true, again: false,
    clear: offers || pending !== false || (paired && !configured) || (!paired && (key === 'corrupt' || key === 'present')) };
}

// The note and the Clear this PC only offer one write's answer leaves (4.3 Note and Offers Clear columns, before the receipt sentences).
export function said(action: ForgetAction, outcome: Outcome): { note: Note; clear: boolean } {
  if ('reason' in outcome) return { note: { text: DONE.rejected, alert: false }, clear: false };
  const r = fields(outcome.reply), state = String(r.state), reason = String(r.reason), failed = Array.isArray(r.failed) ? r.failed : [], forget = action === 'guild_forget';
  if (forget && state === 'wipe_incomplete' && r.hub === 'forgotten' && onlyReceipt(r)) return { note: { text: DONE.forgotten, alert: false }, clear: false }; // F5
  if (state === 'wipe_incomplete' || (forget && state === 'error' && reason === 'forget_state_unreadable')) { // F6 F7 F15 C3: never a clean wipe
    const left = [...new Set(failed.map(name => typeof name === 'string' && Object.hasOwn(ITEM, name) ? ITEM[name] : OTHER))], hub = String(r.hub);
    const text = state === 'error' ? `${SAID.forget_state_unreadable}${left.length ? ` It couldn't clear ${list(left)}.` : ''} ${AGAIN}`
      : `${forget && Object.hasOwn(HUB, hub) ? HUB[hub] : ''}Kitguide couldn't clear ${left.length ? list(left) : 'some guild data'} on this PC, so it is not fully cleared. ${AGAIN}`;
    return { note: { text, alert: true }, clear: true };
  }
  const done = forget ? ['forgotten', 'forgotten_unrecognized', 'pending'].includes(state) : state === 'cleared_local';
  const code = done ? state : state === 'refused' ? (forget && r.http_status !== undefined ? 'hub' : forget && r.next === 'clear_local' ? 'gate' : LOCAL.includes(reason) ? reason : 'gate')
    : forget && REFUSALS.includes(state) ? state : state === 'error' && reason === 'state_busy' ? reason : 'error';
  const text = done ? DONE[code as keyof typeof DONE] : Object.hasOwn(SAID, code) ? SAID[code] : SAID.error;
  return { note: { text, alert: !done || code === 'pending' }, clear: forget && OFFERS.includes(code) };
}

// 4.3 Proof rule: the complete status a write's answer proves from one fixed return in the bridge, else null. old gives only configured.
const ASKED: Status = { configured: true, paired: true, key: 'present', pending: true, receipt: null };
export function proves(action: ForgetAction, reply: unknown, old: Status | null): Status | null {
  const r = fields(reply), gone: Status = { configured: old?.configured ?? false, paired: false, key: 'none', pending: false, receipt: null };
  if (action === 'guild_forget_clear_local') return r.state === 'cleared_local' ? gone : null; // C2
  if (action !== 'guild_forget') return null;
  if (r.state === 'forgotten') return { ...gone, receipt: receiptOf(r.receipt_id, r.at) }; // F2 F3
  if (r.state === 'forgotten_unrecognized' || (r.state === 'wipe_incomplete' && r.hub === 'forgotten' && onlyReceipt(r))) return gone; // F4 F5
  if (r.state === 'pending' || (r.state === 'refused' && r.http_status !== undefined)) return ASKED; // F8 F9
  return r.state === 'hub_not_configured' || (r.state === 'refused' && r.next === 'clear_local') ? { ...ASKED, configured: false } : null; // F10
}

// 4.3: the state after one action. A status read keeps the old state unless it is trusted; a write never reuses the earlier status.
export function settle(old: Forget, action: ForgetAction, outcome: Outcome, reread: Outcome | null): Forget {
  if (action === 'guild_forget_status') return { ...old, busy: false, ask: null, status: readStatus(replyOf(outcome)) ?? old.status }; // M
  const reply = replyOf(outcome), r = fields(reply), answered = 'reply' in outcome, { note, clear } = said(action, outcome);
  const hubForgot = action === 'guild_forget' && (r.state === 'forgotten' || (r.state === 'wipe_incomplete' && r.hub === 'forgotten'));
  const receipt = action === 'guild_forget' && answered ? (hubForgot ? receiptOf(r.receipt_id, r.at) : null) : old.receipt;
  const status = readStatus(replyOf(reread)) ?? proves(action, reply, old.status), saved = status?.receipt;
  const text = [action === 'guild_forget_clear_local' && r.state === 'cleared_local' && receipt ? DONE.cleared_rest : note.text,
    hubForgot && !receipt ? DONE.unshown : '', receipt && !(saved?.receipt_id === receipt.receipt_id && saved.at === receipt.at) ? DONE.note_it : ''];
  return { status, receipt, clear, busy: false, ask: null, note: { text: text.filter(Boolean).join(' '), alert: note.alert || !!text[1] || !!text[2] } };
}
