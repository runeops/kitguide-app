import { request } from './api';

// The raid readiness view as the engine returns it (tools/raid_readiness_exchange.py), characters in file order. Null
// means not saved (unknown), never 0. scanned_at is CT text as saved. entered and left are unix epochs in seconds;
// left is null while the run is still open. The file carries no cooldowns: the page joins cooldowns_view by name.
export type Durability = { fraction: number; scanned_at: string | null };
export type Bags = { free: number; total: number; scanned_at: string | null };
// Polestar's saved to-do list from its last guide build. Unverified and never progress: shown only as saved text.
export type AttuneEntry = { attunement: string; stops: string[] };
export type AttuneSteps = { scanned_at: string | null; entries: AttuneEntry[] };
export type InstanceRun = { name: string; entered: number; left: number | null; level: number | null; xp: number | null };
export type InstanceRuns = { scanned_at: string | null; runs: InstanceRun[] };
export type RaidCharacter = { display_name: string; durability_min: Durability | null; bags: Bags | null;
  attune_guide_steps_raw: AttuneSteps | null; instance_runs: InstanceRuns | null };
export type RaidReadinessView = { found: boolean; name: string; generated_at: string; characters: RaidCharacter[]; error: string };

export const loadRaidReadiness = () => request<RaidReadinessView>('raid_readiness_view');

// The lowest equipped slot's durability as a whole percent of the saved fraction (0..1). Only a number, never a status.
export const durabilityPercent = (fraction: number) => Math.round(fraction * 100);

// Lead-approved thresholds (2026-12-08): durability under 50 percent, so repairs happen before the raid (25 is too
// late), and 4 or fewer free bag slots. Both read the last save, never a live value.
export const LOW_DURABILITY_PERCENT = 50;
export const LOW_BAG_FREE = 4;
// A field is set only when its warning applies; the saved texts are as written in the file.
export type Warning = { display_name: string; durability: number | null; bagsFree: number | null; bagsTotal: number | null;
  durabilitySaved: string | null; bagsSaved: string | null };

// One entry per character with a warning, in saved order. A null block is Unknown: never a warning and never 0. The
// durability is the whole percent the card shows, so the warning never disagrees with the number beside it.
export const warnings = (characters: RaidCharacter[]): Warning[] => characters.flatMap(({ display_name, durability_min: low, bags }) => {
  const durability = low === null ? null : durabilityPercent(low.fraction);
  const warnDurability = low !== null && durability !== null && durability < LOW_DURABILITY_PERCENT;
  const warnBags = bags !== null && bags.free <= LOW_BAG_FREE;
  return warnDurability || warnBags ? [{ display_name, durability: warnDurability ? durability : null, bagsFree: warnBags ? bags.free : null,
    bagsTotal: warnBags ? bags.total : null, durabilitySaved: warnDurability ? low.scanned_at : null, bagsSaved: warnBags ? bags.scanned_at : null }] : [];
});

// The banner's words for one character: what is low, from the saved number, then when it was saved, as written.
const savedAt = (at: string | null) => (at === null ? 'save time Unknown' : `saved ${at}`);
export function warningSentence(w: Warning) {
  const saved = w.durability !== null && w.bagsFree !== null && w.durabilitySaved !== w.bagsSaved
    ? `Durability ${savedAt(w.durabilitySaved)}, bags ${savedAt(w.bagsSaved)}` : savedAt(w.durability !== null ? w.durabilitySaved : w.bagsSaved);
  return [`${w.display_name} needs attention before the raid.`, w.durability !== null && `Lowest durability is ${w.durability}%, so repair before you go.`,
    w.bagsFree !== null && `${w.bagsFree} bag ${w.bagsFree === 1 ? 'slot is' : 'slots are'} free, so make room.`,
    `(${saved[0].toUpperCase()}${saved.slice(1)}.)`].filter(Boolean).join(' ');
}

// Characters whose durability or bags were not saved were not checked for them: named in saved order, never as OK.
// One rule for the note under the last card and the banner's count.
const isUnchecked = ({ durability_min, bags }: RaidCharacter) => durability_min === null || bags === null;
export function notChecked(characters: RaidCharacter[]) {
  const names = characters.filter(isUnchecked).map(({ display_name, durability_min, bags }) =>
    `${display_name} (${durability_min === null && bags === null ? 'durability and bags are' : durability_min === null ? 'durability is' : 'bags are'} Unknown)`);
  return names.length === 0 ? null : `Not checked: ${names.join(', ')}.`;
}

// The banner's count of those characters, never their names. Nothing to say when every character was checked.
export const uncheckedCount = (characters: RaidCharacter[]) => characters.filter(isUnchecked).length;
export const uncheckedText = (count: number) => (count > 0 ? `${count} ${count === 1 ? 'character' : 'characters'} not checked.` : null);
