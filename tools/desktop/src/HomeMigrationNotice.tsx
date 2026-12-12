import { useState } from 'react';
import type { HomeMigration } from './api';

// NOTICE TABLE v1 (app ID migration, slice 3): the only place a move status becomes words. Any other status is the failed copy.
const MOVED = 'Kitguide moved your data. The old folder is kept as a backup. Changes you make from now on are saved only in the new folder.';
const AFFECTS = "Kitguide can't open yet, and your old data is untouched.";
export const COPY: Record<string, { happened: string; action: string; detail: string }> = {
  conflict: { happened: "Kitguide's new data folder already has data, so it didn't copy your old data over it.",
    action: 'Nothing was copied and your old data is untouched. Try again, or ask for help and give the status under Details.',
    detail: 'The new data folder already has data of its own.' },
  refused_link: { happened: "Kitguide found a shortcut or link inside a data folder, so it didn't copy anything.",
    action: 'Replace the link with the real folder, then try again, or ask for help and give the status under Details.',
    detail: 'A link was found in a data folder, so nothing was copied.' },
  verify_failed: { happened: "Some copied files didn't match the originals, so the move isn't finished.",
    action: 'Try again. Kitguide continues from where it stopped.', detail: 'Some copied files did not match the originals.' },
  old_app_running: { happened: 'The older Kitguide is still using the old data folder.',
    action: 'Close the other Kitguide window, then try again.', detail: 'Another Kitguide window is using the old data folder.' },
  failed: { happened: "Kitguide couldn't copy your data from its old folder.",
    action: 'Try again. If it stops again, ask for help and give the status under Details.',
    detail: 'A file Kitguide needs in the old folder is missing, or the disk refused the copy.' },
};

// S1-S4, A1: only after a move, until dismissed. The dismissal lives in memory for this page only; nothing is stored.
export function HomeMigrationNotice({ migration }: { migration?: HomeMigration | null }) {
  const [dismissed, setDismissed] = useState(false);
  if (dismissed || migration?.status !== 'migrated') return null;
  return <div className="notice" role="status"><p>{MOVED}</p><button className="text-button" onClick={() => setDismissed(true)}>Dismiss</button></div>;
}

// B1-B6, A2: the move stopped, so the engine answers nothing else. The status is shown only as a plain code, never raw.
export function HomeMigrationBanner({ migration, onRetry }: { migration: HomeMigration | null; onRetry: () => void }) {
  if (!migration) return null;
  const status: string = migration.status;
  const { happened, action, detail } = Object.hasOwn(COPY, status) ? COPY[status] : COPY.failed;
  const code = /^[a-z_]{1,32}$/.test(status) ? status : 'Unknown';
  return <div className="notice error" role="alert"><p>{`${happened} ${AFFECTS} ${action}`}</p>
    <details><summary>Details</summary><p>{detail}</p><p>{`Status: ${code}.`}</p></details>
    <button className="text-button" onClick={onRetry}>Try again</button></div>;
}
