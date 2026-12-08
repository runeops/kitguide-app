// How old a file is, in the COPY wording: "just now", "12 min old", "3 h old", "1 day old", "2 days old".
// Only an ISO date-time with its zone is read (a zone-less one would be read as local time). A time that does not
// parse, or is more than 5 minutes ahead of now, is "age Unknown", never a blank or 0. Pure: the caller gives now.
const ISO_WITH_ZONE = /^\d{4}-\d\d-\d\dT\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:Z|[+-]\d\d:\d\d)$/;

export function ageLabel(generatedAt: string | undefined, nowMs: number): string {
  const made = typeof generatedAt === 'string' && ISO_WITH_ZONE.test(generatedAt) ? Date.parse(generatedAt) : NaN;
  if (!Number.isFinite(made) || !Number.isFinite(nowMs) || made - nowMs > 5 * 60 * 1000) return 'age Unknown';
  const seconds = Math.max(0, Math.floor((nowMs - made) / 1000));
  if (seconds < 60) return 'just now';
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min old`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} h old`;
  const days = Math.floor(seconds / 86400);
  return `${days} ${days === 1 ? 'day' : 'days'} old`;
}
