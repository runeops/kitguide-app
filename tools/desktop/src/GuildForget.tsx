import { useEffect, useRef, useState } from 'react';
import { request } from './api';
import { CLEAR, FORGET, START, settle, view, type Forget, type ForgetAction, type Outcome } from './guildForget.ts';

// Only a Confirm button runs a write, so confirm: true is never sent by the click that opens a confirmation.
const send = (action: ForgetAction) => (action === 'guild_forget_status' ? request(action) : request(action, { confirm: true }))
  .then((reply): Outcome => ({ reply }), (reason): Outcome => ({ reason }));

// "Leave and forget me" at the bottom of the Guild tab, after Guild consent (Ring 0 slice 11b; D-025, D-027, D-034). Opening reads
// only guild_forget_status (local: nothing sent or written); an untrusted status shows nothing. What shows is view() (table 4.2);
// after a write the status is settle()'s (table 4.3), never the earlier one, and with none Check again reads the local status again.
// Leave, Retry and Clear this PC only each open a confirmation first. One action at a time, as in GuildConsent: buttons are
// disabled, a click in flight sends nothing, and a result after unmount or a newer run is dropped.
export default function GuildForget() {
  const [s, set] = useState<Forget>(START);
  const guard = useRef({ alive: false, run: 0, busy: false });
  const run = (action: ForgetAction) => { const g = guard.current; if (g.busy) return;
    const mine = ++g.run, live = () => g.alive && mine === g.run; g.busy = true; set(old => ({ ...old, busy: true }));
    void send(action).then(async outcome => { const reread = action !== 'guild_forget_status' && live() ? await send('guild_forget_status') : null;
      if (!live()) return; g.busy = false; set(old => settle(old, action, outcome, reread)); }); };
  useEffect(() => { const g = guard.current; g.alive = true; g.busy = false; run('guild_forget_status'); return () => { g.alive = false; }; }, []);
  if (!s.status && !s.note) return null;
  const { note, busy, ask } = s, v = view(s.status, s.receipt, s.clear), flip = (next: Forget['ask']) => set(old => ({ ...old, ask: next }));
  const button = (label: string, onClick: () => void, className?: string) => <button className={className} disabled={busy} onClick={onClick}>{label}</button>;
  const confirm = (label: string, action: ForgetAction) => <div className="actions">{button(label, () => run(action), 'primary')}{button('Cancel', () => flip(null), 'text-button')}</div>;
  return <article className="panel" aria-labelledby="guild-forget-heading"><h2 id="guild-forget-heading">Leave and forget me</h2>
    {v.head ? <p>{v.head}</p> : null}
    {v.pending ? <p className={v.pending.alert ? 'notice error' : undefined} role={v.pending.alert ? 'alert' : undefined}>{v.pending.text}</p> : null}
    {v.receipt ? <p>Receipt {v.receipt.receipt_id} from <time dateTime={new Date(v.receipt.at).toISOString()}>{new Date(v.receipt.at).toLocaleString()}</time></p> : null}
    {ask === 'forget' ? <><p>{FORGET.lead}</p><ul>{FORGET.items.map(item => <li key={item}>{item}</li>)}</ul><p>{FORGET.discord}</p><p>{FORGET.backup}</p>
      {confirm('Confirm leave and forget me', 'guild_forget')}</>
      : ask === 'clear' ? <><p>{CLEAR}</p>{confirm('Confirm clear this PC only', 'guild_forget_clear_local')}</>
      : v.leave || v.retry || v.clear || v.again ? <div className="actions">{v.leave ? button('Leave and forget me', () => flip('forget')) : null}
        {v.retry ? button('Retry leave and forget me', () => flip('forget')) : null}{v.clear ? button('Clear this PC only', () => flip('clear'), 'text-button') : null}
        {v.again ? button('Check again', () => run('guild_forget_status')) : null}</div> : null}
    {note ? <p className={note.alert ? 'notice error' : 'notice'} role={note.alert ? 'alert' : 'status'}>{note.text}</p> : null}
  </article>;
}
