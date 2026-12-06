const assert = require("node:assert/strict");
const {MAX_ZIP_BYTES, STALL_MIN_BYTES, spaceStop, admitDownload, failureRow, latestForever, waitForArchive, readPage, cdnDownloadMatches, challengeEvidence, archiveSource, recordMainFrame} =
  require("../tools/firefox-runner/catalogue-extension.js");
const {files, cases} = require("./cdn-download-cases.json");
const fs = require("node:fs");
const path = require("node:path");

// AW-11: the helper's cap is the declared Python size policy, read from that file.
const policy = fs.readFileSync(path.join(__dirname, "../tools/size_policy.py"), "utf8");
const declared = policy.match(/^MAX_ARCHIVE_BYTES = (\d+) \* GiB$/m);
assert.ok(declared, "size_policy.py declares MAX_ARCHIVE_BYTES in GiB");
assert.equal(MAX_ZIP_BYTES, Number(declared[1]) * 1024**3);
assert.equal(STALL_MIN_BYTES, Number(policy.match(/^STALL_MIN_BYTES = (\d+) \* 1024$/m)[1]) * 1024);

// AW-CF-S0: the helper's CDN rule is the same table Python's cdn_download_matches is tested with.
for (const [name, url, allowed, why] of cases) {
  assert.equal(cdnDownloadMatches(url, files[name].file_id, files[name].filename), allowed, `${why}: ${url}`);
  assert.equal(archiveSource(url, {file_id: files[name].file_id, name: files[name].filename}), allowed ? url : null, why);
}
assert.equal(cdnDownloadMatches(null, 22, "a.zip"), false);
assert.equal(cdnDownloadMatches("https://edge.forgecdn.net/files/0/22/a.zip", "22", "a.zip"), false);

// Challenge evidence: the cf-mitigated header in any casing first, the English text second.
assert.deepEqual(challengeEvidence({"cf-mitigated": "Challenge"}, "Bitte warten"), {headers: {"cf-mitigated": "Challenge"}, text: ""});
assert.deepEqual(challengeEvidence({"CF-Mitigated": " other, CHALLENGE "}, ""), {headers: {"cf-mitigated": " other, CHALLENGE "}, text: ""});
assert.deepEqual(challengeEvidence({}, "Please wait. Verify you are human."), {headers: {}, text: "Please wait. Verify you are human."});
assert.equal(challengeEvidence({"cf-mitigated": "block", server: "cloudflare"}, "Project ID 12"), null);
assert.equal(challengeEvidence(undefined, undefined), null);

const pattern = /^\/wow\/addons\/example\/files\/\d+$/;
const file = n => `/wow/addons/example/files/${n}`;
assert.equal(latestForever([[[file(1), true, false], [file(2), true, false],
  [file(3), true, true], [file(4), false, true]]], pattern), file(3));
assert.throws(() => latestForever([[[file(2), true, true], [file(3), true, true]]], pattern));
assert.throws(() => latestForever([[[file(1), true, false]]], pattern));

async function testDownloads() {
  global.browser = {tabs: {update: async () => {}, get: async () => ({status:'complete', url:'https://www.curseforge.com/wow/addons/new-name/files/all?version=1.60.1'})}};
  await assert.rejects(readPage(1, 'https://www.curseforge.com/wow/addons/old-name/files/all?version=1.60.1'), /new-name\. Edit the publisher URL/);
  // A challenged main frame stops on the first poll with its evidence instead of burning the loop.
  let polls = 0;
  const listing = 'https://www.curseforge.com/wow/addons/example/files/all?version=1.60.1';
  global.browser = {tabs: {update: async () => recordMainFrame({tabId: 1, responseHeaders: [{name: "CF-Mitigated", value: "challenge"}]}),
    get: async () => { polls++; return {status: 'loading', url: listing}; }}};
  const challenged = await readPage(1, listing).catch(error => error);
  assert.equal(challenged.message, "CurseForge requires browser verification");
  assert.deepEqual(challenged.evidence, {headers: {"cf-mitigated": "challenge"}, text: ""});
  assert.equal(polls, 0);
  // Text-only (no header) is caught after the page text is read.
  global.browser = {tabs: {update: async () => {}, get: async () => ({status: 'complete', url: listing}),
    executeScript: async () => [{text: "Performing security verification", foreverGroups: []}]}};
  assert.match((await readPage(2, listing).catch(error => error)).evidence.text, /Performing security verification/);
  let time = 0;
  const cancelled = [];
  global.browser = {downloads: {cancel: async id => cancelled.push(id)}};
  const item = {id: 9, filename: "C:/staging/test.zip", state: "in_progress", bytesReceived: 12};
  const args = [() => "bound", "c:/staging/test.zip", 50000, () => time, async ms => { time += ms; }];
  assert.equal(await waitForArchive(async () => [time >= 22000 ? {...item, state: "complete", fileSize: 15} : item], ...args), "bound");
  assert.equal(cancelled.length, 0);
  time = 0;
  await assert.rejects(waitForArchive(async () => [item], ...args), /staging deadline/);
  assert.deepEqual(cancelled, [9]);
  time = 0;
  await assert.rejects(waitForArchive(async () => [{...item, totalBytes: MAX_ZIP_BYTES + 1}], ...args), /2 GiB staging limit/);
  assert.deepEqual(cancelled, [9, 9]);
  // AW-11 boundaries: exactly the cap is accepted; an empty completed file is never complete.
  time = 0;
  assert.equal(await waitForArchive(async () => [{...item, totalBytes: MAX_ZIP_BYTES, state: "complete", fileSize: MAX_ZIP_BYTES}], ...args), "bound");
  time = 0;
  await assert.rejects(waitForArchive(async () => [{...item, state: "complete", fileSize: MAX_ZIP_BYTES + 1}], ...args), /2 GiB staging limit/);
  time = 0;
  await assert.rejects(waitForArchive(async () => [{...item, state: "complete", fileSize: 0}], ...args), /staging deadline/);
  assert.deepEqual(cancelled, [9, 9]);
  time = 0;
  await assert.rejects(waitForArchive(async () => [{...item, filename: "C:/staging/renamed.zip"}, {...item, id: 10}], ...args), /outside/);
  assert.deepEqual(cancelled, [9, 9, 9, 10]);
  time = 0;
  assert.equal(await waitForArchive(async () => [{...item, state: "complete", fileSize: 15}, {...item, id: 11}], ...args), "bound");
  assert.deepEqual(cancelled, [9, 9, 9, 10, 11]);
  // A challenged download page ends the wait (and cancels what it bound) instead of waiting for the deadline.
  time = 0;
  const blocked = () => { if (time >= 1000) throw new Error("CurseForge requires browser verification"); };
  await assert.rejects(waitForArchive(async () => [item], ...args, null, blocked), /browser verification/);
  assert.ok(time < 2000);
  assert.deepEqual(cancelled, [9, 9, 9, 10, 11, 9]);
  // AW-11: a stall window, not a fixed per-file deadline. Progress keeps a download alive past the old 90 s,
  // and a download that stops growing for the window is stopped (and cancelled) well before the ceiling.
  time = 0;
  const growing = async () => [{...item, bytesReceived: Math.floor(time / 1000) * 2048, totalBytes: 10 * 1024**2,
    ...(time >= 150000 ? {state: "complete", fileSize: 10 * 1024**2} : {})}];
  assert.equal(await waitForArchive(growing, () => "bound", "c:/staging/test.zip", 3600000, () => time,
    async ms => { time += ms; }, null, null, 60000), "bound");
  assert.ok(time >= 150000);
  time = 0;
  cancelled.length = 0;
  await assert.rejects(waitForArchive(async () => [{...item, bytesReceived: 4096, totalBytes: 10 * 1024**2}], () => "bound",
    "c:/staging/test.zip", 3600000, () => time, async ms => { time += ms; }, null, null, 60000), /almost no progress for 60 seconds/);
  assert.ok(time >= 60000 && time < 61000);
  assert.deepEqual(cancelled, [9]);
  // AW-11: Python answers a report with 409 {stop} when it refuses the file (no room for its whole
  // reservation, or bytes past that reservation or the announced size). Only that reply stops the
  // download; the progress callback throws it and waitForArchive cancels what it bound.
  const reply = (status, body) => ({status, json: async () => { if (body === undefined) throw new SyntaxError("no body"); return body; }});
  assert.equal(await spaceStop(undefined), null);  // the receipt server could not be reached
  assert.equal(await spaceStop(reply(204)), null);
  assert.equal(await spaceStop(reply(400, {stop: "ignored"})), null);
  assert.equal(await spaceStop(reply(409, {stop: "Free at least 85 MiB for publisher ZIP download, then retry.", issue_kind: "low_space"})),
    "Free at least 85 MiB for publisher ZIP download, then retry.");
  assert.match(await spaceStop(reply(409)), /Too little free space/);
  time = 0;
  cancelled.length = 0;
  const reports = [];
  const guarded = async download => {
    reports.push(download.bytesReceived);
    const stop = await spaceStop(reply(download.totalBytes > 1024**2 ? 409 : 204,
      {stop: "The publisher ZIP download announced 2,097,152 bytes, more than the 1,048,576 bytes reserved for it.",
       issue_kind: "invalid_archive"}));
    if (stop) throw new Error(stop);
  };
  const announced = async () => [{...item, bytesReceived: Math.floor(time / 1000) * 2048, totalBytes: time >= 3000 ? 2 * 1024**2 : 0}];
  await assert.rejects(waitForArchive(announced, () => "bound", "c:/staging/test.zip", 3600000, () => time,
    async ms => { time += ms; }, guarded, null, 60000), /more than the 1,048,576 bytes reserved/);
  assert.ok(time >= 3000 && time < 4000);  // stopped at the first report announcing the size
  assert.ok(reports.length > 1);           // smaller reports before it went through
  assert.deepEqual(cancelled, [9]);
  // AW-11 fixup 2: bytes past the announced total stop the download at once, before completion.
  time = 0;
  cancelled.length = 0;
  const overrun = async () => [{...item, bytesReceived: time >= 2000 ? 2 * 1024**2 + 1 : 4096, totalBytes: 2 * 1024**2}];
  await assert.rejects(waitForArchive(overrun, () => "bound", "c:/staging/test.zip", 3600000, () => time,
    async ms => { time += ms; }, null, null, 60000), /larger than the size Firefox announced/);
  assert.ok(time >= 2000 && time < 3000);
  assert.deepEqual(cancelled, [9]);
  // Exactly the announced size completes.
  time = 0;
  cancelled.length = 0;
  assert.equal(await waitForArchive(async () => [{...item, bytesReceived: 2 * 1024**2, totalBytes: 2 * 1024**2,
    state: "complete", fileSize: 2 * 1024**2}], ...args), "bound");
  assert.deepEqual(cancelled, []);
  // AW-11 redesign: a download starts only after Python reserved all of it: an explicit 204, nothing else.
  const asked = [];
  const answering = answer => async event => { asked.push(event); return answer; };
  await admitDownload(answering(reply(204)), "example");
  assert.deepEqual(asked, [{key: "example", phase: "reserve"}]);
  await assert.rejects(admitDownload(answering(reply(409, {stop: "Free at least 2,049 MiB for publisher ZIP download, then retry.",
    issue_kind: "low_space"})), "example"), /Free at least 2,049 MiB/);
  await assert.rejects(admitDownload(answering(undefined), "example"), /could not reserve space/);  // unreachable
  await assert.rejects(admitDownload(answering(reply(400, {stop: "ignored"})), "example"), /could not reserve space/);
  await assert.rejects(admitDownload(answering(reply(200)), "example"), /could not reserve space/);
  // A download Firefox could not stop is marked `active`, so Python keeps its reservation.
  const still = new Error("Firefox could not stop the bound rejected download");
  still.name = "DownloadStillActive";
  assert.deepEqual(failureRow({key: "example"}, still), {key: "example", reason: still.message, active: true});
  assert.deepEqual(failureRow({key: "example"}, new Error("stalled")), {key: "example", reason: "stalled"});
}

testDownloads().catch(error => { console.error(error); process.exitCode = 1; });
