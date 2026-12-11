import { useCallback, useEffect, useRef, useState } from 'react';
import { loadSkills } from './skills';
import type { SkillsView } from './skills';
import { coachPrompt } from './coachPrompt';

type TodayProps = { view: SkillsView | null; error: string; onRetry: () => void; now?: number; copy?: (text: string) => Promise<unknown> };

// Today: one character's coach prompt, read-only, from the profession skills file. The shown text is the preview and the
// Copy click is the only thing that leaves the page: nothing is copied, sent or saved on open, focus, a change or a retry.
// The chosen character is an index in file order (the first by default); the copy result keeps the text it copied, so it
// only shows while that same prompt is on screen.
export function TodayView({ view, error, onRetry, now = Date.now(), copy }: TodayProps) {
  const [chosen, setChosen] = useState(0);
  const [copied, setCopied] = useState<{ text: string; ok: boolean } | null>(null);
  const problem = error || view?.error || '';
  const people = view?.characters ?? [];
  const at = chosen < people.length ? chosen : 0;
  const prompt = view !== null && people.length > 0 ? coachPrompt(view, people[at], now) : '';
  const write = copy ?? ((text: string) => navigator.clipboard.writeText(text));
  // A missing copy API throws inside the executor, so it becomes the failure text like a rejection, never a thrown error.
  const onCopy = () => void new Promise(resolve => resolve(write(prompt))).then(() => setCopied({ text: prompt, ok: true }), () => setCopied({ text: prompt, ok: false }));
  return <section className="today roster"><div className="eyebrow">Coach</div><h1>Today</h1>
    <p className="subtitle">Copy a coach prompt for one character and paste it into ChatGPT or another chatbot. Kitguide sends nothing itself.</p>
    {problem ? <div className="notice error" role="alert"><p>Couldn't read your profession skills file. The coach prompt isn't shown. Try again.</p>
      <details><summary>Details</summary>{problem}</details><button onClick={onRetry}>Try again</button></div>
      : view === null ? <p role="status">Reading your profession skills file.</p>
      : people.length === 0 ? <div className="empty compact" role="status"><div className="empty-symbol" aria-hidden="true">K</div><h2>{view.found ? 'No characters yet' : 'No profession skills file yet'}</h2>
        <p>{view.found ? 'Your profession skills file lists no characters.' : 'The coach prompt comes from the profession-skills file Waypoint saves in your Waypoint inbox folder.'}</p>
        <button onClick={onRetry}>Check again</button></div>
      : <><label className="field">Character<select value={at} onChange={event => { setChosen(Number(event.target.value)); setCopied(null); }}>
          {people.map((person, index) => <option key={index} value={index}>{person.display_name}</option>)}</select></label>
        <textarea readOnly aria-label="Coach prompt" value={prompt} />
        <button className="primary" onClick={onCopy}>Copy coach prompt</button>
        {copied !== null && copied.text === prompt ? <p role="status">{copied.ok ? 'Copied. Paste it into ChatGPT or another chatbot.' : "Couldn't copy the prompt. Select the text above and copy it."}</p> : null}</>}
  </section>;
}

// Loads skills_view when it opens, when the window regains focus and on Check again or Try again, like the Alt roster. No timer.
export default function TodayPage() {
  const [state, setState] = useState<{ view: SkillsView | null; error: string }>({ view: null, error: '' });
  const alive = useRef(true);
  const load = useCallback(() => void loadSkills().then(view => { if (alive.current) setState({ view, error: '' }); },
    reason => { if (alive.current) setState(old => ({ ...old, error: reason instanceof Error ? reason.message : String(reason) })); }), []);
  useEffect(() => {
    alive.current = true;
    load();
    window.addEventListener('focus', load);
    return () => { alive.current = false; window.removeEventListener('focus', load); };
  }, [load]);
  return <TodayView view={state.view} error={state.error} onRetry={load} />;
}
