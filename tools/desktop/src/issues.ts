import type { Job, JobItem, UpdateIssue } from './api';

// AW-07: labels for the engine's typed update issues. The engine names the cause (kind), the one
// next action (action) and keeps the original evidence (message); this file only words them.
// A technical blocker is never worded as a hold: only `user_hold` says the user chose to wait.

export const issueLabel: Record<string, string> = {
  publisher_interaction: 'Publisher action needed', incompatible_artifact: 'Release file not compatible',
  ambiguous_identity: 'Exact package not confirmed', changed_files: 'Addon files changed outside Kitguide',
  dependency: 'Dependency needs attention', recovery_required: 'Recovery needed', user_hold: 'Kept by your choice',
  stale_selection: 'Selection changed', game_open: 'WoW or an addon manager is open',
  ownership: 'Folder ownership needs review', invalid_archive: 'Archive needs review', low_space: 'Not enough free space',
  storage_unavailable: 'Free space could not be checked', unknown: 'Update needs review',
};

export const issueText: Record<string, string> = {
  open_publisher: 'Open the publisher page for this exact release.',
  find_compatible_release: 'Kitguide checked this exact file and did not install it. Check for updates for a newer release, '
    + 'or choose a compatible file from the publisher. This is a check of the file, not a test in WoW.',
  choose_release: 'Choose this addon’s exact release or ZIP once with Choose release / ZIP. Kitguide does not guess between packages.',
  review_changed_files: 'Kitguide did not overwrite them. Check the named folder in your AddOns folder: restore its files, '
    + 'or keep your changes and leave this update. Then update it again from Updates.',
  review_dependencies: 'Review the required addons in Collection before retrying.',
  recover: 'Review recovery to restore the interrupted change before anything else is retried.',
  review_hold: 'You chose to keep this release as it is, so it is not retried with other updates. Select it in Updates when you want it.',
  refresh_updates: 'Check for updates, then review the current release before updating it.',
  close_game: 'Close WoW and other addon managers before retrying. Battle.net can stay open.',
  review_ownership: 'Check which addon owns the affected folders before retrying.',
  review_archive: 'Review the exact release and its ZIP before retrying.',
  free_space: 'Free space on the drive identified in the details, then retry.',
  check_storage: 'Check that the drive named in the details is connected and readable, then retry.',
  review_details: 'Read the update details before attempting another change.',
};

export const issueName = (issue: Pick<UpdateIssue, 'kind'>) => issueLabel[issue.kind] || issueLabel.unknown;

// Every recorded cause for one release, the first prerequisite first. An explicit `causes` list is
// authoritative even when empty (recovery already restored the release); only older results without
// it fall back to the recorded `issue`.
export function itemCauses(item: JobItem): UpdateIssue[] {
  if (Array.isArray(item.causes)) return item.causes;
  return item.issue ? [item.issue] : [];
}

export type PrerequisiteLine = {
  id: string; release: string; kind: string; action: string; label: string; evidence: string;
  guidance: string | null; first: boolean; also: string[]; after: string[];
};

// The engine's ordered list of what to resolve for a finished update. The first line is resolved
// first; a dependent release names the providers it waits for. There is no "retry everything".
export function prerequisiteLines(job: Job | null | undefined): PrerequisiteLine[] {
  const names = new Map((job?.items || []).map(item => [item.id, item.name || item.id]));
  return (job?.prerequisites || []).map((row, index) => ({
    id: row.id,
    release: `${row.name || names.get(row.id) || row.id}${row.from_version || row.to_version ? ` ${row.from_version || '?'} → ${row.to_version || '?'}` : ''}`,
    kind: row.kind, action: row.action, label: issueName(row),
    evidence: row.message || '', guidance: issueText[row.action] || null, first: index === 0,
    also: (row.also || []).map(kind => issueName({kind})),
    after: (row.requires || []).map(id => names.get(id) || id),
  }));
}
