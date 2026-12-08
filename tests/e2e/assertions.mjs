// Pure checks for the end-to-end gate, no browser. run.mjs uses them; `node assertions.mjs --self-test` proves a
// wrong expectation fails. A failure quotes only the expected (fixture) string, never other page text.

// CRLF to LF, every run of spaces (also no-break spaces from Intl) to one space, tabs kept, lines trimmed, no blanks.
export const normalise = text => String(text).replace(/\r\n?/g, '\n').split('\n')
  .map(line => line.replace(/[ \u00a0\u202f]+/g, ' ').trim()).filter(Boolean).join('\n');

// The text from the first `start` (after the `from` marker when given) to the first `end` after it, or to the end.
export function blockOf(text, [start, end], from = null) {
  const offset = from === null ? 0 : text.indexOf(from);
  if (offset < 0) return { error: `marker ${JSON.stringify(from)} not found` };
  const begin = text.indexOf(start, offset);
  if (begin < 0) return { error: `block start ${JSON.stringify(start)} not found` };
  const stop = end === null ? text.length : text.indexOf(end, begin + start.length);
  if (stop < 0) return { error: `block end ${JSON.stringify(end)} not found` };
  return { text: text.slice(begin, stop) };
}

export function checkExpect(text, expect) {
  const name = `block ${JSON.stringify(expect.block)}`;
  const block = blockOf(normalise(text), expect.block, expect.from ?? null);
  if (block.error) return [`${name}: ${block.error}`];
  const lines = new Set(block.text.split('\n'));
  return [
    ...(expect.contains ?? []).filter(s => !block.text.includes(s)).map(s => `${name}: missing ${JSON.stringify(s)}`),
    ...(expect.rows ?? []).filter(r => !lines.has(r.join('\t').trim())).map(r => `${name}: missing row ${JSON.stringify(r)}`),
    ...(expect.absent ?? []).filter(s => block.text.includes(s)).map(s => `${name}: shows ${JSON.stringify(s)}`),
    ...(expect.absent_regex ?? []).filter(p => new RegExp(p).test(block.text)).map(p => `${name}: matches /${p}/`)];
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

if (process.argv.includes('--self-test')) {
  const page = 'Testa Shaman\r\nBags:  29/68 free\nRun\tLevel\nBRS\t57\t\nWhen\tMon, Dec 7, 3:00\u202fPM CT\nTesto Druid\nBags not saved.';
  const ok = { block: ['Testa Shaman', 'Testo Druid'], contains: ['Bags: 29/68 free'], rows: [['BRS', '57'], ['When', 'Mon, Dec 7, 3:00 PM CT']] };
  const cases = [[ok, false], [{ ...ok, contains: ['Bags: 30/68 free'] }, true], [{ ...ok, contains: ['Bags not saved.'] }, true],
    [{ ...ok, rows: [['BRS', '58']] }, true], [{ ...ok, rows: [['BRS']] }, true], [{ block: ['Testi Ghost', null] }, true],
    [{ block: ['Testa Shaman', 'Nobody'] }, true], [{ ...ok, absent: ['29'] }, true], [{ ...ok, absent_regex: ['\\d+/\\d+'] }, true],
    [{ block: ['Testa Shaman', null], from: 'Testo Druid' }, true], [{ block: ['Bags', null], from: 'Testo Druid', contains: ['not saved'] }, false]];
  const wrong = cases.map(([entry, fails], i) => [i, checkExpect(page, entry), fails]).filter(([, got, fails]) => (got.length > 0) !== fails);
  const leaks = checkExpect(page, cases[1][0]).some(line => line.includes('29/68'));
  const pages = [[page, []], [page + '\nNaN', ['page shows NaN']], [page + '\nnull', ['page shows null']],
    [page + '\nnullable undefinedness', []], [page + '\n[object Object]', ['page shows [object Object]']]];
  const pageWrong = pages.filter(([text, want]) => JSON.stringify(checkPage(text, { wait_for: 'Testa', expect: [] }).flatMap(r => r.failures)) !== JSON.stringify(want));
  const waitMissing = checkPage(page, { wait_for: 'Testi Ghost', expect: [] })[0].failures.length !== 1;
  for (const [i] of wrong) console.error(`self-test: expect case ${i} did not behave as it should`);
  if (leaks || pageWrong.length || waitMissing) console.error('self-test: a page check did not behave as it should');
  process.exit(wrong.length || leaks || pageWrong.length || waitMissing ? 1 : 0);
}
