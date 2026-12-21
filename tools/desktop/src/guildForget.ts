// Ring 0 slice 11b: the Leave and forget me block's pure helper. It turns the engine's typed forget replies into what the block shows.
// A reply is trusted only with its known words; a rejection's text, a code alone and a file name are never shown.
export type ForgetAction = 'guild_forget_status' | 'guild_forget' | 'guild_forget_clear_local';
export type Outcome = { reply: unknown } | { reason: unknown };
export type Receipt = { receipt_id: string; at: number };
export type Status = { configured: boolean; paired: boolean; key: 'none' | 'present' | 'corrupt' | 'unavailable'; pending: boolean | 'unreadable'; receipt: Receipt | null };
export type Note = { text: string; alert: boolean };
// ask: the confirmation that is open. clear: the last answer offers Clear this PC only. unsaved: a receipt the hub gave that this PC couldn't save.
export type Forget = { status: Status | null; note: Note | null; busy: boolean; ask: 'forget' | 'clear' | null; clear: boolean; unsaved: Receipt | null };
export const START: Forget = { status: null, note: null, busy: false, ask: null, clear: false, unsaved: null };

// The lines the block shows from the status it read. unpaired is the real engine's default, so it avoids the words other Guild scenarios forbid.
export const LINE = {
  ready: 'Leaving asks the guild hub to forget you, then clears your guild data on this PC.',
  unpaired: 'This PC is not paired with a guild hub, so there is nothing for the guild hub to forget from here.',
  no_hub: "Kitguide is not connected to a guild hub, so it can't ask the guild hub to forget you. You can clear this PC only.",
  pending: "You asked to leave and be forgotten, but the guild hub hasn't confirmed yet. Sharing is off on this PC.",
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
  unsaved: "The guild hub forgot you and your guild data on this PC is cleared, but this receipt couldn't be saved on this PC, so note it now.",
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

const fields = (value: unknown) => (value && typeof value === 'object' && !Array.isArray(value) ? value : {}) as Record<string, unknown>;
const replyOf = (outcome: Outcome | null) => (outcome && 'reply' in outcome ? outcome.reply : null);
// 8.64e15 is the last epoch ms a Date can show, so toISOString never throws.
export const receiptOf = (id: unknown, at: unknown): Receipt | null => typeof id === 'string' && /^[0-9a-f]{32}$/.test(id) && Number.isSafeInteger(at)
  && (at as number) >= 0 && (at as number) <= 8.64e15 ? { receipt_id: id, at: at as number } : null;

export function readStatus(reply: unknown): Status | null {
  const { state, configured, paired, key, pending_forget: pending, receipt: saved } = fields(reply), r = fields(saved);
  // A saved receipt is exactly { kind, receipt_id, at }, and only on a PC that isn't paired (the engine hides it otherwise).
  // The engine says paired only while the key is present, so paired with any other key is a contradiction, not a status.
  const receipt = saved === null ? null : Object.keys(r).length === 3 && r.kind === 'self_forget' ? receiptOf(r.receipt_id, r.at) ?? undefined : undefined;
  if (!(state === 'ready' ? configured === true : state === 'off' && configured === false) || typeof paired !== 'boolean' || (paired && (receipt || key !== 'present'))
    || !['none', 'present', 'corrupt', 'unavailable'].includes(key as string) || !(typeof pending === 'boolean' || pending === 'unreadable') || receipt === undefined) return null;
  return { configured: state === 'ready', paired, key: key as Status['key'], pending, receipt };
}

// The note, the Clear this PC only offer and any unsaved receipt one action's answer leaves.
export function said(action: ForgetAction, outcome: Outcome): Pick<Forget, 'note' | 'clear' | 'unsaved'> {
  if ('reason' in outcome) return { note: { text: DONE.rejected, alert: false }, clear: false, unsaved: null };
  const r = fields(outcome.reply), state = String(r.state), reason = String(r.reason), failed = Array.isArray(r.failed) ? r.failed : [];
  if (state === 'wipe_incomplete' || (state === 'error' && reason === 'forget_state_unreadable')) { // never a clean wipe
    const left = [...new Set(failed.map(name => typeof name === 'string' && Object.hasOwn(ITEM, name) ? ITEM[name] : OTHER))];
    const unsaved = state === 'wipe_incomplete' && r.hub === 'forgotten' ? receiptOf(r.receipt_id, r.at) : null;
    const only = !!unsaved && failed.length === 1 && failed[0] === 'guild-forget-receipt.json', hub = String(r.hub);
    const text = only ? DONE.unsaved : state === 'error' ? `${SAID.forget_state_unreadable}${left.length ? ` It couldn't clear ${list(left)}.` : ''} ${AGAIN}`
      : `${Object.hasOwn(HUB, hub) ? HUB[hub] : ''}Kitguide couldn't clear ${left.length ? list(left) : 'some guild data'} on this PC, so it is not fully cleared. ${AGAIN}`;
    return { note: { text, alert: true }, clear: !only, unsaved };
  }
  const done = action === 'guild_forget_clear_local' ? state === 'cleared_local' : ['forgotten', 'forgotten_unrecognized', 'pending'].includes(state);
  const code = done ? state : state === 'refused' ? (r.http_status !== undefined ? 'hub' : LOCAL.includes(reason) ? reason : 'gate')
    : ['hub_not_configured', 'not_paired', 'key_corrupt', 'key_unavailable'].includes(state) ? state : state === 'error' && reason === 'state_busy' ? reason : 'error';
  const text = done ? DONE[code as keyof typeof DONE] : Object.hasOwn(SAID, code) ? SAID[code] : SAID.error;
  return { note: { text, alert: !done || code === 'pending' }, clear: OFFERS.includes(code), unsaved: null };
}

// What a write's answer proves about this PC, when the status read after it fails or can't be trusted.
const GONE = { paired: false, key: 'none', pending: false, receipt: null } as const;
const PROVEN: Record<string, Partial<Status>> = { 'guild_forget forgotten': GONE, 'guild_forget forgotten_unrecognized': GONE, 'guild_forget_clear_local cleared_local': GONE,
  'guild_forget pending': { pending: true }, 'guild_forget hub_not_configured': { pending: true } };
export function settle(old: Forget, action: ForgetAction, outcome: Outcome, reread: Outcome | null): Forget {
  const mount = action === 'guild_forget_status', reply = fields(replyOf(outcome)), proof = `${action} ${String(reply.state)}`;
  const kept = (name: string) => Array.isArray(reply.failed) && reply.failed.includes(name), was = old.status;
  // A partial wipe proves what it cleared: the key or the pairing gone means not paired; the marker stays if its file
  // couldn't be removed, or Clear this PC only rewrote it (it keeps an unconfirmed marker).
  const partial = was && reply.state === 'wipe_incomplete' && { paired: was.paired && kept('device_key') && kept('guild-pairing.json'),
    key: kept('device_key') ? was.key : 'none', receipt: kept('guild-forget-receipt.json') ? was.receipt : null,
    pending: kept('guild-forget-pending.json') || (action === 'guild_forget_clear_local' && was.pending !== false) };
  const proven = !mount && was && (partial || Object.hasOwn(PROVEN, proof))
    ? { ...was, ...(partial || PROVEN[proof]), ...(proof === 'guild_forget forgotten' && { receipt: receiptOf(reply.receipt_id, reply.at) }) } : was;
  return { ...old, status: readStatus(replyOf(mount ? outcome : reread)) ?? proven, busy: false, ask: null, ...(!mount && said(action, outcome)) };
}
