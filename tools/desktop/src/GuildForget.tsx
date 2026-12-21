import { useEffect, useRef, useState } from 'react';
import { request } from './api';
import { CLEAR, FORGET, LINE, START, settle, type Forget, type ForgetAction, type Outcome } from './guildForget.ts';

// Only a Confirm button runs a write, so confirm: true is never sent by the click that opens a confirmation.
const send = (action: ForgetAction) => (action === 'guild_forget_status' ? request(action) : request(action, { confirm: true }))
  .then((reply): Outcome => ({ reply }), (reason): Outcome => ({ reason }));

// "Leave and forget me" at the bottom of the Guild tab, after Guild consent (Ring 0 slice 11b; D-025, D-027, D-034). Opening reads
// only guild_forget_status (local: nothing sent or written); an untrusted status shows nothing. Leave, Retry and Clear this PC only
// each open a confirmation first. Retry shows only while this PC is paired (ask-ctfixd). A receipt comes from the saved status,
// so it stays across a reopen until the next pairing or forget. Unpaired, a corrupt or unreachable key is said, never hidden.
// One action at a time, as in GuildConsent: buttons are disabled, a click in flight sends nothing, and a result after unmount or
// a newer run is dropped.
export default function GuildForget() {
  const [s, set] = useState<Forget>(START);
  const guard = useRef({ alive: false, run: 0, busy: false });
  const run = (action: ForgetAction) => { const g = guard.current; if (g.busy) return;
    const mine = ++g.run, live = () => g.alive && mine === g.run; g.busy = true; set(old => ({ ...old, busy: true }));
    void send(action).then(async outcome => { const reread = action !== 'guild_forget_status' && live() ? await send('guild_forget_status') : null;
      if (!live()) return; g.busy = false; set(old => settle(old, action, outcome, reread)); }); };
  useEffect(() => { const g = guard.current; g.alive = true; g.busy = false; run('guild_forget_status'); return () => { g.alive = false; }; }, []);
  if (!s.status) return null;
  const { status, note, busy, ask } = s, linked = status.paired && status.configured, receipt = s.unsaved ?? status.receipt;
  const leave = linked && status.pending === false, retry = linked && status.pending === true;
  const clear = s.clear || status.pending !== false || (status.paired && !status.configured) || status.key === 'corrupt';
  const flip = (next: Forget['ask']) => set(old => ({ ...old, ask: next }));
  const button = (label: string, onClick: () => void, className?: string) => <button className={className} disabled={busy} onClick={onClick}>{label}</button>;
  const confirm = (label: string, action: ForgetAction) => <div className="actions">{button(label, () => run(action), 'primary')}{button('Cancel', () => flip(null), 'text-button')}</div>;
  return <article className="panel" aria-labelledby="guild-forget-heading"><h2 id="guild-forget-heading">Leave and forget me</h2>
    <p>{status.pending === true ? LINE.pending : linked ? LINE.ready : status.paired ? LINE.no_hub
      : status.key === 'corrupt' || status.key === 'unavailable' ? LINE[status.key] : status.receipt ? LINE.receipt : LINE.unpaired}</p>
    {status.pending === 'unreadable' ? <p className="notice error" role="alert">{LINE.unreadable}</p> : null}
    {receipt ? <p>Receipt {receipt.receipt_id} from <time dateTime={new Date(receipt.at).toISOString()}>{new Date(receipt.at).toLocaleString()}</time></p> : null}
    {ask === 'forget' ? <><p>{FORGET.lead}</p><ul>{FORGET.items.map(item => <li key={item}>{item}</li>)}</ul><p>{FORGET.discord}</p><p>{FORGET.backup}</p>
      {confirm('Confirm leave and forget me', 'guild_forget')}</>
      : ask === 'clear' ? <><p>{CLEAR}</p>{confirm('Confirm clear this PC only', 'guild_forget_clear_local')}</>
      : leave || retry || clear ? <div className="actions">{leave ? button('Leave and forget me', () => flip('forget')) : null}
        {retry ? button('Retry leave and forget me', () => flip('forget')) : null}{clear ? button('Clear this PC only', () => flip('clear'), 'text-button') : null}</div> : null}
    {note ? <p className={note.alert ? 'notice error' : 'notice'} role={note.alert ? 'alert' : 'status'}>{note.text}</p> : null}
  </article>;
}
