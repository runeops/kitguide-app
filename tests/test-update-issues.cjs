// AW-07: the connected dashboard words the engine's typed issues; a typed cause never falls back to "needs attention".
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const I = require("../tools/gui/update-issues.js");

const root = path.join(__dirname, "..");
// The engine's ISSUE_ACTIONS: every kind and action has its own wording.
const engine = fs.readFileSync(path.join(root, "tools/portable_steward/issues.py"), "utf8");
const block = engine.slice(engine.indexOf("ISSUE_ACTIONS = {"), engine.indexOf("}", engine.indexOf("ISSUE_ACTIONS = {")));
const pairs = [...block.matchAll(/"([a-z_]+)": "([a-z_]+)"/g)].map(match => [match[1], match[2]]);
assert.equal(pairs.length, 14);
for (const [kind, action] of pairs) {
  assert.ok(I.LABELS[kind], kind);
  assert.ok(I.NEXT[action], action);
  if (kind !== "unknown") assert.notEqual(I.LABELS[kind], I.LABELS.unknown, kind);
}

// A technical blocker is never worded as a hold; only the user's own hold says it was their choice.
for (const [kind, label] of Object.entries(I.LABELS)) {
  if (kind !== "user_hold") assert.doesNotMatch(label, /\bhold|held|your choice\b/i, kind);
}
assert.match(I.LABELS.user_hold, /your choice/i);
// An incompatible file is a file check, never a claimed in-game failure.
assert.match(I.NEXT.find_compatible_release, /not a test in WoW/);
assert.doesNotMatch(I.NEXT.find_compatible_release, /crash|broken|runtime/i);

// The evidence is the engine's own message.
const changed = I.describe({kind: "changed_files", action: "review_changed_files",
  message: "An owned folder became a link. Its files were left unchanged."});
assert.deepEqual(changed, {label: "Addon files changed outside Kitguide", next: I.NEXT.review_changed_files,
  evidence: "An owned folder became a link. Its files were left unchanged."});
assert.equal(I.describe(null), null);
assert.equal(I.describe({message: "untyped"}), null);
assert.equal(I.describe({kind: "something_new", action: "x"}).label, I.LABELS.unknown);

// app.js renders the typed label, the evidence and the next step before any generic title; the server serves the helper.
const app = fs.readFileSync(path.join(root, "tools/gui/app.js"), "utf8");
assert.ok(app.includes("JobIssues?.describe(job.result?.issue)"));
assert.ok(app.indexOf("const title = issue ? issue.label") > 0);
assert.ok(app.includes("<strong>Next step</strong> · ${issue.release ? `${esc(issue.release)}: ` : \"\"}${esc(issue.next)}"));
// A finished shared/native result renders its prerequisites and per-release results; the headline comes from them.
assert.ok(app.includes("const unfinished = running ? null : JobIssues?.unfinished(job.result);"));
assert.ok(app.includes("unfinished ? unfinished.headline : JobIssues?.describe(job.result?.issue)"));
assert.ok(app.includes("${unfinished ? JobIssues.renderUnfinished(unfinished) : total ?"));
assert.ok(app.includes('<summary>Per-addon progress</summary>'));
assert.ok(!app.includes("hold reasons"));
const index = fs.readFileSync(path.join(root, "tools/gui/index.html"), "utf8");
assert.ok(index.indexOf('src="update-issues.js"') > 0 && index.indexOf('src="update-issues.js"') < index.indexOf('src="app.js"'));
assert.ok(fs.readFileSync(path.join(root, "tools/steward_gui.py"), "utf8")
  .includes('"update-issues.js": ("update-issues.js", "text/javascript; charset=utf-8")'));

// The unfinished result the server returns for a shared update (steward_gui.unfinished_update_result).
// Bravo went stale after the job: the saved top-level issue still says incompatible_artifact.
const incompatible = {kind: "incompatible_artifact", action: "find_compatible_release",
  message: "The ZIP has no matching Forever TOC for interface 16001."};
const stale = {kind: "stale_selection", action: "refresh_updates", message: "Bravo changed since you chose 2.0. Check for updates and review the current release."};
const changedFiles = {kind: "changed_files", action: "review_changed_files", message: "An owned addon folder was changed or removed outside Steward."};
const dependency = {kind: "dependency", action: "review_dependencies", message: "Not installed because it requires ItemRack.", requires: ["id-itemrack"]};
const digest = {kind: "invalid_archive", action: "review_archive", message: "Downloaded ZIP differs from the publisher digest."};
const releaseItem = (id, name, extra) => ({id: `id-${id}`, key: id, name, from_version: "1.0", to_version: "2.0", state: "blocked", ...extra});
const mixed = {
  message: "Updated 1 of 5 addons. Some releases need your attention.", installed: 1, issue: incompatible,
  items: [
    releaseItem("charlie", "Charlie", {state: "installed", message: "Installed with a warning about saved settings.", causes: [], next_action: "none"}),
    releaseItem("alpha", "Alpha", {message: incompatible.message, issue: incompatible, causes: [incompatible], next_action: "find_compatible_release"}),
    releaseItem("bravo", "Bravo", {message: changedFiles.message, issue: incompatible, causes: [stale, changedFiles], next_action: "refresh_updates"}),
    releaseItem("itemrack", "ItemRack", {message: digest.message, issue: digest, causes: [digest], next_action: "review_archive"}),
    releaseItem("options", "ItemRack Options", {message: dependency.message, issue: dependency, causes: [dependency], next_action: "review_dependencies"}),
  ],
  prerequisites: [
    {id: "id-bravo", name: "Bravo", from_version: "1.0", to_version: "2.0", kind: "stale_selection", action: "refresh_updates", message: stale.message, also: ["changed_files"]},
    {id: "id-alpha", name: "Alpha", from_version: "1.0", to_version: "2.0", kind: "incompatible_artifact", action: "find_compatible_release", message: incompatible.message, also: []},
    {id: "id-itemrack", name: "ItemRack", from_version: "1.0", to_version: "2.0", kind: "invalid_archive", action: "review_archive", message: digest.message, also: []},
    {id: "id-options", name: "ItemRack Options", from_version: "1.0", to_version: "2.0", kind: "dependency", action: "review_dependencies", message: dependency.message, also: [], requires: ["id-itemrack"]},
  ],
};
const view = I.unfinished(mixed);
// The headline is the first prerequisite (the stale release), not the saved top-level incompatible issue.
assert.deepEqual(view.headline, {label: "Selection changed", next: I.NEXT.refresh_updates, evidence: stale.message, release: "Bravo 1.0 → 2.0"});
assert.notEqual(view.headline.label, I.describe(mixed.issue).label);
assert.deepEqual(view.prerequisites.map(row => [row.id, row.kind, row.first]),
  [["id-bravo", "stale_selection", true], ["id-alpha", "incompatible_artifact", false], ["id-itemrack", "invalid_archive", false], ["id-options", "dependency", false]]);
assert.deepEqual(view.prerequisites[0].also, ["Addon files changed outside Kitguide"]);
assert.deepEqual(view.prerequisites[3].after, ["ItemRack"]);
// Each release keeps its own cause, evidence and next action; the installed sibling has none.
const byKey = Object.fromEntries(view.releases.map(row => [row.key, row]));
assert.deepEqual([byKey.charlie.installed, byKey.charlie.label, byKey.charlie.causes, byKey.charlie.next], [true, "Installed", [], ""]);
assert.deepEqual([byKey.alpha.label, byKey.alpha.causes[0].evidence, byKey.alpha.next],
  ["Release file not compatible", incompatible.message, I.NEXT.find_compatible_release]);
assert.deepEqual([byKey.bravo.label, byKey.bravo.causes.map(cause => cause.kind), byKey.bravo.next],
  ["Selection changed", ["stale_selection", "changed_files"], I.NEXT.refresh_updates]);
assert.deepEqual([byKey.options.label, byKey.options.next], ["Dependency needs attention", I.NEXT.review_dependencies]);

// The rendered dashboard markup: ordered prerequisites first, then every release with its own result.
const html = I.renderUnfinished(view);
const plain = html.replace(/<[^>]+>/g, " ").replace(/&#39;/g, "'").replace(/\s+/g, " ");
const resolve = plain.slice(plain.indexOf("What to resolve first"), plain.indexOf("Per-release results"));
const perRelease = plain.slice(plain.indexOf("Per-release results"));
assert.ok(resolve.length > 0 && perRelease.length > 0);
assert.ok(resolve.startsWith("What to resolve first Bravo 1.0 → 2.0 Selection changed · Resolve this first"), resolve);
assert.ok(resolve.indexOf("Bravo") < resolve.indexOf("Alpha 1.0 → 2.0") && resolve.indexOf("Alpha") < resolve.indexOf("ItemRack 1.0"));
assert.equal((resolve.match(/Resolve this first/g) || []).length, 1);
assert.ok(resolve.includes(`Next step · ${I.NEXT.refresh_updates}`));
assert.ok(resolve.includes("Also: Addon files changed outside Kitguide"));
assert.ok(resolve.includes("Resolve ItemRack before this release."));
for (const [name, label, evidence, next] of [
  ["Alpha 1.0 → 2.0", "Release file not compatible", incompatible.message, I.NEXT.find_compatible_release],
  ["Bravo 1.0 → 2.0", "Selection changed", stale.message, I.NEXT.refresh_updates],
  ["ItemRack 1.0 → 2.0", "Archive needs review", digest.message, I.NEXT.review_archive],
  ["ItemRack Options 1.0 → 2.0", "Dependency needs attention", dependency.message, I.NEXT.review_dependencies],
]) {
  const start = perRelease.indexOf(`${name} ${label}`);
  assert.ok(start > 0, name);
  const entry = perRelease.slice(start, perRelease.indexOf("Next step", start) + 12 + next.length);
  assert.ok(entry.includes(evidence) && entry.endsWith(next), `${name}: ${entry}`);
}
// Bravo's second cause and its own evidence stay visible on the release.
assert.ok(perRelease.includes(`Addon files changed outside Kitguide · ${changedFiles.message}`));
// The installed sibling is marked installed, with no blocker or next step and no warning turned into a cause.
const charlie = perRelease.slice(perRelease.indexOf("Charlie 1.0 → 2.0"), perRelease.indexOf("Alpha 1.0 → 2.0"));
assert.equal(charlie.trim(), "Charlie 1.0 → 2.0 Installed");
assert.ok(html.includes('data-state="installed"'));
assert.doesNotMatch(plain, /needs attention · |Update needs attention|crash|runtime|held/i);
assert.doesNotMatch(plain, /Kept by your choice/);
// Evidence is escaped markup, never raw HTML from a release name or message.
assert.ok(I.renderUnfinished(I.unfinished({items: [releaseItem("x", "<b>X</b>", {causes: [digest]})], prerequisites: []})).includes("&lt;b&gt;X&lt;/b&gt;"));

// An explicit empty `causes` is authoritative: a restored release does not fall back to its leftover issue.
// It still keeps its own message next to the retry wording.
const restored = releaseItem("alpha", "Alpha", {state: "interrupted", next_action: "retry", causes: [],
  message: "Recovery restored this release. It was not updated.",
  issue: {kind: "recovery_required", action: "recover", message: "Power lost before commit"}});
const leftover = releaseItem("bravo", "Bravo", {state: "untouched", next_action: "retry", causes: [],
  message: "Installation stopped before reaching this release.",
  issue: {kind: "recovery_required", action: "recover", message: "Power lost before commit"}});
assert.deepEqual(I.itemCauses(restored), []);
for (const [item, label] of [[restored, "Interrupted"], [leftover, "Not started"]]) {
  const [line] = I.releaseLines({items: [item]});
  assert.deepEqual([line.installed, line.label, line.causes, line.evidence, line.next], [false, label, [], item.message, I.RETRY]);
  const shown = I.renderUnfinished(I.unfinished({items: [item], prerequisites: []}))
    .replace(/<[^>]+>/g, " ").replace(/&#39;/g, "'").replace(/\s+/g, " ");
  assert.ok(shown.includes(`${label} ${item.message} Next step · ${I.RETRY}`), shown);
  assert.doesNotMatch(shown, /Recovery needed|Power lost|Recover the interrupted/);
}
assert.doesNotMatch(I.RETRY, /fail|hold|held|your choice/i);
// Only an older result without `causes` falls back to the recorded issue.
assert.deepEqual(I.itemCauses({...restored, causes: undefined}).map(cause => cause.kind), ["recovery_required"]);
assert.equal(I.releaseLines({items: [{...restored, causes: undefined}]})[0].next, I.NEXT.recover);
// Without prerequisites the saved top-level issue is still the headline; a phase-only job has no typed result.
assert.deepEqual(I.unfinished({issue: incompatible, items: [mixed.items[1]], prerequisites: []}).headline, I.describe(incompatible));
assert.equal(I.unfinished({message: "Updated", issue: incompatible}), null);
assert.equal(I.unfinished(null), null);
assert.equal(I.renderUnfinished(null), "");
assert.deepEqual(I.prerequisiteLines({}), []);

console.log("update issue tests passed");
