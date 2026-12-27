import { useEffect, useState } from 'react';
import CoachChatCard from './CoachChatCard.tsx';
import { createCoachCard, runCoachTurn, type CoachAction, type CoachCardState, type CoachTurnResult } from './coachTurnController';
import { sharedEntryFromTurn, type PreparedTurn } from './coachPack';
import type { SharedEntry } from './sharedLog.ts';

type Props = { turn: PreparedTurn; copy?: (text: string) => Promise<unknown>; record?: (entry: SharedEntry) => Promise<unknown> };
type Held = { gen: number; card: CoachCardState; result: CoachTurnResult | null; note: keyof typeof NOTES | null };
const NOTES = { failed: "Couldn't copy the prompt. Select the text above and copy it.", unrecorded: "Copied, but Kitguide couldn't record it in What Kitguide shared." };
const none = () => undefined;

// The Coach chat card on Today for the shown turn (Ring 1). In-app send stays closed (canSend false): the shared log must
// accept an in-app route before anything is sent, so the send handlers do nothing and no transport is passed to the ladder.
// One card per turn: a new pack_id (the hash of copy_text) moves the generation, so a character, guild or read change starts
// a fresh card, and a result that settles for an older generation or after unmount is dropped. A re-render with the same pack
// keeps the card. Copy prompt copies the turn's own copy_text and, only after the copy succeeds, records the entry of the
// turn it captured through the page's record, as the page's Copy button does. All text is React text.
export default function CoachTodayChat({ turn, copy, record }: Props) {
  const [live] = useState({ id: '', gen: 0, on: true });
  const [held, setHeld] = useState<Held | null>(null);
  if (live.id !== turn.pack.pack_id) { live.id = turn.pack.pack_id; live.gen += 1; }
  const gen = live.gen, fresh = (): Held => ({ gen, card: createCoachCard(turn), result: null, note: null });
  const now = held !== null && held.gen === gen ? held : fresh();
  useEffect(() => { live.on = true; return () => { live.on = false; }; }, [live]);
  const put = (patch: Partial<Held>) => { if (live.on && live.gen === gen) setHeld(old => ({ ...(old !== null && old.gen === gen ? old : fresh()), ...patch })); };
  const run = (action: CoachAction) => void runCoachTurn(now.card, action).then(result => put({ card: result.state, result }));
  const write = copy ?? ((text: string) => navigator.clipboard.writeText(text));
  // A missing copy API throws inside the executor, so it fails like a rejection; a record that fails is noted, never retried.
  const onCopyPrompt = () => { const made = turn; put({ note: null }); run({ kind: 'copy_prompt' });
    void new Promise(resolve => resolve(write(made.copy_text))).then(() => true, () => { put({ note: 'failed' }); return false; })
      .then(copied => copied ? record?.(sharedEntryFromTurn(made)) : undefined).catch(() => put({ note: 'unrecorded' })); };
  return <><CoachChatCard state={now.card} result={now.result} canSend={false} onSend={none} onConfirmRepeat={none} onFollowUp={none}
    onCopyPrompt={onCopyPrompt} onLocalFindings={() => run({ kind: 'local_findings' })} />
    {now.note !== null ? <p className="notice" role="status">{NOTES[now.note]}</p> : null}</>;
}
