/// <reference types="vite/client" />
// KG-UX-manual-zip: a direct "Import downloaded ZIP" (the existing review-first importZip) on the update result and
// on the addon row for a manual-download-only release, and copy that names only buttons that exist.
import app from './App.tsx?raw';
import api from './api.ts?raw';
// @ts-expect-error -- Vitest runs on Node; the desktop tsconfig carries no Node types.
import { readFileSync } from 'node:fs';
import { describe, expect, it, vi } from 'vitest';
import { importRowLabel, manualDownloadOnly, manualImport, manualSteps } from './jobResults';
import type { Addon, Job, JobItem, UpdateIssue } from './api';
vi.mock('@tauri-apps/api/core', () => ({ invoke: vi.fn() }));
vi.mock('@tauri-apps/api/event', () => ({ listen: vi.fn() }));

const REVIEW = 'Import downloaded ZIP';
const RESUME = 'Import downloaded ZIP & resume';
const page = 'https://www.curseforge.com/wow/addons/bug-grabber/files/6123456';
const waitingItem = {
  id: 'bug', name: 'BugGrabber', from_version: '12.1.2', to_version: 'v12.1.3', state: 'manual_required', source: 'https://www.curseforge.com/wow/addons/bug-grabber',
  release_url: page, release_file: '!BugGrabber-v12.1.3.zip', release_sha256: null, manual_import_available: false, manual_verification: null,
  issue: { kind: 'publisher_interaction', action: 'open_publisher', message: 'Publisher needs interaction.' }, next_action: 'open_publisher',
} as JobItem;
const installed = { id: 'done', name: 'Done', from_version: '1.0', to_version: '2.0', state: 'installed', receipt: 'r1' } as JobItem;
const job = (items: JobItem[], retry: Partial<NonNullable<Job['retry']>> = {}, extra: Partial<Job> = {}) => ({
  id: 'job-1', action: 'update', state: 'manual_required', phase: 'installed', completed: 1, total: items.length, message: '', started: '', items,
  outcome: { total: items.length, counts: {}, completed: items.filter(item => item.state === 'installed').map(item => ({ id: item.id, receipt: 'r1' })),
    unfinished: items.filter(item => item.state !== 'installed').map(item => ({ id: item.id, state: item.state })) },
  retry: { completed: ['done'], verified: {}, retryable: items.filter(item => item.state !== 'installed').map(item => item.id), needs_review: [], blocked_by: null, ...retry },
  ...extra,
}) as unknown as Job;
const row = (id: string, issue?: UpdateIssue) => ({ id, name: id === 'bug' ? 'BugGrabber' : id, issue }) as Pick<Addon, 'id' | 'name' | 'issue'>;
const unverifiable = job([installed, waitingItem]);
const ready = job([installed, { ...waitingItem, manual_import_available: true, manual_verification: 'user_selected_zip' }]);

describe('KG-UX-manual-zip: which import a waiting step offers', () => {
  it('maps each manual step state to one import, never two', () => {
    expect(manualImport({ id: 'bug', resume: 'ready' }, ready)).toBe('resume');
    expect(manualImport({ id: 'bug', resume: 'unverifiable' }, unverifiable)).toBe('review');
    expect(manualImport({ id: 'bug', resume: 'needs_review' }, unverifiable)).toBeNull();
    expect(manualImport({ id: 'bug', resume: 'unavailable' }, unverifiable)).toBeNull();
    expect(manualSteps(unverifiable).map(step => manualImport(step, unverifiable))).toEqual(['review']);
    expect(manualSteps(ready).map(step => manualImport(step, ready))).toEqual(['resume']);
  });
  it('offers the separate review only while the engine\'s current retry view lists that exact release', () => {
    // manualSteps decides 'unverifiable' before the retry view; the engine could not compare the release here.
    for (const blocked_by of ['recovery_required', 'different_installation', 'unreadable'] as const) {
      const held = job([installed, waitingItem], { retryable: [], blocked_by });
      expect(manualSteps(held)[0].resume).toBe('unverifiable');
      expect(manualImport(manualSteps(held)[0], held)).toBeNull();
    }
    const noView = job([installed, waitingItem], {}, { retry: undefined });
    expect(manualImport(manualSteps(noView)[0], noView)).toBeNull();
  });
  it('the unverifiable note names "Import downloaded ZIP" only when the card shows that button', () => {
    const [step] = manualSteps(unverifiable);
    expect(manualImport(step, unverifiable)).toBe('review');
    expect(step.note).toContain(`choose “${REVIEW}” below`);
    expect(step.note).toMatch(/no SHA-256/);
  });
  it('a held unverifiable note names no button and gives what blocks the import', () => {
    const blockers = {
      recovery_required: 'Recover the interrupted change before importing this ZIP.',
      installation_unavailable: 'Connect this WoW installation before importing this ZIP.',
      different_installation: 'Choose the installation from this update before importing this ZIP.',
      unreadable: 'Refresh these results before importing this ZIP.',
    } as const;
    const held = [
      ...Object.entries(blockers).map(([blocked_by, text]) =>
        [job([installed, waitingItem], { retryable: [], blocked_by: blocked_by as keyof typeof blockers }), text] as const),
      [job([installed, waitingItem], {}, { retry: undefined }), blockers.unreadable] as const,
    ];
    for (const [value, text] of held) {
      const [step] = manualSteps(value);
      expect([step.resume, manualImport(step, value)]).toEqual(['unverifiable', null]);
      expect(step.note).toMatch(/no SHA-256/);
      expect(step.note).toContain(text);
      expect(step.note).not.toContain(REVIEW);
      expect(step.note).not.toMatch(/\bbelow\b|retry/i);
    }
  });
});

describe('KG-UX-manual-zip: a manual-download-only addon row', () => {
  it('is the latest update result still waiting for this row\'s publisher download (ready or unverifiable)', () => {
    expect(manualDownloadOnly(row('bug'), unverifiable)).toBe(true);
    expect(manualDownloadOnly(row('bug'), ready)).toBe(true);
    expect(manualDownloadOnly(row('done'), unverifiable)).toBe(false);
    expect(manualDownloadOnly(row('other'), unverifiable)).toBe(false);
  });
  it('is not stale after a later check, another route or job: the engine\'s current retry view decides', () => {
    // A later check saw another release, or this addon changed by another route: needs review.
    expect(manualDownloadOnly(row('bug'), job([installed, waitingItem], { retryable: [], needs_review: ['bug'] }))).toBe(false);
    // An import that cannot apply now (recovery, other installation, unreadable, no retry view).
    for (const blocked_by of ['recovery_required', 'installation_unavailable', 'different_installation', 'unreadable'] as const)
      expect(manualDownloadOnly(row('bug'), job([installed, waitingItem], { retryable: [], blocked_by }))).toBe(false);
    expect(manualDownloadOnly(row('bug'), job([installed, waitingItem], {}, { retry: undefined }))).toBe(false);
    // Running or committed work, a later job without this row, a check job, no job.
    expect(manualDownloadOnly(row('bug'), job([installed, waitingItem], {}, { state: 'running' }))).toBe(false);
    expect(manualDownloadOnly(row('bug'), job([installed, { ...waitingItem, state: 'installed' }]))).toBe(false);
    expect(manualDownloadOnly(row('bug'), job([installed]))).toBe(false);
    expect(manualDownloadOnly(row('bug'), job([installed, waitingItem], {}, { action: 'check' }))).toBe(false);
    expect(manualDownloadOnly(row('bug'), null)).toBe(false);
    expect(manualDownloadOnly(row('bug'), undefined)).toBe(false);
  });
  it('is never a blocked release (any typed cause, such as low space)', () => {
    const blocked = { ...waitingItem, state: 'blocked', message: 'Not enough free space.',
      issue: { kind: 'low_space', action: 'free_space' } } as JobItem;
    expect(manualDownloadOnly(row('bug'), job([installed, blocked], {}, { state: 'failed' }))).toBe(false);
  });
  it('is a file name the background download refused: still a manual step, with the import its verification allows', () => {
    // The engine's DownloadNameRefused: state manual_required, kind publisher_interaction, its own message only.
    const message = 'Kitguide cannot download this file automatically because of its file name. Download it from the release page and import it.';
    const issue = { kind: 'publisher_interaction', action: 'open_publisher', message } as UpdateIssue;
    const noResume = job([installed, { ...waitingItem, release_file: 'bad/name.zip', message, issue }]);
    const [step] = manualSteps(noResume);
    expect([step.resume, manualImport(step, noResume), step.lastAttempt]).toEqual(['unverifiable', 'review', null]);
    expect(manualDownloadOnly(row('bug'), noResume)).toBe(true);
    const resumable = job([installed, { ...waitingItem, release_file: 'Bad#Name-2.0.zip', manual_import_available: true,
      manual_verification: 'user_selected_zip', message, issue }]);
    expect(manualSteps(resumable).map(each => manualImport(each, resumable))).toEqual(['resume']);
    expect(manualDownloadOnly(row('bug'), resumable)).toBe(true);
  });
  it('is a row whose saved publisher check itself needs the publisher page', () => {
    expect(manualDownloadOnly(row('bug', { kind: 'publisher_interaction', action: 'open_publisher' }), null)).toBe(true);
    for (const kind of ['stale_selection', 'ambiguous_identity', 'incompatible_artifact', 'unknown', 'low_space'])
      expect(manualDownloadOnly(row('bug', { kind, action: 'review_details' }), null)).toBe(false);
  });
  it('names the addon in the row button\'s accessible name, starting with the visible label', () => {
    expect(importRowLabel('BugGrabber')).toBe('Import downloaded ZIP for BugGrabber');
  });
});

const buttonLabel = (label: string) => app.split(`>${label}</button>`).length - 1;
const card = app.slice(app.indexOf('{manual.length > 0 && <div className="manual-steps"'), app.indexOf('{note && <p className="job-outcome" role="status">{note}</p>}'));
const rowAction = app.slice(app.indexOf('<div className="row-action">'), app.indexOf('</article>)}</div> : <section className="empty compact">'));

describe('KG-UX-manual-zip: App wiring', () => {
  it('has exactly the new direct import buttons and keeps the resume button once', () => {
    // The add dialog's manual panel already had one; the result card and the addon row add one each.
    expect(buttonLabel(REVIEW)).toBe(3);
    expect(card.split(`>${REVIEW}</button>`)).toHaveLength(2);
    expect(rowAction.split(`>${REVIEW}</button>`)).toHaveLength(2);
    expect(buttonLabel(RESUME)).toBe(1);
    expect(app.split(RESUME)).toHaveLength(2);
    expect(card).toMatch(/\{step\.resume === 'ready' && <button className="primary" disabled=\{busy \|\| !liveGame \|\| data\?\.pending\} onClick=\{\(\) => void submitJob\(\(\) => resumeUpdate\(value\.id, step\.id\)\)\}>Import downloaded ZIP & resume<\/button>\}/);
  });
  it('reuses the review-first importZip with the row\'s or item\'s package id, in the add dialog for that addon', () => {
    const handler = app.slice(app.indexOf('function importDownloaded('), app.indexOf('\n  }', app.indexOf('function importDownloaded(')));
    expect(handler).toContain('setChosenAddon(row)');
    expect(handler).toContain('setUrl(source)');
    expect(handler).toContain("setModal('add')");
    expect(handler).toContain('void run(() => importZip(source, row.id), value => { if (value) setPlan(value); });');
    // Exactly the three importZip call sites: the add dialog's two and this handler.
    expect(app.split('importZip(')).toHaveLength(4);
    expect(app).toMatch(/import \{[^}]*\bimportZip\b[^}]*\} from '\.\/api'/);
  });
  it('shows the result-card button only for a step without a verified resume, for that item\'s addon and source', () => {
    const button = card.slice(card.indexOf("{manualImport(step, value) === 'review' && "), card.indexOf(`>${REVIEW}</button>`));
    expect(button.length).toBeGreaterThan(0);
    expect(button).toContain('packages.find(candidate => candidate.id === step.id)');
    expect(button).toContain('value.items?.find(item => item.id === step.id)?.source');
    expect(button).toMatch(/disabled=\{busy \|\| !liveGame \|\| data\?\.pending \|\| !target \|\| !source\}/);
    expect(button).toMatch(/title=\{target && source \? undefined : '[^']+'\}/);
    expect(button).toContain('aria-label={importRowLabel(step.name)}');
    expect(button).toContain('importDownloaded(target, source)');
    // No import for a changed release or one that cannot apply now: only 'ready' (resume) and 'review' render one.
    expect(card).not.toMatch(/step\.resume === '(needs_review|unavailable)' && <button[^>]*>Import/);
  });
  it('shows the row button only for a manual-download-only row, next to Update or Choose release', () => {
    expect(app.includes("const latestUpdate = job?.action === 'update' ? job : lastUpdate;")).toBe(true);
    const button = rowAction.slice(rowAction.indexOf('{manualDownloadOnly(row, latestUpdate) && '), rowAction.indexOf(`>${REVIEW}</button>`));
    expect(button.length).toBeGreaterThan(0);
    expect(button).toMatch(/disabled=\{busy \|\| !liveGame \|\| data\.pending\}/);
    expect(button).toContain('aria-label={importRowLabel(row.name)}');
    expect(button).toContain('importDownloaded(row, row.source, true)');
    // After the Update / Choose release choice, before Details.
    expect(rowAction.indexOf('{manualDownloadOnly(row, latestUpdate) && ')).toBeGreaterThan(rowAction.indexOf('>Update</button>'));
    expect(rowAction.indexOf('{manualDownloadOnly(row, latestUpdate) && ')).toBeLessThan(rowAction.indexOf('aria-label={detailLabel(row)}'));
  });
  it('adds no bridge command and no new styling', () => {
    const commands = [...api.matchAll(/invoke(?:<[^>]*>)?\('([a-z_]+)'/g)].map(match => match[1]).sort();
    expect(commands).toEqual(['choose_game', 'import_zip', 'open_publisher', 'read_collection', 'read_waypoint_file', 'request', 'resume_update', 'retry_home_move', 'save_collection', 'save_feature_plan']);
    expect(app).not.toMatch(/invoke\(/);
    const added = [card.slice(card.indexOf("{manualImport(step, value) === 'review' && ")), rowAction.slice(rowAction.indexOf('{manualDownloadOnly(row, latestUpdate) && '))]
      .map(text => text.slice(0, text.indexOf(`>${REVIEW}</button>`)));
    for (const text of added) {
      expect(text.length).toBeGreaterThan(0);
      expect(text).not.toMatch(/style=|#[0-9a-f]{3,8}\b|className=/i);
    }
  });
});

// Copy that tells the user to choose or use a quoted control (a capitalised label on one line). Engine (Python) and UI copy alike.
const sources: Record<string, string> = {
  'portable_steward/desktop_updates.py': readFileSync(new URL('../../portable_steward/desktop_updates.py', import.meta.url), 'utf8'),
  'addon_workflow.py': readFileSync(new URL('../../addon_workflow.py', import.meta.url), 'utf8'),
  'desktop_bridge.py': readFileSync(new URL('../../desktop_bridge.py', import.meta.url), 'utf8'),
  'portable_steward/downloads_pickup.py': readFileSync(new URL('../../portable_steward/downloads_pickup.py', import.meta.url), 'utf8'),
  'jobResults.ts': readFileSync(new URL('./jobResults.ts', import.meta.url), 'utf8'),
};
const quoted = (text: string) => [...text.matchAll(/\b(?:choose|use|select|click|press)\s+\\?["“]([A-Z][^"”\\\n]{2,80})\\?["”]/gi)].map(match => match[1]);

describe('KG-UX-manual-zip: copy names only real buttons', () => {
  it('every control the copy quotes is a button label in App.tsx', () => {
    for (const [file, text] of Object.entries(sources))
      for (const label of quoted(text)) expect(buttonLabel(label), `${file}: "${label}"`).toBeGreaterThan(0);
  });
  it('the missing-checksum copy names the real import buttons exactly', () => {
    expect(quoted(sources['portable_steward/desktop_updates.py'])).toEqual(expect.arrayContaining([REVIEW, RESUME]));
    expect(quoted(sources['addon_workflow.py'])).toContain(REVIEW);
    expect(quoted(sources['jobResults.ts'])).toContain(REVIEW);
    const note = manualSteps(unverifiable)[0].note;
    expect(note).toContain(`“${REVIEW}”`);
    expect(note).toMatch(/no SHA-256/);
  });
  it('no copy sends the user to a control that does not exist', () => {
    for (const [file, text] of Object.entries(sources)) {
      expect(text.match(/separately review a downloaded ZIP|review a downloaded ZIP separately from Add addon|Choose a separate ZIP review/)?.[0] ?? null, file).toBeNull();
    }
  });
});
