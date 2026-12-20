import { useEffect, useRef, useState } from 'react';
import { request } from './api';
import { SAID, START, settle, type Outcome, type Pairing, type PairingAction } from './guildPairing.ts';

const send = (action: PairingAction, payload: object = {}) => request(action, payload).then((reply): Outcome => ({ reply }), (reason): Outcome => ({ reason }));
const REREAD: PairingAction[] = ['guild_pairing_pair', 'guild_pairing_check', 'guild_pairing_clear_key'];
const REVOKE = "I understand that pairing this PC revokes this member's other paired devices.";

// "Guild pairing" on the Guild tab (Ring 0 slice 9b). D-036: opening reads only guild_pairing_status (local: sends nothing,
// creates no key); nothing opens a browser, pairs, checks or clears the key until a click. Pending or an untrusted status shows
// nothing. One action at a time, as in CoachSignin: buttons are disabled, a click in flight sends nothing, and a result after
// unmount or a newer run is dropped. The invite and pairing codes live only in this state and the request; the invite is
// cleared as it is sent. The shell opens the begin URL itself, so the URL never reaches this block.
export default function GuildPairing() {
  const [s, set] = useState<Pairing>(START);
  const guard = useRef({ alive: false, run: 0, busy: false });
  const run = (action: PairingAction, payload: object = {}) => { const g = guard.current; if (g.busy) return;
    const mine = ++g.run; g.busy = true;
    set(old => ({ ...old, busy: true, confirm: false, form: action === 'guild_pairing_begin_url' ? { ...old.form, invite: '' } : old.form }));
    void send(action, payload).then(async outcome => { const reread = REREAD.includes(action) && g.alive && mine === g.run ? await send('guild_pairing_status') : null;
      if (!g.alive || mine !== g.run) return; g.busy = false; set(old => settle(old, action, outcome, reread, Date.now())); }); };
  useEffect(() => { const g = guard.current; g.alive = true; g.busy = false; run('guild_pairing_status'); return () => { g.alive = false; }; }, []);
  if (!s?.status) return null;
  const { status, note, busy, confirm, form } = s, guildId = form.guildId.trim(), code = form.code.trim(), invite = form.invite.trim();
  const edit = (patch: Partial<Pairing['form']>) => set(old => ({ ...old, form: { ...old.form, ...patch } }));
  const button = (label: string, onClick: () => void, off = false, className?: string) => <button className={className} disabled={busy || off} onClick={onClick}>{label}</button>;
  const field = (label: string, name: 'guildId' | 'invite' | 'code') => <label className="field">{label}<input value={form[name]} disabled={busy} autoComplete="off" spellCheck={false} onChange={e => edit({ [name]: e.target.value })} /></label>;
  return <article className="panel" aria-labelledby="guild-pairing-heading"><h2 id="guild-pairing-heading">Guild pairing</h2>
    {!status.configured ? <p>Not connected to a guild hub, so this PC can't be paired yet.</p>
      : status.key === 'corrupt' ? <><p className="notice error" role="alert">{SAID.key_corrupt}</p>
        {confirm ? <div className="actions"><span>Clear the saved guild key? This PC will need to pair again.</span>
          {button('Clear the saved guild key', () => run('guild_pairing_clear_key', { confirm: true }), false, 'primary')}{button('Keep it', () => set(old => ({ ...old, confirm: false })), false, 'text-button')}</div>
          : button('Clear the saved guild key', () => set(old => ({ ...old, confirm: true })))}</>
      : <><p>New to the guild? Enter your guild id and invite code, then get a pairing code. Already a member? Get a new pairing code.</p>
        {field('Guild id', 'guildId')}{field('Invite code', 'invite')}
        <div className="actions">{button('Get a pairing code', () => run('guild_pairing_begin_url', { kind: 'enroll', guild_id: guildId, invite_code: invite }), !guildId || !invite)}
          {button('Get a new pairing code', () => run('guild_pairing_begin_url', { kind: 'login', guild_id: guildId }), !guildId, 'text-button')}</div>
        {field('Pairing code', 'code')}
        <label className="checkbox"><input type="checkbox" checked={form.ack} disabled={busy} onChange={e => edit({ ack: e.target.checked })} /> {REVOKE}</label>
        <div className="actions">{button('Pair this PC', () => { if (form.ack && guildId && code) run('guild_pairing_pair', { guild_id: guildId, pairing_code: code }); }, !form.ack || !guildId || !code, 'primary')}
          {(status.guildId && status.key === 'present') || note?.check ? button('Check pairing', () => run('guild_pairing_check')) : null}</div></>}
    {note ? <p className={note.alert ? 'notice error' : 'notice'} role={note.alert ? 'alert' : 'status'}>{note.text}</p> : null}
  </article>;
}
