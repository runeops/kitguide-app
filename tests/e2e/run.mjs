// Real-data end-to-end gate: the production vite build in the machine's Chrome or Edge, every request(action) answered
// by the real Python engine (tests/e2e/engine.py). Nothing is downloaded. Exit 0 pass, 1 assertion failed, 2 setup error.
// Usage: node tests/e2e/run.mjs [--scenario <id or path to scenario.json>] [--out <folder, default staging/e2e>]
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import { createRequire } from 'node:module';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { checkPage, checkValue } from './assertions.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..');
const SCENARIOS = path.join(ROOT, 'tests', 'fixtures', 'e2e');
const DIST = path.join(ROOT, 'staging', 'e2e', 'dist');
const arg = (name, fallback) => { const i = process.argv.indexOf(name); return i > 1 ? process.argv[i + 1] : fallback; };
const OUT = path.resolve(ROOT, arg('--out', path.join('staging', 'e2e')));
const TYPES = { '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml', '.woff2': 'font/woff2', '.png': 'image/png' };
class SetupError extends Error {}
// Extra window sizes by scenario id (scenario.json keeps its exact keys): one run per size, its screenshots named <id>-<page>-<w>x<h>.png.
const VIEWPORTS = { 'guild-matrix-members': [{ width: 1240, height: 850 }, { width: 760, height: 560 }],
  empty: [{ width: 1240, height: 850 }, { width: 760, height: 560 }] };

// The engine speaks the bridge's newline JSON: {id, action, payload} in, {id, ok, data | error} out.
function startEngine(scenarioFile, profile) {
  const python = process.env.E2E_PYTHON || (process.platform === 'win32' ? 'python' : 'python3');
  const child = spawn(python, ['-B', path.join(ROOT, 'tests', 'e2e', 'engine.py'), '--scenario', scenarioFile, '--profile', profile],
    { cwd: ROOT, stdio: ['pipe', 'pipe', 'inherit'] });
  const waiting = new Map();
  let buffer = '', next = 0, stopped = '';
  const fail = (id, why) => { const w = waiting.get(id); waiting.delete(id); clearTimeout(w.timer); w.reject(Object.assign(new Error(why), { missing: true })); };
  const end = why => { stopped ||= why; for (const id of [...waiting.keys()]) fail(id, stopped); };
  child.on('error', error => end(`The engine could not start: ${error.message}`));
  child.on('exit', code => end(`The engine stopped (exit ${code}).`));
  child.stdout.setEncoding('utf8');
  child.stdout.on('data', chunk => {
    const lines = (buffer += chunk).split('\n');
    buffer = lines.pop();
    for (const message of lines.map(line => JSON.parse(line))) {
      const w = waiting.get(message.id); // progress events carry no id
      if (!w) continue;
      waiting.delete(message.id); clearTimeout(w.timer);
      message.ok ? w.resolve(message.data) : w.reject(Object.assign(new Error(message.error), { migration: message.migration }));
    }
  });
  const ask = (action, payload) => new Promise((resolve, reject) => {
    if (stopped) return reject(Object.assign(new Error(stopped), { missing: true }));
    const id = ++next;
    waiting.set(id, { resolve, reject, timer: setTimeout(() => fail(id, `No engine answer to ${action} within 30 s.`), 30_000) });
    child.stdin.write(JSON.stringify({ id, action, payload: payload ?? {} }) + '\n');
  });
  return { ask, stop: () => { stopped ||= 'The engine was stopped.'; child.stdin.end(); child.kill(); } };
}

async function launch() {
  const args = process.env.E2E_NO_SANDBOX === '1' ? ['--no-sandbox'] : [];
  const env = process.env, win = process.platform === 'win32', dirs = [env.PROGRAMFILES, env['PROGRAMFILES(X86)'], env.LOCALAPPDATA].filter(Boolean);
  const known = win ? dirs.flatMap(d => [path.win32.join(d, 'Google', 'Chrome', 'Application', 'chrome.exe'), path.win32.join(d, 'Microsoft', 'Edge', 'Application', 'msedge.exe')])
    : ['/usr/bin/google-chrome', '/usr/bin/google-chrome-stable', '/usr/bin/chromium', '/usr/bin/chromium-browser', '/usr/bin/microsoft-edge', '/opt/google/chrome/chrome'];
  const tries = [...(env.E2E_BROWSER ? [env.E2E_BROWSER] : []), ...known].filter(p => fs.existsSync(p)).map(executablePath => ({ executablePath }))
    .concat([{ channel: 'chrome' }, { channel: 'msedge' }]);
  const { chromium } = createRequire(path.join(ROOT, 'tools', 'desktop', 'package.json'))('playwright-core');
  for (const option of tries) {
    try { return await chromium.launch({ ...option, args }); } catch { /* try the next installed browser */ }
  }
  throw new SetupError('Neither Chrome nor Edge could be started: install one, or set E2E_BROWSER to its executable (the gate never downloads a browser).');
}

// The built app, served from staging/e2e/dist through the page's router: no port is opened.
function serve(route) {
  const name = decodeURIComponent(new URL(route.request().url()).pathname);
  const file = path.join(DIST, name === '/' ? 'index.html' : name);
  if (!file.startsWith(DIST + path.sep) || !fs.existsSync(file) || !fs.statSync(file).isFile()) return route.fulfill({ status: 404 });
  return route.fulfill({ body: fs.readFileSync(file), contentType: TYPES[path.extname(file)] ?? 'application/octet-stream' });
}

// Installed before the app loads. request goes to the engine, event plugin commands are no-ops, anything else fails loudly.
function tauriStub() {
  let callback = 0;
  window.__TAURI_EVENT_PLUGIN_INTERNALS__ = { unregisterListener() {} };
  window.__TAURI_INTERNALS__ = { transformCallback: () => ++callback, unregisterCallback() {}, invoke: async (cmd, args) => {
    if (cmd === 'request') { const reply = await window.__e2eRequest(args.action, args.payload); if ('stopped' in reply) throw reply.stopped; return reply.data; }
    if (cmd === 'retry_home_move') return null; // the shell's guarded command; the harness keeps its engine and does not reload
    if (cmd === 'check_for_update') return null; // up to date: the startup check stays silent and no update notice shows
    if (cmd === 'install_update') throw new Error('e2e: no install');
    if (cmd.startsWith('plugin:event|')) return 0;
    console.error('unstubbed command: ' + cmd);
    throw new Error('unstubbed command: ' + cmd);
  } };
}

// Re-reads the page every 200 ms until every assertion passes or 15 s have passed. No fixed sleep.
async function poll(page, spec) {
  const deadline = Date.now() + 15_000;
  for (;;) {
    const results = checkPage(await page.evaluate(() => document.body.innerText), spec);
    for (const selector of spec.forbid_selectors ?? [])
      results.push({ check: `no ${selector} element`, failures: (await page.locator(selector).count()) ? [`page has a ${selector} element`] : [] });
    for (const entry of spec.expect_values ?? []) { // exactly one control; none or several (or one gone before its read) is a failure the next round retries
      const loc = page.locator(entry.selector), count = await loc.count(), check = `value of ${JSON.stringify(entry.selector)}`;
      results.push({ check, failures: count !== 1 ? [`${check}: ${count ? `${count} elements match` : 'no element matches'}`]
        : await loc.inputValue({ timeout: 1000 }).then(value => checkValue(value, entry), () => [`${check}: not readable as a form value`]) });
    }
    if (results.every(r => !r.failures.length) || Date.now() > deadline) return results;
    await new Promise(resolve => setTimeout(resolve, 200));
  }
}

async function runScenario(browser, file, report, size = null) {
  const scenario = JSON.parse(fs.readFileSync(file, 'utf8')), id = scenario.id, tag = size ? `-${size.width}x${size.height}` : '', key = id + tag;
  const engine = startEngine(file, path.join(OUT, 'profile', key));
  const context = await browser.newContext({ viewport: size ?? { width: 1200, height: 900 }, deviceScaleFactor: 1, locale: 'en-US',
    timezoneId: scenario.browser_timezone || 'Pacific/Kiritimati' });
  const problems = [];
  let passed = true;
  report[key] = {};
  try {
    const page = await context.newPage();
    page.on('console', message => { if (message.type() === 'error') problems.push(`console error: ${message.text()}`); });
    page.on('pageerror', error => problems.push(`uncaught page error: ${error.message}`));
    await page.clock.setFixedTime(new Date(scenario.clock));
    await page.exposeFunction('__e2eRequest', async (action, payload) => {
      try { return { data: await engine.ask(action, payload) }; } catch (error) {
        if (error.missing) problems.push(error.message);
        // Like the Rust shell: a reply with a migration object is the coded rejection. Returned, because a thrown error loses its properties here.
        const { migration } = error;
        if (migration && typeof migration === 'object' && !Array.isArray(migration)) return { stopped: { code: 'home_migration_stopped', message: error.message, migration } };
        throw error;
      }
    });
    await page.addInitScript(tauriStub);
    await page.route('http://kitguide.test/**', serve);
    await page.goto('http://kitguide.test/');
    fs.mkdirSync(path.join(OUT, 'shots'), { recursive: true });
    for (const spec of scenario.pages) {
      let results;
      try {
        const label = spec.nav.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
        await page.getByRole('button', { name: new RegExp(`(^|\\W)${label}($|\\W)`) }).click({ timeout: 15_000 });
        results = await poll(page, spec);
        const region = page.getByRole('region', { name: 'Guild addon matrix' }); // at a narrow size it must overflow and scroll by keyboard
        if (size && size.width < 1000 && await region.count()) { await region.focus(); await page.keyboard.press('ArrowRight');
          const moved = await page.waitForFunction(() => document.querySelector('.guild-matrix-scroll').scrollLeft > 0, null, { timeout: 3000 }).then(() => true, () => false);
          results.push({ check: 'the guild matrix scrolls sideways by keyboard', failures: moved ? [] : ['ArrowRight on the focused matrix did not scroll it'] });
          await region.evaluate(el => { el.scrollLeft = 0; el.blur(); window.scrollTo(0, 0); }); }
      } catch (error) {
        results = [{ check: `open ${spec.nav}`, failures: [`could not open the page: ${error.message.split('\n')[0]}`] }];
      }
      results.push({ check: 'no console error, page error or missing engine answer', failures: problems.splice(0) });
      await page.screenshot({ path: path.join(OUT, 'shots', `${id}-${spec.id}${tag}.png`), fullPage: true }).catch(error =>
        results.push({ check: 'screenshot', failures: [`screenshot failed: ${error.message.split('\n')[0]}`] }));
      report[key][spec.id] = results.map(r => ({ ...r, ok: !r.failures.length }));
      const failures = results.flatMap(r => r.failures);
      passed &&= !failures.length;
      console.log(failures.length ? `FAIL ${key}/${spec.id}: ${failures.join('; ')}` : `PASS ${key}/${spec.id}`);
    }
  } finally {
    await context.close();
    engine.stop();
  }
  return passed;
}

async function main() {
  if (!fs.existsSync(path.join(DIST, 'index.html'))) throw new SetupError('No web build in staging/e2e/dist: run npm run e2e --prefix tools/desktop.');
  const only = arg('--scenario');
  const files = only ? [only.endsWith('.json') ? path.resolve(ROOT, only) : path.join(SCENARIOS, only, 'scenario.json')]
    : fs.readdirSync(SCENARIOS).sort().map(name => path.join(SCENARIOS, name, 'scenario.json')).filter(file => fs.existsSync(file));
  const browser = await launch();
  const report = {};
  let failed = false;
  try {
    for (const file of files) for (const size of VIEWPORTS[JSON.parse(fs.readFileSync(file, 'utf8')).id] ?? [null]) failed = !(await runScenario(browser, file, report, size)) || failed;
  } finally {
    await browser.close();
    fs.mkdirSync(OUT, { recursive: true });
    fs.writeFileSync(path.join(OUT, 'report.json'), JSON.stringify(report, null, 2) + '\n');
  }
  return failed ? 1 : 0;
}

main().then(code => process.exit(code), error => { console.error(error instanceof SetupError ? error.message
  : `End-to-end gate setup failed: ${error.stack || error}`); process.exit(2); });
