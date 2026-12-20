import { expect, it } from 'vitest';
import { SAID, START, noteFor, readStatus, retryAt, settle, type PairingAction } from './guildPairing.ts';

const NOW = Date.parse('2026-12-07T18:00:00Z'), GENERIC = "The guild hub didn't accept this. Try again later, or ask a guild officer.";
const reply = (fields: object) => ({ reply: { state: 'refused', reason: null, next: null, member_status: null, retry_after_s: null, ...fields } });
const note = (action: PairingAction, fields: object) => noteFor(action, reply(fields), NOW);
const READY = { state: 'ready', reason: null, configured: true, guild_id: null, key: 'none' };

it('readStatus trusts a status only with a configured flag and one of the four key words', () => {
  expect(readStatus(READY)).toEqual({ configured: true, guildId: '', key: 'none' });
  expect(readStatus({ ...READY, state: 'off', reason: 'hub_not_configured', configured: false, guild_id: 'a'.repeat(32), key: 'corrupt' })).toEqual({ configured: false, guildId: 'a'.repeat(32), key: 'corrupt' });
  expect(readStatus({ ...READY, guild_id: 7 })?.guildId).toBe('');
  for (const bad of [null, undefined, 'ready', 3, [], {}, { ...READY, configured: 'yes' }, { ...READY, key: 'lost' }, { ...READY, key: undefined }]) expect(readStatus(bad)).toBeNull();
});
it('the status read leaves no note; any rejection is one fixed sentence, never its text', () => {
  expect(noteFor('guild_pairing_status', { reply: READY }, NOW)).toBeNull();
  for (const action of ['guild_pairing_status', 'guild_pairing_pair', 'guild_pairing_begin_url'] as const)
    for (const reason of ['Another action is running.', new Error('Traceback secret'), { code: 'engine_stopped', message: 'x' }]) expect(noteFor(action, { reason }, NOW)).toEqual({ text: SAID.rejected, alert: true });
});
it('paired names the member status; unknown offers Check pairing; the same code is kept for retry_same_code and key_rotated', () => {
  const paired = 'This PC is paired with your guild.';
  expect(note('guild_pairing_pair', { state: 'paired', member_status: 'pending' })).toEqual({ text: `${paired} Your guild membership is waiting for approval.`, alert: false });
  expect(['active', 'suspended', 'odd'].map(member_status => note('guild_pairing_check', { state: 'paired', member_status })?.text))
    .toEqual([`${paired} Your guild membership is active.`, `${paired} Your guild membership is suspended. Ask a guild officer.`, paired]);
  expect(note('guild_pairing_pair', { state: 'unknown', reason: 'network_error', next: 'check' })).toEqual({ text: "Kitguide didn't get an answer from the guild hub. Check whether this PC is paired.", alert: true, check: true });
  expect(note('guild_pairing_check', { state: 'not_paired', reason: 'auth_invalid', next: 'retry_same_code' })).toEqual({ text: "This PC isn't paired yet. Try again with the same pairing code within 10 minutes.", alert: true });
  expect(note('guild_pairing_pair', { state: 'key_rotated', reason: 'device_key_reused', next: 'pair_again_same_code' })).toEqual({ text: 'Kitguide made a new guild key for this PC. Pair again with the same pairing code.', alert: false, check: false });
});
it('rate_limited gives the local time from retry_after_s, up to a day; anything else says later', () => {
  const at = (s: number) => new Date(NOW + s * 1000).toLocaleString(undefined, { weekday: 'short', hour: 'numeric', minute: '2-digit' });
  expect(note('guild_pairing_pair', { reason: 'rate_limited', retry_after_s: 900 })).toEqual({ text: `Pairing is full for now. Try again after ${at(900)}.`, alert: true });
  expect([retryAt(86400, NOW), retryAt(0, NOW)]).toEqual([at(86400), at(0)]);
  for (const bad of [null, undefined, '900', -1, 86401, NaN, Infinity]) expect(retryAt(bad, NOW)).toBe('');
  expect(note('guild_pairing_pair', { reason: 'rate_limited', retry_after_s: 90000 })?.text).toBe('Pairing is full for now. Try again later.');
});
it('every typed state and refusal the bridge returns is a calm sentence; unknown codes get the generic one, never the code', () => {
  const [B, P, C] = ['guild_pairing_begin_url', 'guild_pairing_pair', 'guild_pairing_check'] as const; // [action, state, reason, SAID key]
  const cases: [PairingAction, string, string | null, string][] = [[B, 'opened', null, 'opened'], [B, 'ready', null, 'browser_failed'], [B, 'refused', 'url_invalid', 'url_invalid'],
    [B, 'error', 'browser_failed', 'browser_failed'], [B, 'refused', 'invite_invalid', 'invite_invalid'], [P, 'refused', 'hub_not_configured', 'hub_not_configured'],
    ...['guild_invalid', 'pairing_code_invalid', 'pairing_invalid', 'guild_frozen', 'guild_closed', 'member_suspended', 'state_busy'].map((r): [PairingAction, string, string, string] => [P, 'refused', r, r]),
    [P, 'key_corrupt', 'key_corrupt', 'key_corrupt'], [P, 'key_unavailable', 'key_unavailable', 'key_unavailable'], [C, 'no_key', 'no_key', 'no_key'], [C, 'not_paired', 'no_guild', 'no_guild'],
    [C, 'revoked', null, 'revoked'], [P, 'error', 'pairing_failed', 'error'], [P, 'error', 'state_busy', 'state_busy'], [P, 'error', 'pairing_state_unreadable', 'error'],
    ['guild_pairing_clear_key', 'cleared', null, 'cleared'], ['guild_pairing_clear_key', 'refused', 'key_not_corrupt', 'key_not_corrupt']];
  for (const [action, state, reason, key] of cases) expect(note(action, { state, reason, url: 'https://hub.example.org/x?invite_code=SYNTH' })?.text, `${state} ${reason}`).toBe(SAID[key]);
  for (const fields of [{ reason: 'kind_invalid' }, { reason: 'unrecognized_error' }, { reason: 'confirm_required' }, { state: 'weird' }, { state: undefined, reason: undefined }])
    expect(note('guild_pairing_pair', fields)?.text).toBe(GENERIC);
  expect(noteFor('guild_pairing_pair', { reply: null }, NOW)?.text).toBe(GENERIC);
  for (const text of Object.values(SAID)) expect(text).toMatch(/^[A-Z][^_!]*[.]$/);
  expect([note(B, { state: 'opened' })?.alert, note('guild_pairing_clear_key', { state: 'cleared' })?.alert, note(C, { state: 'revoked' })?.alert]).toEqual([false, false, true]);
});
it('settle prefills an empty guild id from a fresh status and keeps the old status and the typed code when a re-read fails', () => {
  const saved = { ...READY, guild_id: 'b'.repeat(32), key: 'present' }, first = settle({ ...START, busy: true }, 'guild_pairing_status', { reply: saved }, null, NOW);
  expect(first).toEqual({ ...START, status: { configured: true, guildId: 'b'.repeat(32), key: 'present' }, form: { ...START.form, guildId: 'b'.repeat(32) } });
  const typed = { ...first, busy: true, form: { guildId: 'c'.repeat(32), invite: '', code: 'ABCD-EFGH-JKMN', ack: true } };
  const lost = settle(typed, 'guild_pairing_pair', reply({ state: 'unknown', next: 'check' }), { reason: 'busy' }, NOW);
  expect([lost.status, lost.form, lost.busy, lost.note?.check]).toEqual([first.status, typed.form, false, true]);
  expect(settle(START, 'guild_pairing_status', { reason: 'gone' }, null, NOW).status).toBeNull(); // a failed first read shows nothing
});
it('when the re-read fails, the key state an action answer proves still drives the view; the corrupt sentence is not shown twice', () => {
  const old = { ...START, busy: true, status: { configured: true, guildId: 'b'.repeat(32), key: 'present' as const } };
  const after = (action: PairingAction, state: string, fresh?: object) => settle(old, action, reply({ state, reason: state }), fresh ? { reply: fresh } : { reason: 'busy' }, NOW);
  const cases: [PairingAction, string, string][] = [['guild_pairing_pair', 'key_corrupt', 'corrupt'], ['guild_pairing_check', 'key_corrupt', 'corrupt'], ['guild_pairing_pair', 'key_unavailable', 'unavailable'],
    ['guild_pairing_check', 'no_key', 'none'], ['guild_pairing_clear_key', 'cleared', 'none'], ['guild_pairing_pair', 'key_rotated', 'present'], ['guild_pairing_pair', 'refused', 'present'], ['guild_pairing_pair', 'constructor', 'present']];
  for (const [action, state, key] of cases) expect(after(action, state).status, state).toEqual({ ...old.status, key });
  expect([after('guild_pairing_pair', 'key_corrupt').note, after('guild_pairing_pair', 'key_corrupt', { ...READY, key: 'present' }).status?.key]).toEqual([null, 'present']); // a fresh read wins
  expect(after('guild_pairing_pair', 'key_corrupt', { ...READY, key: 'present' }).note?.text).toBe(SAID.key_corrupt);
  expect([note('guild_pairing_pair', { state: 'paired', member_status: 'toString' })?.text, note('guild_pairing_pair', { reason: 'constructor' })?.text]).toEqual(['This PC is paired with your guild.', GENERIC]);
});
