import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import { loadSkills } from './skills';
import type { SkillsView } from './skills';
import { loadCooldowns } from './cooldowns';
import type { CooldownsView } from './cooldowns';
import { loadRaidReadiness } from './raidReadiness';
import type { RaidReadinessView } from './raidReadiness';
import { loadSharing } from './GuildSharingStatus';
import type { GuildSharing } from './GuildSharingStatus';
import { sharedEntryFromTurn } from './coachPack';
import { prepareDiagnosedTodayTurn } from './coachPreDiagnosis';
import { failedReads, type CoachContext, type Packages, type Read } from './coachContext';
import { appendShared, loadSharedLog, type SharedEntry, type SharedView } from './sharedLog.ts';
import SharedLog from './SharedLog.tsx';
import CoachSignin from './CoachSignin.tsx';
import CoachTodayChat, { inCopyOrder } from './CoachTodayChat.tsx';

type TodayProps = { view: SkillsView | null; error: string; onRetry: () => void; now?: number; copy?: (text: string) => Promise<unknown>;
  context?: Omit<CoachContext, 'guild'>; log?: Read<SharedView>; record?: (entry: SharedEntry) => Promise<unknown>; signedIn?: boolean; signin?: ReactNode };

// Today: one character's coach prompt, read-only, from the profession skills file. The shown text is the preview and the
// Copy click (and, signed in, the card's Ask coach) is all that leaves the page: nothing is copied, sent or saved on open, focus, a change or a retry.
// The chosen character is an index in file order (the first by default); the copy result keeps the text it copied, so it
// only shows while that same prompt is on screen. With a context, "Include guild data" (on by default, kept only while the
// page is open) adds or leaves out the Guild section. The banner lists failedReads, the classifier the prompt sections use,
// so a read is listed exactly when its section says it couldn't be read; the prompt and Copy stay usable.
// One PreparedTurn per render: the box shows its copy_text, Copy writes it, and only a successful copy is recorded, as the
// entry of the turn the click captured (from its manifest, never read back out of the text); a failed record keeps Copied and adds a notice.
// The turn is the diagnosed one: its local findings (pack.pre_diagnosis, never in copy_text) show read-only, as plain text, below Copy.
// The Coach chat card for the same turn follows them; its in-app send opens only while signedIn (the ChatGPT block reports it). Its resetKey is this
// render's reads and choices, so a new read or another character resets it and a notice or log re-render does not.
// Module scope, not state: leaving Today and coming back remounts the page, yet clicks on both sides share one counter and
// one copy chain (inCopyOrder, which the card's Copy prompt joins too), so records keep click order. reread is the open page's log read, run after each record settles.
const order = { click: 0, records: Promise.resolve() as Promise<unknown>, reread: () => {} };
export function TodayView({ view, error, onRetry, now = Date.now(), copy, context, log, record, signedIn = false, signin }: TodayProps) {
  const [chosen, setChosen] = useState(0);
  const [copied, setCopied] = useState<{ text: string; ok: boolean } | null>(null);
  const [guild, setGuild] = useState(true);
  const [unrecorded, setUnrecorded] = useState(false);
  const full = context && { ...context, guild };
  const failed = full ? failedReads(full) : [];
  const problem = error || view?.error || '';
  const people = view?.characters ?? [];
  const at = chosen < people.length ? chosen : 0;
  const turn = view !== null && people.length > 0 ? prepareDiagnosedTodayTurn(view, people[at], now, full) : null;
  const prompt = turn ? turn.copy_text : '';
  const write = copy ?? ((text: string) => navigator.clipboard.writeText(text));
  // A missing copy API throws inside the executor, so it becomes the failure text like a rejection, never a thrown error.
  // Each click takes its record slot before its copy settles, so records keep click order; only the latest click's failure shows.
  const onCopy = () => { const click = ++order.click, text = prompt, made = turn; setUnrecorded(false);
    const wrote = new Promise(resolve => resolve(write(text))); wrote.then(() => setCopied({ text, ok: true }), () => setCopied({ text, ok: false }));
    inCopyOrder(wrote, () => made && record?.(sharedEntryFromTurn(made)).catch(() => { if (click === order.click) setUnrecorded(true); })); };
  return <section className="today roster"><div className="eyebrow">Coach</div><h1>Today</h1>
    <p className="subtitle">{signedIn ? 'Ask your coach in the app with your ChatGPT sign-in, or copy the prompt to paste into another chatbot. Nothing is sent until you ask.'
      : 'Copy a coach prompt for one character and paste it into ChatGPT or another chatbot. Kitguide sends nothing itself.'}</p>
    {problem ? <div className="notice error" role="alert"><p>Couldn't read your profession skills file. The coach prompt isn't shown. Try again.</p>
      <details><summary>Details</summary>{problem}</details><button onClick={onRetry}>Try again</button></div>
      : view === null ? <p role="status">Reading your profession skills file.</p>
      : people.length === 0 ? <div className="empty compact" role="status"><div className="empty-symbol" aria-hidden="true">K</div><h2>{view.found ? 'No characters yet' : 'No character data yet'}</h2>
        <p>{view.found ? 'Your profession skills file lists no characters.' : 'Kitguide has no saved data for your characters on this PC yet, so there is no coach prompt to copy.'}</p>
        <button onClick={onRetry}>Check again</button></div>
      : <>{failed.length > 0 ? <div className="notice error" role="alert"><p>Couldn't read your {failed.map(read => read.what).join(' and your ')}. Those sections say Unknown in the prompt (or are
          omitted when the 16 KB limit is reached{!guild && failed.some(read => read.what === 'guild sharing status') ? ', or while guild data is off' : ''}). Try again.</p>
          <details><summary>Details</summary>{failed.map(read => read.reason).join(' ')}</details><button onClick={onRetry}>Try again</button></div> : null}
        <label className="field">Character<select value={at} onChange={event => { setChosen(Number(event.target.value)); setCopied(null); }}>
          {people.map((person, index) => <option key={index} value={index}>{person.display_name}</option>)}</select></label>
        {context ? <label className="checkbox"><input type="checkbox" checked={guild} onChange={() => setGuild(on => !on)} />Include guild data</label> : null}
        <textarea readOnly aria-label="Coach prompt" value={prompt} />
        <button className="primary" onClick={onCopy}>Copy coach prompt</button>
        {copied !== null && copied.text === prompt ? <p role="status">{copied.ok ? 'Copied. Paste it into ChatGPT or another chatbot.' : "Couldn't copy the prompt. Select the text above and copy it."}</p> : null}
        {unrecorded ? <p className="notice" role="status">Copied, but Kitguide couldn't record it in What Kitguide shared.</p> : null}
        {turn && turn.pack.pre_diagnosis.length > 0 ? <section aria-labelledby="today-findings"><h2 id="today-findings">Local findings</h2><ul>
          {turn.pack.pre_diagnosis.map(item => <li key={item.id}>{`${item.severity === 'warn' ? 'Warning' : 'Note'}: ${item.summary} ${item.fact_ids.map(id => `[${id}]`).join(' ')}`}</li>)}
        </ul></section> : null}
        {turn ? <CoachTodayChat turn={turn} copy={copy} record={record} canSend={signedIn}
          resetKey={[view, at, guild, context?.cooldowns, context?.raid, context?.addons, context?.sharing]} /> : null}</>}
    {signin}
    {log ? <SharedLog read={log} /> : null}
  </section>;
}

type Reads = { skills: Read<SkillsView>; cooldowns: Read<CooldownsView>; raid: Read<RaidReadinessView>; sharing: Read<GuildSharing> };
const LOADS = { skills: loadSkills, cooldowns: loadCooldowns, raid: loadRaidReadiness, sharing: loadSharing };
const NONE = { view: null, error: null };
// A rejection with an empty message still fails: '' would read as no error, leave Today on its loading line or keep an old prompt.
const why = (reason: unknown) => (reason instanceof Error ? reason.message : String(reason)) || 'No details were given.';

// Loads skills_view, cooldowns_view, raid_readiness_view and guild_sharing_status (never the tick that sends) when it opens,
// when the window regains focus and on Check again or Try again, like the Alt roster. No timer. Each read fills only its
// own slot, so one failing never hides another. The collection is the one the App already loaded.
// What Kitguide shared is read with them (a failure drops the old list) and after each record; records chain in click order, even across a remount.
export default function TodayPage({ packages }: { packages: Packages | null }) {
  const [reads, setReads] = useState<Reads>({ skills: NONE, cooldowns: NONE, raid: NONE, sharing: NONE });
  const [log, setLog] = useState<Read<SharedView>>(NONE);
  const [queue] = useState({ read: 0 });
  const [signedIn, setSignedIn] = useState(false);
  const alive = useRef(true);
  const readLog = useCallback(() => { const n = ++queue.read, latest = () => alive.current && n === queue.read; // a late older read never wins
    void loadSharedLog().then(view => { if (latest()) setLog({ view, error: null }); }, reason => { if (latest()) setLog({ view: null, error: why(reason) }); }); }, [queue]);
  const load = useCallback(() => { (Object.keys(LOADS) as (keyof Reads)[]).forEach(key => void LOADS[key]().then(
    view => { if (alive.current) setReads(old => ({ ...old, [key]: { view, error: null } })); },
    reason => { if (alive.current) setReads(old => ({ ...old, [key]: { ...old[key], error: why(reason) } })); })); readLog(); }, [readLog]);
  const record = (entry: SharedEntry) => {
    const sent = order.records.then(() => appendShared(entry)); order.records = sent.then(() => order.reread(), () => order.reread()); return sent; };
  useEffect(() => {
    alive.current = true; order.reread = readLog;
    load();
    window.addEventListener('focus', load);
    return () => { alive.current = false; window.removeEventListener('focus', load); };
  }, [load]);
  return <TodayView view={reads.skills.view} error={reads.skills.error ?? ''} onRetry={load} log={log} record={record} signedIn={signedIn} signin={<CoachSignin onStatus={setSignedIn} />}
    context={{ cooldowns: reads.cooldowns, raid: reads.raid, addons: packages, sharing: reads.sharing }} />;
}
