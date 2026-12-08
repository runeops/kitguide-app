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
