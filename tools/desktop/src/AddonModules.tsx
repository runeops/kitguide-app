export type Dependency = {folder: string; present: boolean};
export type AddonModule = {folder: string; name: string; bundled?: boolean; required?: Dependency[]; optional?: Dependency[]};
export type SeparatePackage = {id: string; name: string};
// AW-10: the engine keeps provider project, released family, selected release and owned folders apart.
export type AddonFamily = {
  project?: string | null; provider?: string | null; family?: string | null;
  release?: {version?: string | null; tag?: string | null; file_id?: number | null; url?: string | null} | null;
  primary_folder?: string | null; bundled_folders?: string[]; separately_managed?: SeparatePackage[];
};
export type CollectionCounts = {projects: number; packages: number; folders: number};

const plural = (count: number, word: string) => `${count} ${word}${count === 1 ? '' : 's'}`;

// Distinct totals: one project can release several packages, and one package can own several folders.
export function countsText(counts: CollectionCounts | null | undefined, managed: number, noun = 'managed package'): string {
  if (!counts) return `${managed} managed addons`;
  return `${plural(counts.packages, noun)} · ${plural(counts.projects, 'publisher project')} · ${plural(counts.folders, 'folder')}`;
}

// A recipe lists independently released packages; folders are known only once installed or reviewed.
export function recipeCountsText(counts: {projects: number; packages: number; installed_folders: number}): string {
  return `${plural(counts.packages, 'package')} from ${plural(counts.projects, 'publisher project')} · ${plural(counts.installed_folders, 'folder')} already installed`;
}

// Bundled folders ship inside this package. Packages released separately at the same project are
// listed apart and never shown as this package's modules.
export function familyView(modules: AddonModule[] = [], family?: AddonFamily | null, folders: string[] = []) {
  // The package's own (primary) folder is never one of its bundled folders, whatever else is sent.
  const primary = family?.primary_folder?.toLowerCase();
  const declared = (family?.bundled_folders ?? modules.filter(row => row.bundled).map(row => row.folder))
    .filter(name => name.toLowerCase() !== primary);
  const bundledNames = new Set(declared.map(name => name.toLowerCase()));
  const isBundled = (folder: string) => bundledNames.has(folder.toLowerCase());
  const main = modules.filter(row => !isBundled(row.folder));
  const shown = new Set(modules.map(row => row.folder.toLowerCase()));
  // Without a connected game there are no TOC details; the owned folder names still show the layout.
  const bundled = [...modules.filter(row => isBundled(row.folder)),
    ...declared.filter(name => !shown.has(name.toLowerCase())).map(name => ({folder: name, name}))];
  const folderCount = new Set([...folders, ...modules.map(row => row.folder)].map(name => name.toLowerCase())).size;
  return {main, bundled, separate: family?.separately_managed ?? [], folderCount, family: family?.family ?? null};
}

export function Dependencies({row}: {row: AddonModule}) {
  return <div className="dependencies">
    {!!row.required?.length && <p><strong>Requires:</strong> {row.required.map(d => `${d.folder}${d.present ? '' : ' (not found)'}`).join(', ')}</p>}
    {!!row.optional?.length && <details><summary>Optional integrations ({row.optional.length})</summary><p>{row.optional.map(d => `${d.folder}${d.present ? ' (installed)' : ''}`).join(', ')}</p></details>}
  </div>;
}

function Module({row}: {row: AddonModule}) {
  return <div className="module"><strong>{row.name}</strong><small>Folder: {row.folder}</small><Dependencies row={row}/></div>;
}

export default function AddonModules({modules = [], family, folders = []}: {modules?: AddonModule[]; family?: AddonFamily | null; folders?: string[]}) {
  const view = familyView(modules, family, folders);
  if (!view.main.length && !view.bundled.length && !view.separate.length) return null;
  const summary = view.bundled.length ? `Package details · ${plural(view.folderCount, 'folder')}, ${view.bundled.length} bundled` : 'Details & dependencies';
  return <details className="addon-modules"><summary>{summary}</summary>
    {view.family && <small>Release family: {view.family}</small>}
    {view.main.map(row => <Module row={row} key={row.folder}/>)}
    {view.bundled.length > 0 && <details className="module-group"><summary>Bundled in this package ({view.bundled.length})</summary>
      {view.bundled.map(row => <Module row={row} key={row.folder}/>)}
    </details>}
    {view.separate.length > 0 && <div className="dependencies"><p><strong>Managed separately from the same publisher project:</strong> {view.separate.map(row => row.name).join(', ')}</p><small>Each is its own package with its own release and folders.</small></div>}
  </details>;
}
