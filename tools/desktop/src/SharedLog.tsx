import type { Read } from './coachContext';
import { GROUP_LABELS, oneLine, ROUTE_LABELS, type SharedView } from './sharedLog.ts';

const skippedLine = (count: number) => count === 1 ? '1 unreadable line in the log was skipped.' : `${count} unreadable lines in the log were skipped.`;

// "What Kitguide shared" on Today (D-033: the consent record), presentational: the page holds the read. Logged text is
// rendered as text on one line. There is no Clear, Delete or export, and no Try again of its own: the next Today read
// reads it again. A failed read shows only its banner, so an old list is never kept.
export default function SharedLog({ read }: { read: Read<SharedView> }) {
  const { view, error } = read;
  return <div className="shared-log"><h2>What Kitguide shared</h2><small>Each coach prompt you copy is recorded here, on this PC only.</small>
    {error !== null ? <div className="notice error" role="alert"><p>Couldn't read what Kitguide shared. The list isn't shown. Your copies still work.</p>
      <details><summary>Details</summary>{oneLine(error)}</details></div>
      : view === null ? <p role="status">Reading what Kitguide shared.</p>
      : view.entries.length === 0 && view.skipped === 0 && !view.older ? <p>Nothing shared yet. After you copy a coach prompt, it is listed here.</p>
      : <>{view.entries.length === 0 ? <p role="status">{view.skipped > 0 ? 'No readable entries in the log.' : "No recent entries to show; older entries aren't shown."}</p> : <ul>{view.entries.map((entry, index) => <li key={index}>
          <div>{`${new Date(entry.at).toLocaleString()} · ${ROUTE_LABELS[entry.route]} · ${oneLine(entry.character)}`}</div>
          <div>{`Included: ${entry.groups.map(group => GROUP_LABELS[group]).join(', ')}${entry.trimmed ? ' · Some context was left out (16 KB limit)' : ''} · ${entry.bytes} bytes`}</div>
          {entry.sources.map((source, at) => <small key={at}>{oneLine(source.line)}</small>)}</li>)}</ul>}
        {view.skipped > 0 ? <p>{skippedLine(view.skipped)}</p> : null}
        {view.older ? <small>Older entries are kept in the log file but aren't shown here.</small> : null}</>}
  </div>;
}
