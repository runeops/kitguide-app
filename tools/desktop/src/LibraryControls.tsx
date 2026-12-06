// AW-27: row layout options, detail Next/Previous, and the row's version and status text.
// All decisions come from libraryView.ts; these components only render them.
import { DENSITIES, OPTIONAL_COLUMNS, columnLabels, shows, stepLabel, toggleColumn, versionDisplay } from './libraryView';
import type { Density, DetailNav as Nav, LibraryView, RowStatus } from './libraryView';

const densityLabels: Record<Density, string> = { comfortable: 'Comfortable', compact: 'Compact' };

export function LibraryViewOptions({ view, onChange }: { view: LibraryView; onChange: (view: LibraryView) => void }) {
  return <details className="view-options">
    <summary>Row layout · {densityLabels[view.density]}</summary>
    <fieldset><legend>Row density</legend>
      {DENSITIES.map(density => <label className="checkbox" key={density}>
        <input type="radio" name="row-density" value={density} checked={view.density === density} onChange={() => onChange({ ...view, density })} /> {densityLabels[density]}
      </label>)}
    </fieldset>
    <fieldset><legend>Optional columns</legend>
      {OPTIONAL_COLUMNS.map(column => <label className="checkbox" key={column}>
        <input type="checkbox" checked={shows(view, column)} onChange={() => onChange(toggleColumn(view, column))} /> {columnLabels[column]}
      </label>)}
    </fieldset>
    <small>Name, version, status, selection and actions always stay visible. Hidden details stay in each addon’s details view.</small>
  </details>;
}

/** Ends use aria-disabled rather than disabled, so a focused Next/Previous keeps focus at the first or last row. */
export function DetailNav({ nav, name, names, blocked, onStep }: {
  nav: Nav; name: string; names: ReadonlyMap<string, string>; blocked: boolean; onStep: (id: string) => void;
}) {
  const step = (direction: 'previous' | 'next', glyph: string) => {
    const target = nav[direction];
    return <button type="button" aria-disabled={!target || blocked} aria-label={stepLabel(direction, target && (names.get(target) ?? target))}
      onClick={() => { if (target && !blocked) onStep(target); }}>{direction === 'next' ? `Next ${glyph}` : `${glyph} Previous`}</button>;
  };
  return <nav className="detail-nav" aria-label="Step through shown addons">
    {step('previous', '←')}
    <span role="status" aria-atomic="true">{name} · {nav.position}</span>
    {step('next', '→')}
  </nav>;
}

/** Shortened only in compact rows; the full version stays readable to screen readers and in the title. */
export function VersionText({ version, density }: { version: string; density: Density }) {
  const shown = versionDisplay(version, density);
  if (!shown.truncated) return <>{shown.full}</>;
  return <><span aria-hidden="true" title={shown.full}>{shown.text}</span><span className="sr-only">{shown.full}</span></>;
}

export function StatusText({ status }: { status: RowStatus }) {
  return <small className={`row-status ${status.tone}`} data-tone={status.tone}><span aria-hidden="true">{status.icon} </span>{status.text}</small>;
}
