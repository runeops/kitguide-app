import packSchema from '../../coach/pack.schema.json';
import type { PreparedTurn } from './coachPack';

// Locally verified fact citations (D-032, D-035, Ring 1): checks that every bracketed fact id a coach reply cites exists
// in the PreparedTurn's pack.manifest.facts. Existence only; number checks are Ring 1.5. Pure and synchronous: no clock,
// page, storage, timer or network. Inputs are never changed; the result and its arrays are frozen.
//
// Extraction rules:
// - A citation is '[' + id + ']', where id fits the fact id pattern read from tools/coach/pack.schema.json
//   ($defs.fact.properties.id.pattern, the same file coachPack.ts reads). Case-sensitive: [c2], [X1], [C], [C2 ] are not.
// - Fenced code is skipped: a line whose first non-space characters are three or more backticks or tildes opens a fence
//   (a backtick fence has no backtick after it, as in CommonMark); a line of the same character, at least as long, with
//   nothing but spaces after it closes it; an unclosed fence runs to the end. Lines may end in CRLF, LF or CR.
// - Inline code is skipped: a run of N backticks opens a span that ends at the next run of exactly N backticks, on the
//   same or a later line but never across a fence; a run with no partner is plain text.
// - A link or image whose label is exactly one citation is skipped when ']' is followed at once by '(' or '[':
//   [C2](https://example.com), ![C2](x), [C2][ref]. Only the label is skipped. [C2] (x) is still a citation.
// - A citation directly after a backslash is skipped: \[C2].
// - A non-string, empty or whitespace-only reply has no citations.

export type CitationBadge = 'verified' | 'unverified' | 'no_citations';
export type VerifiedCoachReply = Readonly<{ citedFactIds: readonly string[]; validFactIds: readonly string[]; unknownFactIds: readonly string[];
  totalCitations: number; unknownCount: number; hasCitations: boolean; allCitationsValid: boolean; badge: CitationBadge }>;

const FACT_ID = new RegExp(packSchema.$defs.fact.properties.id.pattern);
const FENCE = /^[ \t]*(?:(`{3,})(?![^`]*`)|(~{3,}))/;

// Start and end offsets of every inline code span in one fence-free block. Runs are grouped by length with a forward
// cursor per length, so a reply full of unmatched runs stays linear.
function codeSpans(block: string): [number, number][] {
  const runs = [...block.matchAll(/`+/g)].map(m => [m.index, m[0].length] as const), byLength = new Map<number, number[]>();
  runs.forEach(([, length], at) => { const list = byLength.get(length); if (list) list.push(at); else byLength.set(length, [at]); });
  const cursor = new Map<number, number>(), spans: [number, number][] = [];
  for (let at = 0; at < runs.length; at += 1) {
    const [start, length] = runs[at], same = byLength.get(length)!;
    let next = cursor.get(length) ?? 0;
    while (next < same.length && same[next] <= at) next += 1;
    cursor.set(length, next);
    if (next === same.length) continue; // no partner: plain text
    const close = same[next];
    spans.push([start, runs[close][0] + length]);
    at = close;
  }
  return spans;
}

// Appends the citation ids in one fence-free block to ids, in order. One push per id: spreading a long list into call
// arguments overflows the stack on a reply with a huge number of citations.
function blockCitations(block: string, ids: string[]): void {
  const spans = codeSpans(block);
  let span = 0; // spans and matches both run left to right
  for (const m of block.matchAll(/\[([^[\]\r\n]*)\]/g)) {
    const start = m.index, end = start + m[0].length, after = block[end];
    while (span < spans.length && spans[span][1] <= start) span += 1;
    if (span < spans.length && spans[span][0] <= start) continue; // inside inline code
    if (!FACT_ID.test(m[1]) || block[start - 1] === '\\' || after === '(' || after === '[') continue;
    ids.push(m[1]);
  }
}

export function extractCitationIds(replyText: string): string[] {
  if (typeof replyText !== 'string' || replyText.trim() === '') return [];
  const ids: string[] = [];
  let block: string[] = [], fence: { mark: string; length: number } | null = null;
  const flush = () => { blockCitations(block.join('\n'), ids); block = []; };
  for (const line of replyText.split(/\r\n|\r|\n/)) {
    if (fence) {
      const close = /^[ \t]*(`+|~+)[ \t]*$/.exec(line);
      if (close && close[1][0] === fence.mark && close[1].length >= fence.length) fence = null;
      continue;
    }
    const open = FENCE.exec(line);
    if (!open) { block.push(line); continue; }
    flush();
    const run = open[1] ?? open[2];
    fence = { mark: run[0], length: run.length };
  }
  flush();
  return ids;
}

// Fact ids the turn really holds: own string ids that fit the pattern. Only own indexes of the facts array are read, so a
// hole in a sparse array is skipped and never filled from Array.prototype. Any other shape, or a throwing read, gives {}.
function turnFactIds(turn: unknown): Set<string> {
  const valid = new Set<string>();
  const field = (value: unknown, key: string): unknown => (value !== null && typeof value === 'object' ? (value as Record<string, unknown>)[key] : undefined);
  try {
    const facts = field(field(field(turn, 'pack'), 'manifest'), 'facts');
    if (!Array.isArray(facts)) return valid;
    for (let i = 0; i < facts.length; i += 1) {
      if (!Object.prototype.hasOwnProperty.call(facts, i)) continue; // a hole: never read through to the prototype
      const fact: unknown = facts[i];
      if (fact === null || typeof fact !== 'object' || !Object.hasOwn(fact, 'id')) continue;
      const id = (fact as { id: unknown }).id;
      if (typeof id === 'string' && FACT_ID.test(id)) valid.add(id);
    }
  } catch {
    return new Set<string>();
  }
  return valid;
}

export function verifyCoachCitations(replyText: string, turn: PreparedTurn): VerifiedCoachReply {
  const all = extractCitationIds(replyText), cited = [...new Set(all)], valid = turnFactIds(turn);
  const validFactIds = cited.filter(id => valid.has(id)), unknownFactIds = cited.filter(id => !valid.has(id));
  const badge: CitationBadge = all.length === 0 ? 'no_citations' : unknownFactIds.length > 0 ? 'unverified' : 'verified';
  return Object.freeze({ citedFactIds: Object.freeze(cited), validFactIds: Object.freeze(validFactIds), unknownFactIds: Object.freeze(unknownFactIds),
    totalCitations: all.length, unknownCount: unknownFactIds.length, hasCitations: all.length > 0, allCitationsValid: unknownFactIds.length === 0, badge });
}
