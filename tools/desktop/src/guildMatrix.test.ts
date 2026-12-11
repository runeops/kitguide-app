import { describe, expect, it } from 'vitest';
import { COLUMNS, matrixRows } from './guildMatrix';
import source from './guildMatrix.ts?raw';

const pkg = (id: string, name: string, version: unknown) => ({ id, name, version: version as string });
const you = (version: string | null) => ({ you: { version, source: 'On this PC' } });

describe('matrixRows', () => {
  it('has one column, You', () => expect(COLUMNS).toEqual([{ id: 'you', label: 'You' }]));
  it('gives one row per package keyed by id, sorted by name then key, each on this PC', () => {
    const input = [pkg('c', 'TestBags', '3.0.1'), pkg('b', 'GoldfixTimers', '1.4.2'), pkg('z', 'GoldfixMaps', '2.1.0'), pkg('a', 'GoldfixMaps', '2.0.0')];
    const rows = matrixRows(input);
    expect(rows).toEqual([{ key: 'a', name: 'GoldfixMaps', cells: you('2.0.0') }, { key: 'z', name: 'GoldfixMaps', cells: you('2.1.0') },
      { key: 'b', name: 'GoldfixTimers', cells: you('1.4.2') }, { key: 'c', name: 'TestBags', cells: you('3.0.1') }]);
    expect(matrixRows([...input].reverse())).toEqual(rows);
    expect(matrixRows([])).toEqual([]);
  });
  it('trims the version; an empty, blank or missing version is null (Unknown)', () => {
    const rows = matrixRows([pkg('a', 'A', ' 1.0 '), pkg('b', 'B', ''), pkg('c', 'C', '  '), pkg('d', 'D', null), pkg('e', 'E', 7)]);
    expect(rows.map(row => row.cells.you.version)).toEqual(['1.0', null, null, null, null]);
  });
  it('does not change its input', () => {
    const input = Object.freeze([Object.freeze(pkg('b', 'Zed', ' 1 ')), Object.freeze(pkg('a', 'Ann', ''))]);
    const before = JSON.stringify(input);
    expect(() => matrixRows(input as never)).not.toThrow();
    expect(JSON.stringify(input)).toBe(before);
  });
  it('is pure: no React, only type imports from api, no member text and no colour literal', () => {
    expect(source).not.toMatch(/from 'react'/);
    expect(source.match(/^import .*$/gm)).toEqual(["import type { Addon } from './api';"]);
    expect(source).not.toMatch(/Member/);
    expect(source).not.toMatch(/#[0-9a-f]{3,8}\b|\b(rgba?|hsla?)\(/i);
  });
});
