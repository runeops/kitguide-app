import { ageLabel } from './age';
import { isReady, loadCooldowns } from './cooldowns';
import type { CooldownRow, CooldownsView } from './cooldowns';

// The ready-now count on the Professions nav button. It reads the same cooldowns_view the Cooldowns table reads and
// counts rows (not characters) with the table's isReady rule. Read-only.
export const readyCount = (rows: CooldownRow[], nowSeconds: number) => rows.filter(row => isReady(row, nowSeconds)).length;

// The count's title and accessible name. The file is a snapshot, so it names its age and what it cannot know.
export function badgeText(count: number, generatedAt: string | undefined, nowMs: number): string | null {
  if (count <= 0) return null;
  return `${count} ${count === 1 ? 'cooldown' : 'cooldowns'} ready. From your cooldowns file, ${ageLabel(generatedAt, nowMs)}. `
    + 'Cooldowns you used since are not counted.';
}

// Nothing to show for no view, no file, a file the engine refused, or no ready row. The section shows errors; the nav never does.
export function badgeFor(view: CooldownsView | null, nowMs: number): { count: number; text: string } | null {
  if (!view?.found || view.error || !Array.isArray(view.rows)) return null;
  const count = readyCount(view.rows, Math.floor(nowMs / 1000));
  const text = badgeText(count, view.generated_at, nowMs);
  return text ? { count, text } : null;
}

type Target = Pick<EventTarget, 'addEventListener' | 'removeEventListener'>;

// Loads on start and on each window focus (only the latest reply counts; a failure gives null), and re-reads the
// clock every minute so a cooldown that has passed is counted without a reload. The returned function stops all of it.
export function watchCooldowns(win: Target, onView: (view: CooldownsView | null) => void, onTick: (nowMs: number) => void): () => void {
  let disposed = false, latest = 0;
  const load = () => {
    const id = ++latest;
    const show = (value: CooldownsView | null) => { if (!disposed && id === latest) { onView(value); onTick(Date.now()); } };
    loadCooldowns().then(show, () => show(null));
  };
  load();
  win.addEventListener('focus', load);
  const timer = setInterval(() => onTick(Date.now()), 60_000);
  return () => { disposed = true; win.removeEventListener('focus', load); clearInterval(timer); };
}
