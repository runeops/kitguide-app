// Step #3: the startup update check and its non-intrusive notice. The shell's check_for_update only checks; an update is
// downloaded and installed only by install_update, after the user clicks Install update. Dismiss lasts for this session.
import { invoke } from '@tauri-apps/api/core';
import { useEffect, useRef, useState } from 'react';

export type UpdatePayload = { version: string; notes: string | null; pub_date: string | null };
export type UpdateNoticeState = { status: 'idle' } | { status: 'checking' } | { status: 'dismissed' }
  | { status: 'available'; update: UpdatePayload; installing: boolean; installError: string | null };
type Command = 'check_for_update' | 'install_update';
export type UpdateNoticeController = { readonly state: UpdateNoticeState; check(): Promise<void>; install(): Promise<void>; dismiss(): void; dispose(): void };

export const INSTALL_ERROR = "Kitguide couldn't install the update. Check your connection, then try Install update again.";
const BUSY_REFUSAL = 'An addon update is still running. Wait for it to finish, then try Install update again.'; // install_update's exact refusal
export const BUSY_MESSAGE = BUSY_REFUSAL; // shown only on an exact match, as fixed text: the rejection itself is never rendered
const NOTES_MAX = 400; // the builder's MAX_NOTES; JavaScript .length, so most emoji count as two
const VERSION = /^\d{1,6}\.\d{1,6}\.\d{1,6}(?:-[0-9A-Za-z.-]{1,32})?$/;
const CONTROL = /[\u0000-\u0009\u000b-\u001f\u007f-\u009f\u200e\u200f\u202a-\u202e\u2066-\u2069\ud800-\udfff]/u; // all but \n; bidi; lone surrogates
const DATE = /^([1-9]\d{3})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.\d{1,9})?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)$/;
/** RFC 3339 with a real date and time: Date.UTC rolls Feb 30, hour 24 or second 60 over, so those don't round-trip. */
function isRfc3339(text: string): boolean {
  const f = DATE.exec(text)?.slice(1).map(Number), t = f && new Date(Date.UTC(f[0], f[1] - 1, f[2], f[3], f[4], f[5]));
  return !!f && !!t && [t.getUTCFullYear(), t.getUTCMonth() + 1, t.getUTCDate(), t.getUTCHours(), t.getUTCMinutes(), t.getUTCSeconds()].join() === f.join();
}
/** Absent (undefined or null) is null. A present field must be a string whose .length as received is at most max, then
 * non-blank with no control character, passing `valid`; otherwise undefined, which refuses the whole reply. Nothing is cut or coerced. */
function optionalText(value: unknown, max: number, valid: (text: string) => boolean): string | null | undefined {
  if (value === undefined || value === null) return null;
  if (typeof value !== 'string' || value.length > max) return undefined;
  const text = value.replace(/\r\n/g, '\n').trim();
  return text && !CONTROL.test(text) && valid(text) ? text : undefined;
}

/** The one validation point for the shell's reply: a plain object with a semver version (no leading v), else null; a
 * present notes or pub_date that is malformed, blank or oversized also gives null (fail closed, never cut). The result
 * is a new object built only from the validated fields; nothing else of the reply is kept. */
export function normalizeUpdatePayload(raw: unknown): UpdatePayload | null {
  if (typeof raw !== 'object' || raw === null || Array.isArray(raw)) return null;
  const proto: unknown = Object.getPrototypeOf(raw);
  if (proto !== Object.prototype && proto !== null) return null;
  const own = (key: string): unknown => Object.prototype.hasOwnProperty.call(raw, key) ? (raw as Record<string, unknown>)[key] : undefined;
  const version = own('version');
  if (typeof version !== 'string' || version.length > 64) return null;
  const trimmed = version.trim();
  if (!VERSION.test(trimmed)) return null;
  const notes = optionalText(own('notes'), NOTES_MAX, () => true), pub_date = optionalText(own('pub_date'), 64, isRfc3339);
  if (notes === undefined || pub_date === undefined) return null;
  return { version: trimmed, notes, pub_date };
}

/** Pure transitions over one mount. After dispose (unmount) or Dismiss, a late check or install reply changes nothing. */
export function createUpdateNoticeController(call: (command: Command) => Promise<unknown>, publish: (state: UpdateNoticeState) => void): UpdateNoticeController {
  let state: UpdateNoticeState = { status: 'idle' }, active = true, checked = false;
  const set = (next: UpdateNoticeState) => { if (active) { state = next; publish(next); } };
  return {
    get state() { return state; },
    async check() {
      if (!active || checked) return;
      checked = true; set({ status: 'checking' });
      let update: UpdatePayload | null = null;
      try { update = normalizeUpdatePayload(await call('check_for_update')); } catch { /* offline, timeout or a manifest error: stay silent */ }
      if (state.status === 'checking') set(update ? { status: 'available', update, installing: false, installError: null } : { status: 'idle' });
    },
    async install() {
      if (!active || state.status !== 'available' || state.installing) return; // one install at a time
      const { update } = state;
      set({ status: 'available', update, installing: true, installError: null });
      try { await call('install_update'); } catch (error) {
        const busy = (error instanceof Error ? error.message : error) === BUSY_REFUSAL; // whole value only, never a substring
        if (state.status === 'available' && state.installing) set({ status: 'available', update, installing: false, installError: busy ? BUSY_MESSAGE : INSTALL_ERROR });
      }
    },
    dismiss() { if (!(state.status === 'available' && state.installing)) set({ status: 'dismissed' }); },
    dispose() { active = false; },
  };
}

/** Checks once, in the background, after mount. Suppressed (a stopped move) disposes the controller and hides the notice. */
export function useUpdateNotice(suppressed: boolean) {
  const [state, setState] = useState<UpdateNoticeState>({ status: 'idle' });
  const controller = useRef<UpdateNoticeController | null>(null);
  useEffect(() => {
    if (suppressed) return;
    const current = controller.current = createUpdateNoticeController(command => invoke(command), setState);
    void current.check();
    return () => current.dispose();
  }, [suppressed]);
  return { state, install: () => void controller.current?.install(), dismiss: () => controller.current?.dismiss() };
}

export function UpdateNoticeView({ suppressed = false, state, onInstall, onDismiss }: { suppressed?: boolean; state: UpdateNoticeState; onInstall: () => void; onDismiss: () => void }) {
  if (suppressed || state.status !== 'available') return null;
  const { update, installing, installError } = state;
  return <div className="notice" role="status"><p>Kitguide {update.version} is available.</p>{update.notes && <p>{update.notes.split('\n').flatMap((line, index) => index === 0 ? [line] : [<br key={index} />, line])}</p>}{installError && <p>{installError}</p>}
    <button disabled={installing} onClick={onInstall}>{installing ? 'Installing update…' : 'Install update'}</button>
    <button className="text-button" disabled={installing} onClick={onDismiss}>Dismiss</button></div>;
}

export function UpdateNotice({ suppressed = false }: { suppressed?: boolean }) {
  const { state, install, dismiss } = useUpdateNotice(suppressed);
  return <UpdateNoticeView suppressed={suppressed} state={state} onInstall={install} onDismiss={dismiss} />;
}
