import { useEffect, useRef, useState } from 'react';
import { request } from './api';
import { LINE, SAID, START, settle, type Consent, type ConsentAction, type Outcome } from './guildConsent.ts';

const send = (action: ConsentAction) => request(action).then((reply): Outcome => ({ reply }), (reason): Outcome => ({ reason }));
const AGREE = 'I have reviewed exactly what will be shared and agree to share it with my guild.';
const REMOVES = 'Turning this off removes your installed addons list from the guild hub, and this PC stops sharing it.';

// "Guild consent" at the bottom of the Guild tab (Ring 0 slice 10b). D-036: opening reads only guild_consent_status and
// guild_consent_preview (both local: nothing sent or written); nothing grants, revokes or checks the hub until a click.
// Pending or an untrusted status shows nothing. Sharing turns on only after the exact document was opened and the opt-in
// ticked. The document sits in a closed details, so a long list never pushes the tab down. Turning sharing off is confirmed
// first and stays offered while it is on or a hub revoke is pending, even with no hub. One action at a time, as in
// GuildPairing: buttons are disabled, a click in flight sends nothing, and a result after unmount or a newer run is dropped.
export default function GuildConsent() {
  const [s, set] = useState<Consent>(START);
  const guard = useRef({ alive: false, run: 0, busy: false });
  const run = (action: ConsentAction) => { const g = guard.current; if (g.busy) return;
    const mine = ++g.run, live = () => g.alive && mine === g.run; g.busy = true;
    set(old => ({ ...old, busy: true, confirm: false }));
    void send(action).then(async outcome => { const reread = action === 'guild_consent_grant' || action === 'guild_consent_revoke' ? live() ? await send('guild_consent_status') : null : null;
      const preview = action === 'guild_consent_status' && live() ? await send('guild_consent_preview') : null;
      if (!live()) return; g.busy = false; set(old => settle(old, action, outcome, reread, preview)); }); };
  useEffect(() => { const g = guard.current; g.alive = true; g.busy = false; run('guild_consent_status'); return () => { g.alive = false; }; }, []);
  if (!s?.status || s.preview === undefined) return null;
  const { status, preview, note, busy, confirm, seen, ack, hub, retry } = s, linked = status.configured && status.paired, ready = !!preview && seen && ack;
  // The hub revoke is owed: offer the retry. An unreadable pending file may hide one (Review 2), and retrying is harmless.
  const owed = !status.on && (status.pending === true || status.pending === 'unreadable' || retry);
  const flip = (patch: Partial<Consent>) => set(old => ({ ...old, ...patch }));
  const button = (label: string, onClick: () => void, off = false, className?: string) => <button className={className} disabled={busy || off} onClick={onClick}>{label}</button>;
  return <article className="panel" aria-labelledby="guild-consent-heading"><h2 id="guild-consent-heading">Guild consent</h2>
    <p>{status.on ? LINE.on : owed ? LINE.pending : LINE.off}</p>
    {status.pending === 'unreadable' ? <p className="notice error" role="alert">{LINE.unreadable}</p> : null}
    {!status.configured ? <p>{LINE.not_connected}</p> : linked ? null : <p>{SAID[status.key === 'corrupt' ? 'key_corrupt' : status.key === 'unavailable' ? 'key_unavailable' : 'not_paired']}</p>}
    {preview ? <><p>{preview.label}</p><p>Shared with: your guild</p>
      <details className="external" onToggle={e => { if (e.currentTarget.open) flip({ seen: true }); }}><summary>Show exactly what will be shared</summary><pre className="release-notes">{preview.json}</pre></details>
      <p>The generated_at and observed_at times are filled in when the document is sent.</p>
      {preview.omitted > 0 ? <p>{preview.omitted === 1 ? '1 addon without a usable name is left out.' : `${preview.omitted} addons without a usable name are left out.`}</p> : null}</>
      : <p className="notice error" role="alert">{LINE.unavailable}</p>}
    {linked && !status.on && !owed && status.pending === false ? <><label className="checkbox"><input type="checkbox" checked={ack} disabled={busy || !preview || !seen} onChange={e => flip({ ack: e.target.checked })} /> {AGREE}</label>
      {preview && !seen ? <small>Open what will be shared above before you agree.</small> : null}
      <div className="actions">{button('Turn on sharing', () => { if (ready) run('guild_consent_grant'); }, !ready, 'primary')}</div></> : null}
    {!status.on && !hub && !owed ? null : confirm ? <><p>{REMOVES}</p>
      <div className="actions">{button('Turn off sharing', () => run('guild_consent_revoke'), false, 'primary')}{button('Keep sharing', () => flip({ confirm: false }), false, 'text-button')}</div></>
      : <div className="actions">{owed ? button('Retry turning off on the guild hub', () => run('guild_consent_revoke')) : button('Turn off sharing', () => flip({ confirm: true }))}</div>}
    {linked ? <div className="actions">{button('Check with the guild hub', () => run('guild_consent_check'), false, 'text-button')}</div> : null}
    {note ? <p className={note.alert ? 'notice error' : 'notice'} role={note.alert ? 'alert' : 'status'}>{note.text}</p> : null}
  </article>;
}
