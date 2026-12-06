// AW-12: "Undo a completed change", "Recover interrupted work" and personal settings answer different
// questions. This decides the Undo dialog's controls; the engine rechecks everything again at apply.
import type { UndoPreview } from './api';

export const undoSettingsNote = 'Undo restores only addon folders and their library records. Saved settings (WTF and SavedVariables) are not changed.';

export const undoRefusedNotice = 'This undo was not completed. Before writing, Kitguide checks that WoW is closed and that the installed folders, dependencies and records still match this review. Recheck this change to see what it would restore now.';

export const undoInterruptedNotice = 'This undo was not completed, and an interrupted addon change is now recorded. Review recovery first: it puts back the addon folders and records from before that change.';

export type UndoControls = {
  /** An interrupted change is recorded: Recover comes first and Undo stays off. */
  recoverFirst: boolean;
  /** The reviewed Undo button, shown only for a current review. */
  showApply: boolean;
  applyDisabled: boolean;
  /** A fresh review of the same change: offered whenever there is no current review and nothing to recover. */
  showRecheck: boolean;
  recheckDisabled: boolean;
  /** Shown after the engine refused the reviewed undo at its apply-time recheck. */
  notice: string | null;
};

export function undoControls({pending, busy, preview, refused}: {
  pending: boolean; busy: boolean; preview: UndoPreview | null; refused: boolean;
}): UndoControls {
  // A refused apply never keeps its old review: only a recheck can produce a new one.
  const current = refused ? null : preview;
  return {
    recoverFirst: pending,
    showApply: !!current,
    applyDisabled: busy || pending,
    // A pending journal routes to Recover whatever the refusal's cause; a re-review cannot succeed first.
    showRecheck: !current && !pending,
    recheckDisabled: busy || pending,
    notice: refused ? (pending ? undoInterruptedNotice : undoRefusedNotice) : null,
  };
}

/**
 * After a refused Undo review or apply: is an interrupted change recorded now? This reads the journal
 * (recovery status) rather than the error kind, because WoW opening between folder writes is refused
 * as `game_open` yet leaves a journal. An unreadable status counts as pending, so Recover reports it.
 */
export async function undoNeedsRecovery(readStatus: () => Promise<{pending: unknown}>): Promise<boolean> {
  try { return !!(await readStatus()).pending; }
  catch { return true; }
}
