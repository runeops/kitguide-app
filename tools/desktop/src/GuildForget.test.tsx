import { beforeEach, expect, it, vi } from 'vitest';
import { isValidElement, type ReactElement, type ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
const request = vi.hoisted(() => vi.fn()); vi.mock('./api', () => ({ request, elapsedAge: () => '3 h old' }));
// No DOM here, so the hooks run on a stand-in as in GuildConsent.test.tsx: state slots and refs in call order, effects run by hand.
const hooks = vi.hoisted(() => ({ state: [] as unknown[], refs: [] as { current: unknown }[], at: 0, ref: 0, effects: [] as (() => () => void)[] }));
vi.mock('react', async real => ({ ...(await real<object>()), useRef: (value: unknown) => (hooks.refs[hooks.ref++] ??= { current: value }), useEffect: (fn: () => () => void) => { hooks.effects.push(fn); },
  useState: (init: unknown) => { const i = hooks.at++; if (!(i in hooks.state)) hooks.state[i] = init;
    return [hooks.state[i], (next: unknown) => { hooks.state[i] = typeof next === 'function' ? (next as (old: unknown) => unknown)(hooks.state[i]) : next; }]; } }));
import GuildForget from './GuildForget.tsx';
import { GuildView } from './GuildPage';
import { CLEAR, DONE, FORGET, LINE, SAID } from './guildForget.ts';
import source from './GuildForget.tsx?raw';
import helperSource from './guildForget.ts?raw';

const ID = '0123456789abcdef0123456789abcdef', AT = Date.parse('2026-12-07T18:00:00Z'), WHEN = `<time dateTime="${new Date(AT).toISOString()}">${new Date(AT).toLocaleString()}</time>`;
const status = (fields: object = {}) => ({ state: 'ready', reason: null, configured: true, paired: true, key: 'present', pending_forget: false, receipt: null, ...fields });
const GONE = status({ paired: false, key: 'none', receipt: { kind: 'self_forget', receipt_id: ID, at: AT } });
const DEFAULT = { state: 'off', reason: 'hub_not_configured', configured: false, paired: false, key: 'unavailable', pending_forget: false, receipt: null }; // the real engine with no hub
const HEAD = '<article class="panel" aria-labelledby="guild-forget-heading"><h2 id="guild-forget-heading">Leave and forget me</h2>', CONFIRM = { confirm: true };
type El = ReactElement<{ children?: ReactNode; onClick?: () => void; disabled?: boolean }>;
const walk = (node: ReactNode): El[] => Array.isArray(node) ? node.flatMap(walk) : isValidElement<{ children?: ReactNode }>(node) ? [node as El, ...walk(node.props.children)] : [];
const reset = () => { hooks.at = 0; hooks.ref = 0; };
const html = () => { reset(); return renderToStaticMarkup(<GuildForget />).replace(/&#x27;/g, "'"); };
const buttons = () => { reset(); return walk(GuildForget()).filter(el => el.type === 'button'); }, labels = () => buttons().map(b => [b.props.children, !!b.props.disabled]);
const names = () => labels().map(([l]) => l), click = (label: string) => buttons().find(b => b.props.children === label)!.props.onClick!();
const flush = () => new Promise(resolve => setTimeout(resolve, 0));
const later = () => { const d = {} as { done: Promise<unknown>; ok: (v: unknown) => void }; d.done = new Promise(ok => Object.assign(d, { ok })); return d; };
const sent = () => request.mock.calls.map(call => call.length === 1 ? call[0] : call);
const opened = async (s: unknown = status()) => { hooks.state = []; hooks.refs = []; hooks.effects = []; request.mockReset().mockResolvedValueOnce(s); html(); hooks.effects[0](); await flush(); return html(); };
const answer = async (label: string, reply: unknown, reread: unknown = null) => { request.mockResolvedValueOnce(reply).mockResolvedValueOnce(reread); click(label); await flush(); return html(); };
const note = () => html().match(/<p class="notice( error)?" role="(alert|status)">([^<]*)<\/p><\/article>$/)?.slice(1);
beforeEach(() => { request.mockReset(); hooks.state = []; hooks.refs = []; hooks.effects = []; reset(); });

it('the mount reads only the local status; nothing shows while pending, on a failed read or an untrusted status', async () => {
  const read = later(); request.mockReturnValueOnce(read.done);
  expect(html()).toBe(''); hooks.effects[0](); expect([html(), sent()]).toEqual(['', ['guild_forget_status']]);
  read.ok(status()); await flush(); expect(html()).toBe(`${HEAD}<p>${LINE.ready}</p><div class="actions"><button>Leave and forget me</button></div></article>`);
  for (const bad of [Promise.reject(new Error('engine stopped')), null, { state: 'ready' }, status({ configured: 'true' }), status({ pending_forget: 'yes' }), status({ state: 'error' }), status({ receipt: { receipt_id: ID } })])
    expect(await opened(bad)).toBe('');
  expect(sent()).toEqual(['guild_forget_status']);
  for (const key of ['none', 'corrupt', 'unavailable']) for (const pending_forget of [false, true]) { // paired needs a present key: never offer Leave or Retry on a contradiction
    expect(await opened(status({ key, pending_forget }))).toBe(''); expect(sent()).toEqual(['guild_forget_status']);
  }
});
it('the placement: the block is the last thing on the Guild tab, directly after Guild consent', async () => {
  const consent = { state: 'ready', reason: null, configured: true, paired: true, key: 'present', local_granted: false, pending_revoke: false };
  request.mockImplementation(async (action: string) => action === 'guild_forget_status' ? status() : action === 'guild_consent_status' ? consent : action === 'guild_matrix_view' ? { state: 'off', reason: 'hub_not_configured', next: null } : null);
  const page = () => { reset(); return renderToStaticMarkup(<GuildView status={null} error="" onRetry={() => {}} packages={null} />).replace(/&#x27;/g, "'"); };
  page(); for (const effect of hooks.effects) effect(); await flush();
  const after = page().split('<h2 id="guild-consent-heading">Guild consent</h2>')[1] ?? '';
  expect(after.slice(after.indexOf('</article>') + '</article>'.length)).toBe(`${HEAD}<p>${LINE.ready}</p><div class="actions"><button>Leave and forget me</button></div></article></section>`);
});
it('D-025: Leave and forget me asks first, lists what goes, says Discord copies stay and the 7-day backups, and only Confirm sends confirm: true', async () => {
  await opened(); click('Leave and forget me');
  expect(html()).toContain(`<p>${FORGET.lead}</p><ul>${FORGET.items.map(item => `<li>${item}</li>`).join('')}</ul><p>${FORGET.discord}</p><p>${FORGET.backup}</p>`);
  expect([FORGET.discord, FORGET.backup, sent()]).toEqual(['Copies already posted to Discord are not recalled.', expect.stringContaining('7 days'), ['guild_forget_status']]);
  expect(labels()).toEqual([['Confirm leave and forget me', false], ['Cancel', false]]);
  click('Cancel'); expect([names(), html().includes(FORGET.lead), sent()]).toEqual([['Leave and forget me'], false, ['guild_forget_status']]);
  click('Leave and forget me');
  expect(await answer('Confirm leave and forget me', { state: 'forgotten', reason: null, receipt_id: ID, at: AT, guild_id: 'g1', device_id: 'd1', discord_id: '42' }, GONE))
    .toBe(`${HEAD}<p>${LINE.receipt}</p><p>Receipt ${ID} from ${WHEN}</p><p class="notice" role="status">${DONE.forgotten}</p></article>`);
  expect([sent(), names()]).toEqual([['guild_forget_status', ['guild_forget', CONFIRM], 'guild_forget_status'], []]);
  expect(await opened(GONE)).toBe(`${HEAD}<p>${LINE.receipt}</p><p>Receipt ${ID} from ${WHEN}</p></article>`); // kept across a remount
  expect(await opened(status({ paired: false, key: 'none' }))).toBe(`${HEAD}<p>${LINE.unpaired}</p></article>`); // gone after a new pairing or clear
});
it('401 auth_invalid: the hub no longer recognizes this PC, local data cleared, no receipt, even when the re-read fails', async () => {
  await opened(); click('Leave and forget me');
  const shown = await answer('Confirm leave and forget me', { state: 'forgotten_unrecognized', reason: 'auth_invalid', http_status: 401 }, Promise.reject(new Error('x')));
  expect([shown.includes('Receipt'), note(), names()]).toEqual([false, [undefined, 'status', DONE.forgotten_unrecognized], []]);
});
it('ask-ctfixd: a pending hub forget offers Retry only while paired, with Clear this PC only, and both ask first', async () => {
  await opened(); click('Leave and forget me');
  await answer('Confirm leave and forget me', { state: 'pending', reason: 'network_error', http_status: 0, next: 'retry' }, status({ pending_forget: true }));
  expect([html().includes(`<p>${LINE.ready}</p><p>${LINE.pending}</p>`), note()?.[2], names()]).toEqual([true, DONE.pending, ['Retry leave and forget me', 'Clear this PC only']]);
  click('Retry leave and forget me'); expect([names(), sent().length]).toEqual([['Confirm leave and forget me', 'Cancel'], 3]);
  await answer('Confirm leave and forget me', { state: 'pending', reason: 'unavailable', http_status: 503, next: 'retry' }, null); // re-read failed: still pending, from the answer
  expect([sent().slice(3), names()]).toEqual([[['guild_forget', CONFIRM], 'guild_forget_status'], ['Retry leave and forget me', 'Clear this PC only']]);
  for (const s of [status({ paired: false, pending_forget: true }), status({ state: 'off', configured: false, pending_forget: true }), status({ paired: false, key: 'none', pending_forget: 'unreadable' })]) {
    await opened(s); expect(names()).toEqual(['Clear this PC only']);
  }
  expect(html()).toContain(`<p class="notice error" role="alert">${LINE.unreadable}</p>`);
  click('Clear this PC only'); expect([html().includes(`<p>${CLEAR}</p>`), names(), sent()]).toEqual([true, ['Confirm clear this PC only', 'Cancel'], ['guild_forget_status']]);
  await answer('Confirm clear this PC only', { state: 'cleared_local', reason: null }, status({ paired: false, key: 'none' }));
  expect([sent().slice(1), note()?.[2], names()]).toEqual([[['guild_forget_clear_local', CONFIRM], 'guild_forget_status'], DONE.cleared_local, []]);
  expect(await opened(status({ configured: false, state: 'off' }))).toContain(`<p>${LINE.no_hub}</p>`); expect(names()).toEqual(['Clear this PC only']); // paired, no hub
});
it('R2b: a partial clear with a failed re-read shows no status, only Clear this PC only and Check again, never a stale Retry', async () => {
  for (const failed of [['guild-sharing-state.json'], ['device_key', 'guild-pairing.json']]) {
    await opened(status({ pending_forget: true })); click('Clear this PC only');
    expect(await answer('Confirm clear this PC only', { state: 'wipe_incomplete', reason: 'partial_wipe', failed }, Promise.reject(new Error('x')))).not.toMatch(/Leaving asks|hasn't confirmed|\.json|device_key/);
    expect([names(), note()?.[1]]).toEqual([['Clear this PC only', 'Check again'], 'alert']);
  }
});
it('the no-status view: Check again reads only guild_forget_status, with no confirm, and goes once a status is trusted', async () => {
  await opened(); click('Leave and forget me'); await answer('Confirm leave and forget me', { state: 'key_unavailable', reason: 'key_unavailable' }, null);
  expect([html(), names()]).toEqual([`${HEAD}<div class="actions"><button>Check again</button></div><p class="notice error" role="alert">${SAID.key_unavailable}</p></article>`, ['Check again']]);
  request.mockResolvedValueOnce({ state: 'error' }); click('Check again'); await flush(); expect(names()).toEqual(['Check again']);
  request.mockResolvedValueOnce(status({ paired: false, key: 'unavailable' })); click('Check again'); await flush();
  expect([sent().slice(3), names(), html()]).toEqual([['guild_forget_status', 'guild_forget_status'], [], `${HEAD}<p>${LINE.unavailable}</p><p class="notice error" role="alert">${SAID.key_unavailable}</p></article>`]);
});
it('F6 then C2: the receipt the hub gave stays through Clear this PC only, and the note says the rest is now cleared', async () => {
  await opened(); click('Leave and forget me');
  await answer('Confirm leave and forget me', { state: 'wipe_incomplete', reason: 'partial_wipe', hub: 'forgotten', failed: ['guild-pairing.json'], receipt_id: ID, at: AT }, null);
  expect([html().includes(`${HEAD}<p>Receipt ${ID} from ${WHEN}</p>`), note(), names()]).toEqual([true, [' error', 'alert',
    `The guild hub forgot you, but Kitguide couldn't clear the saved guild pairing on this PC, so it is not fully cleared. Clear this PC only tries again. ${DONE.note_it}`], ['Clear this PC only', 'Check again']]);
  click('Clear this PC only'); await answer('Confirm clear this PC only', { state: 'cleared_local', reason: null }, status({ paired: false, key: 'none' }));
  expect(html()).toBe(`${HEAD}<p>${LINE.receipt}</p><p>Receipt ${ID} from ${WHEN}</p><p class="notice error" role="alert">${DONE.cleared_rest} ${DONE.note_it}</p></article>`);
});
it('a leftover key, and a corrupt or unreachable key beside a pending line, offer Clear this PC only', async () => {
  expect(await opened(status({ paired: false }))).toBe(`${HEAD}<p>${LINE.leftover}</p><div class="actions"><button class="text-button">Clear this PC only</button></div></article>`);
  for (const key of ['corrupt', 'unavailable']) {
    expect(await opened(status({ paired: false, key, pending_forget: true }))).toContain(`<p>${LINE[key as 'corrupt']}</p><p>${LINE.pending}</p>`); expect(names()).toEqual(['Clear this PC only']);
  }
});
it('unpaired with a corrupt or unreachable key says so; a corrupt key offers Clear this PC only', async () => {
  for (const [key, line, offer] of [['corrupt', LINE.corrupt, ['Clear this PC only']], ['unavailable', LINE.unavailable, []], ['none', LINE.unpaired, []]] as const)
    for (const fields of [{}, { state: 'off', reason: 'hub_not_configured', configured: false }]) {
      expect(await opened(status({ ...fields, paired: false, key }))).toContain(`<p>${line}</p>`); expect(names()).toEqual(offer);
    }
  expect(await opened(status({ paired: false, key: 'corrupt', receipt: GONE.receipt }))).toContain(`<p>${LINE.corrupt}</p><p>Receipt ${ID}`);
  click('Clear this PC only'); expect([names(), sent()]).toEqual([['Confirm clear this PC only', 'Cancel'], ['guild_forget_status']]);
});
it('the busy error and typed refusals leave calm notes; nothing crashes or claims a wipe', async () => {
  await opened(); click('Leave and forget me'); request.mockRejectedValueOnce(new Error('An action is still running. Wait for its result.')).mockResolvedValueOnce(status());
  click('Confirm leave and forget me'); await flush();
  expect([note(), names(), html().includes('still running. Wait for its result.')]).toEqual([[undefined, 'status', DONE.rejected], ['Leave and forget me'], false]);
  for (const [reply, said, offer] of [[{ state: 'hub_not_configured', reason: 'hub_not_configured', next: 'clear_local' }, SAID.hub_not_configured, true], [{ state: 'not_paired', reason: 'not_paired' }, SAID.not_paired, false],
    [{ state: 'key_corrupt', reason: 'key_corrupt' }, SAID.key_corrupt, true], [{ state: 'key_unavailable', reason: 'key_unavailable' }, SAID.key_unavailable, false],
    [{ state: 'refused', reason: 'confirm_required' }, SAID.confirm_required, false], [{ state: 'refused', reason: 'member_suspended', http_status: 403 }, SAID.hub, true]] as const) {
    await opened(); click('Leave and forget me'); await answer('Confirm leave and forget me', reply, status());
    expect([note()?.[2], names().includes('Clear this PC only')]).toEqual([said, offer]);
  }
});
it('one action at a time: disabled in flight, a second click sends nothing, late results after a newer run or unmount are dropped', async () => {
  const [first, second, forget] = [later(), later(), later()];
  request.mockReturnValueOnce(first.done).mockReturnValueOnce(second.done).mockReturnValueOnce(forget.done);
  html(); hooks.effects[0]()(); const stop = hooks.effects[0](); // StrictMode: mount, clean up, mount again
  second.ok(status()); await flush(); first.ok(status({ paired: false, key: 'none' })); await flush(); expect(names()).toEqual(['Leave and forget me']);
  click('Leave and forget me'); click('Confirm leave and forget me'); click('Confirm leave and forget me');
  expect([sent(), labels().every(([, off]) => off)]).toEqual([['guild_forget_status', 'guild_forget_status', ['guild_forget', CONFIRM]], true]);
  stop(); forget.ok({ state: 'forgotten', reason: null, receipt_id: ID, at: AT }); await flush();
  expect([html().includes(DONE.forgotten), request.mock.calls.length]).toEqual([false, 3]);
});
it('the real engine default (no hub) shows one calm line with none of the words other Guild scenarios forbid', async () => {
  const shown = [await opened(DEFAULT), await opened({ ...DEFAULT, key: 'none' })].join('') + LINE.corrupt; // off Windows, on Windows, a corrupt key
  expect(shown).toBe([LINE.unavailable, LINE.unpaired].map(line => `${HEAD}<p>${line}</p></article>`).join('') + LINE.corrupt); expect(names()).toEqual([]);
  for (const word of ["isn't available", "isn't connected", "isn't paired", 'Turn off sharing', "Couldn't", 'left out', 'guildhub-share', 'goldfixmaps', 'null', 'undefined'])
    expect(shown.toLowerCase()).not.toContain(word.toLowerCase());
});
it('the sources hold no URL, storage, logging, colour literal, inline style or new class, and the copy is calm sentence case', async () => {
  for (const text of [source, helperSource]) expect(text).not.toMatch(/https?:|fetch|XMLHttpRequest|localStorage|sessionStorage|cookie|invoke|@tauri-apps|console\.|setTimeout|setInterval|#[0-9a-f]{3,8}\b|\b(rgba?|hsla?)\(|style=|animation|transition|tabIndex|tailwind|shadcn|dangerously/i);
  // Keyboard and reduced motion: every control is a native button (focusable, Enter and Space), and nothing animates.
  await opened(status({ pending_forget: true })); reset(); expect(walk(GuildForget()).filter(el => el.props.onClick).every(el => el.type === 'button')).toBe(true);
  expect([source.match(/from '[^']*'/g), helperSource.match(/from '[^']*'/g), source.match(/request\(/g)?.length]).toEqual([["from 'react'", "from './api'", "from './guildForget.ts'"], null, 2]);
  await opened(status({ pending_forget: true })); click('Clear this PC only'); const clear = html();
  await opened(); click('Leave and forget me'); await answer('Confirm leave and forget me', { state: 'pending', reason: 'network_error', http_status: 0 }, status({ pending_forget: 'unreadable' }));
  const views = [clear, html(), await opened(GONE), await opened(DEFAULT)].join('');
  expect(new Set(views.match(/class="[^"]*"/g))).toEqual(new Set(['panel', 'actions', 'primary', 'text-button', 'notice error'].map(name => `class="${name}"`)));
  for (const head of views.match(/<(h2|button)[^>]*>[^<]+/g) ?? []) expect(head.split('>')[1].replace(/\bPC\b/g, 'pc')).toMatch(/^[A-Z][^A-Z]*$/);
  expect(views).not.toMatch(/!|\bMember\b|could not be read:/);
});
