import { useEffect, useRef, useState } from 'react';
import { request } from './api';
import { next, recheck, reread, type Outcome, type Signin, type SigninAction } from './coachSignin.ts';

const send = (action: SigninAction) => request(action).then((reply): Outcome => ({ reply }), (reason): Outcome => ({ reason }));
const PRIVACY = 'Kitguide opens ChatGPT in your browser to sign in. It keeps only what it needs to stay signed in, in Windows Credential Manager on this PC. Nothing is sent to ChatGPT until you use the coach.';

// "ChatGPT sign-in" on Today (D-031, D-032). D-036: opening reads only coach_signin_status, which the shell answers without
// network or writes; nothing signs in, opens a browser or writes until a click. Pending or unavailable (not Windows, an older
// shell, any answer it can't trust) shows nothing, so Today is unchanged. One action at a time: the buttons are disabled and a
// click while one is in flight sends nothing. A result after unmount or after a newer run is dropped; each mount sets alive
// again, so a StrictMode remount keeps its own read. A DELETE or SAVE error re-reads status inside the same action.
// onStatus (optional) hears whether the shown status is signed_in each time it changes; Today opens in-app send on it.
export default function CoachSignin({ onStatus }: { onStatus?: (signedIn: boolean) => void } = {}) {
  const [view, setView] = useState<Signin>(null);
  const [busy, setBusy] = useState<SigninAction | ''>('');
  const guard = useRef({ alive: false, run: 0, busy: false });
  const run = (action: SigninAction) => { const g = guard.current; if (g.busy) return;
    const mine = ++g.run; g.busy = true; setBusy(action);
    void send(action).then(async outcome => { const note = recheck(outcome), status = note ? await send('coach_signin_status') : null;
      if (!g.alive || mine !== g.run) return; g.busy = false; setBusy(''); setView(old => status ? reread(note, status) : next(action, old, outcome)); }); };
  useEffect(() => { const g = guard.current; g.alive = true; g.busy = false; run('coach_signin_status'); return () => { g.alive = false; }; }, []);
  useEffect(() => { onStatus?.(view?.shown === 'signed_in'); }, [view, onStatus]);
  if (view === null) return null;
  const { shown, note, alert } = view;
  const button = (label: string, action: SigninAction, className?: string) => <button className={className} disabled={busy !== ''} onClick={() => run(action)}>{label}</button>;
  return <div><h2>ChatGPT sign-in</h2>
    {shown === 'signed_in' ? <p><span className="badge">Using ChatGPT plan</span> {button('Manage usage', 'coach_signin_manage_usage', 'text-button')}</p>
      : shown === 'signed_out' ? <p className="notice">{PRIVACY}</p>
      : shown === 'sign_in_again' ? <p>Your saved ChatGPT sign-in on this PC is incomplete. Sign in again, or disconnect.</p> : null}
    {shown === 'signed_out' || shown === 'sign_in_again' ? button('Sign in with ChatGPT', 'coach_signin_start', 'primary') : null}
    {shown === 'unknown' ? button('Check again', 'coach_signin_status') : shown !== 'signed_out' ? button('Disconnect', 'coach_signin_disconnect') : null}
    {busy === 'coach_signin_start' ? <p role="status">Finish signing in in your browser.</p> : null}
    {note ? <p className={alert ? 'notice error' : 'notice'} role={alert ? 'alert' : 'status'}>{note}</p> : null}
  </div>;
}
