import { describe, expect, it } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import AddonModules, { countsText, familyView, recipeCountsText } from './AddonModules';
import type { AddonFamily, AddonModule } from './AddonModules';

// AW-10 Spoken fixture: one publisher project releases Spoken core (which bundles
// SpokenContributions) and Spoken English Audio as a separately managed package.
const core: AddonModule[] = [
  {folder: 'Spoken', name: 'Spoken', required: [{folder: 'SpokenContributions', present: true}]},
  {folder: 'SpokenContributions', name: 'Spoken Contributions', bundled: true},
];
const coreFamily: AddonFamily = {
  project: 'https://github.com/example/spoken', provider: 'github', family: 'spoken-v{version}.zip',
  release: {version: 'v3.12.0', tag: 'v3.12.0', url: 'https://github.com/example/spoken/releases/tag/v3.12.0'},
  primary_folder: 'Spoken', bundled_folders: ['SpokenContributions'],
  separately_managed: [{id: 'audio', name: 'Spoken English Audio'}],
};
const audioFamily: AddonFamily = {
  project: 'https://github.com/example/spoken', provider: 'github', family: 'spokenaudioenglish-{version}.zip',
  primary_folder: 'SpokenAudioEnglish', bundled_folders: [], separately_managed: [{id: 'core', name: 'Spoken'}],
};

describe('AddonModules family layout', () => {
  it('keeps a bundled component under its package and lists a sibling package separately', () => {
    const view = familyView(core, coreFamily, ['Spoken', 'SpokenContributions']);
    expect(view.main.map(row => row.folder)).toEqual(['Spoken']);
    expect(view.bundled.map(row => row.folder)).toEqual(['SpokenContributions']);
    expect(view.separate.map(row => row.name)).toEqual(['Spoken English Audio']);
    expect(view.folderCount).toBe(2);

    const html = renderToStaticMarkup(<AddonModules modules={core} family={coreFamily} folders={['Spoken', 'SpokenContributions']}/>);
    expect(html).toContain('Package details · 2 folders, 1 bundled');
    expect(html).toContain('Bundled in this package (1)');
    expect(html).toContain('Folder: SpokenContributions');
    expect(html).toContain('Managed separately from the same publisher project:</strong> Spoken English Audio');
    // The separately managed package is never rendered as one of this package's modules.
    expect(html).not.toContain('Folder: SpokenAudioEnglish');
    expect(html).not.toContain('3 modules');
    const bundledSection = html.slice(html.indexOf('Bundled in this package'), html.indexOf('Managed separately'));
    expect(bundledSection).not.toContain('Spoken English Audio');
  });

  it('shows the independently released audio as its own package without bundled modules', () => {
    const modules = [{folder: 'SpokenAudioEnglish', name: 'Spoken English Audio'}];
    const view = familyView(modules, audioFamily, ['SpokenAudioEnglish']);
    expect(view.bundled).toEqual([]);
    const html = renderToStaticMarkup(<AddonModules modules={modules} family={audioFamily} folders={['SpokenAudioEnglish']}/>);
    expect(html).toContain('Details &amp; dependencies');
    expect(html).not.toContain('Bundled in this package');
    expect(html).not.toContain('Folder: SpokenContributions');
    expect(html).toContain('Managed separately from the same publisher project:</strong> Spoken');
  });

  it('still shows bundled folder names when the game is not connected', () => {
    const html = renderToStaticMarkup(<AddonModules modules={[]} family={coreFamily} folders={['Spoken', 'SpokenContributions']}/>);
    expect(html).toContain('Bundled in this package (1)');
    expect(html).toContain('Folder: SpokenContributions');
    expect(html).not.toContain('Folder: Spoken<');
  });

  it('keeps the primary folder as the package even when it lacks recorded asset metadata', () => {
    // Spoken owning Spoken and Lib: Spoken is the family, Lib ships inside it.
    const modules = [{folder: 'Lib', name: 'Lib', bundled: true}, {folder: 'Spoken', name: 'Spoken'}];
    const family: AddonFamily = {primary_folder: 'Spoken', bundled_folders: ['Lib']};
    const view = familyView(modules, family, ['Spoken', 'Lib']);
    expect(view.main.map(row => row.folder)).toEqual(['Spoken']);
    expect(view.bundled.map(row => row.folder)).toEqual(['Lib']);
    // A contradictory snapshot never presents the package's own folder as bundled.
    const inverted = familyView([{folder: 'Lib', name: 'Lib'}, {folder: 'Spoken', name: 'Spoken', bundled: true}],
      {primary_folder: 'Spoken', bundled_folders: ['Spoken', 'Lib']}, ['Spoken', 'Lib']);
    expect(inverted.main.map(row => row.folder)).toEqual(['Spoken']);
    expect(inverted.bundled.map(row => row.folder)).toEqual(['Lib']);
    const html = renderToStaticMarkup(<AddonModules modules={[]} family={{primary_folder: 'Spoken', bundled_folders: ['Spoken', 'Lib']}} folders={['Spoken', 'Lib']}/>);
    expect(html).toContain('Bundled in this package (1)');
    expect(html).not.toContain('Folder: Spoken<');
  });

  it('renders nothing for empty or missing modules and family data', () => {
    expect(renderToStaticMarkup(<AddonModules modules={[]}/>)).toBe('');
    expect(renderToStaticMarkup(<AddonModules/>)).toBe('');
    expect(renderToStaticMarkup(<AddonModules modules={[]} family={null} folders={[]}/>)).toBe('');
    expect(renderToStaticMarkup(<AddonModules modules={[]} family={{}}/>)).toBe('');
    const legacy = renderToStaticMarkup(<AddonModules modules={[{folder: 'Example', name: 'Example'}]}/>);
    expect(legacy).toContain('Details &amp; dependencies');
    expect(legacy).toContain('Folder: Example');
  });

  it('counts projects, independently managed packages and physical folders distinctly', () => {
    expect(countsText({projects: 1, packages: 2, folders: 3}, 2)).toBe('2 managed packages · 1 publisher project · 3 folders');
    expect(countsText({projects: 0, packages: 1, folders: 1}, 1)).toBe('1 managed package · 0 publisher projects · 1 folder');
    expect(countsText(undefined, 4)).toBe('4 managed addons');
    expect(countsText({projects: 1, packages: 1, folders: 1}, 1, 'prepared package')).toBe('1 prepared package · 1 publisher project · 1 folder');
    expect(recipeCountsText({projects: 1, packages: 2, installed_folders: 2})).toBe('2 packages from 1 publisher project · 2 folders already installed');
  });
});
