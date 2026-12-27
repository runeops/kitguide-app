import { useState } from 'react';
import { MAX_FOLLOW_UPS, type CoachCardState, type CoachTurnResult } from './coachTurnController';
import type { VerifiedCoachReply } from './coachCitations';

export type CoachChatCardProps = {
  state: CoachCardState;
  result: CoachTurnResult | null;
  busy?: boolean;
  canSend?: boolean;
  onSend: () => void;
  onConfirmRepeat: () => void;
  onFollowUp: (question: string) => void;
  onCopyPrompt: () => void;
  onLocalFindings: () => void;
};

const WAITING = 'This card is still waiting for an answer.';
const UNAVAILABLE = "In-app chat isn't available right now. Use Copy prompt to ask ChatGPT yourself with the same pack.";
const ids = (list: readonly string[]) => list.join(', ');
// Own-property reads that never throw: a missing pack, manifest, list or field reads as empty.
const own = (item: unknown, key: string): unknown => {
  try { return typeof item === 'object' && item !== null && Object.prototype.hasOwnProperty.call(item, key) ? (item as Record<string, unknown>)[key] : undefined; } catch { return undefined; }
};
const text = (item: unknown, key: string) => { const value = own(item, key); return typeof value === 'string' ? value : ''; };
const rows = (item: unknown, key: string) => { const value = own(item, key); return Array.isArray(value) ? Array.from(value) : []; };

// Each cited ID found in the turn's manifest.facts, once and in cited order, with its group's source line (first wins).
function citedFacts(cited: readonly string[], turn: unknown) {
  const manifest = own(own(turn, 'pack'), 'manifest'), facts = new Map<string, unknown>(), lines = new Map<string, string>();
  for (const fact of rows(manifest, 'facts')) if (text(fact, 'id') !== '' && !facts.has(text(fact, 'id'))) facts.set(text(fact, 'id'), fact);
  for (const source of rows(manifest, 'sources')) if (text(source, 'group') !== '' && !lines.has(text(source, 'group'))) lines.set(text(source, 'group'), text(source, 'line'));
  return [...new Set(cited)].filter(id => facts.has(id)).map(id => {
    const fact = facts.get(id), group = text(fact, 'group'), line = lines.get(group) ?? '';
    return { id, about: line === '' ? group : `${group} - ${line}`, observed: text(fact, 'observed_at') || 'Unknown' };
  });
}

// The citation summary under an answer (Innovation #3): unknown fact IDs always warn, whatever the badge says. Checked
// citations can be expanded to each cited fact's ID, group, source line and observed_at, read from the turn's manifest.
function citationSummary(citations: VerifiedCoachReply, turn: unknown) {
  const unknown = citations.unknownFactIds;
  if (unknown.length > 0) return <p className="notice" role="status">{`Some cited facts aren't in this pack: ${ids(unknown)}. Check those parts yourself.`}</p>;
  if (citations.badge === 'unverified') return <p className="notice" role="status">Some citations couldn't be checked against this pack. Check the answer yourself.</p>;
  if (citations.badge === 'no_citations') return <p>This answer cites no facts from the pack.</p>;
  const facts = citedFacts(citations.validFactIds, turn);
  return <><p><span className="badge">Citations checked</span> {`Facts cited: ${ids(citations.validFactIds)}`}</p>
    {facts.length > 0 ? <details><summary>Inspect cited facts</summary><ul>{facts.map(fact => <li key={fact.id}>
      <strong>{fact.id}</strong> {fact.about} <small>{`Observed: ${fact.observed}`}</small></li>)}</ul></details> : null}</>;
}

// One coach card on the fallback ladder (Ring 1; Innovations #1-#4). CoachTodayChat mounts it on Today.
// Pure presentational: the caller runs runCoachTurn and passes back the latest state and result. Every action is an
// injected callback; the only local state is the follow-up text. Copying, sending and reading the log are the caller's.
// Nothing here talks to the shell or the network or keeps time. All text (answer, findings, messages, fact IDs) is rendered as React text, never as HTML. The controls follow
// the state prop; result adds what the last action said. A disabled control's handler also sends nothing.
export default function CoachChatCard({ state, result, busy, canSend, onSend, onConfirmRepeat, onFollowUp, onCopyPrompt, onLocalFindings }: CoachChatCardProps) {
  const [question, setQuestion] = useState('');
  const status = result ? result.status : null;
  const waiting = busy === true || status === 'busy', offline = canSend === false, limit = status === 'follow_up_limit_reached';
  const hasTurn = state.turn !== null || result !== null;
  const counted = result ? result.follow_ups_left : MAX_FOLLOW_UPS - state.follow_ups_used;
  const left = Number.isFinite(counted) ? Math.min(MAX_FOLLOW_UPS, Math.max(0, Math.trunc(counted))) : 0;
  const followOff = waiting || offline || limit || left === 0;
  const findings = result ? result.findings : [];
  const answer = result && status === 'answered' && typeof result.answer === 'string' ? result.answer : null;
  const shownMessage = result && result.message !== '' && status !== 'answered' && status !== 'busy' ? result.message : null;
  const failed = status === 'copy_prompt' && result !== null && result.reason !== null;

  const send = () => { if (!waiting && !offline) onSend(); };
  const confirm = () => { if (!waiting) onConfirmRepeat(); };
  const ask = () => {
    const text = question.trim();
    if (followOff || text === '') return;
    onFollowUp(text);
    setQuestion('');
  };

  return <div><h2>Coach</h2>
    {findings.length > 0 ? <ul>{findings.map((finding, index) => <li key={index}>
      <span className="badge">{finding.severity}</span> {finding.summary}
      {finding.fact_ids.length > 0 ? <> <small>{`Facts: ${ids(finding.fact_ids)}`}</small></> : null}</li>)}</ul> : null}
    {answer !== null ? <div>
      <p>{answer.split(/\r?\n/).flatMap((line, index) => index === 0 ? [line] : [<br key={index} />, line])}</p>
      {result && result.citations ? citationSummary(result.citations, state.turn) : null}</div> : null}
    {!state.initial_sent ? <p><button type="button" className="primary" disabled={waiting || offline} onClick={send}>Ask coach</button></p>
      : left > 0 || limit ? <p>
        <label>Follow-up question <input type="text" value={question} disabled={followOff} onChange={event => setQuestion(event.target.value)} /></label>
        <button type="button" disabled={followOff} onClick={ask}>Ask follow-up</button>
        <small>{`${left} of ${MAX_FOLLOW_UPS} follow-ups left`}</small></p> : null}
    {shownMessage !== null ? <p className={failed ? 'notice error' : 'notice'} role={failed ? 'alert' : 'status'}>{shownMessage}</p> : null}
    {offline ? <p className="notice" role="status">{UNAVAILABLE}</p> : null}
    {hasTurn || offline ? <p>
      {status === 'repeat_warning' ? <button type="button" disabled={waiting} onClick={confirm}>Send again anyway</button> : null}
      <button type="button" className={status === 'copy_prompt' || offline ? 'primary' : undefined} onClick={onCopyPrompt}>Copy prompt</button>
      {hasTurn ? <button type="button" onClick={onLocalFindings}>Show local findings</button> : null}</p> : null}
    {waiting ? <p role="status">{status === 'busy' && result && result.message !== '' ? result.message : WAITING}</p> : null}
  </div>;
}
