# Real-data end-to-end gate (app lane)

Slice APP-e2e-real-data-gate-v1. Every App slice passes this gate before it lands.

## What it is

- The production vite build of the real App (`tools/desktop/src`, unmodified) runs in headless Chrome or Edge, the one
  already installed on the machine, driven by `playwright-core` (one exact-version devDependency, no browser download).
- The Tauri bridge is a test-only stub of `window.__TAURI_INTERNALS__`, installed by the driver before the page loads.
  Every `request(action, payload)` goes to the real Python engine: `tests/e2e/engine.py` runs
  `tools/desktop_bridge.py`'s own `main()` loop (same dispatcher, same newline-JSON framing as the Rust side). Only the
  Windows engine lock (`desktop_bridge.exclusive`) is replaced by a no-op. Event plugin commands are no-ops; any other
  Tauri command fails the page with `unstubbed command`, so a new command in a later slice cannot be faked silently.
- The engine runs on a test profile under `staging/e2e/profile/<scenario>/`, whose `Downloads/Waypoint` inbox holds
  the scenario's exchange files, copied byte for byte. The pages show exactly what the real readers return.
- Per scenario the driver fixes the page clock, uses a 1200x900 viewport and a browser zone that is not CT
  (Pacific/Kiritimati), opens each page through the nav, and polls the page text (every 200 ms, up to 15 s) until
  every expected string is there. It fails on any console error, uncaught page error or missing engine answer, and on
  `NaN`, `undefined`, `[object Object]` or `null` shown as a word.
- It does not run the packaged exe and never touches the game, a real inbox or SavedVariables.

## Run it

- Box: `E2E_BROWSER=/usr/bin/google-chrome E2E_NO_SANDBOX=1 E2E_PYTHON=python3 npm run e2e --prefix tools/desktop`
- Windows: `npm run e2e --prefix tools/desktop` with Chrome or Edge installed (`E2E_PYTHON` defaults to `python`).
- One scenario: `node tests/e2e/run.mjs --scenario baseline` (after one `npm run e2e`, which builds to
  `staging/e2e/dist`). A path to a `scenario.json` works too, for a temporary copy.
- Output: one full-page PNG per page in `staging/e2e/shots/<scenario>-<page>.png` and `staging/e2e/report.json`
  (every assertion and its result). The console prints `PASS` or `FAIL <scenario>/<page>: <what is missing>`.
- Exit 0 all passed, 1 an assertion failed, 2 a setup problem (no Chrome or Edge, no build). `staging/` is gitignored.
- `tests/test_e2e_gate.py` (in the normal Python suite) checks the fixtures, engine parity, hygiene and the wiring,
  and runs the driver once on a temp copy of `baseline` with one wrong string, expecting exit 1 naming it.

## Scenario format

`tests/fixtures/e2e/<id>/scenario.json`, keys exactly:

- `id` (the folder name), `description`, `provenance` (`synthetic` or `real-anonymized`), `clock` (a UTC instant
  ending in `Z`), `browser_timezone` (never America/Chicago).
- `inbox`: `{"from": "<repo path>", "as": "<inbox file name>"}` to reference a vendored file (not copied), or
  `{"file": "inbox/<name>"}` for the scenario's own file. A path is relative with `/` only; each part is letters,
  digits, `.`, `_` or `-`, begins and ends with a letter or digit, and is no Windows device name. `source_path` in
  `tests/e2e/engine.py` is the one function that checks this, before any file is read.
- `pages`: `{"id", "nav", "wait_for", "expect", "forbid_selectors"?, "fixtureless"?, "expect_values"?}`. `nav` is the nav button
  label; `wait_for` must appear on the page; `forbid_selectors` must match no element. `expect` is never empty, and
  one of its `contains` lines or rows (not the `wait_for` text) must hold a value one of its traces names. Only a
  scenario with an empty inbox may mark a page `"fixtureless": true` instead (its exact empty-state sentences).

An `expect` entry checks one block of the page text (`block: [start, end or null]`: the whole lines from the first
line holding `start` up to the next line holding `end`). Optional keys: `from` (look for `start` only after this
marker, for a name that shows twice), `contains` (lines), `rows` (a table row is a line of its cells joined by a tab),
and `trace` (`<inbox file>#<JSON pointer>=<JSON literal>`, resolved against the fixture by
the Python test so an asserted value cannot drift from the data). Each `contains` string and each row must equal a
whole line, never part of one, and each list must appear in the listed (saved) order. Example:

```json
{"block": ["Testa Shaman", "Testo Druid"],
 "contains": ["Bags: 29/68 free Saved 2026-11-23 02:53 CT"],
 "rows": [["Salt Shaker", "Mon, Dec 7, 3:00 PM CT"]],
 "trace": ["raid-readiness-2026-12-07.json#/characters/0/bags/free=29"]}
```

`absent` (strings) and `absent_regex` (patterns) are wording the block must not show, both case-insensitive: a string
by lower-cased substring, a pattern with the `i` flag. A failure quotes the rule, never the page text. The baseline
puts them on the Polestar block: `%`, the check marks U+2713, U+2714 and U+2705, done, remaining, progress, and N/M
counts (`\d+\s*/\s*\d+`, `\d+\s+of\s+\d+`).

`expect_values` checks form controls, whose value the page text leaves out. Each entry has keys `selector` (a
non-blank string), `contains` and `absent` (lists of strings, both optional), and no other key. The selector must
match exactly one element (`count === 1`); none or several is a failure, retried in the same poll loop. The value is
read with `inputValue()` (a failure if it is not a form control) and normalised like the page text. `contains` lines
must each equal a whole line, in the listed order; `absent` is case-insensitive by lower-cased substring (no
`absent_regex`); and the value must not show `NaN`, `undefined`, `[object Object]` or `null` as a word. A failure
reads `value of "<selector>": ...` and quotes only the selector and the expected string or rule, never the value.
`coach-copy-prompt` uses it on the Coach prompt textarea.

Every inbox file must be accepted on its own: copied alone into an empty folder under its inbox name, the real reader
of its JSON `format` (a key of `FORMATS` in the test) returns found true and no error. `validate()` checks every entry and refuses an
unsupported format, a name the reader ignores or listed twice, and a malformed file even beside a valid newer one, naming only the
folder and the file.

Shipped: `baseline` (the vendored raid-readiness example plus Test-named skills and cooldowns files that join it),
`empty` (the three empty-state sentences) and `goldens` (real anonymised data, below). The baseline skills file is the vendored skills example with its three
names replaced by Testo Druid, Testa Shaman and Testi Ghost, because the allowlist refuses the vendored names; the
Professions assertions cover those Test names, and the vendored names are asserted nowhere.

## How a feature slice adds its scenario

1. Copy `tests/fixtures/e2e/baseline` to a new folder named after the feature and set `id` to the folder name.
2. List the exchange files the feature needs in `inbox` (exporter output, synthetic, Goldfix or Test names).
3. Add a page entry: the nav label, a `wait_for` text, and the exact whole lines and rows in page order, each in its
   character block. Add a `trace` for every verbatim number.
4. Run the gate, look at the PNG, commit the folder. No test edit is needed: any folder is accepted if it passes
   the schema, the per-file reader check and the name allowlist. A new exchange format also needs its reader in
   `FORMATS` in the test.
5. A slice that changes a page's wording updates that page's expected strings in the same PR.

Expected strings are the literal current wording. The planned copy change from "not saved" to "Unknown" must update
the baseline strings (Durability not saved., Bags not saved., Polestar to-do not saved., Instance runs not saved.,
Update time not saved., No professions saved.).

## Real anonymised data

`goldens` holds Coach's golden exchange files from kitguide-data `build/integration` `tests/fixtures/golden/`, byte
for byte: cooldowns and skills (commit ed26fcf, the 2026-12-07 day) and raid-readiness (aab3a0d, the 2026-12-08 day).
`SOURCE.json` records each file's sha256, and a test fails if a byte differs; a `.gitattributes` keeps line endings.
The clock is noon CT on Tue, Dec 8: after the raid-readiness file, so two transmutes show Ready and Salt Shaker a time.
It asserts Goldfix Alpha to Echo on both pages, unknowns as the current "not saved" sentences; the all-unknown
Delta and Echo blocks must show no digit and no N/A.

A `real-anonymized` scenario adds `anonymized_by`,
`source_snapshot_date` and `names`. Its files are exactly what the exporters write, with every display name replaced
by a name on `names`, and each of those must be a Goldfix or Test placeholder. No SavedVariables, no Lua, no GUIDs.
It arrives in an app-lane fixture slice under `tests/fixtures/e2e/`, never under `tests/fixtures/exchange/`
(owned by the exporters' lane).

## Hygiene scan (public repository)

Allowlist only, no hashes of any name: every `display_name` in these fixtures, in a vendored file a scenario
references, and on a `names` list must match `^(Goldfix|Test[a-z]*)( [A-Za-z]+)?$`. The scan also fails on a user
folder path (`Users\<name>` or `/home/<name>` with a real name, with or without a drive), the game folder or its
account folder, a Lua file or Lua table text, a player GUID (hex in any case), an email or a machine host name, in
`tests/fixtures/e2e`, `tests/e2e`, `tests/test_e2e_gate.py` and this page. Every rule runs on every scanned file,
Python included; no file is exempt. Each rule is one row of `RULES` in the test, with texts it must catch and allow.
A failure names the file and the rule, never the text. The test's own bad samples are joined at run time.

## Workflow position

`.github/workflows/windows.yml`, job `windows`: step `Real-data end-to-end gate` right after `Workflow and
interface tests` and before `Build Windows installer`, then an always-run upload of the PNGs as the artifact
`Kitguide-e2e-screenshots`. It is required exactly as the `windows` job is. The workflow is rails-owned, so the PR
that added it carried the paired-contract label.

## Known limits

One viewport, one machine browser, no packaged exe. Tauri commands other than `request` and the event plugin are
not stubbed: a page that needs one fails until its slice extends the stub.
