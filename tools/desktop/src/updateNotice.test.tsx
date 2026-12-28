import { beforeEach, describe, expect, it, vi } from 'vitest';
import { isValidElement, type ReactElement, type ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
const invoke = vi.hoisted(() => vi.fn());
vi.mock('@tauri-apps/api/core', () => ({ invoke }));
// No DOM here: the hook's state, ref and effect are stand-ins, so a test runs the mount effect by hand (as in homeMigrationNotice.test.tsx).
const hooks = vi.hoisted(() => ({ effects: [] as (() => unknown)[], setState: (() => {}) as (state: unknown) => void }));
vi.mock('react', async real => ({ ...(await real<object>()), useState: (init: unknown) => [init, hooks.setState], useRef: (current: unknown) => ({ current }),
  useEffect: (effect: () => unknown) => { hooks.effects.push(effect); } }));
import { BUSY_MESSAGE, INSTALL_ERROR, UpdateNotice, UpdateNoticeView, createUpdateNoticeController, normalizeUpdatePayload, type UpdateNoticeState } from './updateNotice';
import source from './updateNotice.tsx?raw';
import appSource from './App.tsx?raw';

const IDLE = { status: 'idle' }, CHECKING = { status: 'checking' }, DISMISSED = { status: 'dismissed' };
const payload = (version: string, notes: string | null = null, pub_date: string | null = null) => ({ version, notes, pub_date });
const available = (update = payload('0.7.0'), installing = false, installError: string | null = null) => ({ status: 'available', update, installing, installError }) as UpdateNoticeState;
const html = (node: ReactNode) => renderToStaticMarkup(<>{node}</>).replace(/&#x27;/g, "'");
const view = (state: UpdateNoticeState, suppressed = false, onInstall = vi.fn(), onDismiss = vi.fn()) => UpdateNoticeView({ suppressed, state, onInstall, onDismiss });
const buttons = (node: ReactNode): ReactElement<{ onClick: () => void; disabled?: boolean }>[] => Array.isArray(node) ? node.flatMap(buttons) : !isValidElement(node) ? []
  : [...(node.type === 'button' ? [node as ReactElement<{ onClick: () => void }>] : []), ...buttons((node.props as { children?: ReactNode }).children)];
// A controller over scripted shell replies; `seen` is every state it published.
const run = (replies: Record<string, () => Promise<unknown>>) => {
  const seen: UpdateNoticeState[] = [], call = vi.fn((command: string) => replies[command]());
  return { c: createUpdateNoticeController(call, state => seen.push(state)), call, seen, installs: () => call.mock.calls.filter(([command]) => command === 'install_update').length };
};
const deferred = () => { let settle!: { resolve: (value: unknown) => void; reject: (reason: unknown) => void }; const promise = new Promise((resolve, reject) => { settle = { resolve, reject }; }); return { promise, ...settle }; }, flush = () => new Promise(resolve => setTimeout(resolve, 0));
beforeEach(() => { invoke.mockReset(); hooks.effects = []; hooks.setState = vi.fn(); vi.unstubAllGlobals(); });

describe('normalizeUpdatePayload: the one validation point', () => {
  it.each([
    [{ version: '0.7.0', notes: 'Faster checks.', pub_date: '2026-12-27T10:00:00Z' }, payload('0.7.0', 'Faster checks.', '2026-12-27T10:00:00Z')],
    [{ version: ' 1.2.3-beta.1 ' }, payload('1.2.3-beta.1')], [{ version: '1.2.3', notes: null, pub_date: null, extra: '<script>' }, payload('1.2.3')],
    [{ version: '1.2.3', notes: ' a\r\nb ', pub_date: ' 2028-02-29T23:59:59.123456789+05:30 ' }, payload('1.2.3', 'a\nb', '2028-02-29T23:59:59.123456789+05:30')],
    [{ version: '999999.0.0', notes: 'y'.repeat(400), pub_date: '2026-12-27T00:00:00-08:00' }, payload('999999.0.0', 'y'.repeat(400), '2026-12-27T00:00:00-08:00')],
    [{ version: '1.0.0', notes: '\u{1F600}'.repeat(200) }, payload('1.0.0', '\u{1F600}'.repeat(200))], [{ version: '1.0.0'.padStart(34).padEnd(64) }, payload('1.0.0')], [Object.assign(Object.create(null), { version: '1.0.0' }), payload('1.0.0')],
  ])('keeps only validated fields: %j', (raw, expected) => {
    const out = normalizeUpdatePayload(raw); expect(out).toStrictEqual(expected); expect(out).not.toBe(raw); expect(Object.keys(out ?? {})).toEqual(['version', 'notes', 'pub_date']);
  });
  it.each([...['', '   ', '\n', 'x'.repeat(401), '\u{1F600}'.repeat(201), '\u{1F600}'.repeat(400), 'x'.repeat(399) + '\u{1F600}', ` ${'x'.repeat(400)}`, 'x'.repeat(100_000), 7, true, ['x'], [, ,], {}, new String('x'),
    'a\u0007b', 'a\tb', 'a\rb', 'a\u0000', 'a\u202eb', 'a\u0085b', '\ud800x'].map(notes => ({ notes })),
  ...['', ' ', 'd'.repeat(65), '2'.repeat(100_000), 0, 1766829600, true, ['2026-12-27T10:00:00Z'], {}, new Date(), '2026-12-27 10:00:00.0 +00:00:00', '2026-12-27',
    '2026-12-27T10:00:00', '2026-12-27t10:00:00z', '2026-13-01T00:00:00Z', '2026-02-30T00:00:00Z', '2027-02-29T00:00:00Z', '2026-12-27T24:00:00Z', '2026-12-27T10:60:00Z',
    '2026-12-27T10:00:60Z', '2026-12-27T10:00:00+24:00', '2026-12-27T10:00:00+0530', '0099-12-27T10:00:00Z', '+2026-12-27T10:00:00Z', 'x2026-12-27T10:00:00Z',
    '2026-12-27T10:00:00Zjunk', '2026-12-27\nT10:00:00Z', '2026-12-27T10:00:00\u0000Z', `2026-12-27T10:00:00.${'1'.repeat(10)}Z`].map(pub_date => ({ pub_date }))])(
    'a present but malformed, blank or oversized notes or pub_date fails the whole reply closed: %j', field => {
      expect(normalizeUpdatePayload({ version: '1.0.0', notes: 'n', pub_date: '2026-12-27T10:00:00Z', ...field })).toBeNull();
    });
  it.each([null, undefined, 7, '1.2.3', true, [], ['1.2.3'], [, ,], Object.assign(['x'], { version: '1.2.3' }), new Date(), Object.create({ version: '1.2.3' }), {},
    ...['', '   ', '\t', 1.2, {}, null, 'v1.2.3', '1.2', '1.2.3.4', '1.2.3x', 'x1.2.3', '../1.2.3', '1.2.3-', '1.2.3-a b', '1.2.3+build', '1.2\u0000.3', '\uff11.2.3',
      '1234567.0.0', '1.0.0'.padStart(34).padEnd(67), '9'.repeat(10_000), `1.2.3-${'a'.repeat(33)}`].map(version => ({ version, notes: 'n' }))])('fails closed to null: %j', raw => expect(normalizeUpdatePayload(raw)).toBeNull());
});

describe('the startup check: once, silent on failure, never installs', () => {
  it.each([
    ['available', () => Promise.resolve({ version: '0.7.0', notes: 'Faster.' }), available(payload('0.7.0', 'Faster.'))],
    ['up to date', () => Promise.resolve(null), IDLE], ['malformed', () => Promise.resolve({ version: 'v0.7' }), IDLE],
    ['check error', () => Promise.reject('Update check failed: offline'), IDLE], ['timeout', () => Promise.reject(new Error('timed out')), IDLE], ['throws', () => { throw new Error('no updater'); }, IDLE],
  ])('%s', async (_, reply, final) => {
    const { c, call, seen } = run({ check_for_update: reply });
    await c.check(); await c.check();
    expect([seen, call.mock.calls]).toEqual([[CHECKING, final], [['check_for_update']]]);
  });
  it('mounts: checks once when not suppressed, and while homeStopped neither checks nor renders', async () => {
    invoke.mockResolvedValue({ version: '0.7.0' });
    expect(html(UpdateNotice({ suppressed: true }))).toBe('');
    expect([hooks.effects.map(effect => effect()), invoke.mock.calls.length]).toEqual([[undefined], 0]);
    expect(html(UpdateNotice({}))).toBe('');
    const cleanups = hooks.effects.slice(1).map(effect => effect());
    await vi.waitFor(() => expect(hooks.setState).toHaveBeenLastCalledWith(available()));
    expect([invoke.mock.calls, typeof cleanups[0]]).toEqual([[['check_for_update']], 'function']);
    expect(html(view(available(), true))).toBe('');
  });
  it('a check that settles after unmount publishes nothing more', async () => {
    const late = deferred(); invoke.mockReturnValue(late.promise); UpdateNotice({ suppressed: false }); const cleanup = hooks.effects[0]() as () => void;
    cleanup(); late.resolve({ version: '0.7.0' }); await flush(); expect(vi.mocked(hooks.setState).mock.calls).toEqual([[CHECKING]]);
  });
});

describe('the notice', () => {
  it('shows the version, notes and two buttons with the existing notice styling; nothing for any other state', () => {
    expect(html(view(available(payload('0.7.0', 'Faster checks.'))))).toBe('<div class="notice" role="status"><p>Kitguide 0.7.0 is available.</p><p>Faster checks.</p><button>Install update</button><button class="text-button">Dismiss</button></div>');
    expect(html(view(available(payload('0.7.0'), true)))).toBe('<div class="notice" role="status"><p>Kitguide 0.7.0 is available.</p><button disabled="">Installing update…</button><button class="text-button" disabled="">Dismiss</button></div>');
    expect(html(view(available(payload('0.7.0'), false, INSTALL_ERROR)))).toBe(`<div class="notice" role="status"><p>Kitguide 0.7.0 is available.</p><p>${INSTALL_ERROR}</p><button>Install update</button><button class="text-button">Dismiss</button></div>`);
    for (const state of [IDLE, CHECKING, DISMISSED] as UpdateNoticeState[]) expect(html(view(state))).toBe('');
  });
  it.each([['Fix A\nFix B', 'Fix A<br/>Fix B'], ['Fix A\r\nFix B', 'Fix A<br/>Fix B'], ['A\n\n\nB', 'A<br/><br/><br/>B'], [' A \n B \n', 'A <br/> B'], ['one line', 'one line'],
    ['<b>x</b>\r\n& "y"', '&lt;b&gt;x&lt;/b&gt;<br/>&amp; &quot;y&quot;']])('shows the new lines of the notes as line breaks, as plain text: %j', (notes, shown) => {
    const update = normalizeUpdatePayload({ version: '0.7.0', notes }) as ReturnType<typeof payload>;
    expect(html(view(available(update)))).toBe(`<div class="notice" role="status"><p>Kitguide 0.7.0 is available.</p><p>${shown}</p><button>Install update</button><button class="text-button">Dismiss</button></div>`);
  });
  it('each button acts once per click and never on render', () => {
    const [onInstall, onDismiss] = [vi.fn(), vi.fn()], [install, dismiss] = buttons(view(available(), false, onInstall, onDismiss));
    expect([onInstall.mock.calls.length, onDismiss.mock.calls.length]).toEqual([0, 0]);
    install.props.onClick(); dismiss.props.onClick(); expect([onInstall.mock.calls.length, onDismiss.mock.calls.length]).toEqual([1, 1]);
  });
  it('Dismiss hides it for this session only: nothing is stored, sent or timed', async () => {
    const storage = () => ({ setItem: vi.fn(), getItem: vi.fn(), removeItem: vi.fn() }), [local, session] = [storage(), storage()];
    vi.stubGlobal('localStorage', local); vi.stubGlobal('sessionStorage', session); const { c, call } = run({ check_for_update: () => Promise.resolve({ version: '0.7.0' }) });
    await c.check(); c.dismiss();
    expect([c.state, html(view(c.state)), call.mock.calls.length]).toEqual([DISMISSED, '', 1]);
    expect([...Object.values(local), ...Object.values(session)].map(spy => spy.mock.calls.length)).toEqual([0, 0, 0, 0, 0, 0]);
    expect(source).not.toMatch(/localStorage|sessionStorage|cookie|setTimeout|setInterval|fetch\(|download_and_install|#[0-9a-f]{3,8}\b|style=/i);
    expect(source).not.toMatch(/connected|updateCheckSuppressed|Array\.from/); // sent at every start; sizes are .length on the value as received
  });
});

describe('Install update: one at a time, retryable, stale replies ignored', () => {
  it('a double click installs once; a failure keeps the notice with a retryable message; a retry installs again', async () => {
    const attempt = deferred();
    const { c, installs } = run({ check_for_update: () => Promise.resolve({ version: '0.7.0' }), install_update: () => attempt.promise });
    void c.install(); expect(installs()).toBe(0); // nothing to install before the check finds an update
    await c.check(); const first = c.install(); void c.install(); c.dismiss();
    expect([installs(), c.state]).toEqual([1, available(payload('0.7.0'), true)]);
    attempt.reject('Update install failed: bad signature at C:\\x'); await first;
    expect(c.state).toEqual(available(payload('0.7.0'), false, INSTALL_ERROR));
    expect(html(view(c.state))).not.toMatch(/signature|C:/);
    void c.install(); expect([installs(), c.state]).toEqual([2, available(payload('0.7.0'), true)]);
  });
  it('a check that settles after Dismiss, or a check or install that settles after unmount, changes nothing', async () => {
    const check = deferred(), dismissed = run({ check_for_update: () => check.promise });
    const pending = dismissed.c.check(); dismissed.c.dismiss(); check.resolve({ version: '0.7.0' }); await pending; expect(dismissed.seen).toEqual([CHECKING, DISMISSED]);
    const attempt = deferred(), gone = run({ check_for_update: () => Promise.resolve({ version: '0.7.0' }), install_update: () => attempt.promise });
    await gone.c.check(); const install = gone.c.install(); gone.c.dispose(); attempt.reject('late'); await install; void gone.c.install();
    expect([gone.seen.length, gone.installs()]).toEqual([3, 1]);
    const unmounted = run({ check_for_update: () => Promise.resolve({ version: '0.7.0' }) }); unmounted.c.dispose(); await unmounted.c.check(); expect(unmounted.seen).toEqual([]);
  });
});

describe('an addon update still running: the fixed busy text on an exact refusal only', () => {
  const BUSY_REFUSAL = 'An addon update is still running. Wait for it to finish, then try Install update again.';
  it.each([
    ['the refusal string', BUSY_REFUSAL, BUSY_MESSAGE], ['an Error with exactly its message', new Error(BUSY_REFUSAL), BUSY_MESSAGE],
    ['a reply that contains it', `Update install failed: ${BUSY_REFUSAL}`, INSTALL_ERROR], ['padded', ` ${BUSY_REFUSAL} `, INSTALL_ERROR],
    ['without its period', BUSY_REFUSAL.slice(0, -1), INSTALL_ERROR], ['in another case', BUSY_REFUSAL.toLowerCase(), INSTALL_ERROR],
    ['an Error that contains it', new Error(`${BUSY_REFUSAL} at C:\\x`), INSTALL_ERROR], ['a non-Error object', { message: BUSY_REFUSAL }, INSTALL_ERROR],
    ['a String object', new String(BUSY_REFUSAL), INSTALL_ERROR], ['an array', [BUSY_REFUSAL], INSTALL_ERROR], ['empty', '', INSTALL_ERROR],
    ['null', null, INSTALL_ERROR], ['undefined', undefined, INSTALL_ERROR],
  ])('%s', async (_, rejection, shown) => {
    const { c, installs } = run({ check_for_update: () => Promise.resolve({ version: '0.7.0' }), install_update: () => Promise.reject(rejection) });
    await c.check(); await c.install();
    expect(c.state).toEqual(available(payload('0.7.0'), false, shown));
    expect(html(view(c.state))).toBe(`<div class="notice" role="status"><p>Kitguide 0.7.0 is available.</p><p>${shown}</p><button>Install update</button><button class="text-button">Dismiss</button></div>`);
    const retry = c.install(); expect([installs(), c.state]).toEqual([2, available(payload('0.7.0'), true)]); await retry; // retryable: it asks the shell again
  });
  it('the busy text is the refusal words, and a late refusal after unmount changes nothing', async () => {
    expect(BUSY_MESSAGE).toBe(BUSY_REFUSAL); expect(BUSY_MESSAGE).not.toBe(INSTALL_ERROR);
    const attempt = deferred(), gone = run({ check_for_update: () => Promise.resolve({ version: '0.7.0' }), install_update: () => attempt.promise });
    await gone.c.check(); const install = gone.c.install(); gone.c.dispose(); attempt.reject(BUSY_REFUSAL); await install;
    expect([gone.seen.map(state => state.status === 'available' && state.installError), gone.c.state]).toEqual([[false, null, null], available(payload('0.7.0'), true)]);
  });
});

describe('a stopped move only hides the notice', () => {
  it('a stop learned after mount hides the notice, drops the late reply and blocks install', async () => {
    const late = deferred(); invoke.mockReturnValue(late.promise);
    UpdateNotice({ suppressed: false }); const cleanup = hooks.effects[0]() as () => void;
    cleanup(); expect([html(UpdateNotice({ suppressed: true })), hooks.effects[1](), html(view(available(), true))]).toEqual(['', undefined, '']);
    late.resolve({ version: '0.7.0' }); await flush();
    expect([invoke.mock.calls, vi.mocked(hooks.setState).mock.calls]).toEqual([[['check_for_update']], [[CHECKING]]]);
    invoke.mockReset(); hooks.effects = []; hooks.setState = vi.fn(); invoke.mockResolvedValue({ version: '0.7.0' }); // the reply landed before the stop
    const shown = UpdateNotice({ suppressed: false }) as ReactElement<{ onInstall: () => void; onDismiss: () => void }>, stop = hooks.effects[0]() as () => void;
    await vi.waitFor(() => expect(hooks.setState).toHaveBeenLastCalledWith(available()));
    stop(); shown.props.onInstall(); shown.props.onDismiss(); await flush();
    expect([invoke.mock.calls, vi.mocked(hooks.setState).mock.calls]).toEqual([[['check_for_update']], [[CHECKING], [available()]]]);
  });
});

it('App mounts the notice right after the error notice; a stopped move hides it', () => {
  const app = appSource.replace(/\r\n/g, '\n');
  expect(app).toContain("<ErrorNotice error={error} onDismiss={() => setError('')}/>\n      <UpdateNotice suppressed={Boolean(homeStopped)} />\n");
  expect([app.match(/<UpdateNotice\b/g)?.length, app.match(/^import \{ UpdateNotice \} from '\.\/updateNotice';$/gm)?.length, app.split('setHomeStopped(').length - 1]).toEqual([1, 1, 1]);
});
