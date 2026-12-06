// AW-07: wording for the engine's typed issues (tools/portable_steward/issues.py) in the connected dashboard.
// The engine names the cause (kind), the next action (action) and keeps the evidence (message); this only labels them.
// It also lays out a finished shared/native update result: what to resolve first, then each release's own result.
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.UpdateIssues = api;
})(typeof globalThis === "object" ? globalThis : this, function () {
  "use strict";
  // A technical blocker is never worded as a hold: only user_hold says the user chose to wait.
  const LABELS = Object.freeze({
    publisher_interaction: "Publisher action needed", incompatible_artifact: "Release file not compatible",
    ambiguous_identity: "Exact package not confirmed", changed_files: "Addon files changed outside Kitguide",
    dependency: "Dependency needs attention", recovery_required: "Recovery needed", user_hold: "Kept by your choice",
    stale_selection: "Selection changed", game_open: "WoW or an addon manager is open",
    ownership: "Folder ownership needs review", invalid_archive: "Archive needs review", low_space: "Not enough free space",
    storage_unavailable: "Free space could not be checked", unknown: "Action needs review",
  });
  const NEXT = Object.freeze({
    open_publisher: "Open the publisher page for this exact release and import its ZIP.",
    find_compatible_release: "Nothing was installed from this file. Look for a newer release or a compatible file from the publisher. This is a check of the file, not a test in WoW.",
    choose_release: "Choose this addon's exact release or ZIP once. Kitguide does not guess between packages.",
    review_changed_files: "Kitguide did not overwrite them. Check the named folder in your AddOns folder, restore its files or keep your changes, then try again.",
    review_dependencies: "Install or update the required addons first, then try again.",
    recover: "Recover the interrupted change before making another one.",
    review_hold: "You chose to keep this release as it is. Choose it again when you want it.",
    refresh_updates: "Check for updates, then review the current release.",
    close_game: "Close WoW and other addon managers, then try again. Battle.net can stay open.",
    review_ownership: "Check which addon owns the affected folder before trying again.",
    review_archive: "Download the exact release again or choose the matching ZIP.",
    free_space: "Free space on the drive named above, then try again.",
    check_storage: "Check that the drive named above is connected and readable, then try again.",
    review_details: "Read the details above before trying another change.",
  });

  // {label, next, evidence} for a typed issue, or null when there is none. Never a generic fallback for a typed cause.
  function describe(issue) {
    if (!issue || typeof issue !== "object" || typeof issue.kind !== "string") return null;
    return {label: LABELS[issue.kind] || LABELS.unknown, next: NEXT[issue.action] || NEXT.review_details,
      evidence: typeof issue.message === "string" ? issue.message : ""};
  }

  // A release that nothing of its own blocks (the engine's `retry`); never worded as a failure or a hold.
  const RETRY = "Nothing blocked this release itself. Select it again in Updates to update it.";
  const STATES = Object.freeze({blocked: "Blocked", untouched: "Not started", interrupted: "Interrupted",
    manual_required: "Manual download needed"});
  const text = value => typeof value === "string" ? value : "";
  const release = row => `${text(row.name) || text(row.key) || text(row.id)}${row.from_version || row.to_version
    ? ` ${text(row.from_version) || "?"} → ${text(row.to_version) || "?"}` : ""}`;
  const label = kind => LABELS[kind] || LABELS.unknown;

  // Every cause still in the way of one release, the first prerequisite first. An explicit `causes`
  // array is authoritative even when empty (recovery already restored it); only an older result
  // without it falls back to the recorded `issue`. Same rule as the native app's itemCauses.
  function itemCauses(item) {
    if (!item || typeof item !== "object") return [];
    const causes = Array.isArray(item.causes) ? item.causes : item.issue ? [item.issue] : [];
    return causes.filter(cause => cause && typeof cause === "object" && typeof cause.kind === "string");
  }

  // The engine's ordered "what to resolve first" for a finished update. The first line is resolved
  // first; a dependent release names the providers it waits for, by name when the result lists them.
  function prerequisiteLines(result) {
    const items = Array.isArray(result?.items) ? result.items : [];
    const names = new Map(items.map(item => [item.id, text(item.name) || text(item.key) || item.id]));
    const rows = Array.isArray(result?.prerequisites) ? result.prerequisites : [];
    return rows.filter(row => row && typeof row.kind === "string").map((row, index) => ({
      id: row.id, release: release({...row, name: row.name || names.get(row.id)}), kind: row.kind, action: row.action,
      label: label(row.kind), evidence: text(row.message), next: NEXT[row.action] || NEXT.review_details,
      first: index === 0, also: (Array.isArray(row.also) ? row.also : []).map(label),
      after: (Array.isArray(row.requires) ? row.requires : []).map(id => names.get(id) || id),
    }));
  }

  // One line per release in the result: committed releases are only marked installed; an unfinished
  // release carries its own cause(s), original evidence and next action from the engine. An unfinished
  // release with no remaining cause keeps its own message as `evidence` (never a leftover issue's).
  function releaseLines(result) {
    const items = Array.isArray(result?.items) ? result.items : [];
    return items.filter(item => item && typeof item === "object").map(item => {
      const installed = item.state === "installed" || item.next_action === "none";
      const causes = installed ? [] : itemCauses(item);
      const first = causes[0];
      const next = first ? NEXT[first.action] || NEXT.review_details
        : installed ? "" : item.next_action === "retry" ? RETRY : NEXT[item.next_action] || "";
      return {id: item.id, key: item.key || item.id, release: release(item), installed,
        label: installed ? item.state === "installed" ? "Installed" : "Installed (verified after the interruption)"
          : first ? label(first.kind) : STATES[item.state] || "Not finished",
        causes: causes.map(cause => ({kind: cause.kind, label: label(cause.kind),
          evidence: text(cause.message) || (cause === first ? text(item.message) : "")})),
        evidence: installed || first ? "" : text(item.message), next};
    });
  }

  // The finished shared/native update result for the dashboard, or null for a result without releases
  // (a legacy or phase-only job). The headline is the first prerequisite when there is one; the saved
  // top-level issue is only used when the result carries no ordered prerequisites.
  function unfinished(result) {
    if (!result || typeof result !== "object" || !(Array.isArray(result.items) || Array.isArray(result.prerequisites))) return null;
    const prerequisites = prerequisiteLines(result), releases = releaseLines(result);
    const top = prerequisites[0];
    const headline = top ? {label: top.label, next: top.next, evidence: top.evidence, release: top.release}
      : describe(result.issue);
    return {headline, prerequisites, releases};
  }

  const esc = value => String(value ?? "").replace(/[&<>"']/g, ch => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[ch]));
  const nextStep = next => next ? `<p class="job-next"><strong>Next step</strong> · ${esc(next)}</p>` : "";

  // The dashboard markup for unfinished(): the ordered prerequisites, then every release's own result.
  // Reuses the job-items / job-next styles. An installed release gets no blocker and no next step.
  function renderUnfinished(view) {
    if (!view) return "";
    const first = view.prerequisites.length ? `<details class="job-items job-resolve" open><summary>What to resolve first</summary><ol>${view.prerequisites.map(row =>
      `<li data-kind="${esc(row.kind)}"${row.first ? " data-first" : ""}><div><strong>${esc(row.release)}</strong><span>${esc(row.label)}${row.first ? " · Resolve this first" : ""}</span></div>
        ${row.evidence ? `<small>${esc(row.evidence)}</small>` : ""}${nextStep(row.next)}
        ${row.also.length ? `<small>Also: ${esc(row.also.join(", "))}</small>` : ""}
        ${row.after.length ? `<small>Resolve ${esc(row.after.join(", "))} before this release.</small>` : ""}</li>`).join("")}</ol></details>` : "";
    const releases = view.releases.length ? `<details class="job-items" open><summary>Per-release results</summary><ul>${view.releases.map(row =>
      `<li data-state="${row.installed ? "installed" : "unfinished"}"><div><strong>${esc(row.release)}</strong><span>${esc(row.label)}</span></div>
        ${row.causes.map((cause, index) => index === 0 ? cause.evidence ? `<small>${esc(cause.evidence)}</small>` : ""
          : `<small>${esc(cause.label)}${cause.evidence ? ` · ${esc(cause.evidence)}` : ""}</small>`).join("")}${row.evidence ? `<small>${esc(row.evidence)}</small>` : ""}${nextStep(row.next)}</li>`).join("")}</ul></details>` : "";
    return first + releases;
  }

  return Object.freeze({LABELS, NEXT, RETRY, describe, itemCauses, prerequisiteLines, releaseLines, unfinished, renderUnfinished});
});
