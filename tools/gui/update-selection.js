// AW-05: exact update selection for the connected dashboard. Pure helpers shared by app.js and the Node tests.
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.UpdateSelection = api;
})(typeof globalThis === "object" ? globalThis : this, function () {
  "use strict";
  // Preparation holds are engine results. They are never selectable and never widen into a batch.
  const HOLDS = Object.freeze(["held", "audited_with_holds"]);

  function choices(plan, preparation) {
    return plan.proposed.filter(key => !HOLDS.includes(preparation?.[key]?.status));
  }

  const NONE = Object.freeze(new Set());

  // A selected key that was ever seen held or no longer proposed is a changed choice ("stale"), like a desktop
  // selection whose identity changed. It stays stale if the hold later clears under the same plan id: only an
  // explicit row re-select (choose) or a drop removes it. Call on every snapshot and render; stale stays within selected.
  function reconcile(plan, preparation, selected, stale = NONE) {
    const eligible = choices(plan, preparation);
    return new Set([...selected].filter(key => stale.has(key) || !eligible.includes(key)));
  }

  // match(row) is the current search. Filtering decides what is shown; it never edits the selection.
  function state(plan, preparation, selected, match, stale = NONE) {
    const eligible = choices(plan, preparation);
    const shown = new Set(plan.rows.filter(match).map(row => row.key));
    const picked = eligible.filter(key => selected.has(key) && !stale.has(key));
    const excluded = [...selected].filter(key => stale.has(key) || !eligible.includes(key));
    return {
      choices: eligible,
      picked,
      shown: eligible.filter(key => shown.has(key)),
      hidden: picked.filter(key => !shown.has(key)),
      // Selected earlier, but held, no longer proposed, or changed since. Update Selected waits until each is
      // re-selected from its row (when available again) or dropped.
      excluded,
      // The changed choices that are available again: re-selecting the current release from the row includes them.
      reselectable: excluded.filter(key => eligible.includes(key)),
      canUpdateSelected: picked.length > 0 && excluded.length === 0,
    };
  }

  // Bulk selection never re-chooses a changed choice; it stays named until re-selected from its row or dropped.
  const selectAll = (selected, plan, preparation, stale = NONE) =>
    new Set([...selected, ...choices(plan, preparation).filter(key => !stale.has(key))]);
  function selectShown(selected, plan, preparation, match, stale = NONE) {
    const shown = new Set(plan.rows.filter(match).map(row => row.key));
    return new Set([...selected, ...choices(plan, preparation).filter(key => shown.has(key) && !stale.has(key))]);
  }
  function dropExcluded(selected, plan, preparation, stale = NONE) {
    const eligible = choices(plan, preparation);
    return new Set([...selected].filter(key => eligible.includes(key) && !stale.has(key)));
  }
  // The row checkbox. Checking chooses the current release (clearing a changed choice); unchecking drops the key.
  // Callers only offer it for eligible keys; its checked state is state().picked, the live choice.
  function choose(selected, stale, key, checked) {
    const next = new Set(selected), nextStale = new Set(stale);
    nextStale.delete(key);
    if (checked) next.add(key); else next.delete(key);
    return {selected: next, stale: nextStale};
  }

  // The exact keys a button submits with the reviewed plan id. "selected" never includes excluded keys.
  function batchKeys(scope, plan, preparation, selected, stale = NONE) {
    const eligible = choices(plan, preparation);
    if (scope === "all" || scope === "play") return eligible;
    if (scope.startsWith("one:")) return eligible.filter(key => key === scope.slice(4));
    const view = state(plan, preparation, selected, () => true, stale);
    return view.canUpdateSelected ? view.picked : [];
  }

  // A new plan id invalidates every earlier choice: the server only accepts keys bound to the current plan.
  function planChange(previousId, plan, selected, stale = NONE) {
    if (previousId === plan.id) return {selected, stale, cleared: []};
    return {selected: new Set(), stale: new Set(), cleared: previousId ? [...selected] : []};
  }

  // The words for the changed-choices notice. It never calls an addon unavailable once it can be updated again.
  function excludedNotice(view, nameOf = key => key) {
    const n = view.excluded.length;
    if (!n) return null;
    const back = view.reselectable;
    const gone = view.excluded.filter(key => !back.includes(key));
    const names = keys => keys.map(nameOf).join(", ");
    const parts = [];
    if (gone.length) parts.push(`No longer available to update: ${names(gone)}.`);
    if (back.length) parts.push(`Changed after you selected ${back.length === 1 ? "it" : "them"} and available to update again: `
      + `${names(back)}. The earlier choice no longer counts.`);
    const them = n === 1 ? "it" : "them";
    const fix = back.length ? `re-select the current release from ${back.length === 1 ? "its row" : "their rows"} or drop ${them}`
      : `drop ${them}`;
    return {title: `${n} selected ${n === 1 ? "addon" : "addons"} changed:`,
      message: `${parts.join(" ")} Update Selected stays off until you ${fix}.`};
  }

  const release = row => `${row.installed_version || "Installed"} → ${row.candidate_version || "no new version"}`;
  const source = row => [row.provider, row.repository || (row.project_id ? `project ${row.project_id}` : ""), row.route]
    .filter(Boolean).join(" · ");
  function entry(row, shown) {
    return {key: row.key, name: row.name, release: release(row), source: source(row), hidden: !!shown && !shown.includes(row.key)};
  }
  function review(plan, keys, shown) {
    const rows = new Map(plan.rows.map(row => [row.key, row]));
    return keys.map(key => rows.has(key) ? entry(rows.get(key), shown) : {key, name: key, release: "", source: "", hidden: true});
  }
  // One source for both visible reviews and both button labels. "all" names search-hidden releases too.
  const reviews = (plan, view) => ({selected: review(plan, view.picked, view.shown), all: review(plan, view.choices, view.shown)});
  const entryText = item => `${item.name} ${item.release} from ${item.source}`;
  const checkboxLabel = row => `Select ${row.name} update ${release(row)} from ${source(row)}`;
  function batchLabel(action, entries) {
    if (!entries.length) return `${action}: nothing to update`;
    return `${action}, ${entries.length} ${entries.length === 1 ? "addon" : "addons"}: ${entries.map(entryText).join("; ")}`;
  }
  function counts(view) {
    return `${view.picked.length} selected · ${view.shown.length} shown · ${view.hidden.length} selected outside the current search`;
  }

  // The exact release an open details dialog describes: target, source, file and whether a button can submit it.
  function detailRelease(plan, preparation, key) {
    const row = plan.rows.find(item => item.key === key);
    if (!row) return {key, release: "no update in the current plan", source: "", file: null, decision: "", status: "", eligible: false};
    return {key, release: release(row), source: source(row), file: row.candidate_file_id ?? null, decision: row.decision || "",
      status: preparation?.[key]?.status || "", eligible: choices(plan, preparation).includes(key)};
  }
  const RELEASE_FIELDS = Object.freeze(["release", "source", "file", "decision", "status", "eligible"]);
  const describe = item => `${item.release}${item.source ? ` from ${item.source}` : ""}${item.file ? ` · file ${item.file}` : ""}`
    + ` (${item.eligible ? "available to update" : "not available to update"})`;
  // null while the reviewed release is still current; otherwise both releases and the words the dialog shows.
  function detailChange(reviewed, current) {
    if (!reviewed || reviewed.key !== current.key || RELEASE_FIELDS.every(field => reviewed[field] === current[field])) return null;
    return {reviewed, current, message: `This update changed while its details were open. You reviewed ${describe(reviewed)}; `
      + `that is no longer current. The current record is ${describe(current)}.`};
  }
  // As detailChange, but also covers a refresh that drops the open package from the recorded collection (present false).
  // reviewed.name, when recorded, names the addon; the notice always replaces the stale details and offers no change.
  function detailNotice(reviewed, current, present = true) {
    if (present) return detailChange(reviewed, current);
    const name = reviewed?.name || "This addon";
    return {reviewed: reviewed || null, current: null, missing: true, title: `${name} is no longer in the collection`,
      message: `${name} is no longer in the recorded collection. `
        + (reviewed ? `You reviewed ${describe(reviewed)}; that release is no longer current. ` : "")
        + "These details are out of date, so nothing here can update it or change its source. Close this dialog and check the collection."};
  }

  return Object.freeze({HOLDS, choices, reconcile, state, selectAll, selectShown, dropExcluded, choose, batchKeys, planChange, excludedNotice,
    release, source, entry, review, reviews, checkboxLabel, batchLabel, counts, detailRelease, detailChange, detailNotice});
});
