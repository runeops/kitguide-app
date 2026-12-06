// AW-27: keeps keyboard focus on the list when rows or dialogs come and go (see libraryView.ts, matrix cell 3).
// Each row registers its always-enabled detail button as its focus target; targets resolve by id.
// Both focus paths (dialog close, and rows removed under a focused row control) go through returnFocusId,
// i.e. libraryView's placeRow: the row, else its surviving neighbour below, else above, else the heading.
import { useCallback, useEffect, useRef } from 'react';
import type { FocusEvent } from 'react';
import { locate, returnFocusId, rowCursor } from './libraryView';
import type { RowCursor } from './libraryView';

export function useRowFocus(ids: readonly string[]) {
  const targets = useRef(new Map<string, HTMLElement>());
  const heading = useRef<HTMLHeadingElement>(null);
  const shown = useRef(ids);
  // The row holding focus. Cleared when focus leaves the list on purpose, kept when React removes the focused row.
  const focused = useRef<RowCursor | null>(null);

  const focusRow = useCallback((origin: RowCursor | null) => {
    const id = returnFocusId(shown.current, origin);
    const target = id ? targets.current.get(id) : undefined;
    target?.focus();
    if (!target || document.activeElement !== target) heading.current?.focus();
  }, []);

  /** After a dialog closes: the invoking control if it can still take focus, else the originating row or its surviving neighbour, else the heading. */
  const restore = useCallback((invoker: HTMLElement | null, origin: RowCursor | null) => {
    if (!invoker && !origin) return;  // Initial render, or a dialog nobody opened from the page.
    if (invoker?.isConnected) {
      invoker.focus();
      if (document.activeElement === invoker) return;
    }
    focusRow(origin);
  }, [focusRow]);

  const key = ids.join('\n');
  useEffect(() => {
    shown.current = ids;
    const last = focused.current;
    if (!last) return;
    const active = document.activeElement;
    // `last` still remembers the order from when its row was last shown, so a removed row resolves by neighbours.
    if (!active || active === document.body) { focused.current = null; focusRow(last); }
    else focused.current = locate(ids, last);
  }, [key]);

  const register = (id: string) => (element: HTMLElement | null) => {
    if (!element) return;
    targets.current.set(id, element);
    return () => { if (targets.current.get(id) === element) targets.current.delete(id); };
  };

  const listProps = {
    onFocus(event: FocusEvent<HTMLElement>) {
      const id = event.target.closest('[data-row-id]')?.getAttribute('data-row-id');
      focused.current = id ? rowCursor(shown.current, id) : null;
    },
    onBlur(event: FocusEvent<HTMLElement>) {
      const left = event.target;
      if (event.currentTarget.contains(event.relatedTarget as Node | null)) return;
      // A removed row's control is disconnected by now; anything else means focus moved away deliberately.
      queueMicrotask(() => { if (left.isConnected) focused.current = null; });
    },
  };

  return { heading, register, restore, listProps };
}
