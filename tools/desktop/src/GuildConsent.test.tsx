import { beforeEach, expect, it, vi } from 'vitest';
import { isValidElement, type ReactElement, type ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
const request = vi.hoisted(() => vi.fn()); vi.mock('./api', () => ({ request, elapsedAge: () => '3 h old' }));
// No DOM here, so the hooks run on a stand-in as in GuildPairing.test.tsx: state slots and refs in call order, effects run by hand.
const hooks = vi.hoisted(() => ({ state: [] as unknown[], refs: [] as { current: unknown }[], at: 0, ref: 0, effects: [] as (() => () => void)[] }));
vi.mock('react', async real => ({ ...(await real<object>()), useRef: (value: unknown) => (hooks.refs[hooks.ref++] ??= { current: value }), useEffect: (fn: () => () => void) => { hooks.effects.push(fn); },
  useState: (init: unknown) => { const i = hooks.at++; if (!(i in hooks.state)) hooks.state[i] = init;
    return [hooks.state[i], (next: unknown) => { hooks.state[i] = typeof next === 'function' ? (next as (old: unknown) => unknown)(hooks.state[i]) : next; }]; } }));
import GuildConsent from './GuildConsent.tsx';
import { GuildView } from './GuildPage';
import { DONE, LINE, SAID } from './guildConsent.ts';
import source from './GuildConsent.tsx?raw';
import helperSource from './guildConsent.ts?raw';

const FIXED = { consent_group: 'addons.inventory', catalog_version: 1, section_version: 1 };
const status = (fields: object = {}) => ({ state: 'ready', reason: null, configured: true, paired: true, key: 'present', local_granted: false, pending_revoke: false, ...fields });
const DOC = '{\n  "format": "guildhub-share",\n  "note": "<b>x</b> & é"\n}', LABEL = 'Installed addons: family, version, managed flag and Forever-compatible flag, read from addon files only (D-013).';
const preview = (fields: object = {}) => ({ state: 'ready', reason: null, document_json: DOC, label: LABEL, audience: 'guild', stamps_on_send: true, omitted: 0, grant_enabled: true, ...FIXED, ...fields });
const UNAVAILABLE = { state: 'unavailable', reason: 'library_unavailable', grant_enabled: false, ...FIXED };
const AGREE = 'I have reviewed exactly what will be shared and agree to share it with my guild.';
const REMOVES = 'Turning this off removes your installed addons list from the guild hub, and this PC stops sharing it.';
const HEAD = '<article class="panel" aria-labelledby="guild-consent-heading"><h2 id="guild-consent-heading">Guild consent</h2>';
type El = ReactElement<{ children?: ReactNode; onClick?: () => void; onChange?: (e: { target: { checked: boolean } }) => void; onToggle?: (e: { currentTarget: { open: boolean } }) => void; disabled?: boolean }>;
const walk = (node: ReactNode): El[] => Array.isArray(node) ? node.flatMap(walk) : isValidElement<{ children?: ReactNode }>(node) ? [node as El, ...walk(node.props.children)] : [];
const reset = () => { hooks.at = 0; hooks.ref = 0; };
const html = () => { reset(); return renderToStaticMarkup(<GuildConsent />).replace(/&#x27;/g, "'"); };
const tree = () => { reset(); return walk(GuildConsent()); };
const buttons = () => tree().filter(el => el.type === 'button'), labels = () => buttons().map(b => [b.props.children, !!b.props.disabled]);
const click = (label: string) => buttons().find(b => b.props.children === label)!.props.onClick!();
const box = () => tree().find(el => el.type === 'input');
const open = () => tree().find(el => el.type === 'details')!.props.onToggle!({ currentTarget: { open: true } });
const tick = () => box()!.props.onChange!({ target: { checked: true } });
const flush = () => new Promise(resolve => setTimeout(resolve, 0));
const later = () => { const d = {} as { done: Promise<unknown>; ok: (v: unknown) => void }; d.done = new Promise(ok => Object.assign(d, { ok })); return d; };
const sent = () => request.mock.calls.map(call => call.length === 1 ? call[0] : call);
const opened = async (s: unknown = status(), p: unknown = preview()) => { hooks.state = []; hooks.refs = []; hooks.effects = []; request.mockReset().mockResolvedValueOnce(s).mockResolvedValueOnce(p);
  html(); hooks.effects[0](); await flush(); return html(); };
const note = () => html().match(/<p class="notice( error)?" role="(alert|status)">([^<]*)<\/p><\/article>$/)?.slice(1);
beforeEach(() => { request.mockReset(); hooks.state = []; hooks.refs = []; hooks.effects = []; reset(); });

it('D-036: the mount reads only the local status and preview; nothing shows while pending, on a failed read or an untrusted status', async () => {
  const read = later(); request.mockReturnValueOnce(read.done).mockResolvedValueOnce(preview());
  expect(html()).toBe(''); hooks.effects[0](); expect([html(), sent()]).toEqual(['', ['guild_consent_status']]);
  read.ok(status()); await flush(); expect(sent()).toEqual(['guild_consent_status', 'guild_consent_preview']); expect(html()).toContain(HEAD);
  for (const bad of [Promise.reject(new Error('engine stopped')), null, { state: 'ready' }, status({ configured: 'true' }), status({ pending_revoke: 'yes' }),
    status({ state: 'error', reason: 'consent_failed' }), status({ configured: false })]) expect(await opened(bad)).toBe(''); // Review 1 High 3: never Grant on an error status
  await opened(status({ local_granted: true })); expect(sent()).toEqual(['guild_consent_status', 'guild_consent_preview']); // offered, never sent by itself
});
it('the placement: the block is the last thing on the Guild tab, after the Guild sharing panel', async () => {
  request.mockImplementation(async (action: string) => action === 'guild_consent_status' ? status() : action === 'guild_consent_preview' ? preview() : action === 'guild_matrix_view' ? { state: 'off', reason: 'hub_not_configured', next: null } : { configured: false, key: 'none' });
  const page = () => { reset(); return renderToStaticMarkup(<GuildView status={null} error="" onRetry={() => {}} packages={null} />); };
  page(); for (const effect of hooks.effects) effect(); await flush(); const shown = page();
  expect([shown.indexOf('Guild pairing'), shown.indexOf('Guild sharing'), shown.indexOf('Guild consent')].every((n, i, all) => n > -1 && (i === 0 || n > all[i - 1]))).toBe(true);
  const tail = shown.split(HEAD)[1]; expect([tail.endsWith('</article></section>'), tail.split('</article>').length]).toEqual([true, 2]);
});
it('shows the label, the audience, the exact document as text in a closed preview and the send-time stamp note', async () => {
  const escaped = DOC.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  expect(await opened()).toContain(`${HEAD}<p>${LINE.off}</p><p>${LABEL}</p><p>Shared with: your guild</p><details class="external"><summary>Show exactly what will be shared</summary>`
    + `<pre class="release-notes">${escaped}</pre></details><p>The generated_at and observed_at times are filled in when the document is sent.</p>`);
  expect(html()).not.toMatch(/left out|<b>/);
  expect([await opened(status(), preview({ omitted: 1 })), await opened(status(), preview({ omitted: 3 }))].map(v => v.match(/<p>\d[^<]*left out\.<\/p>/)?.[0]))
    .toEqual(['<p>1 addon without a usable name is left out.</p>', '<p>3 addons without a usable name are left out.</p>']);
  const unavailable = await opened(status(), UNAVAILABLE);
  expect([unavailable.includes(`<p class="notice error" role="alert">${LINE.unavailable}</p>`), unavailable.includes('<pre'), labels()[0], box()?.props.disabled]).toEqual([true, false, ['Turn on sharing', true], true]);
});
it('turns sharing on only after the preview was opened and the opt-in ticked; granted and member_pending are shown truthfully', async () => {
  expect(await opened()).toContain(`<label class="checkbox"><input type="checkbox" disabled=""/> ${AGREE}</label>`);
  expect(labels()).toEqual([['Turn on sharing', true], ['Check with the guild hub', false]]);
  tick(); click('Turn on sharing'); expect([labels()[0], sent().length]).toEqual([['Turn on sharing', true], 2]); // ticked, preview never opened: nothing sent
  await opened(); open(); expect(box()!.props.disabled).toBe(false); click('Turn on sharing'); expect(sent()).toHaveLength(2); // opened, not ticked: nothing sent
  tick(); expect(labels()[0]).toEqual(['Turn on sharing', false]);
  request.mockResolvedValueOnce({ state: 'granted', reason: null, granted_at_ms: 1 }).mockResolvedValueOnce(status({ local_granted: true }));
  click('Turn on sharing'); await flush();
  expect([sent().slice(2), html().includes(`<p>${LINE.on}</p>`), note(), labels().map(([l]) => l)])
    .toEqual([['guild_consent_grant', 'guild_consent_status'], true, [undefined, 'status', DONE.granted], ['Turn off sharing', 'Check with the guild hub']]);
  await opened(); open(); tick(); request.mockResolvedValueOnce({ state: 'member_pending', reason: 'member_pending' }).mockRejectedValueOnce('busy');
  click('Turn on sharing'); await flush(); expect([note()?.[2], html().includes(LINE.off)]).toEqual([SAID.member_pending, true]);
  expect(html()).not.toMatch(/member_pending|busy/);
  await opened(); open(); tick(); request.mockResolvedValueOnce({ state: 'refused', reason: 'member_pending', http_status: 500 }).mockResolvedValueOnce(status());
  click('Turn on sharing'); await flush(); expect(html()).not.toContain('not approved'); // Review 1 High 1: only 403 member_pending says so
});
it('Review 1 High 2: after revoked_local the retry stays even when the re-read says no hub revoke is pending', async () => {
  for (const pending_revoke of [false, 'unreadable']) {
    await opened(status({ local_granted: true })); click('Turn off sharing');
    request.mockResolvedValueOnce({ state: 'revoked_local', reason: 'network_error', hub: 'pending', pending_error: 'consent_state_unreadable' }).mockResolvedValueOnce(status({ pending_revoke }));
    click('Turn off sharing'); await flush();
    expect([html().includes(`<p>${LINE.pending}</p>`), labels().map(([l]) => l)]).toEqual([true, ['Retry turning off on the guild hub', 'Check with the guild hub']]);
  }
  request.mockResolvedValueOnce({ state: 'revoked', reason: null, hub: 'done' }).mockResolvedValueOnce(status());
  click('Retry turning off on the guild hub'); await flush(); expect([note()?.[2], labels().map(([l]) => l)]).toEqual([DONE.revoked, ['Turn on sharing', 'Check with the guild hub']]);
});
it('turning off shows what it removes and needs the confirmation; a pending hub revoke offers retry, even after a failed re-read', async () => {
  expect(await opened(status({ local_granted: true }))).not.toContain('<input');
  click('Turn off sharing'); expect([html().includes(`<p>${REMOVES}</p>`), labels().map(([l]) => l)]).toEqual([true, ['Turn off sharing', 'Keep sharing', 'Check with the guild hub']]);
  click('Keep sharing'); expect([html().includes(REMOVES), sent()]).toEqual([false, ['guild_consent_status', 'guild_consent_preview']]);
  click('Turn off sharing'); request.mockResolvedValueOnce({ state: 'revoked_local', reason: 'network_error', hub: 'pending' }).mockResolvedValueOnce(null);
  click('Turn off sharing'); await flush();
  expect([sent().slice(2), html().includes(`<p>${LINE.pending}</p>`), note()?.[2], labels()[0]]).toEqual([['guild_consent_revoke', 'guild_consent_status'], true, DONE.revoked_local, ['Retry turning off on the guild hub', false]]);
  request.mockResolvedValueOnce({ state: 'revoked', reason: null, hub: 'done' }).mockResolvedValueOnce(status());
  click('Retry turning off on the guild hub'); await flush();
  expect([sent().slice(4), note()?.[2], html().includes(`<p>${LINE.off}</p>`), labels()[0][0]]).toEqual([['guild_consent_revoke', 'guild_consent_status'], DONE.revoked, true, 'Turn on sharing']);
  await opened(status({ local_granted: true })); click('Turn off sharing'); request.mockResolvedValueOnce({ state: 'error', reason: 'consent_state_unreadable' }).mockRejectedValueOnce('busy');
  click('Turn off sharing'); await flush(); expect([note(), html().includes(LINE.on)]).toEqual([[' error', 'alert', DONE.revoke_error], true]);
});
it('not connected, not paired, a corrupt key and an unreadable consent state: no Grant or Check, turning off stays available', async () => {
  const off = { state: 'off', reason: 'hub_not_configured', configured: false, paired: false, key: 'none' };
  expect([(await opened(status(off))).includes(`<p>${LINE.not_connected}</p>`), html().includes(LABEL), labels()]).toEqual([true, true, []]);
  await opened(status({ ...off, local_granted: true })); expect(labels()).toEqual([['Turn off sharing', false]]);
  await opened(status({ ...off, pending_revoke: true })); expect(labels()).toEqual([['Retry turning off on the guild hub', false]]);
  for (const [fields, said] of [[{ paired: false, key: 'none' }, SAID.not_paired], [{ paired: false, key: 'corrupt' }, SAID.key_corrupt], [{ paired: false, key: 'unavailable' }, SAID.key_unavailable]] as const) {
    expect((await opened(status({ ...fields, local_granted: true }))).includes(`<p>${said}</p>`)).toBe(true); expect(labels()).toEqual([['Turn off sharing', false]]);
  }
  // Review 2 High: after a remount an unreadable pending file may hide an owed hub revoke, so the pending line and Retry stay.
  const unreadable = await opened(status({ pending_revoke: 'unreadable' })), retry = ['Retry turning off on the guild hub', false];
  expect([unreadable.includes(`<p>${LINE.pending}</p>`), unreadable.includes(`<p class="notice error" role="alert">${LINE.unreadable}</p>`), labels()]).toEqual([true, true, [retry, ['Check with the guild hub', false]]]);
  await opened(status({ ...off, pending_revoke: 'unreadable' })); expect(labels()).toEqual([retry]);
  request.mockResolvedValueOnce({ state: 'revoked_local', reason: 'hub_not_configured', hub: 'pending' }).mockResolvedValueOnce(status({ ...off, pending_revoke: 'unreadable' }));
  click(retry[0] as string); await flush(); expect([sent().slice(2), labels()]).toEqual([['guild_consent_revoke', 'guild_consent_status'], [retry]]);
  expect((await opened(status({ pending_revoke: 'unreadable', local_granted: true }))).includes(`<p>${LINE.on}</p>`)).toBe(true); expect(labels()[0]).toEqual(['Turn off sharing', false]);
});
it('Check with the guild hub is sent only on click and compares the hub with this PC', async () => {
  const exact = { ...FIXED, audience: 'guild', granted_at: '2026-12-07T18:00:00Z' };
  await opened(status({ local_granted: true })); request.mockResolvedValueOnce({ state: 'ready', reason: null, consents: [exact] });
  click('Check with the guild hub'); await flush();
  expect([sent().slice(2), note()]).toEqual([['guild_consent_check'], [undefined, 'status', 'The guild hub and this PC agree: sharing is on.']]);
  await opened(); request.mockResolvedValueOnce({ state: 'ready', reason: null, consents: [exact] }); click('Check with the guild hub'); await flush();
  expect([note()?.[2], labels().map(([l]) => l)]).toEqual([DONE.hub_only, ['Turn on sharing', 'Turn off sharing', 'Check with the guild hub']]);
});
it('one action at a time: disabled in flight, a second click sends nothing, late results after a newer run or unmount are dropped', async () => {
  const [first, second, grant] = [later(), later(), later()];
  request.mockReturnValueOnce(first.done).mockReturnValueOnce(second.done).mockResolvedValueOnce(preview()).mockReturnValueOnce(grant.done);
  html(); hooks.effects[0]()(); const stop = hooks.effects[0](); // StrictMode: mount, clean up, mount again
  second.ok(status()); await flush(); first.ok(status({ state: 'off', reason: 'hub_not_configured', configured: false })); await flush(); expect(labels()[0]).toEqual(['Turn on sharing', true]);
  open(); tick(); click('Turn on sharing'); click('Turn on sharing'); click('Check with the guild hub');
  expect([sent(), labels().every(([, off]) => off), box()!.props.disabled]).toEqual([['guild_consent_status', 'guild_consent_status', 'guild_consent_preview', 'guild_consent_grant'], true, true]);
  stop(); grant.ok({ state: 'granted', reason: null }); await flush();
  expect([html().includes(LINE.on), request.mock.calls.length]).toEqual([false, 4]);
});
it('the sources hold no URL, storage, logging, colour literal, inline style or new class, and the copy is calm sentence case', async () => {
  for (const text of [source, helperSource]) expect(text).not.toMatch(/https?:|fetch|XMLHttpRequest|localStorage|sessionStorage|cookie|invoke|@tauri-apps|console\.|setTimeout|setInterval|#[0-9a-f]{3,8}\b|\b(rgba?|hsla?)\(|style=|tailwind|shadcn|dangerously/i);
  expect([source.match(/from '[^']*'/g), helperSource.match(/from '[^']*'/g), source.match(/request\(/g)?.length]).toEqual([["from 'react'", "from './api'", "from './guildConsent.ts'"], null, 1]);
  const views = [await opened(), await opened(status({ local_granted: true })), await opened(status({ state: 'off', reason: 'hub_not_configured', configured: false }), UNAVAILABLE), await opened(status({ pending_revoke: 'unreadable' }))].join('');
  expect(new Set(views.match(/class="[^"]*"/g))).toEqual(new Set(['panel', 'external', 'release-notes', 'checkbox', 'actions', 'primary', 'text-button', 'notice error'].map(name => `class="${name}"`)));
  for (const head of views.match(/<(h2|button|summary)[^>]*>[^<]+/g) ?? []) expect(head.split('>')[1]).toMatch(/^[A-Z][^A-Z]*$/);
  expect(views.replace(/<pre[^]*?<\/pre>/g, '')).not.toMatch(/!|\bMember\b|could not be read:/);
});
