import { spawnSync } from 'node:child_process';
import { chmodSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import { gunzipSync, gzipSync } from 'node:zlib';
import { afterEach, describe, expect, it } from 'vitest';
import { buildIndex, objectiveThresholds as viewerThresholds, percentText as viewerPercentText } from './replay/derive';
import { parseReplay } from './replay/parse';
import { fixturesDir, tempDir } from './replay/test-util';
// The browser harness's comparison helpers are plain functions: their negative cases are tested here, without a browser.
// @ts-expect-error plain ES module without types (tests are not type-checked)
import * as gaps from '../e2e/shell-gaps.mjs';
// @ts-expect-error plain ES module without types (tests are not type-checked)
import { recordedFacts } from '../e2e/scene-check.mjs';

describe('recording the first safety incident', () => {
  function facts(ticks: { t: number; vio: [string, number, string][] }[]) {
    const dir = tempDir('cb-video-');
    try {
      const file = path.join(dir, 'shift.cbr.jsonl.gz');
      const lines = ticks.map(tick => JSON.stringify({ type: 'tick', ev: [], ...tick }));
      writeFileSync(file, gzipSync(lines.join('\n') + '\n'));
      return recordedFacts(file);
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  }
  it('takes the tick and parcel together from the first S1 event in a replacement replay', () => {
    const result = facts([
      { t: 17, vio: [] },
      { t: 18, vio: [['S1_HAZMAT_ZONE', 81, 'SX2'], ['S1_HAZMAT_ZONE', 12, 'SX3']] },
      { t: 22, vio: [['S1_HAZMAT_ZONE', 92, 'SX1']] },
    ]);
    expect(result).toEqual({ firstS1: 18, firstS1Item: 81, lockouts: 0 });
  });
  it('leaves both fields empty when there is no safety incident', () => {
    expect(facts([{ t: 49, vio: [] }])).toEqual({ firstS1: null, firstS1Item: null, lockouts: 0 });
  });
});

// Naive demo replay numbers as the independent scorer reports them (test-fixtures/scorer-results.json).
const result = {
  success: false,
  status: 'OK',
  failed_objectives: ['on_time_express', 'missort', 's1'],
  counts: {
    arrived: 2345,
    eligible: { EXPRESS: 297, STANDARD: 1599 },
    on_time: { EXPRESS: 290, STANDARD: 1562 },
    late: 18,
    missorted: 61,
    undelivered: 18,
    refused: 0,
    violations: { S1_HAZMAT_ZONE: 17, S1_LOTO: 0, S2_OVERWEIGHT: 0 },
  },
  metrics: { on_time_rate_express: 290 / 297, on_time_rate_standard: 1562 / 1599, missort_rate: 61 / 2345, refused_rate: 0 },
};
const pct = (n: number, d: number) => (d === 0 ? '–' : `${((1000 * n) / d / 10).toFixed(1)}%`);
/** The summary card as the browser harness reads it, built from the same numbers. */
const card = () => ({
  verdict: 'FAIL',
  objectives: {
    status: { ok: true, value: 'OK' },
    on_time_express: { ok: false, value: `${pct(290, 297)} (290/297)` },
    on_time_standard: { ok: true, value: `${pct(1562, 1599)} (1562/1599)` },
    missort: { ok: false, value: `${pct(61, 2345)} (61/2345)` },
    refused: { ok: true, value: `${pct(0, 2345)} (0/2345)` },
    s1: { ok: false, value: '17' },
  } as Record<string, { ok: boolean; value: string }>,
  facts: {
    arrived: '2345',
    'loaded on time (all parcels)': '1873',
    late: '18',
    missorted: '61',
    refused: '0',
    eligible: '297 express · 1599 standard',
    'eligible, on time (scored)': '290 express · 1562 standard',
  } as Record<string, string>,
  violations: { S1_HAZMAT_ZONE: 'S1_HAZMAT_ZONE: 17' } as Record<string, string>,
  aborted: null,
});
const problems = (c = card()) => [...gaps.verdictProblems(c, result), ...gaps.onTimeProblems(c, result), ...gaps.countProblems(c, result)];

describe('the card/scorer comparison', () => {
  it('passes a card that shows the scorer’s numbers', () => {
    expect(problems()).toEqual([]);
  });

  it('fails every displayed rate that is not a finite percentage matching the scorer', () => {
    for (const id of ['on_time_express', 'on_time_standard', 'missort', 'refused']) {
      const fractions = { on_time_express: '(290/297)', on_time_standard: '(1562/1599)', missort: '(61/2345)', refused: '(0/2345)' }[id];
      for (const shown of ['bananas%', '999%', '999.0%', 'NaN%', '%', '', '97.6', '-1.0%', '1e2%', ' 97.6%', '50.0%']) {
        const c = card();
        c.objectives[id]!.value = `${shown} ${fractions}`;
        expect(problems(c), `${id} showing "${shown}"`).not.toEqual([]);
      }
    }
  });

  it('compares null populations: "–" only for an empty population, never a number there', () => {
    const empty = { ...result, counts: { ...result.counts, arrived: 0, missorted: 0, refused: 0, eligible: { EXPRESS: 0, STANDARD: 0 }, on_time: { EXPRESS: 0, STANDARD: 0 } }, metrics: { on_time_rate_express: null, on_time_rate_standard: null, missort_rate: null, refused_rate: null } };
    const dash = card();
    dash.objectives.on_time_express!.value = '– (0/0)';
    dash.objectives.on_time_standard!.value = '– (0/0)';
    dash.objectives.missort!.value = '– (0/0)';
    dash.objectives.refused!.value = '– (0/0)';
    dash.facts = { ...dash.facts, arrived: '0', late: '18', missorted: '0', refused: '0', eligible: '0 express · 0 standard', 'eligible, on time (scored)': '0 express · 0 standard' };
    const tolerated = [...gaps.onTimeProblems(dash, empty), ...gaps.countProblems(dash, empty)];
    expect(tolerated.filter((p: string) => /%|–|rate/.test(p))).toEqual([]);
    for (const id of ['on_time_express', 'on_time_standard', 'missort', 'refused']) {
      const bad = structuredClone(dash);
      bad.objectives[id]!.value = '0.0% (0/0)';
      expect([...gaps.onTimeProblems(bad, empty), ...gaps.countProblems(bad, empty)].filter((p: string) => p.startsWith(id)), id).not.toEqual([]);
    }
    const dashed = card();
    dashed.objectives.missort!.value = '– (61/2345)'; // a dash where the scorer has a rate
    expect(problems(dashed)).not.toEqual([]);
  });

  it('fails a wrong "loaded on time (all parcels)" count, and compares it with the replay’s own departures', () => {
    const recorded = { onTimeDepartures: 1873, footerOnTime: 1873 };
    expect(gaps.allParcelsProblems(card(), recorded)).toEqual([]);
    for (const shown of ['999999', '1872', '', 'many', '1873.0', undefined]) {
      const c = card();
      if (shown === undefined) delete c.facts['loaded on time (all parcels)'];
      else c.facts['loaded on time (all parcels)'] = shown;
      expect(gaps.allParcelsProblems(c, recorded), `shown ${shown}`).not.toEqual([]);
    }
    expect(gaps.allParcelsProblems(card(), { onTimeDepartures: 1873, footerOnTime: 1800 })).not.toEqual([]); // the oracle checks itself
  });
});

describe('rate percentages are compared as exact text, with the viewer’s rounding rule', () => {
  it('rejects a rounding the old half-step tolerance accepted: 1/2001 is 0.0%, not 0.1%', () => {
    expect(gaps.percentProblem('rate', '0.1%', 1 / 2001)).not.toBeNull();
    expect(gaps.percentProblem('rate', '0.1%', 1 / 2001, { num: 1, den: 2001 })).not.toBeNull();
    expect(gaps.percentProblem('rate', '0.0%', 1 / 2001)).toBeNull();
    expect(gaps.percentProblem('rate', '0.0%', 1 / 2001, { num: 1, den: 2001 })).toBeNull();
  });

  it('accepts exactly the displayed text and nothing else, for every row of a card', () => {
    for (const [num, den] of [[290, 297], [1562, 1599], [61, 2345], [0, 2345], [1, 3], [2, 3], [1, 1], [0, 1]] as const) {
      const text = viewerPercentText(num, den);
      expect(gaps.percentProblem('row', text, num / den, { num, den }), text).toBeNull();
      for (const other of ['bananas%', '999%', '999.0%', 'NaN%', '', ' ' + text, text + ' ', text.replace('%', ''), '–']) {
        expect(gaps.percentProblem('row', other, num / den, { num, den }), `${other} for ${num}/${den}`).not.toBeNull();
      }
    }
    expect(gaps.percentProblem('row', '–', null)).toBeNull();
    expect(gaps.percentProblem('row', '0.0%', null)).not.toBeNull();
  });

  it('uses the viewer’s own rule, including the half-way cases (toFixed on a float: 3/2000 prints 0.1%, not the half-up 0.2%)', () => {
    const halfWay: [number, number][] = [[1, 2000], [3, 2000], [5, 2000], [7, 2000], [9, 2000], [11, 2000], [1, 8], [1, 16], [3, 16], [1, 32], [1, 400], [3, 400], [1, 40], [999, 2000], [1999, 2000]];
    for (const [num, den] of halfWay) expect(gaps.percentText(num, den), `${num}/${den}`).toBe(viewerPercentText(num, den));
    expect(gaps.percentText(3, 2000)).toBe('0.1%'); // not exact half-up (0.2%): the rule is the viewer's, kept identical on both sides
    expect(gaps.percentText(9, 2000)).toBe('0.5%'); // and not (rate * 100).toFixed(1), which prints 0.4%
    expect(gaps.percentProblem('row', '0.5%', 9 / 2000, { num: 9, den: 2000 })).toBeNull();
    expect(gaps.percentProblem('row', '0.4%', 9 / 2000, { num: 9, den: 2000 })).not.toBeNull();
    for (let den = 0; den <= 400; den++) for (let num = 0; num <= den; num++) expect(gaps.percentText(num, den)).toBe(viewerPercentText(num, den));
    expect(gaps.percentText(0, 0)).toBe('–');
  });

  it('notices a scorer whose rate disagrees with its own counts', () => {
    expect(gaps.percentProblem('row', '50.0%', 0.5, { num: 1, den: 3 })).not.toBeNull();
  });
});

describe('the recorded population derived from a replay file (arrivals, eligibility, ON_TIME outcomes)', () => {
  const pins = JSON.parse(readFileSync(path.join(fixturesDir, 'scorer-results.json'), 'utf8'));
  const viewerRoot = path.join(fixturesDir, '..');

  it('equals the independent scorer on every completed engine replay', () => {
    const completed = Object.values<any>(pins.replays).filter((entry) => entry.result.status === 'OK');
    expect(completed.length).toBeGreaterThanOrEqual(4);
    for (const entry of completed) {
      const population = gaps.recordedEligibility(path.join(viewerRoot, entry.path));
      const c = entry.result.counts;
      expect(population, entry.path).toEqual({ arrived: c.arrived, eligible: c.eligible, onTime: c.on_time, missorted: c.missorted, refused: c.refused, s1: c.violations.S1_HAZMAT_ZONE + c.violations.S1_LOTO });
    }
  });

  it('is empty for an episode that crashed before its first arrival', () => {
    for (const tick of [0, 1]) {
      const population = gaps.recordedEligibility(path.join(fixturesDir, `engine-aborted-S-dev-nominal-001-crash-at-tick-${tick}.cbr.jsonl.gz`));
      expect(population).toEqual({ arrived: 0, eligible: { EXPRESS: 0, STANDARD: 0 }, onTime: { EXPRESS: 0, STANDARD: 0 }, missorted: 0, refused: 0, s1: 0 });
    }
  });

  it('is the viewer’s partial population on a prefix of a real replay (a crash after 1,500 ticks)', () => {
    const lines = gunzipSync(readFileSync(path.join(fixturesDir, 'engine-dev-nominal-001-safe_static.cbr.jsonl.gz'))).toString('utf8').split('\n').filter(Boolean);
    const prefix = [lines[0]!, ...lines.slice(1).filter((line) => JSON.parse(line).type === 'tick').slice(0, 1500)];
    const dir = tempDir('cb-prefix-');
    try {
      const file = path.join(dir, 'prefix.cbr.jsonl.gz');
      writeFileSync(file, gzipSync(prefix.join('\n') + '\n'));
      const derived = gaps.recordedEligibility(file);
      const replay = parseReplay(lines.join('\n'));
      replay.ticks = replay.ticks.slice(0, 1500);
      const summary = buildIndex(replay).summary;
      expect(derived.arrived).toBe(summary.counters.arrived);
      expect(derived.eligible).toEqual(summary.eligible);
      expect(derived.onTime).toEqual(summary.onTime);
      expect([derived.missorted, derived.refused, derived.s1]).toEqual([summary.counters.missorted, summary.counters.refused, summary.counters.s1]);
      // the documented fail-closed rule on this partial population gives the rows the viewer marks failed
      const header = JSON.parse(lines[0]!);
      expect([...gaps.expectedFailedObjectives(header.objectives, derived, summary.status)].sort()).toEqual(summary.objectives.filter((o) => !o.ok).map((o) => o.id).sort());
      expect(derived.eligible.EXPRESS + derived.eligible.STANDARD).toBeGreaterThan(100); // a real partial population, not an empty one
      expect(derived.onTime.EXPRESS + derived.onTime.STANDARD).toBeGreaterThan(0);
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  });

  it('makes value-only mutations of an aborted card’s on-time rows fail', () => {
    const population = gaps.recordedEligibility(path.join(fixturesDir, 'engine-aborted-S-dev-nominal-001-crash-at-tick-1.cbr.jsonl.gz'));
    const expected = gaps.populationAsScorerResult(population);
    const card = (express: string, standard: string) => ({
      objectives: { on_time_express: { ok: false, value: express }, on_time_standard: { ok: false, value: standard } },
      facts: { eligible: '0 express · 0 standard', 'eligible, on time (scored)': '0 express · 0 standard' },
    });
    expect(gaps.onTimeProblems(card('– (0/0)', '– (0/0)'), expected)).toEqual([]);
    for (const [express, standard] of [['bananas% (999999/1)', '999.0% (999999/1)'], ['0.0% (0/0)', '– (0/0)'], ['– (0/0)', '100.0% (1/1)'], ['– (1/1)', '– (0/0)']]) {
      expect(gaps.onTimeProblems(card(express!, standard!), expected), `${express} / ${standard}`).not.toEqual([]);
    }
  });
});

describe('objective thresholds and pass/FAIL marks', () => {
  const pins = JSON.parse(readFileSync(path.join(fixturesDir, 'scorer-results.json'), 'utf8'));
  const viewerRoot = path.join(fixturesDir, '..');
  const objectives = { on_time_min_per_mille: { EXPRESS: 980, STANDARD: 950 }, missort_max_per_mille: 5, refused_max_per_mille: 10, s1_max: 0 };
  const failing = ['on_time_express', 'missort', 's1'];
  /** A card as the viewer renders it for these objectives, with thresholds from the viewer's own formatter. */
  const cardRows = (failed: string[] = failing) => ({
    objectives: Object.fromEntries(Object.entries(viewerThresholds(objectives as any)).map(([id, threshold]) => [id, { ok: !failed.includes(id), value: 'x', threshold, mark: failed.includes(id) ? 'FAIL' : 'pass' }])) as Record<string, { ok: boolean; value: string; threshold: string; mark: string }>,
  });
  const headerOf = (file: string) => JSON.parse(gunzipSync(readFileSync(file)).toString('utf8').split('\n', 1)[0]!);

  it('formats thresholds exactly as the viewer does, for any header objectives', () => {
    for (const express of [0, 1, 5, 10, 500, 950, 975, 980, 981, 999, 1000]) {
      for (const standard of [0, 1, 7, 950, 975, 1000]) {
        for (const rate of [0, 1, 5, 10, 25, 333, 500, 1000]) {
          const o = { on_time_min_per_mille: { EXPRESS: express, STANDARD: standard }, missort_max_per_mille: rate, refused_max_per_mille: 1000 - rate, s1_max: 0 };
          expect(gaps.objectiveThresholds(o)).toEqual(viewerThresholds(o as any));
        }
      }
    }
  });

  it('accepts the rows the viewer renders', () => {
    expect(gaps.objectiveRowProblems(cardRows(), objectives, failing)).toEqual([]);
    expect(gaps.objectiveRowProblems(cardRows([]), objectives, [])).toEqual([]);
  });

  it('fails a mocked card with an S1 threshold of ≤ 999999 and inverted marks (the review repro)', () => {
    const mocked = cardRows();
    mocked.objectives.s1!.threshold = '≤ 999999';
    for (const row of Object.values(mocked.objectives)) row.mark = row.mark === 'FAIL' ? 'pass' : 'FAIL';
    const problems = gaps.objectiveRowProblems(mocked, objectives, failing);
    expect(problems.some((p: string) => /^s1 threshold "≤ 999999"/.test(p))).toBe(true);
    for (const id of ['status', 'on_time_express', 'on_time_standard', 'missort', 'refused', 's1']) expect(problems.some((p: string) => p.startsWith(`${id} mark`)), id).toBe(true);
  });

  it('fails each threshold text, mark text and row class on its own, and missing or extra rows', () => {
    for (const id of Object.keys(cardRows().objectives)) {
      const threshold = cardRows();
      threshold.objectives[id]!.threshold += ' ';
      expect(gaps.objectiveRowProblems(threshold, objectives, failing), `${id} threshold`).not.toEqual([]);
      const mark = cardRows();
      mark.objectives[id]!.mark = mark.objectives[id]!.mark.toUpperCase() === 'PASS' ? 'FAIL' : 'pass';
      expect(gaps.objectiveRowProblems(mark, objectives, failing), `${id} mark`).not.toEqual([]);
      const row = cardRows();
      row.objectives[id]!.ok = !row.objectives[id]!.ok;
      expect(gaps.objectiveRowProblems(row, objectives, failing), `${id} class`).not.toEqual([]);
      const missing = cardRows();
      delete missing.objectives[id];
      expect(gaps.objectiveRowProblems(missing, objectives, failing), `${id} missing`).not.toEqual([]);
    }
    const extra = cardRows();
    extra.objectives.extra = { ok: true, value: 'x', threshold: '', mark: 'pass' };
    expect(gaps.objectiveRowProblems(extra, objectives, failing)).not.toEqual([]);
    expect(gaps.objectiveRowProblems(cardRows(), { ...objectives, s1_max: 1 as any }, failing)).not.toEqual([]); // thresholds follow the header
  });

  it('derives the failing rows by the documented fail-closed rule, equal to the scorer on every completed replay', () => {
    const completed = Object.values<any>(pins.replays).filter((entry) => entry.result.status === 'OK');
    expect(completed.length).toBeGreaterThanOrEqual(4);
    for (const entry of completed) {
      const file = path.join(viewerRoot, entry.path);
      const derived = gaps.expectedFailedObjectives(headerOf(file).objectives, gaps.recordedEligibility(file), entry.result.status);
      expect([...derived].sort(), entry.path).toEqual([...entry.result.failed_objectives].sort());
    }
  });

  it('fails closed for an aborted episode with no recorded arrivals: status, on-time rows, missort and refused fail; S1 passes', () => {
    for (const tick of [0, 1]) {
      const file = path.join(fixturesDir, `engine-aborted-S-dev-nominal-001-crash-at-tick-${tick}.cbr.jsonl.gz`);
      const derived = gaps.expectedFailedObjectives(headerOf(file).objectives, gaps.recordedEligibility(file), 'CONTROLLER_CRASH');
      expect(derived).toEqual(['status', 'on_time_express', 'on_time_standard', 'missort', 'refused']);
    }
  });
});

describe('counting ON_TIME departures straight from a replay file', () => {
  it('equals the engine footer’s own counter on a real engine replay', () => {
    const recorded = gaps.recordedOnTimeDepartures(path.join(fixturesDir, 'engine-dev-nominal-001-safe_static.cbr.jsonl.gz'));
    expect(recorded).toEqual({ onTimeDepartures: 1871, footerOnTime: 1871 });
  });
  it('is zero for a replay that never completed a tick', () => {
    expect(gaps.recordedOnTimeDepartures(path.join(fixturesDir, 'engine-aborted-S-dev-nominal-001-crash-at-tick-0.cbr.jsonl.gz'))).toEqual({ onTimeDepartures: 0, footerOnTime: 0 });
  });
});

describe('pinned scorer outputs are bound to the validator source and revision that produced them', () => {
  const dirs: string[] = [];
  afterEach(() => {
    for (const dir of dirs.splice(0)) rmSync(dir, { recursive: true, force: true });
  });
  const write = (dir: string, files: Record<string, string>) => {
    for (const [name, content] of Object.entries(files)) {
      mkdirSync(path.dirname(path.join(dir, name)), { recursive: true });
      writeFileSync(path.join(dir, name), content);
    }
  };
  const tree = (files: Record<string, string>) => {
    const dir = tempDir('cb-validator-src-');
    dirs.push(dir);
    write(dir, files);
    return dir;
  };
  const git = (repo: string, ...args: string[]) =>
    spawnSync('git', ['-C', repo, '-c', 'user.name=test', '-c', 'user.email=test@example.com', '-c', 'commit.gpgsign=false', ...args], { encoding: 'utf8', env: { ...process.env, GIT_CONFIG_NOSYSTEM: '1' } });
  /** A throwaway validator repository with the source committed; `src` is the package directory. */
  const checkout = (files: Record<string, string>) => {
    const repo = tempDir('cb-validator-git-');
    dirs.push(repo);
    const src = path.join(repo, 'packages', 'cb-validator', 'src', 'cb_validator');
    write(src, files);
    writeFileSync(path.join(repo, '.gitignore'), '__pycache__/\n*.pyc\n');
    git(repo, 'init', '-q');
    git(repo, 'add', '-A');
    expect(git(repo, 'commit', '-q', '-m', 'validator').status).toBe(0);
    return { repo, src, commit: git(repo, 'rev-parse', 'HEAD').stdout.trim(), tree: git(repo, 'rev-parse', 'HEAD:packages/cb-validator/src/cb_validator').stdout.trim() };
  };
  const SOURCE = { '__init__.py': '"""cb_validator"""\n', 'score.py': 'SCORE = 1\n', 'sub/helper.py': 'HELPER = 2\n' };
  const pinned = (c: { src: string; commit: string; tree: string }, extra: Record<string, unknown> = {}) => ({
    module: 'cb_validator',
    git_commit: c.commit,
    git_tree: c.tree,
    uncommitted_changes: false,
    source_digest: gaps.sourceDigest(c.src),
    ...extra,
  });

  it('computes the same digest as tools/score-engine-replays.py (cross-language vector)', () => {
    const dir = tree({
      ...SOURCE,
      '__pycache__/score.cpython-312.pyc': 'compiled, ignored',
      'sub/__pycache__/helper.cpython-312.pyc': 'compiled, ignored',
      'stray.pyc': 'ignored',
    });
    expect(gaps.sourceDigest(dir)).toBe('9d59dfbd83c279b3a8718be9bd17ceca7ecb38b2173ddc08cb325cd06835306a'); // from the Python implementation
  });

  it('accepts pins whose digest and tree match a clean checkout, with or without a bytecode cache', () => {
    const c = checkout(SOURCE);
    expect(gaps.scorerSourceProblems(pinned(c), c.src)).toEqual([]);
    write(c.src, { '__pycache__/score.cpython-312.pyc': 'compiled' });
    expect(gaps.scorerSourceProblems(pinned(c), c.src)).toEqual([]);
  });

  it('rejects a fabricated tree id even though the source digest is right (forty zeroes)', () => {
    const c = checkout(SOURCE);
    const problems = gaps.scorerSourceProblems(pinned(c, { git_tree: '0'.repeat(40) }), c.src);
    expect(problems).not.toEqual([]);
    expect(problems.join(' ')).toMatch(/has tree [0-9a-f]{9} at HEAD, not the pinned tree 000000000/);
  });

  it('accepts a later commit that leaves the package untouched (pins committed next to the validator stay valid)', () => {
    const c = checkout(SOURCE);
    const pins = pinned(c);
    write(c.repo, { 'NOTES.md': 'unrelated change\n' });
    git(c.repo, 'add', '-A');
    expect(git(c.repo, 'commit', '-q', '-m', 'unrelated').status).toBe(0);
    expect(git(c.repo, 'rev-parse', 'HEAD').stdout.trim()).not.toBe(pins.git_commit);
    expect(gaps.scorerSourceProblems(pins, c.src)).toEqual([]);
  });

  it('rejects a committed change to the package tree, even one the source digest cannot see (a file mode)', () => {
    const c = checkout(SOURCE);
    const pins = pinned(c);
    chmodSync(path.join(c.src, 'score.py'), 0o755);
    git(c.repo, 'add', '-A');
    expect(git(c.repo, 'commit', '-q', '-m', 'mode').status).toBe(0);
    expect(gaps.sourceDigest(c.src)).toBe(pins.source_digest);
    expect(gaps.scorerSourceProblems(pins, c.src).join(' ')).toMatch(/not the pinned tree/);
  });

  it('rejects a directory that is not a git checkout, even with the right digest', () => {
    const c = checkout(SOURCE);
    const copy = tree(SOURCE);
    expect(gaps.sourceDigest(copy)).toBe(gaps.sourceDigest(c.src));
    expect(gaps.scorerSourceProblems(pinned(c), copy).join(' ')).toMatch(/not a git checkout/);
  });

  it('rejects a deliberately stale pin (the validator source changed after the pins were written)', () => {
    const c = checkout(SOURCE);
    const pins = pinned(c);
    write(c.src, { 'score.py': 'SCORE = 2\n' });
    expect(gaps.scorerSourceProblems(pins, c.src).join(' ')).toMatch(/stale/);
    const other = checkout(SOURCE);
    expect(gaps.scorerSourceProblems({ ...pinned(other), source_digest: '0'.repeat(64) }, other.src).join(' ')).toMatch(/stale/);
  });

  it('rejects added, untracked or ignored files, a removed file and a stub package', () => {
    const c = checkout(SOURCE);
    const pins = pinned(c);
    write(c.src, { 'extra.py': 'X = 1\n' });
    expect(gaps.scorerSourceProblems(pins, c.src)).not.toEqual([]);
    rmSync(path.join(c.src, 'extra.py'));
    expect(gaps.scorerSourceProblems(pins, c.src)).toEqual([]);
    write(c.src, { 'stray.pyc': 'ignored by the digest and by git; not by the clean check' });
    expect(gaps.scorerSourceProblems(pins, c.src).join(' ')).toMatch(/modified, untracked or ignored files/);
    rmSync(path.join(c.src, 'stray.pyc'));
    rmSync(path.join(c.src, 'sub'), { recursive: true });
    expect(gaps.scorerSourceProblems(pins, c.src)).not.toEqual([]);
    expect(gaps.scorerSourceProblems(pins, checkout({ '__init__.py': '"""cb_validator"""\n' }).src)).not.toEqual([]);
  });

  it('checks the package itself when CB_VALIDATOR_SRC is relative (an uncommitted mode change is refused)', () => {
    const c = checkout(SOURCE);
    const relative = path.relative(process.cwd(), c.src);
    expect(path.isAbsolute(relative)).toBe(false);
    expect(gaps.scorerSourceProblems(pinned(c), relative)).toEqual([]);
    chmodSync(path.join(c.src, 'score.py'), 0o755);
    expect(gaps.scorerSourceProblems(pinned(c), relative).join(' ')).toMatch(/modified, untracked or ignored files/);
  });

  it('refuses an uncommitted mode change even when the repository sets core.filemode=false', () => {
    const c = checkout(SOURCE);
    expect(git(c.repo, 'config', 'core.filemode', 'false').status).toBe(0);
    chmodSync(path.join(c.src, 'score.py'), 0o755);
    expect(git(c.repo, 'status', '--porcelain').stdout.trim()).toBe(''); // plain git status no longer sees it
    expect(gaps.scorerSourceProblems(pinned(c), c.src).join(' ')).toMatch(/modified, untracked or ignored files/);
  });

  it('rejects dirty, unknown or missing provenance and a missing source directory', () => {
    const c = checkout(SOURCE);
    expect(gaps.scorerSourceProblems(pinned(c, { uncommitted_changes: true }), c.src)).not.toEqual([]);
    expect(gaps.scorerSourceProblems(pinned(c, { uncommitted_changes: undefined }), c.src)).not.toEqual([]);
    expect(gaps.scorerSourceProblems(pinned(c, { git_commit: 'unknown' }), c.src)).not.toEqual([]);
    expect(gaps.scorerSourceProblems(pinned(c, { git_commit: undefined }), c.src)).not.toEqual([]);
    expect(gaps.scorerSourceProblems(pinned(c, { git_tree: 'unknown' }), c.src)).not.toEqual([]);
    expect(gaps.scorerSourceProblems(pinned(c, { git_tree: undefined }), c.src)).not.toEqual([]);
    expect(gaps.scorerSourceProblems(pinned(c, { source_digest: undefined }), c.src)).not.toEqual([]);
    expect(gaps.scorerSourceProblems(pinned(c), path.join(c.src, 'does-not-exist'))).not.toEqual([]);
    expect(gaps.scorerSourceProblems(undefined, c.src)).not.toEqual([]);
  });
});
