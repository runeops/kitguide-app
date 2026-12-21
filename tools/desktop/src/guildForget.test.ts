import { describe, expect, it } from 'vitest';
import { CLEAR, DONE, FORGET, ITEM, LINE, SAID, START, readStatus, receiptOf, said, settle, view, type Forget, type ForgetAction, type Outcome, type Status } from './guildForget.ts';

const ID = '0123456789abcdef0123456789abcdef', AT = Date.parse('2026-12-07T18:00:00Z'), R = { receipt_id: ID, at: AT }, SAVED = { kind: 'self_forget', ...R };
const OLD_R = { receipt_id: 'f'.repeat(32), at: 0 }, RECEIPT_FILE = 'guild-forget-receipt.json', BUSY = new Error('An action is still running. Wait for its result.');
const raw = { state: 'ready', reason: null, configured: true, paired: true, key: 'present', pending_forget: false, receipt: null };
const ok = (reply: unknown): Outcome => ({ reply });
const unpaired = { ...raw, paired: false, key: 'none', receipt: SAVED };
// M1: every raw combination of the listed values, 2 x 2 x 2 x 4 x 3 x 2 = 192 replies.
const RAW = ['ready', 'off'].flatMap(state => [true, false].flatMap(configured => [true, false].flatMap(paired => ['none', 'present', 'corrupt', 'unavailable'].flatMap(key =>
  [false, true, 'unreadable'].flatMap(pending_forget => [null, SAVED].map(receipt => ({ state, reason: null, configured, paired, key, pending_forget, receipt })))))));
const CELLS = RAW.map(readStatus).filter((s): s is Status => s !== null);

describe('4.1 readStatus accepts exactly V1 to V7', () => {
  it('M1: 54 of the 192 raw replies, exactly the ones V2 and V7 allow; R1: paired with any key but present is never a status', () => {
    expect(RAW).toHaveLength(192);
    for (const reply of RAW) expect(readStatus(reply) !== null).toBe((reply.state === 'ready') === reply.configured && (!reply.paired || (reply.key === 'present' && reply.receipt === null)));
    expect(CELLS).toHaveLength(54);
    expect(readStatus({ ...unpaired, state: 'off', configured: false, pending_forget: 'unreadable', extra: 1 })).toEqual({ configured: false, paired: false, key: 'none', pending: 'unreadable', receipt: R });
    for (const key of ['none', 'corrupt', 'unavailable']) expect(RAW.filter(r => r.paired && r.key === key).map(readStatus)).toEqual(Array(24).fill(null));
  });
  it('the malformed values are never a status', () => {
    for (const bad of [null, [], 'ready', {}, { ...raw, configured: 'true' }, { ...raw, paired: 1 }, { ...raw, key: 'PRESENT' }, { ...raw, pending_forget: 'yes' }, { ...raw, pending_forget: null },
      { ...raw, state: 'error' }, { ...raw, state: '__proto__' }, { ...raw, receipt: undefined }, { ...raw, receipt: {} }, { ...raw, receipt: 'x' }, { ...unpaired, receipt: [SAVED] },
      { ...unpaired, receipt: { ...SAVED, kind: 'officer_forget' } }, { ...unpaired, receipt: { ...SAVED, guild_id: 'g' } }, { ...unpaired, receipt: { ...SAVED, at: -1 } },
      { ...unpaired, receipt: { ...SAVED, at: 8.64e15 + 1 } }, { ...unpaired, receipt: { ...SAVED, receipt_id: ID.toUpperCase() } }]) expect(readStatus(bad)).toBeNull();
  });
  it('a receipt is 32 lowercase hex and a safe epoch ms in [0, 8.64e15]', () => {
    expect([receiptOf(ID, 0), receiptOf(ID, 8.64e15)]).toEqual([{ receipt_id: ID, at: 0 }, { receipt_id: ID, at: 8.64e15 }]);
    for (const [id, at] of [[ID.slice(1), AT], [`${ID}\n`, AT], [`${ID}0`, AT], [ID.replace('0', 'g'), AT], [1, AT], [ID, -1], [ID, 1.5], [ID, '1'], [ID, NaN], [ID, 8.64e15 + 1], [ID, null]])
      expect(receiptOf(id, at)).toBeNull();
  });
});

// 4.2 verbatim: paired, configured, key, pending, lines, Leave, Retry, Clear. "either" is both configured values; "unpaired" is "receipt" with a saved receipt and pending false.
const TABLE = `yes yes present false ready yes no no|yes yes present true ready,pending no yes yes|yes yes present unreadable ready,unreadable no no yes
yes no present false no_hub no no yes|yes no present true no_hub,pending no no yes|yes no present unreadable no_hub,unreadable no no yes
no either none false unpaired no no no|no either none true unpaired,pending no no yes|no either none unreadable unpaired,unreadable no no yes
no either present false leftover no no yes|no either present true leftover,pending no no yes|no either present unreadable leftover,unreadable no no yes
no either corrupt false corrupt no no yes|no either corrupt true corrupt,pending no no yes|no either corrupt unreadable corrupt,unreadable no no yes
no either unavailable false unavailable no no no|no either unavailable true unavailable,pending no no yes|no either unavailable unreadable unavailable,unreadable no no yes`
  .split(/[|\n]/).map(row => row.split(' '));
const named = (text?: string | null) => Object.keys(LINE).find(k => LINE[k as keyof typeof LINE] === text);

describe('4.2 view over the 54 cells', () => {
  it('M2: every cell matches its table row, with exactly one headline, the key line, the pending line and the actions', () => {
    for (const s of CELLS) {
      const rows = TABLE.filter(([p, c, key, pending]) => p === (s.paired ? 'yes' : 'no') && (c === 'either' || c === (s.configured ? 'yes' : 'no')) && key === s.key && pending === String(s.pending));
      expect(rows).toHaveLength(1);
      const [, , , , lines, leave, retry, clear] = rows[0], v = view(s, null), head = s.receipt && s.pending === false && lines === 'unpaired' ? 'receipt' : lines.split(',')[0];
      expect([named(v.head), named(v.pending?.text) ?? null, v.leave, v.retry, v.clear, v.again, v.receipt]).toEqual([head, lines.split(',')[1] ?? null, leave === 'yes', retry === 'yes', clear === 'yes', false, s.receipt]);
      if (s.key === 'corrupt' || s.key === 'unavailable') expect(v.head).toBe(LINE[s.key]);
      expect(v.pending).toEqual(s.pending === true ? { text: LINE.pending, alert: false } : s.pending === 'unreadable' ? { text: LINE.unreadable, alert: true } : null);
      if (!s.paired) expect([view({ ...s, configured: !s.configured }, null), v.leave || v.retry]).toEqual([v, false]);
      expect(v.clear).toBe(s.pending !== false || (s.paired && !s.configured) || (!s.paired && (s.key === 'corrupt' || s.key === 'present')));
      expect(view(s, null, true).clear).toBe(true);
    }
    expect(CELLS.filter(s => s.key === 'corrupt' || s.key === 'unavailable')).toHaveLength(24);
    expect(new Set(CELLS.map(s => JSON.stringify(view(s, null)))).size).toBe(30);
  });
  it('R2a and R3a: unpaired with a corrupt or unreachable key says so beside any pending line, offering Clear only', () => {
    for (const key of ['corrupt', 'unavailable'] as const) for (const pending of [false, true, 'unreadable'] as const) {
      const v = view({ configured: true, paired: false, key, pending, receipt: null }, null);
      expect([v.head, v.pending?.text, v.leave, v.retry, v.clear]).toEqual([LINE[key], pending === true ? LINE.pending : pending ? LINE.unreadable : undefined, false, false, key === 'corrupt' || pending !== false]);
    }
  });
  it('with no status: the receipt in memory, Clear only if the answer offers it, and Check again', () => {
    expect(view(null, R, true)).toEqual({ head: null, pending: null, receipt: R, leave: false, retry: false, clear: true, again: true });
    expect(view(null, null)).toMatchObject({ receipt: null, clear: false, again: true });
    expect(view({ configured: true, paired: false, key: 'none', pending: false, receipt: null }, R)).toMatchObject({ head: LINE.receipt, receipt: R });
  });
});

// M3: 4.3 rows. [id, action, answer, proven status, receipt in memory after, note before the receipt sentences, alert, offers Clear]
const PAIRED: Status = { configured: true, paired: true, key: 'present', pending: true, receipt: null }, GONE: Status = { configured: true, paired: false, key: 'none', pending: false, receipt: null };
const ASKED = PAIRED, NO_HUB = { ...PAIRED, configured: false }, F = 'guild_forget', C = 'guild_forget_clear_local', SAME = 'unchanged';
const wiped = (hub: string, failed: string[], extra = {}) => ok({ state: 'wipe_incomplete', reason: 'partial_wipe', hub, failed, ...extra });
const M3: [string, ForgetAction, Outcome, Status | null, Forget['receipt'] | typeof SAME, string, boolean, boolean][] = [
  ['F1', F, { reason: BUSY }, null, SAME, DONE.rejected, false, false],
  ['F2', F, ok({ state: 'forgotten', reason: null, ...R, guild_id: 'g1', discord_id: '42' }), { ...GONE, receipt: R }, R, DONE.forgotten, false, false],
  ['F3', F, ok({ state: 'forgotten', reason: null, receipt_id: ID, at: 8.64e15 + 1 }), GONE, null, `${DONE.forgotten} ${DONE.unshown}`, true, false],
  ['F4', F, ok({ state: 'forgotten_unrecognized', reason: 'auth_invalid', http_status: 401 }), GONE, null, DONE.forgotten_unrecognized, false, false],
  ['F5', F, wiped('forgotten', [RECEIPT_FILE], R), GONE, R, DONE.forgotten, false, false],
  ['F6', F, wiped('forgotten', ['guild-pairing.json'], R), null, R, "The guild hub forgot you, but Kitguide couldn't clear the saved guild pairing on this PC, so it is not fully cleared. Clear this PC only tries again.", true, true],
  ['F7', F, wiped('unrecognized', [RECEIPT_FILE], R), null, null, "The guild hub no longer recognizes this PC, but Kitguide couldn't clear the leave and forget me receipt on this PC, so it is not fully cleared. Clear this PC only tries again.", true, true],
  ['F8', F, ok({ state: 'pending', reason: 'network_error', http_status: 0, next: 'retry' }), ASKED, null, DONE.pending, true, true],
  ['F9', F, ok({ state: 'refused', reason: 'member_suspended', http_status: 403 }), ASKED, null, SAID.hub, true, true],
  ['F10a', F, ok({ state: 'hub_not_configured', reason: 'hub_not_configured', next: 'clear_local' }), NO_HUB, null, SAID.hub_not_configured, true, true],
  ['F10b', F, ok({ state: 'refused', reason: 'not_paired', next: 'clear_local' }), NO_HUB, null, SAID.gate, true, true],
  ['F11a', F, ok({ state: 'refused', reason: 'confirm_required' }), null, null, SAID.confirm_required, true, false],
  ['F11b', F, ok({ state: 'refused', reason: '__proto__' }), null, null, SAID.gate, true, true],
  ['F12', F, ok({ state: 'not_paired', reason: 'not_paired' }), null, null, SAID.not_paired, true, false],
  ['F13', F, ok({ state: 'key_corrupt', reason: 'key_corrupt' }), null, null, SAID.key_corrupt, true, true],
  ['F14', F, ok({ state: 'key_unavailable', reason: 'key_unavailable' }), null, null, SAID.key_unavailable, true, false],
  ['F15', F, ok({ state: 'error', reason: 'forget_state_unreadable', failed: [RECEIPT_FILE] }), null, null, `${SAID.forget_state_unreadable} It couldn't clear the leave and forget me receipt. Clear this PC only tries again.`, true, true],
  ['F16a', F, ok({ state: 'error', reason: 'state_busy' }), null, null, SAID.state_busy, true, false],
  ['F16b', F, ok({ state: 'cleared_local', reason: null }), null, null, SAID.error, true, false],
  ['F16c', F, ok(null), null, null, SAID.error, true, false],
  ['C1', C, { reason: BUSY }, null, SAME, DONE.rejected, false, false],
  ['C2', C, ok({ state: 'cleared_local', reason: null }), GONE, SAME, DONE.cleared_rest, false, false],
  ['C3', C, wiped('forgotten', ['guild-pairing.json', 'device_key']), null, SAME, "Kitguide couldn't clear the saved guild pairing and this PC's device key on this PC, so it is not fully cleared. Clear this PC only tries again.", true, true],
  ['C4a', C, ok({ state: 'refused', reason: 'not_https' }), null, SAME, SAID.gate, true, false],
  ['C4b', C, ok({ state: 'forgotten', reason: null, ...R }), null, SAME, SAID.error, true, false],
];
const TRUSTED = { ...raw, paired: false, key: 'none' }, REREAD: [string, Outcome | null][] = [['rejected', { reason: BUSY }], ['untrusted', ok({ ...raw, key: 'none' })], ['trusted', ok(TRUSTED)]];
const OLD: Forget = { ...START, status: PAIRED, receipt: OLD_R, ask: 'forget', busy: true, note: { text: DONE.pending, alert: true }, clear: true };

describe('4.3 settle never reuses the earlier status', () => {
  it.each(M3)('M3 %s', (_, action, outcome, proven, receipt, text, alert, offers) => {
    for (const [kind, reread] of REREAD) {
      const after = settle(OLD, action, outcome, reread), status = kind === 'trusted' ? readStatus(TRUSTED) : proven, kept = receipt === SAME ? OLD_R : receipt;
      const noteIt = !!kept && !(status?.receipt?.receipt_id === kept.receipt_id && status.receipt.at === kept.at);
      expect(after, kind).toEqual({ status, receipt: kept, busy: false, ask: null, clear: offers, note: { text: noteIt ? `${text} ${DONE.note_it}` : text, alert: alert || noteIt } });
    }
  });
  it('R3b: a forgotten receipt shows from memory with the note-it sentence unless the status carries the same one', () => {
    const forgotten = ok({ state: 'forgotten', reason: null, ...R }), from = (reread: Outcome) => settle({ ...START, status: { ...PAIRED, pending: false } }, F, forgotten, reread);
    expect(from(ok(TRUSTED))).toMatchObject({ receipt: R, status: { receipt: null }, note: { text: `${DONE.forgotten} ${DONE.note_it}`, alert: true } });
    expect(from(ok({ ...TRUSTED, receipt: SAVED }))).toMatchObject({ receipt: R, note: { text: DONE.forgotten, alert: false } });
    expect(from(ok({ ...TRUSTED, receipt: { ...SAVED, at: 0 } }))).toMatchObject({ receipt: R, note: { text: `${DONE.forgotten} ${DONE.note_it}`, alert: true } });
    expect(from({ reason: BUSY })).toMatchObject({ receipt: R, status: { receipt: R }, note: { text: DONE.forgotten, alert: false } });
    expect(view(from(ok(TRUSTED)).status, R).receipt).toEqual(R);
  });
  it('a status read keeps everything but a trusted status; clear-local with nothing in memory says the hub was not contacted', () => {
    expect(settle(START, 'guild_forget_status', ok(raw), null)).toEqual({ ...START, status: { ...PAIRED, pending: false } });
    const after = settle(OLD, F, M3[5][2], null);
    for (const bad of [{ reason: BUSY }, ok(null), ok({ ...raw, key: 'x' })]) expect(settle(after, 'guild_forget_status', bad, null)).toEqual({ ...after, ask: null });
    expect(settle(after, 'guild_forget_status', ok(TRUSTED), null)).toEqual({ ...after, status: readStatus(TRUSTED) });
    expect(settle({ ...START, status: PAIRED }, C, ok({ state: 'cleared_local' }), null)).toMatchObject({ receipt: null, note: { text: DONE.cleared_local, alert: false } });
  });
  it('said names items in plain words, never a code, a path or a prototype word, and all copy is calm', () => {
    const files = Object.keys(ITEM), { note } = said(F, wiped('unrecognized', [...files, files[0], '__proto__', 'constructor', 'C:\\x\\é<b>.json']));
    expect(note.text).toBe(`The guild hub no longer recognizes this PC, but Kitguide couldn't clear ${new Intl.ListFormat('en').format([...Object.values(ITEM), 'another saved guild file'])} on this PC, so it is not fully cleared. Clear this PC only tries again.`);
    expect(said(F, ok({ state: 'wipe_incomplete', failed: 'device_key' })).note.text).toMatch(/^Kitguide couldn't clear some guild data on this PC/);
    expect(DONE.rejected).not.toMatch(/clear|wipe|forgot/i);
    for (const text of [...Object.values(SAID), ...Object.values(DONE), ...Object.values(LINE), ...Object.values(ITEM), CLEAR, FORGET.lead, ...FORGET.items, FORGET.discord, FORGET.backup])
      expect(text).not.toMatch(/!|\bMember\b|\b[a-z]+_[a-z_]+\b|\.json/);
    expect([LINE.unpaired, LINE.leftover, LINE.pending]).toEqual(["This PC is not paired with a guild hub, so Kitguide can't ask the guild hub to forget you from here.",
      "This PC's guild pairing is missing or can't be read, but its device key is still here, so Kitguide can't ask the guild hub to forget you. You can clear this PC only.",
      "You asked to leave and be forgotten, but the guild hub hasn't confirmed yet."]);
  });
});
