import { describe, expect, it, vi } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';

vi.mock('./api', () => ({ request: vi.fn() }));

import { RaidReadinessList } from './RaidReadinessPage';
import { LOW_BAG_FREE, LOW_DURABILITY_PERCENT, durabilityPercent, notChecked, uncheckedCount, uncheckedText, warnings } from './raidReadiness';
import type { RaidCharacter } from './raidReadiness';
import pageSource from './RaidReadinessPage.tsx?raw';
import logicSource from './raidReadiness.ts?raw';
import exampleText from '../../../contract/waypoint-v1/examples/raid-readiness.json?raw';

// Synthetic characters: a null fraction or free means that block was not saved (Unknown).
const AT = '2026-11-23 02:53 CT';
const person = (display_name: string, fraction: number | null, free: number | null, total = 68, durabilityAt: string | null = AT, bagsAt: string | null = AT): RaidCharacter =>
  ({ display_name, durability_min: fraction === null ? null : { fraction, scanned_at: durabilityAt }, bags: free === null ? null : { free, total, scanned_at: bagsAt },
    attune_guide_steps_raw: null, instance_runs: null });
const render = (characters: RaidCharacter[]) => renderToStaticMarkup(<RaidReadinessList state={{ view: { found: true, name: 'raid-readiness.json',
  generated_at: '2026-12-07T15:00:00Z', characters, error: '' }, cooldowns: null, error: '', cooldownsError: '' }} nowSeconds={0} />);
const para = (markup: string, start: string) => { const at = markup.indexOf(`<p>${start}`); return at < 0 ? '' : markup.slice(at, markup.indexOf('</p>', at)); };
const banner = (markup: string) => { const at = markup.indexOf('<div class="notice"'); return at < 0 ? '' : markup.slice(at, markup.indexOf('</div></div>', at)); };
const text = (markup: string) => markup.replace(/<[^>]*>/g, ' ').replace(/\s+/g, ' ').trim();
const none = { durability: null, bagsFree: null, bagsTotal: null, durabilitySaved: null, bagsSaved: null };
const HINT = 'Some durability or bag values are Unknown. The note under the last card names the characters.';

describe('durability warning', () => {
  it('is a named constant of 50 and warns from the same whole percent the card shows, at both sides of the edge', () => {
    expect([LOW_DURABILITY_PERCENT, LOW_BAG_FREE]).toEqual([50, 4]);
    for (const [fraction, shown, warns] of [[0.494, 49, true], [0.495, 50, false], [0, 0, true], [0.01, 1, true], [0.5, 50, false], [0.83, 83, false], [1, 100, false]] as const) {
      expect(durabilityPercent(fraction)).toBe(shown);
      expect(warnings([person('Testa Shaman', fraction, 22)])).toEqual(warns ? [{ ...none, display_name: 'Testa Shaman', durability: shown, durabilitySaved: AT }] : []);
      const line = para(render([person('Testa Shaman', fraction, 22)]), 'Lowest durability:');
      expect(line).toContain(`Lowest durability: ${shown}% (lowest equipped slot)`);
      expect(line.includes('Low durability: repair before you go.')).toBe(warns);
    }
  });
});

describe('bag space warning', () => {
  it('warns at 4 or fewer free slots whatever the total, and shows free/total exactly as saved', () => {
    for (const [free, total, warns] of [[4, 68, true], [5, 68, false], [0, 16, true], [1, 68, true], [5, 100, false], [9999, 9999, false]] as const) {
      expect(warnings([person('Testo Druid', 0.9, free, total)])).toEqual(warns ? [{ ...none, display_name: 'Testo Druid', bagsFree: free, bagsTotal: total, bagsSaved: AT }] : []);
      const line = para(render([person('Testo Druid', 0.9, free, total)]), 'Bags:');
      expect(line).toContain(`Bags: ${free}/${total} free`);
      expect(line.includes('Low bag space: make room before you go.')).toBe(warns);
    }
    expect(text(banner(render([person('Testo Druid', 0.9, 1)])))).toContain('1 bag slot is free, so make room.');
    expect(text(banner(render([person('Testo Druid', 0.9, 0, 16)])))).toContain('0 bag slots are free, so make room.');
  });
});

describe('the banner', () => {
  it('sits above the cards, names only the warned characters in saved order with every warning that applies, and has no dismiss', () => {
    const markup = render([person('Testo Druid', 0.9, 30), person('Testa Shaman', 0.12, 2), person('Testu Mage', 0.3, 20)]);
    const notice = banner(markup);
    expect(markup.match(/class="notice"/g)).toHaveLength(1);
    expect(notice).toMatch(/^<div class="notice" role="status" tabindex="0">/);
    expect(markup.indexOf(notice)).toBeLessThan(markup.indexOf('<article'));
    expect(text(notice)).toBe('Check these characters before the raid. Testa Shaman needs attention before the raid. Lowest durability is 12%, so repair before you go. '
      + '2 bag slots are free, so make room. (Saved 2026-11-23 02:53 CT.) Testu Mage needs attention before the raid. Lowest durability is 30%, so repair before you go. (Saved 2026-11-23 02:53 CT.)');
    expect(notice).not.toMatch(/Testo Druid|<button|error|alert/);
  });
  it('is not rendered at all when nothing warns and every block is saved, and holds only the count when blocks are Unknown', () => {
    for (const people of [[person('Testu Mage', 0.5, 5)], []]) {
      expect(warnings(people)).toEqual([]);
      expect(render(people)).not.toContain('class="notice');
    }
    expect(warnings([person('Testi Ghost', null, null)])).toEqual([]);
    expect(text(banner(render([person('Testi Ghost', null, null)])))).toBe(`1 character not checked. ${HINT}`);
  });
  it('carries each saved time as written, and says Unknown for a missing one', () => {
    expect(text(banner(render([person('Testa Shaman', 0.2, 3, 68, null, null)])))).toContain('so make room. (Save time Unknown.)');
    expect(text(banner(render([person('Testa Shaman', 0.2, 3, 68, AT, '2026-11-24 10:00 CT')])))).toContain('(Durability saved 2026-11-23 02:53 CT, bags saved 2026-11-24 10:00 CT.)');
    expect(text(banner(render([person('Testa Shaman', 0.2, 30, 68, null)])))).toContain('so repair before you go. (Save time Unknown.)');
    const card = para(render([person('Testa Shaman', 0.2, 3, 68, null, '2026-11-24 10:00 CT')]), 'Lowest durability:');
    expect(card).toContain('(lowest equipped slot)<small class="subtitle"> Save time not saved.</small><strong> Low durability: repair before you go.</strong>');
  });
});

describe('Unknown', () => {
  it('is never a warning and never 0, and one Unknown block never hides the other block\'s warning', () => {
    const ghost = render([person('Testi Ghost', null, null)]);
    expect(ghost).toContain('<p>Durability not saved.</p><p>Bags not saved.</p>');
    expect(text(ghost.slice(ghost.indexOf('<article')))).not.toMatch(/\d|Low durability|Low bag space|needs attention/);
    const bagsOnly = render([person('Testa Shaman', null, 2)]);
    expect(bagsOnly).toContain('<p>Durability not saved.</p><p>Bags: 2/68 free<small class="subtitle"> Saved 2026-11-23 02:53 CT</small><strong> Low bag space: make room before you go.</strong></p>');
    expect(warnings([person('Testa Shaman', 0.1, null)])).toEqual([{ ...none, display_name: 'Testa Shaman', durability: 10, durabilitySaved: AT }]);
    expect(render([person('Testa Shaman', 0.1, null)])).toContain('<small class="subtitle"> Saved 2026-11-23 02:53 CT</small><strong> Low durability: repair before you go.</strong></p><p>Bags not saved.</p>');
  });
  it('is named after the last card, in saved order, by which items are Unknown, and not at all when every block is saved', () => {
    const markup = render([person('Testa Shaman', 0.9, 20), person('Testo Druid', null, null), person('Testu Mage', 0.9, null), person('Testi Ghost', null, 20)]);
    const sentence = '<p>Not checked: Testo Druid (durability and bags are Unknown), Testu Mage (bags are Unknown), Testi Ghost (durability is Unknown).</p>';
    expect(markup).toContain(sentence);
    expect(markup.indexOf(sentence)).toBeGreaterThan(markup.lastIndexOf('</article>'));
    expect(notChecked([person('Testa Shaman', 0.9, 20)])).toBeNull();
    expect(render([person('Testa Shaman', 0.9, 20)])).not.toContain('Not checked');
    expect(notChecked([])).toBeNull();
  });
});

describe('the not-checked count', () => {
  it('counts each character once when durability or bags is Unknown, by the same rule as the note, in words', () => {
    expect([0, 1, 2, 10].map(uncheckedText)).toEqual([null, '1 character not checked.', '2 characters not checked.', '10 characters not checked.']);
    const mixed = [person('Testa Shaman', null, 20), person('Testo Druid', 0.9, null), person('Testu Mage', null, null), person('Testi Ghost', 0.9, 20)];
    expect([uncheckedCount(mixed), notChecked(mixed)?.split('(').length]).toEqual([3, 4]);
    expect([uncheckedCount([]), uncheckedCount([person('Testi Ghost', 0.9, 20)])]).toEqual([0, 0]);
    expect(uncheckedCount(Array.from({ length: 10 }, () => person('Testu Mage', null, null)))).toBe(10);
    expect([warnings([person('Testa Shaman', 0.3, null)]).length, uncheckedCount([person('Testa Shaman', 0.3, null)])]).toEqual([1, 1]);
  });
  it('is the last part of the one banner above the cards, names nobody, and leaves the warnings and the note as they were', () => {
    const warnedOnly = banner(render([person('Testa Shaman', 0.3, 20)]));
    expect(text(warnedOnly)).toBe('Check these characters before the raid. Testa Shaman needs attention before the raid. Lowest durability is 30%, so repair before you go. (Saved 2026-11-23 02:53 CT.)');
    const both = render([person('Testa Shaman', 0.3, null), person('Testo Druid', 0.9, null), person('Testi Ghost', 0.9, 20)]);
    const countOnly = render([person('Testo Druid', 0.9, null), person('Testi Ghost', 0.9, 20)]);
    expect(banner(both)).toBe(`${warnedOnly}<p>2 characters not checked.</p><p>${HINT}</p>`);
    expect(banner(countOnly)).toBe(`<div class="notice" role="status" tabindex="0"><div><p>1 character not checked.</p><p>${HINT}</p>`);
    for (const markup of [both, countOnly]) {
      expect(markup.match(/class="notice/g)).toHaveLength(1);
      expect(markup.indexOf('<div class="notice" role="status" tabindex="0">')).toBeLessThan(markup.indexOf('<article'));
      const added = banner(markup).slice(banner(markup).search(/<p>\d+ characters? not checked/));
      expect(added).not.toMatch(/<button|<strong|class=/);
      expect(text(added).replace(/^\d+ /, '')).not.toMatch(/\d|Test[a-z]|\b[A-Z]{2,}\b|!/); // no name, digit, all caps or exclamation
    }
    expect(both).toContain('<p>Not checked: Testa Shaman (bags are Unknown), Testo Druid (bags are Unknown).</p></section>');
  });
});

describe('the vendored example', () => {
  const [testa, testo] = JSON.parse(exampleText).characters as RaidCharacter[];
  it('keeps the clean cards byte for byte as before this slice and names the second character as not checked', () => {
    const markup = render([testa, testo]);
    expect(markup).toContain('<article class="panel" aria-label="Raid readiness of Testo Druid"><h2>Testo Druid</h2><p>Durability not saved.</p><p>Bags not saved.</p>'
      + '<section class="raid-todo" aria-label="Polestar to-do"><h3>Polestar to-do, unverified</h3><p>Polestar to-do not saved.</p></section><h3>Instance runs</h3>'
      + '<p>Instance runs not saved.</p><h3>Cooldowns</h3><p>No cooldowns listed.</p></article><p>Not checked: Testo Druid (durability and bags are Unknown).</p></section>');
    expect(markup).toContain('<h2>Testa Shaman</h2><p>Lowest durability: 83% (lowest equipped slot)<small class="subtitle"> Saved 2026-11-23 02:53 CT</small></p>'
      + '<p>Bags: 29/68 free<small class="subtitle"> Saved 2026-11-23 02:53 CT</small></p><section class="raid-todo"');
    expect(markup).not.toContain('<strong');
    expect(markup.match(/class="notice/g)).toHaveLength(1);
    expect(markup.indexOf(`<div class="notice" role="status" tabindex="0"><div><p>1 character not checked.</p><p>${HINT}</p></div></div>`)).toBeLessThan(markup.indexOf('<article'));
  });
});

describe('design guard', () => {
  it('the changed sources hold no raw colour, progress, meter, timer or fetch, and the warning code never reads the Polestar list', () => {
    for (const source of [pageSource, logicSource]) {
      expect(source).not.toMatch(/#[0-9a-f]{3,8}\b|\b(?:rgba?|hsla?)\(|<progress|<meter|setInterval|setTimeout|fetch\(/i);
      expect(source).not.toMatch(/[\u{1F300}-\u{1FAFF}]|[A-Za-z.]!['"`]/u); // no emoji, no sentence ending in an exclamation point
    }
    expect(logicSource.slice(logicSource.indexOf('export const LOW_DURABILITY_PERCENT'))).not.toContain('attune');
  });
});
