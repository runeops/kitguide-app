import { useEffect, useState } from 'react';
import type { CooldownsView } from './cooldowns';
import { badgeFor, watchCooldowns } from './readyBadge.ts';

// A bare <b> after the label, like the Updates and Collection counts, so the existing nav count style applies.
export function ReadyCount({ view, nowMs }: { view: CooldownsView | null; nowMs: number }) {
  const badge = badgeFor(view, nowMs);
  return badge && <b title={badge.text} aria-label={badge.text}>{badge.count}</b>;
}

// Shows nothing until the file has loaded, so a slow or failing load leaves the nav as it is.
export default function ReadyBadge() {
  const [view, setView] = useState<CooldownsView | null>(null);
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => watchCooldowns(window, setView, setNow), []);
  return <ReadyCount view={view} nowMs={now} />;
}
