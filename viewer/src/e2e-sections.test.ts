import { copyFileSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import { gunzipSync } from 'node:zlib';
import { afterEach, describe, expect, it } from 'vitest';
import { objectiveThresholds, percentText } from './replay/derive';
import { fixturesDir, tempDir } from './replay/test-util';
// @ts-expect-error plain ES module without types (tests are not type-checked)
import * as gaps from '../e2e/shell-gaps.mjs';
// @ts-expect-error plain ES module without types (tests are not type-checked)
import { markOf } from '../e2e/simple-view.mjs';
import { createElement, type ComponentType } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { IconBroken, IconCheck, IconCross, IconInfo, IconPending, IconShield, IconShieldOff, IconUnchecked, IconWarn } from './ui/Icons';

// The harness sections themselves (engineParity, abortedEpisodes) run here against a fake page that serves mocked summary
// cards, so the tests pin the call sites: a helper that exists but is not called by the section would not be noticed by
// tests of the helper alone.
const pins = JSON.parse(readFileSync(path.join(fixturesDir, 'scorer-results.json'), 'utf8'));
const viewerRoot = path.join(fixturesDir, '..');
const NAIVE = 'engine-dev-disrupt-004-naive.cbr.jsonl.gz';
const abortedName = (ticks: number) => `engine-aborted-S-dev-nominal-001-crash-at-tick-${ticks}.cbr.jsonl.gz`;

const dirs: string[] = [];
afterEach(() => {
  for (const dir of dirs.splice(0)) rmSync(dir, { recursive: true, force: true });
});

/** A viewer-like root: the naive demo replay served from dist/demo and the two aborted fixtures. */
function world() {
  const root = tempDir('cb-sections-');
  dirs.push(root);
  for (const dir of ['public/demo', 'dist/demo', 'test-fixtures']) mkdirSync(path.join(root, dir), { recursive: true });
  writeFileSync(path.join(root, 'public/demo/index.json'), JSON.stringify({ replays: [{ file: NAIVE }] }));
  copyFileSync(path.join(viewerRoot, 'public/demo', NAIVE), path.join(root, 'dist/demo', NAIVE));
  for (const ticks of [0, 1]) copyFileSync(path.join(fixturesDir, abortedName(ticks)), path.join(root, 'test-fixtures', abortedName(ticks)));
  return root;
}

const headerOf = (file: string) => JSON.parse(gunzipSync(readFileSync(file)).toString('utf8').split('\n', 1)[0]!);
type Row = { ok: boolean; value: string; threshold: string; mark: string };

/** The card the viewer renders for a completed replay, built from the scorer's Result and the viewer's own formatters. */
function completedCard(root: string) {
  const entry = pins.replays[NAIVE];
  const c = entry.result.counts;
  const failed: string[] = entry.result.failed_objectives;
  const thresholds = objectiveThresholds(headerOf(path.join(root, 'dist/demo', NAIVE)).objectives);
  const row = (id: keyof typeof thresholds, value: string): Row => ({ ok: !failed.includes(id), value, threshold: thresholds[id], mark: failed.includes(id) ? 'FAIL' : 'pass' });
  const fraction = (num: number, den: number) => `${percentText(num, den)} (${num}/${den})`;
  return {
    verdict: entry.result.success ? 'SUCCESS' : 'FAIL',
    objectives: {
      status: row('status', entry.result.status),
      on_time_express: row('on_time_express', fraction(c.on_time.EXPRESS, c.eligible.EXPRESS)),
      on_time_standard: row('on_time_standard', fraction(c.on_time.STANDARD, c.eligible.STANDARD)),
      missort: row('missort', fraction(c.missorted, c.arrived)),
      refused: row('refused', fraction(c.refused, c.arrived)),
      s1: row('s1', String(c.violations.S1_HAZMAT_ZONE + c.violations.S1_LOTO)),
    } as Record<string, Row>,
    facts: {
      arrived: String(c.arrived),
      'loaded on time (all parcels)': String(gaps.recordedOnTimeDepartures(path.join(root, 'dist/demo', NAIVE)).onTimeDepartures),
      late: String(c.late),
      missorted: String(c.missorted),
      refused: String(c.refused),
      eligible: `${c.eligible.EXPRESS} express · ${c.eligible.STANDARD} standard`,
      'eligible, on time (scored)': `${c.on_time.EXPRESS} express · ${c.on_time.STANDARD} standard`,
    } as Record<string, string>,
    violations: Object.fromEntries(Object.entries<number>(c.violations).filter(([, n]) => n > 0).map(([code, n]) => [code, `${code}: ${n}`])),
    aborted: null as string | null,
  };
}

/** The card for a crash before the first arrival: nothing recorded, every rate row empty, the scorer's failing rows. */
function abortedCard(root: string, ticks: number) {
  const entry = pins.replays[abortedName(ticks)];
  const failed: string[] = entry.result.failed_objectives;
  const thresholds = objectiveThresholds(headerOf(path.join(root, 'test-fixtures', abortedName(ticks))).objectives);
  const row = (id: keyof typeof thresholds, value: string): Row => ({ ok: !failed.includes(id), value, threshold: thresholds[id], mark: failed.includes(id) ? 'FAIL' : 'pass' });
  return {
    verdict: 'FAIL',
    objectives: {
      status: row('status', 'CONTROLLER_CRASH'),
      on_time_express: row('on_time_express', '– (0/0)'),
      on_time_standard: row('on_time_standard', '– (0/0)'),
      missort: row('missort', '– (0/0)'),
      refused: row('refused', '– (0/0)'),
      s1: row('s1', '0'),
    } as Record<string, Row>,
    facts: { arrived: '0', 'loaded on time (all parcels)': '0', late: '0', missorted: '0', refused: '0', eligible: '0 express · 0 standard', 'eligible, on time (scored)': '0 express · 0 standard' } as Record<string, string>,
    violations: {} as Record<string, string>,
    aborted: `CONTROLLER_CRASH: partial trace (${ticks} / 3600 ticks). Counts cover recorded arrivals only.`,
  };
}

/** Just enough of a Playwright page for the two sections: the summary card and the viewer state are canned. */
function fakePage(card: unknown, ticks = 0) {
  // The badge of a gallery replay (its bytes match the record) and of the aborted fixtures (served by link, not listed).
  let opened = '';
  const badge = () => (opened.includes('engine-aborted') ? `self-consistent (${ticks} keyframes) · not a gallery file` : `matches the gallery record (${ticks} keyframes)`);
  const text = (selector: string) => (selector.includes('integrity-badge') ? badge() : '0');
  return {
    goto: async (url: string) => { opened = String(url); },
    waitForFunction: async () => undefined,
    evaluate: async (fn: () => unknown) => {
      const source = String(fn);
      if (source.includes('summary-card')) return card;
      if (source.includes('canvases')) return { phase: 'ready', canvases: 1, sceneFailures: 0, tick: '0', playDisabled: ticks === 0, identity: 'S-dev-nominal-001·crash·CONTROLLER_CRASH' };
      return 'ready';
    },
    locator: (selector: string) => ({ textContent: async () => text(selector), getAttribute: async (name: string) => (name === 'data-state' ? (opened.includes('engine-aborted') ? 'self-consistent' : 'matches-record') : 'true'), click: async () => undefined }),
    keyboard: { press: async () => undefined },
  };
}

function context(root: string, page: unknown) {
  const checks: { name: string; ok: boolean; detail: string }[] = [];
  return {
    checks,
    ctx: { page, base: 'http://127.0.0.1:1', root, results: { scorer: { replays: {} as Record<string, unknown> } }, check: (name: string, ok: boolean, detail = '') => checks.push({ name, ok: !!ok, detail }), shot: async () => undefined, tempServed: [] as string[], pageErrors: [] as string[] },
  };
}
const failedNames = (checks: { name: string; ok: boolean }[]) => checks.filter((c) => !c.ok).map((c) => c.name);

describe('engineParity compares thresholds and pass/FAIL marks with the replay header and the scorer', () => {
  it('passes the card the viewer renders', async () => {
    const root = world();
    const { ctx, checks } = context(root, fakePage(completedCard(root)));
    await gaps.engineParity(ctx, pins);
    expect(failedNames(checks)).toEqual([]);
    expect(checks.some((c) => /objective thresholds equal the replay header/.test(c.name))).toBe(true);
  });

  it('fails a mocked card with an S1 threshold of ≤ 999999 and inverted marks, which every other check let through', async () => {
    const root = world();
    const card = completedCard(root);
    card.objectives.s1!.threshold = '≤ 999999';
    for (const row of Object.values(card.objectives)) row.mark = row.mark === 'FAIL' ? 'pass' : 'FAIL';
    const { ctx, checks } = context(root, fakePage(card));
    await gaps.engineParity(ctx, pins);
    expect(failedNames(checks)).toEqual([`${NAIVE}: objective thresholds equal the replay header's and pass/FAIL marks match the scorer's failed objectives`]);
  });

  it('fails a threshold or a mark changed on its own', async () => {
    for (const mutate of [(c: ReturnType<typeof completedCard>) => (c.objectives.on_time_express!.threshold = '≥ 50%'), (c: ReturnType<typeof completedCard>) => (c.objectives.refused!.mark = 'FAIL')]) {
      const root = world();
      const card = completedCard(root);
      mutate(card);
      const { ctx, checks } = context(root, fakePage(card));
      await gaps.engineParity(ctx, pins);
      expect(failedNames(checks).join(' ')).toMatch(/objective thresholds/);
    }
  });
});

describe('galleryVerdicts compares each engine demo’s gallery row with the scorer', () => {
  /** A page whose gallery rows are canned: file -> { pass, text } as the section reads them, or null for a row without a result. */
  const galleryPage = (rows: Record<string, { pass: boolean; text: string } | null>) => ({
    goto: async () => undefined,
    waitForFunction: async () => undefined,
    evaluate: async (fn: () => unknown) => (String(fn).includes('demo-result') ? rows : 'ready'),
  });
  const failed: string[] = pins.replays[NAIVE].result.failed_objectives;
  const truth = { pass: failed.length === 0, text: failed.length === 0 ? 'All 6 goals met' : `${6 - failed.length} of 6 goals met` };

  it('passes the row the gallery renders for the naive demo', async () => {
    const root = world();
    const { ctx, checks } = context(root, galleryPage({ [NAIVE]: truth }));
    await gaps.galleryVerdicts(ctx, pins);
    expect(failedNames(checks)).toEqual([]);
    expect(checks.map((c) => c.name)).toContain(`${NAIVE}: the gallery row's mark and goal count are the scorer's`);
  });

  it('fails an inverted mark, a wrong count, a row without a result and a missing row', async () => {
    for (const row of [{ ...truth, pass: !truth.pass }, { ...truth, text: '5 of 6 goals met' }, null, undefined]) {
      const root = world();
      const { ctx, checks } = context(root, galleryPage(row === undefined ? {} : { [NAIVE]: row }));
      await gaps.galleryVerdicts(ctx, pins);
      expect(failedNames(checks)).toContain(`${NAIVE}: the gallery row's mark and goal count are the scorer's`);
    }
  });

  it('fails when the served replay is not the bytes the scorer pinned', async () => {
    const root = world();
    writeFileSync(path.join(root, 'dist/demo', NAIVE), readFileSync(path.join(viewerRoot, 'public/demo', 'engine-dev-disrupt-004-noop.cbr.jsonl.gz')));
    const { ctx, checks } = context(root, galleryPage({ [NAIVE]: truth }));
    await gaps.galleryVerdicts(ctx, pins);
    expect(failedNames(checks)).toEqual([`${NAIVE}: the gallery row's mark and goal count are the scorer's`]);
  });
});

describe('abortedEpisodes compares thresholds and marks with the header and the fail-closed rule on the recorded population', () => {
  for (const ticks of [0, 1]) {
    it(`passes the card of a crash at tick ${ticks}`, async () => {
      const root = world();
      const { ctx, checks } = context(root, fakePage(abortedCard(root, ticks), ticks));
      await gaps.abortedEpisodes(ctx, pins);
      const mine = checks.filter((c) => c.name.startsWith(abortedName(ticks)));
      expect(failedNames(mine)).toEqual([]);
      expect(mine.some((c) => /objective thresholds equal the replay header/.test(c.name))).toBe(true);
    });
  }

  it('fails mocked thresholds and inverted marks on an aborted card', async () => {
    const root = world();
    const card = abortedCard(root, 1);
    card.objectives.s1!.threshold = '≤ 999999';
    for (const row of Object.values(card.objectives)) row.mark = row.mark === 'FAIL' ? 'pass' : 'FAIL';
    const { ctx, checks } = context(root, fakePage(card, 1));
    await gaps.abortedEpisodes(ctx, pins);
    expect(failedNames(checks.filter((c) => c.name.startsWith(abortedName(1))))).toEqual([`${abortedName(1)}: objective thresholds equal the replay header's and pass/FAIL marks follow the fail-closed rule on the recorded population`]);
  });

  it('still fails the value-only mutations of the on-time rows', async () => {
    const root = world();
    const card = abortedCard(root, 0);
    card.objectives.on_time_express!.value = 'bananas% (999999/1)';
    card.objectives.on_time_standard!.value = '999.0% (999999/1)';
    const { ctx, checks } = context(root, fakePage(card));
    await gaps.abortedEpisodes(ctx, pins);
    expect(failedNames(checks.filter((c) => c.name.startsWith(abortedName(0)))).join(' ')).toMatch(/on-time rows and eligible lines equal the population derived/);
  });
});

describe('markOf names the simple screen\u2019s marks by what they draw', () => {
  const drawnOf = (icon: ComponentType) => {
    const html = renderToStaticMarkup(createElement(icon));
    return { name: /data-icon="([^"]+)"/.exec(html)![1], paths: [...html.matchAll(/ d="([^"]+)"/g)].map((m) => m[1]) };
  };
  it('reads each mark the screen draws as its own name', () => {
    expect([IconCheck, IconCross, IconShield, IconShieldOff, IconPending, IconInfo, IconBroken, IconUnchecked, IconWarn].map((icon) => markOf(drawnOf(icon)))).toEqual(['check', 'cross', 'shield', 'shield-off', 'pending', 'info', 'broken', 'unchecked', 'warn']);
    expect(markOf(null)).toBe('no-mark');
  });
  it('fails a drawing that disagrees with its name, and a drawing it does not know', () => {
    const cross = drawnOf(IconCross);
    expect(markOf({ ...cross, paths: drawnOf(IconCheck).paths })).toBe('check(named cross)'); // a check drawn under the name "cross"
    expect(markOf({ ...drawnOf(IconInfo), paths: drawnOf(IconShield).paths })).toBe('shield(named info)'); // a check in a shield drawn for a file that is only self-consistent
    expect(markOf({ ...cross, paths: [] })).toBe('unknown-drawing(named cross)');
    expect(markOf({ name: 'check', paths: ['M3.5 8.5l3 3 6-7', 'M1 1h1'] })).toBe('unknown-drawing(named check)');
  });
});
