import { beforeEach, describe, expect, it, vi } from 'vitest';
import { isValidElement } from 'react';
import type { ReactElement, ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import type { WaypointInbox } from './api';

// The bridge is replaced by a scripted reply queue. It does no filtering of its own: which files
// are new is decided by the Python engine (tests/test_feature_exchange.py). These tests cover the
// production wiring App.tsx uses: watchInbox, dismissInbox and the banner.
const request = vi.hoisted(() => vi.fn());
vi.mock('./api', () => ({ request }));

import InboxBanner, { discardStaleDraft, dismissInbox, watchInbox } from './InboxBanner';

const A = 'a'.repeat(64);
const B = 'b'.repeat(64);
const inbox = (...files: { name: string; sha256: string; error?: string }[]): WaypointInbox =>
  ({ count: files.length, path: 'C:\\Users\\Example\\Downloads\\Waypoint', open_sha256: '', files: files.map(file => ({ error: '', ...file })) });
const opened = (value: WaypointInbox, sha256: string): WaypointInbox => ({ ...value, open_sha256: sha256 });
const flush = () => new Promise(resolve => setTimeout(resolve, 0));

function harness() {
  const win = new EventTarget();
  const doc = Object.assign(new EventTarget(), { visibilityState: 'visible' as DocumentVisibilityState });
  const shown: (WaypointInbox | null)[] = [];
  const errors: string[] = [];
  const stop = watchInbox(win, doc, value => shown.push(value), message => errors.push(message));
  return { win, doc, shown, errors, stop };
}

function findButton(node: ReactNode, label: string): ReactElement<{ onClick: () => void }> | null {
  if (Array.isArray(node)) {
    for (const child of node) {
      const found = findButton(child, label);
      if (found) return found;
    }
    return null;
  }
  if (!isValidElement<{ children?: ReactNode; onClick?: () => void }>(node)) return null;
  if (node.type === 'button' && node.props.children === label) return node as ReactElement<{ onClick: () => void }>;
  if (typeof node.type === 'function') return findButton((node.type as (props: object) => ReactNode)(node.props), label);
  return findButton(node.props.children, label);
}

beforeEach(() => {
  request.mockReset();
});

describe('Waypoint inbox wiring', () => {
  it('scans on start, on focus and when the window becomes visible, and stops after cleanup', async () => {
    request.mockResolvedValueOnce(inbox()).mockResolvedValueOnce(inbox({ name: 'feature-plan-proposals.json', sha256: A }))
      .mockResolvedValueOnce(inbox({ name: 'feature-plan-proposals.json', sha256: A }, { name: 'waypoint-suggestions.json', sha256: B }));
    const view = harness();
    await flush();
    expect(view.shown.map(item => item?.count)).toEqual([0]);
    view.win.dispatchEvent(new Event('focus'));
    await flush();
    view.doc.visibilityState = 'hidden';
    view.doc.dispatchEvent(new Event('visibilitychange'));
    await flush();
    view.doc.visibilityState = 'visible';
    view.doc.dispatchEvent(new Event('visibilitychange'));
    await flush();
    expect(request.mock.calls).toEqual([['waypoint_inbox'], ['waypoint_inbox'], ['waypoint_inbox']]);
    expect(view.shown.map(item => item?.count)).toEqual([0, 1, 2]);
    expect(view.errors).toEqual(['', '', '']);
    view.stop();
    view.win.dispatchEvent(new Event('focus'));
    await flush();
    expect(request).toHaveBeenCalledTimes(3);
  });

  it('shows a failed scan as an error instead of hiding it, and keeps the last banner', async () => {
    request.mockResolvedValueOnce(inbox({ name: 'feature-plan-proposals.json', sha256: A })).mockRejectedValueOnce(new Error('engine stopped'));
    const view = harness();
    await flush();
    view.win.dispatchEvent(new Event('focus'));
    await flush();
    expect(view.shown.map(item => item?.count)).toEqual([1]);
    expect(view.errors[1]).toContain('engine stopped');
    const markup = renderToStaticMarkup(<InboxBanner inbox={view.shown[0]} error={view.errors[1]} busy={false} onReview={() => {}} onDismiss={() => {}} />);
    expect(markup).toContain('New Waypoint proposals (1)');
    expect(markup).toContain('role="alert"');
    expect(markup).toContain('The Waypoint inbox could not be checked');
    expect(markup).toContain('engine stopped');
    expect(renderToStaticMarkup(<InboxBanner inbox={null} error="The Waypoint inbox could not be checked: x" busy={false} onReview={() => {}} onDismiss={() => {}} />))
      .toContain('could not be checked');
  });

  it('Dismiss sends only the open draft\'s file, never a waiting file the user has not opened', async () => {
    request.mockResolvedValue(inbox());
    // Re-check 2, D: after a partial accept the banner shows the open file and a waiting one.
    const shown = opened(inbox({ name: 'feature-plan-proposals-a.json', sha256: B }, { name: 'feature-plan-proposals-b.json', sha256: A }), A);
    await dismissInbox(shown);
    expect(request).toHaveBeenLastCalledWith('waypoint_inbox_dismiss', { sha256: [A] });
    await dismissInbox(inbox({ name: 'feature-plan-proposals.json', sha256: A }));
    expect(request).toHaveBeenLastCalledWith('waypoint_inbox_dismiss', { sha256: [] });
    // An open draft whose file is no longer in the banner has nothing to dismiss.
    await dismissInbox(opened(inbox({ name: 'feature-plan-proposals.json', sha256: B }), A));
    expect(request).toHaveBeenLastCalledWith('waypoint_inbox_dismiss', { sha256: [] });
  });
});

describe('Waypoint inbox banner', () => {
  it('shows the count and Review for new files, and Dismiss only while a draft from one of them is open', () => {
    const onDismiss = vi.fn();
    const onReview = vi.fn();
    const waiting = <InboxBanner inbox={inbox({ name: 'feature-plan-proposals.json', sha256: A })} error="" busy={false} onReview={onReview} onDismiss={onDismiss} />;
    expect(renderToStaticMarkup(waiting)).toContain('New Waypoint proposals (1)');
    expect(findButton(waiting, 'Dismiss')).toBeNull();
    const element = <InboxBanner inbox={opened(inbox({ name: 'feature-plan-proposals.json', sha256: A }, { name: 'feature-plan-proposals-2.json', sha256: B }), A)} error="" busy={false} onReview={onReview} onDismiss={onDismiss} />;
    const markup = renderToStaticMarkup(element);
    expect(markup).toContain('New Waypoint proposals (2)');
    expect(markup).toContain('feature-plan-proposals.json is open as your draft');
    findButton(element, 'Dismiss')!.props.onClick();
    findButton(element, 'Review')!.props.onClick();
    expect(onDismiss).toHaveBeenCalledTimes(1);
    expect(onReview).toHaveBeenCalledTimes(1);
  });

  it('says plainly when the open draft is stale and offers Discard stale draft, even with no new files', () => {
    const onDiscard = vi.fn();
    const stale = { id: 'd1', reason: 'Your open draft is out of date.' };
    const element = <InboxBanner inbox={inbox()} error="" busy={false} staleDraft={stale} onDiscard={onDiscard} onReview={() => {}} onDismiss={() => {}} />;
    const markup = renderToStaticMarkup(element);
    expect(markup).toContain('Your open draft is out of date.');
    expect(markup).not.toContain('Accept the rows');
    findButton(element, 'Discard stale draft')!.props.onClick();
    expect(onDiscard).toHaveBeenCalledTimes(1);
    expect(findButton(<InboxBanner inbox={inbox()} error="" busy={false} staleDraft={null} onDiscard={onDiscard} onReview={() => {}} onDismiss={() => {}} />, 'Discard stale draft')).toBeNull();
  });

  it('Discard sends the stale draft id through Review, so nothing else is marked seen', async () => {
    request.mockResolvedValue({});
    await discardStaleDraft('rev1', 'd1');
    expect(request).toHaveBeenLastCalledWith('waypoint_inbox_review', { revision: 'rev1', discard_draft: 'd1' });
  });

  it('renders nothing with no new files and no error', () => {
    expect(renderToStaticMarkup(<InboxBanner inbox={inbox()} error="" busy={false} onReview={() => {}} onDismiss={() => {}} />)).toBe('');
    expect(renderToStaticMarkup(<InboxBanner inbox={null} error="" busy={false} onReview={() => {}} onDismiss={() => {}} />)).toBe('');
  });

  it('lists each invalid file with its reason next to the good one', () => {
    const markup = renderToStaticMarkup(<InboxBanner inbox={inbox(
      { name: 'feature-plan-proposals.json', sha256: A },
      { name: 'feature-plan-proposals-op.json', sha256: B, error: 'A proposal uses an unknown operation.' },
      { name: 'feature-plan-proposals-deep.json', sha256: 'c'.repeat(64), error: 'This file is nested too deeply to read.' },
    )} error="" busy={false} onReview={() => {}} onDismiss={() => {}} />);
    expect(markup).toContain('New Waypoint proposals (3)');
    expect(markup).toContain('feature-plan-proposals-op.json: A proposal uses an unknown operation.');
    expect(markup).toContain('feature-plan-proposals-deep.json: This file is nested too deeply to read.');
    expect(markup).not.toContain('feature-plan-proposals.json:');
  });

  it('shows the reasons from the last Review once, even after those files were marked seen', () => {
    const onClearNotes = vi.fn();
    const notes = [
      { name: 'feature-plan-proposals-empty.json', error: 'This file is empty: it has no proposals. Nothing was changed.' },
      { name: 'feature-plan-proposals-op.json', error: 'A proposal uses an unknown operation.' },
    ];
    const element = <InboxBanner inbox={inbox()} error="" busy={false} notes={notes} onClearNotes={onClearNotes} onReview={() => {}} onDismiss={() => {}} />;
    const markup = renderToStaticMarkup(element);
    expect(markup).toContain('feature-plan-proposals-empty.json: This file is empty: it has no proposals.');
    expect(markup).toContain('feature-plan-proposals-op.json: A proposal uses an unknown operation.');
    expect(markup).not.toContain('New Waypoint proposals');
    findButton(element, 'Got it')!.props.onClick();
    expect(onClearNotes).toHaveBeenCalledTimes(1);
    // Once cleared, the banner has nothing left to show.
    expect(renderToStaticMarkup(<InboxBanner inbox={inbox()} error="" busy={false} notes={[]} onClearNotes={onClearNotes} onReview={() => {}} onDismiss={() => {}} />)).toBe('');
  });
});
