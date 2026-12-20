export type SigninAction = 'coach_signin_status' | 'coach_signin_start' | 'coach_signin_disconnect' | 'coach_signin_manage_usage';
// unknown: the sign-in state couldn't be read, so none is claimed; half: part of a sign-in is still saved, only Disconnect helps.
export type Shown = 'signed_out' | 'signed_in' | 'sign_in_again' | 'unknown' | 'half';
export type Signin = { shown: Shown; note: string; alert: boolean } | null; // null: pending or unavailable, nothing is shown
export type Outcome = { reply: unknown } | { reason: unknown };

// The fixed error texts of the shell's sign-in actions (coach_commands.rs) and the view each leaves; keep: the view before
// the click stays, because the shell changed nothing it shows; recheck: the shell may have removed part of the sign-in before
// it failed, so status is read again (reread). Any other rejection is unavailable, never shown.
export const FIXED = new Map<string, Shown | 'keep' | 'recheck'>([
  ["Couldn't read your ChatGPT sign-in from Windows Credential Manager. Your sign-in state isn't shown. Try again.", 'unknown'],
  ["Couldn't read your ChatGPT sign-in file on this PC. Your sign-in state isn't shown. Try again.", 'unknown'],
  ["Couldn't find Kitguide's data folder. Your ChatGPT sign-in can't be used. Try again.", 'unknown'],
  ["Couldn't finish saving your ChatGPT sign-in on this PC. Part of it is still saved here. Disconnect, then try again.", 'half'],
  ["The ChatGPT sign-in stopped because you disconnected. You aren't signed in. Sign in again if you want to.", 'signed_out'],
  ['A ChatGPT sign-in is already waiting in your browser. Finish it there, or wait a few minutes and try again.', 'keep'],
  ["Couldn't open your browser. ChatGPT wasn't opened. Try again.", 'keep'], ["Couldn't sign in with ChatGPT. You aren't signed in. Try again.", 'keep'],
  ["The ChatGPT sign-in timed out. You aren't signed in. Try again.", 'keep'],
  ["ChatGPT sign-in was cancelled in the browser. You aren't signed in. Try again if you want to sign in.", 'keep'],
  ["Couldn't save your ChatGPT sign-in on this PC. You aren't signed in. Try again.", 'recheck'],
  ["Couldn't remove your ChatGPT sign-in from this PC. It may still be saved here. Try again.", 'recheck'],
]);
const STATES: unknown[] = ['signed_out', 'signed_in', 'sign_in_again'];
const textOf = (reason: unknown) => typeof reason === 'string' ? reason : reason instanceof Error ? reason.message : '';
export const recheck = (outcome: Outcome) => { const text = 'reason' in outcome ? textOf(outcome.reason) : ''; return FIXED.get(text) === 'recheck' ? text : ''; };
// After a recheck error: the fresh status read's state with the error text; if that read fails or isn't trusted, no state.
export function reread(note: string, status: Outcome): Signin {
  return { shown: ('reply' in status && next('coach_signin_status', null, status)?.shown) || 'unknown', note, alert: true };
}

// The view after one action's answer. Pure. A reply is trusted only with one of the three state words; a disconnect says
// Disconnected only when the shell confirmed the revoke, and a failed one (DELETE) never claims it or keeps a stale view.
export function next(action: SigninAction, old: Signin, outcome: Outcome): Signin {
  if ('reason' in outcome) {
    const text = textOf(outcome.reason), kind = FIXED.get(text);
    const shown = kind === 'keep' ? old?.shown : kind === 'recheck' ? 'unknown' : kind;
    return shown ? { shown, note: text, alert: true } : null;
  }
  if (action === 'coach_signin_manage_usage') return old && { ...old, note: '', alert: false };
  const reply = outcome.reply && typeof outcome.reply === 'object' ? outcome.reply as { state?: unknown; revoke_confirmed?: unknown } : {};
  if (!STATES.includes(reply.state)) return null;
  if (action !== 'coach_signin_disconnect') return { shown: reply.state as Shown, note: '', alert: false };
  return reply.state !== 'signed_out' ? null : { shown: 'signed_out', alert: false,
    note: reply.revoke_confirmed === true ? 'Disconnected.' : 'Disconnected on this PC. Kitguide may still be listed in your ChatGPT settings.' };
}
