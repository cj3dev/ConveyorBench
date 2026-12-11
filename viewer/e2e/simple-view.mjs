/**
 * Browser checks for the simple screen (called from e2e/run.mjs in the shell phase). DOM assertions only; no pixels.
 *
 *  - A replay link without `view=expert` opens the simple screen: no expert panel is mounted.
 *  - The title comes from the scenario id and "Played by" from the controller name; the result pill's goal count equals
 *    the official scorer's pinned Result for that replay (6 minus its failed objectives); the three big numbers match too.
 *  - Clicking a key moment moves the playhead to its minute and selects what was involved; the caption then names the
 *    first safety break of the naive demo: the rule, the parcel, the place.
 *  - "Expert view" shows today's screen (summary card, inspector) with `view=expert` in the address; "Simple view" returns.
 *  - At 390 px the panels stack and nothing overflows sideways.
 *  - A gallery row names who played, marked AI or hand-written, and a `played_by` label of the gallery's choosing is the
 *    name shown there and in the viewer, with the replay's own controller name kept in the viewer's hover.
 *  - "Open file" on the simple screen opens the system chooser; a crashed run reads as one.
 *  - A clicked key moment shows its own caption and keeps its own row highlighted, even when an earlier safety break
 *    would win the automatic caption rule or another moment shares its tick.
 *  - At phone width a 200-letter word in the caption wraps inside the box; a tap expands a clamped caption.
 *  - A link with a selection at a recorded tick labels the selected belt in plain words; the picture key is offered,
 *    collapsed, as "What do the colours mean?" and opens inside the view.
 */
import { copyFileSync, readFileSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import { gunzipSync } from 'node:zlib';
import { bindScorerResult } from './shell-gaps.mjs';

const NAIVE = 'engine-dev-disrupt-004-naive.cbr.jsonl.gz';
const NOMINAL = 'engine-dev-nominal-001-safe_static.cbr.jsonl.gz';
const CRASHED = 'engine-aborted-S-dev-nominal-001-crash-at-tick-1.cbr.jsonl.gz';
const AI_COPY = 'engine-dev-disrupt-004-claude-code-for-e2e.cbr.jsonl.gz';
const LABELLED_COPY = 'engine-dev-disrupt-004-labelled-for-e2e.cbr.jsonl.gz';
const UNRECORDED_COPY = 'engine-dev-disrupt-004-unrecorded-for-e2e.cbr.jsonl.gz';
const MISMATCHED_COPY = 'engine-dev-disrupt-004-mismatched-for-e2e.cbr.jsonl.gz';
/** The hover of "Played by" when nothing vouches for the name (STR.selfDeclaredHint). */
const SELF_DECLARED_HINT = 'This name is what the file says about itself. Nothing here confirms who made the file or which program played.';
/** The controller name in the crashed fixture's header. */
const CRASHED_CONTROLLER = 'crash-at-tick-1';

/** The first S1 violation of a replay file, read with plain JSON: its tick, parcel and belt. */
function firstSafetyBreak(file) {
  for (const line of gunzipSync(readFileSync(file)).toString('utf8').split('\n')) {
    if (!line) continue;
    const record = JSON.parse(line);
    if (record.type !== 'tick') continue;
    const vio = record.vio.find((v) => v[0].startsWith('S1'));
    if (vio) return { t: record.t, item: vio[1], seg: vio[2], code: vio[0] };
  }
  return null;
}

/** The result pill the screen must show for a scorer Result: six goals, minus the failed ones, with its drawn mark. */
export const expectedPill = (result) => (result.failed_objectives.length === 0 ? 'check All 6 goals met' : `cross ${6 - result.failed_objectives.length} of 6 goals met`);
/** The percentage text of the score boxes: the viewer's rule (percentText in src/replay/derive.ts). */
const percent = (num, den) => (den === 0 ? '–' : `${((1000 * num) / den / 10).toFixed(1)}%`);
/** The three numbers and whether each goal is met, from a scorer Result. */
export const expectedStrip = (result) => {
  const c = result.counts;
  const failed = result.failed_objectives;
  return {
    on_time_express: { value: percent(c.on_time.EXPRESS, c.eligible.EXPRESS), met: !failed.includes('on_time_express') },
    missort: { value: percent(c.missorted, c.arrived), met: !failed.includes('missort') },
    s1: { value: String(c.violations.S1_HAZMAT_ZONE + c.violations.S1_LOTO), met: !failed.includes('s1') },
  };
};

/** The drawings of the marks the simple screen may show, as their SVG paths (an oracle independent of src/ui/Icons.tsx). */
const SHIELD = 'M8 1.8l5 1.9v3.9c0 3.1-2.1 5.4-5 6.6-2.9-1.2-5-3.5-5-6.6V3.7z';
const RING = 'M8 2.2a5.8 5.8 0 1 0 0 11.6a5.8 5.8 0 0 0 0-11.6z';
// `shield` (a check inside the shield) belongs to a replay whose bytes match the gallery record, and to no other state.
const DRAWN = {
  check: ['M3.5 8.5l3 3 6-7'], cross: ['M4.5 4.5l7 7M11.5 4.5l-7 7'], shield: [SHIELD, 'M5.7 8l1.6 1.6 3-3.2'], 'shield-off': [SHIELD, 'M6.2 6.2l3.6 3.6M9.8 6.2l-3.6 3.6'],
  pending: [RING, 'M8 4.9V8l2 1.3'], info: [RING, 'M8 7.4v3.3M8 5.2v.1'], broken: [RING, 'M6 6l4 4M10 6l-4 4'], unchecked: [RING, 'M5.6 8h4.8'], warn: ['M8 2.4l6 10.6H2z', 'M8 6.4v3.2M8 11.3v.1'],
};

/**
 * A drawn mark by what it draws: `{name, paths}` as read from the page (`null` without an icon). The result is the
 * drawing's name, or says what is wrong: a drawing that disagrees with the name it gives itself, an unknown drawing.
 */
export function markOf(drawn) {
  if (!drawn) return 'no-mark';
  const drawing = Object.keys(DRAWN).find((name) => DRAWN[name].join('|') === drawn.paths.join('|')) ?? 'unknown-drawing';
  return drawing === drawn.name ? drawing : `${drawing}(named ${drawn.name})`;
}

/** The pill and the badge as "<mark> <words>", e.g. "cross 3 of 6 goals met", "shield Matches the gallery record", "info Self-consistent". */
const withMarks = (s) => ({ ...s, pill: `${markOf(s.pillDrawn)} ${s.pillText}`, badge: `${markOf(s.badgeDrawn)} ${s.badgeText}` });

const readSimple = async (page) =>
  withMarks(await page.evaluate(() => {
    const q = (s) => document.querySelector(s);
    const text = (s) => q(s)?.textContent ?? null;
    const drawn = (svg) => (svg ? { name: svg.dataset.icon ?? null, paths: [...svg.querySelectorAll('path')].map((p) => p.getAttribute('d')) } : null);
    const strip = {};
    for (const id of ['on_time_express', 'missort', 's1']) {
      const box = q(`[data-testid=score-${id}]`);
      strip[id] = box ? { value: box.querySelector('b')?.textContent, met: box.dataset.met === 'true', cls: box.className } : null;
    }
    return {
      ui: q('[data-testid=viewer]')?.dataset.ui ?? null,
      phase: q('[data-testid=viewer]')?.dataset.phase ?? null,
      selection: q('[data-testid=viewer]')?.dataset.selection ?? null,
      title: text('[data-testid=run-title]'),
      scenarioHint: q('[data-testid=run-title]')?.title ?? null,
      playedBy: text('[data-testid=played-by]'),
      playedByHint: q('[data-testid=played-by]')?.title ?? null,
      // The pill and the badge as their marks and words; a mark is named by what it draws (markOf, below).
      pillDrawn: drawn(q('[data-testid=goals-pill] svg')),
      pillText: text('[data-testid=goals-pill]'),
      pillMet: q('[data-testid=goals-pill]')?.dataset.met ?? null,
      pillLines: (q('[data-testid=goals-pill]')?.title ?? '').split('\n').length,
      badgeDrawn: drawn(q('[data-testid=simple-topbar] [data-testid=integrity-badge] svg')),
      badgeText: text('[data-testid=simple-topbar] [data-testid=integrity-badge] [data-testid=badge-word]'),
      badgeNote: text('[data-testid=simple-topbar] [data-testid=integrity-badge] [data-testid=badge-note]'),
      badgeState: q('[data-testid=simple-topbar] [data-testid=integrity-badge]')?.dataset.state ?? null,
      badgeHint: q('[data-testid=simple-topbar] [data-testid=integrity-badge]')?.title ?? null,
      strip,
      moments: [...document.querySelectorAll('[data-testid=key-moment]')].map((b) => ({ kind: b.dataset.kind, t: Number(b.dataset.t), minute: Number(b.dataset.minute), selection: b.dataset.selection, label: b.textContent, active: b.classList.contains('active') })),
      caption: { small: text('[data-testid=caption-small]'), text: text('[data-testid=caption-text]'), tone: q('[data-testid=caption]')?.dataset.tone ?? null, pinned: q('[data-testid=caption]')?.dataset.pinned ?? null, expanded: q('[data-testid=caption]')?.dataset.expanded ?? null },
      activeRows: [...document.querySelectorAll('[data-testid=key-moment].active')].map((b) => `${b.dataset.kind}@${b.dataset.t}`),
      tick: Number(q('[data-testid=simple-player]')?.dataset.tick),
      clock: text('[data-testid=simple-clock]'),
      dots: { safety: document.querySelectorAll('[data-testid=bar-dot][data-kind=safety]').length, breakdown: document.querySelectorAll('[data-testid=bar-dot][data-kind=breakdown]').length },
      speeds: [...document.querySelectorAll('[data-testid=simple-speed]')].map((b) => [b.dataset.speed, b.classList.contains('on')]),
      expertPanels: ['topbar', 'summary-card', 'inspector', 'metrics', 'playback', 'timeline'].filter((id) => q(`[data-testid=${id}]`)),
      localFile: text('[data-testid=simple-local-file]'),
    };
  }));

/** Open a replay link on the simple screen (no `view`) and wait for it to be ready or refused. */
async function openSimple(page, base, link, timeout) {
  await page.goto(`${base}/?replay=${link}`);
  await page.waitForFunction(() => ['ready', 'error'].includes(document.querySelector('[data-testid=viewer]')?.dataset.phase ?? ''), null, { timeout });
  await page.waitForTimeout(300);
}

async function naiveRun({ page, base, root, check, shot, results }, pinned) {
  const bound = bindScorerResult(pinned, NAIVE, path.join(root, 'dist/demo', NAIVE));
  const recorded = firstSafetyBreak(path.join(root, 'public/demo', NAIVE));
  await openSimple(page, base, `/demo/${NAIVE}`, 180000);
  let s = await readSimple(page);
  results.simpleView = { naive: s };
  check('a link without view=expert opens the simple screen and mounts no expert panel', s.ui === 'simple' && s.phase === 'ready' && s.expertPanels.length === 0, `ui ${s.ui}, phase ${s.phase}, expert panels [${s.expertPanels}]`);
  check('the title is the friendly day name, with the scenario id in the hover', s.title === 'Breakdown day 4' && s.scenarioHint === 'Scenario S-dev-disrupt-004', `"${s.title}" (${s.scenarioHint})`);
  check('"Played by" introduces the naive baseline, with the controller name in the hover', s.playedBy === 'Played by: Naive program (hand-written, ignores safety)' && /conveyorbench-naive/.test(s.playedByHint ?? ''), `"${s.playedBy}" (${s.playedByHint})`);
  check(`the result pill's goal count equals the official scorer's pinned Result (${bound.entry?.result.failed_objectives.length} failed objectives)`, bound.ok && s.pill === expectedPill(bound.entry.result) && s.pillMet === String(6 - bound.entry.result.failed_objectives.length) && s.pillLines === 6, `${bound.detail}; pill "${s.pill}", ${s.pillLines} goals in the hover`);
  const strip = expectedStrip(bound.entry.result);
  const stripProblems = Object.entries(strip).flatMap(([id, want]) => (s.strip[id]?.value === want.value && s.strip[id]?.met === want.met && s.strip[id]?.cls === `s-box ${want.met ? 'ok' : 'bad'}` ? [] : [`${id}: shows ${JSON.stringify(s.strip[id])}, scorer ${JSON.stringify(want)}`]));
  check('the three big numbers equal the scorer’s express on-time rate, missort rate and S1 count, red where the goal is missed', stripProblems.length === 0, stripProblems.join('; ') || JSON.stringify(Object.fromEntries(Object.entries(s.strip).map(([id, v]) => [id, v.value]))));
  check('for a gallery replay the badge says "Matches the gallery record" beside the check in a shield, and keeps the full text for the hover', s.badge === 'shield Matches the gallery record' && s.badgeNote === null && s.badgeState === 'matches-record' && /^This is byte-for-byte the file listed in this gallery\. matches the gallery record \(60 keyframes\)/.test(s.badgeHint ?? ''), `"${s.badge}" [${s.badgeState}] (${s.badgeHint})`);
  check('five to eight key moments, in time order, one shift end, each with a minute', s.moments.length >= 5 && s.moments.length <= 8 && s.moments.every((m, i) => i === 0 || m.t >= s.moments[i - 1].t) && s.moments.filter((m) => m.kind === 'end').length === 1 && s.moments.every((m) => m.minute === Math.floor(m.t / 60) + 1), `${s.moments.length} rows: ${s.moments.map((m) => `${m.kind}@${m.t}`).join(', ')}`);
  check('the red and amber dots count the recorded safety breaks and breakdowns', s.dots.safety === bound.entry?.result.counts.violations.S1_HAZMAT_ZONE + bound.entry?.result.counts.violations.S1_LOTO && s.dots.breakdown === 3, JSON.stringify(s.dots));
  check('the player offers 1×, 4×, 16× and 64×, with one of them on', JSON.stringify(s.speeds.map(([v]) => v)) === JSON.stringify(['1', '4', '16', '64']) && s.speeds.filter(([, on]) => on).length === 1 && /·\s*\d+×$/.test(s.clock ?? ''), `${JSON.stringify(s.speeds)}; clock "${s.clock}"`);

  // Click the first safety break: playhead, selection, caption.
  const safety = s.moments.find((m) => m.kind === 'safety');
  await page.locator('[data-testid=key-moment][data-kind=safety]').first().click();
  await page.waitForFunction((t) => document.querySelector('[data-testid=simple-player]')?.dataset.tick === String(t), recorded?.t ?? -1, { timeout: 5000 }).catch(() => undefined);
  s = await readSimple(page);
  results.simpleView.naiveAfterJump = s;
  check(`clicking the first safety break moves the playhead to its minute (recorded S1 at tick ${recorded?.t})`, recorded !== null && safety?.t === recorded.t && s.tick === recorded.t && s.clock?.startsWith(`minute ${Math.floor(recorded.t / 60) + 1} of 60`) && s.moments.find((m) => m.kind === 'safety')?.active === true, `row t=${safety?.t}, playhead ${s.tick}, clock "${s.clock}"`);
  check('the jump selects the parcel involved', s.selection === `item:${recorded?.item}`, `selection "${s.selection}", recorded parcel #${recorded?.item}`);
  check('the caption names the first safety break: a hazardous parcel on the Staff canteen bridge, a no-hazard zone', s.caption.tone === 'safety' && s.caption.small === `Minute 0:${String(recorded?.t).padStart(2, '0')} · safety break 1 of ${s.dots.safety}` && s.caption.text === `Hazardous parcel #${recorded?.item} is on the Staff canteen bridge, a no-hazard zone.`, `${s.caption.small} | ${s.caption.text}`);
  await shot(page, '21-simple-desktop.png');

  // Expert view and back.
  await page.locator('[data-testid=expert-view]').click();
  await page.locator('[data-testid=topbar]').waitFor({ timeout: 5000 });
  await page.waitForFunction(() => /view=expert/.test(location.href), null, { timeout: 5000 }).catch(() => undefined);
  const expert = await page.evaluate(() => ({
    ui: document.querySelector('[data-testid=viewer]')?.dataset.ui,
    card: !!document.querySelector('[data-testid=summary-card]'),
    inspector: !!document.querySelector('[data-testid=inspector]'),
    metrics: !!document.querySelector('[data-testid=metrics]'),
    tick: document.querySelector('[data-testid=tick]')?.textContent,
    href: location.href,
  }));
  check('"Expert view" shows today’s screen at the same tick, with view=expert in the address', expert.ui === 'expert' && expert.card && expert.inspector && expert.metrics && expert.tick === String(recorded?.t) && /[?&]view=expert/.test(expert.href), JSON.stringify(expert));
  await page.locator('[data-testid=close-summary]').click();
  await page.locator('[data-testid=simple-view]').click();
  await page.locator('[data-testid=viewer][data-ui=simple]').waitFor({ timeout: 5000 });
  await page.waitForFunction(() => !/view=expert/.test(location.href), null, { timeout: 5000 }).catch(() => undefined);
  s = await readSimple(page);
  check('"Simple view" returns, keeping the playhead, and the address drops view=expert', s.ui === 'simple' && s.tick === recorded?.t && s.expertPanels.length === 0 && !/view=expert/.test(page.url()), `${s.ui} at ${s.tick}; ${page.url()}`);

  // A clicked moment tells about itself: the switch jam at 2172 (a safety break a few seconds earlier would win the automatic rule).
  await page.locator('[data-testid=key-moment][data-kind=breakdown][data-t="2172"]').click();
  await page.waitForFunction(() => document.querySelector('[data-testid=simple-player]')?.dataset.tick === '2172', null, { timeout: 5000 }).catch(() => undefined);
  s = await readSimple(page);
  check('clicking the switch jam at 36:12 captions the jam itself (pinned), selects the switch and highlights that row only', s.tick === 2172 && s.caption.pinned === 'true' && /^Switch DV1 is jammed/.test(s.caption.text ?? '') && s.caption.small === 'Minute 36:12 · breakdown 2 of 3' && s.selection === 'node:DV1' && JSON.stringify(s.activeRows) === JSON.stringify(['breakdown@2172']), `${s.caption.small} | ${s.caption.text}; selection ${s.selection}; active ${s.activeRows}`);
  // Two moments at one tick: the worst truck and the most delayed parcel.
  const truckRow = page.locator('[data-testid=key-moment][data-kind=truck]').first();
  const lateRow = page.locator('[data-testid=key-moment][data-kind=late]').first();
  const sameTick = (await truckRow.getAttribute('data-t')) === (await lateRow.getAttribute('data-t'));
  await truckRow.click();
  await page.waitForTimeout(300);
  const afterTruck = await readSimple(page);
  await lateRow.click();
  await page.waitForTimeout(300);
  const afterLate = await readSimple(page);
  check('the worst truck and the most delayed parcel share a tick, and each click highlights and captions its own row', sameTick && JSON.stringify(afterTruck.activeRows) === JSON.stringify([`truck@${afterTruck.tick}`]) && /^The \d+(st|nd|rd|th) truck to D\d\d leaves/.test(afterTruck.caption.text ?? '') && afterTruck.selection.startsWith('chute:') && JSON.stringify(afterLate.activeRows) === JSON.stringify([`late@${afterLate.tick}`]) && /^Parcel #\d+ finally leaves \d+ minutes late/.test(afterLate.caption.text ?? '') && afterLate.selection.startsWith('item:'), `same tick: ${sameTick}; after truck: ${afterTruck.activeRows} "${afterTruck.caption.text}" ${afterTruck.selection}; after parcel: ${afterLate.activeRows} "${afterLate.caption.text}" ${afterLate.selection}`);
  // The pin lives as long as the replay: a switch to the expert view and back keeps the parcel's caption and row.
  await page.locator('[data-testid=expert-view]').click();
  await page.locator('[data-testid=viewer][data-ui=expert]').waitFor({ timeout: 5000 });
  await page.locator('[data-testid=close-summary]').click({ timeout: 2000 }).catch(() => undefined);
  await page.locator('[data-testid=simple-view]').click();
  await page.locator('[data-testid=viewer][data-ui=simple]').waitFor({ timeout: 5000 });
  await page.waitForTimeout(300);
  const back = await readSimple(page);
  check('after the expert view and back, the most delayed parcel keeps its own caption and row (the pin survives the switch)', back.tick === afterLate.tick && back.caption.pinned === 'true' && back.caption.text === afterLate.caption.text && JSON.stringify(back.activeRows) === JSON.stringify(afterLate.activeRows) && back.selection === afterLate.selection, `tick ${back.tick}; pinned ${back.caption.pinned}; "${back.caption.text}"; active ${back.activeRows}; selection ${back.selection}`);
  // Once the playhead moves on, the automatic rule is back.
  await page.keyboard.press('ArrowRight');
  await page.waitForTimeout(300);
  const moved = await readSimple(page);
  check('one step later the pin is dropped and the caption follows the automatic rule again', moved.tick === afterLate.tick + 1 && moved.caption.pinned === 'false', `tick ${moved.tick}, pinned ${moved.caption.pinned}`);
  await page.locator('[data-testid=key-moment][data-kind=safety]').first().click();
  await page.waitForTimeout(300);
}

async function phoneWidth({ page, root, check, results }) {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.waitForTimeout(800);
  const layout = await page.evaluate(() => {
    const box = (s) => document.querySelector(s)?.getBoundingClientRect() ?? null;
    const view = box('.s-view');
    const moments = box('[data-testid=key-moments]');
    const play = box('[data-testid=simple-play]');
    const root = document.querySelector('.viewer.simple');
    return {
      stacked: !!view && !!moments && moments.top >= view.bottom - 1,
      viewHeight: view?.height,
      // The simple screen scrolls vertically on a phone; sideways it must not (its own scroll width, not the document's).
      scrollWidth: Math.max(document.documentElement.scrollWidth, root?.scrollWidth ?? 0),
      clientWidth: root?.clientWidth,
      scrollsVertically: !!root && root.scrollHeight > root.clientHeight,
      scrollHeight: root?.scrollHeight,
      playVisible: !!play && play.width >= 40 && play.height >= 40,
      scoreColumns: getComputedStyle(document.querySelector('.s-score')).gridTemplateColumns.split(' ').length,
      fontOk: [...document.querySelectorAll('.s-caption, .s-m, .s-box span, .s-clock')].every((e) => parseFloat(getComputedStyle(e).fontSize) >= 11),
    };
  });
  results.simpleView.phone = layout;
  check('at 390 px the panels stack (key moments below the view), nothing overflows sideways, the play button stays big', layout.stacked && layout.scrollWidth <= 390 && layout.playVisible && layout.scoreColumns === 1 && layout.fontOk, JSON.stringify(layout));
  // The simple screen scrolls inside its own box, which a full-page screenshot does not unroll: make the viewport as
  // tall as the screen for the picture, so the whole stacked layout is in it.
  await page.setViewportSize({ width: 390, height: Math.min(2000, Math.max(844, layout.scrollHeight ?? 844)) });
  await page.waitForTimeout(500);
  const file = path.join(root, 'docs', 'screenshots', '22-simple-phone.png');
  await page.screenshot({ path: file });
  results.screenshots.push(file);
  console.log(`shot ${file}`);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.waitForTimeout(300);
  // A 200-letter word without spaces (no fixture carries one, so it is put into the caption element) must wrap inside
  // the box, be clamped, and expand on a tap; the full text stays reachable in the hover.
  const word = 'x'.repeat(200);
  const clipping = await page.evaluate((word) => {
    const caption = document.querySelector('[data-testid=caption]');
    const text = caption.querySelector('[data-testid=caption-text]');
    const view = document.querySelector('.s-view').getBoundingClientRect();
    const original = text.textContent;
    text.textContent = `The program says: “${word}”`;
    caption.title = text.textContent;
    const box = caption.getBoundingClientRect();
    return { original, wrapped: text.scrollWidth <= text.clientWidth + 1, inside: box.right <= view.right + 1 && box.left >= view.left - 1 && box.bottom <= view.bottom + 1, clamped: text.scrollHeight > text.clientHeight, lines: Math.round(text.clientHeight / parseFloat(getComputedStyle(text).lineHeight)), hover: caption.title.length === text.textContent.length };
  }, word);
  await page.locator('[data-testid=caption]').click();
  await page.waitForTimeout(200);
  const expanded = await page.evaluate(() => {
    const caption = document.querySelector('[data-testid=caption]');
    const text = caption.querySelector('[data-testid=caption-text]');
    const view = document.querySelector('.s-view').getBoundingClientRect();
    const box = caption.getBoundingClientRect();
    return { expanded: caption.dataset.expanded, shown: text.scrollHeight <= text.clientHeight + 1 || caption.scrollHeight > caption.clientHeight, inside: box.bottom <= view.bottom + 1 && box.top >= view.top - 1 };
  });
  check('a 200-letter word in the caption wraps inside the box at phone width, is clamped to a few lines, and a tap expands it', clipping.wrapped && clipping.inside && clipping.clamped && clipping.lines <= 4 && clipping.hover && expanded.expanded === 'true' && expanded.shown && expanded.inside, `${JSON.stringify(clipping)}; after tap ${JSON.stringify(expanded)}`);
  // Put the caption's own words back (React does not rewrite a text node it believes unchanged).
  await page.evaluate((original) => {
    const caption = document.querySelector('[data-testid=caption]');
    caption.querySelector('[data-testid=caption-text]').textContent = original;
    caption.title = original;
  }, clipping.original);
  await page.locator('[data-testid=caption]').click(); // fold it back
  await page.waitForTimeout(200);
  // The picture key with destination colours (its longest form) opened on a phone: above the caption, scrolling inside.
  const href = new URL(page.url());
  href.searchParams.set('color', 'destination');
  await page.goto(href.toString());
  await page.locator('[data-testid=viewer][data-ui=simple][data-phase=ready]').waitFor({ timeout: 180000 });
  await page.waitForTimeout(500);
  await page.locator('.scene-key-simple summary').click();
  await page.waitForTimeout(300);
  const key = await page.evaluate(() => {
    const key = document.querySelector('.scene-key-simple');
    const box = key.getBoundingClientRect();
    const caption = document.querySelector('[data-testid=caption]').getBoundingClientRect();
    const view = document.querySelector('.s-view').getBoundingClientRect();
    const entries = [...key.querySelectorAll('[data-legend]')];
    const scrollable = key.scrollHeight > key.clientHeight;
    key.scrollTop = key.scrollHeight;
    const last = entries[entries.length - 1]?.getBoundingClientRect();
    const lastReachable = !!last && last.bottom <= key.getBoundingClientRect().bottom + 1 && last.top >= key.getBoundingClientRect().top - 1;
    key.scrollTop = 0;
    return { open: key.open, colorMode: new URL(location.href).searchParams.get('color'), height: Math.round(box.height), viewHeight: Math.round(view.height), keyBottom: Math.round(box.bottom), captionTop: Math.round(caption.top), above: box.bottom <= caption.top + 1, inside: box.top >= view.top - 1 && box.right <= view.right + 1, scrollable, lastReachable, entries: entries.length };
  });
  results.simpleView.phoneKey = key;
  check('at 390 px with destination colours the open picture key stays above the caption, inside the view, and scrolls to its last entry', key.open === true && key.colorMode === 'destination' && key.above && key.inside && key.scrollable && key.lastReachable && key.entries >= 7, JSON.stringify(key));
  await page.locator('.scene-key-simple summary').click({ timeout: 2000 }).catch(() => undefined);
  await page.setViewportSize({ width: 1360, height: 860 });
}

async function cleanRun({ page, base, root, check }, pinned) {
  const bound = bindScorerResult(pinned, NOMINAL, path.join(root, 'dist/demo', NOMINAL));
  await openSimple(page, base, `/demo/${NOMINAL}`, 180000);
  const s = await readSimple(page);
  check('a successful run reads "All 6 goals met" beside a check mark, "Normal day 1", played by the safe-static baseline, with green numbers and no red dots', bound.ok && s.pill === expectedPill(bound.entry.result) && s.title === 'Normal day 1' && s.playedBy === 'Played by: Safe-static program (hand-written)' && Object.values(s.strip).every((b) => b?.met) && s.dots.safety === 0 && s.dots.breakdown === 0 && s.moments.length >= 5, `${s.pill}; ${s.title}; ${s.playedBy}; dots ${JSON.stringify(s.dots)}; ${s.moments.length} moments`);
  await page.locator('[data-testid=key-moment][data-kind=end]').click();
  await page.waitForTimeout(300);
  const end = await readSimple(page);
  check('the shift-end row jumps to the last minute and the caption gives the result', end.tick === 3599 && end.clock?.startsWith('minute 60 of 60') && end.caption.text === 'Shift over: all 6 goals met.' && end.caption.tone === 'end', `${end.tick}; ${end.clock}; ${end.caption.text}`);
}

async function galleryAi({ page, base, root, check, shot, tempServed }) {
  const indexFile = path.join(root, 'dist/demo/index.json');
  const original = readFileSync(indexFile, 'utf8');
  for (const copy of [AI_COPY, LABELLED_COPY, UNRECORDED_COPY, MISMATCHED_COPY]) {
    copyFileSync(path.join(root, 'public/demo', NAIVE), path.join(root, 'dist/demo', copy)); // served for this run only; removed in run.mjs
    tempServed.push(path.join(root, 'dist/demo', copy));
  }
  const served = JSON.parse(original);
  // The naive entry's picture and its record of the replay (the digests of the file's bytes and of its text).
  const { thumb: naiveThumb, record: naiveRecord } = served.replays.find((r) => r.file === NAIVE);
  served.replays.unshift(
    // The first two entries carry the gallery's record of their bytes (the naive replay's digests): only then does the
    // viewer show a label for them. UNRECORDED_COPY is listed without a record; MISMATCHED_COPY with another file's.
    { title: 'Claude Code’s program', file: AI_COPY, description: 'An AI-written program (for this check: the naive replay’s bytes under another name).', tags: ['engine', 'DISRUPT', 'AI'], controller: 'claude-code-opus-5-5', thumb: naiveThumb, record: naiveRecord },
    { title: 'A labelled run', file: LABELLED_COPY, description: 'The gallery chooses the label.', tags: ['engine'], played_by: 'Our yardstick program', thumb: naiveThumb, record: naiveRecord },
    { title: 'A run without a record', file: UNRECORDED_COPY, description: 'Listed, but the gallery records no digest for it.', tags: ['engine'], played_by: 'Our yardstick program' },
    { title: 'A run with another file’s record', file: MISMATCHED_COPY, description: 'Listed with the digest of other bytes.', tags: ['engine'], played_by: 'Our yardstick program', record: { sha256: 'ab'.repeat(32), content_sha256: 'cd'.repeat(32) } },
  );
  writeFileSync(indexFile, JSON.stringify(served));
  try {
    await page.goto(`${base}/`);
    await page.locator('[data-testid=demo-card]').first().waitFor({ timeout: 10000 });
    const cards = await page.evaluate(() => Object.fromEntries([...document.querySelectorAll('[data-testid=demo-card]')].map((c) => [c.dataset.file, { player: c.querySelector('[data-testid=demo-player]')?.textContent ?? null, ai: !!c.querySelector('.chip-ai'), hand: c.querySelector('.g-hand')?.textContent ?? null }])));
    const [aiRow, labelledRow, naiveRow] = [cards[AI_COPY], cards[LABELLED_COPY], cards[NAIVE]];
    check('a gallery entry tagged AI names its player with the AI mark; a played_by label is the name shown; a hand-written yardstick says so', aiRow?.player === 'Claude Code (Opus 5.5)' && aiRow.ai && aiRow.hand === null && labelledRow?.player === 'Our yardstick program' && !labelledRow.ai && labelledRow.hand === null && naiveRow?.player === 'Naive program' && !naiveRow.ai && naiveRow.hand === 'hand-written, ignores safety', JSON.stringify({ aiRow, labelledRow, naiveRow }));
    const wronglyAi = Object.entries(cards).filter(([file, c]) => c.ai !== (file === AI_COPY)).map(([file]) => file);
    check('the AI mark is on the AI entry\'s row and on no other row of the gallery', Object.keys(cards).length === served.replays.length && wronglyAi.length === 0, `rows: ${Object.keys(cards).length} of ${served.replays.length}; wrongly marked or unmarked: [${wronglyAi}]`);
    await shot(page, '23-simple-gallery-ai.png');

    await openSimple(page, base, `/demo/${AI_COPY}`, 180000);
    const ai = await readSimple(page);
    check('without a label of its own, the viewer names the program the replay header records (the bytes are the naive run’s and match the record), not the gallery’s claim', ai.phase === 'ready' && ai.badge === 'shield Matches the gallery record' && ai.playedBy === 'Played by: Naive program (hand-written, ignores safety)' && /conveyorbench-naive/.test(ai.playedByHint ?? ''), `${ai.badge}; ${ai.playedBy} (${ai.playedByHint})`);
    await openSimple(page, base, `/demo/${LABELLED_COPY}`, 180000);
    const labelled = await readSimple(page);
    check('a played_by label in the gallery is what the viewer shows for bytes that match the gallery record, with the replay’s controller name kept in the hover', labelled.phase === 'ready' && labelled.badge === 'shield Matches the gallery record' && labelled.playedBy === 'Played by: Our yardstick program' && labelled.playedByHint === "The program's name in the replay: conveyorbench-naive", `${labelled.badge}; ${labelled.playedBy} (${labelled.playedByHint})`);
    await openSimple(page, base, `/demo/${UNRECORDED_COPY}`, 180000);
    const unrecorded = await readSimple(page);
    check('a gallery entry without a record of its bytes vouches for nothing: neutral badge, the raw name marked as the file’s own word', unrecorded.phase === 'ready' && unrecorded.badge === 'info Self-consistent' && unrecorded.badgeNote === 'Gallery record unavailable: not checked against any record' && unrecorded.playedBy === 'Played by: conveyorbench-naive (as stated in the file)' && unrecorded.playedByHint === SELF_DECLARED_HINT, `${unrecorded.badge} / ${unrecorded.badgeNote}; ${unrecorded.playedBy} (${unrecorded.playedByHint})`);
    await openSimple(page, base, `/demo/${MISMATCHED_COPY}`, 180000);
    const mismatched = await readSimple(page);
    check('bytes that differ from the gallery record get a red warning with a crossed shield, and no label from the gallery', mismatched.phase === 'ready' && mismatched.badge === 'shield-off Does not match the gallery record' && mismatched.badgeState === 'record-mismatch' && /^Warning: this is not the file listed in this gallery\./.test(mismatched.badgeHint ?? '') && mismatched.playedBy === 'Played by: conveyorbench-naive (as stated in the file)', `${mismatched.badge} [${mismatched.badgeState}] (${mismatched.badgeHint}); ${mismatched.playedBy}`);
    await shot(page, '24-simple-record-mismatch.png');
  } finally {
    writeFileSync(indexFile, original);
  }
}

async function openFileButton({ page, base, root, check }) {
  await page.goto(`${base}/?replay=/demo/${NOMINAL}`);
  await page.locator('[data-testid=viewer][data-ui=simple][data-phase=ready]').waitFor({ timeout: 180000 });
  // Pin "Shift starts" at tick 0; the crashed file below also stands at tick 0, and must not inherit the pin.
  await page.locator('[data-testid=key-moment][data-kind=start]').click();
  await page.waitForTimeout(200);
  const pinnedStart = await readSimple(page);
  const [chooser] = await Promise.all([page.waitForEvent('filechooser', { timeout: 10000 }), page.locator('[data-testid=simple-topbar] [data-testid=open-replay-file]').click()]);
  const accept = await chooser.element().getAttribute('accept');
  await chooser.setFiles(path.join(root, 'test-fixtures', CRASHED));
  await page.waitForFunction((name) => document.querySelector('[data-testid=simple-local-file]')?.textContent === name && document.querySelector('[data-testid=viewer]')?.dataset.phase === 'ready', CRASHED, { timeout: 90000 });
  await page.waitForTimeout(300);
  const s = await readSimple(page);
  const url = new URL(page.url());
  check('a pin made on the previous run ("Shift starts" at 0:00) is dropped when another file opens at the same tick', pinnedStart.caption.pinned === 'true' && /^The shift starts/.test(pinnedStart.caption.text ?? '') && s.tick === 0 && s.caption.pinned === 'false' && /^The run stopped early/.test(s.caption.text ?? '') && !s.activeRows.includes('start@0'), `before: ${pinnedStart.caption.pinned} "${pinnedStart.caption.text}"; after: tick ${s.tick}, pinned ${s.caption.pinned}, "${s.caption.text}", active ${s.activeRows}`);
  check('"Open file" on the simple screen opens the system chooser (one .gz/.jsonl file) and a crashed run reads as one', !chooser.isMultiple() && accept === '.gz,.jsonl' && s.localFile === CRASHED && s.title === 'Normal day 1' && s.pill === 'cross 1 of 6 goals met' && s.caption.text === 'The run stopped early at 0:01: the program crashed. 1 of 6 goals met.' && s.moments.some((m) => /Run stops early: the program crashed/.test(m.label)) && s.badge === 'info Self-consistent' && s.badgeNote === 'Local file: not checked against any record' && s.playedBy === `Played by: ${CRASHED_CONTROLLER} (as stated in the file)` && s.playedByHint === SELF_DECLARED_HINT && url.search === '', `${s.title}; ${s.pill}; ${s.caption.text}; badge ${s.badge}; address ${url.pathname}${url.search || ' (no query)'}`);
}

/** A link with a selection at a recorded tick: the simple screen labels the selected belt in plain words. */
async function selectionLabel({ page, base, check, results }) {
  await page.goto(`${base}/?replay=/demo/${NAIVE}&t=1377&sel=seg:SMain0`);
  await page.locator('[data-testid=viewer][data-ui=simple][data-phase=ready]').waitFor({ timeout: 180000 });
  await page.waitForFunction(() => document.querySelector('canvas')?.dataset.cameraSettled === 'true', null, { timeout: 60000 }).catch(() => undefined);
  await page.waitForTimeout(800);
  const seen = await page.evaluate(() => ({
    selection: document.querySelector('[data-testid=viewer]')?.dataset.selection,
    tick: document.querySelector('[data-testid=simple-player]')?.dataset.tick,
    labels: [...document.querySelectorAll('.plant-label')].filter((n) => getComputedStyle(n).display !== 'none').map((n) => n.textContent),
    caption: document.querySelector('[data-testid=caption-text]')?.textContent,
    key: document.querySelector('.scene-key-simple summary')?.textContent?.trim() ?? null,
    keyOpen: document.querySelector('.scene-key-simple')?.open ?? null,
  }));
  results.simpleView.selectionLabel = seen;
  check('a link with sel=seg:SMain0 at tick 1377 shows the selected belt’s plain label in simple view, no code label, and the caption of its breakdown', seen.selection === 'seg:SMain0' && seen.tick === '1377' && seen.labels.some((t) => /^Belt SMain0\b/.test(t)) && seen.labels.every((t) => !/\[(FAULT|STOP|LOCK)\]|SMain0 \//.test(t)) && /^Belt SMain0 has broken down/.test(seen.caption ?? ''), JSON.stringify(seen));
  check('the simple picture key is offered, collapsed, as "What do the colours mean?"', seen.key === 'What do the colours mean?' && seen.keyOpen === false, `${seen.key} (open: ${seen.keyOpen})`);
  await page.locator('.scene-key-simple summary').click();
  await page.waitForTimeout(200);
  const opened = await page.evaluate(() => {
    const key = document.querySelector('.scene-key-simple');
    const box = key.getBoundingClientRect();
    const view = document.querySelector('.s-view').getBoundingClientRect();
    return { open: key.open, entries: [...key.querySelectorAll('[data-legend]')].map((n) => n.textContent.trim()), inside: box.left >= view.left && box.right <= view.right + 1 && box.top >= view.top && box.bottom <= view.bottom + 1 };
  });
  check('the key opens inside the view with the plain entries', opened.open === true && opened.inside && opened.entries.length >= 7 && opened.entries.some((e) => /Hazardous/.test(e)) && opened.entries.some((e) => /Late/.test(e)), JSON.stringify(opened));
}

/** Run one section; an exception becomes a failed check instead of hiding the sections after it. */
async function section(check, name, fn) {
  try {
    await fn();
  } catch (error) {
    check(`simple view: ${name} ran to completion`, false, String(error && error.message ? error.message : error).split('\n')[0]);
  }
}

export async function checkSimpleView(ctx) {
  const { root, results, check } = ctx;
  const pinned = JSON.parse(readFileSync(path.join(root, 'test-fixtures/scorer-results.json'), 'utf8'));
  results.simpleView = {};
  await section(check, 'the naive run', () => naiveRun(ctx, pinned));
  await section(check, 'phone width', () => phoneWidth(ctx));
  await section(check, 'a clean run', () => cleanRun(ctx, pinned));
  await section(check, 'the gallery’s AI entry', () => galleryAi(ctx));
  await section(check, 'the Open file button', () => openFileButton(ctx));
  await section(check, 'a selection label and the picture key', () => selectionLabel(ctx));
}
