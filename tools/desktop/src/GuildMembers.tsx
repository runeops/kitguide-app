import { useEffect, useRef, useState } from 'react';
import { request, type Addon } from './api';
import type { GuildSharing } from './GuildSharingStatus';
import { shareHeader } from './guildMatrix';
import { LOADING, REQUEST_REJECTED, guildMembersView, type MemberCell } from './guildMembers';

// Marks this block's own state slot and guard; anything else (a stand-in's shared slot) reads as loading and sends nothing.
const MINE = Symbol('guild-members');
// With the collection not loaded, every You cell is Unknown, even on members' rows (the model says Not in your collection there).
const NOT_LOADED: MemberCell = { text: 'Unknown', meta: '', unknown: true };
const cell = (c: MemberCell, i: number) => <td key={i} className={c.unknown ? 'unknown' : undefined}>{c.text}{c.meta ? <small>{c.meta}</small> : null}</td>;

// The empty state and the matrix on the Guild tab (Ring 0 slice 13b). Opening reads guild_matrix_view once; only Check again on
// the retry view reads it again. No timer. One read at a time; a result after unmount or a newer read is dropped. The answer
// lives only in this state and maps through guildMembersView; columns are positional (Member A, B, ...) and keys are indexes,
// so no id reaches the page. The empty state's Check again reloads the sharing status only.
export default function GuildMembers({ packages, status, now, settled, onCheckSharing }: { packages: Addon[] | null; status: GuildSharing | null; now: number; settled: boolean; onCheckSharing: () => void }) {
  const [held, hold] = useState<{ mine: symbol; answer: unknown }>({ mine: MINE, answer: LOADING });
  const guard = useRef({ mine: MINE, alive: false, run: 0, busy: false });
  const read = () => { const g = guard.current; if (g?.mine !== MINE || g.busy) return; const mine = ++g.run; g.busy = true;
    void request('guild_matrix_view').then(answer => answer, () => REQUEST_REJECTED).then(answer => {
      if (mine !== g.run) return; g.busy = false; if (g.alive) hold({ mine: MINE, answer }); }); };
  // The mount flag is separate from busy: a StrictMode replay re-arms alive only, so a pending read is never sent twice.
  useEffect(() => { const g = guard.current; if (g?.mine !== MINE) return; g.alive = true; read(); return () => { g.alive = false; }; }, []);
  const view = guildMembersView(held?.mine === MINE ? held.answer : LOADING, packages), wide = view.columns.length > 0;
  const table = <table className="cooldown-table roster-table"><thead><tr><th scope="col">Addon</th><th scope="col">You<small>{shareHeader(status, now)}</small></th>
    {view.columns.map((c, i) => <th key={i} scope="col">{c.label}<small>{c.header}</small></th>)}</tr></thead>
    <tbody>{view.rows.map((r, i) => <tr key={i}><th scope="row">{r.label}</th>{[packages === null ? NOT_LOADED : r.you, ...r.cells].map(cell)}</tr>)}</tbody></table>;
  return <>{settled && view.showEmptyState ? <div className="empty compact" role="status"><div className="empty-symbol" aria-hidden="true">K</div><h2>No other members yet</h2>
      <p>Only your column is filled in until this PC is paired with a guild hub and sharing is on.</p>
      <button onClick={onCheckSharing}>Check again</button></div> : null}
    <section className="guild-matrix" aria-labelledby="guild-matrix-heading"><h2 id="guild-matrix-heading">Addons side by side</h2>
      <p>Each cell shows where it came from. Under You, the header says whether your guild has your list and how old it is.</p>
      {view.note === null ? null : view.noteKind === 'error' ? <div className="notice error" role="alert"><span>{view.note}</span>
        {view.details === null ? null : <details><summary>Details</summary>{view.details}</details>}
        {view.state === 'retry' ? <button onClick={read}>Check again</button> : null}</div>
        : <p className={view.noteKind === 'notice' ? 'notice' : undefined} role="status">{view.note}</p>}
      {/* KA-26 (Ring 1): the core fingerprint goes here, above the table. */}
      {packages === null ? <p>Your collection isn't loaded, so your column is Unknown.</p>
        : packages.length === 0 && !wide ? <p>No addons in your collection yet. Your column fills in when you add addons on the Collection page.</p> : null}
      {wide ? <div className="guild-matrix-scroll" tabIndex={0} role="region" aria-label="Guild addon matrix">{table}</div> : packages?.length ? table : null}
    </section></>;
}
