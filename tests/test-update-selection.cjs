// AW-05: the connected dashboard submits exactly the reviewed keys; filters and holds never widen a batch.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const S = require("../tools/gui/update-selection.js");

const longVersion = "v11.0.2-forever-release-candidate-build-20261126-with-an-unusually-long-label";
const row = (key, extra = {}) => ({key, name: key[0].toUpperCase() + key.slice(1), decision: "proposed", installed_version: "1.0",
  candidate_version: "2.0", provider: "GitHub", repository: `author/${key}`, project_id: null, route: "instawow:forever-live", ...extra});
const plan = {
  id: "a".repeat(64),
  proposed: ["alpha", "bravo", "charlie", "delta"],
  rows: [
    row("alpha"),
    // A manual publisher route and the internal instawow batch remain one selection.
    row("bravo", {provider: "CurseForge", repository: null, project_id: 4321, route: "Manual publisher archive", candidate_version: "3.1"}),
    row("charlie", {candidate_version: longVersion}),
    row("delta"),
    row("echo", {decision: "held", candidate_version: "9.9"}),
  ],
};
// Explicit preparation holds: delta could not be prepared; echo was never proposed.
const preparation = {delta: {status: "held"}, charlie: {status: "audited"}};
const search = text => item => JSON.stringify(item).toLowerCase().includes(text.toLowerCase());
const all = () => true;

// Holds never become choices, and select-all or select-shown cannot widen into them.
assert.deepEqual(S.choices(plan, preparation), ["alpha", "bravo", "charlie"]);
assert.deepEqual(S.choices(plan, {...preparation, alpha: {status: "audited_with_holds"}}), ["bravo", "charlie"]);
assert.deepEqual([...S.selectAll(new Set(), plan, preparation)], ["alpha", "bravo", "charlie"]);
assert.deepEqual([...S.selectShown(new Set(), plan, preparation, search("delta"))], []);
assert.deepEqual([...S.selectShown(new Set(), plan, preparation, search("echo"))], []);

// Select shown adds visible eligible rows only and keeps hidden choices.
let selected = S.selectShown(new Set(["charlie"]), plan, preparation, search("bravo"));
assert.deepEqual([...selected].sort(), ["bravo", "charlie"]);
let view = S.state(plan, preparation, selected, search("bravo"));
assert.deepEqual(view.hidden, ["charlie"]);
assert.equal(S.counts(view), "2 selected · 1 shown · 1 selected outside the current search");

// Changing the search never edits the selection or the submitted keys.
for (const text of ["", "alpha", "zzz", "curseforge", "manual"]) {
  view = S.state(plan, preparation, selected, search(text));
  assert.deepEqual(view.picked, ["bravo", "charlie"]);
  assert.deepEqual(S.batchKeys("selected", plan, preparation, selected), ["bravo", "charlie"]);
}

// All filtered out: counts stay honest and Update Selected submits exactly the hidden choices.
view = S.state(plan, preparation, selected, search("no such addon"));
assert.deepEqual(view.shown, []);
assert.equal(S.counts(view), "2 selected · 0 shown · 2 selected outside the current search");
assert.equal(view.canUpdateSelected, true);
assert.deepEqual(S.review(plan, view.picked, view.shown).map(item => [item.key, item.hidden]), [["bravo", true], ["charlie", true]]);

// Review, accessible labels and submitted keys agree, including the manual route and a long version label.
selected = S.selectAll(new Set(), plan, preparation);
view = S.state(plan, preparation, selected, all);
const entries = S.review(plan, view.picked, view.shown);
const keys = S.batchKeys("selected", plan, preparation, selected);
assert.deepEqual(entries.map(item => item.key), keys);
assert.deepEqual(keys, ["alpha", "bravo", "charlie"]);
assert.deepEqual(S.batchKeys("all", plan, preparation, new Set()), keys);
assert.deepEqual(S.batchKeys("one:bravo", plan, preparation, new Set()), ["bravo"]);
assert.deepEqual(S.batchKeys("one:delta", plan, preparation, new Set()), []);
const label = S.batchLabel("Update Selected", entries);
assert.equal(label, "Update Selected, 3 addons: Alpha 1.0 → 2.0 from GitHub · author/alpha · instawow:forever-live; "
  + "Bravo 1.0 → 3.1 from CurseForge · project 4321 · Manual publisher archive; "
  + `Charlie 1.0 → ${longVersion} from GitHub · author/charlie · instawow:forever-live`);
for (const item of entries) {
  assert.ok(label.includes(`${item.name} ${item.release} from ${item.source}`));
  assert.ok(S.checkboxLabel(plan.rows.find(r => r.key === item.key)).endsWith(`${item.release} from ${item.source}`));
}

// With a search active, the visible Update All review names every release Update All and Update all & play submit,
// including search-hidden ones with their versions and sources; Update Selected keeps its own exact list.
const onlyBravo = new Set(["bravo"]);
const searched = S.state(plan, preparation, onlyBravo, search("bravo"));
const both = S.reviews(plan, searched);
assert.deepEqual(both.all.map(item => item.key), S.batchKeys("all", plan, preparation, onlyBravo));
assert.deepEqual(both.all.map(item => item.key), S.batchKeys("play", plan, preparation, onlyBravo));
assert.deepEqual(both.selected.map(item => item.key), S.batchKeys("selected", plan, preparation, onlyBravo));
assert.deepEqual(both.selected.map(item => [item.key, item.hidden]), [["bravo", false]]);
assert.deepEqual(both.all.map(item => [item.key, item.hidden]), [["alpha", true], ["bravo", false], ["charlie", true]]);
assert.deepEqual(both.all.find(item => item.key === "charlie"),
  {key: "charlie", name: "Charlie", release: `1.0 → ${longVersion}`, source: "GitHub · author/charlie · instawow:forever-live", hidden: true});
const allLabel = S.batchLabel("Update All", both.all);
for (const item of both.all) assert.ok(allLabel.includes(`${item.name} ${item.release} from ${item.source}`), item.key);
assert.ok(!both.all.some(item => ["delta", "echo"].includes(item.key)));

// A choice that becomes held while selected is visible and blocks Update Selected until dropped; nothing is substituted.
const later = {...preparation, bravo: {status: "audited_with_holds"}};
view = S.state(plan, later, selected, all);
assert.deepEqual(view.excluded, ["bravo"]);
assert.equal(view.canUpdateSelected, false);
assert.deepEqual(S.batchKeys("selected", plan, later, selected), []);
const dropped = S.dropExcluded(selected, plan, later);
assert.deepEqual([...dropped], ["alpha", "charlie"]);
assert.deepEqual(S.batchKeys("selected", plan, later, dropped), ["alpha", "charlie"]);
assert.deepEqual(S.excludedNotice(view, key => key.toUpperCase()), {title: "1 selected addon changed:",
  message: "No longer available to update: BRAVO. Update Selected stays off until you drop it."});
assert.equal(S.excludedNotice(S.state(plan, preparation, selected, all)), null);

// The hold clears under the same plan id: the earlier choice stays a changed choice, like a desktop stale identity.
// Seen while held, reconcile records bravo as stale; restoring the original preparation does not revive it.
let stale = S.reconcile(plan, later, selected, new Set());
assert.deepEqual([...stale], ["bravo"]);
for (const hold of ["held", "audited_with_holds"]) {
  const seen = S.reconcile(plan, {...preparation, bravo: {status: hold}}, selected, new Set());
  assert.deepEqual([...S.reconcile(plan, preparation, selected, seen)], ["bravo"], hold);
  assert.deepEqual(S.batchKeys("selected", plan, preparation, selected, seen), [], hold);
}
stale = S.reconcile(plan, preparation, selected, stale);
assert.deepEqual([...stale], ["bravo"]);
view = S.state(plan, preparation, selected, all, stale);
assert.deepEqual(view.choices, ["alpha", "bravo", "charlie"]);
assert.deepEqual(view.picked, ["alpha", "charlie"]);
assert.deepEqual(view.excluded, ["bravo"]);
assert.deepEqual(view.reselectable, ["bravo"]);
assert.equal(view.canUpdateSelected, false);
assert.deepEqual(S.batchKeys("selected", plan, preparation, selected, stale), []);
assert.deepEqual(S.reviews(plan, view).selected.map(item => item.key), ["alpha", "charlie"]);
// The notice names it as changed and available again, never only "no longer available".
let notice = S.excludedNotice(view, key => key.toUpperCase());
assert.deepEqual(notice, {title: "1 selected addon changed:", message: "Changed after you selected it and available to update "
  + "again: BRAVO. The earlier choice no longer counts. Update Selected stays off until you re-select the current release from "
  + "its row or drop it."});
assert.ok(!notice.message.includes("No longer available"));
// Mixed: one still held, one available again.
const mixed = S.state(plan, {...preparation, alpha: {status: "held"}}, selected, all, stale);
assert.deepEqual(S.excludedNotice(mixed).message, "No longer available to update: alpha. Changed after you selected it and "
  + "available to update again: bravo. The earlier choice no longer counts. Update Selected stays off until you re-select the "
  + "current release from its row or drop them.");
// Update All and Update all & play still submit every currently eligible key, stale choices included.
assert.deepEqual(S.batchKeys("all", plan, preparation, selected, stale), ["alpha", "bravo", "charlie"]);
assert.deepEqual(S.batchKeys("play", plan, preparation, selected, stale), ["alpha", "bravo", "charlie"]);
assert.deepEqual(S.batchKeys("one:bravo", plan, preparation, selected, stale), ["bravo"]);

// Select all and Select shown after the hold clears do not revive the changed choice.
for (const bulk of [S.selectAll(selected, plan, preparation, stale), S.selectShown(selected, plan, preparation, all, stale),
  S.selectAll(new Set(["bravo"]), plan, preparation, new Set(["bravo"])),
  S.selectShown(new Set(["bravo"]), plan, preparation, search("bravo"), new Set(["bravo"]))]) {
  const bulkStale = S.reconcile(plan, preparation, bulk, stale);
  assert.ok(bulkStale.has("bravo"));
  assert.ok(!S.state(plan, preparation, bulk, all, bulkStale).picked.includes("bravo"));
  assert.ok(!S.batchKeys("selected", plan, preparation, bulk, bulkStale).includes("bravo"));
}
assert.deepEqual([...S.selectAll(new Set(), plan, preparation, new Set(["bravo"]))], ["alpha", "charlie"]);

// The row checkbox re-selects exactly the current release; unchecking drops the key and its changed state.
let chosen = S.choose(selected, stale, "bravo", true);
assert.deepEqual([...chosen.stale], []);
view = S.state(plan, preparation, chosen.selected, all, chosen.stale);
assert.deepEqual(view.picked, ["alpha", "bravo", "charlie"]);
assert.equal(view.canUpdateSelected, true);
assert.deepEqual(S.batchKeys("selected", plan, preparation, chosen.selected, chosen.stale), ["alpha", "bravo", "charlie"]);
// Re-selecting one stale key leaves another stale key changed.
chosen = S.choose(new Set(["alpha", "bravo"]), new Set(["alpha", "bravo"]), "bravo", true);
assert.deepEqual(S.batchKeys("selected", plan, preparation, chosen.selected, chosen.stale), []);
assert.deepEqual(S.state(plan, preparation, chosen.selected, all, chosen.stale).picked, ["bravo"]);
chosen = S.choose(selected, stale, "bravo", false);
assert.deepEqual([...chosen.selected], ["alpha", "charlie"]);
assert.deepEqual([...chosen.stale], []);
assert.deepEqual(S.batchKeys("selected", plan, preparation, chosen.selected, chosen.stale), ["alpha", "charlie"]);
// The inputs are not mutated.
assert.deepEqual([...stale], ["bravo"]);

// Drop changed choices removes the stale key and Update Selected proceeds with the remaining live choices.
const afterDrop = S.dropExcluded(selected, plan, preparation, stale);
assert.deepEqual([...afterDrop], ["alpha", "charlie"]);
const staleAfterDrop = S.reconcile(plan, preparation, afterDrop, stale);
assert.deepEqual([...staleAfterDrop], []);
view = S.state(plan, preparation, afterDrop, all, staleAfterDrop);
assert.equal(view.canUpdateSelected, true);
assert.deepEqual(S.batchKeys("selected", plan, preparation, afterDrop, staleAfterDrop), ["alpha", "charlie"]);
// Clearing the selection also clears changed choices.
assert.deepEqual([...S.reconcile(plan, preparation, new Set(), stale)], []);

// A refreshed plan (new candidate) invalidates the earlier choices and names them; the first load clears nothing.
const refreshed = {...plan, id: "b".repeat(64)};
assert.deepEqual(S.planChange(plan.id, refreshed, selected), {selected: new Set(), stale: new Set(), cleared: ["alpha", "bravo", "charlie"]});
// A new plan id also clears every changed choice.
assert.deepEqual(S.planChange(plan.id, refreshed, selected, new Set(["bravo"])).stale, new Set());
assert.deepEqual([...S.planChange(plan.id, plan, selected, new Set(["bravo"])).stale], ["bravo"]);
assert.deepEqual(S.planChange("", plan, new Set()).cleared, []);
const same = S.planChange(plan.id, plan, selected);
assert.equal(same.selected, selected);

// Details open on Alpha, then a refresh changes its candidate or eligibility: the change is named, never silent.
const reviewed = S.detailRelease(plan, preparation, "alpha");
assert.deepEqual(reviewed, {key: "alpha", release: "1.0 → 2.0", source: "GitHub · author/alpha · instawow:forever-live",
  file: null, decision: "proposed", status: "", eligible: true});
assert.equal(S.detailChange(reviewed, S.detailRelease({...plan, id: "c".repeat(64)}, preparation, "alpha")), null);
assert.equal(S.detailChange(null, reviewed), null);
assert.equal(S.detailChange(reviewed, S.detailRelease(plan, preparation, "bravo")), null);
const withRow = (key, extra) => ({...plan, rows: plan.rows.map(item => item.key === key ? {...item, ...extra} : item)});
let change = S.detailChange(reviewed, S.detailRelease(withRow("alpha", {candidate_version: "2.1"}), preparation, "alpha"));
assert.equal(change.message, "This update changed while its details were open. You reviewed 1.0 → 2.0 from GitHub · author/alpha · "
  + "instawow:forever-live (available to update); that is no longer current. The current record is 1.0 → 2.1 from GitHub · "
  + "author/alpha · instawow:forever-live (available to update).");
assert.ok(S.detailChange(reviewed, S.detailRelease(withRow("alpha", {candidate_file_id: 77}), preparation, "alpha")).message
  .includes("The current record is 1.0 → 2.0 from GitHub · author/alpha · instawow:forever-live · file 77"));
assert.ok(S.detailChange(reviewed, S.detailRelease(withRow("alpha", {repository: "fork/alpha"}), preparation, "alpha")));
// Same version, but the addon can no longer be prepared: eligibility changed.
change = S.detailChange(reviewed, S.detailRelease(plan, {...preparation, alpha: {status: "audited_with_holds"}}, "alpha"));
assert.equal(change.current.eligible, false);
assert.ok(change.message.endsWith("The current record is 1.0 → 2.0 from GitHub · author/alpha · instawow:forever-live (not available to update)."));
change = S.detailChange(reviewed, S.detailRelease({...plan, proposed: ["bravo"], rows: plan.rows.slice(1)}, preparation, "alpha"));
assert.ok(change.message.endsWith("The current record is no update in the current plan (not available to update)."));

// A refresh that drops the open package from the recorded collection replaces the details with a notice
// naming the reviewed release. detailNotice keeps detailChange's behavior while the package is present.
assert.equal(S.detailNotice(reviewed, S.detailRelease(plan, preparation, "alpha")), null);
assert.deepEqual(S.detailNotice(reviewed, S.detailRelease(withRow("alpha", {candidate_version: "2.1"}), preparation, "alpha")),
  S.detailChange(reviewed, S.detailRelease(withRow("alpha", {candidate_version: "2.1"}), preparation, "alpha")));
const gone = S.detailNotice({...reviewed, name: "Alpha"}, null, false);
assert.equal(gone.missing, true);
assert.equal(gone.current, null);
assert.equal(gone.title, "Alpha is no longer in the collection");
assert.equal(gone.message, "Alpha is no longer in the recorded collection. You reviewed 1.0 → 2.0 from GitHub · author/alpha · "
  + "instawow:forever-live (available to update); that release is no longer current. These details are out of date, so nothing "
  + "here can update it or change its source. Close this dialog and check the collection.");
// Never a silent null, even when no reviewed release is recorded.
const unnamed = S.detailNotice(null, null, false);
assert.ok(unnamed && unnamed.missing && unnamed.message.startsWith("This addon is no longer in the recorded collection."));

// app.js uses these helpers for the toolbar, review, labels and submission; the server serves the helper.
const root = path.join(__dirname, "..");
const app = fs.readFileSync(path.join(root, "tools/gui/app.js"), "utf8");
for (const wiring of [
  "const keys = ExactSelection.batchKeys(scope, data.update_plan, data.preparation, selectedUpdates, staleUpdates);",
  "return ExactSelection.choices(plan, data.preparation);",
  "const change = ExactSelection.planChange(selectedPlan, plan, selectedUpdates, staleUpdates);",
  "staleUpdates = change.stale;",
  // Changed choices are reconciled on every refresh and render, and bulk selection cannot revive them.
  "staleUpdates = ExactSelection.reconcile(plan, data.preparation, selectedUpdates, staleUpdates);",
  "data = snapshot; updateChoices(); renderShell(); render();",
  "const selection = ExactSelection.state(plan, data.preparation, selectedUpdates, searchMatch, staleUpdates);",
  "ExactSelection.dropExcluded(selectedUpdates, plan, data.preparation, staleUpdates)",
  "ExactSelection.selectAll(selectedUpdates, plan, data.preparation, staleUpdates)",
  "ExactSelection.selectShown(selectedUpdates, plan, data.preparation, searchMatch, staleUpdates);",
  // The checkbox shows the live choice and re-selects the current release.
  "const live = new Set(ExactSelection.state(data.update_plan, data.preparation, selectedUpdates, () => true, staleUpdates).picked);",
  '${live.has(row.key) ? "checked" : ""}',
  "({selected: selectedUpdates, stale: staleUpdates} = ExactSelection.choose(selectedUpdates, staleUpdates, key, event.target.checked));",
  "const changedNotice = ExactSelection.excludedNotice(selection, addonName);",
  'aria-label="${esc(ExactSelection.checkboxLabel(row))}"',
  '${disabled || !view.canUpdateSelected ? "disabled" : ""}',
  'data-select-updates="drop"',
  "data-update-key=",
  // Both visible reviews and every batch label come from the same entries.
  "const reviews = ExactSelection.reviews(plan, selection);",
  'reviewList(reviews.all, "Releases Update All installs")',
  'reviewList(selectedReview, "Releases Update Selected installs")',
  '${item.hidden ? " · Hidden by the current search" : ""}',
  'ExactSelection.batchLabel("Update All", reviews.all)',
  'ExactSelection.batchLabel("Update Selected", reviews.selected)',
  'ExactSelection.batchLabel("Update all & play", reviews.all)',
  // A details-open refresh compares the reviewed release with the current one and locks the source change.
  "const releaseChange = openPackage(dialogPackage, true);",
  "const releaseChange = ExactSelection.detailChange(dialogRelease, current);",
  "if (!recheck || dialogRelease?.key !== key) dialogRelease = {...current, name: p.name};",
  // A refresh that removes the open package replaces the details with a notice; no source panel, so no "Save & retry".
  "const gone = ExactSelection.detailNotice(recheck && dialogRelease?.key === key ? dialogRelease : null, null, false);",
  "data-package-missing",
  "data-release-changed",
  "${sourcePanel(p, !!releaseChange)}",
  'data-save-source="${esc(p.key)}" ${locked ? "disabled" : ""}',
  'target.hasAttribute("data-ack-release")',
]) assert.ok(app.includes(wiring), wiring);
const missingBranch = app.slice(app.indexOf("function openPackage("), app.indexOf("const current = ExactSelection.detailRelease(", app.indexOf("function openPackage(")));
assert.ok(!/if \(!p\) return null/.test(app), "openPackage must not return early without a notice when the package disappears");
assert.ok(missingBranch.includes("showDialog(") && missingBranch.includes("return gone;"), "missing package must replace the dialog");
assert.ok(!missingBranch.includes("sourcePanel(") && !missingBranch.includes("data-ack-release"), "missing package offers no source change");
assert.ok(!/openPackage\(dialogPackage\);\s*\$\("#details"\)\.scrollTop = scroll;/.test(app), "refresh must not redraw details silently");
assert.ok(!app.includes("ExactSelection.review(plan, choices, view.shown)"), "Update All label must use the visible review entries");
assert.ok(!app.includes('!["held","audited_with_holds"].includes(data.preparation?.[key]?.status)'));
// No caller may rebuild a selection or batch without the changed choices, or read the raw Set as the checked state.
for (const call of ["batchKeys", "selectAll", "dropExcluded", "planChange"]) {
  const calls = app.match(new RegExp(`ExactSelection\\.${call}\\([^;]*`, "g")) || [];
  assert.ok(calls.length && calls.every(text => text.includes("staleUpdates")), call);
}
assert.ok(!app.includes('selectedUpdates.has(row.key) ? "checked"'), "checkbox must follow the live choice");
assert.ok(!app.includes("selectedUpdates.add(key)"), "the row checkbox must re-select through choose()");
assert.ok(!app.includes("no longer available to update:</strong>"), "the changed-choice notice comes from excludedNotice");
const index = fs.readFileSync(path.join(root, "tools/gui/index.html"), "utf8");
assert.ok(index.indexOf('src="update-selection.js"') > 0 && index.indexOf('src="update-selection.js"') < index.indexOf('src="app.js"'));
assert.ok(fs.readFileSync(path.join(root, "tools/steward_gui.py"), "utf8")
  .includes('"update-selection.js": ("update-selection.js", "text/javascript; charset=utf-8")'));
console.log("update selection tests passed");
