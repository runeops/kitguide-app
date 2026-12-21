// Ring 0 slice 10b: the Guild consent block's pure helper. It turns the engine's typed consent replies into what the block shows.
// A reply is trusted only with its known words; a rejection's text is never shown, and a code is never shown alone.
export type ConsentAction = 'guild_consent_status' | 'guild_consent_preview' | 'guild_consent_grant' | 'guild_consent_revoke' | 'guild_consent_check';
export type Outcome = { reply: unknown } | { reason: unknown };
export type Status = { configured: boolean; paired: boolean; key: 'none' | 'present' | 'corrupt' | 'unavailable'; on: boolean; pending: boolean | 'unreadable' };
export type Preview = { json: string; label: string; omitted: number } | null; // null: unavailable, so sharing can't be turned on
export type Note = { text: string; alert: boolean };
// preview is undefined until the mount read it; hub is what the last check found (null: not checked since the last change).
// retry: the last revoke answered revoked_local, so the hub revoke is owed even if the status read after it says otherwise.
export type Consent = { status: Status | null; preview?: Preview; note: Note | null; busy: boolean; confirm: boolean; seen: boolean; ack: boolean; hub: boolean | null; retry: boolean };
export const START: Consent = { status: null, note: null, busy: false, confirm: false, seen: false, ack: false, hub: null, retry: false };

// The lines the block shows from the status and preview it read.
export const LINE = {
  on: 'On. You agreed to share your installed addons with your guild.',
  off: 'Off. You have not agreed to share your installed addons, so nothing is shared.',
  pending: "Off on this PC. The guild hub hasn't confirmed turning sharing off yet.",
  unreadable: "Kitguide can't read its saved consent state on this PC, so sharing can't be turned on and nothing new is shared. Reopen Kitguide and try again.",
  not_connected: "Kitguide isn't connected to a guild hub, so sharing can't be turned on from here.",
  unavailable: "The preview isn't available because your addon list can't be read right now. Sharing can't be turned on without the preview.",
};
const OFFICER = 'Try again later, or ask a guild officer.';
// The notes a grant, revoke or check leaves, chosen by the action, never by a code in the reply.
export const DONE = {
  granted: 'Sharing is on. The guild hub has your consent.',
  revoked: 'Sharing is off. The guild hub confirmed it and removed your shared list.',
  revoked_local: "Sharing is off on this PC. The guild hub hasn't confirmed yet.",
  revoke_error: "Sharing couldn't be turned off on this PC because Kitguide couldn't change its saved consent. Reopen Kitguide and try again.",
  hub_only: 'The guild hub still has your consent, but sharing is off on this PC. Turn sharing on again, or turn it off to remove it from the guild hub.',
  local_only: "Sharing is on for this PC, but the guild hub doesn't have your consent. Turn sharing off, then turn it on again.",
  check_unreadable: `Kitguide couldn't read the guild hub's answer. ${OFFICER}`,
  rejected: "Kitguide couldn't do this right now. Wait for other Kitguide actions to finish, then try again.",
};
// What each typed code means and what to do. A code not listed gets the generic sentence.
export const SAID: Record<string, string> = {
  member_pending: 'Your guild membership is not approved yet. Try again after an officer approves you.',
  unknown: "Kitguide didn't get an answer from the guild hub. Check with the guild hub or try again.",
  hub_not_configured: "Kitguide isn't connected to a guild hub, so nothing was sent.",
  not_paired: "This PC isn't paired with a guild hub yet, so sharing can't be turned on. Pair this PC in Guild pairing above first.",
  key_corrupt: "The saved guild key on this PC can't be read, so sharing can't be turned on. Clear it in Guild pairing above, then pair this PC again.",
  key_unavailable: "Kitguide couldn't reach Windows Credential Manager, so the guild key on this PC can't be used. Try again, or reopen Kitguide.",
  consent_version_mismatch: "The guild hub uses a different version of the shared list, so it didn't accept this. Update Kitguide, then try again.",
  consent_state_unreadable: LINE.unreadable,
  state_busy: 'Another Kitguide window is using the guild hub right now. Try again in a moment.',
  guild_frozen: `Your guild is frozen on the guild hub, so it didn't accept this. ${OFFICER}`,
  guild_closed: "Your guild is closed on the guild hub, so it didn't accept this. Ask a guild officer.",
  member_suspended: "Your guild membership is suspended, so the guild hub didn't accept this. Ask a guild officer.",
  auth_invalid: "The guild hub didn't accept this PC's guild key. Pair this PC again in Guild pairing above.",
  auth_stale: "This PC's clock is more than 5 minutes off, so the guild hub refused. Set the Windows clock to update automatically, then try again.",
  error: "Kitguide couldn't finish this on this PC. Try again, or reopen Kitguide.",
};
export const GENERIC = `The guild hub didn't accept this. ${OFFICER}`;
// The lane's rule: a hub refusal is read by HTTP status and code together. A code under any other status gets GENERIC.
const HUB = ['401 auth_invalid', '401 auth_stale', '403 guild_frozen', '403 guild_closed', '403 member_suspended', '403 member_pending', '409 consent_version_mismatch'];
// Codes a refusal or error carries when nothing reached the hub (no http_status): the Gate's and this PC's own.
const LOCAL = ['hub_not_configured', 'not_paired', 'key_corrupt', 'key_unavailable', 'consent_state_unreadable', 'state_busy'];

const fields = (value: unknown) => (value && typeof value === 'object' && !Array.isArray(value) ? value : {}) as Record<string, unknown>;
const replyOf = (outcome: Outcome | null) => (outcome && 'reply' in outcome ? outcome.reply : null);
const exact = (r: Record<string, unknown>) => r.consent_group === 'addons.inventory' && r.catalog_version === 1 && r.section_version === 1;

export function readStatus(reply: unknown): Status | null {
  const { state, configured, paired, key, local_granted: on, pending_revoke: pending } = fields(reply);
  // The state must agree with configured as the engine sends it (ready when configured, off when not); error or any other word shows nothing.
  if (!(state === 'ready' ? configured === true : state === 'off' && configured === false) || typeof paired !== 'boolean' || typeof on !== 'boolean'
    || !['none', 'present', 'corrupt', 'unavailable'].includes(key as string) || !(typeof pending === 'boolean' || pending === 'unreadable')) return null;
  return { configured: state === 'ready', paired, key: key as Status['key'], on, pending };
}

export function readPreview(reply: unknown): Preview {
  const r = fields(reply), { document_json: json, label, omitted } = r;
  const ready = r.state === 'ready' && r.grant_enabled === true && r.stamps_on_send === true && r.audience === 'guild' && exact(r);
  return ready && typeof json === 'string' && typeof label === 'string' && Number.isSafeInteger(omitted) && (omitted as number) >= 0 ? { json, label, omitted: omitted as number } : null;
}

// Whether the hub's consents hold the exact one this PC grants; null when the list can't be read.
export const hubHas = (consents: unknown): boolean | null => Array.isArray(consents) ? consents.some(item => exact(fields(item)) && fields(item).audience === 'guild') : null;

// The note one action's answer leaves; the mount leaves none. local is this PC's consent, to compare with the hub's.
export function noteFor(action: ConsentAction, outcome: Outcome, local: boolean | undefined): Note | null {
  if ('reason' in outcome) return { text: DONE.rejected, alert: true };
  if (action === 'guild_consent_status') return null;
  const r = fields(outcome.reply), state = String(r.state), hub = state === 'ready' && action === 'guild_consent_check' ? hubHas(r.consents) : undefined;
  if (hub !== undefined) return hub === null ? { text: DONE.check_unreadable, alert: true }
    : hub === local ? { text: `The guild hub and this PC agree: sharing is ${hub ? 'on' : 'off'}.`, alert: false } : { text: DONE[hub ? 'hub_only' : 'local_only'], alert: true };
  const done = action === 'guild_consent_grant' && state === 'granted' ? 'granted' : action !== 'guild_consent_revoke' ? null
    : state === 'revoked' || state === 'revoked_local' ? state : state === 'error' ? 'revoke_error' : null;
  if (done) return { text: DONE[done], alert: done === 'revoke_error' };
  // member_pending is the engine's own state for a 403 member_pending only; a refused reply from the hub carries its http_status.
  const reason = String(r.reason), http = r.http_status, code = state === 'member_pending' ? (reason === state && (http === undefined || http === 403) ? state : '')
    : ['unknown', 'not_paired', 'key_corrupt', 'key_unavailable'].includes(state) ? state
    : state === 'refused' && http !== undefined ? (HUB.includes(`${String(http)} ${reason}`) ? reason : '') : ['refused', 'error'].includes(state) && LOCAL.includes(reason) ? reason : '';
  return { text: Object.hasOwn(SAID, code) ? SAID[code] : state === 'error' ? SAID.error : GENERIC, alert: true };
}

// What a grant or revoke answer proves about this PC, when the status read after it fails or can't be trusted.
const PROVEN: Record<string, Pick<Status, 'on' | 'pending'>> = { 'guild_consent_grant granted': { on: true, pending: false },
  'guild_consent_revoke revoked': { on: false, pending: false }, 'guild_consent_revoke revoked_local': { on: false, pending: true } };
export function settle(old: Consent, action: ConsentAction, outcome: Outcome, reread: Outcome | null, preview: Outcome | null): Consent {
  const mount = action === 'guild_consent_status', reply = fields(replyOf(outcome)), proof = `${action} ${String(reply.state)}`;
  const fresh = readStatus(replyOf(mount ? outcome : reread));
  const status = fresh ?? (!mount && old.status && Object.hasOwn(PROVEN, proof) ? { ...old.status, ...PROVEN[proof] } : old.status);
  const hub = action === 'guild_consent_check' ? (reply.state === 'ready' ? hubHas(reply.consents) : old.hub) : mount ? old.hub : null;
  // revoked_local proves the hub revoke is owed, even when the pending file couldn't be written and the re-read says not pending.
  const retry = proof === 'guild_consent_revoke revoked_local' || (proof !== 'guild_consent_revoke revoked' && proof !== 'guild_consent_grant granted' && old.retry);
  return { ...old, status, hub, retry, preview: mount ? readPreview(replyOf(preview)) : old.preview, note: noteFor(action, outcome, status?.on),
    busy: false, confirm: false, ack: proof === 'guild_consent_grant granted' ? false : old.ack };
}
