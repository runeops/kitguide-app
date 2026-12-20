import { beforeEach, expect, it, vi } from 'vitest';
import { isValidElement, type ReactElement, type ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
const request = vi.hoisted(() => vi.fn()); vi.mock('./api', () => ({ request })); // the only way out: request(action), never a payload
// No DOM here, so the hooks run on a stand-in as in todayPage.test.tsx: state slots in call order, one ref, effects run by hand.
const hooks = vi.hoisted(() => ({ state: [] as unknown[], at: 0, ref: null as { current: unknown } | null, effects: [] as (() => () => void)[] }));
vi.mock('react', async real => ({ ...(await real<object>()), useRef: (value: unknown) => (hooks.ref ??= { current: value }), useEffect: (fn: () => () => void) => { hooks.effects.push(fn); },
  useState: (init: unknown) => { const i = hooks.at++; if (!(i in hooks.state)) hooks.state[i] = init;
    return [hooks.state[i], (next: unknown) => { hooks.state[i] = typeof next === 'function' ? (next as (old: unknown) => unknown)(hooks.state[i]) : next; }]; } }));
import CoachSignin from './CoachSignin.tsx';
import { FIXED } from './coachSignin.ts';
import source from './CoachSignin.tsx?raw';
import helperSource from './coachSignin.ts?raw';
const [STORE, HALF, DELETE, BUSY, SAVE] = ['Credential Manager', 'Part of it', 'remove your', 'already waiting', 'save your'].map(part => [...FIXED.keys()].find(text => text.includes(part))!);
const PRIVACY = 'Kitguide opens ChatGPT in your browser to sign in. It keeps only what it needs to stay signed in, in Windows Credential Manager on this PC. Nothing is sent to ChatGPT until you use the coach.';
const HEAD = '<div><h2>ChatGPT sign-in</h2>', SIGN_IN = '<button class="primary">Sign in with ChatGPT</button>', OUT = `${HEAD}<p class="notice">${PRIVACY}</p>${SIGN_IN}`;
const alert = (text: string) => `<p class="notice error" role="alert">${text}</p></div>`, html = () => { hooks.at = 0; return renderToStaticMarkup(<CoachSignin />).replace(/&#x27;/g, "'"); };
type Button = ReactElement<{ children?: ReactNode; onClick?: () => void; disabled?: boolean }>;
const buttons = (node: ReactNode): Button[] => Array.isArray(node) ? node.flatMap(buttons)
  : isValidElement<{ children?: ReactNode }>(node) ? [...(node.type === 'button' ? [node as Button] : []), ...buttons(node.props.children)] : [];
const tree = () => { hooks.at = 0; return buttons(CoachSignin()); }, off = () => tree().map(button => button.props.disabled);
const click = (label: string) => tree().find(button => button.props.children === label)!.props.onClick!(), flush = () => new Promise(resolve => setTimeout(resolve, 0));
const later = () => { const d = {} as { done: Promise<unknown>; ok: (v: unknown) => void; fail: (r: unknown) => void }; d.done = new Promise((ok, fail) => Object.assign(d, { ok, fail })); return d; };
const opened = async (status: unknown) => { hooks.state = []; hooks.effects = []; request.mockReturnValueOnce(typeof status === 'string' ? Promise.reject(status) : Promise.resolve(status)); html(); hooks.effects[0](); await flush(); return html(); };
beforeEach(() => { request.mockReset(); hooks.state = []; hooks.at = 0; hooks.ref = null; hooks.effects = []; });
it('D-036: the mount reads only coach_signin_status, once; nothing shows while it is pending or when it is unavailable', async () => {
  const status = later(); request.mockReturnValueOnce(status.done);
  expect(html()).toBe(''); hooks.effects[0](); expect([html(), request.mock.calls]).toEqual(['', [['coach_signin_status']]]);
  status.fail('This action is not supported by this version of Kitguide.'); await flush(); expect([html(), request.mock.calls.length]).toEqual(['', 1]);
});
it('signed out, signed in, sign in again and a read error each show their own words and actions, with existing classes only', async () => {
  const views = [await opened({ state: 'signed_out' }), await opened({ state: 'signed_in' }), await opened({ state: 'sign_in_again' }), await opened(STORE)];
  expect(views).toEqual([`${OUT}</div>`, `${HEAD}<p><span class="badge">Using ChatGPT plan</span> <button class="text-button">Manage usage</button></p><button>Disconnect</button></div>`,
    `${HEAD}<p>Your saved ChatGPT sign-in on this PC is incomplete. Sign in again, or disconnect.</p>${SIGN_IN}<button>Disconnect</button></div>`, `${HEAD}<button>Check again</button>${alert(STORE)}`]); // a read error claims no state, offers no Sign in
  expect(new Set(views.join('').match(/class="[^"]*"/g))).toEqual(new Set(['notice', 'primary', 'badge', 'text-button', 'notice error'].map(name => `class="${name}"`)));
  request.mockResolvedValueOnce({ state: 'signed_out' }); click('Check again'); await flush(); expect([html(), request.mock.calls.at(-1)]).toEqual([`${OUT}</div>`, ['coach_signin_status']]);
});
it('Sign in starts only on a click; while it waits every button is disabled and more clicks send nothing; BUSY keeps the view; HALF offers only Disconnect', async () => {
  await opened({ state: 'sign_in_again' }); const start = later(); request.mockReturnValueOnce(start.done); click('Sign in with ChatGPT'); click('Sign in with ChatGPT'); click('Disconnect');
  expect([request.mock.calls, off(), html().includes('<p role="status">Finish signing in in your browser.</p>')]).toEqual([[['coach_signin_status'], ['coach_signin_start']], [true, true], true]);
  start.fail(BUSY); await flush(); expect([off(), html().endsWith(`${SIGN_IN}<button>Disconnect</button>${alert(BUSY)}`)]).toEqual([[false, false], true]);
  request.mockRejectedValueOnce(HALF); click('Sign in with ChatGPT'); await flush(); expect(html()).toBe(`${HEAD}<button>Disconnect</button>${alert(HALF)}`);
  request.mockResolvedValueOnce({ state: 'signed_out', revoke_confirmed: false }); click('Disconnect'); await flush();
  expect(html()).toBe(`${OUT}<p class="notice" role="status">Disconnected on this PC. Kitguide may still be listed in your ChatGPT settings.</p></div>`);
});
it('signed in: DELETE re-reads status and shows its state, or none if that read fails, never Disconnected; Manage usage sends no argument', async () => {
  await opened({ state: 'signed_in' }); const [gone, again] = [later(), later()]; request.mockReturnValueOnce(gone.done).mockReturnValueOnce(again.done); click('Disconnect'); click('Manage usage');
  gone.fail(DELETE); await flush(); expect(off()).toEqual([true, true]); again.ok({ state: 'signed_in' }); await flush(); // still one action while status is re-read
  expect([html().includes('Using ChatGPT plan'), html().endsWith(`<button>Disconnect</button>${alert(DELETE)}`), /Disconnected/.test(html())]).toEqual([true, true, false]);
  request.mockRejectedValueOnce(DELETE).mockRejectedValueOnce(STORE); click('Disconnect'); await flush(); expect(html()).toBe(`${HEAD}<button>Check again</button>${alert(DELETE)}`); // the credential may be gone: no stale badge
  request.mockResolvedValueOnce({ state: 'signed_in' }).mockResolvedValueOnce({}).mockResolvedValueOnce({ state: 'signed_out', revoke_confirmed: true }); click('Check again'); await flush(); click('Manage usage'); await flush(); click('Disconnect'); await flush();
  const [S, D] = ['coach_signin_status', 'coach_signin_disconnect']; // the re-read after each DELETE is the same one action
  expect([html(), request.mock.calls.flat()]).toEqual([`${OUT}<p class="notice" role="status">Disconnected.</p></div>`, [S, D, S, D, S, S, 'coach_signin_manage_usage', D]]);
});
it('a SAVE from sign in again re-reads status, so a removed sign-in shows signed out', async () => {
  await opened({ state: 'sign_in_again' }); request.mockRejectedValueOnce(SAVE).mockResolvedValueOnce({ state: 'signed_out' }); click('Sign in with ChatGPT'); await flush();
  expect(html()).toBe(`${OUT}${alert(SAVE)}`);
});
it('a result after a newer read (a StrictMode remount) or after unmount is ignored', async () => {
  const [first, second, start] = [later(), later(), later()]; request.mockReturnValueOnce(first.done).mockReturnValueOnce(second.done).mockReturnValueOnce(start.done);
  html(); hooks.effects[0]()(); const stop = hooks.effects[0](); // StrictMode: mount, clean up, mount again
  second.ok({ state: 'signed_out' }); await flush(); first.ok({ state: 'signed_in' }); await flush(); expect(html().includes(SIGN_IN)).toBe(true);
  click('Sign in with ChatGPT'); stop(); start.ok({ state: 'signed_in' }); await flush(); expect([html().includes('Using ChatGPT plan'), request.mock.calls.length]).toEqual([false, 3]);
});
it('the sign-in sources hold no URL, credential handling, storage, logging, colour literal or inline style', () => {
  for (const text of [source, helperSource]) expect(text).not.toMatch(/https?:|auth\.openai|chatgpt\.com|fetch|XMLHttpRequest|localStorage|sessionStorage|cookie|invoke|@tauri-apps|console\.|token|verifier|nonce|#[0-9a-f]{3,8}\b|\b(rgba?|hsla?)\(|style=|tailwind|shadcn/i);
  expect([source.match(/from '[^']*'/g), helperSource.match(/from '[^']*'/g), source.match(/request\(/g)?.length]).toEqual([["from 'react'", "from './api'", "from './coachSignin.ts'"], null, 1]);
});
