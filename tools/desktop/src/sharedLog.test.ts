import { beforeEach, describe, expect, it, vi } from 'vitest';
const request = vi.hoisted(() => vi.fn()); vi.mock('./api', () => ({ request }));
import { appendShared, loadSharedLog, oneLine, ROUTE_LABELS, sharedEntry, type SharedEntry } from './sharedLog.ts';
import { coachPrompt } from './coachPrompt';
import { LEFT_OUT, type CoachContext } from './coachContext';
import type { SkillsView } from './skills';
import source from './sharedLog.ts?raw';
const one = { display_name: 'Testa Shaman', updated: 1796600000, professions: [{ name: 'Skinning', skill: 280, max: 300 }], history: null }; // synthetic names only (D rows)
const VIEW: SkillsView = { found: true, name: 'profession-skills.json', generated_at: '2026-12-07T15:00:00Z', characters: [one], error: '' }, NOW = Date.parse('2026-12-07T18:00:00Z');
const CTX: CoachContext = { cooldowns: { view: null, error: 'gone' }, raid: { view: null, error: null }, addons: [{ id: 'a', name: 'GoldfixMaps', version: '2.1.0' }],
  sharing: { view: { state: 'off', reason: null, source: null, observed_at: null, received_at: null, expires_at: null }, error: null }, guild: true };
beforeEach(() => { request.mockReset(); });
describe('sharedEntry', () => {
  it('D1/D2/D3: the sections in the copied text, Unknown forms included, and each Source line exactly under its section', () => {
    const text = coachPrompt(VIEW, one, NOW, CTX), entry = sharedEntry(text, 'Testa Shaman');
    expect([text.includes('\nCooldowns: Unknown ('), entry.groups, entry.guild_included]).toEqual([true, ['skills', 'cooldowns', 'raid_readiness', 'addons', 'guild'], true]);
    expect(entry.sources).toEqual(text.split('\n').filter(line => line.startsWith('Source: ')).map((line, i) => ({ group: entry.groups[i], line })));
    const off = sharedEntry(coachPrompt(VIEW, one, NOW, { ...CTX, guild: false }), 'Testa Shaman'); expect([off.groups, off.guild_included, off.sources.length]).toEqual([['skills', 'cooldowns', 'raid_readiness', 'addons'], false, 4]);
    const plain = 'Character: Testa Shaman\nSource: a.\nGuild sharing: off\nCooldowns:\nSource: b.\nYour addons: none\nGuild: x\nCooldowns: again\n Source: no\nSource: c.';
    expect(sharedEntry(plain, 'x')).toMatchObject({ groups: ['skills', 'cooldowns', 'addons', 'guild'], guild_included: true,
      sources: [{ group: 'skills', line: 'Source: a.' }, { group: 'cooldowns', line: 'Source: b.' }, { group: 'cooldowns', line: 'Source: c.' }] }); // the latest heading
  });
  it('D3/D4/D5: the 16 KB note sets trimmed and can drop Guild; bytes is the UTF-8 length; character is passed through', () => {
    const huge = { ...one, display_name: 'Testä Ünïcode', professions: Array.from({ length: 900 }, (_, i) => ({ name: `Testcraft ${i}`, skill: 1, max: 300 })) };
    const text = coachPrompt({ ...VIEW, characters: [huge] }, huge, NOW, CTX), entry = sharedEntry(text, huge.display_name);
    expect([text.includes(LEFT_OUT), entry.trimmed, entry.guild_included, entry.groups]).toEqual([true, true, false, ['skills']]);
    expect([entry.bytes, entry.bytes > text.length, entry.character]).toEqual([new TextEncoder().encode(text).length, true, 'Testä Ünïcode']);
    expect(sharedEntry('é', 'x')).toEqual({ character: 'x', groups: ['skills'], sources: [], guild_included: false, trimmed: false, bytes: 2 });
  });
  it('D6/U8: pure, the two wrappers send the two log actions, an odd view reply is a failed read; oneLine', async () => {
    sharedEntry(coachPrompt(VIEW, one, NOW, CTX), 'x');
    expect([request.mock.calls.length, source.match(/\bDate\b|document|window|localStorage|fetch|setTimeout/)]).toEqual([0, null]); // K2 pins the request actions
    const entry = sharedEntry('x', 'Testa Shaman'), view = { entries: [], skipped: 0, older: false }; request.mockResolvedValueOnce({ logged: true }).mockResolvedValueOnce(view).mockResolvedValueOnce(null);
    expect([await appendShared(entry), await loadSharedLog()]).toEqual([{ logged: true }, view]); await expect(loadSharedLog()).rejects.toThrow("The shared log reply isn't valid.");
    expect(request.mock.calls).toEqual([['coach_shared_log_append', entry], ['coach_shared_log_view'], ['coach_shared_log_view']]);
    expect(oneLine('Testa\n\r\tShaman\u0007\u2028\u2029x\u0085y')).toBe('Testa Shaman x y'); // U8: each run of control characters or U+2028/U+2029 is one space
  });
  it('R4: appendShared sends the route only when given, the entry otherwise as is; each route has its label', async () => {
    const entry = sharedEntry('x', 'Testa Shaman'), chat: SharedEntry = { ...entry, route: 'in_app' }, copied: SharedEntry = { ...entry, route: 'copy_prompt' };
    request.mockResolvedValue({ logged: true });
    for (const sent of [chat, entry, copied]) expect(await appendShared(sent)).toEqual({ logged: true });
    expect(request.mock.calls).toEqual([['coach_shared_log_append', { ...entry, route: 'in_app' }], ['coach_shared_log_append', entry], ['coach_shared_log_append', { ...entry, route: 'copy_prompt' }]]);
    expect([request.mock.calls[0][1] === chat, 'route' in request.mock.calls[1][1], 'route' in entry]).toEqual([true, false, false]); // no route is added: the engine stamps copy_prompt
    expect(ROUTE_LABELS).toEqual({ copy_prompt: 'Copied coach prompt', in_app: 'In-app chat' });
  });
});
