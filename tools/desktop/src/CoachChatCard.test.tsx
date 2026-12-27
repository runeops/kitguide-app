import { beforeEach, expect, it, vi } from 'vitest';
import { isValidElement, type ReactElement, type ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
// @ts-expect-error -- Vitest runs on Node; the desktop tsconfig carries no Node types (as in todayPage.test.tsx).
import { readdirSync, readFileSync } from 'node:fs';
// No DOM here, so useState runs on a stand-in as in CoachSignin.test.tsx: state slots in call order, reset per render.
const hooks = vi.hoisted(() => ({ state: [] as unknown[], at: 0 }));
vi.mock('react', async real => ({ ...(await real<object>()),
  useState: (init: unknown) => { const i = hooks.at++; if (!(i in hooks.state)) hooks.state[i] = init;
    return [hooks.state[i], (next: unknown) => { hooks.state[i] = typeof next === 'function' ? (next as (old: unknown) => unknown)(hooks.state[i]) : next; }]; } }));
import CoachChatCard, { type CoachChatCardProps } from './CoachChatCard.tsx';
import source from './CoachChatCard.tsx?raw';
import type { CoachCardState, CoachTurnResult, CoachTurnStatus } from './coachTurnController';
import type { VerifiedCoachReply } from './coachCitations';
import type { CoachFinding, PreparedTurn } from './coachPack';

// Synthetic fixtures only. TURN is an empty frozen stand-in, so the card finds no manifest facts to expand there.
const TURN = Object.freeze({}) as unknown as PreparedTurn;
const card = (over: Partial<CoachCardState> = {}): CoachCardState => Object.freeze({ turn: TURN, follow_ups_used: 0, initial_sent: false, sent_pack_ids: Object.freeze([]), ...over });
const SENT = card({ initial_sent: true, follow_ups_used: 1, sent_pack_ids: Object.freeze(['pack-1']) });
const FINDINGS: readonly CoachFinding[] = Object.freeze([Object.freeze({ id: 'f1', severity: 'warn' as const, summary: 'Testa Shaman has <2> unspent talent points', fact_ids: Object.freeze(['fact.talents', 'fact.level']) }),
  Object.freeze({ id: 'f2', severity: 'info' as const, summary: 'Gear is current', fact_ids: Object.freeze([]) })]);
const result = (status: CoachTurnStatus, over: Partial<CoachTurnResult> = {}): CoachTurnResult => Object.freeze({ status, rung: null, reason: null,
  message: `Message for ${status}.`, pack_id: 'pack-1', copy_text: 'prompt', findings: Object.freeze([]), findings_text: '', follow_ups_left: 3,
  answer: null, citations: null, shared: null, state: card(), ...over });
const cites = (badge: VerifiedCoachReply['badge'], valid: string[], unknown: string[]): VerifiedCoachReply => Object.freeze({ citedFactIds: [...valid, ...unknown],
  validFactIds: valid, unknownFactIds: unknown, totalCitations: valid.length + unknown.length, unknownCount: unknown.length,
  hasCitations: valid.length + unknown.length > 0, allCitationsValid: unknown.length === 0 && valid.length > 0, badge });
const turnWith = (facts: unknown, sources: unknown) => Object.freeze({ pack: Object.freeze({ manifest: Object.freeze({ facts, sources }) }) }) as unknown as PreparedTurn;
// Manifest order differs from cited order; junk entries, a duplicate fact and a duplicate source group are ignored (first wins).
const RICH = turnWith(Object.freeze([null, 7, { id: 5 }, { id: 'S1', group: 'skills', origin: 'own_addon', observed_at: '2026-12-01T10:00:00.000Z' },
  { id: 'C2', group: 'cooldowns', origin: 'own_addon', observed_at: null }, { id: 'R3', group: 'raid_readiness', origin: 'app_local', observed_at: '' },
  { id: 'S1', group: 'guild', origin: 'guild_core', observed_at: 'later' }]), Object.freeze([{ group: 'skills', line: 'Source: Steward export' },
  { group: 'cooldowns', line: 'Source: Cooldown tracker' }, { group: 'skills', line: 'Source: second skills line' }, null]));
const verifiedView = (turn: PreparedTurn | null, citations: VerifiedCoachReply) => html(props(card({ turn, initial_sent: true }), result('answered', { answer: 'Fine.', citations })));

const CALLBACKS = ['onSend', 'onConfirmRepeat', 'onFollowUp', 'onCopyPrompt', 'onLocalFindings'] as const;
type Props = CoachChatCardProps & Record<(typeof CALLBACKS)[number], ReturnType<typeof vi.fn>>;
const props = (state: CoachCardState, res: CoachTurnResult | null, extra: Partial<CoachChatCardProps> = {}): Props =>
  ({ state, result: res, ...Object.fromEntries(CALLBACKS.map(name => [name, vi.fn()])), ...extra }) as unknown as Props;
const calls = (p: Props) => Object.fromEntries(CALLBACKS.map(name => [name, p[name].mock.calls]).filter(([, list]) => list.length > 0));
const html = (p: Props) => { hooks.at = 0; return renderToStaticMarkup(<CoachChatCard {...p} />).replace(/&#x27;/g, "'"); };
type El = ReactElement<{ children?: ReactNode; onClick?: () => void; onChange?: (event: { target: { value: string } }) => void; disabled?: boolean; className?: string; type?: string; value?: string }>;
const walk = (node: ReactNode): El[] => Array.isArray(node) ? node.flatMap(walk)
  : isValidElement<{ children?: ReactNode }>(node) ? [node as El, ...walk(node.props.children)] : [];
const tree = (p: Props) => { hooks.at = 0; return walk(CoachChatCard(p)); };
const buttons = (p: Props) => tree(p).filter(el => el.type === 'button');
const labels = (p: Props) => buttons(p).map(el => `${el.props.children}${el.props.disabled ? ' (off)' : ''}${el.props.className === 'primary' ? ' (primary)' : ''}`);
const click = (p: Props, label: string) => buttons(p).find(el => el.props.children === label)!.props.onClick!();
const type = (p: Props, text: string) => tree(p).find(el => el.type === 'input')!.props.onChange!({ target: { value: text } });
const input = (p: Props) => tree(p).find(el => el.type === 'input');
beforeEach(() => { hooks.state = []; hooks.at = 0; });

it('a fresh card offers Ask coach as the primary action; a click calls onSend once and nothing else', () => {
  const p = props(card(), null);
  expect([labels(p), input(p), html(p).includes('<button type="button" class="primary">Ask coach</button>')]).toEqual([['Ask coach (primary)', 'Copy prompt', 'Show local findings'], undefined, true]);
  click(p, 'Ask coach'); expect(calls(p)).toEqual({ onSend: [[]] });
  const bare = props(card({ turn: null }), null); expect(labels(bare)).toEqual(['Ask coach (primary)']); // no turn: nothing to copy or diagnose
});

it('canSend false disables Ask coach, says in-app chat is unavailable and offers Copy prompt as the primary action instead', () => {
  const p = props(card(), null, { canSend: false });
  expect([labels(p), html(p).includes('<p class="notice" role="status">In-app chat isn\'t available right now. Use Copy prompt to ask ChatGPT yourself with the same pack.</p>')])
    .toEqual([['Ask coach (off) (primary)', 'Copy prompt (primary)', 'Show local findings'], true]);
  click(p, 'Ask coach'); click(p, 'Copy prompt'); expect(calls(p)).toEqual({ onCopyPrompt: [[]] });
});

it('after the initial send: a labelled one-line input and Ask follow-up pass the trimmed question; a blank one sends nothing', () => {
  const p = props(SENT, result('answered', { follow_ups_left: 2, state: SENT }));
  const page = html(p);
  expect([labels(p), page.includes('<label>Follow-up question <input type="text" value=""/></label>'), page.includes('2 of 3 follow-ups left')])
    .toEqual([['Ask follow-up', 'Copy prompt', 'Show local findings'], true, true]);
  type(p, '   '); click(p, 'Ask follow-up'); expect(calls(p)).toEqual({});
  type(p, '  What next for Testa Shaman?  '); expect(input(p)!.props).toMatchObject({ value: '  What next for Testa Shaman?  ' });
  click(p, 'Ask follow-up'); expect([calls(p), input(p)!.props.value, hooks.state.length]).toEqual([{ onFollowUp: [['What next for Testa Shaman?']] }, '', 1]);
  expect(html(props(card({ initial_sent: true, follow_ups_used: 2 }), null)).includes('1 of 3 follow-ups left')).toBe(true); // no result: the state's counter
  expect(input(props(SENT, result('answered', { follow_ups_left: 0 })))).toBeUndefined(); // none left and no limit message: no input
});

it('repeat_warning shows its message with Send again anyway beside Copy prompt', () => {
  const p = props(SENT, result('repeat_warning'));
  expect([labels(p), html(p).includes('<p class="notice" role="status">Message for repeat_warning.</p><p><button type="button">Send again anyway</button><button type="button">Copy prompt</button>')])
    .toEqual([['Ask follow-up', 'Send again anyway', 'Copy prompt', 'Show local findings'], true]);
  click(p, 'Send again anyway'); click(p, 'Copy prompt'); expect(calls(p)).toEqual({ onConfirmRepeat: [[]], onCopyPrompt: [[]] });
});

it('follow_up_limit_reached shows its message, disables the input and Ask follow-up, keeps Copy prompt and local findings', () => {
  const done = card({ initial_sent: true, follow_ups_used: 3 }), p = props(done, result('follow_up_limit_reached', { follow_ups_left: 0, findings: FINDINGS, state: done }));
  const page = html(p);
  expect([labels(p), input(p)!.props.disabled, page.includes('Message for follow_up_limit_reached.'), page.includes('0 of 3 follow-ups left'), page.includes('<li>')])
    .toEqual([['Ask follow-up (off)', 'Copy prompt', 'Show local findings'], true, true, true, true]);
  type(p, 'One more?'); click(p, 'Ask follow-up'); click(p, 'Copy prompt'); click(p, 'Show local findings');
  expect(calls(p)).toEqual({ onCopyPrompt: [[]], onLocalFindings: [[]] });
});

it('answered renders the answer as escaped plain text with line breaks, never as HTML', () => {
  const answer = 'Line one <b>x</b>\r\nLine two <script>alert(1)</script> & "done"';
  const page = html(props(SENT, result('answered', { answer, follow_ups_left: 2 })));
  expect(page).toContain('<p>Line one &lt;b&gt;x&lt;/b&gt;<br/>Line two &lt;script&gt;alert(1)&lt;/script&gt; &amp; &quot;done&quot;</p>');
  expect([/<b>|<script/.test(page), page.includes('\r'), page.includes('Message for answered.')]).toEqual([false, false, false]);
  expect(html(props(SENT, result('answered', { answer: null }))).includes('<p>Line')).toBe(false);
});

it('the citation summary follows the badge: verified IDs, a warning naming unknown IDs, a no-citations note, or nothing', () => {
  const view = (citations: VerifiedCoachReply | null) => html(props(SENT, result('answered', { answer: 'Fine.', citations })));
  expect(view(cites('verified', ['fact.talents', 'fact.level'], []))).toContain('<p><span class="badge">Citations checked</span> Facts cited: fact.talents, fact.level</p>');
  expect(view(cites('unverified', ['fact.level'], ['fact.<made-up>', 'fact.ghost'])))
    .toContain('<p class="notice" role="status">Some cited facts aren\'t in this pack: fact.&lt;made-up&gt;, fact.ghost. Check those parts yourself.</p>');
  expect(view(cites('verified', [], ['fact.ghost']))).toContain('aren\'t in this pack: fact.ghost.'); // unknown IDs always warn
  expect(view(cites('unverified', [], []))).toContain('<p class="notice" role="status">Some citations couldn\'t be checked against this pack. Check the answer yourself.</p>');
  expect(view(cites('no_citations', [], []))).toContain('<p>This answer cites no facts from the pack.</p>');
  expect(view(null)).not.toMatch(/Citations checked|cited|cites/);
});

it('verified citations with manifest facts add an Inspect cited facts list: id, group, source line and observed_at (or Unknown), in cited order once each', () => {
  expect(verifiedView(RICH, cites('verified', ['C2', 'S1', 'R3', 'S1', 'A9'], []))).toContain('<p><span class="badge">Citations checked</span> Facts cited: C2, S1, R3, S1, A9</p>'
    + '<details><summary>Inspect cited facts</summary><ul><li><strong>C2</strong> cooldowns - Source: Cooldown tracker <small>Observed: Unknown</small></li>'
    + '<li><strong>S1</strong> skills - Source: Steward export <small>Observed: 2026-12-01T10:00:00.000Z</small></li>'
    + '<li><strong>R3</strong> raid_readiness <small>Observed: Unknown</small></li></ul></details>'); // no source for its group; A9 is not in the manifest
});

it('verified citations omit the details when there is no turn, no manifest, no fact list or no cited fact in it', () => {
  const summary = '<p><span class="badge">Citations checked</span> Facts cited: S1</p>';
  for (const turn of [null, TURN, turnWith('S1', []), turnWith(Object.freeze([{ id: 'G4', group: 'guild', origin: 'guild_core', observed_at: null }]), Object.freeze([]))]) {
    const page = verifiedView(turn, cites('verified', ['S1'], []));
    expect([page.includes(summary), page.includes('<details'), page.includes('Inspect')]).toEqual([true, false, false]);
  }
});

it('unknown, unverified and no_citations replies render exactly as without manifest facts, with no details', () => {
  for (const citations of [cites('unverified', ['S1'], ['G9']), cites('verified', ['S1'], ['G9']), cites('unverified', [], []), cites('no_citations', [], [])]) {
    const page = verifiedView(RICH, citations);
    expect([page === verifiedView(TURN, citations), page.includes('<details')]).toEqual([true, false]);
  }
});

it('a source line or observed_at holding HTML is rendered as escaped text, never as HTML', () => {
  const turn = turnWith(Object.freeze([{ id: 'S1', group: 'skills', origin: 'own_addon', observed_at: '<b>2026</b> & "soon"' }]),
    Object.freeze([{ group: 'skills', line: 'Source: <script>alert(1)</script>' }]));
  const page = verifiedView(turn, cites('verified', ['S1'], []));
  expect(page).toContain('<li><strong>S1</strong> skills - Source: &lt;script&gt;alert(1)&lt;/script&gt; <small>Observed: &lt;b&gt;2026&lt;/b&gt; &amp; &quot;soon&quot;</small></li>');
  expect(/<script|<b>/.test(page)).toBe(false);
});

it('copy_prompt shows its message as status (alert for a failure) and highlights Copy prompt; Copy prompt shows whenever a turn exists', () => {
  const p = props(SENT, result('copy_prompt'));
  expect([labels(p), html(p).includes('<p class="notice" role="status">Message for copy_prompt.</p>')]).toEqual([['Ask follow-up', 'Copy prompt (primary)', 'Show local findings'], true]);
  click(p, 'Copy prompt'); expect(calls(p)).toEqual({ onCopyPrompt: [[]] });
  expect(html(props(SENT, result('copy_prompt', { reason: 'quota' })))).toContain('<p class="notice error" role="alert">Message for copy_prompt.</p>');
  expect(labels(props(card({ turn: null }), result('copy_prompt')))).toContain('Copy prompt (primary)'); // a result means a turn was acted on
  expect(html(props(card(), result('no_initial_send')))).toContain('<p class="notice" role="status">Message for no_initial_send.</p>');
});

it('local findings list each severity badge, summary and fact IDs as text; Show local findings calls only onLocalFindings', () => {
  const p = props(card(), result('local_findings', { findings: FINDINGS }));
  expect(html(p)).toContain('<ul><li><span class="badge">warn</span> Testa Shaman has &lt;2&gt; unspent talent points <small>Facts: fact.talents, fact.level</small></li>'
    + '<li><span class="badge">info</span> Gear is current</li></ul>');
  click(p, 'Show local findings'); expect(calls(p)).toEqual({ onLocalFindings: [[]] });
  expect(html(props(card(), null)).includes('<ul>')).toBe(false); // findings come only from a result
});

it('busy (prop or status) disables send, follow-up and confirm, shows a status waiting line, and keeps Copy prompt and local findings', () => {
  const fresh = props(card(), null, { busy: true }), follow = props(SENT, result('repeat_warning', { follow_ups_left: 2 }), { busy: true });
  const status = props(SENT, result('busy', { message: 'This card is still waiting for an answer.', follow_ups_left: 2 }));
  expect([labels(fresh), labels(follow), labels(status), input(follow)!.props.disabled, input(status)!.props.disabled]).toEqual([['Ask coach (off) (primary)', 'Copy prompt', 'Show local findings'],
    ['Ask follow-up (off)', 'Send again anyway (off)', 'Copy prompt', 'Show local findings'], ['Ask follow-up (off)', 'Copy prompt', 'Show local findings'], true, true]);
  for (const p of [fresh, status]) expect(html(p)).toContain('<p role="status">This card is still waiting for an answer.</p>');
  click(fresh, 'Ask coach'); type(follow, 'Why?'); click(follow, 'Ask follow-up'); click(follow, 'Send again anyway'); click(status, 'Copy prompt'); click(status, 'Show local findings');
  expect([calls(fresh), calls(follow), calls(status)]).toEqual([{}, {}, { onCopyPrompt: [[]], onLocalFindings: [[]] }]);
});

it('every button is type="button" and every class is an existing one', () => {
  const views = [props(card(), null, { canSend: false }), props(SENT, result('copy_prompt', { reason: 'auth', findings: FINDINGS })), props(SENT, result('repeat_warning'), { busy: true }),
    props(SENT, result('answered', { answer: 'Ok.', citations: cites('unverified', [], ['fact.ghost']) })), props(SENT, result('answered', { answer: 'Ok.', citations: cites('verified', ['fact.level'], []) })),
    props(card({ turn: RICH, initial_sent: true }), result('answered', { answer: 'Ok.', citations: cites('verified', ['S1', 'C2'], []) }))];
  const all = views.map(html).join('');
  expect(new Set(all.match(/class="[^"]*"/g))).toEqual(new Set(['primary', 'notice', 'notice error', 'badge'].map(name => `class="${name}"`)));
  expect([all.match(/<button(?! type="button")/g), views.flatMap(buttons).every(el => el.props.type === 'button')]).toEqual([null, true]);
});

it('pure: no IPC, clipboard, network, timer, storage, clock, effect or raw HTML; only the Today mount imports and mounts the card', () => {
  expect(source).not.toMatch(/dangerouslySetInnerHTML|innerHTML|request\(|\.\/api|clipboard|fetch|XMLHttpRequest|setTimeout|setInterval|localStorage|sessionStorage|\bDate\b|useEffect|useRef|useLayoutEffect|@tauri-apps|invoke|console\./);
  expect(source.match(/from '[^']*'/g)).toEqual(["from 'react'", "from './coachTurnController'", "from './coachCitations'"]);
  const others = (readdirSync(new URL('./', import.meta.url)) as string[]).filter(f => /\.tsx?$/.test(f) && !f.startsWith('CoachChatCard'));
  expect(others).toEqual(expect.arrayContaining(['TodayPage.tsx', 'App.tsx']));
  // Only the Today mount (and its test) names the card, and only by its one import; Today itself mounts CoachTodayChat.
  const naming = others.filter(f => readFileSync(new URL(`./${f}`, import.meta.url), 'utf8').includes('CoachChatCard'));
  const mount = readFileSync(new URL('./CoachTodayChat.tsx', import.meta.url), 'utf8').replace("import CoachChatCard from './CoachChatCard.tsx';", '');
  expect([naming.sort(), mount.match(/CoachChatCard/g)]).toEqual([['CoachTodayChat.test.tsx', 'CoachTodayChat.tsx'], ['CoachChatCard']]); // the one element
});
