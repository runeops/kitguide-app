import { request } from './api';

// One cooldown row as the engine returns it (tools/cooldowns_exchange.py).
// ready_at is an absolute unix epoch in seconds; 0 means ready now. Times are shown in America/Chicago.
// scanned_at is the character's Mastercraft save time (CT text) or null; only the coach prompt shows it.
export type CooldownRow = { character: string; name: string; spell_id: number | null; item_id: number | null;
  shared_group: string | null; ready_at: number; dur: number | null; scanned_at?: string | null };
export type CooldownsView = { found: boolean; name: string; generated_at: string; rows: CooldownRow[]; error: string };

export const loadCooldowns = () => request<CooldownsView>('cooldowns_view');

const CT_ZONE = 'America/Chicago';
const stamp = new Intl.DateTimeFormat('en-US', { timeZone: CT_ZONE, weekday: 'short', month: 'short', day: 'numeric',
  hour: 'numeric', minute: '2-digit', hour12: true });

// The zone database handles CST/CDT, so a time that falls after a clock change is still right.
export const formatCt = (epochSeconds: number) => `${stamp.format(new Date(epochSeconds * 1000))} CT`;

export const isReady = (row: Pick<CooldownRow, 'ready_at'>, nowSeconds: number) => row.ready_at <= nowSeconds;

export type CooldownLine = { key: string; character: string; name: string; ready: boolean; readyAt: string };

// Code-point order, like the engine's Python sort. JS `<` compares UTF-16 units, which puts '😀' before ''.
const points = (text: string) => Array.from(text, char => char.codePointAt(0)!);
const order = (a: string, b: string) => {
  const [x, y] = [points(a), points(b)];
  for (let i = 0; i < Math.min(x.length, y.length); i++) if (x[i] !== y[i]) return x[i] - y[i];
  return x.length - y.length;
};

// Soonest first, ties by cooldown name then character: the engine's order (tools/cooldowns_exchange.py). The
// sort is stable, so rows equal on all three keep the engine's id order.
export function cooldownLines(rows: CooldownRow[], nowSeconds: number): CooldownLine[] {
  return [...rows]
    .sort((a, b) => a.ready_at - b.ready_at || order(a.name, b.name) || order(a.character, b.character))
    .map(row => {
      const ready = isReady(row, nowSeconds);
      return { key: `${row.character}|${row.spell_id ?? `item${row.item_id}`}`, character: row.character, name: row.name, ready,
        readyAt: ready ? 'Ready' : formatCt(row.ready_at) };
    });
}
