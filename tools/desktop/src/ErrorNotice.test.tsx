import { describe, expect, it, vi } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
const invoke = vi.hoisted(() => vi.fn());
vi.mock('@tauri-apps/api/core', () => ({ invoke }));

import { request } from './api';
import ErrorNotice from './ErrorNotice';

// KG-01c re-plan R2: Library.read() refuses with issue_kind "installation_changed" while another collection file
// records a recovery that may be this installation's (tests/test_kg01c_collection_hold.py). Desktop.snapshot() reads
// the library, the bridge replies {ok: false, error: str(error)} and the host rejects with that plain string, which
// App.tsx's load and refresh paths pass to setError(String(reason)) and so to this notice.
const HOLD = 'An interrupted change is recorded in another Kitguide collection file that is, or may be, for this game '
  + `folder (${'a'.repeat(64)}.json in C:\\Example\\libraries; recorded folder: `
  + 'C:\\Games\\WoW Forever\\_forever_). Game files are held. Open Kitguide the way that collection was opened and '
  + 'finish its recovery, or move that file away, then reopen Kitguide.';

const text = (html: string) => html.replace(/<[^>]+>/g, '').replace(/&#x27;/g, "'").replace(/&amp;/g, '&');

describe('ErrorNotice', () => {
  it('shows the installation_changed hold from a refused snapshot as an alert, word for word', async () => {
    invoke.mockRejectedValueOnce(HOLD);
    let caught: unknown;
    try { await request('snapshot'); } catch (reason) { caught = reason; }
    expect(invoke).toHaveBeenCalledWith('request', { action: 'snapshot', payload: {} });
    const html = renderToStaticMarkup(<ErrorNotice error={String(caught)} onDismiss={() => {}}/>);
    expect(html).toMatch(/^<div class="notice error" role="alert">/);
    expect(text(html)).toBe(`${HOLD}×`);
    expect(html).toContain('aria-label="Dismiss error"');
    expect(html).not.toMatch(/addonwell/i);
  });

  it('shows nothing when there is no error', () => {
    expect(renderToStaticMarkup(<ErrorNotice error="" onDismiss={() => {}}/>)).toBe('');
  });

  it('dismisses through the handler App.tsx passes', () => {
    const onDismiss = vi.fn();
    const element = ErrorNotice({ error: HOLD, onDismiss });
    const button = (element!.props as { children: [string, { props: { onClick: () => void } }] }).children[1];
    button.props.onClick();
    expect(onDismiss).toHaveBeenCalledOnce();
  });
});
