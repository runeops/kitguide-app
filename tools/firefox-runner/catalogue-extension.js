"use strict";

const ORIGIN = "https://www.curseforge.com";
const CDN = ["mediafilez.forgecdn.net", "edge.forgecdn.net", "media.forgecdn.net"];
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));

// AW-CF-S0: these two rules mirror publisher_browser.cdn_download_matches and is_challenge, only so
// this helper can stop early. Python re-checks every receipt with its own copy and is the authority.
function cdnDownloadMatches(url, fileId, filename) {
  if (typeof url !== "string" || !Number.isSafeInteger(fileId) || fileId <= 0 || typeof filename !== "string"
      || !filename || /[\/\\\x00-\x1f]/.test(filename)) return false;
  const match = url.match(/^https:\/\/([a-z0-9.-]+)(\/[^?#\\\s]*)$/);
  if (!match || !CDN.includes(match[1])) return false;
  const segments = match[2].split("/");
  if (segments.length !== 5 || segments[1] !== "files" || segments[2] !== String(Math.floor(fileId / 1000))
      || segments[3] !== String(fileId % 1000)) return false;
  try { return decodeURIComponent(segments[4]) === filename; } catch { return false; }
}

const CHALLENGE_TEXT = ["Performing security verification", "Verify you are human"];

// Evidence for Python's classifier, or null. Only the cf-mitigated header and a short text excerpt are sent.
function challengeEvidence(headers, text) {
  const mitigated = Object.entries(headers || {}).filter(([name]) => String(name).trim().toLowerCase() === "cf-mitigated")
    .map(([, value]) => String(value));
  const header = mitigated.some(value => value.split(/[,\n]/).some(part => part.trim().toLowerCase() === "challenge"));
  const body = typeof text === "string" && CHALLENGE_TEXT.some(marker => text.includes(marker));
  if (!header && !body) return null;
  return {headers: mitigated.length ? {"cf-mitigated": mitigated.join(", ")} : {}, text: body ? text.slice(0, 2000) : ""};
}

function challengeError(evidence) {
  const error = new Error("CurseForge requires browser verification");
  error.evidence = evidence;
  return error;
}

// The latest www.curseforge.com main-frame response headers per tab (webRequest.onHeadersReceived).
const mainFrames = new Map();
function recordMainFrame(details) {
  const headers = {};
  for (const {name, value} of details.responseHeaders || []) headers[name.toLowerCase()] = value;
  mainFrames.set(details.tabId, headers);
}

async function readPage(tab, url) {
  mainFrames.delete(tab);
  await browser.tabs.update(tab, {url});
  let data = null;
  for (let i = 0; i < 18; i++) {
    await pause(450);
    const early = challengeEvidence(mainFrames.get(tab), "");
    if (early) throw challengeError(early);
    const current = await browser.tabs.get(tab);
    if (current.status !== "complete") continue;
    if (current.url !== url) {
      const moved = current.url?.match(/^https:\/\/www\.curseforge\.com\/wow\/addons\/[a-z0-9-]+/);
      if (moved)
        throw new Error('Publisher address changed to ' + moved[0] + '. Edit the publisher URL and retry');
      continue;
    }
    [data] = await browser.tabs.executeScript(tab, {code: `({
      text: document.body?.innerText.slice(0, 60000) || "",
      notes: (document.querySelector(".file-details-changelog .changelog, .file-changelog, [class*='changelog-content']")?.innerText || "").slice(0,12000),
      foreverGroups: [...document.querySelectorAll("#recent-files > h4")]
        .filter(h => h.innerText.trim() === "WoW Forever")
        .map(h => {
          const cards = [];
          for (let card = h.nextElementSibling; card && card.tagName !== "H4"; card = card.nextElementSibling) {
            if (card.matches("a.file-card[href]")) {
              cards.push([card.getAttribute("href"), !!card.querySelector(".channel-tag.release"),
                card.querySelector(".tag")?.textContent.trim() === "Latest release", !!card.querySelector(".channel-tag.beta")]);
            }
          }
          return cards;
        })
    })`});
    const challenged = challengeEvidence(mainFrames.get(tab), data?.text);
    if (challenged) throw challengeError(challenged);
    if (data && /Project ID\s+\d+/i.test(data.text)) return data;
  }
  const error = new Error("Publisher page did not expose its project ID in Firefox");
  error.evidence = {headers: challengeEvidence(mainFrames.get(tab), "")?.headers || {}, text: (data?.text || "").slice(0, 2000)};
  throw error;
}

function latestForever(groups, pattern) {
  const latest = new Set(groups.flat().filter(([href, stable, labelledLatest]) =>
    pattern.test(href) && stable && labelledLatest
  ).map(([href]) => href));
  if (latest.size !== 1) throw new Error("Could not identify one latest stable release in the publisher's WoW Forever section");
  return [...latest][0];
}

async function check(tab, item) {
  const path = `/wow/addons/${item.slug}`;
  const files = `${ORIGIN}${path}/files/all?version=1.60.1`;
  const project = await readPage(tab, files);
  const id = Number(project.text.match(/Project ID\s+(\d+)/i)?.[1]);
  if (!id || (item.project_id !== null && id !== item.project_id)) throw new Error("Publisher project ID mismatch");
  const pattern = new RegExp(`^${path}/files/(\\d+)$`);
  const filePath = item.file_id ? `${path}/files/${item.file_id}` : latestForever(project.foreverGroups, pattern);
  let stable;
  try { stable = await readFile(tab, item, filePath, id); }
  catch (error) {
    if (!item.file_id) throw error;
    stable = await readFile(tab, item, filePath, id, "beta");
  }
  const betaPaths = [...new Set(project.foreverGroups.flat()
    .filter(([href, , , beta]) => beta && pattern.test(href)).map(([href]) => href))];
  if (betaPaths.length) {
    const beta = betaPaths.reduce((a, b) => Number(a.split("/").pop()) > Number(b.split("/").pop()) ? a : b);
    try { stable.beta = await readFile(tab, item, beta, id, "beta"); } catch {}
  }
  return stable;
}

async function readFile(tab, item, filePath, id, channel = "release") {
  const file = await readPage(tab, ORIGIN + filePath);
  const fileId = Number(filePath.split("/").pop());
  const details = file.text.match(/(?:^|\n)Back to Files\s+([\s\S]{1,3500})/i)?.[1] || "";
  const filename = details.match(/(?:^|\n)File name\s*([^\r\n]+\.zip)\s*\n/i)?.[1];
  const flavors = details.match(/\bFlavors?\s+([\s\S]{1,240}?)\s+File ID\s/i)?.[1] || "";
  const type = channel === "beta" ? "B\\s+Beta" : "R\\s+Release";
  const versions = details.match(new RegExp(`\\bType\\s+${type}\\s+Supported game versions\\s+((?:\\d+(?:\\.\\d+)+\\s*)+)`, "i"))?.[1] || "";
  if (Number(file.text.match(/Project ID\s+(\d+)/i)?.[1]) !== id ||
      Number(details.match(/File ID\s+(\d+)/i)?.[1]) !== fileId || !filename ||
      !/\bForever\b/i.test(flavors) || !versions.trim().split(/\s+/).includes("1.60.1")) {
    throw new Error("Exact file page lacks matching ID, channel or Forever 1.60.1 evidence");
  }
  return {key: item.key, project_id: id, file_id: fileId, file_name: filename,
    url: ORIGIN + filePath, flavour: "Forever", game_version: "1.60.1", release_type: channel, notes: file.notes};
}

function archiveSource(url, item) {
  return cdnDownloadMatches(url, item.file_id, item.name) ? url : null;
}

// AW-11: must equal MAX_ARCHIVE_BYTES in tools/size_policy.py, the one declared size policy
// (tests/test_aw11_size_policy.py and tests/test-catalogue.cjs read both files and compare them).
const MAX_ZIP_BYTES = 2147483648;
// Fewer bytes than this in one stall window stops a download (size_policy.STALL_MIN_BYTES).
const STALL_MIN_BYTES = 65536;
const sizeLabel = bytes => bytes % 1024**3 === 0 ? `${bytes / 1024**3} GiB` : `${(bytes / 1024**2).toFixed(1)} MiB`;

// AW-11: Python answers a report with 409 and {stop} when it refuses this file: no room to reserve the
// whole download (portable_steward.storage.BrowserReservation), or more bytes than the reservation or
// the size Firefox announced. Returns that reason, else null. Throwing it inside waitForArchive's
// progress callback cancels the download (its finally); Python refuses the file's receipt with that
// typed error and removes the staged file.
async function spaceStop(reply) {
  if (!reply || reply.status !== 409) return null;
  const body = await reply.json().catch(() => ({}));
  return typeof body.stop === "string" && body.stop ? body.stop : "Too little free space for the publisher download";
}

// AW-11 redesign: before this file's download page is opened, Python reserves the whole download in its
// space ledger. Only an explicit 204 admits it; a refusal (409), any other answer, or no answer at all
// (the receipt server unreachable) never starts the download. Throws the reason; returns nothing.
async function admitDownload(report, key) {
  const reply = await report({key, phase: "reserve"});
  if (reply && reply.status === 204) return;
  throw new Error(await spaceStop(reply) || "Kitguide could not reserve space for this publisher download");
}

// `deadline` is the finite overall ceiling. AW-11: within it, a download stops only when fewer than
// STALL_MIN_BYTES (or the bytes still missing) arrive in a `stallMs` window, so a slow download that keeps
// progressing is not cut off by a fixed per-file deadline.
async function waitForArchive(downloads, matches, expected, deadline, now = Date.now, wait = pause, progress = null, blocked = null, stallMs = Infinity) {
  const active = new Set();
  let complete = false;
  let windowStart = now(), windowBase = 0, received = 0, total = 0;
  try {
    while (now() < deadline) {
      await wait(Math.min(500, deadline - now()));
      if (blocked) blocked();
      if (now() - windowStart >= stallMs) {
        const missing = total > 0 ? total - windowBase : STALL_MIN_BYTES;
        if (received - windowBase < Math.max(1, Math.min(STALL_MIN_BYTES, missing)))
          throw new Error(`The publisher download made almost no progress for ${Math.round(stallMs / 1000)} seconds`);
        windowStart = now();
        windowBase = received;
      }
      const bound = [];
      for (const item of await downloads()) {
        const source = matches(item);
        if (!source) continue;
        bound.push({item, source});
        if (item.state === "in_progress") active.add(item.id);
        else active.delete(item.id);
      }
      for (const {item, source} of bound) {
        received = Math.max(received, item.bytesReceived ?? 0);
        total = Math.max(total, item.totalBytes ?? 0);
        if (progress) await progress(item);
        if (Math.max(item.bytesReceived ?? 0, item.totalBytes ?? 0, item.fileSize ?? 0) > MAX_ZIP_BYTES)
          throw new Error(`Publisher ZIP exceeds the ${sizeLabel(MAX_ZIP_BYTES)} staging limit`);
        // AW-11: more bytes than Firefox announced is an overrun; stop at once (the finally cancels it).
        if (total > 0 && Math.max(item.bytesReceived ?? 0, item.fileSize ?? 0) > total)
          throw new Error("The publisher download is larger than the size Firefox announced");
        if (item.filename?.replaceAll("\\", "/").toLowerCase() !== expected)
          throw new Error("Firefox saved outside the isolated staging directory");
        if (item.state === "interrupted") throw new Error("Firefox interrupted the publisher download");
        if (item.state === "complete" && item.fileSize > 0) {
          complete = true;
          return source;
        }
      }
    }
    throw new Error("The exact publisher ZIP did not finish within the staging deadline");
  } finally {
    if (!complete || active.size) {
      for (const id of active) {
        try { await browser.downloads.cancel(id); } catch {
          if ((await browser.downloads.search({id})).some(item => item.state === "in_progress")) {
            const error = new Error("Firefox could not stop the bound rejected download");
            error.name = "DownloadStillActive";
            throw error;
          }
        }
      }
    }
  }
}

async function stage(tab, item, downloadDir, batchDeadline, itemBudget, report, stallMs = Infinity) {
  await admitDownload(report, item.key);  // Python's whole-download reservation, before the page opens.
  const filePath = `/wow/addons/${item.slug}/files/${item.file_id}`;
  const file = await readFile(tab, item, filePath, item.project_id, item.release_type || "release");
  if (file.url !== item.file_page || file.file_name !== item.name) throw new Error("Publisher filename changed after review");
  const page = `${ORIGIN}/wow/addons/${item.slug}/download/${item.file_id}`;
  const expected = (downloadDir + "/" + item.name).replaceAll("\\", "/").toLowerCase();
  const observed = new Set();
  const remember = request => {
    if (request.tabId === tab && [request.documentUrl, request.originUrl].some(url =>
        url && url.split("?")[0] === page)) {
      const source = archiveSource(request.url, item);
      if (source) observed.add(source);
    }
  };
  const filter = {urls: ["https://*.forgecdn.net/*"], tabId: tab};
  browser.webRequest.onBeforeRequest.addListener(remember, filter);
  try {
    const started = Date.now();
    mainFrames.delete(tab);
    await browser.tabs.update(tab, {url: page, active: true});
    const source = await waitForArchive(
      () => browser.downloads.search({startedAfter: new Date(started).toISOString()}),
      download => {
        const url = archiveSource(download.url, item);
        const referrer = download.referrer?.split("?")[0];
        return url && (referrer === page || observed.has(url)) ? url : null;
      }, expected, Math.min(started + itemBudget, batchDeadline), Date.now, pause,
      async download => {
        const stop = await spaceStop(await report({key:item.key, phase:"downloading", bytes_done:download.bytesReceived,
          bytes_total:download.totalBytes > 0 ? download.totalBytes : null}));
        if (stop) throw new Error(stop);
      },
      () => { const evidence = challengeEvidence(mainFrames.get(tab), ""); if (evidence) throw challengeError(evidence); },
      stallMs);
    return {key: item.key, project_id: file.project_id, file_id: file.file_id,
      file_page: file.url, filename: item.name, download_page: page, source};
  } finally {
    browser.webRequest.onBeforeRequest.removeListener(remember);
  }
}

// One file's failure receipt. `active`: Firefox could not stop this download and may still be writing
// it, so Python keeps its space reservation until the browser session ends (AW-11 redesign).
function failureRow(item, error) {
  return {key: item.key, reason: error.message, ...(error.evidence ? {evidence: error.evidence} : {}),
    ...(error.name === "DownloadStillActive" ? {active: true} : {})};
}

async function run() {
  const {queue, receipt, downloadDir, downloadTimeoutMs, downloadBatchBudgetMs, downloadStallMs} =
    await (await fetch(browser.runtime.getURL("job.json"))).json();
  const batchDeadline = Date.now() + downloadBatchBudgetMs;
  // Display telemetry is separate from authoritative completed-download receipts.
  const report = event => fetch(receipt, {method:"POST", body:JSON.stringify({progress:true, ...event})}).catch(() => {});
  browser.webRequest.onHeadersReceived.addListener(recordMainFrame,
    {urls: ["https://www.curseforge.com/*"], types: ["main_frame"]}, ["responseHeaders"]);
  const tabs = await Promise.all(Array.from({length: Math.min(downloadDir ? 1 : 3, queue.length)},
    (_, index) => browser.tabs.create({url: "about:blank", active: Boolean(downloadDir) && index === 0})));
  let cursor = 0;
  let halted = false;
  await Promise.all(tabs.map(async tab => {
    try {
      while (cursor < queue.length) {
        const item = queue[cursor++];
        let row;
        try {
          if (halted) throw new Error("Earlier rejected download could not be stopped; staging paused");
          if (downloadDir && batchDeadline - Date.now() < 12000)
            throw new Error("Staging batch time budget exhausted before this download started");
          row = downloadDir ? await stage(tab.id, item, downloadDir, batchDeadline, downloadTimeoutMs, report, downloadStallMs ?? Infinity)
            : await check(tab.id, item);
        } catch (error) {
          if (error.name === "DownloadStillActive") halted = true;
          row = failureRow(item, error);
        }
        await fetch(receipt, {method: "POST", body: JSON.stringify(row)});
      }
    } finally {
      await browser.tabs.remove(tab.id);
    }
  }));
  // Every tab is closed: the desktop may unload this helper now.
  await fetch(receipt, {method: "POST", body: JSON.stringify({done: true})}).catch(() => {});
}

if (typeof module === "object")
  module.exports = {MAX_ZIP_BYTES, STALL_MIN_BYTES, spaceStop, admitDownload, failureRow, latestForever, waitForArchive, readPage, cdnDownloadMatches, challengeEvidence, archiveSource, recordMainFrame};
else run().catch(console.error);
