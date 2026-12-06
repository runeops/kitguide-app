"use strict";

const $ = (selector) => document.querySelector(selector);
const esc = (value) => String(value ?? "").replace(/[&<>"']/g, ch => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[ch]));
const human = value => String(value || "Not recorded").replaceAll("_", " ");
const stateNames = {installed:"Installed",staged:"Staged",deferred:"Set aside",pending_resolution:"Needs review",unknown:"Unknown"};
let currentChanges = null, summaryBusy = false;
function changelogLink(p) {
  const log = p?.changelog;
  if (!log) return "";
  return `<div class="changelog-link">${log.url ? officialLink(log.url,"Changelog ↗") : "<small>No public changelog found</small>"}${log.url && !log.notes ? "<small>Release page available; notes not captured</small>" : ""}<button class="text-button" data-changes="one:${esc(p.key)}">Read changes</button></div>`;
}
function changelogSection(p) {
  return `<section class="detail-section"><h3>What's changed</h3>${changelogLink(p)}${p.changelog?.notes ? `<p class="note-text">${esc(p.changelog.notes)}</p>` : ""}</section>`;
}
function changesHistory() {
  const rows = data.changelog_history || [];
  return rows.length ? `<details class="changes-history"><summary>Recent update changes</summary>${rows.slice(0,10).map(item=>`<button class="text-button" data-saved-changes="${esc(item.id)}">${esc(date(item.at))} · ${item.status === "installed" ? "Installed updates" : "Update attempt"} · Read changes & summarize</button>`).join("")}</details>` : "";
}
function drawChanges(digest=null, message="") {
  if (!currentChanges) return;
  dialogPackage = null;
  showDialog(`<h2 id="details-title">Update changes</h2><p>${currentChanges.entries.length} addon${currentChanges.entries.length===1?"":"s"} · Saved publisher notes</p><p>Optional AI summaries use your signed-in Codex account. Only addon names, versions and public release notes are sent. Updating never needs a model.</p><button class="button" data-summarize-changes ${summaryBusy ? "disabled" : ""}>${summaryBusy ? "Summarizing…" : digest ? "Show saved AI summary" : "Summarize changes with Codex"}</button><p id="summary-status" role="status">${esc(message)}</p><section id="changes-digest">${digest ? `<h3>Readable summary</h3><p class="note-text">${esc(digest.summary)}</p><small>AI summary · ${esc(date(digest.generated_at))}. Check the linked publisher notes for details.</small>` : ""}</section>${(digest?.entries || currentChanges.entries).map(e=>`<details class="release-notes" ${currentChanges.entries.length===1?"open":""}><summary>${esc(e.name)} · ${esc(e.from_version||"Installed")} → ${esc(e.to_version||e.version||"Unknown")}</summary>${e.url ? officialLink(e.url,"Publisher changelog ↗") : "<p>No public changelog found.</p>"}<p class="note-text">${esc(e.notes || (e.url ? "Release page available; notes have not been captured. Check for Updates to try again." : "No public release notes are recorded for this addon."))}</p>${e.truncated?"<small>Saved excerpt; open the publisher link for the complete notes.</small>":""}</details>`).join("")}`);
}
function openChanges(scope) {
  const keys = scope.startsWith("one:") ? [scope.slice(4)] : updateChoices().filter(key=>scope!=="selected"||selectedUpdates.has(key));
  if (!keys.length) return;
  currentChanges = {keys,entries:keys.map(key=>{const p=data.packages.find(p=>p.key===key);return {key,name:p.name,from_version:p.installed_version,to_version:p.changelog?.version,...p.changelog};})};
  drawChanges();
}
async function openSavedChanges(id) {
  try {
    const response = await fetch(new URL(`api/changelogs/${id}`,location.href),{credentials:"omit",cache:"no-store"});
    if(!response.ok) throw new Error("Saved changes are unavailable.");
    const result = await response.json();
    currentChanges = result.bundle;
    drawChanges(result.digest);
  } catch(error) { $("#update-check-status").textContent=error.message; }
}
async function summarizeChanges() {
  if (summaryBusy || !currentChanges) return;
  const selected = currentChanges;
  summaryBusy=true;
  drawChanges(null,"Starting the optional summary…");
  try {
    const headers = selected.id ? {"X-Steward-Changelog":selected.id} : {"X-Steward-Addons":selected.keys.join(",")};
    const response = await fetch(new URL("api/summarize-changes",location.href),{method:"POST",credentials:"omit",mode:"same-origin",referrerPolicy:"origin",headers});
    const result = await response.json();
    if (!response.ok) throw new Error(result.message||"Summary could not start.");
    currentChanges = result.bundle;
    const id = currentChanges.id;
    let job=result.job;
    const started=Date.now();
    while(job.status==="running") {
      await new Promise(resolve=>setTimeout(resolve,1200));
      const poll=await fetch(new URL("api/summary-job",location.href),{credentials:"omit",cache:"no-store"});
      if(!poll.ok) throw new Error("Summary connection interrupted. Reopen these changes to retrieve the saved result.");
      job=(await poll.json()).job;
      if(currentChanges?.id===id && $("#summary-status")) $("#summary-status").textContent=`Summarizing publisher notes… ${Math.round((Date.now()-started)/1000)} seconds. You can close this panel and keep updating.`;
    }
    if(job.status!=="succeeded") throw new Error(job.result?.message||"Summary was interrupted; no updates were affected.");
    summaryBusy=false;
    if(currentChanges?.id===id && $("#summary-status")) drawChanges(job.result,"Summary saved for this exact compilation.");
  } catch(error) { if($("#summary-status")) $("#summary-status").textContent=error.message; }
  finally { summaryBusy=false;const button=$("[data-summarize-changes]");if(button){button.disabled=false;button.textContent="Summarize changes with Codex";} }
}
let toolsPanel = "health", aiBrief = false, showRemovedFeatures = false;
const views = {
  tools:["Tools & settings","Optional diagnostics, setup notes, and play preferences."],
  collection:["Your collection","Your installed addons, available updates, and chosen publishers."],
  updates:["Update watch","See the latest saved results from addon publishers."],
  review:["Review Updates","See which updates could be prepared and which need attention."],
  features:["Feature owners","Plan which addon should handle each job. Your choices provide context; game settings are changed separately."],
  tests:["In-game checks","See what was checked in WoW and what still needs a test."],
  health:["Setup & health","See what needs to be resolved before changing game files."],
  modes:["Play modes","See planned settings for exploration, guidance, tanking, and healing."]
};
let data = null, view = "review", query = "", stateFilter = "all", groupFilter = "all", attentionFilter = "all", sort = "updates";
const passed = value => ["pass","passed","verified","tested_pass","runtime_passed"].includes(value);
const label = (value, type="") => `<span class="badge ${esc(type)}">${esc(value)}</span>`;
const badge = state => label(stateNames[state] || human(state), state);
const status = value => label(human(value), passed(value) ? "pass" : "");
const list = items => items.length ? `<ul class="evidence-list">${items.map(x => `<li>${esc(x)}</li>`).join("")}</ul>` : `<p class="subtle">No evidence recorded.</p>`;
// Mirror the model's HTTPS-only link boundary before building an external anchor.
const officialLink = (url, title="Official publisher \u2197") => {
  if (typeof url !== "string" || /[\x00-\x20\\]/.test(url) || !/^https:\/\//i.test(url)) return "";
  try {
    const parsed = new URL(url);
    if (parsed.protocol !== "https:" || !parsed.hostname || parsed.username || parsed.password || (parsed.port && parsed.port !== "443")) return "";
  } catch { return ""; }
  return `<a class="button secondary" href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(title)}</a>`;
};
const addonName = key => data?.packages.find(p => p.key === key)?.name || human(key);
const searchMatch = item => JSON.stringify(item).replaceAll("_", " ").toLocaleLowerCase().includes(query.replaceAll("_", " ").toLocaleLowerCase());
const date = value => { const d = new Date(value); return Number.isNaN(d.getTime()) ? "Not recorded" : d.toLocaleString(undefined,{month:"short",day:"numeric",hour:"numeric",minute:"2-digit",timeZoneName:"short"}); };
// Icon IDs are fixed artwork, never publisher-provided SVG or markup.
const glyph = name => `<svg class="glyph" aria-hidden="true"><use href="#i-${name}"/></svg>`;
const categoryIcons = Object.freeze({combat:"combat",economy:"coins",adventure:"compass",immersion:"book",diagnostics:"tests",ui:"collection"});
const icon = p => {
  const category = Object.hasOwn(categoryIcons,p.group) ? p.group : "other";
  return `<span class="addon-icon ${category}" aria-hidden="true">${glyph(category === "other" ? "leaf" : categoryIcons[category])}</span>`;
};
const action = (key, title="Inspect evidence") => `<button class="button secondary" data-package="${esc(key)}">${esc(title)} →</button>`;
const attentionLabels = {
  resolve:"Resolve package", stage:"Review staged files", setup:"Finish setup", runtime:"Review runtime",
  publisher:"Check publisher", update:"Review update"
};
const attentionCues = p => p.attention.map(key => label(attentionLabels[key], `cue cue-${key}`)).join("");

function toolsView() {
  const sections = {health:["Setup & health",health],tests:["In-game checks",tests],modes:["Play modes",modes],
    recovery:["Recovery",recoveryTools]};
  if (!sections[toolsPanel]) toolsPanel = "health";
  const body = sections[toolsPanel][1]();
  $("#view-note").textContent = "Optional tools — ordinary updates do not need these checks";
  return `<nav class="tools-tabs" aria-label="Tools and settings sections">${Object.entries(sections).map(([key,[title]]) => `<button class="button secondary" data-tool="${key}" aria-pressed="${key===toolsPanel}">${title}</button>`).join("")}</nav>${body}`;
}

function recoveryTools() {
  $("#result-count").textContent = "";
  return `<section class="card"><h2>Recovery</h2>
    <p><strong>Recover an interrupted change</strong> finishes reversing addon work that stopped partway.
    <strong>Undo a completed change</strong> reviews a recent finished update or removal and restores its previous addon folders.
    Neither one changes your saved settings (WTF and SavedVariables).</p>
    <div class="library-actions"><button class="button secondary" data-open-recovery>Recover an interrupted change</button>
    <button class="button secondary" data-undo-history>Undo a completed change</button></div></section>`;
}

function sourceButton(p) {
  const url = p.source_url || "";
  const provider = url.startsWith("https://github.com/") ? "GitHub" : url.startsWith("https://www.curseforge.com/") ? "CurseForge" : "Source details";
  return `<button class="text-button" data-source-picker="${esc(p.key)}" aria-label="Edit publisher URL for ${esc(p.name)}">${provider} · Edit URL</button>`;
}

function sourcePanel(p, locked = false) {
  return `<section class="detail-section"><h3>Edit publisher URL</h3><p>Paste the GitHub or CurseForge project for this addon. Future updates use it; existing files and saved settings stay in place.</p><label for="publisher-choice">Publisher URL</label><input id="publisher-choice" type="url" value="${esc(p.source_url || '')}"><button class="button gold" data-save-source="${esc(p.key)}" ${locked ? "disabled" : ""}>Save & retry</button><p id="publisher-save-status" role="status"></p></section>`;
}

function openSource(key) {
  const p = data.packages.find(item=>item.key===key); if (!p) return;
  dialogPackage=key;
  showDialog(`<h2 id="details-title">${esc(p.name)} · Update source</h2>${sourcePanel(p)}`);
}

async function saveSource(button) {
  const key=button.dataset.saveSource, url=$("#publisher-choice").value;
  button.disabled=true;
  $("#publisher-save-status").textContent="Saving source…";
  try {
    const result=await libraryRequest({action:"switch-source",key,url});
    await refresh();
    await checkForUpdates();
    if (dialogPackage===key && $("#publisher-save-status")) $("#publisher-save-status").textContent=result.message;
  } catch(error) { if (dialogPackage===key && $("#publisher-save-status")) $("#publisher-save-status").textContent=error.message; }
  finally { button.disabled=false; }
}

function checkAge(check) {
  if (check.freshness === "future") return "Future timestamp";
  if (check.age_hours === null) return "Check time unavailable";
  const age = check.age_hours < 1 ? "Less than 1 h ago" : `${check.age_hours} h ago`;
  return check.freshness === "stale" ? `Stale · ${age}` : age;
}

function publisherSummary(p, detail = false) {
  const check = p.publisher_check;
  const names = {checked:"Up to date at last check", unresolved:"Check unavailable", not_checked:"Not checked", newer_candidate:"Available update"};
  const sources = {github:"GitHub", curseforge_firefox:"CurseForge", curseforge_browser:"CurseForge"};
  const state = check.status === "newer_candidate" && p.update && !detail
    ? `<button class="update-link" data-package="${esc(p.key)}">${glyph("update")} Available update: ${esc(p.installed_version || p.version)} → ${esc(p.update.available_version)}</button>`
    : label(names[check.status] || names.not_checked, check.status === "unresolved" ? "publisher-unresolved" : "publisher-state");
  const candidate = p.update && check.status !== "newer_candidate" && !detail
    ? `<button class="update-link" data-package="${esc(p.key)}">${glyph("update")} Available update: ${esc(p.installed_version || p.version)} → ${esc(p.update.available_version)}</button>` : "";
  const stamp = check.status === "not_checked" ? "" : `<small class="publisher-age ${check.freshness === "recent" ? "" : "publisher-caution"}">${esc(checkAge(check))}${detail && check.checked_at ? ` · <time datetime="${esc(check.checked_at)}">${esc(date(check.checked_at))}</time>` : ""}${detail && sources[check.provider] ? ` · ${esc(sources[check.provider])}` : ""}</small>`;
  const reason = (detail || check.status === "unresolved" || check.status === "not_checked") && check.reason
    ? `<small class="publisher-reason">${esc(check.reason)}</small>` : "";
  return `<div class="publisher-summary">${state}${stamp}${reason}${candidate}</div>`;
}

function renderNextStep() {
  const action = $("#hero-next");
  const proposed = data.update_plan.proposed.length;
  const held = data.update_plan.counts.held || 0;
  const review = [`${proposed} updates to review · ${held} need verification.`, "Review Updates", "review"];
  const [message, title, destination] = !data.freshness.manifest_matches || !data.counts.installed
    ? ["Start by reviewing the setup records for your WoW installation.", "Review setup", "health"]
    : data.updates.stale || !data.updates.coverage
      ? ["Check publishers for the latest versions before preparing updates.", "Check for Updates", "check"]
      : proposed || held ? review
        : ["The last publisher check found no updates to review.", "Review setup", "health"];
  $("#hero-copy").textContent = message;
  $("#hero-next-label").textContent = title;
  $("#hero-pause").hidden = data.session.live_writes_paused !== true;
  if (destination === "check") {
    delete action.dataset.go;
    action.dataset.checkUpdates = "true";
    action.disabled = $("#check-updates").disabled;
  } else {
    delete action.dataset.checkUpdates;
    action.dataset.go = destination;
    action.disabled = false;
  }
}

function renderShell() {
  $("#build").textContent = `Build ${data.session.build} · recorded`;
  $("#nav-collection").textContent = data.packages.length;
  $("#nav-updates").textContent = data.packages.filter(p => p.update).length;
  $("#nav-features").textContent = data.features.length;
  
  
  $("#snapshot-time").textContent = `Records read ${date(data.generated_at)}`;
  renderNextStep();
  const stats = [
    [data.counts.installed,"Installed","Files in the game folder","installed"],
    [data.counts.staged,"Staged","Files saved outside the game","staged"],
    [data.counts.deferred,"Set aside","Skipped for now","deferred"],
    [data.counts.pending_resolution + data.counts.unknown,"Needs review","Addon or compatibility unclear","pending_resolution"]
  ];
  $("#stats").innerHTML = stats.map(([n,l,note,filter]) => `<button class="stat" data-filter="${filter}"><span class="stat-number">${n}</span><span class="stat-label">${l}</span><span class="stat-note">${note}</span></button>`).join("");
  const attention = Object.entries(attentionLabels).filter(([key]) => data.attention_counts[key]);
  if (!data.attention_counts[attentionFilter]) attentionFilter = "all";
  $("#attention-filters").innerHTML = attention.length
    ? attention.map(([key, name]) => `<button class="attention-button" data-attention="${key}" aria-controls="content"><span>${name}</span><strong>${data.attention_counts[key]}</strong></button>`).join("")
    : `<p class="subtle">No attention items in the current records.</p>`;
  $("#group-filter").innerHTML = `<option value="all">All categories</option>` + [...new Set(data.packages.map(p => p.group))].sort().map(g => `<option value="${esc(g)}">${esc(human(g))}</option>`).join("");
  $("#group-filter").value = groupFilter;
  const warnings = [...data.warnings];
  if (data.freshness.revision_stale_inputs.length) warnings.push("Displayed records changed since the shared harness revision. This preview reads the current JSON; derived projections may need refreshing.");
  $("#warnings").hidden = !warnings.length;
  $("#warnings").innerHTML = `<div class="warning-list">${warnings.map(w => `<p>${esc(w)}</p>`).join("")}</div>`;
}

function empty() { return `<div class="empty"><span class="loading-rune">${glyph("search")}</span><h2>No matching records</h2><p>Try a shorter search or clear the filters.</p><button class="text-button" data-clear>Clear search and filters</button></div>`; }

function setView(next) {
  if (["tests","health","modes"].includes(next)) { toolsPanel = next; next = "tools"; }
  if (!views[next]) return;
  const changed = view !== next;
  view = next; query = ""; $("#search").value = "";
  location.hash = next;
  render();
  if (changed) $("#page-title").focus();
}

function collection() {
  let rows = data.packages.filter(p => searchMatch(p)
    && (attentionFilter === "all" || p.attention.includes(attentionFilter))
    && (stateFilter === "all" || (stateFilter === "updates" ? p.update : p.state === stateFilter || (stateFilter === "pending_resolution" && p.state === "unknown")))
    && (groupFilter === "all" || p.group === groupFilter));
  rows.sort((a,b) => (sort === "state" ? a.state.localeCompare(b.state) : sort === "updates" ? Number(!!b.update)-Number(!!a.update) : 0) || a.name.localeCompare(b.name));
  $("#result-count").textContent = `${rows.length} of ${data.packages.length} package records · ${attentionLabels[attentionFilter] || "dependencies included"}`;
  $("#view-note").textContent = "Select an addon for changes, publisher options, and details";
  if (!rows.length) return empty();
  return changesHistory() + `<table class="collection-table"><thead><tr><th scope="col">Addon</th><th scope="col">Installed version</th><th scope="col">Status</th><th scope="col">Updates</th><th scope="col">Update source</th></tr></thead><tbody>${rows.map(p => `<tr><td><div class="addon-cell">${icon(p)}<div><button class="addon-name" data-package="${esc(p.key)}">${esc(p.name)}</button><div class="addon-description">${esc(p.description)}</div></div></div></td><td class="version" data-label="Installed version">${esc(p.version)}${p.state !== "installed" ? `<small>${esc(human(p.state))} version</small>` : ""}</td><td data-label="Status">${badge(p.state)}</td><td data-label="Updates">${publisherSummary(p)}</td><td data-label="Update source">${sourceButton(p)}${changelogLink(p)}</td></tr>`).join("")}</tbody></table>`;
}

function updateJourney(update) {
  const steps = [["Discover","candidate recorded"],["Inspect","review required"],
    ["Stage",update.stage_receipt_recorded ? "receipt recorded" : "pending"],
    ["Audit",update.status.includes("archive_audited") ? "audit reported" : "pending"],
    ["Install","not started"],["Configure","pending"],["Test","pending"]];
  return `<div class="journey" aria-label="Recorded update journey; no stage is certified by this preview">${steps.map(([step,note]) => `<span>${step}<small>${note}</small></span>`).join("")}</div>`;
}

function updates() {
  const rows = data.packages.filter(p => p.update && searchMatch(p));
  $("#result-count").textContent = `${rows.length} recorded update candidates`;
  $("#view-note").textContent = "Publisher checks run on request";
  const age = data.updates.age_hours;
  const coverage = data.updates.coverage;
  const summary = coverage ? `${coverage.total} packages · ${coverage.current} matched installed · ${coverage.newer} newer candidates · ${coverage.unresolved} unresolved${coverage.not_checked ? ` · ${coverage.not_checked} not checked` : ""}.` : `${data.updates.recorded} reviewed records. Full coverage is unknown.`;
  const unresolved = data.packages.filter(p => p.publisher_check?.status === "unresolved" && searchMatch(p));
  const exceptions = unresolved.length ? `<details class="notice publisher-exceptions"><summary>${unresolved.length} unresolved publisher checks</summary><ul class="publisher-exception-list">${unresolved.map(p => `<li>${action(p.key,p.name)}${publisherSummary(p,true)}</li>`).join("")}</ul></details>` : "";
  return `<div class="notice"><strong>${data.updates.stale ? "Update evidence needs a freshness check." : "Last official publisher check."}</strong><br>Publisher check: ${esc(date(data.updates.checked_at))}${age === null ? "" : ` · ${esc(age)} hours ago`}. ${esc(summary)} Evidence older than 24 hours is flagged.</div>` + exceptions + (rows.length ? `<div class="cards">${rows.map(p => `<article class="card"><div class="card-header"><div><p class="eyebrow">PUBLISHER CANDIDATE</p><h3>${esc(p.name)}</h3></div>${label(p.update.stage_receipt_recorded ? "Staging receipt recorded" : "Staging pending")}</div><div class="update-versions"><div><small>Installed in the lock</small><strong>${esc(p.installed_version || "Not installed")}</strong></div><span>→</span><div><small>Publisher candidate</small><strong>${esc(p.update.available_version)}</strong></div></div>${publisherSummary(p,true)}${updateJourney(p.update)}<p>${esc(p.update.archive_audit_limit || human(p.update.status))}</p>${p.update.version_conflict ? `<p class="notice">Installed-version records disagree. Reconcile before planning an update.</p>` : ""}<div class="card-actions">${action(p.key,"Review update & evidence")}${officialLink(p.update.url,"Publisher release ↗")}</div></article>`).join("")}</div>` : unresolved.length ? "" : empty());
}

const reviewLabels = {proposed:"Available", held:"Verification required", matched:"Matched at check", outside_batch:"Outside batch"};
const prepLabels = {pending:"Waiting to be checked", audited:"Checked and saved",
  audited_with_holds:"Saved · needs verification", held:"Could not prepare"};
let preparing = false, preparationNotice = "";
let batchBusy = false, selectedPlan = "", selectedUpdates = new Set(), staleUpdates = new Set(), confirmedBatch = null, clearedSelection = [];
const ExactSelection = globalThis.UpdateSelection;
const JobIssues = globalThis.UpdateIssues;
let activeJob = null, watchingJob = false, jobConnectionLost = false;

const jobPhases = {queued:"Queued", starting:"Starting", downloading:"Downloading", downloaded:"Download received",
  verifying:"Verifying archive", audited:"Files checked", testing:"Checking recovery", ready:"Ready to install",
  preflight:"Checking game is closed", backup:"Saving recovery copies", building:"Preparing replacement",
  built:"Replacement ready", installing:"Installing", placed:"Files placed", verifying_install:"Verifying installation",
  installed:"Installed", removing:"Removing", removed:"Removed", auditing:"Checking addon files", recovering:"Restoring previous files", syncing:"Saving results", failed:"Needs attention"};

function renderJob() {
  const panel = $("#job-progress");
  panel.hidden = !activeJob;
  if (!activeJob) return;
  const job = activeJob, installing = (job.action === "apply-updates" || job.install_started), checking = job.action === "check-updates";
  const rows = Object.entries(job.items || {}), total = rows.length;
  const finishedPhases = job.action.startsWith("library-") ? ["installed", "removed", "reviewed"] : installing ? ["installed"] : ["audited", "testing", "ready"];
  const done = rows.filter(([,item]) => finishedPhases.includes(item.phase)).length;
  const failed = rows.filter(([,item]) => item.phase === "failed").length;
  const running = job.status === "running";
  const seconds = Math.max(0, Math.floor(((job.finished_at ? new Date(job.finished_at) : new Date()) - new Date(job.started_at)) / 1000));
  const elapsed = `${Math.floor(seconds / 60)}m ${seconds % 60}s`;
  const ready = job.status === "succeeded" && job.result?.confirmation;
  // AW-07: a typed cause names itself and its next action; the generic title is only for an untyped failure.
  // A shared/native unfinished result carries each release's own causes and the ordered prerequisites;
  // its headline is the first prerequisite, so a release that went stale after the job is not hidden.
  const unfinished = running ? null : JobIssues?.unfinished(job.result);
  const issue = running ? null : unfinished ? unfinished.headline : JobIssues?.describe(job.result?.issue);
  const title = issue ? issue.label : job.action.startsWith("library-") ? (running ? human(job.phase) : job.status === "succeeded" ? "Action complete" : "Action needs attention") : jobConnectionLost ? "Progress connection lost" : job.status === "interrupted" ? "Update interrupted" : job.status === "failed" ? "Update needs attention"
    : ready ? "Ready to install" : job.status === "succeeded" ? installing ? "Updates installed — ready to play" : checking ? "Publisher check complete" : "Preparation complete"
      : checking ? "Checking publishers" : installing ? "Installing your updates" : "Preparing your updates";
  const message = jobConnectionLost ? "The server may still be working. Reconnect to check progress. Do not start the update again."
    : ["failed","interrupted"].includes(job.status) ? job.result?.message || job.message
      : ready ? "Your selected files are verified. Review them once and confirm installation."
        : running ? job.message : job.result?.message || (installing ? "The selected addon files were installed and verified." : "Your results are saved.");
  const count = total ? `${done} of ${total} ${job.action.startsWith("library-") ? "completed" : installing ? "installed" : "files checked"}${failed ? ` · ${failed} need attention` : ""}` : running ? "Working on your request" : "Finished";
  const byteSize = value => value < 1048576 ? `${Math.round(value / 1024)} KB` : `${(value / 1048576).toFixed(1)} MB`;
  panel.innerHTML = `<div class="job-heading"><h2>${esc(title)}</h2><span>${esc(elapsed)} elapsed</span></div>
    <p class="job-message" role="status">${esc(message)}</p>
    ${issue ? `${issue.evidence && issue.evidence !== message ? `<p class="job-message">${esc(issue.evidence)}</p>` : ""}<p class="job-next"><strong>Next step</strong> · ${issue.release ? `${esc(issue.release)}: ` : ""}${esc(issue.next)}</p>` : ""}
    <div class="job-total"><strong>${esc(count)}</strong><span>${running ? "Time remaining is not yet known" : ""}</span></div>
    <progress aria-label="${installing ? "Verified installed addons" : "Checked addon files"}" ${total ? `max="${total}" value="${done}"` : running ? "" : 'max="1" value="1"'}></progress>
    ${running && ["testing","backup","preflight","verifying_install","syncing","recovering"].includes(job.phase)
      ? `<div class="job-stage"><span>${esc(jobPhases[job.phase])}</span><progress aria-label="${esc(jobPhases[job.phase])}"></progress></div>` : ""}
    ${ready ? '<button class="button gold" data-resume-confirmation>Review and install</button>' : ""}
    ${jobConnectionLost ? '<button class="button secondary" data-reconnect-job>Reconnect to progress</button>' : ""}
    ${unfinished ? JobIssues.renderUnfinished(unfinished) : total ? `<details class="job-items" open><summary>Per-addon progress</summary><ul>${rows.map(([key,item]) => {
      const complete = finishedPhases.includes(item.phase);
      const waiting = item.phase === "queued" || item.phase === "built";
      const bytes = item.phase === "downloading" && Number.isFinite(item.bytes_done) && item.bytes_done >= 0;
      const knownSize = bytes && Number.isFinite(item.bytes_total) && item.bytes_total > 0;
      const bar = knownSize ? `max="${item.bytes_total}" value="${Math.min(item.bytes_done,item.bytes_total)}"`
        : complete ? 'max="1" value="1"' : waiting || !running || item.phase === "failed" ? 'max="1" value="0"' : "";
      return `<li><div><strong>${esc(item.name || addonName(key))}</strong><span>${esc(jobPhases[item.phase] || human(item.phase))}</span></div>
        <progress aria-label="${esc(item.name || addonName(key))} progress" ${bar}></progress>
        <small>${esc(bytes ? `${byteSize(item.bytes_done)} received${knownSize ? ` of ${byteSize(item.bytes_total)}` : " · total size unknown"}` : item.message || "Waiting its turn")}</small></li>`;
    }).join("")}</ul></details>` : ""}`;
  if ($("#library-work")) $("#library-work").innerHTML = panel.innerHTML;
}

function showBatchConfirmation(batch, result) {
  confirmedBatch = {...batch, confirmation:result.confirmation};
  showDialog(`<h2 id="details-title">Install ${result.operations.length} addon updates?</h2>
    <p>Steward verified these exact files and checked recovery in a disposable copy.</p>
    ${list(result.operations.map(row => `${addonName(row.key)} ${row.installed_version} → ${row.version}${
      row.omitted_folders?.length ? ` · Stays in the ZIP: ${row.omitted_folders.join(", ")}` : ""}`))}
    <p>Close WoW and other addon managers before installing.</p>
    <button class="button gold" data-confirm-batch>Install updates</button>
    <button class="button secondary" data-cancel-batch>Cancel</button>`);
}

async function followJob(job = null) {
  if (watchingJob) return null;
  watchingJob = true;
  try {
    if (job) activeJob = job;
    while (true) {
      const response = await fetch(new URL("api/job",location.href), {cache:"no-store", credentials:"omit"});
      if (!response.ok) throw new Error("Could not reconnect to update progress.");
      const current = (await response.json()).job;
      if (!current) return null;
      if (job && current.id !== job.id) throw new Error("Another update replaced the displayed job. Refresh records before continuing.");
      const wasBusy = batchBusy;
      activeJob = current;
      jobConnectionLost = false;
      batchBusy = current.status === "running";
      renderJob();
      if (data && wasBusy !== batchBusy) render();
      if (!batchBusy) {
        if (!job) await refresh(); // Reconnected pages must also refresh installed versions.
        return current;
      }
      await new Promise(resolve => setTimeout(resolve, 1000));
    }
  } catch (error) {
    jobConnectionLost = true;
    batchBusy = true; // A lost HTTP response never proves the worker stopped.
    renderJob();
    throw error;
  } finally {
    watchingJob = false;
  }
}

function updateChoices() {
  const plan = data.update_plan;
  if (selectedPlan !== plan.id) {
    // A new plan id invalidates earlier choices; name them instead of clearing silently.
    const change = ExactSelection.planChange(selectedPlan, plan, selectedUpdates, staleUpdates);
    if (change.cleared.length) clearedSelection = change.cleared.map(addonName);
    selectedPlan = plan.id;
    selectedUpdates = change.selected;
    staleUpdates = change.stale;
  }
  // A choice seen held or unproposed stays a changed choice even if the hold clears under this plan id.
  staleUpdates = ExactSelection.reconcile(plan, data.preparation, selectedUpdates, staleUpdates);
  return ExactSelection.choices(plan, data.preparation);
}

function updateActions(choices, view, reviews) {
  const count = view.picked.length;
  const hiddenAll = reviews.all.filter(item => item.hidden).length;
  const restartNeeded = data.dashboard_api !== 2;
  const disabled = restartNeeded || batchBusy || preparing || !["clear","cleared_by_user"].includes(data.apply_preview?.storage_gate)
    || data.session.live_writes_paused !== true;
  return `<div class="prep-actions" aria-label="Install reviewed addon updates">
    <button class="button gold" data-review-batch="all" ${disabled || !choices.length ? "disabled" : ""}
      aria-label="${esc(ExactSelection.batchLabel("Update All", reviews.all))}">Update All${choices.length ? ` (${choices.length}${hiddenAll ? ` · ${hiddenAll} hidden by search` : ""})` : ""}</button>
    <button class="button secondary" data-review-batch="selected" ${disabled || !view.canUpdateSelected ? "disabled" : ""}
      aria-label="${esc(ExactSelection.batchLabel("Update Selected", reviews.selected))}">Update Selected${count ? ` (${count}${view.hidden.length ? ` · ${view.hidden.length} hidden by search` : ""})` : ""}</button>
    <button class="button gold" data-review-batch="play" ${disabled ? "disabled" : ""}
      ${choices.length ? `aria-label="${esc(ExactSelection.batchLabel("Update all & play", reviews.all))}"` : ""}>${choices.length ? "Update all & play" : "Launch WoW"}</button>
    <label class="ai-brief-choice"><input id="ai-brief" type="checkbox" ${aiBrief ? "checked" : ""}> Summarize updated addons with AI <small>Optional · uses your Codex account</small></label>
    </div><p class="subtle">${restartNeeded ? "Restart the local dashboard with GUI-PREVIEW.cmd to enable these controls."
      : choices.length ? "Update all available addons, or select any number below. Steward handles the order and shows progress for every addon."
      : "Run Check for Updates for available versions. Check the verification issues below."}</p>`;
}

function preparationResults() {
  const batch = data.update_plan.proposed;
  const receipts = data.preparation || {};
  const checked = batch.filter(key => receipts[key]?.status === "audited").length;
  const needsReview = batch.filter(key => ["held","audited_with_holds"].includes(receipts[key]?.status));
  return {total:batch.length, checked, needsReview, pending:batch.length - checked - needsReview.length};
}

function preparationCount({checked, needsReview, pending}) {
  const held = needsReview.length;
  return `${checked} checked and saved · ${held} ${held === 1 ? "needs" : "need"} verification${pending ? ` · ${pending} waiting to be checked` : ""}`;
}

function preparationPanel(result) {
  const {total, checked, needsReview, pending} = result;
  const hasResults = checked + needsReview.length > 0;
  const complete = total > 0 && pending === 0;
  const retry = needsReview.some(key => data.preparation[key].status === "held");
  const buttonLabel = preparing ? "Preparing updates…" : retry ? "Retry preparation" :
    complete ? "Recheck saved files" : hasResults ? "Continue preparation" : "Prepare Updates";
  const title = preparing ? "Preparing updates" : complete ? "Preparation complete" :
    hasResults ? "Preparation results so far" : total ? "Prepare your updates" : "No updates to prepare";
  return `<div class="prep-panel">
    <h3>${title}</h3>
    ${preparing
      ? `<p>Steward is checking ${total} update files outside WoW. It reuses saved files and downloads anything missing.</p><progress aria-label="Checking update files"></progress>`
      : hasResults ? `<p><strong>${preparationCount(result)}</strong></p>`
      : total ? "<p>Prepare saves and checks the update files in Steward, outside WoW.</p>"
        : "<p>Check for Updates to refresh the list from publishers.</p>"}
    ${!preparing && needsReview.length ? `<div class="prep-actions"><span>Next step</span>
      ${needsReview.map(key => action(key, `Review ${addonName(key)}`)).join("")}</div>` : ""}
    <p>${data.session.live_writes_paused === true ? "<strong>Installation is paused between confirmed batches.</strong> Preparation leaves the installed addons as they are."
      : "Installation is a separate step."}</p>
    ${preparationNotice ? `<p class="prep-message">${esc(preparationNotice)}</p>` : ""}
    ${total ? `<p><button class="button ${complete && !retry ? "secondary" : "gold"}" data-prepare
      ${preparing || batchBusy ? 'disabled aria-busy="true"' : ""}>${buttonLabel}</button></p>` : ""}
    </div>`;
}

function preparedRow(receipt) {
  if (!receipt || !Object.hasOwn(prepLabels, receipt.status)) return "";
  return `<div class="prepared-row">${label(prepLabels[receipt.status],
    receipt.status === "audited" ? "publisher-state" : "publisher-unresolved")}
    ${receipt.holds.length ? list(receipt.holds) : ""}
    ${receipt.notes?.length ? list(receipt.notes) : ""}
    ${receipt.sha256 ? `<small>ZIP SHA-256 <code title="${esc(receipt.sha256)}">${esc(receipt.sha256.slice(0,12))}</code></small>` : ""}</div>`;
}

function applyPreview() {
  const preview = data.apply_preview;
  if (!preview || !data.update_plan.proposed.length) return "";
  const {operations, english_only:english, storage_gate:storageGate} = preview;
  const storage = {cleared_by_user:"Storage gate cleared on user confirmation.", clear:"Storage gate clear in the local record.",
    blocked:"Storage gate blocks live writes.", unknown:"Storage gate status needs verification."};
  const pause = data.session.live_writes_paused === true ? "Live writes are paused."
    : data.session.live_writes_paused === false ? "Live preflight is required." : "Live-write pause status needs verification.";
  const rehearsed = operations.filter(row => row.rehearsed).length;
  const managed = operations.filter(row => row.route === "instawow").length;
  const row = item => `<tr><td>${esc(addonName(item.key))}</td>
    <td data-label="Recorded installed">${esc(item.installed_version)}</td>
    <td data-label="Prepared version">${esc(item.version)}${item.rehearsed ? "<small>Rehearsed and rolled back in isolation</small>" : ""}</td>
    <td data-label="Route">${item.route === "instawow" ? "instawow" : "Manual publisher archive"}</td>
    <td data-label="Affected addon folders">${esc(item.folders.join(", "))}
      ${item.omitted_folders.length ? `<small>Stays in the ZIP: ${esc(item.omitted_folders.join(", "))}</small>` : ""}</td></tr>`;
  const scope = operations.length ? `<p><strong>${operations.length} prepared updates</strong> · ${rehearsed} rehearsed in a disposable copy.</p>
    <p>Recovery scope includes the listed addon folders${managed ? ` and the instawow profile database for ${managed} managed updates` : ""}.</p>
    <details class="prep-details"><summary>Review installed versions, prepared versions and affected folders</summary>
      <table class="collection-table review-table"><thead><tr><th scope="col">Addon</th><th scope="col">Recorded installed</th>
        <th scope="col">Prepared version</th><th scope="col">Route</th><th scope="col">Affected addon folders</th></tr></thead>
        <tbody>${operations.map(row).join("")}</tbody></table></details>`
    : "<p>Finish preparing the exact update batch to see its recovery scope.</p>";
  return `<div class="prep-panel"><h3>Apply Prepared Updates preview</h3>
    <p>${storage[storageGate] || storage.unknown} <strong>${pause}</strong></p>
    ${scope}
    ${english ? `<p><strong>Optional English-only update</strong> · ${esc(addonName(english.key))} ${esc(english.version)} by manual publisher archive.
      The reviewed option skips <code>${esc(english.omitted_folders[0])}</code> and affects ${english.folders.length} addon folders.
      ${english.rehearsed ? "This option was rehearsed and rolled back in isolation." : ""}</p>
      <details class="prep-details"><summary>Review English-only addon folders</summary><p>${esc(english.folders.join(", "))}</p></details>` : ""}
    ${operations.length ? "<p class=\"subtle\">Before a live update, close WoW and its updaters and run scoped preflight to verify the live files and recovery copies.</p>" : ""}
    </div>`;
}

function releaseComparisons() {
  const rows = data.packages.filter(p => p.release_channels?.beta && searchMatch(p));
  return `<details class="notice review-other"><summary>Stable and beta releases · ${rows.length} recorded comparisons</summary>
    <p>Publisher notes describe the changes between releases. Beta and other prerelease listings are informational.</p>
    ${rows.length ? rows.map(p => `<details class="check-evidence"><summary>${esc(p.name)} · beta ${esc(p.release_channels.beta.version)}</summary>
      <div class="row-grid">${[["stable","Stable"],["beta","Beta / prerelease"]].map(([key,title]) => {
        const item = p.release_channels[key];
        return `<article class="card"><h3>${title}</h3>${item ? `<strong>${esc(item.version)}</strong>
          <small>Publisher file ID ${esc(item.file_id)}${item.published_at ? ` · ${esc(date(item.published_at))}` : ""}</small>
          <p>${esc(item.compatibility)}</p><p class="publisher-notes">${esc(item.notes || "No release notes were captured.")}</p>
          ${officialLink(item.url,"Publisher release notes ↗")}` : "<p>No stable release was recorded in this publisher check.</p>"}</article>`;
      }).join("")}</div></details>`).join("") : "<p>No beta releases were recorded in the displayed results. Check for Updates to refresh publisher coverage.</p>"}
    </details>`;
}

function releaseExcerpt(notes) {
  const lines = String(notes || "").split(/\r?\n/).map(line => line.trim())
    .filter(line => line && !/^(?:#|build:|<!--|---|===)/i.test(line))
    .map(line => line.replace(/^[-*+]\s+/, "").replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
      .replace(/https?:\/\/\S+/g, "").replace(/[*`]/g, "").trim())
    .filter(Boolean);
  const excerpt = lines.slice(0, 3).join(" · ");
  return excerpt.length > 240 ? excerpt.slice(0, 237).replace(/\s+\S*$/, "") + "…" : excerpt;
}

function reviewTable(rows) {
  const versionCell = version => esc(version || "—");
  const choices = new Set(updateChoices());
  // Checked follows the live choice: a changed (stale) choice shows unchecked, so checking it re-selects the current release.
  const live = new Set(ExactSelection.state(data.update_plan, data.preparation, selectedUpdates, () => true, staleUpdates).picked);
  return `<table class="collection-table review-table"><thead><tr><th scope="col">Addon</th><th scope="col">Installed</th><th scope="col">New version</th><th scope="col">Source</th><th scope="col">Status</th></tr></thead><tbody>${rows.map(row => {
    const receipt = data.preparation?.[row.key];
    const held = row.decision === "held" || ["held","audited_with_holds"].includes(receipt?.status);
    const details = row.candidate_version && data.packages.find(p => p.key === row.key);
    const release = details?.release_channels?.stable;
    const fullNotes = details?.changelog?.version === row.candidate_version ? details.changelog.notes : release && release.file_id === row.candidate_file_id && release.version === row.candidate_version ? release.notes : "";
    const notes = releaseExcerpt(fullNotes);
    return `
    <tr data-decision="${esc(row.decision)}">
      <td>${choices.has(row.key) ? `<input type="checkbox" data-update-choice="${esc(row.key)}" aria-label="${esc(ExactSelection.checkboxLabel(row))}"
        ${live.has(row.key) ? "checked" : ""} ${batchBusy ? "disabled" : ""}>` : ""}
        <button class="addon-name" data-package="${esc(row.key)}">${esc(row.name)}</button></td>
      <td data-label="Installed">${versionCell(row.installed_version,row.installed_file_id,row.provider)}</td>
      <td data-label="New version">${versionCell(row.candidate_version,row.candidate_file_id,row.provider)}
        ${changelogLink(data.packages.find(p=>p.key===row.key))}${notes ? `<details class="release-notes"><summary>${esc(notes)}</summary><p>${esc(fullNotes)}</p></details>` : ""}</td>
      <td data-label="Source">${esc(row.provider)}${row.repository ? `<small>${esc(row.repository)}</small>` : ""}${row.project_id ? `<small>Project ${esc(row.project_id)}</small>` : ""}
        ${row.installed_version ? `<small>${esc(row.route)}</small>` : ""}
        ${row.checked_at ? `<small><time datetime="${esc(row.checked_at)}">${esc(date(row.checked_at))}</time>${row.check_freshness === "stale" ? " · Stale" : ""}</small>` : ""}
        <button class="text-button" data-source-picker="${esc(row.key)}">Change source</button></td>
      <td data-label="Decision">${choices.has(row.key) ? `<button class="button secondary" data-review-batch="one:${esc(row.key)}" ${batchBusy ? "disabled" : ""}>Update</button>` : receipt ? "" : label(reviewLabels[row.decision],row.decision === "held" ? "publisher-unresolved" : "publisher-state")}
        ${(!receipt || receipt.status === "pending") && row.reasons.length ? (held ? list(row.reasons) : `<details><summary>Update details</summary>${list(row.reasons)}</details>`) : ""}
        ${preparedRow(receipt)}
        ${held && row.diagnostic_available ? `<button class="text-button" data-package="${esc(row.key)}" data-show-diagnostic
          aria-label="Diagnostic summary for ${esc(row.name)}">Diagnostic summary</button>` : ""}</td>
    </tr>`;
  }).join("")}</tbody></table>`;
}

// The visible review for one button: the same entries as its accessible label and its submitted keys.
function reviewList(entries, title) {
  return `<ul aria-label="${esc(title)}">${entries.map(item => `<li data-update-key="${esc(item.key)}"><strong>${esc(item.name)}</strong> ${esc(item.release)}
    <small>${esc(item.source)}${item.hidden ? " · Hidden by the current search" : ""}</small></li>`).join("")}</ul>`;
}

function review() {
  const plan = data.update_plan;
  const coverage = data.updates.coverage;
  const result = preparationResults();
  const choices = updateChoices();
  const selection = ExactSelection.state(plan, data.preparation, selectedUpdates, searchMatch, staleUpdates);
  const changedNotice = ExactSelection.excludedNotice(selection, addonName);
  const reviews = ExactSelection.reviews(plan, selection);
  const selectedReview = reviews.selected;
  const rows = plan.rows.filter(searchMatch);
  const available = rows.filter(row => choices.includes(row.key));
  const held = rows.filter(row => row.decision === "held" ||
    (row.decision === "proposed" && !choices.includes(row.key)));
  const other = rows.filter(row => row.decision === "matched" || row.decision === "outside_batch");
  const visible = query ? rows : available;
  const lastChecked = date(data.updates.checked_at);
  $("#result-count").textContent = `${rows.length} of ${plan.rows.length} records · search leaves batch membership fixed`;
  $("#view-note").textContent = "Scope covers the entire recorded Forever client";
  return `<section class="review-summary update-workbench" aria-label="Update batch summary">
    <div class="update-workbench-bar">
      <h2>Addon updates</h2>
      ${updateActions(choices, selection, reviews)}
    </div>
    <div class="changes-toolbar"><button class="button secondary" data-changes="all">Read changes & summarize</button><button class="text-button" data-changes="selected" ${selectedUpdates.size ? "" : "disabled"}>Selected addons only</button><span class="subtle">Publisher notes are free to read. AI summary is optional.</span></div>
    ${changesHistory()}
    <dl class="update-counts">
      <div><dt>Available updates</dt><dd>${choices.length}</dd></div>
      <div><dt>Saved and audited</dt><dd>${result.checked}</dd></div>
      <div><dt>Need attention</dt><dd>${(plan.counts.held || 0) + result.needsReview.length}</dd></div>
      <div><dt>Last publisher check</dt><dd><time datetime="${esc(data.updates.checked_at)}">${esc(lastChecked)}</time></dd></div>
    </dl>
    <div class="selection-tools" aria-label="Select addon updates">
      <button class="button secondary" data-select-updates="all" ${batchBusy || preparing || !choices.length ? "disabled" : ""}>Select all (${choices.length})</button>
      <button class="button secondary" data-select-updates="visible" ${batchBusy || preparing || !available.length ? "disabled" : ""}>Select shown (${available.length})</button>
      <button class="text-button" data-select-updates="none" ${batchBusy || preparing || !selectedUpdates.size ? "disabled" : ""}>Clear selection</button>
      <span role="status">${esc(ExactSelection.counts(selection))}${selection.hidden.length
        ? ` · Outside the search: ${esc(selectedReview.filter(item => item.hidden).map(item => `${item.name} ${item.release}`).join(", "))}` : ""}</span>
    </div>
    ${changedNotice ? `<div class="notice" role="alert"><p><strong>${esc(changedNotice.title)}</strong> ${esc(changedNotice.message)}</p>
      <button class="button secondary" data-select-updates="drop">Drop changed choices</button></div>` : ""}
    ${clearedSelection.length ? `<p class="notice" role="alert">The update plan changed after you selected ${esc(clearedSelection.join(", "))}. Those choices were cleared. Review the current versions and select again.</p>` : ""}
    ${selectedReview.length || reviews.all.length ? `<details class="selection-review"><summary>Review exact updates · ${selectedReview.length} selected · ${reviews.all.length} available${reviews.all.some(item => item.hidden) ? ` · ${reviews.all.filter(item => item.hidden).length} hidden by search` : ""}</summary>
      <p class="subtle">Each button submits exactly the releases listed for it with plan <code>${esc(plan.id.slice(0,12))}</code>. There is no further confirmation step.</p>
      <h3>Update Selected (${selectedReview.length})</h3>
      ${selectedReview.length ? reviewList(selectedReview, "Releases Update Selected installs")
        : `<p class="subtle">${selection.excluded.length ? `Changed choices are not included. ${selection.reselectable.length ? "Re-select the current release from its row, or drop the changed choices first." : "Drop them first."}` : "Nothing selected."}</p>`}
      <h3>Update All and Update all &amp; play (${reviews.all.length})</h3>
      ${reviewList(reviews.all, "Releases Update All installs")}</details>` : ""}
    <details class="prep-details update-evidence" ${preparing ? "open" : ""}><summary>Preparation and recovery details</summary>
      ${preparationPanel(result)}
      ${applyPreview()}
      ${plan.counts.held ? `<p><strong>Verification before preparation</strong> · See the exact issues in the addon list below.</p>` : ""}
      <p>Close WoW and other addon managers before confirming installation.</p>
      <p><strong>Proposed updates</strong> · ${esc(plan.proposed.map(addonName).join(", ") || "No packages")}</p>
      ${coverage ? `<small>Recorded scan · ${coverage.newer} newer candidates · ${coverage.unresolved} unresolved · ${coverage.current} matched${coverage.not_checked ? ` · ${coverage.not_checked} not checked` : ""} · ${esc(date(data.updates.checked_at))}</small>` : ""}
      <small>Recorded Forever build ${esc(plan.target_build || "unverified")} · Plan <code title="${esc(plan.id)}">${esc(plan.id.slice(0,12))}</code></small>
    </details>
    </section>`
    + (visible.length ? reviewTable(visible) : query ? empty() :
      `<div class="empty update-empty">${glyph("update")}<h2>No eligible updates</h2>
        <p>${held.length ? "Open the list below to see what needs verification." : "Check publishers for new addon versions."}</p></div>`)
    + (!query && held.length ? `<details class="review-other"><summary>${held.length} need verification</summary>${reviewTable(held)}</details>` : "")
    + (!query && other.length ? `<details class="review-other"><summary>${other.length} matched or outside the update batch</summary>${reviewTable(other)}</details>` : "")
    + releaseComparisons();
}

function features() {
  $("#result-count").textContent="Your feature plan";
  $("#view-note").textContent="Manual choices and optional AI drafts. Game settings stay separate.";
  return '<feature-owner-editor></feature-owner-editor>';
}
async function featureTransport(action, payload) {
  const options={credentials:"omit",mode:"same-origin",referrerPolicy:"origin"};
  const response=await fetch(new URL("api/feature-plan",location.href), action === "snapshot" ? options : {...options,method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({...payload,action})});
  let result=await response.json();
  if(!response.ok) throw new Error(result.message || "Could not open the feature plan.");
  if(response.status===202) {
    const id=result.job.id;
    for(;;) {
      await new Promise(resolve=>setTimeout(resolve,1200));
      const poll=await fetch(new URL("api/feature-job",location.href),options);
      const current=await poll.json();
      if(!poll.ok || current.job?.id!==id) throw new Error("The draft job changed. Refresh the plan to read the saved draft.");
      if(current.job.status==="running") continue;
      if(current.job.status!=="succeeded") throw new Error(current.job.result?.message || "Codex could not finish. Manual editing remains available.");
      result=current.job.result;break;
    }
  }
  return result;
}
async function launchOnly() {
  try {
    const response=await fetch(new URL("api/launch-wow",location.href),{method:"POST",credentials:"omit",mode:"same-origin",referrerPolicy:"origin"});
    const result=await response.json();$("#update-check-status").textContent=result.message;
  } catch(error) {$("#update-check-status").textContent="Could not request WoW launch. Keep the dashboard running and try again.";}
}
let summaryNoticeTimer=null;
async function followSummaryNotice() {
  clearTimeout(summaryNoticeTimer);
  try {
    const response=await fetch(new URL("api/summary-job",location.href),{credentials:"omit",cache:"no-store"});
    if(!response.ok)return;
    const {job}=await response.json();if(!job)return;
    let notice=$("#summary-job-notice");
    if(!notice){notice=document.createElement("div");notice.id="summary-job-notice";notice.className="notice";$("#content").before(notice);}
    notice.innerHTML=`<span>${esc(job.status==="running" ? "Your optional update brief is being written. You can keep playing." : job.status==="succeeded" ? "Your update brief is ready." : job.result?.message||"The optional brief could not finish. Updates are unaffected.")}</span> <button class="text-button" data-saved-changes="${esc(job.plan)}">Read changes & brief</button>`;
    if(job.status==="running")summaryNoticeTimer=setTimeout(followSummaryNotice,1500);
  } catch(error) {summaryNoticeTimer=setTimeout(followSummaryNotice,4000);}
}

function testCard(t) {
  return `<article class="card"><div class="card-header"><h3>${esc(t.action)}</h3>${status(t.status)}</div><p><strong>Pass condition:</strong> ${esc(t.pass_condition)}</p><div class="detail-meta">${t.addons.map(k => `<span class="chip">${esc(addonName(k))}</span>`).join("")}</div>${t.unreachable_reason ? `<p>${esc(t.unreachable_reason)}</p>` : ""}<details class="check-evidence" ${t.evidence.length ? "open" : ""}><summary>${t.evidence.length} recorded observations</summary>${list(t.evidence)}</details></article>`;
}

function tests() {
  const rows = data.tests.filter(t => searchMatch(t));
  $("#result-count").textContent = `${rows.length} tests · ${data.test_counts.passed} passed · ${data.test_counts.with_evidence} contain observations`;
  $("#view-note").textContent = "No test is executed by the preview";
  return `<div class="notice">A window opening, a checksum, or a DBM test warning cannot establish a complete runtime pass. The status shown is the status recorded in the smoke-test evidence.</div>` + (rows.length ? `<div class="cards">${rows.map(testCard).join("")}</div>` : empty());
}

function health() {
  const blockers = data.session.blockers.filter(searchMatch);
  const controls = data.native_controls.filter(searchMatch);
  $("#result-count").textContent = `${blockers.length} recorded blockers · ${controls.length} native controls pending`;
  $("#view-note").textContent = "Recorded state; current process gate is not checked";
  return `<div class="card"><p class="eyebrow">NEXT SAFE ACTION · REVIEW BEFORE LIVE WORK</p><h2>Resume from evidence.</h2><p>${esc(data.session.next_action || "Review package evidence and resolve missing inputs before planning a live change.")}</p><div class="journey"><span class="next">1 · Confirm client & updater closure</span><span>2 · Verify target & protected files</span><span>3 · Confirm recovery</span><span>4 · Make one scoped change</span></div><p class="subtle">This preview does not run these gates or authorize a write. A previously recorded open gate may no longer be valid.</p></div><div class="row-grid detail-section"><article class="card"><p class="eyebrow">PROTECTED PROJECT</p><h3>Emberkeep / Wayfarer</h3><p>${esc(human(data.session.protected_verification))}</p><p>Existing source, profiles, keybindings, and saved data stay under their established ownership. A fresh integrity check belongs in the live preflight.</p></article><article class="card"><p class="eyebrow">RECOVERY</p><h3>A route back, before a change</h3><p>Use the local <strong>reports/rollback.md</strong> and the package's exact ownership record before an update. This preview has not checked backup readability or current live-file hashes.</p><p class="subtle">Update All and Update Selected are available on the Updates page. This section is for optional troubleshooting.</p></article></div>${controls.length ? `<section class="detail-section"><h3>Native controls still to check</h3><div class="cards">${controls.map(c => `<article class="card"><div class="card-header"><h3>${esc(c.control)}</h3>${status(c.status)}</div><p>${esc(addonName(c.addon))} · ${esc(c.route)}</p><div class="setting"><span>Observed default</span><span>${esc(c.observed_default)}</span></div><div class="setting"><span>Target</span><span>${esc(c.target)}</span></div><p class="subtle">Use the supported in-game control; no setting is changed here.</p></article>`).join("")}</div></section>` : ""}<section class="detail-section"><h3>Recorded blockers</h3>${blockers.length ? list(blockers) : empty()}</section>`;
}

function modes() {
  const rows = data.profiles.filter(searchMatch);
  $("#result-count").textContent = `${rows.length} mode targets · Exploration is the default target`;
  $("#view-note").textContent = "Documented targets, not live profile switches";
  return `<div class="notice"><strong>These modes are plans, not an applied global preset.</strong> Use supported addon controls out of combat. Preserve the common layout, learned-spell bindings, and manual equipment sets; a mode does not automatically equip or play.</div>` + (rows.length ? `<div class="cards">${rows.map(p=>`<article class="card"><div class="card-header"><h3>${esc(p.name)}</h3>${p.default ? label("Default target","staged") : label("Alternate target")}</div><p>${esc(p.description)}</p><div class="settings-grid">${Object.entries(p.settings).map(([k,v])=>`<div class="setting"><span>${esc(human(k))}</span><span>${esc(typeof v === "boolean" ? v ? "On" : "Off" : v)}</span></div>`).join("")}</div></article>`).join("")}</div>` : empty());
}

function render() {
  if (!data) return;
  document.title = `${views[view][0]} · Forever Steward`;
  $("#main").dataset.currentView = view;
  $("#nav-review-count").textContent = String(data.update_plan.proposed.length);
  $("#page-title").textContent = views[view][0]; $("#page-subtitle").textContent = views[view][1];
  $("#breadcrumb").textContent = view === "review" ? "REVIEW UPDATES" : view.toUpperCase();
  document.querySelectorAll("[data-view]").forEach(el => { el.classList.toggle("active",el.dataset.view===view); if (el.dataset.view===view) el.setAttribute("aria-current","page"); else el.removeAttribute("aria-current"); });
  if (view === "review") $("#review-updates").setAttribute("aria-current","page");
  else $("#review-updates").removeAttribute("aria-current");
  document.querySelectorAll("[data-filter]").forEach(el => el.setAttribute("aria-pressed",String(view === "collection" && el.dataset.filter === stateFilter)));
  document.querySelectorAll("[data-attention]").forEach(el => el.setAttribute("aria-pressed",String(view === "collection" && el.dataset.attention === attentionFilter)));
  ["#hero", "#stats", "#addon-basics", "#attention"].forEach(id => $(id).hidden = view !== "collection");
  $("#hero").hidden = view !== "collection" || data.counts.installed > 0;
  $("#attention").hidden = view !== "collection" || !Object.values(data.attention_counts).some(Boolean);
  ["#state-filter","#group-filter","#sort"].forEach(id => $(id).hidden = view !== "collection");
  $("#toolbar").hidden = view === "features";
  $("#state-filter").value = stateFilter;
  $("#sort").value = sort;
  $("#search").placeholder = view === "collection" ? "Search addons, folders, or evidence…" : `Search ${view === "health" ? "blockers and native controls" : view === "review" ? "addons, versions, or verification reasons" : view}…`;
  $("#clear-filters").hidden = !(query || (view === "collection" && [stateFilter, groupFilter, attentionFilter].some(filter => filter !== "all")));
  $("#content").innerHTML = (view === "collection" ? `<div class="library-actions"><button class="button secondary" data-add-library>+ Add addon</button><button class="button secondary" data-remove-library>Remove addons…</button><button class="button secondary" data-export-collection>Export collection</button><button class="button secondary" data-import-collection>Import collection</button><span class="subtle">Saved settings stay with your character.</span></div>` : "") + ({collection,updates,review,features,tests,health,modes,tools:toolsView}[view])();
  renderJob();
  const featureEditor=$("feature-owner-editor");
  if(featureEditor) {
    featureEditor.transport=featureTransport;
    featureEditor.addEventListener("plan-changed", async () => {
      try {
        const response=await fetch(new URL("api/snapshot",location.href),{credentials:"omit",mode:"same-origin"});
        if(response.ok) { data=await response.json(); $("#nav-features").textContent=data.features.filter(f=>!f.hidden).length; }
      } catch { /* The saved plan remains visible; normal refresh can retry the surrounding dashboard. */ }
    });
  }
}

let dialogTrigger = null, dialogPackage = null;
function showDialog(html) {
  $("#details-body").innerHTML = html;
  if (!$("#details").open) {
    dialogTrigger = document.activeElement;
    document.body.classList.add("dialog-open");
    $("#details").showModal();
  }
  $("#details").scrollTop = 0;
}

function diagnosticPanel(key) {
  return `<section class="detail-section" aria-labelledby="diagnostic-title">
    <h3 id="diagnostic-title">Diagnostic summary</h3>
    <p>Copy the saved facts for this addon to share with someone you choose.</p>
    <button id="copy-diagnostic-summary" class="button secondary" data-copy-diagnostic="${esc(key)}">Copy diagnostic summary</button>
    <p id="diagnostic-status" role="status" aria-atomic="true"></p>
    <textarea id="diagnostic-text" aria-label="Diagnostic summary text" rows="8" readonly hidden></textarea>
  </section>`;
}

async function copyDiagnostic(button) {
  if (button.hasAttribute("aria-busy")) return;
  const key = button.dataset.copyDiagnostic;
  const message = $("#diagnostic-status"), field = $("#diagnostic-text");
  const stillOpen = () => button.isConnected && $("#details").open && dialogPackage === key;
  button.setAttribute("aria-disabled", "true");
  button.setAttribute("aria-busy", "true");
  message.textContent = "Reading the saved summary…";
  try {
    const response = await fetch(new URL(`api/diagnostic/${encodeURIComponent(key)}`,location.href),
      {cache:"no-store", mode:"same-origin", credentials:"omit"});
    if (!response.ok) throw new Error("Summary unavailable");
    const {summary} = await response.json();
    if (typeof summary !== "string" || !summary.trim()) throw new Error("Empty summary");
    if (!stillOpen()) return;
    try {
      await navigator.clipboard.writeText(summary);
      message.textContent = "Diagnostic summary copied.";
    } catch {
      if (!stillOpen()) return;
      field.value = summary;
      field.hidden = false;
      field.focus();
      field.select();
      message.textContent = "Summary selected. Use your device’s copy command.";
    }
  } catch {
    if (stillOpen()) message.textContent = "Could not load the summary. Try again.";
  } finally {
    button.removeAttribute("aria-disabled");
    button.removeAttribute("aria-busy");
  }
}

// The release the user last reviewed in the open details dialog. A refresh compares against it, never replaces it silently.
let dialogRelease = null;
function openPackage(key, recheck = false) {
  const p = data.packages.find(x=>x.key===key);
  dialogPackage = key;
  if (!p) {
    // The open package left the recorded collection: replace the stale details with a notice naming what was reviewed.
    const gone = ExactSelection.detailNotice(recheck && dialogRelease?.key === key ? dialogRelease : null, null, false);
    showDialog(`<div class="notice" role="alert" data-package-missing><h2 id="details-title" tabindex="-1">${esc(gone.title)}</h2><p>${esc(gone.message)}</p></div>`);
    return gone;
  }
  const current = ExactSelection.detailRelease(data.update_plan, data.preparation, key);
  if (!recheck || dialogRelease?.key !== key) dialogRelease = {...current, name: p.name};
  const releaseChange = ExactSelection.detailChange(dialogRelease, current);
  const changedNotice = releaseChange ? `<div class="notice" role="alert" data-release-changed><p><strong>Release changed while these details were open.</strong>
    ${esc(releaseChange.message)} Changing this addon's source stays off until you review the current release below.</p>
    <button class="button secondary" data-ack-release>I reviewed the current release</button></div>` : "";
  const features = data.features.filter(f=>!f.hidden && (f.preferred_owner===key || f.supports.some(s=>s.addon===key)));
  const tests = data.tests.filter(t=>t.addons.includes(key));
  const diagnostic = data.update_plan.rows.some(row => row.key === key && row.diagnostic_available)
    ? diagnosticPanel(key) : "";
  const preparation = preparedRow(data.preparation?.[key]);
  showDialog(`<div class="detail-heading">${icon(p)}<div><h2 id="details-title" tabindex="-1">${esc(p.name)}</h2><p>${esc(p.description)}</p></div></div>${changedNotice}<div class="detail-meta">${label(p.selection)}${label(human(p.group))}${p.project_id ? label(`Project ${p.project_id}`) : ""}</div><div class="detail-status"><div><small>Package files</small>${badge(p.state)}<span class="version">${esc(p.version)}</span></div><div><small>Setup history</small><strong>${esc(human(p.activation))}</strong></div><div><small>Game check history</small><strong>${esc(human(p.runtime))}</strong></div></div>${preparation ? `<section class="detail-section"><h3>Preparation result</h3>${preparation}</section>` : ""}${diagnostic}<section class="detail-section"><h3>Current package record</h3><p>${esc(p.reason)}</p><p class="subtle">Publisher checks and candidate archives have their own evidence below.</p><div class="card-actions">${officialLink(p.project_url || p.source_url)}${p.source_url && p.source_url!==p.project_url ? officialLink(p.source_url,"Recorded release source ↗") : ""}</div></section>${p.attention.length ? `<section class="detail-section"><h3>Next attention</h3><div class="attention-cues">${attentionCues(p)}</div></section>` : ""}${changelogSection(p)}${sourcePanel(p, !!releaseChange)}<section class="detail-section"><h3>Publisher check</h3>${publisherSummary(p,true)}</section>${p.update ? `<section class="detail-section"><h3>Candidate update · ${esc(p.update.available_version)}</h3>${preparation ? "" : `${updateJourney(p.update)}<p>${esc(p.update.next_action)}</p><p>${esc(p.update.archive_audit_limit)}</p>`}<div class="detail-meta">${label(p.update.publisher_flavor || "Flavor unrecorded")}${label(p.update.publisher_game_version || "Build unrecorded")}${p.update.file_id ? label(`File ${p.update.file_id}`) : ""}</div>${p.update.archive_sha256 ? `<p class="subtle">Candidate archive SHA-256</p><div class="hash">${esc(p.update.archive_sha256)}</div>` : ""}<div class="card-actions">${officialLink(p.update.url,"Inspect publisher release ↗")}</div></section>` : ""}<section class="detail-section"><h3>Provenance & physical ownership</h3><div class="setting"><span>Package owner</span><span>${esc(p.manager)}</span></div><div class="setting"><span>Publisher</span><span>${esc(p.publisher)}</span></div><div class="setting"><span>Folders</span><span>${esc(p.folders.join(", ") || "Not recorded")}</span></div>${p.bundled_folders.length ? `<div class="setting"><span>Bundled folders · owned once</span><span>${esc(p.bundled_folders.join(", "))}</span></div>` : ""}${p.dependencies.length ? `<div class="setting"><span>Required packages</span><span>${esc(p.dependencies.join(", "))}</span></div>` : ""}${p.archive_sha256 ? `<p class="subtle">Recorded package archive SHA-256</p><div class="hash">${esc(p.archive_sha256)}</div>` : `<p class="subtle">No retained package archive hash is recorded.</p>`}${p.installed_sha256 ? `<p class="subtle">Recorded installed tree SHA-256 · distinct from the archive</p><div class="hash">${esc(p.installed_sha256)}</div>` : ""}<p class="subtle">Recorded hashes are displayed, not recomputed against the game or archive.</p></section><section class="detail-section"><h3>Evidence trail</h3>${list(p.evidence)}</section><section class="detail-section"><h3>Feature rules</h3>${list(p.rules)}${features.length ? `<div class="detail-meta">${features.map(f=>label(f.name || human(f.feature))).join("")}</div>` : ""}</section><section class="detail-section"><h3>Related runtime checks</h3>${tests.length ? tests.map(t=>`<div class="setting"><span>${esc(t.action)}</span><span>${esc(human(t.status))} · ${t.evidence.length} observations</span></div>`).join("") : `<p>No associated test is recorded.</p>`}</section>`);
  return releaseChange;
}

function showSources() {
  if (!data) return;
  dialogPackage = null;
  showDialog(`<h2 id="details-title">Local evidence sources</h2><section class="detail-section"><p>The preview displays these fixed project files. The shared evaluator may also check private cited UI receipts, which are never served as raw files. Check for Updates saves publisher metadata to the local report.</p><p>Harness revision: ${esc(date(data.freshness.revision_at))}. ${esc(data.freshness.scope)}</p>${data.freshness.revision_stale_inputs.length ? `<p class="notice">Changed since that revision: ${esc(data.freshness.revision_stale_inputs.join(", "))}</p>` : `<p>Displayed JSON fingerprints match the recorded harness revision.</p>`}${data.sources.map(s=>`<div class="source-row"><strong>${esc(s.path)}</strong><small>Modified ${esc(date(s.modified_at))}</small><code>${esc(s.sha256)}</code></div>`).join("")}</section>`);
}

let refreshRequest = 0;
async function refresh() {
  const request = ++refreshRequest;
  $("#refresh").disabled = true; $("#error").hidden = true;
  try {
    const response = await fetch(new URL("api/snapshot",location.href),{cache:"no-store",credentials:"omit"});
    if (!response.ok) throw new Error(`Local evidence request failed (${response.status}).`);
    const snapshot = await response.json();
    if (request !== refreshRequest) return false;
    // Reconcile changed choices on every snapshot, whichever view is open, so a hold that clears later is not missed.
    data = snapshot; updateChoices(); renderShell(); render();
    if (dialogPackage && $("#details").open) {
      const scroll = $("#details").scrollTop;
      // A changed candidate or eligibility is named at the top of the dialog instead of being redrawn silently.
      const releaseChange = openPackage(dialogPackage, true);
      $("#details").scrollTop = releaseChange ? 0 : scroll;
    }
    return true;
  } catch (error) {
    if (request !== refreshRequest) return false;
    $("#error").textContent = `${error.message} ${data ? "Previously displayed records may be stale." : "Keep the preview terminal open, then refresh."}`;
    $("#error").hidden = false;
    return false;
  } finally { if (request === refreshRequest) $("#refresh").disabled = false; }
}

async function checkForUpdates() {
  const button = $("#check-updates"), status = $("#update-check-status"), label = $("#check-updates-label"), hero = $("#hero-next");
  if (button.disabled || batchBusy || preparing) return;
  button.disabled = true;
  if (hero.dataset.checkUpdates) hero.disabled = true;
  button.setAttribute("aria-busy", "true");
  label.textContent = "Checking…";
  status.textContent = "Checking GitHub and CurseForge in the background…";
  try {
    // Firefox sends a null Origin for this POST under the page's no-referrer policy.
    // Send only the loopback origin, without the private URL path.
    const response = await fetch(new URL("api/check-updates",location.href),{
      method:"POST", mode:"same-origin", credentials:"omit", referrerPolicy:"origin",
      headers:{"X-Steward-Async":"1"}
    });
    if (!response.ok) {
      const failure = await response.json().catch(() => null);
      status.textContent = failure?.message || `Publisher check request failed (${response.status}). Reload the preview and try again.`;
      return;
    }
    const result = await jobResult(response);
    const refreshed = await refresh();
    const coverage = refreshed && data.updates.coverage;
    const summary = coverage ? ` ${coverage.newer} newer candidates · ${coverage.unresolved} unresolved.` : "";
    status.textContent = (refreshed ? `Publisher check complete.${summary}` : "Results saved. Use Refresh records to display them.")
      + (result.synced ? "" : " Local SQLite sync needs attention.");
  } catch {
    status.textContent = "Could not confirm the publisher check. Refresh records for saved results or try again.";
  } finally {
    label.textContent = "Check for Updates";
    button.removeAttribute("aria-busy");
    button.disabled = false;
    if (hero.dataset.checkUpdates) hero.disabled = false;
  }
}

async function prepareUpdates() {
  if (preparing || batchBusy || !data.update_plan.proposed.length) return;
  const planId = data.update_plan.id;
  const status = $("#prepare-announcement");
  preparing = true;
  preparationNotice = "";
  render();
  status.textContent = "Preparing updates in Steward, outside WoW.";
  try {
    const response = await fetch(new URL("api/prepare-updates",location.href),{
      method:"POST", mode:"same-origin", credentials:"omit", referrerPolicy:"origin",
      headers:{"X-Steward-Plan":planId, "X-Steward-Async":"1"}
    });
    const result = await jobResult(response);
    const refreshed = await refresh();
    if (!response.ok) {
      preparationNotice = result.message || "Preparation could not finish. Refresh records to see saved results.";
    } else if (!refreshed || data.update_plan.id !== planId) {
      preparationNotice = "Results were saved for the earlier batch. Review the current batch before continuing.";
    } else if (!result.synced) {
      preparationNotice = "Preparation results are saved. The local database copy needs a refresh.";
    }
    status.textContent = preparationNotice || `Preparation finished. ${preparationCount(preparationResults())}.`;
  } catch {
    preparationNotice = "Could not confirm the result. Refresh records to see what was saved.";
    status.textContent = preparationNotice;
  } finally {
    preparing = false;
    render();
    if (view === "review" && document.activeElement === document.body) $("[data-prepare]")?.focus();
  }
}

async function jobResult(response) {
  const result = await response.json();
  if (response.status !== 202) return result;
  const job = await followJob(result.job);
  if (job.status !== "succeeded") throw Object.assign(new Error(job.result?.message || "The update did not finish. Check its progress details."), {issueKind: job.result?.issue_kind ?? job.result?.issue?.kind, pending: job.result?.pending});
  return job.result;
}

async function requestBatch(route, batch) {
  const headers = {"X-Steward-Plan":batch.plan, "X-Steward-Addons":batch.keys.join(","), "X-Steward-Async":"1"};
  if (batch.launch) headers["X-Steward-Launch"] = "1";
  if (batch.brief) headers["X-Steward-Summary"] = "1";
  if (batch.confirmation) headers["X-Steward-Apply"] = batch.confirmation;
  const response = await fetch(new URL(`api/${route}`,location.href),{
    method:"POST", mode:"same-origin", credentials:"omit", referrerPolicy:"origin", headers
  });
  const result = await jobResult(response);
  if (!response.ok) throw new Error(result.message || "The selected batch could not be verified.");
  return result;
}

async function reviewBatch(scope) {
  if (batchBusy || preparing) return;
  updateChoices();
  // Exactly the reviewed keys for this button, bound to the reviewed plan id.
  const keys = ExactSelection.batchKeys(scope, data.update_plan, data.preparation, selectedUpdates, staleUpdates);
  if (!keys.length) { if (scope === "play") await launchOnly(); return; }
  const batch = {plan:data.update_plan.id, keys, launch:scope==="play", brief:aiBrief};
  const status = $("#update-check-status");
  batchBusy = true;
  render();
  status.textContent = "Preparing and verifying your selected update files…";
  try {
    const result = await requestBatch("update-addons", batch);
    // Installed choices are done; any other choice cleared by the new plan is still named.
    keys.forEach(key => selectedUpdates.delete(key));
    await refresh();
    status.textContent = `Updated ${result.installed} ${result.installed === 1 ? "addon" : "addons"}. ${result.launch?.message || "Ready to play."}`;
    if(result.summary_job) followSummaryNotice();
  } catch (error) {
    await refresh();
    status.textContent = error.message;
  } finally {
    batchBusy = jobConnectionLost;
    render();
  }
}

async function installBatch() {
  if (batchBusy || !confirmedBatch) return;
  const batch = confirmedBatch;
  confirmedBatch = null;
  $("#details").close();
  const status = $("#update-check-status");
  batchBusy = true;
  render();
  status.textContent = "Applying the confirmed updates and verifying the installed files…";
  try {
    const result = await requestBatch("apply-updates", batch);
    await refresh();
    status.textContent = `Installed and verified ${result.installed} addon update${result.installed === 1 ? "" : "s"}. You can launch WoW.`
      + (result.synced ? "" : " The local database copy needs a refresh.");
  } catch (error) {
    await refresh();
    status.textContent = error.message;
  } finally {
    batchBusy = jobConnectionLost;
    render();
  }
}

function clearFilters() { query="";stateFilter="all";groupFilter="all";attentionFilter="all";$("#search").value="";$("#group-filter").value="all";render();$("#search").focus(); }
document.addEventListener("click",event=>{
  const target=event.target.closest("button"); if (!target) return;
  if (target.dataset.view) setView(target.dataset.view);
  if (target.dataset.go) setView(target.dataset.go);
  if (target.dataset.package) {
    dialogRelease = null;
    openPackage(target.dataset.package);
    if (target.hasAttribute("data-show-diagnostic")) $("#copy-diagnostic-summary")?.focus();
  }

  if (target.hasAttribute("data-show-removed")) {showRemovedFeatures=!showRemovedFeatures;render();}
  if (target.dataset.tool) { toolsPanel = target.dataset.tool; setView("tools"); }
  if (target.dataset.changes) openChanges(target.dataset.changes);
  if (target.dataset.savedChanges) openSavedChanges(target.dataset.savedChanges);
  if (target.hasAttribute("data-summarize-changes")) summarizeChanges();
  if (target.dataset.sourcePicker) openSource(target.dataset.sourcePicker);
  if (target.dataset.saveSource) saveSource(target);
  if (target.dataset.copyDiagnostic) copyDiagnostic(target);
  if (target.dataset.checkUpdates) checkForUpdates();
  if (target.hasAttribute("data-prepare")) prepareUpdates();
  if (target.dataset.reviewBatch) reviewBatch(target.dataset.reviewBatch);
  if (target.dataset.selectUpdates && !batchBusy && !preparing) {
    const scope = target.dataset.selectUpdates;
    updateChoices();
    clearedSelection = [];
    const plan = data.update_plan;
    selectedUpdates = scope === "none" ? new Set() : scope === "drop" ? ExactSelection.dropExcluded(selectedUpdates, plan, data.preparation, staleUpdates)
      : scope === "all" ? ExactSelection.selectAll(selectedUpdates, plan, data.preparation, staleUpdates)
        : ExactSelection.selectShown(selectedUpdates, plan, data.preparation, searchMatch, staleUpdates);
    staleUpdates = ExactSelection.reconcile(plan, data.preparation, selectedUpdates, staleUpdates);
    render();
    $(`[data-select-updates="${scope}"]`)?.focus();
  }
  if (target.hasAttribute("data-resume-confirmation") && activeJob?.result?.confirmation && !batchBusy)
    showBatchConfirmation({plan:activeJob.plan, keys:activeJob.keys}, activeJob.result);
  if (target.hasAttribute("data-reconnect-job")) followJob().then(() => refresh()).catch(() => {});
  if (target.hasAttribute("data-confirm-batch")) installBatch();
  if (target.hasAttribute("data-cancel-batch")) $("#details").close();
  if (target.hasAttribute("data-ack-release") && dialogPackage) {
    dialogRelease = null;
    openPackage(dialogPackage);
    $("#details-title")?.focus();
  }
  if (target.dataset.filter) { stateFilter=target.dataset.filter;groupFilter="all";$("#group-filter").value="all";setView("collection"); }
  if (target.dataset.attention) {
    attentionFilter = attentionFilter === target.dataset.attention ? "all" : target.dataset.attention;
    render();
  }
  if (target.hasAttribute("data-clear")) clearFilters();
});
document.addEventListener("change",event=>{
  const {updateChoice:key} = event.target.dataset;
  if (!key || !updateChoices().includes(key)) return;
  ({selected: selectedUpdates, stale: staleUpdates} = ExactSelection.choose(selectedUpdates, staleUpdates, key, event.target.checked));
  clearedSelection = [];
  render();
  $(`[data-update-choice="${CSS.escape(key)}"]`)?.focus();
});
$("#search").addEventListener("input",event=>{query=event.target.value;render();});
$("#state-filter").addEventListener("change",event=>{stateFilter=event.target.value;render();});
$("#group-filter").addEventListener("change",event=>{groupFilter=event.target.value;render();});
$("#sort").addEventListener("change",event=>{sort=event.target.value;render();});
$("#clear-filters").addEventListener("click",clearFilters);
$("#refresh").addEventListener("click",refresh);
$("#check-updates").addEventListener("click",checkForUpdates);
$("#close-details").addEventListener("click",()=>$("#details").close());
$("#details").addEventListener("close",()=>{
  confirmedBatch = null;
  document.body.classList.remove("dialog-open");
  const fallback = dialogTrigger?.hasAttribute?.("data-undo-history") && $("#content [data-undo-history]");
  if (dialogTrigger?.isConnected) dialogTrigger.focus();
  else (fallback || $("#search")).focus();
  dialogTrigger = null;
  dialogPackage = null;
  dialogRelease = null;
});
$("#details").addEventListener("click",event=>{if(event.target===$("#details")){const r=event.target.getBoundingClientRect();if(event.clientX<r.left||event.clientX>r.right||event.clientY<r.top||event.clientY>r.bottom)event.target.close();}});
$("#sources-button").addEventListener("click",showSources);
document.addEventListener("keydown",event=>{if(event.key==="/"&&!$("#details").open&&!/INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName)){event.preventDefault();$("#search").focus();}});
window.addEventListener("hashchange",()=>{const next=location.hash.slice(1)||"review";if(views[next]&&view!==next)setView(next);});
if(views[location.hash.slice(1)])view=location.hash.slice(1);
if (["tests","health","modes"].includes(view)) { toolsPanel=view; view="tools"; }
refresh().then(() => {
  if (data?.dashboard_api === 2) followJob().catch(() => {});
});

document.addEventListener("change",event=>{if(event.target.id==="ai-brief")aiBrief=event.target.checked;});
followSummaryNotice();

let libraryCatalogue = null, libraryPlan = null, libraryBusy = false;
let importedRecipe = null, preparedCollection = null, exportUrl = null;
function addLibrary() {
  dialogPackage = null;
  showDialog(`<h2 id="details-title">Add an addon</h2><button class="button secondary" data-adopt-existing>Manage existing addons</button><p>Paste a GitHub or CurseForge link. See the release and its changes before installing.</p>
    <label for="library-url">Publisher link</label><input id="library-url" type="url" placeholder="https://github.com/author/addon" autocomplete="off">
    <label><input id="library-beta" type="checkbox"> Include beta releases</label>
    <div class="library-actions"><button class="button gold" data-find-library>Find releases</button><label class="button secondary" for="library-zip">Import publisher ZIP</label><input id="library-zip" type="file" accept=".zip" class="screen-reader-only"></div>
    <p class="subtle">Exact release links keep the version you chose. Downloads can be prepared while WoW is open; installation waits until it is closed.</p>
    <div id="library-result" role="status"></div><div id="library-work"></div>`);
  $("#library-url").focus();
}
async function libraryRequest(request) {
  const response = await fetch(new URL("api/library", location.href), {method:"POST", mode:"same-origin", credentials:"omit", referrerPolicy:"origin", headers:{"Content-Type":"application/json"}, body:JSON.stringify(request)});
  const result = await jobResult(response);
  if (!response.ok) throw Object.assign(new Error(result.message || "The action could not start."), {issueKind: result.issue_kind, pending: result.pending});
  return result;
}
async function libraryTask(run, finish) {
  if (libraryBusy || batchBusy || preparing) return;
  libraryBusy = true;
  try { await finish(await run()); }
  catch(error) { if ($("#library-result")) $("#library-result").textContent = error.message; else $("#update-check-status").textContent = error.message; }
  finally { libraryBusy = false; }
}
function showLibraryPlan(result) {
  libraryPlan = result;
  const removing = result.action === "remove";
  showDialog(`<h2 id="details-title">${removing ? "Remove selected addons?" : `${result.action === "update" ? "Update" : "Install"} ${esc(result.name)}?`}</h2>
    ${!removing ? `<p class="version">${result.previous ? esc(result.previous) + " → " : ""}${esc(result.version)}</p>` : ""}
    <p>${removing ? "These owned addon folders will be removed from WoW and update tracking." : "These folders will be installed from the reviewed publisher ZIP."}</p>
    ${list(result.folders)}${result.bytes ? `<p>${(result.bytes / 1048576).toFixed(1)} MB of addon files${removing ? "; retained recovery copies are separate" : ""}.</p>` : ""}
    <p>${esc(result.message)}</p><div class="library-actions"><button class="button gold" data-apply-library>${removing ? "Remove addons" : "Install"}</button><button class="button secondary" data-cancel-batch>Cancel</button></div><div id="library-result" role="status"></div><div id="library-work"></div>`);
}
function removeLibrary() {
  dialogPackage = null;
  const rows = data.packages.filter(p => p.state === "installed" && !p.bundled_by && !p.folders.some(f=>/^(wayfarer|emberkeep)$/i.test(f)));
  showDialog(`<h2 id="details-title">Remove addons</h2><p>Select the addons you no longer use. Required shared folders and saved settings are protected.</p>
    <div class="library-actions"><button class="text-button" data-library-select="all">Select all</button><button class="text-button" data-library-select="none">Clear selection</button></div>
    <div class="library-removals">${rows.map(p=>`<label><input type="checkbox" data-library-remove="${esc(p.key)}"> ${esc(p.name)} <small>${esc(p.version)}</small></label>`).join("")}</div>
    <button class="button gold" data-review-removal>Review removal</button><div id="library-result" role="status"></div><div id="library-work"></div>`);
}
$("#add-addon").addEventListener("click", addLibrary);
const recoveryFolderStates = {
  previous: "Matches the previous state",
  replacement: "Matches the replacement files",
  awaiting_restore: "Folder is missing and needs to be restored",
  blocked: "Folder could not be verified",
};

function recoveryJournal(result) {
  const {available, pending, last_recovered:last} = result;
  if (available === false) return `<p>Close WoW and other addon managers before restoring previous addon files and manager ownership.</p>
    <div class="library-actions"><button class="button gold" data-recover-library>Recover</button></div>`;
  if (available !== true) throw new Error("Recovery status could not be read.");
  return `${pending ? `<h3>Interrupted change</h3>
      ${pending.started_at ? `<p>Started ${esc(date(pending.started_at))}.</p>` : ""}
      ${pending.folders.length
        ? `<ul class="evidence-list">${pending.folders.map(({name, state}) => `<li><strong>${esc(name)}</strong><br>${esc(recoveryFolderStates[state] || "Folder could not be verified")}</li>`).join("")}</ul>`
        : "<p>No affected folders could be verified.</p>"}
      ${pending.can_recover
        ? "<p>Close WoW and other addon managers before restoring the previous addon files and manager ownership.</p>"
        : "<p>Recovery is blocked because Kitguide could not verify the affected folders or recovery records. Close WoW and other addon managers and recheck.</p>"}`
    : "<p>No interrupted change is waiting for recovery.</p>"}
    <div class="library-actions">
      ${pending?.can_recover ? `<button class="button gold" data-recover-library="${esc(pending.id)}">Restore previous files</button>` : ""}
      <button class="button secondary" data-recheck-recovery>Recheck recovery status</button>
    </div>
    ${last ? `<section class="detail-section"><h3>Last verified recovery</h3><p>Completed ${esc(date(last.recovered_at))}.</p>${list(last.folders)}<small>Receipt ${esc(last.id)}</small></section>` : ""}`;
}

async function checkRecovery(panel, request = {action:"recovery-status"}) {
  const dialog = $("#details");
  const isCurrent = () => dialog.open && panel.isConnected;
  if (!panel || !isCurrent()) return;
  const notice = panel.querySelector("[role=status]");
  const journal = panel.querySelector("[data-recovery-journal]");
  if (libraryBusy || batchBusy || preparing) {
    notice.textContent = "Another addon action is running. Recheck recovery status after it finishes.";
    return;
  }
  const recovering = request.action === "recover";
  const focusInJournal = journal.contains(document.activeElement);
  if (focusInJournal) $("#details-title").focus();
  journal.innerHTML = "";
  notice.textContent = recovering ? "Restoring the previous addon files…" : "Checking recovery status…";
  libraryBusy = true;
  let recoveryMessage = "";
  try {
    let result = await libraryRequest(request);
    if (recovering) {
      recoveryMessage = result.message || "Recovery complete.";
      await refresh();
      if (!isCurrent()) return;
      notice.textContent = recoveryMessage;
      if (!request.expected) {
        journal.innerHTML = '<div class="library-actions"><button class="button gold" data-cancel-batch>Back to collection</button></div>';
        if (focusInJournal && document.activeElement === $("#details-title"))
          journal.querySelector("button").focus();
        return;
      }
      result = await libraryRequest({action:"recovery-status"});
    }
    if (!isCurrent()) return;
    journal.innerHTML = recoveryJournal(result);
    notice.textContent = recoveryMessage;
    if (focusInJournal && document.activeElement === $("#details-title"))
      (journal.querySelector("[data-recheck-recovery]") || journal.querySelector("[data-recover-library]"))?.focus();
  } catch (error) {
    if (!isCurrent()) return;
    notice.textContent = [recoveryMessage, error.message].filter(Boolean).join(" ");
    journal.innerHTML = '<div class="library-actions"><button class="button secondary" data-recheck-recovery>Recheck recovery status</button></div>';
    if (focusInJournal && document.activeElement === $("#details-title"))
      journal.querySelector("button").focus();
  } finally {
    libraryBusy = false;
  }
}

function openRecovery() {
  dialogPackage = null;
  showDialog(`<h2 id="details-title" tabindex="-1">Recovery</h2><div id="recovery-panel">
    <p role="status"></p><div data-recovery-journal><div class="library-actions"><button class="button secondary" data-recheck-recovery>Recheck recovery status</button></div></div></div>`);
  $("#details-title").focus();
  checkRecovery($("#recovery-panel"));
}

$("#recover-library").addEventListener("click", openRecovery);

const undoFolderActions = {restore:"Restore", replace:"Replace with previous copy", remove:"Remove"};

function undoVersions(addons) {
  return `<ul class="evidence-list">${addons.map(({name, from_version, to_version}) =>
    `<li><strong>${esc(name)}</strong> · ${esc(from_version ?? "Removed")} → ${esc(to_version)}</li>`).join("")}</ul>`;
}

function undoHistory(result) {
  if (result.available === false) return "<p>Completed-change undo is available for a connected Kitguide library.</p>";
  if (!result.entries.length) return "<p>No recent verified updates or removals are available to review.</p>";
  return result.entries.map(({receipt, action, completed_at, addons}) => `<article class="library-release">
    <h3>${action === "remove" ? "Removal" : "Update"}</h3>
    <p>${completed_at ? esc(date(completed_at)) : `Receipt ${esc(receipt)}`}</p>
    ${undoVersions(addons)}
    <button class="button secondary" data-undo-preview="${esc(receipt)}"
      aria-label="Review undo for ${esc(addons.map(addon => addon.name).join(", "))}">Review undo</button></article>`).join("");
}

function undoPreview(result) {
  return `<h3 tabindex="-1">${result.action === "remove" ? "Review undo of removal" : "Review undo of update"}</h3>
    ${undoVersions(result.addons)}
    <h3>Addon folders</h3>
    <ul class="evidence-list">${result.folders.map(({name, action}) =>
      `<li><strong>${esc(name)}</strong> · ${esc(undoFolderActions[action])}</li>`).join("")}</ul>
    <p>Undo restores only addon folders and their library records. Saved settings (WTF and SavedVariables) are not changed.</p>
    <p>Close WoW and other addon managers before undoing the change. Kitguide checks the folders, dependencies and records again before it writes anything.</p>
    <div class="library-actions">
      <button class="button gold" data-undo-apply="${esc(result.id)}" data-receipt="${esc(result.receipt)}">Undo change</button>
      <button class="button secondary" data-undo-history>Back to recent changes</button>
    </div>`;
}

// AW-12: Recover versus a fresh review comes from the journal as it is now, never from the refused
// request's error kind (WoW opening between folder writes is game_open yet leaves an interrupted change).
// The server reads it into `pending`; without that, recovery status is read. Unreadable means Recover.
async function undoNeedsRecovery(error) {
  if (typeof error.pending === "boolean") return error.pending;
  try { return Boolean((await libraryRequest({action:"recovery-status"})).pending); }
  catch { return true; }
}

// A refused review or undo offers the next step: Recover first when a journal is pending, or a fresh review.
function undoBlocked(receipt, recover) {
  return `<div class="library-actions">
    ${recover ? '<button class="button gold" data-open-recovery>Review recovery</button>' : ""}
    ${receipt && !recover ? `<button class="button gold" data-undo-preview="${esc(receipt)}">Review this change again</button>` : ""}
    <button class="button secondary" data-undo-history>Reload recent changes</button></div>`;
}

async function showCompletedUndo(request = {action:"undo-history"}) {
  let panel = $("#completed-undo-panel");
  if (!panel || !$("#details").open) {
    dialogPackage = null;
    showDialog(`<h2 id="details-title" tabindex="-1">Undo a completed change</h2>
      <div id="completed-undo-panel"><p role="status"></p><div data-undo-content></div></div>`);
    panel = $("#completed-undo-panel");
  }
  const notice = panel.querySelector("[role=status]");
  const content = panel.querySelector("[data-undo-content]");
  const isCurrent = () => $("#details").open && panel.isConnected;
  const applying = request.action === "undo-apply";
  const reviewing = request.action === "undo-preview";
  const retry = '<button class="button secondary" data-undo-history>Reload recent changes</button>';
  if (libraryBusy || batchBusy || preparing) {
    if (!content.children.length) content.innerHTML = retry;
    notice.textContent = "Another addon action is running. Try again after it finishes.";
    return;
  }
  $("#details-title").focus();
  content.innerHTML = "";
  notice.textContent = applying ? "Undoing the completed change…" : reviewing ? "Checking the previous versions and folders…" : "Loading recent changes…";
  libraryBusy = true;
  let completedMessage = "";
  try {
    const result = await libraryRequest(request);
    if (applying) {
      completedMessage = result.message || "Change undone.";
      const refreshed = await refresh();
      if (!isCurrent()) return;
      notice.textContent = completedMessage + (refreshed && result.synced !== false ? "" : " Refresh the collection to reload its records.");
      content.innerHTML = `<p class="subtle">Receipt ${esc(result.receipt)}</p><button class="button gold" data-cancel-batch>Done</button>`;
    } else if (isCurrent()) {
      notice.textContent = "";
      content.innerHTML = reviewing ? undoPreview(result) : undoHistory(result);
    }
    if (isCurrent() && document.activeElement === $("#details-title"))
      content.querySelector(reviewing ? "h3" : "button")?.focus();
  } catch (error) {
    if (!isCurrent()) return;
    const recover = await undoNeedsRecovery(error);
    if (!isCurrent()) return;
    if (applying) await refresh();
    if (!isCurrent()) return;
    notice.textContent = [completedMessage, applying ? "The undo was not completed." : "", error.message,
      recover ? "Recover the interrupted change before undoing a completed change."
        : request.receipt ? "Review this change again to see what it would restore now." : ""].filter(Boolean).join(" ");
    content.innerHTML = undoBlocked(request.receipt, recover);
    if (document.activeElement === $("#details-title")) content.querySelector("button").focus();
  } finally {
    libraryBusy = false;
  }
}

document.addEventListener("click", event => {
  const button = event.target.closest("button"); if (!button) return;
  if (button.hasAttribute("data-open-recovery")) openRecovery();
  if (button.hasAttribute("data-undo-history")) showCompletedUndo();
  if (button.hasAttribute("data-undo-preview")) showCompletedUndo({action:"undo-preview",receipt:button.dataset.undoPreview});
  if (button.hasAttribute("data-undo-apply"))
    showCompletedUndo({action:"undo-apply",receipt:button.dataset.receipt,expected:button.dataset.undoApply});
  if (button.hasAttribute("data-import-collection")) {
    dialogPackage = null;
    showDialog(`<h2 id="details-title">Import collection</h2><p>Choose a Kitguide recipe or paste one publisher link per line. Your existing addons stay unchanged.</p><label for="collection-file">Collection file</label><input id="collection-file" type="file" accept=".json,.txt"><label for="collection-text">Recipe or links</label><textarea id="collection-text" rows="8"></textarea><button class="button gold" data-preview-collection>Preview collection</button><div id="library-result" role="status"></div><div id="library-work"></div>`);
  }
  if (button.hasAttribute("data-export-collection")) libraryTask(()=>libraryRequest({action:"export-collection"}), result=>{
    if(exportUrl) URL.revokeObjectURL(exportUrl);
    exportUrl=URL.createObjectURL(new Blob([JSON.stringify(result.recipe,null,2)],{type:"application/json"}));
    dialogPackage=null;
    showDialog(`<h2 id="details-title">Share your collection</h2><p>${result.recipe.addons.length} publisher links, with version references. No addon files, saved settings, credentials or personal paths.</p><a class="button gold" href="${esc(exportUrl)}" download="My collection.addonwell.json">Download collection recipe</a>${result.omitted.length ? `<p>These addons have no supported publisher link and were left out:</p>${list(result.omitted)}` : ""}<details><summary>Inspect shared contents</summary><pre class="note-text">${esc(JSON.stringify(result.recipe,null,2))}</pre></details>`);
  });
  if(button.hasAttribute("data-preview-collection")) libraryTask(()=>libraryRequest({action:"import-collection",recipe:$("#collection-text").value}), result=>{
    importedRecipe=result.recipe;
    const rows = result.rows.map(row => {
      const status = row.status === "missing" ? "New addition" : row.status === "already_installed" ? "Already installed" : "Needs review";
      const details = [status, row.family && `Package family: ${row.family}`, row.installed_version && `Installed ${row.installed_version}`,
        row.shared_version && `Shared ${row.shared_version}`, row.reason].filter(Boolean).join(" · ");
      return `<label><input type="checkbox" data-recipe-index="${row.index}" ${row.status === "missing" ? "checked" : "disabled"}> ${esc(row.name)} <small>${esc(details)}</small></label>`;
    }).join("");
    showDialog(`<h2 id="details-title">${esc(result.recipe.name)}</h2><p>${result.missing} missing · ${result.already_installed} already installed · ${result.rows.filter(row => row.status === "needs_review").length} need review. This import will only add what you select.</p><div class="library-removals">${rows}</div><label><input id="recipe-versions" type="checkbox"> Require the exact shared versions</label><p>If an exact shared release is missing or unavailable, that addon needs review.</p><button class="button gold" data-prepare-collection ${result.missing ? "" : "disabled"}>Review selected additions</button><div id="library-result" role="status"></div><div id="library-work"></div>`);

  });
  if(button.hasAttribute("data-prepare-collection")) {
    const indices = [...document.querySelectorAll("[data-recipe-index]:checked")].map(input => Number(input.dataset.recipeIndex));
    if (!indices.length) { $("#library-result").textContent = "Select at least one missing addon."; return; }
    const sharedVersions = $("#recipe-versions").checked;
    libraryTask(() => libraryRequest({action:"prepare-collection",recipe:importedRecipe,indices,shared_versions:sharedVersions}),result=>{
      preparedCollection=result;
      showDialog(`<h2 id="details-title">Collection additions</h2><p>${result.plans.length} addons are downloaded and ready to install.</p>${list(result.plans.map(p=>`${p.name} ${p.version} · ${p.folders.join(", ")}`))}${result.attention.length ? `<h3>Needs your choice</h3>${result.attention.map(p=>`<article class="library-release"><strong>${esc(p.name)}</strong><p>${esc(p.reason)}</p>${officialLink(p.url,"Publisher ↗")}${!sharedVersions && !p.family && p.url ? `<button class="text-button" data-import-choice="${esc(p.url)}">Choose release / import ZIP</button>` : ""}</article>`).join("")}` : ""}<p>Saved settings and existing addons stay unchanged. Close WoW and updaters before installing.</p><button class="button gold" data-apply-collection ${result.plans.length ? "" : "disabled"}>Install ${result.plans.length} additions</button><div id="library-result" role="status"></div><div id="library-work"></div>`);
    });
  }
  if(button.dataset.importChoice){addLibrary();$("#library-url").value=button.dataset.importChoice;}
  if(button.hasAttribute("data-apply-collection")) libraryTask(()=>libraryRequest({action:"apply-collection",plans:preparedCollection.plans.map(p=>p.plan)}),async result=>{
    await refresh();showDialog(`<h2 id="details-title">Collection imported</h2><p>${esc(result.message)}</p><button class="button gold" data-cancel-batch>Done</button>`);
  });
  if (button.hasAttribute("data-add-library")) addLibrary();
  if (button.hasAttribute("data-remove-library")) removeLibrary();
  if (button.dataset.librarySelect) document.querySelectorAll("[data-library-remove]").forEach(input=>input.checked=button.dataset.librarySelect==="all");
  if (button.hasAttribute("data-find-library")) libraryTask(()=>libraryRequest({action:"resolve",url:$("#library-url").value,beta:$("#library-beta").checked}), result=>{
    libraryCatalogue = result;
    $("#library-work").innerHTML = "";
    $("#library-result").innerHTML = result.manual ? `<p>${esc(result.message)}</p>${officialLink(result.url,"Open publisher ↗")}`
      : result.releases.map((asset,index)=>`<article class="library-release"><h3>${esc(asset.version)} · ${asset.beta ? "Beta" : "Stable"}</h3><p>${esc(asset.name)}${asset.size ? ` · ${(asset.size/1048576).toFixed(1)} MB` : ""}</p><details><summary>What's changing</summary><p class="note-text">${esc(asset.notes || "No public release notes were found.")}</p>${officialLink(asset.changelog_url || asset.url,"Publisher release ↗")}</details><button class="button gold" data-prepare-library="${index}">Download & review</button></article>`).join("");
  });
  if (button.hasAttribute("data-prepare-library")) libraryTask(()=>libraryRequest({action:"prepare",catalogue:libraryCatalogue.id,index:Number(button.dataset.prepareLibrary)}),showLibraryPlan);
  if (button.hasAttribute("data-review-removal")) libraryTask(()=>libraryRequest({action:"remove-preview",keys:[...document.querySelectorAll("[data-library-remove]:checked")].map(input=>input.dataset.libraryRemove)}),showLibraryPlan);
  if (button.hasAttribute("data-recheck-recovery")) checkRecovery($("#recovery-panel"));
  if (button.hasAttribute("data-recover-library")) {
    const expected = button.dataset.recoverLibrary;
    checkRecovery($("#recovery-panel"), expected ? {action:"recover",expected} : {action:"recover"});
  }
  if (button.hasAttribute("data-apply-library")) libraryTask(()=>libraryRequest({action:"apply",plan:libraryPlan.plan}),async result=>{
    await refresh();
    showDialog(`<h2 id="details-title">${result.removed ? "Addons removed" : "Addon installed"}</h2><p>${esc(result.message)}</p><button class="button gold" data-cancel-batch>Back to collection</button>`);
  });
});
document.addEventListener("change", event => {
  if(event.target.id==="collection-file" && event.target.files.length){
    const file=event.target.files[0];
    if(file.size>256*1024){$("#library-result").textContent="Choose a collection smaller than 256 KB.";return;}
    file.text().then(text=>{if($("#collection-text"))$("#collection-text").value=text;});return;
  }
  if (event.target.id !== "library-zip" || !event.target.files.length) return;
  const file = event.target.files[0], source = $("#library-url").value;
  libraryTask(async()=>{
    const response=await fetch(new URL("api/import-addon",location.href),{method:"POST",mode:"same-origin",credentials:"omit",referrerPolicy:"origin",headers:{"Content-Type":"application/zip","X-Addonwell-Source":source},body:file});
    const result=await jobResult(response); if(!response.ok)throw new Error(result.message); return result;
  },showLibraryPlan);
});

function openAdoption() {
  dialogPackage=null;
  showDialog('<h2 id="details-title">Bring your existing addons</h2><addon-adoption-editor></addon-adoption-editor>');
  const editor=document.querySelector('addon-adoption-editor');
  editor.transport=(action,payload)=>libraryRequest({action,...payload});
  editor.addEventListener('adopted',()=>refresh());
}
document.addEventListener('click',event=>{if(event.target.closest('[data-adopt-existing]'))openAdoption();});
