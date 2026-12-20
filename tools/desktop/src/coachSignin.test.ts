import { expect, it } from 'vitest';
// @ts-expect-error -- Vitest runs on Node; the desktop tsconfig carries no Node types (as in libraryView.test.ts).
import { readFileSync } from 'node:fs';
import { FIXED, next, type Shown } from './coachSignin.ts';
const rust: string = readFileSync(new URL('../src-tauri/src/coach_commands.rs', import.meta.url), 'utf8'); // the shell's own texts by const name, so each row uses the exact text sent
const { FILE: _file, USAGE: _usage, ...R } = Object.fromEntries([...rust.matchAll(/const (\w+): &str = "([^"]*)";/g)].map(m => [m[1], m[2]])) as Record<string, string>;
const at = (shown: Shown, note = '', alert = false) => ({ shown, note, alert }), [WINDOWS, OLD] = ['Sign in with ChatGPT is available only on Windows.', 'This action is not supported by this version of Kitguide.'];
const [OUT, IN, AGAIN, NOTE] = [at('signed_out'), at('signed_in'), at('sign_in_again'), 'Disconnected on this PC. Kitguide may still be listed in your ChatGPT settings.'];
it('the shown errors are exactly the 12 fixed texts of coach_commands.rs', () => expect([Object.keys(R).length, [...FIXED.keys()].sort()]).toEqual([12, Object.values(R).sort()]));
it('status: only the three state words are trusted; read errors claim no state; anything else is unavailable (null)', () => {
  for (const shown of ['signed_out', 'signed_in', 'sign_in_again'] as const) expect(next('coach_signin_status', at('unknown', R.READ, true), { reply: { state: shown } })).toEqual(at(shown));
  for (const reply of [null, undefined, {}, [], 'signed_in', { state: 'Signed_in' }, { state: ['signed_in'] }, { state: null }]) expect(next('coach_signin_status', IN, { reply })).toBeNull();
  for (const name of ['STORE', 'READ', 'FOLDER']) expect(next('coach_signin_status', null, { reason: R[name] })).toEqual(at('unknown', R[name], true));
  const coded = Object.assign(new Error('The engine stopped.'), { code: 'engine_stopped' });
  for (const reason of [OLD, WINDOWS, coded, { code: 'x', message: R.STORE }, undefined, null, '', `${R.STORE} `, R.STORE.replace("'", '’'), 'x'.repeat(1e5), 'constructor', R.BUSY])
    expect(next('coach_signin_status', null, { reason })).toBeNull();
});
it('start: signed in on success; its errors keep the view, read errors claim no state, HALF offers Disconnect, STOPPED is signed out', () => {
  expect(next('coach_signin_start', OUT, { reply: { state: 'signed_in' } })).toEqual(IN);
  for (const name of ['BUSY', 'BROWSER', 'SIGN_IN', 'TIMEOUT', 'DENIED', 'SAVE']) for (const old of [OUT, AGAIN]) expect(next('coach_signin_start', old, { reason: R[name] })).toEqual(at(old.shown, R[name], true));
  for (const name of ['READ', 'FOLDER', 'STORE']) expect(next('coach_signin_start', OUT, { reason: R[name] })).toEqual(at('unknown', R[name], true));
  expect([next('coach_signin_start', AGAIN, { reason: R.HALF }), next('coach_signin_start', AGAIN, { reason: R.STOPPED })]).toEqual([at('half', R.HALF, true), at('signed_out', R.STOPPED, true)]);
  expect([next('coach_signin_start', OUT, { reason: new Error(R.TIMEOUT) }), next('coach_signin_start', OUT, { reason: WINDOWS })]).toEqual([at('signed_out', R.TIMEOUT, true), null]);
});
it('disconnect: signed out with Disconnected only when the revoke is confirmed; DELETE keeps the view and never says disconnected', () => {
  expect([next('coach_signin_disconnect', IN, { reply: { state: 'signed_out', revoke_confirmed: true } }), next('coach_signin_disconnect', IN, { reply: { state: 'signed_in', revoke_confirmed: true } })])
    .toEqual([at('signed_out', 'Disconnected.'), null]);
  for (const revoke_confirmed of [false, undefined, 'true', 1]) expect(next('coach_signin_disconnect', IN, { reply: { state: 'signed_out', revoke_confirmed } })).toEqual(at('signed_out', NOTE));
  for (const old of [IN, AGAIN, at('half', R.HALF, true)]) expect(next('coach_signin_disconnect', old, { reason: R.DELETE })).toEqual(at(old.shown, R.DELETE, true));
});
it('manage usage: success keeps the view and clears an old note; BROWSER is shown; an unknown rejection is unavailable', () => {
  expect(next('coach_signin_manage_usage', at('signed_in', R.BROWSER, true), { reply: {} })).toEqual(IN);
  expect([next('coach_signin_manage_usage', IN, { reason: R.BROWSER }), next('coach_signin_manage_usage', IN, { reason: WINDOWS })]).toEqual([at('signed_in', R.BROWSER, true), null]);
});
