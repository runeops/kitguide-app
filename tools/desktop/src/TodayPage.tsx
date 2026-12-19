import { useCallback, useEffect, useRef, useState } from 'react';
import { loadSkills } from './skills';
import type { SkillsView } from './skills';
import { loadCooldowns } from './cooldowns';
import type { CooldownsView } from './cooldowns';
import { loadRaidReadiness } from './raidReadiness';
import type { RaidReadinessView } from './raidReadiness';
import { loadSharing } from './GuildSharingStatus';
import type { GuildSharing } from './GuildSharingStatus';
import { coachPrompt } from './coachPrompt';
import type { CoachContext, Packages, Read } from './coachContext';

type TodayProps = { view: SkillsView | null; error: string; onRetry: () => void; now?: number; copy?: (text: string) => Promise<unknown>; context?: CoachContext };

// Today: one character's coach prompt, read-only, from the profession skills file. The shown text is the preview and the
// Copy click is the only thing that leaves the page: nothing is copied, sent or saved on open, focus, a change or a retry.
// The chosen character is an index in file order (the first by default); the copy result keeps the text it copied, so it
// only shows while that same prompt is on screen. With a context, "Include guild data" (on by default, kept only while the
// page is open) adds or leaves out the Guild section; a context read that failed says Unknown in its section and shows a
// banner with Try again above the prompt.
export function TodayView({ view, error, onRetry, now = Date.now(), copy, context }: TodayProps) {
  const [chosen, setChosen] = useState(0);
  const [copied, setCopied] = useState<{ text: string; ok: boolean } | null>(null);
  const [guild, setGuild] = useState(true);
  const problem = error || view?.error || '';
  const people = view?.characters ?? [];
  const at = chosen < people.length ? chosen : 0;
  const prompt = view !== null && people.length > 0 ? coachPrompt(view, people[at], now, context && { ...context, sharing: guild ? context.sharing : null }) : '';
  const write = copy ?? ((text: string) => navigator.clipboard.writeText(text));
  // A missing copy API throws inside the executor, so it becomes the failure text like a rejection, never a thrown error.
  const onCopy = () => void new Promise(resolve => resolve(write(prompt))).then(() => setCopied({ text: prompt, ok: true }), () => setCopied({ text: prompt, ok: false }));
  // Review 1, Option B: a context read that failed while skills worked is a banner with Try again; the prompt and Copy stay.
  // Review 2, Option A: every failed read Today ran is listed, guild sharing too, whatever "Include guild data" says.
  const failed = context ? ([['cooldowns file', context.cooldowns], ['raid readiness file', context.raid], ...(context.sharing ? [['guild sharing status', context.sharing] as const] : [])] as const)
    .map(([file, read]) => [file, read.error || (read.view && 'error' in read.view ? read.view.error : '')] as const).filter(([, reason]) => reason) : [];
  const hidden = !guild && failed.some(([file]) => file === 'guild sharing status');
  return <section className="today roster"><div className="eyebrow">Coach</div><h1>Today</h1>
    <p className="subtitle">Copy a coach prompt for one character and paste it into ChatGPT or another chatbot. Kitguide sends nothing itself.</p>
    {problem ? <div className="notice error" role="alert"><p>Couldn't read your profession skills file. The coach prompt isn't shown. Try again.</p>
      <details><summary>Details</summary>{problem}</details><button onClick={onRetry}>Try again</button></div>
      : view === null ? <p role="status">Reading your profession skills file.</p>
      : people.length === 0 ? <div className="empty compact" role="status"><div className="empty-symbol" aria-hidden="true">K</div><h2>{view.found ? 'No characters yet' : 'No profession skills file yet'}</h2>
        <p>{view.found ? 'Your profession skills file lists no characters.' : 'The coach prompt comes from the profession-skills file Waypoint saves in your Waypoint inbox folder.'}</p>
        <button onClick={onRetry}>Check again</button></div>
      : <>{failed.length > 0 ? <div className="notice error" role="alert"><p>Couldn't read your {failed.map(([file]) => file).join(' and your ')}. The coach prompt says Unknown there{hidden ? ', or leaves it out while guild data is off' : ''}. Try again.</p>
          <details><summary>Details</summary>{failed.map(([, reason]) => reason).join(' ')}</details><button onClick={onRetry}>Try again</button></div> : null}
        <label className="field">Character<select value={at} onChange={event => { setChosen(Number(event.target.value)); setCopied(null); }}>
          {people.map((person, index) => <option key={index} value={index}>{person.display_name}</option>)}</select></label>
        {context ? <label className="checkbox"><input type="checkbox" checked={guild} onChange={() => setGuild(on => !on)} />Include guild data</label> : null}
        <textarea readOnly aria-label="Coach prompt" value={prompt} />
        <button className="primary" onClick={onCopy}>Copy coach prompt</button>
        {copied !== null && copied.text === prompt ? <p role="status">{copied.ok ? 'Copied. Paste it into ChatGPT or another chatbot.' : "Couldn't copy the prompt. Select the text above and copy it."}</p> : null}</>}
  </section>;
}

type Reads = { skills: Read<SkillsView>; cooldowns: Read<CooldownsView>; raid: Read<RaidReadinessView>; sharing: Read<GuildSharing> };
const LOADS = { skills: loadSkills, cooldowns: loadCooldowns, raid: loadRaidReadiness, sharing: loadSharing };
const NONE = { view: null, error: '' };

// Loads skills_view, cooldowns_view, raid_readiness_view and guild_sharing_status (never the tick that sends) when it opens,
// when the window regains focus and on Check again or Try again, like the Alt roster. No timer. Each read fills only its
// own slot, so one failing never hides another. The collection is the one the App already loaded.
export default function TodayPage({ packages }: { packages: Packages | null }) {
  const [reads, setReads] = useState<Reads>({ skills: NONE, cooldowns: NONE, raid: NONE, sharing: NONE });
  const alive = useRef(true);
  const load = useCallback(() => (Object.keys(LOADS) as (keyof Reads)[]).forEach(key => void LOADS[key]().then(
    view => { if (alive.current) setReads(old => ({ ...old, [key]: { view, error: '' } })); },
    reason => { if (alive.current) setReads(old => ({ ...old, [key]: { ...old[key], error: reason instanceof Error ? reason.message : String(reason) } })); })), []);
  useEffect(() => {
    alive.current = true;
    load();
    window.addEventListener('focus', load);
    return () => { alive.current = false; window.removeEventListener('focus', load); };
  }, [load]);
  return <TodayView view={reads.skills.view} error={reads.skills.error} onRetry={load}
    context={{ cooldowns: reads.cooldowns, raid: reads.raid, addons: packages, sharing: reads.sharing }} />;
}
