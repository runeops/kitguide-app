import { request } from './api';

// One cooldown row as the engine returns it (tools/cooldowns_exchange.py).
// ready_at is an absolute unix epoch in seconds; 0 means ready now. Times are shown in America/Chicago.
export type CooldownRow = { character: string; name: string; spell_id: number | null; item_id: number | null;
  shared_group: string | null; ready_at: number; dur: number | null };
export type CooldownsView = { found: boolean; name: string; generated_at: string; rows: CooldownRow[]; error: string };

export const loadCooldowns = () => request<CooldownsView>('cooldowns_view');

const CT_ZONE = 'America/Chicago';
const stamp = new Intl.DateTimeFormat('en-US', { timeZone: CT_ZONE, weekday: 'short', month: 'short', day: 'numeric',
  hour: 'numeric', minute: '2-digit', hour12: true });

// The zone database handles CST/CDT, so a time that falls after a clock change is still right.
export const formatCt = (epochSeconds: number) => `${stamp.format(new Date(epochSeconds * 1000))} CT`;

export const isReady = (row: Pick<CooldownRow, 'ready_at'>, nowSeconds: number) => row.ready_at <= nowSeconds;

export type CooldownLine = { key: string; character: string; name: string; ready: boolean; readyAt: string };

// Soonest first. The engine already sorts by (ready_at, name, id, character); this sort is stable, so equal
// times keep the engine's order, and it only guards against a list that arrives out of time order.
export function cooldownLines(rows: CooldownRow[], nowSeconds: number): CooldownLine[] {
  return [...rows]
    .sort((a, b) => a.ready_at - b.ready_at)
    .map(row => {
      const ready = isReady(row, nowSeconds);
      return { key: `${row.character}|${row.spell_id ?? `item${row.item_id}`}`, character: row.character, name: row.name, ready,
        readyAt: ready ? 'Ready' : formatCt(row.ready_at) };
    });
}
