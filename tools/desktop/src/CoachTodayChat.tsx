import { useEffect, useState } from 'react';
import CoachChatCard from './CoachChatCard.tsx';
import { createCoachCard, runCoachTurn, type CoachAction, type CoachCardState, type CoachTurnResult } from './coachTurnController';
import { sharedEntryFromTurn, type PreparedTurn } from './coachPack';
import type { SharedEntry } from './sharedLog.ts';

type Props = { turn: PreparedTurn; copy?: (text: string) => Promise<unknown>; record?: (entry: SharedEntry) => Promise<unknown>; resetKey?: readonly unknown[] };
type Held = { gen: number; card: CoachCardState; result: CoachTurnResult | null; note: keyof typeof NOTES | null };
const NOTES = { failed: "Couldn't copy the prompt. Select the text above and copy it.", unrecorded: "Copied, but Kitguide couldn't record it in What Kitguide shared." };
const none = () => undefined, NO_KEY: readonly unknown[] = [];
// One chain for every Copy on Today, the page's Copy coach prompt and the card's Copy prompt, at module scope so it outlives a
// remount: each click takes its slot when clicked, before its copy settles, and its after (the record) runs only once every
// earlier click's copy and after have settled and its own copy has succeeded, so What Kitguide shared keeps click order.
let copies: Promise<unknown> = Promise.resolve();
export function inCopyOrder(wrote: Promise<unknown>, after: () => unknown) { copies = copies.then(() => wrote).then(after, none); }

// The Coach chat card on Today for the shown turn (Ring 1). In-app send stays closed (canSend false): the shared log must
// accept an in-app route before anything is sent, so the send handlers do nothing and no transport is passed to the ladder.
// One card per turn: the card resets when the turn's pack but built_at (the render time) changes, so pack_id (the hash of
// copy_text) and what copy_text leaves out (the local findings, the manifest) both count, or when any part of resetKey changes
// by identity: Today passes its reads (each read, a focus reread too, is a new object even with the same facts) and its choices
// (character index, guild on or off), so a reread or another row starts a fresh card even with identical facts, while a
// re-render for a notice or a log update keeps it. A reset moves the generation, so a result that settles for an older
// generation or after unmount is dropped. Copy prompt copies the turn's own copy_text and, only after the copy succeeds,
// records the entry of the turn it captured through the page's record, in the page's click order (inCopyOrder); only the
// latest click's failure shows (copy sequence). All text is React text.
export default function CoachTodayChat({ turn, copy, record, resetKey = NO_KEY }: Props) {
  const [live] = useState({ id: '', reads: NO_KEY, gen: 0, on: true, copy: 0 });
  const [held, setHeld] = useState<Held | null>(null);
  const key = JSON.stringify({ ...turn.pack, built_at: null });
  if (live.id !== key || live.reads.length !== resetKey.length || resetKey.some((part, i) => part !== live.reads[i])) {
    live.id = key; live.reads = resetKey; live.gen += 1; live.copy += 1; }
  const gen = live.gen, fresh = (): Held => ({ gen, card: createCoachCard(turn), result: null, note: null });
  const now = held !== null && held.gen === gen ? held : fresh();
  useEffect(() => { live.on = true; return () => { live.on = false; }; }, [live]);
  const put = (patch: Partial<Held>) => { if (live.on && live.gen === gen) setHeld(old => ({ ...(old !== null && old.gen === gen ? old : fresh()), ...patch })); };
  const run = (action: CoachAction) => void runCoachTurn(now.card, action).then(result => put({ card: result.state, result }));
  const write = copy ?? ((text: string) => navigator.clipboard.writeText(text));
  // A missing copy API throws inside the executor, so it fails like a rejection; a record that fails is noted, never retried.
  const onCopyPrompt = () => { const made = turn, seq = ++live.copy, latest = (note: Held['note']) => { if (seq === live.copy) put({ note }); };
    put({ note: null }); run({ kind: 'copy_prompt' });
    const wrote = new Promise(resolve => resolve(write(made.copy_text))); wrote.then(none, () => latest('failed'));
    inCopyOrder(wrote, () => record?.(sharedEntryFromTurn(made)).catch(() => latest('unrecorded'))); };
  return <><CoachChatCard state={now.card} result={now.result} canSend={false} onSend={none} onConfirmRepeat={none} onFollowUp={none}
    onCopyPrompt={onCopyPrompt} onLocalFindings={() => run({ kind: 'local_findings' })} />
    {now.note !== null ? <p className="notice" role="status">{NOTES[now.note]}</p> : null}</>;
}
