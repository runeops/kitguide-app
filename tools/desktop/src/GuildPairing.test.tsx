import { beforeEach, expect, it, vi } from 'vitest';
import { isValidElement, type ReactElement, type ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
const request = vi.hoisted(() => vi.fn()); vi.mock('./api', () => ({ request, elapsedAge: () => '3 h old' }));
// No DOM here, so the hooks run on a stand-in as in CoachSignin.test.tsx: state slots in call order, one ref, effects run by hand.
const hooks = vi.hoisted(() => ({ state: [] as unknown[], at: 0, ref: null as { current: unknown } | null, effects: [] as (() => () => void)[] }));
vi.mock('react', async real => ({ ...(await real<object>()), useRef: (value: unknown) => (hooks.ref ??= { current: value }), useEffect: (fn: () => () => void) => { hooks.effects.push(fn); },
  useState: (init: unknown) => { const i = hooks.at++; if (!(i in hooks.state)) hooks.state[i] = init;
    return [hooks.state[i], (next: unknown) => { hooks.state[i] = typeof next === 'function' ? (next as (old: unknown) => unknown)(hooks.state[i]) : next; }]; } }));
import GuildPairing from './GuildPairing.tsx';
import { GuildView } from './GuildPage';
import { SAID } from './guildPairing.ts';
import source from './GuildPairing.tsx?raw';
import helperSource from './guildPairing.ts?raw';

const G = '0123456789abcdef0123456789abcdef', CODE = 'ABCD-EFGH-JKMN', INVITE = 'SYNTH-INVITE-1';
const base = { reason: null, next: null, member_status: null, retry_after_s: null };
const status = (fields: object = {}) => ({ ...base, state: 'ready', configured: true, guild_id: null, key: 'none', ...fields });
const HEAD = '<article class="panel" aria-labelledby="guild-pairing-heading"><h2 id="guild-pairing-heading">Guild pairing</h2>';
const REVOKE = "I understand that pairing this PC revokes this member's other paired devices.";
type El = ReactElement<{ children?: ReactNode; onClick?: () => void; onChange?: (e: { target: { value: string; checked: boolean } }) => void; disabled?: boolean; type?: string; value?: string }>;
const walk = (node: ReactNode): El[] => Array.isArray(node) ? node.flatMap(walk)
  : isValidElement<{ children?: ReactNode }>(node) ? [node as El, ...walk(node.props.children)] : [];
const html = () => { hooks.at = 0; return renderToStaticMarkup(<GuildPairing />).replace(/&#x27;/g, "'"); };
const tree = () => { hooks.at = 0; return walk(GuildPairing()); };
const buttons = () => tree().filter(el => el.type === 'button'), labels = () => buttons().map(b => [b.props.children, !!b.props.disabled]);
const click = (label: string) => buttons().find(b => b.props.children === label)!.props.onClick!();
const fields = () => tree().filter(el => el.type === 'input');
const type = (index: number, value: string) => fields()[index].props.onChange!({ target: { value, checked: false } });
const tick = () => fields().find(el => el.props.type === 'checkbox')!.props.onChange!({ target: { value: '', checked: true } });
const flush = () => new Promise(resolve => setTimeout(resolve, 0));
const later = () => { const d = {} as { done: Promise<unknown>; ok: (v: unknown) => void }; d.done = new Promise(ok => Object.assign(d, { ok })); return d; };
const opened = async (reply: unknown) => { hooks.state = []; hooks.effects = []; request.mockResolvedValueOnce(reply); html(); hooks.effects[0](); await flush(); return html(); };
const sent = () => request.mock.calls.map(call => call.length > 1 && Object.keys(call[1]).length ? [call[0], call[1]] : [call[0]]);
beforeEach(() => { request.mockReset(); hooks.state = []; hooks.at = 0; hooks.ref = null; hooks.effects = []; });

it('D-036: the mount reads only guild_pairing_status, once; nothing shows while pending, on a failed read or an untrusted status', async () => {
  const read = later(); request.mockReturnValueOnce(read.done);
  expect(html()).toBe(''); hooks.effects[0](); expect([html(), sent()]).toEqual(['', [['guild_pairing_status']]]);
  read.ok({ state: 'ready' }); await flush(); expect(html()).toBe('');
  for (const bad of [Promise.reject('engine stopped'), Promise.resolve(null)]) { hooks.state = []; hooks.effects = []; request.mockReturnValueOnce(bad); html(); hooks.effects[0](); await flush(); expect(html()).toBe(''); }
  await opened(status({ guild_id: G, key: 'present' })); // Check pairing is offered, never sent by itself
  expect([buttons().some(b => b.props.children === 'Check pairing'), request.mock.calls.every(call => call[0] === 'guild_pairing_status')]).toEqual([true, true]);
});
it('the placement: GuildView shows the block between the subtitle and No other members yet', async () => {
  request.mockResolvedValueOnce(status()); const page = () => { hooks.at = 0; return renderToStaticMarkup(<GuildView status={null} error="x" onRetry={() => {}} packages={null} />); };
  page(); hooks.effects[0](); await flush(); const shown = page(), at = (part: string) => shown.indexOf(part);
  expect([at('class="subtitle"'), at('Guild pairing'), at('No other members yet')].every((n, i, all) => n > -1 && (i === 0 || n > all[i - 1]))).toBe(true);
});
it('hub_not_configured shows Not connected to a guild hub, with no input or button', async () => {
  const shown = await opened(status({ state: 'off', reason: 'hub_not_configured', configured: false }));
  expect(shown).toBe(`${HEAD}<p>Not connected to a guild hub, so this PC can't be paired yet.</p></article>`);
  expect(shown).not.toMatch(/<input|<button/);
});
it('configured and not paired: guild id, invite code and pairing code; Pair this PC only after the revoke warning is ticked', async () => {
  const shown = await opened(status());
  for (const part of ['>Guild id<input', '>Invite code<input', '>Pairing code<input', `<label class="checkbox"><input type="checkbox"/> ${REVOKE}</label>`]) expect(shown).toContain(part);
  expect(labels()).toEqual([['Get a pairing code', true], ['Get a new pairing code', true], ['Pair this PC', true]]);
  type(0, ` ${G} `); type(2, CODE); expect(labels()).toEqual([['Get a pairing code', true], ['Get a new pairing code', false], ['Pair this PC', true]]);
  click('Pair this PC'); expect(sent()).toEqual([['guild_pairing_status']]); // no acknowledgement, nothing sent
  tick(); request.mockResolvedValueOnce({ ...base, state: 'paired', member_status: 'pending' }).mockResolvedValueOnce(status({ guild_id: G, key: 'present' }));
  click('Pair this PC'); await flush();
  expect(sent()).toEqual([['guild_pairing_status'], ['guild_pairing_pair', { guild_id: G, pairing_code: CODE }], ['guild_pairing_status']]);
  expect(html()).toContain('<p class="notice" role="status">This PC is paired with your guild. Your guild membership is waiting for approval.</p></article>');
  expect([fields()[2].props.value, labels().at(-1)]).toEqual(['', ['Check pairing', false]]); // the code is cleared once paired
});
it('the begin buttons send the kind and clear the invite; a URL in any reply is never kept or shown', async () => {
  await opened(status({ guild_id: G })); expect(fields()[0].props.value).toBe(G); // the saved guild id is prefilled
  type(1, INVITE); request.mockResolvedValueOnce({ ...base, state: 'ready', url: `https://hub.example.org/v1/enroll/begin?guild_id=${G}&invite_code=${INVITE}` });
  click('Get a pairing code'); expect(fields()[1].props.value).toBe(''); await flush();
  request.mockResolvedValueOnce({ ...base, state: 'opened' }); click('Get a new pairing code'); await flush();
  expect(sent().slice(1)).toEqual([['guild_pairing_begin_url', { kind: 'enroll', guild_id: G, invite_code: INVITE }], ['guild_pairing_begin_url', { kind: 'login', guild_id: G }]]);
  expect(html()).toContain(`<p class="notice" role="status">${SAID.opened}</p>`);
  expect(JSON.stringify(hooks.state) + html()).not.toMatch(/https?:|SYNTH-INVITE|invite_code/);
});
it('lost answer, check, retry with the same code, key_rotated and rate_limited are shown truthfully', async () => {
  await opened(status()); type(0, G); type(2, CODE); tick();
  request.mockResolvedValueOnce({ ...base, state: 'unknown', reason: 'network_error', next: 'check' }).mockRejectedValueOnce('busy');
  click('Pair this PC'); await flush();
  expect(html()).toContain(`<p class="notice error" role="alert">${SAID.unknown}</p>`);
  request.mockResolvedValueOnce({ ...base, state: 'not_paired', reason: 'auth_invalid', next: 'retry_same_code' }).mockResolvedValueOnce(status({ guild_id: G, key: 'present' }));
  click('Check pairing'); await flush();
  expect([html().includes(SAID.retry_same_code), fields()[2].props.value, sent().at(-2)]).toEqual([true, CODE, ['guild_pairing_check']]);
  request.mockResolvedValueOnce({ ...base, state: 'key_rotated', reason: 'device_key_reused', next: 'pair_again_same_code' }).mockResolvedValueOnce(status({ guild_id: G, key: 'present' }));
  click('Pair this PC'); await flush(); expect([html().includes(SAID.device_key_reused), fields()[2].props.value]).toEqual([true, CODE]);
  request.mockResolvedValueOnce({ ...base, state: 'refused', reason: 'rate_limited', retry_after_s: 86400 }).mockResolvedValueOnce(status({ guild_id: G, key: 'present' }));
  click('Pair this PC'); await flush(); expect(html()).toMatch(/role="alert">Pairing is full for now\. Try again after [^<]+\.<\/p>/);
  request.mockResolvedValueOnce({ ...base, state: 'revoked' }).mockResolvedValueOnce(status({ guild_id: G, key: 'present' }));
  click('Check pairing'); await flush(); expect(html()).toContain(SAID.revoked);
});
it('a corrupt key is cleared only after the confirmation, with confirm true, then status is read again', async () => {
  const shown = await opened(status({ key: 'corrupt' }));
  expect(shown).toBe(`${HEAD}<p class="notice error" role="alert">${SAID.key_corrupt}</p><button>Clear the saved guild key</button></article>`);
  click('Clear the saved guild key'); expect(labels()).toEqual([['Clear the saved guild key', false], ['Keep it', false]]); click('Keep it');
  expect([labels(), sent()]).toEqual([[['Clear the saved guild key', false]], [['guild_pairing_status']]]);
  click('Clear the saved guild key'); request.mockResolvedValueOnce({ ...base, state: 'cleared' }).mockResolvedValueOnce(status());
  click('Clear the saved guild key'); await flush();
  expect(sent()).toEqual([['guild_pairing_status'], ['guild_pairing_clear_key', { confirm: true }], ['guild_pairing_status']]);
  expect([html().includes('>Guild id<input'), html().includes(SAID.cleared)]).toEqual([true, true]);
});
it('a key_corrupt answer to pair offers the confirmed clear even when the status read after it fails', async () => {
  await opened(status({ guild_id: G, key: 'present' })); type(2, CODE); tick();
  request.mockResolvedValueOnce({ ...base, state: 'key_corrupt', reason: 'key_corrupt' }).mockRejectedValueOnce('busy');
  click('Pair this PC'); await flush();
  expect(html()).toBe(`${HEAD}<p class="notice error" role="alert">${SAID.key_corrupt}</p><button>Clear the saved guild key</button></article>`);
  click('Clear the saved guild key'); request.mockResolvedValueOnce({ ...base, state: 'cleared' }).mockRejectedValueOnce('busy');
  click('Clear the saved guild key'); await flush();
  expect(sent().slice(-2)).toEqual([['guild_pairing_clear_key', { confirm: true }], ['guild_pairing_status']]);
  expect([html().includes('>Guild id<input'), html().includes(SAID.cleared)]).toEqual([true, true]); // cleared: the form is back, not the corrupt view
});
it('one action at a time: buttons disabled in flight, a second click sends nothing, late results after a newer run or unmount are dropped', async () => {
  const [first, second, pair] = [later(), later(), later()]; request.mockReturnValueOnce(first.done).mockReturnValueOnce(second.done).mockReturnValueOnce(pair.done);
  html(); hooks.effects[0]()(); const stop = hooks.effects[0](); // StrictMode: mount, clean up, mount again
  second.ok(status()); await flush(); first.ok(status({ state: 'off', configured: false })); await flush(); expect(html()).toContain('>Guild id<input');
  type(0, G); type(2, CODE); tick(); click('Pair this PC'); click('Pair this PC'); click('Get a new pairing code');
  expect([sent().length, labels().every(([, off]) => off), fields().every(f => f.props.disabled)]).toEqual([3, true, true]);
  stop(); pair.ok({ ...base, state: 'paired', member_status: 'active' }); await flush();
  expect([html().includes('paired with your guild'), request.mock.calls.length]).toEqual([false, 3]);
});
it('the sources hold no URL, storage, logging, colour literal, inline style or new class', async () => {
  for (const text of [source, helperSource]) expect(text).not.toMatch(/https?:|fetch|XMLHttpRequest|localStorage|sessionStorage|cookie|invoke|@tauri-apps|console\.|#[0-9a-f]{3,8}\b|\b(rgba?|hsla?)\(|style=|tailwind|shadcn|\.url\b/i);
  expect([source.match(/from '[^']*'/g), helperSource.match(/from '[^']*'/g), source.match(/request\(/g)?.length]).toEqual([["from 'react'", "from './api'", "from './guildPairing.ts'"], null, 1]);
  const views = [await opened(status()), await opened(status({ key: 'corrupt' })), await opened(status({ configured: false }))].join('');
  expect(new Set(views.match(/class="[^"]*"/g))).toEqual(new Set(['panel', 'field', 'checkbox', 'actions', 'text-button', 'primary', 'notice error'].map(name => `class="${name}"`)));
});
