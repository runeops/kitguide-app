// Pure checks for the end-to-end gate, no browser. run.mjs uses them; `node assertions.mjs --self-test` proves a
// wrong expectation fails. A failure quotes only the expected (fixture) string, never other page text.

// CRLF to LF, every run of spaces (also no-break spaces from Intl) to one space, tabs kept, lines trimmed, no blanks.
export const normalise = text => String(text).replace(/\r\n?/g, '\n').split('\n')
  .map(line => line.replace(/[ \u00a0\u202f]+/g, ' ').trim()).filter(Boolean).join('\n');

// The whole lines from the first line holding `start` (at or after the first line holding `from`) up to, not
// including, the next line holding `end` (or to the end of the page).
export function blockOf(text, [start, end], from = null) {
  const lines = text.split('\n'), find = (needle, at) => lines.findIndex((line, i) => i >= at && line.includes(needle));
  const offset = from === null ? 0 : find(from, 0);
  if (offset < 0) return { error: `marker ${JSON.stringify(from)} not found` };
  const begin = find(start, offset);
  if (begin < 0) return { error: `block start ${JSON.stringify(start)} not found` };
  const stop = end === null ? lines.length : find(end, begin + 1);
  if (stop < 0) return { error: `block end ${JSON.stringify(end)} not found` };
  return { lines: lines.slice(begin, stop), text: lines.slice(begin, stop).join('\n') };
}

// `contains` strings and `rows` are each an ordered list of WHOLE lines: every item must equal a line of the block,
// after the one matched before it (never a substring, never out of order).
function inOrder(lines, items, line, what) {
  let at = 0;
  return items.flatMap(item => {
    const index = lines.indexOf(line(item), at);
    if (index >= 0) return (at = index + 1, []);
    return [`${lines.includes(line(item)) ? 'out of order' : 'missing'}${what} ${JSON.stringify(item)}`];
  });
}

export function checkExpect(text, expect) {
  const name = `block ${JSON.stringify(expect.block)}`;
  const block = blockOf(normalise(text), expect.block, expect.from ?? null);
  if (block.error) return [`${name}: ${block.error}`];
  return [...inOrder(block.lines, expect.contains ?? [], s => s, ''), ...inOrder(block.lines, expect.rows ?? [], r => r.join('\t').trim(), ' row'),
    // Forbidden wording, case-insensitive: `absent` by lower-cased substring, `absent_regex` with the i flag. Only the rule is quoted.
    ...(expect.absent ?? []).filter(s => block.text.toLowerCase().includes(s.toLowerCase())).map(s => `forbidden ${JSON.stringify(s)}`),
    ...(expect.absent_regex ?? []).filter(p => new RegExp(p, 'i').test(block.text)).map(p => `forbidden /${p}/i`)].map(f => `${name}: ${f}`);
}

const BANNED = ['NaN', 'undefined', '[object Object]', 'null'];
const word = token => new RegExp(`(^|[^A-Za-z0-9_])${token.replace(/[[\]]/g, '\\$&')}($|[^A-Za-z0-9_])`);

// One result per assertion of a page: its wait_for text, each expect entry, the words no page may show.
export function checkPage(text, page) {
  const all = normalise(text);
  return [{ check: `wait_for ${JSON.stringify(page.wait_for)}`, failures: all.includes(page.wait_for) ? [] : [`missing ${JSON.stringify(page.wait_for)}`] },
    ...page.expect.map(entry => ({ check: `block ${JSON.stringify(entry.block)}`, failures: checkExpect(all, entry) })),
    { check: 'no NaN, undefined, [object Object] or null', failures: BANNED.filter(t => word(t).test(all)).map(t => `page shows ${t}`) }];
}

// One form control's value (innerText leaves out a textarea's or input's): `contains` whole lines in order, `absent` and the
// banned words like a page. Only the selector and the rule are quoted, never the value.
export function checkValue(value, entry) {
  const text = normalise(value), name = `value of ${JSON.stringify(entry.selector)}`;
  return [...inOrder(text.split('\n'), entry.contains ?? [], s => s, ''),
    ...(entry.absent ?? []).filter(s => text.toLowerCase().includes(s.toLowerCase())).map(s => `forbidden ${JSON.stringify(s)}`),
    ...BANNED.filter(t => word(t).test(text)).map(t => `shows ${t}`)].map(f => `${name}: ${f}`);
}

if (process.argv.includes('--self-test')) {
  const page = 'Testa Shaman\r\nBags:  29/68 free\nRun\tLevel\nBRS\t57\t\nWhen\tMon, Dec 7, 3:00\u202fPM CT\nTesto Druid\nBags not saved.';
  const ok = { block: ['Testa Shaman', 'Testo Druid'], contains: ['Bags: 29/68 free'], rows: [['BRS', '57'], ['When', 'Mon, Dec 7, 3:00 PM CT']] };
  const cases = [[ok, false], [{ ...ok, contains: ['Bags: 30/68 free'] }, true], [{ ...ok, contains: ['Bags not saved.'] }, true],
    [{ ...ok, rows: [['BRS', '58']] }, true], [{ ...ok, rows: [['BRS']] }, true], [{ block: ['Testi Ghost', null] }, true],
    [{ block: ['Testa Shaman', 'Nobody'] }, true],
    [{ block: ['Testa Shaman', null], from: 'Testo Druid' }, true], [{ block: ['Bags', null], from: 'Testo Druid', contains: ['Bags not saved.'] }, false],
    [{ ...ok, contains: ['Bags: 29/68'] }, true], [{ ...ok, contains: ['Bags: 29/68 free', 'Testa Shaman'] }, true], [{ ...ok, rows: [ok.rows[1], ok.rows[0]] }, true]];
  const wrong = cases.map(([entry, fails], i) => [i, checkExpect(page, entry), fails]).filter(([, got, fails]) => (got.length > 0) !== fails);
  const leaks = checkExpect(page, cases[1][0]).some(line => line.includes('29/68'));
  const pages = [[page, []], [page + '\nNaN', ['page shows NaN']], [page + '\nnull', ['page shows null']],
    [page + '\nnullable undefinedness', []], [page + '\n[object Object]', ['page shows [object Object]']]];
  const pageWrong = pages.filter(([text, want]) => JSON.stringify(checkPage(text, { wait_for: 'Testa', expect: [] }).flatMap(r => r.failures)) !== JSON.stringify(want));
  const waitMissing = checkPage(page, { wait_for: 'Testi Ghost', expect: [] })[0].failures.length !== 1;
  const pole = { block: ['Polestar to-do, unverified', 'Instance runs'], absent: ['%', '\u2713', '\u2714', '\u2705', 'done', 'remaining', 'progress'],
    absent_regex: ['\\d+\\s*/\\s*\\d+', '\\d+\\s+of\\s+\\d+'] };  // the baseline's rule; text after the block end is not checked
  const polestar = 'Testa Shaman\nPolestar to-do, unverified\nmolten-core:core-a\nSaved 2026-11-23 03:09 CT\nInstance runs\n3/4 done';
  const forbidden = ['Done', 'DONE', 'Remaining', 'remaining', '\u2713', '\u2714', '\u2705', '3/4', '3 of 4'].map(bad => checkExpect(polestar.replace('core-a', `core-a ${bad}`), pole));
  const wording = checkExpect(polestar, pole).length > 0 || forbidden.some(f => f.length === 0 || f.some(line => line.includes('core-a')));  // fails, quoting only the rule
  const prompt = 'Rules first.\r\n\r\nCharacter:  Testo Druid\nGold: Unknown\nSource: your profession skills file, 3 h old.\n\nWhat next?';
  const box = { selector: "textarea[aria-label='Coach prompt']", contains: ['Character: Testo Druid', 'Source: your profession skills file, 3 h old.'], absent: ['testa shaman'] };
  const values = [[prompt, box, []], [prompt, { selector: box.selector }, []], [prompt + '\nnullable undefinedness', box, []],
    [prompt, { ...box, contains: ['Character: Testo'] }, ['missing "Character: Testo"']], ['', box, box.contains.map(s => `missing ${JSON.stringify(s)}`)],
    [prompt, { ...box, contains: [...box.contains].reverse() }, ['out of order "Character: Testo Druid"']], [prompt + '\nTesta Shaman', box, ['forbidden "testa shaman"']],
    [prompt.replace('Unknown', 'NaN'), box, ['shows NaN']], [prompt + '\nundefined', box, ['shows undefined']], [prompt + '\n[object Object] null', box, ['shows [object Object]', 'shows null']]];
  const valueWrong = values.map(([text, entry, want], i) => [i, JSON.stringify(checkValue(text, entry)) !== JSON.stringify(want.map(f => `value of "${box.selector}": ${f}`))]).filter(([, bad]) => bad);
  const valueLeaks = values.flatMap(([text, entry]) => checkValue(text, entry)).some(line => /Gold|Unknown|Rules|What next/.test(line));  // text only the value holds
  for (const [i] of wrong) console.error(`self-test: expect case ${i} did not behave as it should`);
  for (const [i] of valueWrong) console.error(`self-test: value case ${i} did not behave as it should`);
  if (leaks || pageWrong.length || waitMissing || wording || valueLeaks) console.error('self-test: a page, value or forbidden-wording check did not behave as it should');
  process.exit(wrong.length || leaks || pageWrong.length || waitMissing || wording || valueWrong.length || valueLeaks ? 1 : 0);
}
