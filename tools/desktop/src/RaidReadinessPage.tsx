import { useCallback, useEffect, useRef, useState } from 'react';
import { cooldownLines, formatCt, loadCooldowns } from './cooldowns';
import type { CooldownsView } from './cooldowns';
import { durabilityPercent, loadRaidReadiness, notChecked, uncheckedCount, uncheckedText, warningSentence, warnings } from './raidReadiness';
import type { RaidCharacter, RaidReadinessView } from './raidReadiness';

export type PageState = { view: RaidReadinessView | null; cooldowns: CooldownsView | null; error: string; cooldownsError: string };
const EMPTY: PageState = { view: null, cooldowns: null, error: '', cooldownsError: '' };
const saved = (at: string | null) => (at === null ? 'Saved: Unknown.' : `Saved ${at}`);
const why = (reason: unknown) => (reason instanceof Error ? reason.message : String(reason));

// One character, everything as saved. Durability and bags are plain numbers: no bar, colour or status. Polestar's
// list is its saved to-do list, unverified: its keys and stops are shown as saved text, in saved order, and nothing
// is counted or worked out from them. Cooldowns come from the cooldowns file, joined by display_name.
function Character({ person, cooldowns, nowSeconds }: { person: RaidCharacter; cooldowns: CooldownsView | null; nowSeconds: number }) {
  const { durability_min: durability, bags, attune_guide_steps_raw: todo, instance_runs: runs } = person;
  const lines = cooldownLines((cooldowns?.rows ?? []).filter(row => row.character === person.display_name), nowSeconds);
  const warned = warnings([person])[0]; // words beside the value they are about; a clean card is unchanged
  return <article className="panel" aria-label={`Raid readiness of ${person.display_name}`}>
    <h2>{person.display_name}</h2>
    <p>{durability === null ? 'Durability: Unknown.' : `Lowest durability: ${durabilityPercent(durability.fraction)}% (lowest equipped slot)`}
      {durability !== null && <small className="subtitle"> {saved(durability.scanned_at)}</small>}
      {warned !== undefined && warned.durability !== null && <strong> Low durability: repair before you go.</strong>}</p>
    <p>{bags === null ? 'Bags: Unknown.' : `Bags: ${bags.free}/${bags.total} free`}
      {bags !== null && <small className="subtitle"> {saved(bags.scanned_at)}</small>}
      {warned !== undefined && warned.bagsFree !== null && <strong> Low bag space: make room before you go.</strong>}</p>
    <section className="raid-todo" aria-label="Polestar to-do">
      <h3>Polestar to-do, unverified</h3>
      {todo === null ? <p>Unknown.</p> : <><ul>{todo.entries.map(entry =>
        <li key={entry.attunement}><code>{entry.attunement}</code> <span>{entry.stops.join(', ')}</span></li>)}</ul>
        <p className="subtitle">{saved(todo.scanned_at)}</p></>}
    </section>
    <h3>Instance runs</h3>
    {runs === null ? <p>Unknown.</p> : <><table className="cooldown-table"><thead><tr><th scope="col">Run</th>
      <th scope="col">Entered</th><th scope="col">Left</th><th scope="col">Level</th><th scope="col">XP</th></tr></thead>
      <tbody>{runs.runs.map((run, index) => <tr key={`${index}|${run.name}`}><td>{run.name}</td><td>{formatCt(run.entered)}</td>
        <td>{run.left === null ? 'still in' : formatCt(run.left)}</td><td>{run.level ?? ''}</td><td>{run.xp ?? ''}</td></tr>)}</tbody></table>
      <p className="subtitle">{saved(runs.scanned_at)}</p></>}
    <h3>Cooldowns</h3>
    {lines.length === 0 ? <p>No cooldowns listed.</p> : <table className="cooldown-table"><thead><tr><th scope="col">Cooldown</th>
      <th scope="col">Ready at</th></tr></thead><tbody>{lines.map(line =>
        <tr key={line.key} className={line.ready ? 'ready' : ''}><td>{line.name}</td><td>{line.readyAt}</td></tr>)}</tbody></table>}
  </article>;
}

// Read-only page. It starts nothing in the game and writes nothing; the files are read by the engine.
export function RaidReadinessList({ state, nowSeconds, onRetry }: { state: PageState; nowSeconds: number; onRetry?: () => void }) {
  const problem = state.error || state.view?.error || '';
  const cooldownProblem = state.cooldownsError || state.cooldowns?.error || '';
  // A failed or refused read shows only its banner: cards or cooldown rows from an earlier read are not shown under it.
  const people = problem ? [] : state.view?.characters ?? [], cooldowns = cooldownProblem ? null : state.cooldowns;
  const alerts = warnings(people), unchecked = notChecked(people), count = uncheckedText(uncheckedCount(people));
  return <section><div className="eyebrow">RAID READINESS</div><h1>Raid readiness</h1>
    <p className="subtitle">Read from your saved character data. Kitguide only reads it and never acts in the game.</p>
    {problem && <div className="notice error" role="alert">{problem}</div>}
    {cooldownProblem && <div className="notice error" role="alert">{cooldownProblem}</div>}
    {(alerts.length > 0 || count !== null) && <div className="notice" role="status" tabIndex={0}><div>
      {alerts.length > 0 && <p>Check these characters before the raid.</p>}
      {alerts.map((alert, index) => <p key={`${index}|${alert.display_name}`}>{warningSentence(alert)}</p>)}
      {count !== null && <><p>{count}</p><p>Some durability or bag values are Unknown. The note under the last card names the characters.</p></>}</div></div>}
    {people.length === 0
      ? (problem ? null : state.view === null ? <p role="status">Reading your raid readiness file.</p>
      : state.view.found ? <p role="status">No raid readiness is listed in this file.</p>
      : <div className="empty compact" role="status"><div className="empty-symbol" aria-hidden="true">K</div><h2>No raid readiness yet</h2><p>Kitguide has no saved raid readiness data for your characters on this PC yet.</p><button onClick={onRetry}>Check again</button></div>)
      : people.map((person, index) => <Character key={`${index}|${person.display_name}`} person={person} cooldowns={cooldowns} nowSeconds={nowSeconds} />)}
    {unchecked !== null && <p>{unchecked}</p>}
  </section>;
}

// Both views load on their own, so a failure of one never hides the other.
export function loadPage(show: (patch: Partial<PageState>) => void) {
  return Promise.all([
    loadRaidReadiness().then(view => show({ view, error: '' }), reason => show({ error: `Raid readiness could not be read: ${why(reason)}` })),
    loadCooldowns().then(cooldowns => show({ cooldowns, cooldownsError: '' }),
      reason => show({ cooldownsError: `Profession cooldowns could not be read: ${why(reason)}` }))]);
}

// Loads when it opens and when the window regains focus, like the Professions sections. It adds no timer: the cooldown
// clock is read when it renders. Nothing here acts on the game.
export default function RaidReadinessPage() {
  const [state, setState] = useState<PageState>(EMPTY);
  const alive = useRef(true);
  const load = useCallback(() => void loadPage(patch => { if (alive.current) setState(old => ({ ...old, ...patch })); }), []);
  useEffect(() => {
    alive.current = true;
    load();
    window.addEventListener('focus', load);
    return () => { alive.current = false; window.removeEventListener('focus', load); };
  }, [load]);
  return <RaidReadinessList state={state} nowSeconds={Math.floor(Date.now() / 1000)} onRetry={load} />;
}
