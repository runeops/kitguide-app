import { ageLabel } from './age';
import type { Addon } from './api';
import type { GuildSharing } from './GuildSharingStatus';

// The Guild matrix model. This slice has one column, You, filled from the collection the App already loaded.
// Other columns arrive later, after the guild read exists; each is one more COLUMNS entry.
export const COLUMNS = [{ id: 'you', label: 'You' }] as const;
export type MatrixCell = { version: string | null; source: 'On this PC' };
export type MatrixRow = { key: string; name: string; cells: { you: MatrixCell } };

// A row per addon in your collection, sorted by name then id. An empty or missing version is null (shown as Unknown).
export function matrixRows(packages: Pick<Addon, 'id' | 'name' | 'version'>[]): MatrixRow[] {
  return packages.map(p => ({ key: p.id, name: p.name,
    cells: { you: { version: (typeof p.version === 'string' && p.version.trim()) || null, source: 'On this PC' as const } } }))
    .sort((a, b) => a.name.localeCompare(b.name) || a.key.localeCompare(b.key));
}

// How old the copy your guild has is, in the hub's bands: fresh up to 24 h, aging up to 7 days, stale after (inclusive).
export type Band = 'fresh' | 'aging' | 'stale';
const HOUR = 3600 * 1000;
export function bandOf(ageMs: number): Band {
  return ageMs <= 24 * HOUR ? 'fresh' : ageMs <= 7 * 24 * HOUR ? 'aging' : 'stale';
}

// The one line under the You header: whether your guild has your addon list and how old that copy is. Only the
// sharing state counts as shared. The read time is observed_at, read only as an ISO date-time with a zone (ageLabel);
// a time up to 5 minutes ahead is just now. Never 0, blank or a negative age.
export function shareHeader(status: GuildSharing | null, nowMs: number): string {
  if (status === null) return 'Unknown (sharing status not loaded)';
  if (status.state !== 'sharing') return 'Not shared';
  const age = ageLabel(status.observed_at ?? undefined, nowMs);
  if (age === 'age Unknown') return 'Shared · Unknown (read time not recorded)';
  return `Shared · ${age} · ${bandOf(Math.max(0, nowMs - Date.parse(status.observed_at as string)))}`;
}
