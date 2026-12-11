import type { Addon } from './api';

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
