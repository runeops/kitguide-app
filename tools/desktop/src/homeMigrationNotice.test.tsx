import { beforeEach, describe, expect, it, vi } from 'vitest';
import { isValidElement } from 'react';
import type { ReactElement, ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
// @ts-expect-error -- Vitest runs on Node; the desktop tsconfig carries no Node types (as in guildPage.test.tsx).
import { readFileSync } from 'node:fs';
const invoke = vi.hoisted(() => vi.fn());
vi.mock('@tauri-apps/api/core', () => ({ invoke }));
// No DOM here, so the notice's one state slot is a stand-in (as in guildPage.test.tsx), emptied before each test.
const slot = vi.hoisted(() => ({ state: [] as unknown[] }));
vi.mock('react', async real => ({ ...(await real<object>()), useState: (init: unknown) => { if (!slot.state.length) slot.state.push(init);
  return [slot.state[0], (next: unknown) => { slot.state[0] = next; }]; } }));
import { COPY, HomeMigrationBanner, HomeMigrationNotice } from './HomeMigrationNotice';
import type { HomeMigration } from './api';
import InboxBanner from './InboxBanner';
import source from './HomeMigrationNotice.tsx?raw';
import appSource from './App.tsx?raw';

// NOTICE TABLE v1, word for word: S2, the fixed second part, and B1-B5 (status, happened, action, Details line).
const MOVED = 'Kitguide moved your data. The old folder is kept as a backup. Changes you make from now on are saved only in the new folder.';
const AFFECTS = "Kitguide can't open yet, and your old data is untouched.";
const ROWS = [
  ['conflict', "Kitguide's new data folder already has data, so it didn't copy your old data over it.", 'Try again, or ask for help and give the status under Details.', 'The new data folder already has data of its own.'],
  ['refused_link', "Kitguide found a shortcut or link inside a data folder, so it didn't copy anything.", 'Replace the link with the real folder, then try again, or ask for help and give the status under Details.', 'A link was found in a data folder, so nothing was copied.'],
  ['verify_failed', "Some copied files didn't match the originals, so the move isn't finished.", 'Try again. Kitguide continues from where it stopped.', 'Some copied files did not match the originals.'],
  ['old_app_running', 'The older Kitguide is still using the old data folder.', 'Close the other Kitguide window, then try again.', 'Another Kitguide window is using the old data folder.'],
  ['failed', "Kitguide couldn't copy your data from its old folder.", 'Try again. If it stops again, ask for help and give the status under Details.', 'A file Kitguide needs in the old folder is missing, or the disk refused the copy.']];
const outcome = (status: unknown, files: unknown = 7) => ({ status, files }) as HomeMigration;
const html = (node: ReactNode) => renderToStaticMarkup(<>{node}</>).replace(/&#x27;/g, "'").replace(/&amp;/g, '&');
const buttons = (node: ReactNode): ReactElement<{ onClick: () => void }>[] => Array.isArray(node) ? node.flatMap(buttons) : !isValidElement(node) ? []
  : [...(node.type === 'button' ? [node as ReactElement<{ onClick: () => void }>] : []), ...buttons((node.props as { children?: ReactNode }).children)];
// The banner's whole markup: one paragraph, a CLOSED disclosure (no open attribute) with two lines, one text button.
const BANNER = /^<div class="notice error" role="alert"><p>([^<]*)<\/p><details><summary>Details<\/summary><p>([^<]*)<\/p><p>([^<]*)<\/p><\/details><button class="text-button">Try again<\/button><\/div>$/;
const banner = (migration: HomeMigration | null, onRetry = vi.fn()) => HomeMigrationBanner({ migration, onRetry });
beforeEach(() => { slot.state = []; invoke.mockReset(); vi.unstubAllGlobals(); });
describe('notice.S and notice.A: the snapshot, engine running', () => {
  it('notice.S: shows the one-time notice for migrated only, as a status notice with Dismiss', () => {
    expect(html(HomeMigrationNotice({ migration: outcome('migrated', 3) }))).toBe(`<div class="notice" role="status"><p>${MOVED}</p><button class="text-button">Dismiss</button></div>`);
    for (const migration of [null, undefined, 'migrated', 7, [], {}, ...['already_migrated', 'nothing_to_migrate', 'same_folder', 'conflict', 'failed', 'moved_elsewhere', 'Migrated'].map(s => outcome(s))])
      expect(html(HomeMigrationNotice({ migration: migration as HomeMigration }))).toBe('');
  });
  it('notice.A: Dismiss hides the notice for this session; nothing is stored or sent', () => {
    const [local, session] = [{ setItem: vi.fn() }, { setItem: vi.fn() }]; vi.stubGlobal('localStorage', local); vi.stubGlobal('sessionStorage', session);
    buttons(HomeMigrationNotice({ migration: outcome('migrated') }))[0].props.onClick();
    expect(html(HomeMigrationNotice({ migration: outcome('migrated') }))).toBe('');
    expect([local.setItem, session.setItem, invoke].map(spy => spy.mock.calls.length)).toEqual([0, 0, 0]);
  });
});
describe('banner.B: a stopped move', () => {
  it('says what happened, what it affects and what to do, with the Details line and status per row', () => {
    for (const [status, happened, action, detail] of ROWS)
      expect(html(banner(outcome(status))).match(BANNER)?.slice(1)).toEqual([`${happened} ${AFFECTS} ${action}`, detail, `Status: ${status}.`]);
  });
  it('any other status is the failed copy; the code is shown only as lowercase letters and underscores, at most 32', () => {
    const [, happened, action, detail] = ROWS[4];
    for (const [status, code] of [['moved_elsewhere', 'moved_elsewhere'], ['constructor', 'constructor'], ['a'.repeat(32), 'a'.repeat(32)], ['a'.repeat(33), 'Unknown'],
      ['C:\\x\\y', 'Unknown'], ['/x/y', 'Unknown'], ['Conflict', 'Unknown'], ['', 'Unknown'], ['conflict\n', 'Unknown'], ['caf\u00e9', 'Unknown']]) {
      const shown = html(banner(outcome(status))); expect(shown.match(BANNER)?.slice(1)).toEqual([`${happened} ${AFFECTS} ${action}`, detail, `Status: ${code}.`]);
      expect(shown).not.toMatch(/7|C:|\\|\/x/);  // never the file count or a path
    }
  });
  it('shows nothing without a typed outcome, and each COPY part is plain: no digit, path separator or exclamation point', () => {
    expect([html(banner(null)), Object.keys(COPY)]).toEqual(['', ROWS.map(([status]) => status)]);
    for (const { happened, action, detail } of Object.values(COPY)) expect([happened, detail, action, happened + action + detail].map((text, i) =>
      [/^[A-Z][^.]*\.$/, /^[A-Z][^.]*\.$/, /^([A-Z][^.]*\.)( [A-Z][^.]*\.)?$/, /^[^0-9/\\!]*$/][i].test(text))).toEqual([true, true, true, true]);
  });
});
describe('banner.A: Try again', () => {
  it('asks once per click and never on render', () => {
    const onRetry = vi.fn(); banner(outcome('conflict'), onRetry); const [retry] = buttons(banner(outcome('conflict'), onRetry));
    expect(onRetry).not.toHaveBeenCalled(); retry.props.onClick(); expect(onRetry).toHaveBeenCalledTimes(1);
  });
  it('App wires it to retry_home_move then one reload (a failed retry is the error notice), and the source stores, times and fetches nothing', () => {
    const app = appSource.replace(/\r\n/g, '\n');
    expect(app).toContain('<HomeMigrationBanner migration={homeStopped} onRetry={() => void retryHomeMove().then(() => window.location.reload(), reason => setError(String(reason)))} />\n      <HomeMigrationNotice migration={data?.migration} />\n      <ErrorNotice');
    expect([app.match(/retryHomeMove\(/g)?.length, app.match(/setHomeStopped\(/g)?.length]).toEqual([1, 1]);
    expect(app).toContain('})().catch(reason => { if (disposed) return; const move = stoppedMove(reason); if (move) setHomeStopped(move); else setError(String(reason)); });');
    expect(source).not.toMatch(/localStorage|sessionStorage|cookie|setTimeout|setInterval|useEffect|invoke|request\(|fetch\(|#[0-9a-f]{3,8}\b|\b(rgba?|hsla?)\(/i);
  });
  it('banner.One: a stopped move (conflict or failed) is the one error banner; App hides the inbox error only while it shows', () => {
    expect(appSource.replace(/\r\n/g, '\n')).toContain("<InboxBanner inbox={inbox} error={homeStopped ? '' : inboxError} busy={busy} ");
    for (const homeStopped of [outcome('conflict'), outcome('failed'), null]) expect(html(<>{banner(homeStopped)}{InboxBanner({ inbox: null, error: homeStopped ? '' : 'The Waypoint inbox could not be checked: x', busy: false, onReview: vi.fn(), onDismiss: vi.fn() })}</>).match(/class="notice error"/g)?.length).toBe(1);
  });
  it('banner.Layout: a stopped move renders no loading line or page body below the banner, and main stays at the top', () => {
    const app = appSource.replace(/\r\n/g, '\n'), at = (text: string) => app.indexOf(text);
    expect(app).toContain('\n      {homeStopped ? null : !connected && !error ? <p role="status">Opening the saved collection…</p>\n      : page === \'professions\' ? <ProfessionsPanel />');
    expect(at('Opening the saved collection')).toBeLessThan(at(": !data?.game ? <section className=\"welcome\">"));
    const css: string = readFileSync(new URL('./style.css', import.meta.url), 'utf8');
    expect(css).toContain('main{min-width:0;padding:0 36px 36px;max-width:1700px;width:100%;margin:0 auto}');
    expect(css).not.toMatch(/(^|[}\s])main\{[^}]*margin:auto[;}]/);
  });
});
describe('rust.R and I2: main.rs read as text (the box cannot compile it; Windows CI runs its unit tests)', () => {
  const rust: string = readFileSync(new URL('../src-tauri/src/main.rs', import.meta.url), 'utf8').replace(/\r\n/g, '\n');
  const generic = rust.indexOf('return Err(response["error"]'), branch = rust.indexOf('if let Some(error) = stopped_move(&response) {');
  it('a stopped reply marks the engine stopped and keeps it, before the generic error return', () => {
    expect(branch).toBeGreaterThan(rust.indexOf('bridge.update_active = previous_update;'));
    expect(rust.slice(branch, generic)).toBe('if let Some(error) = stopped_move(&response) {\n            bridge.stopped = true;\n            return Err(error);\n        }\n        ');
  });
  it('the only process ever ended is the stopped engine Child, by its handle, from retry_home_move', () => {
    const retry = rust.slice(rust.indexOf('async fn retry_home_move'), rust.indexOf('fn main()'));
    expect([rust.match(/\.kill\(/g)?.length, rust.match(/Command::new\(/g)?.length, rust.match(/\*slot = None/g)?.length]).toEqual([1, 1, 1]); expect(rust).not.toMatch(/taskkill|pkill|killall|\.id\(\)|\bpid\b|signal/i);
    const [guard, kill, clear] = ['if !retry_drops(slot.as_ref().map(|bridge| bridge.stopped)) { return Ok(()); }', 'let _ = bridge.child.kill(); let _ = bridge.child.wait();', '*slot = None;'].map(s => retry.indexOf(s));
    expect(0 < guard && guard < kill && kill < clear).toBe(true);
    expect(rust).toMatch(/generate_handler!\[[^\]]*\bretry_home_move\]/);
  });
});
