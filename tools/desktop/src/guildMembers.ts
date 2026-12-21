import type { Addon } from './api';
import { matrixRows } from './guildMatrix';

// Slice 13a (dark): the Guild matrix member columns, from one guild_matrix_view answer and the local collection.
// Pure: no React, no clock, no storage, no module state. Fail closed (M1), closed tables (M2-M5). A member_id is read
// only to check and sort the sharers and never reaches the view: columns are positional, labelled Member A, B, ...
export const LOADING = Symbol('guild-matrix-loading');
export const REQUEST_REJECTED = Symbol('guild-matrix-request-rejected');
export type ViewState = 'loading' | 'off' | 'hidden' | 'not_paired' | 'key' | 'signed_out' | 'pending' | 'suspended' | 'forget' | 'closed'
  | 'too_large' | 'refused' | 'retry' | 'error' | 'ready_alone' | 'ready';
export type MemberCell = { text: string; meta: string; unknown: boolean };
export type MemberColumn = { key: string; label: string; header: string };
export type MemberRow = { key: string; label: string; local: boolean; you: MemberCell; cells: MemberCell[] };
type NoteKind = 'status' | 'notice' | 'error' | null;
export type MembersView = { state: ViewState; reason: string | null; note: string | null; noteKind: NoteKind; details: string | null;
  showEmptyState: boolean; columns: MemberColumn[]; rows: MemberRow[] };
export type LocalPackage = Pick<Addon, 'id' | 'name' | 'version'> & { folders?: unknown; family?: Addon['family'] };

type Obj = Record<string, unknown>;
type Entry = { family: string; version: string | null; version_unknown_reason?: string };
type Section = { source: string | null; age_ms: number; stale_band: string; unknown_reason: string | null; entries: Entry[] | null };
type Local = { key: string; label: string; you: MemberCell; keys: string[] };

const own = (o: object, k: unknown) => typeof k === 'string' && Object.hasOwn(o, k);
const isObj = (v: unknown): v is Obj => typeof v === 'object' && v !== null && !Array.isArray(v)
  && [Object.prototype, null].includes(Object.getPrototypeOf(v));
const oneOf = (v: unknown, ...allowed: unknown[]) => allowed.includes(v);
const count = (v: unknown): v is number => Number.isSafeInteger(v) && (v as number) >= 0;
const listOf = (v: unknown): unknown[] => (Array.isArray(v) ? v : []);
const HEX32 = /^[0-9a-f]{32}$/, HEX_RUN = /[0-9a-f]{32}/i, FAMILY = /^[0-9_-]{0,79}[a-z][a-z0-9_-]{0,79}$/;
// A hub string that reaches the view (reason, family, version) never holds a 32-hex run, which could be an id.
const code = (v: unknown) => (typeof v === 'string' && /^[a-z0-9_]{1,64}$/.test(v) && !HEX_RUN.test(v) ? v : null);
const VERSION_WORDS: Record<string, string> = { no_version_line: 'no version line', not_a_version_token: 'not a version',
  unreadable: 'unreadable', not_scanned: 'not scanned' };
const SECTION_WORDS: Record<string, string> = { not_in_catalog: 'Unknown (not in catalog)', unreadable: 'Unknown (section unreadable)' };

// M2: view -> [note, note kind, showEmptyState]. Only loading, off, not_paired and key keep the empty state.
const UNSEEN = "so other members' addons aren't shown.", STAYS = "Couldn't read your guild's addons. Your column stays.";
const VIEWS: Record<ViewState, [string | null, NoteKind, boolean]> = {
  loading: ["Checking your guild's addons…", 'status', true],
  off: [null, null, true],
  hidden: ['Guild addons from the guild hub are turned off. Your column stays.', 'notice', false],
  not_paired: [null, null, true],
  key: ["Guild addons can't be read: this PC's guild key is unavailable. See Guild pairing.", 'notice', true],
  signed_out: [`You're signed out of the guild hub, ${UNSEEN} Pair this PC again in Guild pairing.`, 'notice', false],
  pending: [`Your guild membership isn't approved yet, ${UNSEEN}`, 'notice', false],
  suspended: [`Your guild membership is suspended, ${UNSEEN}`, 'notice', false],
  forget: [`Leave and forget me hasn't finished, ${UNSEEN} Finish it in Leave and forget me below.`, 'notice', false],
  closed: [`This guild is closed, ${UNSEEN}`, 'notice', false],
  too_large: ["Your guild's addon list is too large to show. Your column stays.", 'error', false],
  refused: ['The guild hub refused the guild addon list. Your column stays.', 'error', false],
  retry: [`${STAYS} Try Check again.`, 'error', false],
  error: [STAYS, 'error', false],
  ready_alone: ['No other members share their addons yet.', 'status', false],
  ready: ["Members are listed as Member A, Member B and so on. The guild hub doesn't share names.", 'status', false],
};
const BY_STATE: Record<string, ViewState> = { off: 'off', not_paired: 'not_paired', key_corrupt: 'key', key_unavailable: 'key',
  signed_out: 'signed_out', member_pending: 'pending', member_suspended: 'suspended', refused: 'refused', unknown: 'retry', error: 'error' };
const BY_REFUSAL: Record<string, ViewState> = { forget_pending: 'forget', guild_closed: 'closed', matrix_too_large: 'too_large' };

// M4: age from the hub's age_ms only, in the age.ts wording.
export function ageFromMs(ms: unknown): string {
  if (!count(ms)) return 'age Unknown';
  const seconds = Math.floor(ms / 1000), days = Math.floor(seconds / 86400);
  if (seconds < 60) return 'just now';
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min old`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} h old`;
  return `${days} ${days === 1 ? 'day' : 'days'} old`;
}
const sourceAge = (s: Section) => `${s.source === null ? 'Unknown (source not recorded)' : 'Addon files'} · ${ageFromMs(s.age_ms)}`;
const letters = (n: number): string => (n >= 26 ? letters(Math.floor(n / 26) - 1) : '') + String.fromCharCode(65 + (n % 26));

// M1: one entry, one section, then the whole ready answer; null on any violation.
function entryOk(e: unknown): e is Entry {
  if (!isObj(e) || typeof e.family !== 'string' || e.family.length > 80 || !FAMILY.test(e.family) || HEX_RUN.test(e.family)
    || typeof e.managed !== 'boolean') return false;
  const version = e.version === null ? own(VERSION_WORDS, e.version_unknown_reason)
    : typeof e.version === 'string' && e.version.length > 0 && e.version.length <= 32 && !HEX_RUN.test(e.version)
      && !Object.hasOwn(e, 'version_unknown_reason');
  return version && (e.forever_compatible === null ? typeof e.unknown_reason === 'string'
    : typeof e.forever_compatible === 'boolean' && !Object.hasOwn(e, 'unknown_reason'));
}
function sectionOf(sections: unknown): Section | null {
  const s: unknown = Array.isArray(sections) && sections.length === 1 ? sections[0] : null;
  if (!isObj(s) || s.kind !== 'addons.inventory' || !oneOf(s.source, 'addon_files', null) || typeof s.observed_at !== 'string'
    || !oneOf(s.confidence, 'verified', 'likely', 'unverified', null) || !count(s.age_ms) || !oneOf(s.stale_band, 'fresh', 'aging', 'stale')
    || !oneOf(s.unknown_reason, null, 'not_in_catalog', 'unreadable') || (s.entries === null) !== (s.unknown_reason !== null)) return null;
  if (s.entries === null) return s as Section;
  if (!Array.isArray(s.entries) || !s.entries.every(entryOk) || new Set(s.entries.map(e => e.family)).size !== s.entries.length) return null;
  return s as Section;
}
function othersOf(a: Obj): Section[] | null {
  if (!count(a.served_at) || !oneOf(a.viewer_role, 'member', 'officer', 'owner') || !Array.isArray(a.sharers)) return null;
  const ids = new Set<string>(), others: [string, Section][] = [];
  let selves = 0;
  for (const s of a.sharers) {
    if (!isObj(s) || typeof s.member_id !== 'string' || !HEX32.test(s.member_id) || ids.has(s.member_id) || typeof s.is_self !== 'boolean') return null;
    const section = sectionOf(s.sections);
    if (section === null || (s.is_self && ++selves > 1)) return null;
    ids.add(s.member_id);
    if (!s.is_self) others.push([s.member_id, section]);
  }
  return others.sort((x, y) => (x[0] < y[0] ? -1 : 1)).map(([, section]) => section);
}

// Local You rows in matrixRows order; each keeps its sorted, lowercased candidate keys (folders and family names).
function localsOf(packages: LocalPackage[] | null): Local[] {
  if (packages === null) return [];
  const byId = new Map<string, LocalPackage[]>();
  for (const p of packages) byId.set(p.id, [...(byId.get(p.id) ?? []), p]);
  return matrixRows(packages).map(row => {
    const group = byId.get(row.key)!, p = group.splice(group.findIndex(q => q.name === row.name), 1)[0];
    const fam: Obj = isObj(p.family) ? p.family : {}, version = row.cells.you.version;
    const raw = [...listOf(p.folders), fam.family, fam.primary_folder, ...listOf(fam.bundled_folders)];
    const keys = [...new Set(raw.filter((k): k is string => typeof k === 'string').map(k => k.toLowerCase()))].sort();
    return { key: row.key, label: row.name, keys, you: { text: version ?? 'Unknown', meta: 'On this PC', unknown: version === null } };
  });
}

function view(state: ViewState, reason: string | null, locals: Local[], columns: MemberColumn[] = [], rows?: MemberRow[]): MembersView {
  const [note, noteKind, showEmptyState] = VIEWS[state];
  return { state, reason, note, noteKind, details: state === 'refused' || state === 'error' ? reason : null, showEmptyState, columns,
    rows: rows ?? locals.map(({ key, label, you }) => ({ key, label, local: true, you, cells: [] })) };
}

// M3-M5 and the row union: local rows first, each matched per member by its first sorted candidate key; every
// candidate the hub lists is claimed, so no second row; then the unclaimed hub families, sorted.
function readyView(sections: Section[], locals: Local[]): MembersView {
  const members = sections.map(s => ({ s, meta: sourceAge(s), byFamily: new Map((s.entries ?? []).map(e => [e.family, e])) }));
  const columns = members.map(({ s }, i) => ({ key: `member-${i}`, label: `Member ${letters(i)}`,
    header: s.unknown_reason !== null ? SECTION_WORDS[s.unknown_reason] : `${sourceAge(s)} · ${s.stale_band}` }));
  const cell = (m: (typeof members)[number], family: string | undefined): MemberCell => {
    if (m.s.unknown_reason !== null) return { text: SECTION_WORDS[m.s.unknown_reason], meta: '', unknown: true };
    const e = family === undefined ? undefined : m.byFamily.get(family);
    if (e === undefined) return { text: 'Not listed', meta: m.meta, unknown: true };
    return e.version !== null ? { text: e.version, meta: m.meta, unknown: false }
      : { text: `Unknown (${VERSION_WORDS[e.version_unknown_reason as string]})`, meta: m.meta, unknown: true };
  };
  const hub = new Set(members.flatMap(m => [...m.byFamily.keys()])), claimed = new Set<string>();
  const rows: MemberRow[] = locals.map(({ key, label, you, keys }) => {
    keys.filter(k => hub.has(k)).forEach(k => claimed.add(k));
    return { key, label, local: true, you, cells: members.map(m => cell(m, keys.find(k => m.byFamily.has(k)))) };
  });
  for (const family of [...hub].filter(f => !claimed.has(f)).sort()) rows.push({ key: `family:${family}`, label: family, local: false,
    you: { text: 'Not in your collection', meta: '', unknown: true }, cells: members.map(m => cell(m, family)) });
  return view('ready', null, locals, columns, rows);
}

export function guildMembersView(answer: unknown, packages: LocalPackage[] | null): MembersView {
  const locals = localsOf(packages);
  if (answer === LOADING) return view('loading', null, locals);
  if (answer === REQUEST_REJECTED) return view('retry', 'request_rejected', locals);
  if (!isObj(answer) || typeof answer.state !== 'string') return view('retry', 'unreadable_answer', locals);
  const { state } = answer, reason = code(answer.reason);
  if (state === 'ready') {
    const sections = othersOf(answer);
    if (sections === null) return view('retry', 'unreadable_answer', locals);
    return sections.length === 0 ? view('ready_alone', reason, locals) : readyView(sections, locals);
  }
  let shown = own(BY_STATE, state) ? BY_STATE[state] : 'refused';
  if (shown === 'off' && oneOf(reason, 'reader_disabled', 'reader_unavailable')) shown = 'hidden';
  if (state === 'refused' && own(BY_REFUSAL, reason)) shown = BY_REFUSAL[reason as string];
  const out = view(shown, reason, locals);
  return state === 'key_corrupt' ? { ...out, note: out.note!.replace('unavailable', 'corrupt') } : out;
}
