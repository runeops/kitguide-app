import { describe, expect, it } from 'vitest';
import { DONE, GENERIC, LINE, SAID, START, hubHas, noteFor, readPreview, readStatus, settle, type Consent, type Outcome } from './guildConsent.ts';

const raw = { state: 'ready', reason: null, configured: true, paired: true, key: 'present', local_granted: false, pending_revoke: false };
const FIXED = { consent_group: 'addons.inventory', catalog_version: 1, section_version: 1 };
const ready = { state: 'ready', reason: null, document_json: '{\n  "a": 1\n}', label: 'Installed addons.', audience: 'guild', stamps_on_send: true, omitted: 2, grant_enabled: true, ...FIXED };
const EXACT = { ...FIXED, audience: 'guild', granted_at: '2026-12-07T18:00:00Z' };
const ok = (reply: unknown): Outcome => ({ reply });
const loaded: Consent = { ...START, status: { configured: true, paired: true, key: 'present', on: false, pending: false }, preview: null, ack: true, seen: true };

describe('readStatus and readPreview trust only the known words', () => {
  it('reads a status with every field typed, and nothing else', () => {
    expect(readStatus(raw)).toEqual({ configured: true, paired: true, key: 'present', on: false, pending: false });
    expect(readStatus({ ...raw, pending_revoke: 'unreadable', local_granted: true })?.pending).toBe('unreadable');
    expect(readStatus({ ...raw, state: 'off', reason: 'hub_not_configured', configured: false })?.configured).toBe(false);
    for (const bad of [null, [], 'ready', {}, { ...raw, configured: 'true' }, { ...raw, paired: 1 }, { ...raw, key: 'PRESENT' }, { ...raw, local_granted: null }, { ...raw, pending_revoke: 'yes' }])
      expect(readStatus(bad)).toBeNull();
    // Review 1 High 3: the state is checked too, and must agree with configured; an error reply never shows the block or Grant.
    for (const state of ['error', 'ERROR', 'granted', undefined, null]) expect(readStatus({ ...raw, state })).toBeNull();
    expect([readStatus({ ...raw, state: 'off' }), readStatus({ ...raw, configured: false })]).toEqual([null, null]);
  });
  it('reads a ready preview exactly, and anything else as unavailable', () => {
    expect(readPreview(ready)).toEqual({ json: ready.document_json, label: 'Installed addons.', omitted: 2 });
    for (const bad of [null, { state: 'unavailable', reason: 'library_unavailable', grant_enabled: false, ...FIXED }, { ...ready, audience: 'public' }, { ...ready, grant_enabled: false },
      { ...ready, consent_group: 'addons.other' }, { ...ready, catalog_version: 2 }, { ...ready, section_version: '1' }, { ...ready, document_json: {} }, { ...ready, label: null },
      { ...ready, stamps_on_send: false }, { ...ready, omitted: -1 }, { ...ready, omitted: 1.5 }, { ...ready, omitted: undefined }]) expect(readPreview(bad)).toBeNull();
  });
  it('hubHas counts only the exact consent; duplicates are harmless and a non-list is unknown', () => {
    expect([hubHas([EXACT]), hubHas([EXACT, EXACT]), hubHas([]), hubHas(null), hubHas({ 0: EXACT })]).toEqual([true, true, false, null, null]);
    for (const near of [{ audience: 'public' }, { catalog_version: 2 }, { section_version: '1' }, { consent_group: 'addons.Inventory' }]) expect(hubHas([{ ...EXACT, ...near }, null, 'x'])).toBe(false);
  });
});

describe('noteFor says what happened in calm sentences, never a code alone or a rejection text', () => {
  it('grant answers', () => {
    const grant = (reply: object) => noteFor('guild_consent_grant', ok(reply), false);
    expect(grant({ state: 'granted', granted_at_ms: 1 })).toEqual({ text: DONE.granted, alert: false });
    expect(grant({ state: 'member_pending', reason: 'member_pending' })?.text).toMatch(/^Your guild membership is not approved yet\./);
    expect(grant({ state: 'unknown', reason: 'network_error', next: 'retry' })).toEqual({ text: SAID.unknown, alert: true });
    for (const state of ['not_paired', 'key_corrupt', 'key_unavailable']) expect(grant({ state, reason: state })?.text).toBe(SAID[state]);
    for (const [http_status, reason] of [[409, 'consent_version_mismatch'], [403, 'guild_frozen'], [403, 'guild_closed'], [403, 'member_suspended'], [401, 'auth_invalid'], [401, 'auth_stale']] as const)
      expect(grant({ state: 'refused', reason, http_status })).toEqual({ text: SAID[reason], alert: true });
    for (const reason of ['hub_not_configured', 'not_paired', 'state_busy']) expect(grant({ state: 'refused', reason })).toEqual({ text: SAID[reason], alert: true }); // the Gate: nothing sent
    // Review 1 High 1: a hub code is read with its HTTP status. member_pending under 500 or 401 (the engine's refused) is not "not approved".
    for (const [http_status, reason] of [[500, 'member_pending'], [401, 'member_pending'], [403, 'auth_invalid'], [500, 'guild_frozen'], [403, 'hub_not_configured'], [409, 'unknown']] as const)
      expect(grant({ state: 'refused', reason, http_status })?.text).toBe(GENERIC);
    expect([grant({ state: 'refused', reason: 'member_pending' })?.text, grant({ state: 'member_pending', reason: 'member_pending', http_status: 500 })?.text,
      grant({ state: 'member_pending', reason: 'auth_invalid' })?.text, grant({ state: 'refused', reason: 'member_pending', http_status: 403 })?.text]).toEqual([GENERIC, GENERIC, GENERIC, SAID.member_pending]);
    expect(grant({ state: 'error', reason: 'consent_state_unreadable' })?.text).toBe(SAID.consent_state_unreadable);
    for (const reason of ['constructor', '__proto__', 'toString', 'granted', 'nope']) expect(grant({ state: 'refused', reason })?.text).toBe(GENERIC);
    expect([grant({ state: 'error', reason: 'consent_failed' })?.text, grant({ state: 'weird' })?.text, grant({ state: 'refused' })?.text]).toEqual([SAID.error, GENERIC, GENERIC]);
    expect(noteFor('guild_consent_grant', { reason: new Error('secret engine text') }, false)).toEqual({ text: DONE.rejected, alert: true });
    expect(noteFor('guild_consent_status', ok(raw), false)).toBeNull();
    for (const text of [...Object.values(SAID), ...Object.values(DONE), ...Object.values(LINE), GENERIC]) expect(text).not.toMatch(/!|\bMember\b|could not be read:|\b[a-z]+_[a-z_]+\b/);
  });
  it('revoke answers', () => {
    const revoke = (reply: object) => noteFor('guild_consent_revoke', ok(reply), true);
    expect(revoke({ state: 'revoked', reason: null, hub: 'done' })).toEqual({ text: DONE.revoked, alert: false });
    expect(revoke({ state: 'revoked_local', reason: 'network_error', hub: 'pending' })).toEqual({ text: DONE.revoked_local, alert: false });
    expect(revoke({ state: 'error', reason: 'consent_state_unreadable', hub: 'pending' })).toEqual({ text: DONE.revoke_error, alert: true });
    expect(noteFor('guild_consent_grant', ok({ state: 'revoked' }), false)?.text).toBe(GENERIC); // a word from another action means nothing
  });
  it('check compares the hub with this PC', () => {
    const check = (consents: unknown, local: boolean) => noteFor('guild_consent_check', ok({ state: 'ready', consents }), local);
    expect([check([EXACT], true)?.text, check([], false)?.text]).toEqual(['The guild hub and this PC agree: sharing is on.', 'The guild hub and this PC agree: sharing is off.']);
    expect([check([EXACT], false), check([{ ...EXACT, audience: 'public' }], true)]).toEqual([{ text: DONE.hub_only, alert: true }, { text: DONE.local_only, alert: true }]);
    expect(check('nope', true)).toEqual({ text: DONE.check_unreadable, alert: true });
    expect(noteFor('guild_consent_check', ok({ state: 'member_pending', reason: 'member_pending' }), true)?.text).toBe(SAID.member_pending);
    expect(noteFor('guild_consent_check', ok({ state: 'refused', reason: 'member_pending', http_status: 401 }), true)?.text).toBe(GENERIC);
  });
});

describe('settle', () => {
  it('the mount keeps the status and preview it read; a failed status read leaves nothing to show', () => {
    expect(settle(START, 'guild_consent_status', ok(raw), null, ok(ready))).toMatchObject({ status: { on: false }, preview: { omitted: 2 }, note: null, busy: false });
    expect(settle(START, 'guild_consent_status', { reason: 'busy' }, null, ok(ready)).status).toBeNull();
    expect(settle(START, 'guild_consent_status', ok(raw), null, { reason: 'busy' }).preview).toBeNull();
  });
  it('a failed or untrusted status re-read falls back to what the action itself proves', () => {
    const on = { ...loaded, status: { ...loaded.status!, on: true } };
    expect(settle(loaded, 'guild_consent_grant', ok({ state: 'granted' }), { reason: 'busy' }, null)).toMatchObject({ status: { on: true, pending: false }, ack: false });
    expect(settle(on, 'guild_consent_revoke', ok({ state: 'revoked', hub: 'done' }), ok(null), null).status).toMatchObject({ on: false, pending: false });
    expect(settle(on, 'guild_consent_revoke', ok({ state: 'revoked_local', hub: 'pending' }), { reason: 'x' }, null).status).toMatchObject({ on: false, pending: true });
    expect(settle(on, 'guild_consent_revoke', ok({ state: 'error', reason: 'consent_state_unreadable' }), { reason: 'x' }, null).status?.on).toBe(true);
    expect(settle(on, 'guild_consent_revoke', ok({ state: 'granted' }), null, null).status?.on).toBe(true);
    expect(settle(loaded, 'guild_consent_grant', ok({ state: 'granted' }), ok({ ...raw, local_granted: false }), null).status?.on).toBe(false); // a fresh read wins
    expect(settle(loaded, 'guild_consent_grant', { reason: 'busy' }, null, null)).toMatchObject({ status: loaded.status, ack: true });
  });
  it('Review 1 High 2: revoked_local keeps the hub revoke owed even when the re-read says it is not pending', () => {
    const on = { ...loaded, status: { ...loaded.status!, on: true } }, local = ok({ state: 'revoked_local', reason: 'network_error', hub: 'pending', pending_error: 'consent_state_unreadable' });
    for (const pending_revoke of [false, 'unreadable', true]) expect(settle(on, 'guild_consent_revoke', local, ok({ ...raw, pending_revoke }), null)).toMatchObject({ retry: true, status: { on: false } });
    const owed = settle(on, 'guild_consent_revoke', local, ok(raw), null);
    expect([settle(owed, 'guild_consent_check', ok({ state: 'unknown' }), null, null).retry, settle(owed, 'guild_consent_revoke', ok({ state: 'refused' }), null, null).retry,
      settle(owed, 'guild_consent_revoke', ok({ state: 'revoked', hub: 'done' }), ok(raw), null).retry, settle(owed, 'guild_consent_grant', ok({ state: 'granted' }), null, null).retry,
      settle(START, 'guild_consent_status', ok(raw), null, ok(ready)).retry]).toEqual([true, true, false, false, false]);
  });
  it('a check keeps what the hub has until the next grant or revoke', () => {
    const checked = settle(loaded, 'guild_consent_check', ok({ state: 'ready', consents: [EXACT] }), null, null);
    expect([checked.hub, checked.status, settle(checked, 'guild_consent_check', ok({ state: 'unknown' }), null, null).hub, settle(checked, 'guild_consent_revoke', ok({ state: 'revoked' }), null, null).hub])
      .toEqual([true, loaded.status, true, null]);
  });
});
