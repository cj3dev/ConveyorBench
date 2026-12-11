/**
 * Browser checks that close five gaps of the shell phase (called from e2e/run.mjs). DOM assertions only; no pixels.
 *
 *  1. A cross-origin replay link is refused: the error overlay says so and nothing is requested from the other origin.
 *  2. A missing same-origin replay ends in the error overlay, never in an endless "Loading replay".
 *  3. Every engine demo replay verifies and its summary card agrees with the independent scorer; so does its row in
 *     the gallery (mark and goal count, section 3b). The scorer's outputs
 *     are pinned in test-fixtures/scorer-results.json (tools/score-engine-replays.py) and echoed into the receipts. A
 *     pin is trusted only if it belongs to the served replay bytes and to the validator source tree in use
 *     (CB_VALIDATOR_SRC, default packages/cb-validator/src/cb_validator): a digest of that tree is pinned too, and the
 *     tree must be a clean git checkout whose HEAD holds the pinned git tree id for that directory.
 *  4. An aborted episode (engine CONTROLLER_CRASH at tick 0 and at tick 1) shows the aborted-status notice and does
 *     not crash the page.
 *  5. A replay opened from a local file ("Open replay file" in the gallery and the top bar, or a dropped file) goes through
 *     the same verification as a link: verified badge and summary card, a tampered file refused like the same bytes served
 *     by link, no replay in the address bar, the file's name in the top bar, a file replacing a link load held in flight.
 *     The buttons are clicked and the fixture handed over through the system file chooser Playwright intercepts.
 *
 * These checks drive the expert screen (`view=expert` on every link, `?view=expert` on the gallery before a file is
 * opened from it); the simple screen is the default view and has its own checks in simple-view.mjs.
 */
import { execFileSync } from 'node:child_process';
import { copyFileSync, existsSync, readFileSync, readdirSync, statSync, writeFileSync } from 'node:fs';
import { createHash } from 'node:crypto';
import net from 'node:net';
import path from 'node:path';
import { gunzipSync, gzipSync } from 'node:zlib';

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
async function waitUntil(predicate, timeoutMs) {
  const end = Date.now() + timeoutMs;
  while (Date.now() < end) {
    if (predicate()) return true;
    await sleep(100);
  }
  return predicate();
}

/** A TCP listener that counts connections: server-side proof that nothing reached an address. */
function listen(host) {
  return new Promise((resolve) => {
    const hits = [];
    const server = net.createServer((socket) => {
      hits.push(socket.remoteAddress);
      socket.on('error', () => undefined);
      socket.destroy();
    });
    server.once('error', () => resolve(null));
    server.listen(0, host, () => resolve({ host, hits, port: server.address().port, close: () => new Promise((done) => server.close(done)) }));
  });
}

/** What the loading/error overlay currently shows (null when it is not mounted). */
const readOverlay = (page) =>
  page.evaluate(() => {
    const overlay = document.querySelector('[data-testid=loading]');
    if (!overlay) return null;
    return {
      heading: overlay.querySelector('h2')?.textContent ?? null,
      message: overlay.querySelector('p.bad')?.textContent ?? null,
      shownUrl: overlay.querySelector('p.muted.small')?.textContent ?? null,
      progress: overlay.querySelector('[data-testid=progress]')?.textContent ?? null,
      back: overlay.querySelector('a.btn')?.textContent ?? null,
    };
  });

async function settleOverlay(page, timeout) {
  await page
    .waitForFunction(() => document.querySelector('[data-testid=loading] h2')?.textContent === 'Could not load replay', null, { timeout })
    .catch(() => undefined); // the state read below says what is on screen instead
  return readOverlay(page);
}

const isRefusal = (o) => o?.heading === 'Could not load replay' && /^Replay refused:/.test(o.message ?? '') && o.progress === null;

/** Load a replay link and wait until the viewer is either ready or in its error state. */
async function openReplay(page, base, link, timeout) {
  await page.goto(`${base}/?replay=${link}&view=expert`);
  await page.waitForFunction(() => ['ready', 'error'].includes(document.querySelector('[data-testid=viewer]')?.dataset.phase ?? ''), null, { timeout });
  return page.evaluate(() => document.querySelector('[data-testid=viewer]').dataset.phase);
}

const badgeOf = (page) => page.locator('[data-testid=topbar] [data-testid=integrity-badge]');
const readBadge = async (page) => ({ ok: await badgeOf(page).getAttribute('data-ok', { timeout: 5000 }), text: await badgeOf(page).textContent({ timeout: 5000 }) });
// An integrity verdict only exists once verification ran; a refused or missing replay must not claim a failure.
const claimsNoVerdict = (badge) => badge.ok === 'false' && !/FAILED/.test(badge.text);

/** The summary card as rendered: verdict, objective rows, count facts, violation lines, aborted notice. */
const readCard = (page) =>
  page.evaluate(() => {
    const card = document.querySelector('[data-testid=summary-card]');
    if (!card) return null;
    const text = (el) => el?.textContent?.trim() ?? null;
    const objectives = {};
    for (const row of card.querySelectorAll('tr[data-testid^="objective-"]')) {
      objectives[row.dataset.testid.slice('objective-'.length)] = {
        ok: row.className === 'ok',
        value: text(row.querySelector('td.num')),
        threshold: text(row.querySelector('td.thr')),
        mark: text(row.querySelector('td.mark')),
      };
    }
    const facts = {};
    for (const dt of card.querySelectorAll('dl.facts dt')) facts[text(dt)] = text(dt.nextElementSibling);
    const violations = {};
    for (const li of card.querySelectorAll('[data-testid^="vio-"]')) violations[li.dataset.testid.slice('vio-'.length)] = text(li);
    return { verdict: text(card.querySelector('[data-testid=verdict]')), objectives, facts, violations, aborted: text(card.querySelector('[data-testid=aborted-status]')) };
  });

// "97.6% (290/297)" -> { pct: "97.6%", num: 290, den: 297 }
export const parseValue = (text) => {
  const m = /^(.*) \((\d+)\/(\d+)\)$/.exec(text ?? '');
  return m ? { pct: m[1], num: Number(m[2]), den: Number(m[3]) } : null;
};
// "297 express · 1599 standard"
export const parseEligible = (text) => {
  const m = /^(\d+) express · (\d+) standard$/.exec(text ?? '');
  return m ? { EXPRESS: Number(m[1]), STANDARD: Number(m[2]) } : null;
};

/** A displayed count must be digits and equal the wanted integer ("" or "1873.0" are not 0 or 1873). */
function integerProblem(label, shown, want) {
  return /^\d+$/.test(shown ?? '') && Number(shown) === want ? null : `${label} shows "${shown}" vs ${want}`;
}

/** The percentage text a summary-card rate row prints for num/den: the viewer's rule (percentText in src/replay/derive.ts). */
export const percentText = (num, den) => (den === 0 ? '–' : `${((1000 * num) / den / 10).toFixed(1)}%`);

/**
 * A displayed rate against the scorer's: null when the text is exactly what the card prints for that rate. Given the
 * fraction behind the rate, the expected text is the viewer's own formatting of it (so half-way cases round the way the
 * viewer rounds them); given only a rate, the rate rounded to one decimal. Either way the comparison is exact text,
 * never a tolerance: "0.1%" for 1/2001 fails (0.0%), "bananas%" and "999%" fail, "–" is right exactly where the scorer
 * has no rate (an empty population). A rate that disagrees with its own counts is a problem too.
 */
export function percentProblem(label, shown, rate, fraction) {
  if (fraction && (fraction.den === 0 ? rate !== null : rate !== fraction.num / fraction.den)) {
    return `${label}: the scorer's rate ${rate} disagrees with its counts ${fraction.num}/${fraction.den}`;
  }
  const expected = rate === null ? '–' : fraction ? percentText(fraction.num, fraction.den) : `${(rate * 100).toFixed(1)}%`;
  return shown === expected ? null : `${label}: shows "${shown}", expected "${expected}"`;
}

/** One objective row "<pct> (<num>/<den>)": the fraction and the percentage must both match the scorer. */
function rowProblems(card, id, num, den, rate) {
  const shown = parseValue(card.objectives[id]?.value);
  if (!shown) return [`${id}: cannot read "${card.objectives[id]?.value}"`];
  const problems = [];
  if (shown.num !== num || shown.den !== den) problems.push(`${id} ${shown.num}/${shown.den} vs scorer ${num}/${den}`);
  const percent = percentProblem(id, shown.pct, rate, { num, den });
  if (percent) problems.push(percent);
  return problems;
}

/** The threshold text of each objective row for a header's objectives: the viewer's formatting (objectiveThresholds in src/replay/derive.ts). */
export const objectiveThresholds = (objectives) => ({
  status: 'OK',
  on_time_express: `≥ ${objectives.on_time_min_per_mille.EXPRESS / 10}%`,
  on_time_standard: `≥ ${objectives.on_time_min_per_mille.STANDARD / 10}%`,
  missort: `≤ ${objectives.missort_max_per_mille / 10}%`,
  refused: `≤ ${objectives.refused_max_per_mille / 10}%`,
  s1: `≤ ${objectives.s1_max}`,
});

/**
 * The six objective rows as shown: exactly these rows, each with the threshold text the replay header's objectives give
 * and the mark of its expected outcome ("FAIL" for the ids in `failed`, otherwise "pass", and the row class to match).
 * `failed` is the scorer's failed_objectives for a completed replay, expectedFailedObjectives() for an aborted one.
 */
export function objectiveRowProblems(card, objectives, failed) {
  const problems = [];
  const thresholds = objectiveThresholds(objectives);
  const ids = Object.keys(thresholds);
  const shown = Object.keys(card.objectives);
  if (JSON.stringify([...shown].sort()) !== JSON.stringify([...ids].sort())) problems.push(`objective rows [${shown}] vs expected [${ids}]`);
  for (const id of ids) {
    const row = card.objectives[id];
    if (!row) continue;
    const fails = failed.includes(id);
    if (row.threshold !== thresholds[id]) problems.push(`${id} threshold "${row.threshold}" vs the header's objectives "${thresholds[id]}"`);
    if (row.mark !== (fails ? 'FAIL' : 'pass')) problems.push(`${id} mark "${row.mark}" vs expected "${fails ? 'FAIL' : 'pass'}"`);
    if (row.ok !== !fails) problems.push(`${id} row is marked ${row.ok ? 'ok' : 'fail'} vs expected ${fails ? 'fail' : 'ok'}`);
  }
  return problems;
}

/**
 * The objectives that fail for a recorded population by the documented integer comparisons (spec 05 section 3.1): an
 * empty population fails closed, rates compare as 1000 * count against per-mille thresholds, and the episode status
 * must be OK. For an aborted episode the population is the recorded prefix, as on the card.
 */
export function expectedFailedObjectives(objectives, population, status) {
  const failed = [];
  if (status !== 'OK') failed.push('status');
  for (const [prio, id] of [['EXPRESS', 'on_time_express'], ['STANDARD', 'on_time_standard']]) {
    const eligible = population.eligible[prio];
    if (eligible === 0 || 1000 * population.onTime[prio] < objectives.on_time_min_per_mille[prio] * eligible) failed.push(id);
  }
  if (population.arrived === 0 || 1000 * population.missorted > objectives.missort_max_per_mille * population.arrived) failed.push('missort');
  if (population.arrived === 0 || 1000 * population.refused > objectives.refused_max_per_mille * population.arrived) failed.push('refused');
  if (population.s1 > objectives.s1_max) failed.push('s1');
  return failed;
}

/** Mismatches between the verdict and failed objectives on the card and the scorer's Result. */
export function verdictProblems(card, result) {
  const problems = [];
  const wantVerdict = result.success ? 'SUCCESS' : 'FAIL';
  if (card.verdict !== wantVerdict) problems.push(`verdict ${card.verdict} vs scorer ${wantVerdict}`);
  const failed = Object.entries(card.objectives).filter(([, o]) => !o.ok).map(([id]) => id).sort();
  const want = [...result.failed_objectives].sort();
  if (JSON.stringify(failed) !== JSON.stringify(want)) problems.push(`failed objectives [${failed}] vs scorer [${want}]`);
  if (card.objectives.status?.value !== result.status) problems.push(`status ${card.objectives.status?.value} vs scorer ${result.status}`);
  return problems;
}

/** Mismatches in the on-time figures: both on-time rows (fraction and percentage), the eligible and scored lines. */
export function onTimeProblems(card, result) {
  const { counts: c, metrics: m } = result;
  const problems = [
    ...rowProblems(card, 'on_time_express', c.on_time.EXPRESS, c.eligible.EXPRESS, m.on_time_rate_express),
    ...rowProblems(card, 'on_time_standard', c.on_time.STANDARD, c.eligible.STANDARD, m.on_time_rate_standard),
  ];
  const eligible = parseEligible(card.facts.eligible);
  if (!eligible || eligible.EXPRESS !== c.eligible.EXPRESS || eligible.STANDARD !== c.eligible.STANDARD) {
    problems.push(`eligible "${card.facts.eligible}" vs scorer ${JSON.stringify(c.eligible)}`);
  }
  // The scored on-time counts are eligible-only; "loaded on time (all parcels)" is a physical count and may be larger.
  const scored = parseEligible(card.facts['eligible, on time (scored)']);
  if (!scored || scored.EXPRESS !== c.on_time.EXPRESS || scored.STANDARD !== c.on_time.STANDARD) {
    problems.push(`eligible on time "${card.facts['eligible, on time (scored)']}" vs scorer ${JSON.stringify(c.on_time)}`);
  }
  return problems;
}

/** Mismatches in arrived/late/missorted/refused, the missort and refused rows, the S1 count and the violation lines. */
export function countProblems(card, result) {
  const { counts: c, metrics: m } = result;
  const problems = [];
  for (const [label, shown, want] of [['arrived', card.facts.arrived, c.arrived], ['late', card.facts.late, c.late], ['missorted', card.facts.missorted, c.missorted], ['refused', card.facts.refused, c.refused]]) {
    const problem = integerProblem(label, shown, want);
    if (problem) problems.push(`${problem} (scorer)`);
  }
  problems.push(...rowProblems(card, 'missort', c.missorted, c.arrived, m.missort_rate), ...rowProblems(card, 'refused', c.refused, c.arrived, m.refused_rate));
  const s1 = integerProblem('S1 violations', card.objectives.s1?.value, c.violations.S1_HAZMAT_ZONE + c.violations.S1_LOTO);
  if (s1) problems.push(`${s1} (scorer)`);
  const want = Object.fromEntries(Object.entries(c.violations).filter(([, n]) => n > 0).map(([code, n]) => [code, `${code}: ${n}`]));
  if (JSON.stringify(card.violations) !== JSON.stringify(want)) problems.push(`violation lines ${JSON.stringify(card.violations)} vs scorer ${JSON.stringify(want)}`);
  return problems;
}

/**
 * ON_TIME departure outcomes counted straight from the replay file, with plain JSON and no viewer code, next to the
 * engine's own counter in the footer. "loaded on time (all parcels)" on the card must equal the first.
 */
export function recordedOnTimeDepartures(file) {
  let onTimeDepartures = 0;
  let footerOnTime = null;
  for (const line of gunzipSync(readFileSync(file)).toString('utf8').split('\n')) {
    if (!line) continue;
    const record = JSON.parse(line);
    if (record.type === 'tick') {
      for (const [, , loaded] of record.dep) for (const [, outcome] of loaded) if (outcome === 'ON_TIME') onTimeDepartures++;
    } else if (record.type === 'footer') {
      footerOnTime = record.engine_metrics?.on_time ?? null;
    }
  }
  return { onTimeDepartures, footerOnTime };
}

/** The all-parcels on-time count on the card against the replay's recorded departures (and the replay against itself). */
export function allParcelsProblems(card, recorded) {
  const label = 'loaded on time (all parcels)';
  const problems = [];
  const shown = integerProblem(label, card.facts[label], recorded.onTimeDepartures);
  if (shown) problems.push(`${shown} ON_TIME departure outcomes recorded in the replay`);
  if (recorded.footerOnTime !== recorded.onTimeDepartures) problems.push(`the replay footer counts ${recorded.footerOnTime} on time but its departures record ${recorded.onTimeDepartures}`);
  return problems;
}

/**
 * The population a replay file records, derived with plain JSON and no viewer code: the arrivals, those that are
 * eligible (their booked truck, on the schedule as recorded, leaves before the horizon), the eligible ones that
 * departed ON_TIME, and the missorted, refused and S1 counts. For a completed episode this is the scorer's population;
 * for an aborted one only the recorded prefix of it, which is what the summary card shows (the scorer covers the whole
 * scenario).
 */
export function recordedEligibility(file) {
  const lines = gunzipSync(readFileSync(file)).toString('utf8').split('\n');
  const header = JSON.parse(lines[0]);
  const schedule = new Map(header.trucks.map((truck) => [`${truck.dest}#${truck.index}`, truck.departs_at]));
  const bookings = new Map();
  const departedOnTime = new Set();
  let missorted = 0;
  let refused = 0;
  let s1 = 0;
  for (const line of lines) {
    if (!line) continue;
    const record = JSON.parse(line);
    if (record.type !== 'tick') continue;
    refused += record.rf.length;
    for (const [, , outcome] of record.dl) if (outcome === 'MISSORTED') missorted++;
    for (const [code] of record.vio) if (code.startsWith('S1')) s1++;
    for (const event of record.ev) {
      if (event.kind === 'ARRIVAL') bookings.set(event.item, { prio: event.prio, truck: `${event.dest}#${event.due_truck}` });
      else if (event.kind === 'TRUCK_UPDATE') schedule.set(`${event.dest}#${event.index}`, event.departs_at);
    }
    for (const [, , loaded] of record.dep) for (const [item, outcome] of loaded) if (outcome === 'ON_TIME') departedOnTime.add(item);
  }
  const eligible = { EXPRESS: 0, STANDARD: 0 };
  const onTime = { EXPRESS: 0, STANDARD: 0 };
  for (const [item, { prio, truck }] of bookings) {
    const departs = schedule.get(truck);
    if (departs === undefined || departs >= header.horizon) continue;
    eligible[prio]++;
    if (departedOnTime.has(item)) onTime[prio]++;
  }
  return { arrived: bookings.size, eligible, onTime, missorted, refused, s1 };
}

/** The recorded population in the shape onTimeProblems() reads from a scorer Result (counts and rates). */
export function populationAsScorerResult(population) {
  const rate = (num, den) => (den === 0 ? null : num / den);
  return {
    counts: { eligible: population.eligible, on_time: population.onTime },
    metrics: {
      on_time_rate_express: rate(population.onTime.EXPRESS, population.eligible.EXPRESS),
      on_time_rate_standard: rate(population.onTime.STANDARD, population.eligible.STANDARD),
    },
  };
}

/**
 * Digest of a validator source tree: SHA-256 over the sorted lines "relative/path NUL sha256(bytes) LF" of every file
 * (__pycache__ and *.pyc skipped; a symlink is refused). Same algorithm as source_digest() in
 * tools/score-engine-replays.py, which pins it next to the scorer outputs.
 */
export function sourceDigest(dir) {
  const files = [];
  const walk = (current, prefix) => {
    for (const entry of readdirSync(current, { withFileTypes: true })) {
      if (entry.name === '__pycache__' || entry.name.endsWith('.pyc')) continue;
      const relative = prefix ? `${prefix}/${entry.name}` : entry.name;
      if (entry.isSymbolicLink()) throw new Error(`symlink in the validator source: ${relative}`);
      if (entry.isDirectory()) walk(path.join(current, entry.name), relative);
      else files.push(relative);
    }
  };
  walk(dir, '');
  files.sort((a, b) => Buffer.compare(Buffer.from(a), Buffer.from(b)));
  const digest = createHash('sha256');
  for (const relative of files) digest.update(`${relative}\0${createHash('sha256').update(readFileSync(path.join(dir, relative))).digest('hex')}\n`);
  return digest.digest('hex');
}

/**
 * Were the pinned scorer outputs produced by the validator source tree at `srcDir`? Problems, empty when they were.
 * Pins from an unknown or dirty tree, or without a digest, are refused outright; a changed or different tree makes
 * every pin stale, however similar the results would be.
 */
export function scorerSourceProblems(validator, srcDir) {
  if (!validator) return ['the pins carry no validator provenance'];
  const problems = [];
  if (!/^[0-9a-f]{64}$/.test(validator.source_digest ?? '')) problems.push('the pins carry no validator source digest');
  if (!/^[0-9a-f]{40}$/.test(validator.git_commit ?? '')) problems.push(`the pins carry no known validator commit ("${validator.git_commit}")`);
  if (!/^[0-9a-f]{40}$/.test(validator.git_tree ?? '')) problems.push(`the pins carry no validator git tree ("${validator.git_tree}")`);
  if (validator.uncommitted_changes !== false) problems.push('the pins were not produced from a clean validator tree');
  if (!srcDir || !existsSync(srcDir) || !statSync(srcDir).isDirectory()) return [...problems, `no validator source at ${srcDir} (set CB_VALIDATOR_SRC to the cb_validator package directory the pins were scored with)`];
  let actual;
  try {
    actual = sourceDigest(srcDir);
  } catch (error) {
    return [...problems, `cannot digest the validator source at ${srcDir}: ${error.message}`];
  }
  if (validator.source_digest && actual !== validator.source_digest) {
    problems.push(`the validator source at ${srcDir} (digest ${actual.slice(0, 12)}) is not the one the pins were scored with (${validator.source_digest.slice(0, 12)}): the pins are stale, re-run tools/score-engine-replays.py`);
  }
  return [...problems, ...checkoutProblems(validator, srcDir)];
}

/**
 * The recorded revision must be real: srcDir has to be a directory of a git checkout whose HEAD holds the pinned tree
 * id for it, and clean (no modified, untracked or ignored files apart from __pycache__). The digest alone pins the
 * source; this pins the claim about where it came from, so a fabricated tree id cannot pass. The tree id is
 * content-addressed, so commits elsewhere in the repository, rebases and squash merges keep the pins valid, while any
 * change to the package, content or file mode, does not. The commit the pins were scored at is informational.
 */
function checkoutProblems(validator, srcDir) {
  const git = (...args) => execFileSync('git', ['-C', srcDir, ...args], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] }).trim();
  let tree;
  try {
    tree = git('rev-parse', 'HEAD:./');
  } catch {
    return [`the validator source at ${srcDir} is not a git checkout or not committed in one (its revision is unknown)`];
  }
  const problems = [];
  if (/^[0-9a-f]{40}$/.test(validator.git_tree ?? '') && tree !== validator.git_tree) {
    problems.push(`the validator checkout at ${srcDir} has tree ${tree.slice(0, 9)} at HEAD, not the pinned tree ${validator.git_tree.slice(0, 9)}`);
  }
  try {
    // `-- .`: git already runs inside srcDir, so a relative srcDir would be resolved twice. core.filemode is forced
    // on so that a repository configured to ignore the executable bit cannot hide a mode change.
    const changed = git('-c', 'core.filemode=true', 'status', '--porcelain', '--ignored=matching', '--', '.').split('\n').filter((line) => line && !line.includes('__pycache__'));
    if (changed.length) problems.push(`the validator checkout has modified, untracked or ignored files: ${changed.slice(0, 3).join('; ')}`);
  } catch (error) {
    problems.push(`cannot read the validator checkout status: ${String(error.message).split('\n')[0]}`);
  }
  return problems;
}

/** Does the pinned scorer Result belong to the bytes the server serves? (stale pins must not pass silently) */
export function bindScorerResult(pinned, key, servedFile) {
  const entry = pinned.replays[key];
  if (!entry) return { ok: false, detail: 'no pinned scorer result' };
  const bytes = readFileSync(servedFile);
  const text = gunzipSync(bytes).toString('utf8').trimEnd();
  const header = JSON.parse(text.slice(0, text.indexOf('\n')));
  const footer = JSON.parse(text.slice(text.lastIndexOf('\n') + 1));
  const sha256 = createHash('sha256').update(bytes).digest('hex');
  const problems = [];
  if (entry.replay_sha256 !== sha256) problems.push('served file hash differs from the pinned one');
  if (entry.result.fingerprint !== footer.fingerprint) problems.push('scorer fingerprint differs from the replay footer');
  if (entry.result.scenario_sha256 !== header.scenario_sha256 || entry.scenario_sha256 !== header.scenario_sha256) problems.push('scenario hash differs from the replay header');
  if (entry.result.scenario_id !== header.scenario_id) problems.push('scenario id differs from the replay header');
  if (entry.exit_code !== 0 || entry.result.validator_errors.length !== 0) problems.push(`scorer exit ${entry.exit_code}, ${entry.result.validator_errors.length} validator errors`);
  return { ok: problems.length === 0, entry, header, footer, sha256, detail: problems.join('; ') || `sha256 ${sha256.slice(0, 12)}, fingerprint ${footer.fingerprint.slice(0, 12)}, scenario ${header.scenario_sha256.slice(0, 12)}, validator tree ${pinned.validator.git_tree.slice(0, 9)}` };
}

// --- 1. Cross-origin links ------------------------------------------------------------------------
export async function refusedLinks({ page, context, base, check, shot, results }) {
  const sinkOther = await listen('127.0.0.2'); // another loopback address = another origin
  const sinkSameHost = await listen('127.0.0.1'); // the page's own host on another port = another origin
  const sinks = [sinkOther, sinkSameHost];
  try {
    // Control: a worker request to another origin must be visible to both instruments, or "no request" proves nothing.
    const control = await context.newPage();
    const controlRequests = [];
    control.on('request', (r) => controlRequests.push(r.url()));
    await control.goto(`${base}/`);
    const controlBefore = sinkOther ? sinkOther.hits.length : 0;
    await control.evaluate((target) => {
      const source = `fetch(${JSON.stringify(target)}, { mode: 'no-cors' }).catch(() => undefined);`;
      window.controlWorker = new Worker(URL.createObjectURL(new Blob([source], { type: 'text/javascript' })));
    }, `http://127.0.0.2:${sinkOther?.port ?? 9}/control-from-worker`);
    const connected = sinkOther ? await waitUntil(() => sinkOther.hits.length > controlBefore, 8000) : false;
    await waitUntil(() => controlRequests.some((u) => u.includes('/control-from-worker')), 3000);
    await control.close();
    check('control: a worker request to another origin reaches the probe listener', connected, sinkOther ? `listener on 127.0.0.2:${sinkOther.port}` : 'could not bind 127.0.0.2');
    check("control: page.on('request') records a worker request to another origin", controlRequests.some((u) => u.includes('/control-from-worker')), `${controlRequests.length} requests seen`);

    const requests = [];
    const onRequest = (request) => requests.push(request.url());
    page.on('request', onRequest);
    const hostOf = (u) => new URL(u).hostname;
    const links = [
      { link: 'http://127.0.0.2:9/x.cbr.jsonl.gz', target: (u) => hostOf(u) === '127.0.0.2', what: 'any request to 127.0.0.2' },
      { link: `http://127.0.0.2:${sinkOther?.port ?? 9}/x.cbr.jsonl.gz`, target: (u) => hostOf(u) === '127.0.0.2', what: 'any request to 127.0.0.2', sink: sinkOther },
      { link: `//127.0.0.2:${sinkOther?.port ?? 9}/x.cbr.jsonl.gz`, target: (u) => hostOf(u) === '127.0.0.2', what: 'any request to 127.0.0.2', sink: sinkOther },
      { link: `http://127.0.0.1:${sinkSameHost?.port ?? 9}/x.cbr.jsonl.gz`, target: (u) => new URL(u).origin === `http://127.0.0.1:${sinkSameHost?.port ?? 9}`, what: "any request to the page's host on another port", sink: sinkSameHost },
    ];
    results.refusedLinks = [];
    for (const [i, { link, target, what, sink }] of links.entries()) {
      const first = requests.length;
      const connectionsBefore = sink ? sink.hits.length : 0;
      await page.goto(`${base}/?replay=${link}&view=expert`);
      const overlay = await settleOverlay(page, 20000);
      await sleep(1500); // time for a stray request to surface
      const later = await readOverlay(page);
      const reached = requests.slice(first).filter(target);
      const connections = sink ? sink.hits.length - connectionsBefore : null;
      results.refusedLinks.push({ link, overlay: later, requestsFromPage: requests.length - first, matchingRequests: reached, listenerConnections: connections });
      check(`cross-origin link is refused with the error overlay: ${link}`, isRefusal(overlay) && isRefusal(later) && later.back === 'Back to gallery', JSON.stringify(later));
      check(`cross-origin link issues no request: ${link}`, reached.length === 0 && (connections === null || connections === 0), `${what}: ${reached.length} of ${requests.length - first} page requests; listener connections: ${connections ?? 'none (nothing listens on port 9)'}`);
      if (i === 0) {
        const badge = await readBadge(page);
        check('a refused cross-origin link does not make the top-bar badge claim an integrity failure', claimsNoVerdict(badge), `data-ok=${badge.ok}: ${badge.text}`);
        await shot(page, '17-refused-link.png');
      }
    }
    page.off('request', onRequest);
  } finally {
    await Promise.all(sinks.filter(Boolean).map((sink) => sink.close()));
  }
}

// --- 2. Missing replays ---------------------------------------------------------------------------
export async function missingReplays({ page, context, base, check, results }) {
  // What does the server in front of the viewer answer for a path that does not exist?
  const answer = await fetch(`${base}/demo/no-such-replay-for-e2e.cbr.jsonl.gz`);
  results.missingReplayServerAnswer = { status: answer.status, contentType: answer.headers.get('content-type') };
  await page.goto(`${base}/?replay=/demo/no-such-replay-for-e2e.cbr.jsonl.gz&view=expert`);
  const missing = await settleOverlay(page, 30000);
  results.missingReplayOverlay = missing;
  check('a replay path that does not exist ends in the error overlay, not "Loading replay"', isRefusal(missing), `server answered ${answer.status} ${answer.headers.get('content-type')}; overlay: ${JSON.stringify(missing)}`);

  // The same with an explicit HTTP 404 for the replay URL. The route matches the path only: the page URL carries the
  // replay link in its query string, and that navigation must reach the viewer. The worker's fetch is intercepted too.
  let routed = [];
  const replayPath = '/demo/missing-404-for-e2e.cbr.jsonl.gz';
  const isReplayRequest = (url) => url.pathname === replayPath;
  await context.route(isReplayRequest, (route) => {
    routed.push(route.request().resourceType());
    return route.fulfill({ status: 404, contentType: 'text/plain', body: 'Not Found' });
  });
  try {
    await page.goto(`${base}/?replay=${replayPath}&view=expert`);
    const notFound = await settleOverlay(page, 30000);
    results.notFoundOverlay = notFound;
    check('an HTTP 404 for a same-origin replay ends in the error overlay naming the status', isRefusal(notFound) && /HTTP 404/.test(notFound.message) && routed.length >= 1, `404 served to ${routed.length} request(s) [${routed}]; overlay: ${JSON.stringify(notFound)}`);
    const badge = await readBadge(page);
    check('a missing replay does not make the top-bar badge claim an integrity failure', claimsNoVerdict(badge), `data-ok=${badge.ok}: ${badge.text}`);
  } finally {
    await context.unroute(isReplayRequest);
  }
}

// --- 3. Engine demos against the independent scorer -----------------------------------------------
export async function engineParity({ page, base, root, results, check, shot }, pinned) {
  const index = JSON.parse(readFileSync(path.join(root, 'public/demo/index.json'), 'utf8'));
  const files = index.replays.map((r) => r.file).filter((f) => /^engine-.*\.cbr\.jsonl\.gz$/.test(f));
  check('every engine demo replay has a pinned scorer result', files.length > 0 && files.every((f) => pinned.replays[f]), `${files.length} replays: ${files.join(', ')}`);
  for (const file of files) {
    const bound = bindScorerResult(pinned, file, path.join(root, 'dist/demo', file));
    check(`${file}: the pinned scorer result belongs to the served replay`, bound.ok, bound.detail);
    const phase = await openReplay(page, base, `/demo/${file}`, 180000);
    const badge = badgeOf(page);
    const badgeText = await badge.textContent();
    check(`${file}: the badge says the replay is self-consistent and matches the gallery record`, phase === 'ready' && (await badge.getAttribute('data-ok')) === 'true' && (await badge.getAttribute('data-state')) === 'matches-record' && /^matches the gallery record \(\d+ keyframes\)$/.test(badgeText), `${phase}; ${badgeText}`);
    const card = await readCard(page);
    results.scorer.replays[file] = { command: bound.entry?.command, scenario_file: bound.entry?.scenario_file, scenario_sha256: bound.header?.scenario_sha256, replay_sha256: bound.sha256, scorer: bound.entry?.result, card };
    if (!card || !bound.entry) {
      check(`${file}: summary card is present`, false, 'no summary card or no pinned result');
      continue;
    }
    const verdict = verdictProblems(card, bound.entry.result);
    check(`${file}: card verdict and failed objectives match the scorer`, verdict.length === 0 && card.aborted === null, verdict.join('; ') || `${card.verdict}, failed: [${bound.entry.result.failed_objectives}], status ${bound.entry.result.status}`);
    const rows = objectiveRowProblems(card, bound.header.objectives, bound.entry.result.failed_objectives);
    check(`${file}: objective thresholds equal the replay header's and pass/FAIL marks match the scorer's failed objectives`, rows.length === 0, rows.join('; ') || `${JSON.stringify(Object.fromEntries(Object.entries(card.objectives).map(([id, row]) => [id, `${row.threshold} ${row.mark}`])))}`);
    const onTime = onTimeProblems(card, bound.entry.result);
    const counts = bound.entry.result.counts;
    check(`${file}: card on-time figures match the scorer`, onTime.length === 0, onTime.join('; ') || `express ${counts.on_time.EXPRESS}/${counts.eligible.EXPRESS}, standard ${counts.on_time.STANDARD}/${counts.eligible.STANDARD}`);
    const other = countProblems(card, bound.entry.result);
    check(`${file}: card counts and violations match the scorer`, other.length === 0, other.join('; ') || `arrived ${counts.arrived}, late ${counts.late}, missorted ${counts.missorted}, refused ${counts.refused}, violations ${JSON.stringify(counts.violations)}`);
    const recorded = recordedOnTimeDepartures(path.join(root, 'dist/demo', file));
    results.scorer.replays[file].recordedOnTimeDepartures = recorded;
    const parcels = allParcelsProblems(card, recorded);
    check(`${file}: "loaded on time (all parcels)" equals the ON_TIME departures recorded in the replay`, parcels.length === 0, parcels.join('; ') || `${recorded.onTimeDepartures} (replay footer ${recorded.footerOnTime}); scored, eligible only: ${card.facts['eligible, on time (scored)']}`);
    if (file === files[0]) await shot(page, '18-engine-summary-card.png');
  }
}

// --- 3b. The gallery's rows against the independent scorer --------------------------------------------
/** Each engine demo's row in the gallery: its mark is the scorer's verdict and its count 6 minus the scorer's failed objectives. */
export async function galleryVerdicts({ page, base, root, check }, pinned) {
  const index = JSON.parse(readFileSync(path.join(root, 'public/demo/index.json'), 'utf8'));
  const files = index.replays.map((r) => r.file).filter((f) => /^engine-.*\.cbr\.jsonl\.gz$/.test(f));
  await page.goto(`${base}/`);
  await page.waitForFunction(() => document.querySelectorAll('[data-testid=demo-card]').length > 0, null, { timeout: 10000 });
  const rows = await page.evaluate(() => Object.fromEntries([...document.querySelectorAll('[data-testid=demo-card]')].map((c) => {
    const r = c.querySelector('[data-testid=demo-result]');
    return [c.dataset.file, r ? { pass: r.dataset.pass === 'true', text: r.textContent } : null];
  })));
  check('the gallery has a row with a result for every engine demo', files.length > 0 && files.every((f) => rows[f]), `${files.length} engine demos; rows: ${JSON.stringify(rows)}`);
  for (const file of files) {
    const bound = bindScorerResult(pinned, file, path.join(root, 'dist/demo', file));
    const failed = bound.entry?.result.failed_objectives;
    const row = rows[file];
    const expected = Array.isArray(failed) ? (failed.length === 0 ? 'All 6 goals met' : `${6 - failed.length} of 6 goals met`) : null;
    check(`${file}: the gallery row's mark and goal count are the scorer's`, bound.ok && expected !== null && !!row && row.pass === (failed.length === 0) && row.text === expected, `${JSON.stringify(row)}; scorer failed [${failed}]; ${bound.detail}`);
  }
}

// --- 4. Aborted episodes --------------------------------------------------------------------------
export async function abortedEpisodes({ page, base, root, results, check, shot, tempServed, pageErrors }, pinned) {
  const aborted = Object.keys(pinned.replays).filter((f) => f.startsWith('engine-aborted-')).sort();
  check('aborted engine fixtures with pinned scorer results exist (crash at tick 0 and at tick 1)', aborted.length === 2, aborted.join(', '));
  for (const file of aborted) {
    const ticks = Number(/crash-at-tick-(\d+)/.exec(file)[1]);
    const served = path.join(root, 'dist/demo', file);
    copyFileSync(path.join(root, 'test-fixtures', file), served); // served like the tampered replay; removed in run.mjs
    tempServed.push(served);
    const bound = bindScorerResult(pinned, file, served);
    const errorsBefore = pageErrors.length;
    const phase = await openReplay(page, base, `/demo/${file}`, 90000);
    const badge = badgeOf(page);
    const badgeText = await badge.textContent();
    check(`${file}: loads self-consistent, and as a link outside the gallery is compared with no record (genuine engine abort, ${ticks} tick${ticks === 1 ? '' : 's'})`, bound.ok && phase === 'ready' && (await badge.getAttribute('data-ok')) === 'true' && new RegExp(`^self-consistent \\(${ticks} keyframes?\\) · not a gallery file$`).test(badgeText), `${bound.detail}; ${phase}; ${badgeText}`);
    const card = await readCard(page);
    results.scorer.replays[file] = { command: bound.entry?.command, scenario_file: bound.entry?.scenario_file, scenario_sha256: bound.header?.scenario_sha256, replay_sha256: bound.sha256, scorer: bound.entry?.result, card };
    if (!card) {
      check(`${file}: summary card is present`, false, 'no summary card');
      continue;
    }
    const horizon = bound.header.horizon;
    const wantNotice = `CONTROLLER_CRASH: partial trace (${ticks} / ${horizon} ticks). Counts cover recorded arrivals only.`;
    check(`${file}: the summary card shows the aborted-status notice`, card.aborted === wantNotice, `"${card.aborted}"`);
    const result = bound.entry.result;
    const problems = [...verdictProblems(card, result), ...countProblems(card, result)];
    check(`${file}: card verdict, failed objectives and arrivals match the scorer (eligible counts are partial by design)`, problems.length === 0 && card.verdict === 'FAIL', problems.join('; ') || `FAIL, failed: [${result.failed_objectives}]; card eligible "${card.facts.eligible}" vs scorer ${JSON.stringify(result.counts.eligible)} (the card counts recorded arrivals only)`);
    const population = recordedEligibility(served);
    results.scorer.replays[file].recordedPopulation = population;
    const expectedFailed = expectedFailedObjectives(bound.header.objectives, population, bound.footer.status);
    const rows = objectiveRowProblems(card, bound.header.objectives, expectedFailed);
    check(`${file}: objective thresholds equal the replay header's and pass/FAIL marks follow the fail-closed rule on the recorded population`, rows.length === 0, rows.join('; ') || `failing rows [${expectedFailed}]`);
    const partial = onTimeProblems(card, populationAsScorerResult(population));
    check(`${file}: on-time rows and eligible lines equal the population derived from the recorded arrivals (a prefix by design)`, partial.length === 0, partial.join('; ') || `${population.arrived} recorded arrivals, eligible ${JSON.stringify(population.eligible)}, on time ${JSON.stringify(population.onTime)}; the scorer covers the whole scenario: eligible ${JSON.stringify(result.counts.eligible)}`);
    const recorded = recordedOnTimeDepartures(served);
    results.scorer.replays[file].recordedOnTimeDepartures = recorded;
    const parcels = allParcelsProblems(card, recorded);
    check(`${file}: "loaded on time (all parcels)" equals the ON_TIME departures recorded in the replay`, parcels.length === 0, parcels.join('; ') || `${recorded.onTimeDepartures} (replay footer ${recorded.footerOnTime})`);
    await shot(page, `19-aborted-summary-${ticks}.png`);
    // The page must stay alive: close the card and drive the controls.
    await page.locator('[data-testid=close-summary]').click();
    await page.keyboard.press('Space');
    await page.keyboard.press('ArrowRight');
    const tickAfterRight = await page.locator('[data-testid=tick]').textContent();
    for (const key of ['k', 'End', 't', 't']) await page.keyboard.press(key);
    await sleep(600);
    const alive = await page.evaluate(() => ({
      phase: document.querySelector('[data-testid=viewer]')?.dataset.phase,
      canvases: document.querySelectorAll('canvas').length,
      sceneFailures: document.querySelectorAll('.scene-failure').length,
      tick: document.querySelector('[data-testid=tick]')?.textContent,
      playDisabled: document.querySelector('[data-testid=play]')?.disabled,
      identity: document.querySelector('[data-testid=run-identity]')?.textContent ?? '',
    }));
    const newErrors = pageErrors.slice(errorsBefore);
    check(`${file}: the page survives (scene renders, no scene failure, no page errors)`, alive.phase === 'ready' && alive.canvases === 1 && alive.sceneFailures === 0 && newErrors.length === 0, `${JSON.stringify(alive)}; new page errors: ${newErrors.length ? newErrors.join(' | ') : 'none'}`);
    check(`${file}: the playhead stays inside the recorded ticks and the top bar names the status`, tickAfterRight === '0' && alive.tick === '0' && alive.playDisabled === (ticks === 0) && /CONTROLLER_CRASH/.test(alive.identity), `t = ${tickAfterRight} after Space, Right and ${alive.tick} after K, End; play disabled: ${alive.playDisabled}; ${alive.identity}`);
  }
}

// --- 5. Local files -------------------------------------------------------------------------------
const LOCAL_FIXTURE = 'engine-aborted-S-dev-nominal-001-crash-at-tick-1.cbr.jsonl.gz';
const LINKED_FIXTURE = 'engine-aborted-S-dev-nominal-001-crash-at-tick-0.cbr.jsonl.gz';
const BIG_FIXTURE = 'engine-dev-nominal-001-safe_static.cbr.jsonl.gz';
const FILE_INPUT = '[data-testid=replay-file-input]';

/**
 * The aborted-episode fixture with one byte of one record changed (the keyframe's `arrived` counter, 0 to 1), compressed
 * again: valid gzip, valid JSON, so the replay parses and the hash chain is what refuses it (at tick 0).
 */
export function tamperedCopy(gz) {
  const lines = gunzipSync(gz).toString('utf8').split('\n');
  const i = lines.findIndex((line) => line.includes('"type":"keyframe"'));
  if (i < 0 || !lines[i].includes('"arrived":0')) throw new Error('the fixture has no keyframe with "arrived":0 to change');
  lines[i] = lines[i].replace('"arrived":0', '"arrived":1');
  return gzipSync(lines.join('\n'));
}

/** The viewer's phase once the file just opened is on screen (its name is in the top bar) and its load is over. */
async function settleLocalFile(page, name, timeout) {
  await page.waitForFunction(
    (wanted) => document.querySelector('[data-testid=local-file]')?.textContent === wanted && ['ready', 'error'].includes(document.querySelector('[data-testid=viewer]')?.dataset.phase ?? ''),
    name,
    { timeout },
  );
  return page.evaluate(() => document.querySelector('[data-testid=viewer]').dataset.phase);
}

/** The address bar once the 300 ms address-bar sync has had time to run: a late write of `replay` would show up here. */
async function addressBar(page) {
  await sleep(700);
  return new URL(page.url());
}
const hasNoLink = (url) => !url.searchParams.has('replay') && url.search === '';
// A local file passes its own checks and is compared with no record: the badge says both, and never more.
const consistentLocalAborted = (badge) => badge.ok === 'true' && /^self-consistent \(1 keyframes?\) · local file$/.test(badge.text);

/** A. The gallery's button and its hidden input, with the aborted-episode fixture. */
/** Click an "Open replay file" button and hand `files` over through the system file chooser it opens. */
async function chooseFile(page, button, files) {
  const [chooser] = await Promise.all([page.waitForEvent('filechooser', { timeout: 10000 }), button.click()]);
  const opened = { multiple: chooser.isMultiple(), input: await chooser.element().getAttribute('data-testid'), accept: await chooser.element().getAttribute('accept') };
  await chooser.setFiles(files);
  return opened;
}
const chooserProblems = (opened) => (opened.multiple === false && opened.input === 'replay-file-input' && opened.accept === '.gz,.jsonl' ? null : `chooser ${JSON.stringify(opened)}`);

export async function localFileFromGallery({ page, base, root, check, shot }, pinned) {
  const fixture = path.join(root, 'test-fixtures', LOCAL_FIXTURE);
  const bound = bindScorerResult(pinned, LOCAL_FIXTURE, fixture);
  await page.goto(`${base}/?view=expert`);
  await page.locator('[data-testid=demo-card]').first().waitFor({ timeout: 10000 });
  const input = page.locator(`[data-testid=gallery] ${FILE_INPUT}`);
  const offered = {
    label: await page.locator('[data-testid=gallery] [data-testid=open-replay-file]').textContent({ timeout: 10000 }),
    type: await input.getAttribute('type', { timeout: 10000 }),
    accept: await input.getAttribute('accept'),
    visible: await input.isVisible(),
  };
  check('gallery: "Open replay file" is offered, backed by a hidden .gz/.jsonl file input', offered.label === 'Open replay file' && offered.type === 'file' && offered.accept === '.gz,.jsonl' && offered.visible === false, JSON.stringify(offered));

  // The button itself is clicked: it must open the system file chooser, and the file chosen there must open.
  const opened = await chooseFile(page, page.locator('[data-testid=gallery] [data-testid=open-replay-file]'), fixture);
  check('gallery: clicking "Open replay file" opens the system file chooser for one .gz/.jsonl file', chooserProblems(opened) === null, chooserProblems(opened) ?? JSON.stringify(opened));
  const phase = await settleLocalFile(page, LOCAL_FIXTURE, 90000);
  const badge = await readBadge(page);
  check(`${LOCAL_FIXTURE}: opened from a local file, the badge says self-consistent, not checked against any record`, bound.ok && phase === 'ready' && consistentLocalAborted(badge), `${bound.detail}; ${phase}; ${badge.text}`);
  await page.locator('[data-testid=summary-card]').waitFor({ timeout: 10000 }).catch(() => undefined);
  const card = await readCard(page);
  const notice = `CONTROLLER_CRASH: partial trace (1 / ${bound.header?.horizon} ticks). Counts cover recorded arrivals only.`;
  const problems = !card ? ['no summary card'] : !bound.entry ? ['no pinned scorer result'] : [...verdictProblems(card, bound.entry.result), ...countProblems(card, bound.entry.result)];
  check(`${LOCAL_FIXTURE}: opened from a local file, the summary card shows the aborted episode and agrees with the scorer`, problems.length === 0 && card.verdict === 'FAIL' && card.aborted === notice, problems.join('; ') || `${card.verdict}; "${card.aborted}"`);
  const name = await page.locator('[data-testid=local-file]').textContent();
  const url = await addressBar(page);
  check('a local file is named in the top bar and leaves no replay link in the address bar', name === LOCAL_FIXTURE && hasNoLink(url), `top bar "${name}"; address bar ${url.pathname}${url.search || ' (no query)'}`);
  await shot(page, '20-local-file.png');
}

/** B. The top bar's button over a replay opened by link; a tampered file is refused like the same bytes served by link. */
export async function localFileFromTopBar({ page, base, root, check, tempServed }) {
  const fixture = path.join(root, 'test-fixtures', LOCAL_FIXTURE);
  const tampered = tamperedCopy(readFileSync(fixture));
  const tamperedName = 'tampered-local-for-e2e.cbr.jsonl.gz';
  for (const [name, content] of [[LINKED_FIXTURE, readFileSync(path.join(root, 'test-fixtures', LINKED_FIXTURE))], [tamperedName, tampered]]) {
    const served = path.join(root, 'dist/demo', name);
    writeFileSync(served, content); // served like the other replays of this run; removed in run.mjs
    tempServed.push(served);
  }
  // What the tampered bytes get when they are opened by link.
  await openReplay(page, base, `/demo/${tamperedName}`, 90000);
  const byLink = { badge: await readBadge(page), overlay: await readOverlay(page) };

  await openReplay(page, base, `/demo/${LINKED_FIXTURE}&t=5&sel=seg:SMain0`, 90000); // a link with a selection
  const linked = new URL(page.url()).searchParams.get('replay');
  const selectionOf = () => page.locator('[data-testid=inspector]').getAttribute('data-selection');
  const selectionBefore = await selectionOf();
  const input = page.locator(`[data-testid=topbar] ${FILE_INPUT}`);
  // The top bar's button is clicked and the file handed over through the chooser it opens. A colour change just before
  // schedules a write of the link to the address bar 300 ms later; the file is opened before it is due.
  const [chooser] = await Promise.all([page.waitForEvent('filechooser', { timeout: 10000 }), page.locator('[data-testid=topbar] [data-testid=open-replay-file]').click()]);
  const opened = { multiple: chooser.isMultiple(), input: await chooser.element().getAttribute('data-testid'), accept: await chooser.element().getAttribute('accept') };
  await page.keyboard.press('c');
  await chooser.setFiles(fixture);
  const phase = await settleLocalFile(page, LOCAL_FIXTURE, 90000);
  const badge = await readBadge(page);
  const url = await addressBar(page);
  check('top bar: clicking "Open replay file" opens the system file chooser for one .gz/.jsonl file', chooserProblems(opened) === null, chooserProblems(opened) ?? JSON.stringify(opened));
  check('top bar: the file chosen replaces a replay opened by link and takes replay out of the address bar, even with a write of the link pending', linked === `/demo/${LINKED_FIXTURE}` && phase === 'ready' && consistentLocalAborted(badge) && hasNoLink(url), `before: replay=${linked}; after: ${phase}, ${badge.text}, address bar ${url.pathname}${url.search || ' (no query)'}`);
  const selectionAfter = await selectionOf();
  check("the link's selection is not applied to the file opened over it", selectionBefore === 'seg:SMain0' && selectionAfter === '', `selection before "${selectionBefore}", after "${selectionAfter}"`);

  await input.setInputFiles({ name: tamperedName, mimeType: 'application/gzip', buffer: tampered });
  const refused = await settleLocalFile(page, tamperedName, 90000);
  const byFile = { badge: await readBadge(page), overlay: await readOverlay(page) };
  const refusedUrl = await addressBar(page);
  const same = byFile.badge.text === byLink.badge.text && byFile.overlay?.message === byLink.overlay?.message;
  check('a tampered local file is refused with the badge and message the same bytes get by link', refused === 'error' && isRefusal(byFile.overlay) && isRefusal(byLink.overlay) && /^integrity: FAILED at tick 0 \(hash chain\)$/.test(byFile.badge.text) && same && hasNoLink(refusedUrl), `file: ${byFile.badge.text} | ${byFile.overlay?.message}; link: ${byLink.badge.text} | ${byLink.overlay?.message}`);

  await input.setInputFiles(fixture);
  const recovered = await settleLocalFile(page, LOCAL_FIXTURE, 90000);
  const again = await readBadge(page);
  check('after a refusal a good local file opens: self-consistent, and no refusal is left on screen', recovered === 'ready' && consistentLocalAborted(again) && (await page.locator('[data-testid=loading]').count()) === 0, `${recovered}; ${again.text}`);
}

/**
 * C. A local file replaces a load that is provably still in flight, and the earlier load never overtakes it. The earlier
 * load is a link whose request is held at the network (a route that does not answer), so the overlap is certain: the
 * page is still "loading" when the file is opened. The held answer is released only after the file is on screen; had the
 * link's load survived, its bytes would then verify and replace the file.
 */
export async function localFileReplacesLoad({ page, context, base, root, check }) {
  const linkPath = `/demo/${BIG_FIXTURE}`;
  const isLink = (url) => url.pathname === linkPath;
  const held = [];
  await context.route(isLink, (route) => {
    held.push(route);
  });
  try {
    await page.goto(`${base}/?replay=${linkPath}&view=expert`);
    const requested = await waitUntil(() => held.length >= 1, 20000);
    const phaseBefore = await page.evaluate(() => document.querySelector('[data-testid=viewer]')?.dataset.phase ?? null);
    const opened = await chooseFile(page, page.locator('[data-testid=topbar] [data-testid=open-replay-file]'), path.join(root, 'test-fixtures', LOCAL_FIXTURE));
    const phase = await settleLocalFile(page, LOCAL_FIXTURE, 90000);
    const badgeOnFile = await readBadge(page);
    // Release the link's bytes now. Its worker was terminated when the file was opened, so the browser has given up on
    // the request: fulfilling it may fail, which is fine; what matters is that nothing on screen changes.
    const bytes = readFileSync(path.join(root, 'public/demo', BIG_FIXTURE));
    const release = { fulfilled: 0, failed: [] };
    for (const route of held) {
      try {
        await route.fulfill({ status: 200, contentType: 'application/gzip', body: bytes });
        release.fulfilled++;
      } catch (error) {
        release.failed.push(String(error && error.message ? error.message : error).split('\n')[0]);
      }
    }
    await sleep(5000); // the big fixture verifies in about two seconds here: time enough for a surviving load to show
    const badge = await readBadge(page);
    const identity = (await page.locator('[data-testid=run-identity]').textContent()) ?? '';
    const name = await page.locator('[data-testid=local-file]').textContent();
    const url = await addressBar(page);
    check('a local file opened while a link is still loading (its request held at the network) replaces it, and the link cannot overtake it when its bytes arrive later', requested && phaseBefore === 'loading' && chooserProblems(opened) === null && phase === 'ready' && consistentLocalAborted(badgeOnFile) && consistentLocalAborted(badge) && name === LOCAL_FIXTURE && /crash-at-tick-1/.test(identity) && hasNoLink(url), `link request held: ${held.length}, page "${phaseBefore}" when the file was chosen; file: ${phase}, ${badgeOnFile.text}; link released: ${release.fulfilled} fulfilled, ${release.failed.length} failed (${release.failed.join('; ') || 'none'}); 5 s later: ${badge.text}, top bar "${name}" ${identity}, address bar ${url.pathname}${url.search || ' (no query)'}`);
  } finally {
    await context.unroute(isLink);
  }
}

/** D. A file dropped anywhere on the page. */
export async function droppedFiles({ page, base, root, check }) {
  const bytes = readFileSync(path.join(root, 'test-fixtures', LOCAL_FIXTURE));
  const tampered = tamperedCopy(bytes);
  const drop = (files) =>
    page.evaluate((list) => {
      const data = new DataTransfer();
      for (const { name, bytes: content } of list) data.items.add(new File([new Uint8Array(content)], name));
      document.body.dispatchEvent(new DragEvent('drop', { dataTransfer: data, bubbles: true, cancelable: true }));
    }, files.map(({ name, bytes: content }) => ({ name, bytes: [...content] })));

  await page.goto(`${base}/?view=expert`);
  await page.locator('[data-testid=demo-card]').first().waitFor({ timeout: 10000 });
  // Without a cancelled dragover the browser would navigate to the dropped file and the viewer would be lost.
  const dragover = await page.evaluate(() => {
    const prevented = (fill) => {
      const data = new DataTransfer();
      fill(data);
      const event = new DragEvent('dragover', { dataTransfer: data, bubbles: true, cancelable: true });
      document.body.dispatchEvent(event);
      return event.defaultPrevented;
    };
    return { file: prevented((d) => d.items.add(new File(['x'], 'x.cbr.jsonl'))), text: prevented((d) => d.setData('text/plain', 'not a file')) };
  });
  check('a dragged file is accepted for dropping anywhere on the page; dragged text is left to the browser', dragover.file === true && dragover.text === false, JSON.stringify(dragover));

  await drop([{ name: 'dropped.cbr.jsonl.gz', bytes }]);
  const phase = await settleLocalFile(page, 'dropped.cbr.jsonl.gz', 90000);
  const badge = await readBadge(page);
  const url = await addressBar(page);
  check('a dropped file opens: self-consistent, named in the top bar, no replay in the address bar', phase === 'ready' && consistentLocalAborted(badge) && hasNoLink(url), `${phase}; ${badge.text}; address bar ${url.pathname}${url.search || ' (no query)'}`);

  await drop([{ name: 'dropped-tampered.cbr.jsonl.gz', bytes: tampered }]);
  const refused = await settleLocalFile(page, 'dropped-tampered.cbr.jsonl.gz', 90000);
  const refusedBadge = await readBadge(page);
  check('a tampered file dropped on an open replay is refused with the hash-chain verdict', refused === 'error' && isRefusal(await readOverlay(page)) && /^integrity: FAILED at tick 0 \(hash chain\)$/.test(refusedBadge.text), `${refused}; ${refusedBadge.text}`);

  await drop([{ name: 'a.cbr.jsonl.gz', bytes }, { name: 'b.cbr.jsonl.gz', bytes }]);
  const several = await settleLocalFile(page, '2 files', 10000);
  const overlay = await readOverlay(page);
  check('two dropped files are refused, not guessed at', several === 'error' && isRefusal(overlay) && /one replay file/.test(overlay.message), `${several}; ${overlay?.message}`);
}

export async function localFiles(ctx, pinned) {
  await section(ctx.check, 'local file from the gallery', () => localFileFromGallery(ctx, pinned));
  await section(ctx.check, 'local file from the top bar', () => localFileFromTopBar(ctx));
  await section(ctx.check, 'local file replacing a load in flight', () => localFileReplacesLoad(ctx));
  await section(ctx.check, 'dropped files', () => droppedFiles(ctx));
}

/** Run one section; an exception becomes a failed check instead of hiding the sections after it. */
async function section(check, name, fn) {
  try {
    await fn();
  } catch (error) {
    check(`${name}: ran to completion`, false, String(error && error.message ? error.message : error).split('\n')[0]);
  }
}

export async function checkShellGaps(ctx) {
  const { root, results, check } = ctx;
  const pinned = JSON.parse(readFileSync(path.join(root, 'test-fixtures/scorer-results.json'), 'utf8'));
  const validatorSource = process.env.CB_VALIDATOR_SRC ?? path.join(root, '..', 'packages', 'cb-validator', 'src', 'cb_validator');
  results.scorer = { source: 'test-fixtures/scorer-results.json (tools/score-engine-replays.py)', validator: pinned.validator, validatorSource, replays: {} };
  await section(check, 'scorer pins', async () => {
    const stale = scorerSourceProblems(pinned.validator, validatorSource);
    check('the pinned scorer outputs were produced by the validator source in use (clean checkout holding the pinned tree, source digest)', stale.length === 0, stale.join('; ') || `validator tree ${pinned.validator.git_tree.slice(0, 9)}, source digest ${pinned.validator.source_digest.slice(0, 12)} at ${validatorSource}`);
  });
  await section(check, 'cross-origin links', () => refusedLinks(ctx));
  await section(check, 'missing replays', () => missingReplays(ctx));
  await section(check, 'engine demo parity', () => engineParity(ctx, pinned));
  await section(check, 'gallery verdicts', () => galleryVerdicts(ctx, pinned));
  await section(check, 'aborted episodes', () => abortedEpisodes(ctx, pinned));
  await localFiles(ctx, pinned); // each of its flows is a section of its own
}
