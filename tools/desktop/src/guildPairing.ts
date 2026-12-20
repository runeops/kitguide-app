// Ring 0 slice 9b: the Guild pairing block's pure helper. It turns the engine's typed pairing replies into what the block shows.
// A reply is trusted only with its known words. A begin URL in a reply is never read: the shell opens it (Option B).
export type PairingAction = 'guild_pairing_status' | 'guild_pairing_begin_url' | 'guild_pairing_pair' | 'guild_pairing_check' | 'guild_pairing_clear_key';
export type Outcome = { reply: unknown } | { reason: unknown };
export type Status = { configured: boolean; guildId: string; key: 'none' | 'present' | 'corrupt' | 'unavailable' };
export type Note = { text: string; alert: boolean; check?: boolean };
export type Pairing = { status: Status | null; note: Note | null; busy: boolean; confirm: boolean; form: { guildId: string; invite: string; code: string; ack: boolean } };
export const START: Pairing = { status: null, note: null, busy: false, confirm: false, form: { guildId: '', invite: '', code: '', ack: false } };

const OFFICER = 'Try again later, or ask a guild officer.';
const MEMBER: Record<string, string> = { pending: ' Your guild membership is waiting for approval.', active: ' Your guild membership is active.',
  suspended: ' Your guild membership is suspended. Ask a guild officer.' };
// What each typed code means and what to do. A code not listed gets the generic sentence; a code is never shown alone.
export const SAID: Record<string, string> = {
  opened: 'Your browser opened the guild hub. Sign in there to get your pairing code, then enter it below.',
  hub_not_configured: "Kitguide isn't connected to a guild hub, so nothing was sent.",
  guild_invalid: "That guild id doesn't look right. It has 32 characters, 0 to 9 and a to f. Check it and try again.",
  invite_invalid: "That invite code can't be used, so your browser wasn't opened. Check the code and try again.",
  pairing_code_invalid: "That pairing code doesn't look right. It has 12 letters and digits. Check it and try again.",
  pairing_invalid: "The guild hub didn't accept that pairing code. It may have expired or been used. Get a new pairing code and try again.",
  not_enrolled: "You haven't joined this guild on the guild hub yet. Enter your invite code and choose Get a pairing code.",
  guild_not_found: "The guild hub doesn't know that guild id. Check it and try again.",
  guild_frozen: `Your guild is frozen on the guild hub, so this PC can't pair now. ${OFFICER}`,
  guild_closed: "Your guild is closed on the guild hub, so this PC can't pair. Ask a guild officer.",
  member_pending: "Your guild membership is waiting for approval, so this PC can't pair yet. Try again after an officer approves you.",
  member_suspended: "Your guild membership is suspended, so this PC can't pair. Ask a guild officer.",
  auth_stale: "This PC's clock is more than 5 minutes off, so the guild hub refused. Set the Windows clock to update automatically, then try again.",
  state_busy: 'Another Kitguide window is using the guild hub right now. Try again in a moment.',
  key_corrupt: "The saved guild key on this PC can't be read, so this PC can't pair or share. Clear the saved guild key, then pair this PC again.",
  key_unavailable: "Kitguide couldn't reach Windows Credential Manager, so the guild key on this PC can't be used. Try again, or reopen Kitguide.",
  no_key: 'This PC has no guild key yet, so there is nothing to check. Pair this PC first.',
  no_guild: 'This PC has no saved guild yet. Enter your guild id and pair this PC first.',
  retry_same_code: "This PC isn't paired yet. Try again with the same pairing code within 10 minutes.",
  device_key_reused: 'Kitguide made a new guild key for this PC. Pair again with the same pairing code.',
  revoked: "This PC's pairing was revoked. Get a new pairing code and pair this PC again.",
  unknown: "Kitguide didn't get an answer from the guild hub. Check whether this PC is paired.",
  cleared: 'The saved guild key was cleared. Pair this PC again to make a new one.',
  key_not_corrupt: "The saved guild key can be read, so it wasn't cleared.",
  url_invalid: "The guild hub address didn't pass Kitguide's check, so your browser wasn't opened. Ask a guild officer.",
  browser_failed: "Couldn't open your browser. The guild hub wasn't opened. Try again.",
  error: "Kitguide couldn't finish this on this PC. Try again, or reopen Kitguide.",
  rejected: "Kitguide couldn't do this right now. Wait for other Kitguide actions to finish, then try again.",
};
const GENERIC = `The guild hub didn't accept this. ${OFFICER}`;

export function readStatus(reply: unknown): Status | null {
  const r = (reply && typeof reply === 'object' ? reply : {}) as Record<string, unknown>;
  if (typeof r.configured !== 'boolean' || !['none', 'present', 'corrupt', 'unavailable'].includes(r.key as string)) return null;
  return { configured: r.configured, guildId: typeof r.guild_id === 'string' ? r.guild_id : '', key: r.key as Status['key'] };
}

// The local time to try again; the hub's daily pairing limit can be up to a day away. Anything else: '' (later).
export function retryAt(seconds: unknown, now: number): string {
  if (typeof seconds !== 'number' || !Number.isFinite(seconds) || seconds < 0 || seconds > 86400) return '';
  return new Date(now + seconds * 1000).toLocaleString(undefined, { weekday: 'short', hour: 'numeric', minute: '2-digit' });
}

// The note one action's answer leaves. A rejection's text is never shown; the status read leaves no note.
export function noteFor(action: PairingAction, outcome: Outcome, now: number): Note | null {
  if ('reason' in outcome) return { text: SAID.rejected, alert: true };
  if (action === 'guild_pairing_status') return null;
  const r = (outcome.reply && typeof outcome.reply === 'object' ? outcome.reply : {}) as Record<string, unknown>;
  const [state, reason] = [String(r.state), String(r.reason)], own =(table: Record<string, string>, word: string) => Object.hasOwn(table, word) ? table[word] : undefined;
  if (state === 'paired') return { text: `This PC is paired with your guild.${own(MEMBER, String(r.member_status)) ?? ''}`, alert: false };
  if (state === 'refused' && reason === 'rate_limited') return { text: `Pairing is full for now. Try again ${retryAt(r.retry_after_s, now) ? `after ${retryAt(r.retry_after_s, now)}` : 'later'}.`, alert: true };
  if (state === 'not_paired' && r.next === 'retry_same_code') return { text: SAID.retry_same_code, alert: true };
  const known = ['opened', 'revoked', 'unknown', 'cleared', 'no_key', 'key_corrupt', 'key_unavailable'].includes(state) ? state
    : state === 'key_rotated' ? 'device_key_reused' : state === 'ready' ? 'browser_failed' : ['refused', 'not_paired', 'error'].includes(state) ? reason : '';
  return { text: own(SAID, known) ?? (state === 'error' ? SAID.error : GENERIC), alert: !['opened', 'cleared', 'key_rotated'].includes(state), check: state === 'unknown' };
}

const KEY: Record<string, Status['key']> = { key_corrupt: 'corrupt', key_unavailable: 'unavailable', no_key: 'none', cleared: 'none', key_rotated: 'present', paired: 'present' };
// The block after one action and, for pair, check and clear, the status read again inside the same action. If that read fails,
// the key state the action's own answer proves (KEY) still drives the view. The corrupt view explains itself: no second note.
export function settle(old: Pairing, action: PairingAction, outcome: Outcome, reread: Outcome | null, now: number): Pairing {
  const fresh = readStatus(action === 'guild_pairing_status' && 'reply' in outcome ? outcome.reply : reread && 'reply' in reread ? reread.reply : null);
  const state = 'reply' in outcome ? String((outcome.reply as { state?: unknown } | null)?.state) : '';
  const proven = action !== 'guild_pairing_status' && old.status && Object.hasOwn(KEY, state) ? { ...old.status, key: KEY[state] } : old.status;
  const status = fresh ?? proven, form = { ...old.form, guildId: old.form.guildId || fresh?.guildId || '', ...(state === 'paired' ? { code: '', ack: false } : {}) };
  return { status, note: status?.key === 'corrupt' && state === 'key_corrupt' ? null : noteFor(action, outcome, now), busy: false, confirm: false, form };
}
