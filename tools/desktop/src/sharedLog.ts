import { request } from './api';
import { LEFT_OUT } from './coachContext';

export type SharedGroup = 'skills' | 'cooldowns' | 'raid_readiness' | 'addons' | 'guild';
// How the prompt left: copied by the player, or sent from the in-app chat. An entry with no route is logged as a copy.
export type SharedRoute = 'copy_prompt' | 'in_app';
export type SharedEntry = { character: string; groups: SharedGroup[]; sources: { group: SharedGroup; line: string }[]; guild_included: boolean; trimmed: boolean; bytes: number; route?: SharedRoute };
export type SharedRecord = Omit<SharedEntry, 'route'> & { v: 1; at: string; route: SharedRoute };
export type SharedView = { entries: SharedRecord[]; skipped: number; older: boolean };
export const GROUP_LABELS: Record<SharedGroup, string> = { skills: 'Profession skills', cooldowns: 'Cooldowns', raid_readiness: 'Raid readiness', addons: 'Your addons', guild: 'Guild' };
export const ROUTE_LABELS: Record<SharedRoute, string> = { copy_prompt: 'Copied coach prompt', in_app: 'In-app chat' };
const HEADINGS: [string, SharedGroup][] = [['Cooldowns:', 'cooldowns'], ['Raid readiness:', 'raid_readiness'], ['Your addons:', 'addons'], ['Guild:', 'guild']];

// The "What Kitguide shared" entry for the exact text that was copied (after the 16 KB cap and the guild switch): which
// sections it held, their Source lines with age (D-035), and its size. Pure: no clock, no IPC, no page. Never the text.
export function sharedEntry(prompt: string, character: string): SharedEntry {
  const groups: SharedGroup[] = ['skills'], sources: SharedEntry['sources'] = [];
  let group: SharedGroup = 'skills'; // the latest heading above the line
  for (const line of prompt.split('\n')) {
    group = HEADINGS.find(([start]) => line.startsWith(start))?.[1] ?? group;
    if (!groups.includes(group)) groups.push(group);
    if (line.startsWith('Source: ')) sources.push({ group, line });
  }
  return { character, groups, sources, guild_included: groups.includes('guild'), trimmed: prompt.includes(LEFT_OUT), bytes: new TextEncoder().encode(prompt).length };
}

export const appendShared = (entry: SharedEntry) => request<{ logged: true }>('coach_shared_log_append', entry);
// The engine's reply is checked for its list, so an odd reply is a failed read, never a crash of the page.
export const loadSharedLog = () => request<SharedView>('coach_shared_log_view').then(view => {
  if (!Array.isArray(view?.entries)) throw new Error("The shared log reply isn't valid.");
  return view;
});
// Logged text is shown on one line: each run of control characters or line and paragraph separators becomes one space.
export const oneLine = (text: string) => text.replace(/[\p{Cc}\u2028\u2029]+/gu, ' ');
