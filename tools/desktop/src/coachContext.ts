import { ageLabel } from './age';
import { cooldownLines } from './cooldowns';
import type { CooldownsView } from './cooldowns';
import { durabilityPercent } from './raidReadiness';
import type { RaidReadinessView } from './raidReadiness';
import { matrixRows, shareHeader } from './guildMatrix';
import type { GuildSharing } from './GuildSharingStatus';

// The read-only context sections of the Today coach prompt (D-035): only the chosen character's facts, matched by
// display_name, and your own addon and sharing state. Pure: the caller passes the views and now. Every section names its
// source and age; a missing value is Unknown with a reason, never 0 or blank, and a saved 0 stays 0. A read error's text
// and a view's file name are never put in (either could carry a path). sharing is null while "Include guild data" is off.
export type Read<T> = { view: T | null; error: string };
export type Packages = Parameters<typeof matrixRows>[0];
export type CoachContext = { cooldowns: Read<CooldownsView>; raid: Read<RaidReadinessView>; addons: Packages | null; sharing: Read<GuildSharing> | null };
export const CAP_BYTES = 16384;
export const LEFT_OUT = 'Some context was left out to keep this prompt under 16 KB.';

type FileView = { found: boolean; generated_at: string; error: string };
// One section from an exchange file: lines returns null when the chosen character isn't in the file.
function fileSection<T extends FileView>(title: string, file: string, source: string, { view, error }: Read<T>, nowMs: number,
  empty: (view: T) => boolean, lines: (view: T) => string[] | null): string[] {
  // Review 2, Option A: an Unknown section still ends with its source and age (C7), the age Unknown.
  const gone = (reason: string, state: string) => [`${title}: Unknown (${reason}).`, `Source: your ${source} file (${state}), age Unknown.`];
  if (error || view?.error) return gone(`your ${file} file couldn't be read`, 'unavailable');
  if (view === null) return gone(`your ${file} file isn't read yet`, 'not read yet');
  if (!view.found) return gone(`there is no ${file} file yet`, 'not found');
  const none = empty(view), mine = none ? [] : lines(view);
  return [none ? `${title}: none listed.` : mine === null ? `${title}: Unknown (this character isn't in your ${file} file).` : `${title}:`, ...(mine ?? []),
    `Source: your ${source} file, ${ageLabel(view.generated_at, nowMs)}.`];
}

const saved = <B extends { scanned_at: string | null }>(block: B | null, text: (block: B) => string) =>
  block === null ? 'Unknown (not saved)' : `${text(block)} (${block.scanned_at === null ? 'save time Unknown' : `saved ${block.scanned_at}`})`;
const NOT_LOADED = "Unknown (your collection isn't loaded)";
const COLLECTION = (addons: Packages | null) => `your collection on this PC${addons === null ? ' (not loaded), age Unknown' : ''}`;

export function contextSections({ cooldowns, raid, addons, sharing }: CoachContext, name: string, nowMs: number): string[][] {
  const cooldownSection = fileSection('Cooldowns', 'cooldowns', 'profession cooldowns', cooldowns, nowMs, view => view.rows.length === 0, view => {
    const mine = cooldownLines(view.rows.filter(row => row.character === name), Math.floor(nowMs / 1000));
    return mine.length === 0 ? null : mine.map(line => `- ${line.name}: ${line.ready ? 'Ready' : `ready ${line.readyAt}`}`);
  });
  const raidSection = fileSection('Raid readiness', 'raid readiness', 'raid readiness', raid, nowMs, view => view.characters.length === 0, view => {
    const person = view.characters.find(character => character.display_name === name);
    return person === undefined ? null : [`Durability: ${saved(person.durability_min, low => `${durabilityPercent(low.fraction)}%`)}`,
      `Bags: ${saved(person.bags, bags => `${bags.free} of ${bags.total} free`)}`,
      `Attunements: ${saved(person.attune_guide_steps_raw, steps => steps.entries.map(entry => entry.attunement).join(', ') || 'none listed')}`];
  });
  const addonSection = addons === null ? [`Your addons: ${NOT_LOADED}.`, `Source: ${COLLECTION(addons)}.`] : [addons.length === 0 ? 'Your addons: none in your collection.' : 'Your addons:',
    ...matrixRows(addons).map(row => `- ${row.name}: ${row.cells.you.version ?? 'Unknown'}`), `Source: ${COLLECTION(addons)}.`];
  const count = addons === null ? NOT_LOADED : `${addons.length} ${addons.length === 1 ? 'addon' : 'addons'} on this PC`;
  const unread = sharing !== null && (sharing.error !== '' || sharing.view === null);
  const guildSection = sharing === null ? [] : [['Guild:', `Guild sharing: ${sharing.error ? "Unknown (your guild sharing status couldn't be read)" : shareHeader(sharing.view, nowMs)}`,
    `Your addon list: ${count}`, `Source: your guild sharing status${unread ? ' (unavailable), age Unknown,' : ''} and ${COLLECTION(addons)}.`]];
  return [cooldownSection, raidSection, addonSection, ...guildSection];
}

// The 16 KB cap (D-035), in UTF-8 bytes of the whole prompt: over it, whole sections are dropped from the end (Guild, Your
// addons, Raid readiness, Cooldowns) and one note line says so. head and tail (the slice 1 lines) are never dropped. Last
// resort (review 1, Option A): if head, note and tail alone are still over, head is cut at a UTF-8 character boundary so the
// note and the closing question stay and the whole prompt is never over the cap.
export function fitPrompt(head: string[], sections: string[][], tail: string[]): string {
  const encode = (text: string) => new TextEncoder().encode(text);
  const join = (kept: string[][], note: boolean) => [...head, ...kept.flatMap(section => ['', ...section]), ...(note ? ['', LEFT_OUT] : []), ...tail].join('\n');
  let kept = sections, text = join(kept, false);
  while (encode(text).length > CAP_BYTES && kept.length > 0) { kept = kept.slice(0, -1); text = join(kept, true); }
  if (encode(text).length <= CAP_BYTES) return text;
  const rest = ['', '', LEFT_OUT, ...tail].join('\n'), bytes = encode(head.join('\n'));
  let end = Math.max(0, CAP_BYTES - encode(rest).length);
  while (end > 0 && (bytes[end] & 0xc0) === 0x80) end--; // never split a multi-byte character
  return new TextDecoder().decode(bytes.subarray(0, end)) + rest;
}
