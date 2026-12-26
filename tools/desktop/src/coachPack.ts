import todayTemplate from '../../coach/templates/today.json';
import packSchema from '../../coach/pack.schema.json';
import type { SkillsCharacter, SkillsView } from './skills';
import { formatGoldShort, latestGold, professionText } from './roster';
import { formatCt } from './cooldowns';
import { ageLabel } from './age';
import { LEFT_OUT, contextSectionRecords, fitSections, type CoachContext, type CoachFactRef, type CoachGroup, type FactOrigin } from './coachContext';
import type { SharedEntry } from './sharedLog.ts';

// The one prepared coach turn (D-032, D-035): Copy prompt and In-App Chat both take this object, so they cannot drift.
// Only prepareTodayTurn writes segments (P1); copy_text is rules, brief and ask joined by blank lines, at most cap_bytes
// UTF-8 bytes, and pack_id is its SHA-256 (P2); chat_request carries the same rules and the same brief and ask (P3).
// Pure and synchronous: the caller passes now; nothing here reads a clock, the page or the network. The turn is deeply frozen.
export type { CoachContext, CoachFactRef, FactOrigin } from './coachContext';
export type CoachIntent = 'today';
// A deterministic finding computed from the facts (never by a model), for a later slice to fill.
export type CoachFinding = { id: string; severity: 'info' | 'warn'; summary: string; fact_ids: readonly string[] };
export type CoachPackManifest = { bytes: number; trimmed: boolean; groups: CoachGroup[]; origins: FactOrigin[]; sources: { group: CoachGroup; line: string }[]; facts: CoachFactRef[] };
type Frozen<T> = { readonly [K in keyof T]: T[K] extends object ? Frozen<T[K]> : T[K] };
export type CoachPack = Frozen<{ format: 'kitguide-coach-pack'; schema_version: 1; pack_id: string; intent: CoachIntent; template: string; built_at: string;
  character: string; segments: { rules: string; brief: string; ask: string }; pre_diagnosis: CoachFinding[]; manifest: CoachPackManifest }>;
export type ChatRequest = Frozen<{ instructions: string; first_input: string }>;
export type PreparedTurn = Frozen<{ pack: CoachPack; copy_text: string; chat_request: ChatRequest }>;

// SHA-256 (FIPS 180-4) over the UTF-8 bytes. The constants are the first 32 fraction bits of the square roots (H0) and
// cube roots (K) of the first primes, as the standard defines them; the published test vectors pin the result.
const PRIMES = Array.from({ length: 312 }, (_, n) => n).filter(n => n > 1 && Array.from({ length: n - 2 }, (_, i) => i + 2).every(d => n % d !== 0));
const fraction = (x: number) => ((x - Math.floor(x)) * 2 ** 32) >>> 0;
const K = PRIMES.slice(0, 64).map(p => fraction(Math.cbrt(p))), H0 = PRIMES.slice(0, 8).map(p => fraction(Math.sqrt(p)));
const rotr = (x: number, n: number) => (x >>> n) | (x << (32 - n));
export function sha256Hex(text: string): string {
  const data = new TextEncoder().encode(text), block = new Uint8Array(Math.ceil((data.length + 9) / 64) * 64), view = new DataView(block.buffer);
  block.set(data); block[data.length] = 0x80;
  view.setUint32(block.length - 8, Math.floor(data.length / 2 ** 29)); view.setUint32(block.length - 4, (data.length * 8) >>> 0);
  const h = [...H0], w = new Uint32Array(64);
  for (let at = 0; at < block.length; at += 64) {
    for (let i = 0; i < 64; i++) w[i] = i < 16 ? view.getUint32(at + i * 4)
      : w[i - 16] + (rotr(w[i - 15], 7) ^ rotr(w[i - 15], 18) ^ (w[i - 15] >>> 3)) + w[i - 7] + (rotr(w[i - 2], 17) ^ rotr(w[i - 2], 19) ^ (w[i - 2] >>> 10));
    let [a, b, c, d, e, f, g, k] = h;
    for (let i = 0; i < 64; i++) {
      const t1 = (k + (rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25)) + ((e & f) ^ (~e & g)) + K[i] + w[i]) >>> 0;
      const t2 = ((rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22)) + ((a & b) ^ (a & c) ^ (b & c))) >>> 0;
      [k, g, f, e, d, c, b, a] = [g, f, e, (d + t1) >>> 0, c, b, a, (t1 + t2) >>> 0];
    }
    [a, b, c, d, e, f, g, k].forEach((x, i) => { h[i] = (h[i] + x) >>> 0; });
  }
  return h.map(x => x.toString(16).padStart(8, '0')).join('');
}

// Epoch milliseconds as an ISO 8601 UTC time (the civil-from-days count), or null outside years 0000-9999 or for a non-number.
const pad = (n: number, width = 2) => `${n}`.padStart(width, '0');
function isoUtc(ms: number): string | null {
  if (typeof ms !== 'number' || !Number.isFinite(ms) || Math.abs(ms) > 8.64e15) return null;
  const t = Math.trunc(ms), days = Math.floor(t / 864e5), rest = t - days * 864e5, z = days + 719468, era = Math.floor(z / 146097), doe = z - era * 146097;
  const yoe = Math.floor((doe - Math.floor(doe / 1460) + Math.floor(doe / 36524) - Math.floor(doe / 146096)) / 365);
  const doy = doe - (365 * yoe + Math.floor(yoe / 4) - Math.floor(yoe / 100)), mp = Math.floor((5 * doy + 2) / 153), month = mp < 10 ? mp + 3 : mp - 9;
  const year = yoe + era * 400 + (month <= 2 ? 1 : 0);
  return year < 0 || year > 9999 ? null : `${pad(year, 4)}-${pad(month)}-${pad(doy - Math.floor((153 * mp + 2) / 5) + 1)}T${pad(Math.floor(rest / 36e5))}:`
    + `${pad(Math.floor(rest / 6e4) % 60)}:${pad(Math.floor(rest / 1e3) % 60)}.${pad(rest % 1000, 3)}Z`;
}

const deepFreeze = <T>(value: T): T => {
  if (value !== null && typeof value === 'object') { Object.values(value).forEach(deepFreeze); Object.freeze(value); }
  return value;
};
const chatFor = (rules: string, brief: string, ask: string): ChatRequest => Object.freeze({ instructions: rules, first_input: `${brief}\n\n${ask}` });
// A supplied finding must fit the schema's finding, or the turn is refused, so a caller bug shows at once instead of a pack
// that fails v1. The fact id pattern and the severities are read from tools/coach/pack.schema.json, so they cannot drift.
const FINDING = packSchema.$defs.finding.properties, FACT_ID = new RegExp(FINDING.fact_ids.items.pattern);
const filled = (text: unknown) => typeof text === 'string' && text.length > 0;
// The ids are copied densely first and that copy is checked and kept, so an empty slot is read as undefined and refused
// (every() would skip it) and no hole can become undefined in the pack.
function checkedFinding(finding: CoachFinding, at: number): CoachFinding {
  const { id, severity, summary, fact_ids } = Object(finding) as Partial<CoachFinding>, facts: unknown[] = Array.isArray(fact_ids) ? Array.from(fact_ids) : [0];
  const bad = !filled(id) ? 'id' : !(FINDING.severity.enum as unknown[]).includes(severity) ? 'severity' : !filled(summary) ? 'summary'
    : !facts.every(fact => typeof fact === 'string' && FACT_ID.test(fact)) ? 'fact_ids' : null;
  if (bad) throw new Error(`pre_diagnosis[${at}].${bad} does not fit the kitguide-coach-pack v1 schema`);
  return { id, severity, summary, fact_ids: facts } as CoachFinding;
}

export function prepareTodayTurn(view: SkillsView, character: SkillsCharacter, nowMs: number, context?: CoachContext, preDiagnosis: readonly CoachFinding[] = []): PreparedTurn {
  const { rules, ask } = todayTemplate, gold = latestGold(character.history), skillsSource = `Source: your profession skills file, ${ageLabel(view.generated_at, nowMs)}.`;
  const professions = character.professions?.length ? character.professions.map((item, i) => `${i ? ', ' : 'Professions: '}${professionText(item)}`) : 'Professions: Unknown';
  // The skills lines go in as saved (the engine already rejects control characters, so a name cannot add a line).
  const head = [rules, '', `Character: ${character.display_name}`, professions, `Gold: ${gold === null ? 'Unknown' : `${formatGoldShort(gold.copper)} (${gold.date})`}`,
    `Last saved: ${character.updated === null ? 'Unknown' : formatCt(character.updated)}`, skillsSource];
  const twin = view.characters.filter(person => person.display_name === character.display_name).length > 1;
  const records = context ? contextSectionRecords(context, character.display_name, nowMs, twin) : [];
  // With no context there are no sections, so the text is the skills lines alone unless they pass the cap on their own.
  const fit = fitSections(head, records.map(section => section.lines), ['', ask]), kept = records.slice(0, fit.kept);
  const segments = { rules, brief: fit.text.slice(rules.length + 2, fit.text.length - ask.length - 2), ask };
  const copy_text = `${segments.rules}\n\n${segments.brief}\n\n${segments.ask}`;
  const manifest: CoachPackManifest = { bytes: new TextEncoder().encode(copy_text).length, trimmed: fit.trimmed,
    groups: ['skills', ...kept.map(section => section.group)], origins: [...new Set<FactOrigin>(['own_addon', ...kept.map(section => section.origin)])],
    sources: [{ group: 'skills', line: skillsSource }, ...kept.map(section => ({ group: section.group, line: section.sourceLine }))],
    facts: [{ id: 'S1', group: 'skills', origin: 'own_addon', observed_at: character.updated === null ? null : isoUtc(character.updated * 1000) }, ...kept.flatMap(section => section.facts)] };
  const pack = { format: 'kitguide-coach-pack', schema_version: 1, pack_id: `sha256:${sha256Hex(copy_text)}`, intent: 'today', template: todayTemplate.template,
    built_at: isoUtc(nowMs) ?? 'Unknown', character: character.display_name, segments,
    pre_diagnosis: Array.from(preDiagnosis, checkedFinding), manifest } as const; // a hole in the list is checked (and refused) too
  return deepFreeze({ pack, copy_text, chat_request: chatFor(segments.rules, segments.brief, segments.ask) });
}

// The chat_request for a turn: the same rules and brief; a question the player typed replaces only the closing ask, on one
// line (control characters and line separators become one space). A blank question keeps the template's ask.
export function chatRequestForTurn(turn: PreparedTurn, userQuestion?: string): ChatRequest {
  const question = typeof userQuestion === 'string' ? userQuestion.replace(/[\p{Cc}\u2028\u2029]+/gu, ' ').trim() : '';
  const { rules, brief, ask } = turn.pack.segments;
  return chatFor(rules, brief, question || ask);
}

// The "What Kitguide shared" entry straight from the compiled manifest, never by reading headings back out of the text.
// trimmed alone follows the logged entry's own rule (the note's sentence anywhere in the copied text), so the two agree even
// when a saved name holds that sentence; manifest.trimmed stays the compiler's answer until the log takes it from the turn.
export function sharedEntryFromTurn(turn: PreparedTurn): SharedEntry {
  const { character, manifest } = turn.pack;
  return { character, groups: [...manifest.groups], sources: manifest.sources.map(item => ({ ...item })), guild_included: manifest.groups.includes('guild'),
    trimmed: turn.copy_text.includes(LEFT_OUT), bytes: manifest.bytes };
}
