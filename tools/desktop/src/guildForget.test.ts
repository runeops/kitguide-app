import { describe, expect, it } from 'vitest';
import { CLEAR, DONE, FORGET, ITEM, LINE, SAID, START, readStatus, receiptOf, said, settle, type Forget, type Outcome } from './guildForget.ts';

const ID = '0123456789abcdef0123456789abcdef', AT = Date.parse('2026-12-07T18:00:00Z');
const raw = { state: 'ready', reason: null, configured: true, paired: true, key: 'present', pending_forget: false, receipt: null };
const ok = (reply: unknown): Outcome => ({ reply });
const loaded: Forget = { ...START, status: { configured: true, paired: true, key: 'present', pending: false, receipt: null } };
const unpaired = { ...raw, paired: false, key: 'none', receipt: { kind: 'self_forget', receipt_id: ID, at: AT } };
const RECEIPT_FILE = 'guild-forget-receipt.json';

describe('readStatus and receiptOf trust only the known words', () => {
  it('reads a status with every field typed, and nothing else', () => {
    expect(readStatus(raw)).toEqual({ configured: true, paired: true, key: 'present', pending: false, receipt: null });
    expect(readStatus(unpaired)?.receipt).toEqual({ receipt_id: ID, at: AT });
    expect(readStatus({ ...raw, state: 'off', reason: 'hub_not_configured', configured: false, paired: false, key: 'unavailable', pending_forget: 'unreadable' }))
      .toEqual({ configured: false, paired: false, key: 'unavailable', pending: 'unreadable', receipt: null });
    for (const bad of [null, [], 'ready', {}, { ...raw, configured: 'true' }, { ...raw, paired: 1 }, { ...raw, key: 'PRESENT' }, { ...raw, pending_forget: 'yes' }, { ...raw, pending_forget: null },
      { ...raw, state: 'error' }, { ...raw, state: 'off' }, { ...raw, configured: false }, { ...raw, receipt: undefined }, { ...raw, receipt: {} }, { ...raw, receipt: 'x' },
      { ...unpaired, paired: true }, { ...unpaired, receipt: { ...unpaired.receipt, kind: 'officer_forget' } }, { ...unpaired, receipt: { ...unpaired.receipt, guild_id: 'g' } },
      { ...unpaired, receipt: { ...unpaired.receipt, at: -1 } }, { ...unpaired, receipt: { ...unpaired.receipt, receipt_id: ID.toUpperCase() } }]) expect(readStatus(bad)).toBeNull();
    for (const state of ['ERROR', undefined, null, '__proto__']) expect(readStatus({ ...raw, state })).toBeNull();
  });
  it('rejects paired with any key but present, the contradiction the engine never sends', () => {
    for (const key of ['none', 'corrupt', 'unavailable']) for (const base of [raw, { ...raw, state: 'off', reason: 'hub_not_configured', configured: false }, { ...raw, pending_forget: true }]) {
      expect(readStatus({ ...base, key })).toBeNull();
      expect(readStatus({ ...base, key, paired: false })).toMatchObject({ paired: false, key });
    }
    expect(readStatus({ ...raw, state: 'off', reason: 'hub_not_configured', configured: false })).toMatchObject({ paired: true, key: 'present' });
    expect(settle(START, 'guild_forget_status', ok({ ...raw, key: 'none' }), null).status).toBeNull();
  });
  it('a receipt is 32 lowercase hex and a safe epoch ms a Date can show', () => {
    expect([receiptOf(ID, 0), receiptOf(ID, 8.64e15)]).toEqual([{ receipt_id: ID, at: 0 }, { receipt_id: ID, at: 8.64e15 }]);
    for (const [id, at] of [[ID.slice(1), AT], [`${ID}\n`, AT], [`${ID}0`, AT], [ID.replace('0', 'g'), AT], [1, AT], [ID, -1], [ID, 1.5], [ID, '1'], [ID, NaN], [ID, 8.64e15 + 1], [ID, null]])
      expect(receiptOf(id, at)).toBeNull();
  });
});

describe('said tells what happened in calm sentences, never a code, a file name or a rejection text', () => {
  const forget = (reply: object) => said('guild_forget', ok(reply));
  it('forgotten, forgotten_unrecognized, pending and cleared_local', () => {
    expect(forget({ state: 'forgotten', reason: null, receipt_id: ID, at: AT })).toEqual({ note: { text: DONE.forgotten, alert: false }, clear: false, unsaved: null });
    expect(forget({ state: 'forgotten_unrecognized', reason: 'auth_invalid', http_status: 401 }).note).toEqual({ text: DONE.forgotten_unrecognized, alert: false });
    expect(DONE.forgotten_unrecognized).toMatch(/no longer recognizes this PC.*no receipt.*cleared/);
    for (const [http_status, reason] of [[0, 'network_error'], [503, 'unavailable'], [401, 'auth_stale']] as const)
      expect(forget({ state: 'pending', reason, http_status, next: 'retry' })).toEqual({ note: { text: DONE.pending, alert: true }, clear: true, unsaved: null });
    expect(said('guild_forget_clear_local', ok({ state: 'cleared_local', reason: null }))).toEqual({ note: { text: DONE.cleared_local, alert: false }, clear: false, unsaved: null });
    expect([said('guild_forget_clear_local', ok({ state: 'forgotten' })).note?.text, forget({ state: 'cleared_local' }).note?.text]).toEqual([SAID.error, SAID.error]); // another action's word
  });
  it('a partial wipe names each item it could not clear, never a clean wipe, and keeps an unsaved receipt', () => {
    const files = Object.keys(ITEM), wiped = forget({ state: 'wipe_incomplete', reason: 'partial_wipe', hub: 'unrecognized', failed: [...files, files[0], '__proto__', 'constructor', 'C:\\x\\é<b>.json'] });
    expect(wiped).toMatchObject({ clear: true, unsaved: null, note: { alert: true } });
    expect(wiped.note?.text).toBe(`The guild hub no longer recognizes this PC, but Kitguide couldn't clear ${new Intl.ListFormat('en').format([...Object.values(ITEM), 'another saved guild file'])} on this PC, so it is not fully cleared. Clear this PC only tries again.`);
    expect(wiped.note?.text).not.toMatch(/\.json|device_key|proto|constructor|<b>/);
    const local = said('guild_forget_clear_local', ok({ state: 'wipe_incomplete', reason: 'partial_wipe', failed: ['device_key'] }));
    expect([local.note?.text, local.clear]).toEqual(["Kitguide couldn't clear this PC's device key on this PC, so it is not fully cleared. Clear this PC only tries again.", true]);
    expect(forget({ state: 'wipe_incomplete', failed: 'device_key' }).note?.text).toMatch(/^Kitguide couldn't clear some guild data on this PC, so it is not fully cleared/);
    const hub = forget({ state: 'wipe_incomplete', reason: 'partial_wipe', hub: 'forgotten', failed: ['guild-pairing.json'], receipt_id: ID, at: AT });
    expect(hub).toMatchObject({ clear: true, unsaved: { receipt_id: ID, at: AT }, note: { text: expect.stringMatching(/^The guild hub forgot you, but Kitguide couldn't clear the saved guild pairing/) } });
    expect(forget({ state: 'wipe_incomplete', reason: 'partial_wipe', hub: 'forgotten', failed: [RECEIPT_FILE], receipt_id: ID, at: AT }))
      .toEqual({ note: { text: DONE.unsaved, alert: true }, clear: false, unsaved: { receipt_id: ID, at: AT } }); // only the receipt: the wipe itself was clean
    expect(forget({ state: 'wipe_incomplete', hub: 'unrecognized', failed: [RECEIPT_FILE], receipt_id: ID, at: AT }).unsaved).toBeNull(); // a receipt only with a confirmed forget
  });
  it('forget_state_unreadable says nothing was sent and what could not be cleared', () => {
    expect(forget({ state: 'error', reason: 'forget_state_unreadable', failed: [RECEIPT_FILE] })).toEqual({ clear: true, unsaved: null,
      note: { text: `${SAID.forget_state_unreadable} It couldn't clear the leave and forget me receipt. Clear this PC only tries again.`, alert: true } });
    expect(forget({ state: 'error', reason: 'forget_state_unreadable' }).note?.text).toBe(`${SAID.forget_state_unreadable} Clear this PC only tries again.`);
  });
  it('refusals and local codes, read with Object.hasOwn; a rejection (the busy error) is a calm note', () => {
    for (const state of ['hub_not_configured', 'not_paired', 'key_corrupt', 'key_unavailable']) expect(forget({ state, reason: state }).note).toEqual({ text: SAID[state], alert: true });
    expect([forget({ state: 'hub_not_configured' }).clear, forget({ state: 'key_corrupt' }).clear, forget({ state: 'not_paired' }).clear, forget({ state: 'key_unavailable' }).clear]).toEqual([true, true, false, false]);
    expect(forget({ state: 'refused', reason: 'confirm_required' })).toEqual({ note: { text: SAID.confirm_required, alert: true }, clear: false, unsaved: null });
    expect(forget({ state: 'refused', reason: 'state_busy' }).note?.text).toBe(SAID.state_busy);
    expect(forget({ state: 'refused', reason: 'not_https', next: 'clear_local' })).toMatchObject({ note: { text: SAID.gate }, clear: true });
    for (const http_status of [400, 404, 405, 413, 403]) expect(forget({ state: 'refused', reason: 'confirm_required', http_status })).toMatchObject({ note: { text: SAID.hub }, clear: true });
    for (const reason of ['__proto__', 'constructor', 'toString', 'hub', 'gate']) expect(forget({ state: 'refused', reason }).note?.text).toBe(SAID.gate);
    expect([forget({ state: 'error', reason: 'state_busy' }).note?.text, forget({ state: 'error', reason: 'forget_failed' }).note?.text, forget({ state: '__proto__' }).note?.text]).toEqual([SAID.state_busy, SAID.error, SAID.error]);
    expect(said('guild_forget', { reason: new Error('An action is still running. Wait for its result.') })).toEqual({ note: { text: DONE.rejected, alert: false }, clear: false, unsaved: null });
    expect(DONE.rejected).not.toMatch(/clear|wipe|forgot/i);
    for (const text of [...Object.values(SAID), ...Object.values(DONE), ...Object.values(LINE), ...Object.values(ITEM), CLEAR, FORGET.lead, ...FORGET.items, FORGET.discord, FORGET.backup])
      expect(text).not.toMatch(/!|\bMember\b|\b[a-z]+_[a-z_]+\b|\.json/);
  });
});

describe('settle', () => {
  it('the mount keeps the status it read; a failed or untrusted read leaves nothing to show', () => {
    expect(settle(START, 'guild_forget_status', ok(raw), null)).toEqual({ ...START, status: loaded.status });
    for (const bad of [{ reason: 'busy' }, ok(null), ok({ ...raw, key: 'x' })]) expect(settle(START, 'guild_forget_status', bad as Outcome, null).status).toBeNull();
  });
  it('after a write a fresh re-read wins, and a failed one falls back to what the answer itself proves', () => {
    const forgotten = ok({ state: 'forgotten', reason: null, receipt_id: ID, at: AT, guild_id: 'g' }), gone = { paired: false, key: 'none', pending: false };
    expect(settle({ ...loaded, ask: 'forget', busy: true }, 'guild_forget', forgotten, { reason: 'busy' })).toMatchObject({ busy: false, ask: null, status: { ...gone, configured: true, receipt: { receipt_id: ID, at: AT } } });
    expect(settle(loaded, 'guild_forget', forgotten, ok(unpaired)).status?.receipt).toEqual({ receipt_id: ID, at: AT });
    expect(settle(loaded, 'guild_forget', ok({ state: 'forgotten_unrecognized', reason: 'auth_invalid' }), ok(null)).status).toMatchObject({ ...gone, receipt: null });
    expect(settle(loaded, 'guild_forget_clear_local', ok({ state: 'cleared_local' }), { reason: 'x' }).status).toMatchObject({ ...gone, receipt: null });
    for (const state of ['pending', 'hub_not_configured']) expect(settle(loaded, 'guild_forget', ok({ state }), null).status).toMatchObject({ paired: true, pending: true });
    for (const state of ['refused', 'error', 'cleared_local']) expect(settle(loaded, 'guild_forget', ok({ state }), null).status).toEqual(loaded.status);
    expect(settle(loaded, 'guild_forget', ok({ state: 'pending' }), ok(raw)).status?.pending).toBe(false); // a fresh read wins
    const unsaved = settle(loaded, 'guild_forget', ok({ state: 'wipe_incomplete', hub: 'forgotten', failed: [RECEIPT_FILE], receipt_id: ID, at: AT }), null);
    expect([unsaved.unsaved, settle(unsaved, 'guild_forget_status', ok(raw), null).unsaved, settle(unsaved, 'guild_forget_clear_local', ok({ state: 'cleared_local' }), null).unsaved]).toEqual([{ receipt_id: ID, at: AT }, { receipt_id: ID, at: AT }, null]);
  });
  it('a partial wipe with a failed re-read keeps only what it proves: paired only if both the key and the pairing are left', () => {
    const pending = { ...loaded, status: { ...loaded.status!, pending: true } }, wipe = (failed: unknown, old: Forget = pending, action: 'guild_forget' | 'guild_forget_clear_local' = 'guild_forget_clear_local') =>
      settle(old, action, ok({ state: 'wipe_incomplete', reason: 'partial_wipe', failed }), { reason: 'busy' }).status;
    expect(wipe(['guild-sharing-state.json'])).toEqual({ configured: true, paired: false, key: 'none', pending: true, receipt: null }); // the key went: no Retry
    expect(wipe(['device_key'])).toMatchObject({ paired: false, key: 'present', pending: true }); // the pairing went
    expect(wipe(['device_key', 'guild-pairing.json'])).toEqual(pending.status); // both left: still paired, still pending
    expect(wipe(['guild-pairing.json'], loaded)).toMatchObject({ paired: false, key: 'none', pending: false }); // no marker: none rewritten
    expect(wipe(['guild-sharing-state.json'], pending, 'guild_forget')).toMatchObject({ paired: false, pending: false }); // the hub answered, its marker removed
    expect(wipe(['guild-forget-pending.json', 'device_key'], loaded, 'guild_forget')).toMatchObject({ paired: false, key: 'present', pending: true });
    expect(wipe('device_key')).toMatchObject({ paired: false, key: 'none' }); // an untyped list proves nothing kept
    const gone = { ...START, status: readStatus({ ...unpaired, key: 'corrupt', pending_forget: true }) };
    expect([wipe([RECEIPT_FILE], gone)?.receipt, wipe(['device_key'], gone)?.receipt, wipe(['device_key'], gone)?.key]).toEqual([{ receipt_id: ID, at: AT }, null, 'corrupt']);
    for (const failed of [['guild-sharing-state.json'], ['device_key'], [RECEIPT_FILE]]) expect(readStatus({ ...raw, ...wipe(failed), pending_forget: true })).not.toBeNull(); // a status the engine could send
  });
});
