import { prepareTodayTurn, type CoachContext, type CoachFinding, type CoachPack, type PreparedTurn } from './coachPack';
import { ageLabel } from './age';
import { LOW_BAG_FREE, LOW_DURABILITY_PERCENT, durabilityPercent } from './raidReadiness';
import type { CooldownRow } from './cooldowns';
import type { SkillsCharacter, SkillsView } from './skills';

// Deterministic pre-diagnosis (Ring 1, "diagnose locally, let the model explain"): findings computed from the saved skills,
// cooldowns and raid readiness facts, never by a model. Dark: nothing calls it yet, and findings never enter copy_text.
// - Pure and synchronous: time comes only from nowMs and saved timestamps; no clock read, page, storage, timer, network or
//   model call. The same inputs give the same findings, in a fixed order: skills age and save time, professions,
//   cooldowns, raid readiness, then the context source files.
// - Every finding cites only fact ids present in pack.manifest.facts; one whose fact is absent (trimmed by the cap, a twin
//   name, a read that failed, no context, a block not saved) is dropped, never sent with an orphan id.
// - Hard rule 10: a missing, null, NaN or non-finite value gives an Unknown finding, never 0, ready or fresh. Summaries
//   hold no file name, path, error text or account id; the only numbers are saved finite values and the fixed thresholds.
// - Arrays are read by own index, so a hole never reads Array.prototype; malformed input never throws (each step that
//   fails gives nothing); inputs are never changed; the result, each finding and its fact_ids are frozen.
// The 24 hour age and the 5 point cap distance are rules of thumb; durability and bag limits are raidReadiness.ts's.
type Draft = [id: string, severity: CoachFinding['severity'], summary: string, fact: string];
const DAY_MS = 24 * 3600e3, CLOSE_TO_CAP = 5;

const obj = (value: unknown): Record<string, unknown> => (value !== null && typeof value === 'object' ? value as Record<string, unknown> : {});
const finite = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value);
// [index, element] for each own index, in order; holes are left out and never read through to the prototype.
function own(list: unknown): [number, unknown][] {
  const out: [number, unknown][] = [];
  if (Array.isArray(list)) for (let i = 0; i < list.length; i += 1) if (Object.prototype.hasOwnProperty.call(list, i)) out.push([i, list[i]]);
  return out;
}
// Saved text on one line: each run of control characters or line separators becomes one space.
const oneLine = (text: unknown, fallback: string) => (typeof text === 'string' && text.replace(/[\p{Cc}\u2028\u2029]+/gu, ' ').trim()) || fallback;

// age.ts's rule decides whether an age is known (ISO with a zone, parsable, at most 5 minutes ahead, now finite).
function ageState(generatedAt: unknown, nowMs: number): 'unknown' | 'stale' | 'fresh' {
  if (typeof generatedAt !== 'string' || ageLabel(generatedAt, nowMs) === 'age Unknown') return 'unknown';
  return nowMs - Date.parse(generatedAt) > DAY_MS ? 'stale' : 'fresh';
}
// coachContext.ts's per-file state (it is not exported): a section has facts only when this says read.
function fileState(read: unknown): 'failed' | 'unread' | 'read' | 'missing' {
  const { view, error } = obj(read);
  return error !== null || obj(view).error ? 'failed' : view === null ? 'unread' : obj(view).found ? 'read' : 'missing';
}

function skillsDrafts(view: unknown, character: unknown, nowMs: number, out: Draft[]): void {
  const age = ageState(obj(view).generated_at, nowMs);
  if (age === 'stale') out.push(['skills-stale', 'warn', 'The profession skills file is more than 24 hours old (rule of thumb), so skill levels may be out of date.', 'S1']);
  if (age === 'unknown') out.push(['skills-age-unknown', 'info', 'The profession skills file age is Unknown.', 'S1']);
  if (!finite(obj(character).updated)) out.push(['skills-save-unknown', 'info', 'Last save time Unknown.', 'S1']);
}

function professionDrafts(character: unknown, out: Draft[]): void {
  const list = obj(character).professions;
  if (!Array.isArray(list) || list.length === 0) { out.push(['professions-unknown', 'info', 'Professions Unknown.', 'S1']); return; }
  for (const [at, item] of own(list)) {
    const { name, skill, max } = obj(item), label = oneLine(name, 'A profession'), id = `profession-${at + 1}`;
    if (!finite(skill) || !finite(max)) {
      out.push([`${id}-unknown`, 'info', `${label}: ${finite(skill) ? 'skill cap' : finite(max) ? 'skill' : 'skill and skill cap'} Unknown.`, 'S1']);
    } else if (skill >= max) out.push([`${id}-at-cap`, 'info', `${label} is at its saved cap (${skill} of ${max}).`, 'S1']);
    else if (max - skill <= CLOSE_TO_CAP) out.push([`${id}-near-cap`, 'info', `${label} is close to its saved cap (${skill} of ${max}).`, 'S1']);
  }
}

// cooldowns.ts's code-point order (not exported), so the sort below matches cooldownLines exactly.
const points = (text: string) => Array.from(text, char => char.codePointAt(0)!);
function order(a: string, b: string): number {
  const [x, y] = [points(a), points(b)];
  for (let i = 0; i < Math.min(x.length, y.length); i++) if (x[i] !== y[i]) return x[i] - y[i];
  return x.length - y.length;
}

// The C ids of contextSectionRecords: the character's rows in cooldownLines order (soonest ready_at, then name, then
// character; a stable sort over the rows in file order). cooldownLines itself is not called: it cannot format a
// non-finite time. When the manifest holds a different count of C facts, a row this read cannot see (an inherited
// hole) was counted, so no row can be matched to its id and none is reported.
function cooldownDrafts(read: unknown, name: unknown, nowMs: number, cFacts: number, out: Draft[]): void {
  const rows = own(obj(obj(read).view).rows).map(([, row]) => row as CooldownRow).filter(row => obj(row).character === name);
  if (rows.length !== cFacts) return;
  const sorted = [...rows].sort((a, b) => a.ready_at - b.ready_at || order(a.name, b.name) || order(a.character, b.character));
  const nowSeconds = Math.floor(nowMs / 1000);
  sorted.forEach((row, i) => {
    const fact = `C${i + 1}`, label = oneLine(row.name, 'A cooldown');
    if (!finite(row.ready_at) || !finite(nowSeconds)) out.push([`cooldown-unknown-${fact}`, 'info', `${label}: ready time Unknown.`, fact]);
    else if (row.ready_at <= nowSeconds) out.push([`cooldown-ready-${fact}`, 'info', `${label} is ready now.`, fact]);
  });
}

// R1 durability_min, R2 bags, R3 attune_guide_steps_raw: each fact exists only when its block is saved (truthy).
function raidDrafts(read: unknown, name: unknown, out: Draft[]): void {
  const found = own(obj(obj(read).view).characters).find(([, person]) => obj(person).display_name === name);
  if (!found) return;
  const { durability_min: low, bags, attune_guide_steps_raw: steps } = obj(found[1]), fraction = obj(low).fraction, free = obj(bags).free;
  if (low && !(finite(fraction) && fraction >= 0 && fraction <= 1)) out.push(['raid-durability-unknown', 'info', 'Lowest durability: Unknown.', 'R1']);
  else if (low && durabilityPercent(fraction as number) < LOW_DURABILITY_PERCENT) out.push(['raid-durability-low', 'warn',
    `Lowest durability was ${durabilityPercent(fraction as number)}% at the last save, under ${LOW_DURABILITY_PERCENT}% (rule of thumb): repair before the raid.`, 'R1']);
  if (bags && !(finite(free) && free >= 0)) out.push(['raid-bags-unknown', 'info', 'Free bag slots: Unknown.', 'R2']);
  else if (bags && (free as number) <= LOW_BAG_FREE) out.push(['raid-bags-low', 'warn',
    `${free} bag ${free === 1 ? 'slot was' : 'slots were'} free at the last save (${LOW_BAG_FREE} or fewer): make room before the raid.`, 'R2']);
  if (steps && own(obj(steps).entries).length > 0) out.push(['raid-attunement-todo', 'info', 'Polestar lists an attunement to-do (unverified): check it in game.', 'R3']);
}

// A context file that was not read, or whose age is Unknown or over 24 hours, has no fact of its own then: it cites S1.
const GONE = { failed: "couldn't be read", unread: "isn't read yet", missing: 'was not found' };
function sourceDraft(key: string, words: string, read: unknown, nowMs: number, out: Draft[]): void {
  const state = fileState(read), age = state === 'read' ? ageState(obj(obj(read).view).generated_at, nowMs) : 'unknown';
  if (age === 'stale') out.push([`${key}-source-stale`, 'warn', `Your ${words} file is more than 24 hours old (rule of thumb), so its facts may be out of date.`, 'S1']);
  if (age === 'unknown') out.push([`${key}-source-unknown`, 'info', `Your ${words} file ${state === 'read' ? 'has an Unknown age' : GONE[state]}, so its facts are Unknown.`, 'S1']);
}

export function diagnoseCoachPack(pack: CoachPack, view: SkillsView, character: SkillsCharacter, nowMs: number, context?: CoachContext): readonly CoachFinding[] {
  const facts = new Set<string>(), drafts: Draft[] = [];
  const step = (run: () => void) => { try { run(); } catch { /* a malformed input: this step gives nothing more */ } };
  step(() => own(obj(obj(pack).manifest).facts).forEach(([, fact]) => {
    const id = Object.prototype.hasOwnProperty.call(obj(fact), 'id') ? obj(fact).id : null;
    if (typeof id === 'string') facts.add(id);
  }));
  step(() => skillsDrafts(view, character, nowMs, drafts));
  step(() => professionDrafts(character, drafts));
  if (context !== null && typeof context === 'object') {
    const twin = () => own(obj(view).characters).filter(([, person]) => obj(person).display_name === obj(character).display_name).length > 1;
    const cFacts = [...facts].filter(id => /^C[0-9]+$/.test(id)).length;
    step(() => { if (fileState(context.cooldowns) === 'read' && !twin()) cooldownDrafts(context.cooldowns, obj(character).display_name, nowMs, cFacts, drafts); });
    step(() => { if (fileState(context.raid) === 'read' && !twin()) raidDrafts(context.raid, obj(character).display_name, drafts); });
    step(() => sourceDraft('cooldowns', 'cooldowns', context.cooldowns, nowMs, drafts));
    step(() => sourceDraft('raid', 'raid readiness', context.raid, nowMs, drafts));
  }
  return Object.freeze(drafts.filter(([, , , fact]) => facts.has(fact))
    .map(([id, severity, summary, fact]) => Object.freeze({ id, severity, summary, fact_ids: Object.freeze([fact]) })));
}

// The plain turn's pack is diagnosed, then the turn is prepared again with the findings. Findings never enter copy_text,
// so copy_text, pack_id, manifest and chat_request equal the plain turn's; pack.pre_diagnosis holds the findings.
export function prepareDiagnosedTodayTurn(view: SkillsView, character: SkillsCharacter, nowMs: number, context?: CoachContext): PreparedTurn {
  const plain = prepareTodayTurn(view, character, nowMs, context);
  return prepareTodayTurn(view, character, nowMs, context, diagnoseCoachPack(plain.pack, view, character, nowMs, context));
}

// A model-free plain-text list: one line per finding with its cited fact ids, or one fixed line when there are none.
export function formatFindings(findings: readonly CoachFinding[]): string {
  const lines = own(findings).map(([, item]) => obj(item)).filter(item => typeof item.summary === 'string').map(item =>
    `- ${item.severity === 'warn' ? 'Warning' : 'Note'}: ${item.summary} ${own(item.fact_ids).map(([, id]) => `[${id}]`).join(' ')}`.trimEnd());
  return lines.length ? lines.join('\n') : 'Local findings: none.';
}
