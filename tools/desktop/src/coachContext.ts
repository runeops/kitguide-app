import { ageLabel } from './age';
import { cooldownLines } from './cooldowns';
import type { CooldownsView } from './cooldowns';
import { durabilityPercent } from './raidReadiness';
import type { RaidReadinessView } from './raidReadiness';
import { matrixRows, shareHeader } from './guildMatrix';
import type { GuildSharing } from './GuildSharingStatus';

// The read-only context sections of the Today coach prompt (D-035): only the chosen character's facts, matched by
// display_name, and your own addon and sharing state. Pure: the caller passes the views and now. Every section ends with
// its source and age; a missing value is Unknown with a reason, never 0 or blank, and a saved 0 stays 0. A read error's
// text and a view's file name are never put in (either could carry a path). error is null unless the read was rejected,
// so a rejection with an empty message still counts (C20). guild is the "Include guild data" switch.
export type Read<T> = { view: T | null; error: string | null };
export type Packages = Parameters<typeof matrixRows>[0];
export type CoachContext = { cooldowns: Read<CooldownsView>; raid: Read<RaidReadinessView>; addons: Packages | null; sharing: Read<GuildSharing>; guild: boolean };
export const CAP_BYTES = 16384;
export const LEFT_OUT = 'Some context was left out to keep this prompt under 16 KB.';

// One state function per source (C14): the sections and failedReads both use these, so they cannot disagree.
type FileView = { found: boolean; generated_at: string; error: string };
const fileState = ({ view, error }: Read<FileView>) => error !== null || view?.error ? 'failed' : view === null ? 'unread' : view.found ? 'read' : 'missing';
const unknownState = (_state: never) => 'failed' as const; // a tenth typed state fails tsc; an unknown string from the engine is failed
function guildState({ view, error }: Read<GuildSharing>) {
  if (error !== null) return 'failed';
  if (view === null) return 'unread';
  switch (view.state) {
    case 'sharing': return 'shared';
    case 'off': case 'not_paired': case 'no_consent': case 'ready': case 'waiting': case 'kept_newer': case 'signed_out': return 'not_shared';
    case 'error': return 'failed';
    default: return unknownState(view.state);
  }
}

// The reads Today should offer to try again, in banner order. The guild read is listed whatever the switch says (W2).
export function failedReads({ cooldowns, raid, sharing }: CoachContext): { what: string; reason: string }[] {
  return [fileState(cooldowns) === 'failed' && { what: 'cooldowns file', reason: cooldowns.error ?? cooldowns.view?.error ?? '' },
    fileState(raid) === 'failed' && { what: 'raid readiness file', reason: raid.error ?? raid.view?.error ?? '' },
    guildState(sharing) === 'failed' && { what: 'guild sharing status', reason: sharing.error ?? sharing.view?.reason ?? sharing.view?.state ?? '' }]
    .filter(read => read !== false);
}

const GONE = { failed: ["your {x} file couldn't be read", 'unavailable'], unread: ["your {x} file isn't read yet", 'not read yet'], missing: ['there is no {x} file yet', 'not found'] };
// One section from an exchange file. lines returns null when the file has nothing saved for the chosen character (Q2).
function fileSection<T extends FileView>(title: string, file: string, source: string, read: Read<T>, nowMs: number, twin: boolean, lines: (view: T) => string[] | null): string[] {
  const state = fileState(read);
  if (state !== 'read') return [`${title}: Unknown (${GONE[state][0].replace('{x}', file)}).`, `Source: your ${source} file (${GONE[state][1]}), age Unknown.`];
  const view = read.view as T, mine = twin ? null : lines(view);
  const why = twin ? 'more than one character has this name' : `your ${file} file has nothing saved for this character`;
  return [mine === null ? `${title}: Unknown (${why}).` : `${title}:`, ...(mine ?? []), `Source: your ${source} file, ${ageLabel(view.generated_at, nowMs)}.`];
}

const saved = <B extends { scanned_at: string | null }>(block: B | null, text: (block: B) => string) =>
  block === null ? 'Unknown (not saved)' : `${text(block)} (${block.scanned_at === null ? 'save time Unknown' : `saved ${block.scanned_at}`})`;
const NOT_LOADED = "Unknown (your collection isn't loaded)";

// twin: the chosen display name appears more than once in the skills file, so its file facts cannot be told apart (Q7).
export function contextSections({ cooldowns, raid, addons, sharing, guild }: CoachContext, name: string, nowMs: number, twin = false): string[][] {
  const cooldownSection = fileSection('Cooldowns', 'cooldowns', 'profession cooldowns', cooldowns, nowMs, twin, view => {
    const mine = cooldownLines(view.rows.filter(row => row.character === name), Math.floor(nowMs / 1000));
    return mine.length === 0 ? null : mine.map(line => `- ${line.name}: ${line.ready ? 'Ready' : `ready ${line.readyAt}`}`);
  });
  const raidSection = fileSection('Raid readiness', 'raid readiness', 'raid readiness', raid, nowMs, twin, view => {
    const person = view.characters.find(character => character.display_name === name); // instance_runs never goes in
    return !person || (!person.durability_min && !person.bags && !person.attune_guide_steps_raw) ? null
      : [`Durability: ${saved(person.durability_min, low => `${durabilityPercent(low.fraction)}%`)}`, `Bags: ${saved(person.bags, bags => `${bags.free} of ${bags.total} free`)}`,
        `Attunement to-do (Polestar, unverified): ${saved(person.attune_guide_steps_raw, steps => steps.entries.map(entry => entry.attunement).join(', ') || 'none listed')}`];
  });
  const collection = `your collection on this PC${addons === null ? ' (not loaded)' : ''}, age Unknown`;
  const addonSection = addons === null ? [`Your addons: ${NOT_LOADED}.`] : [addons.length === 0 ? 'Your addons: none in your collection.' : 'Your addons:',
    ...matrixRows(addons).map(row => `- ${row.name}: ${row.cells.you.version ?? 'Unknown (no version saved)'}`)];
  const state = guildState(sharing), count = addons === null ? NOT_LOADED : `${addons.length} ${addons.length === 1 ? 'addon' : 'addons'} on this PC`;
  const status = state === 'failed' ? ' (unavailable), age Unknown' : state === 'unread' ? ' (not read yet), age Unknown'
    : `, ${state === 'shared' ? ageLabel(sharing.view?.observed_at ?? undefined, nowMs) : 'age Unknown'}`;
  const guildSection = ['Guild:', `Guild sharing: ${state === 'failed' ? "Unknown (your guild sharing status couldn't be read)" : shareHeader(sharing.view, nowMs)}`,
    `Your addon list: ${count}`, `Source: your guild sharing status${status}, and ${collection}.`];
  // C19: each run of control characters in saved text becomes one space, so a value can never add a line.
  return [cooldownSection, raidSection, [...addonSection, `Source: ${collection}.`], ...(guild ? [guildSection] : [])]
    .map(section => section.map(line => line.replace(/[\p{Cc}\u2028\u2029]+/gu, ' ')));
}

// The 16 KB cap (D-035), in UTF-8 bytes of the whole prompt: over it, whole sections are dropped from the end (Guild, Your
// addons, Raid readiness, Cooldowns) and one note line says so. Last resort (C22): if head (the slice 1 lines, ending with
// the skills Source line), note and tail are still over, head before its Source line is cut back to the last whole entry
// (", " or a line break), which also lands on a UTF-8 boundary; the Source line, note and closing question stay whole.
export function fitPrompt(head: string[], sections: string[][], tail: string[]): string {
  const size = (text: string) => new TextEncoder().encode(text).length;
  const join = (kept: string[][], note: boolean) => [...head, ...kept.flatMap(section => ['', ...section]), ...(note ? ['', LEFT_OUT] : []), ...tail].join('\n');
  let kept = sections, text = join(kept, false);
  while (size(text) > CAP_BYTES && kept.length > 0) { kept = kept.slice(0, -1); text = join(kept, true); }
  if (size(text) <= CAP_BYTES) return text;
  const rest = `\n${[head[head.length - 1], '', LEFT_OUT, ...tail].join('\n')}`;
  const start = new TextDecoder().decode(new TextEncoder().encode(head.slice(0, -1).join('\n')).subarray(0, Math.max(0, CAP_BYTES - size(rest))));
  return start.slice(0, Math.max(0, start.lastIndexOf(', '), start.lastIndexOf('\n'))) + rest;
}
