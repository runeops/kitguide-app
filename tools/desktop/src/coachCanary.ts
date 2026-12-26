import { chatRequestForTurn, type PreparedTurn } from './coachPack';

// Synthetic canary leak scanner for the prepared coach turn (Ring 1 zero-LLM eval). Dark: nothing calls it yet. Pure and
// synchronous: no clock, page, storage, timer, network or model call. Inputs are never changed; the report and its leaked
// list are frozen. Nothing here throws.
//
// Rules:
// - A canary matches when the text holds it exactly or in any letter case, or holds its encodeURIComponent form or its
//   JSON-escaped form (JSON.stringify without the quotes), the encoded forms also in any letter case.
// - Canaries are read by own index only, so a hole in a sparse list never reads an inherited Array.prototype element.
//   A non-string, empty or whitespace-only canary is skipped and never reported; a non-array list gives a clean report;
//   a non-string text is read as ''. A read that throws ends the list, and what was read before it stands.
// - leaked: each distinct canary (by exact string) that matched, once, in the order of the canaries list, as given.
//   matchCount: the sum over the leaked canaries of their non-overlapping occurrences in the text in any form; where two
//   forms of one canary overlap (a canary ending in a backslash), that occurrence counts once. clean: leaked is empty.
// - scanPreparedTurnForCanaries scans each outbound part on its own: copy_text, chat_request.instructions and
//   .first_input, the JSON of the whole pack (pack_id, character, segments, pre_diagnosis, manifest with its facts) and,
//   when the segments are all strings, the JSON of chatRequestForTurn(turn). Parts are never joined, so a canary that
//   spans two parts is not a leak. The report is the merge of per-part scans: leaked is their union in the order of the
//   canaries list, matchCount the sum of the per-part counts. A part that cannot be read is left out (a pack whose JSON
//   throws is read key by key, each key its own part), so a malformed, null or partial turn is scanned as far as it can be.

export type CanaryLeakReport = Readonly<{ leaked: readonly string[]; clean: boolean; matchCount: number }>;

const report = (leaked: string[], matchCount: number): CanaryLeakReport =>
  Object.freeze({ leaked: Object.freeze(leaked), clean: leaked.length === 0, matchCount });

// The distinct lowercased forms of one canary. A lone surrogate makes encodeURIComponent throw; that form is left out.
function formsOf(canary: string): string[] {
  const forms = new Set([canary.toLowerCase(), JSON.stringify(canary).slice(1, -1).toLowerCase()]);
  try { forms.add(encodeURIComponent(canary).toLowerCase()); } catch { /* no URL form */ }
  return [...forms].filter(form => form.length > 0);
}

// Non-overlapping occurrences of any of the forms in the lowercased text, taken left to right, the longest at each start.
function occurrences(lower: string, forms: string[]): number {
  const spans: [number, number][] = [];
  for (const form of forms) {
    for (let at = lower.indexOf(form); at !== -1; at = lower.indexOf(form, at + form.length)) spans.push([at, at + form.length]);
  }
  spans.sort((a, b) => a[0] - b[0] || b[1] - a[1]);
  let count = 0, end = 0;
  for (const [start, stop] of spans) if (start >= end) { count += 1; end = stop; }
  return count;
}

// One pass over the canaries for several separate texts: the same as scanning each text with scanForCanaryLeaks and
// merging the reports (union in canaries order, counts summed), with the canaries list read only once.
function scanTexts(texts: string[], canaries: readonly string[]): CanaryLeakReport {
  const leaked: string[] = [], seen = new Set<string>(), lowers = texts.map(part => part.toLowerCase());
  let matchCount = 0;
  try {
    if (!Array.isArray(canaries)) return report(leaked, 0);
    for (let i = 0; i < canaries.length; i += 1) {
      if (!Object.prototype.hasOwnProperty.call(canaries, i)) continue; // a hole: never read through to the prototype
      const canary: unknown = canaries[i];
      if (typeof canary !== 'string' || canary.trim() === '' || seen.has(canary)) continue;
      seen.add(canary);
      const forms = formsOf(canary);
      let count = 0;
      for (const lower of lowers) count += occurrences(lower, forms);
      if (count > 0) { leaked.push(canary); matchCount += count; }
    }
  } catch {
    // a throwing read (a getter, a revoked proxy) ends the list; what was read stands
  }
  return report(leaked, matchCount);
}

export function scanForCanaryLeaks(text: string, canaries: readonly string[]): CanaryLeakReport {
  return scanTexts([typeof text === 'string' ? text : ''], canaries);
}

const read = (get: () => unknown): unknown => { try { return get(); } catch { return undefined; } };
const field = (value: unknown, key: string): unknown => read(() => (value !== null && typeof value === 'object' ? (value as Record<string, unknown>)[key] : undefined));
const text = (value: unknown): string => (typeof value === 'string' ? value : '');
const json = (value: unknown): string => text(read(() => JSON.stringify(value)));

export function scanPreparedTurnForCanaries(turn: PreparedTurn, canaries: readonly string[]): CanaryLeakReport {
  const pack = field(turn, 'pack'), chat = field(turn, 'chat_request'), segments = field(pack, 'segments'), packJson = json(pack);
  const packParts = packJson ? [packJson] : read(() => Object.keys(pack as object).map(key => json(field(pack, key))));
  const wellFormed = ['rules', 'brief', 'ask'].every(key => typeof field(segments, key) === 'string');
  const parts = [text(field(turn, 'copy_text')), text(field(chat, 'instructions')), text(field(chat, 'first_input')),
    ...(Array.isArray(packParts) ? packParts : []), wellFormed ? json(read(() => chatRequestForTurn(turn))) : ''];
  return scanTexts(parts.filter(part => part !== ''), canaries); // each part alone: never joined
}
