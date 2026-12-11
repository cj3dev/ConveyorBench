/**
 * Browser check of the trust badge and of the built viewer's Content-Security-Policy. Standalone: it serves dist/ with
 * `vite preview`, drives Chromium (software WebGL) and stops both in `finally`.
 *
 *   npm run build
 *   source ~/.cache/delta-browser-gate/env.sh
 *   agent-build-scope.sh -- node e2e/trust-csp.mjs
 *
 * Unlike e2e/run.mjs, the browser context here does NOT bypass the policy, so every page below runs under the CSP that
 * dist/index.html carries; waits use locators (Playwright's waitForFunction needs eval, which the policy forbids).
 *
 * What it checks, as rendered text and drawn paths:
 *  - a gallery replay opened from the gallery: "Matches the gallery record" beside the check in a shield, the known
 *    "Played by" label;
 *  - a forged replay (the naive demo with another controller name and a hidden-split scenario id, every hash sealed
 *    again with tools/canon.mjs) opened as a local file: "Self-consistent", "Local file: not checked against any
 *    record", the raw name "as stated in the file", no "unseen", no shield;
 *  - the same forged bytes served under a gallery entry's name: the red "Does not match the gallery record";
 *  - the same bytes by a same-origin link outside the gallery: "Not a gallery file: not checked against any record";
 *  - a missing replay and a data: link: "Not checked";
 *  - under the policy: no violation on the gallery, the simple screen or the expert screen; the worker, WebGL, the
 *    stylesheet, the pictures and the font load; an inline script, eval and a cross-origin fetch are blocked.
 *
 * FORGED=<file> uses that forged replay instead of making one; OUT=<dir> is where trust-gallery.png and
 * trust-local-file.png go (default e2e/shots).
 */
import { spawn } from 'node:child_process';
import { mkdirSync, readFileSync } from 'node:fs';
import net from 'node:net';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { gunzipSync, gzipSync } from 'node:zlib';
import { canonicalHash, chainHash, footerSeal } from '../tools/canon.mjs';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const NAIVE = 'engine-dev-disrupt-004-naive.cbr.jsonl.gz';
const SHIELD = 'M8 1.8l5 1.9v3.9c0 3.1-2.1 5.4-5 6.6-2.9-1.2-5-3.5-5-6.6V3.7z';
const RING = 'M8 2.2a5.8 5.8 0 1 0 0 11.6a5.8 5.8 0 0 0 0-11.6z';
const MARKS = { shield: [SHIELD, 'M5.7 8l1.6 1.6 3-3.2'], 'shield-off': [SHIELD, 'M6.2 6.2l3.6 3.6M9.8 6.2l-3.6 3.6'], info: [RING, 'M8 7.4v3.3M8 5.2v.1'], unchecked: [RING, 'M5.6 8h4.8'], pending: [RING, 'M8 4.9V8l2 1.3'] };
const drawn = (paths) => Object.keys(MARKS).find((name) => MARKS[name].join('|') === paths.join('|')) ?? `unknown(${paths.join('|')})`;

/** What anyone can do with the public algorithm: edit the header of a replay and seal every record again. */
export function forge(gz) {
  const records = gunzipSync(gz).toString('utf8').trim().split('\n').map((line) => JSON.parse(line));
  records[0].controller.name = 'claude-code-opus-5-5';
  records[0].scenario_id = 'S-hidden-id-disrupt-004';
  let h = canonicalHash(records[0]);
  for (const r of records.slice(1)) {
    if (r.type === 'footer') {
      r.fingerprint = h;
      delete r.seal;
      r.seal = footerSeal(r); // unkeyed like the chain: a forger recomputes it too
      continue;
    }
    delete r.h;
    r.h = chainHash(h, r);
    h = r.h;
  }
  return gzipSync(records.map((r) => JSON.stringify(r)).join('\n'));
}

async function main() {
  if (!process.env.PLAYWRIGHT_MODULE) throw new Error('Source ~/.cache/delta-browser-gate/env.sh first');
  const { chromium } = await import(pathToFileURL(process.env.PLAYWRIGHT_MODULE).href);
  const outDir = path.resolve(process.env.OUT ?? path.join(root, 'e2e/shots'));
  mkdirSync(outDir, { recursive: true });
  const forged = process.env.FORGED ? readFileSync(process.env.FORGED) : forge(readFileSync(path.join(root, 'public/demo', NAIVE)));
  const policy = /<meta http-equiv="Content-Security-Policy" content="([^"]*)"/.exec(readFileSync(path.join(root, 'dist/index.html'), 'utf8'))?.[1]?.replace(/&#39;/g, "'") ?? null;

  let failed = 0;
  const check = (name, ok, detail = '') => {
    if (!ok) failed++;
    console.log(`${ok ? 'PASS' : 'FAIL'} ${name}${detail ? ` — ${detail}` : ''}`);
  };

  const port = await new Promise((resolve, reject) => {
    const s = net.createServer();
    s.listen(0, '127.0.0.1', () => {
      const { port: p } = s.address();
      s.close(() => resolve(p));
    });
    s.on('error', reject);
  });
  const base = `http://127.0.0.1:${port}`;
  const server = spawn(process.execPath, [path.join(root, 'node_modules/vite/bin/vite.js'), 'preview', '--port', String(port), '--strictPort', '--host', '127.0.0.1'], { cwd: root, stdio: ['ignore', 'pipe', 'pipe'] });
  const exited = new Promise((resolve) => server.once('exit', resolve));
  let browser;
  try {
    for (let i = 0; i < 600; i++) {
      try {
        if ((await fetch(`${base}/`)).ok) break;
      } catch {
        /* not up yet */
      }
      await new Promise((r) => setTimeout(r, 100));
    }
    check('dist/index.html carries the policy, without unsafe script sources', policy !== null && /default-src 'none'/.test(policy) && /script-src 'self'(;|$)/.test(policy) && !/unsafe-eval/.test(policy) && !/script-src[^;]*unsafe-inline/.test(policy), String(policy));

    browser = await chromium.launch({ headless: true, args: ['--disable-gpu-watchdog', '--disable-gpu-compositing', '--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist', '--disable-dev-shm-usage'] });
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 1 }); // no bypassCSP
    const problems = [];
    page.on('pageerror', (e) => problems.push(`pageerror: ${e}`));
    page.on('console', (m) => {
      if (m.type() === 'error' || /Content Security Policy|Refused to/.test(m.text())) problems.push(`console.${m.type()}: ${m.text()}`);
    });
    await page.addInitScript(() => {
      window.__csp = [];
      document.addEventListener('securitypolicyviolation', (e) => window.__csp.push(`${e.effectiveDirective} blocked ${e.blockedURI || 'inline'}`));
    });

    const read = () =>
      page.evaluate(() => {
        const q = (s) => document.querySelector(s);
        const t = (s) => q(s)?.textContent ?? null;
        const badge = q('[data-testid=simple-topbar] [data-testid=integrity-badge]') ?? q('[data-testid=topbar] [data-testid=integrity-badge]');
        const note = badge?.querySelector('[data-testid=badge-note]');
        return {
          phase: q('[data-testid=viewer]')?.dataset.phase ?? null,
          title: t('[data-testid=run-title]'),
          titleHint: q('[data-testid=run-title]')?.title ?? null,
          playedBy: t('[data-testid=played-by]'),
          playedByHint: q('[data-testid=played-by]')?.title ?? null,
          localFile: t('[data-testid=simple-local-file]'),
          word: badge?.querySelector('[data-testid=badge-word]')?.textContent ?? null,
          note: note?.textContent ?? null,
          noteShown: note ? getComputedStyle(note).display !== 'none' : null,
          state: badge?.dataset.state ?? null,
          tone: badge?.className ?? null,
          hint: badge?.title ?? null,
          text: badge?.textContent ?? null,
          paths: [...(badge?.querySelectorAll('svg path') ?? [])].map((p) => p.getAttribute('d')),
          webgl: (() => {
            const c = q('canvas');
            return c ? !!(c.getContext('webgl2') || c.getContext('webgl')) : false;
          })(),
          violations: [...window.__csp],
        };
      });
    const settle = async (timeout = 240000) => {
      await page.locator('[data-testid=viewer][data-phase=ready], [data-testid=viewer][data-phase=error]').waitFor({ timeout });
      if (await page.locator('canvas').count()) await page.locator('canvas[data-camera-settled=true]').waitFor({ timeout: 120000 }).catch(() => undefined);
      await page.waitForTimeout(1500);
      return read();
    };
    const link = (file, extra = '') => `${base}/?replay=${encodeURIComponent(file)}${extra}`;
    const clean = (s) => (s.violations.length === 0 ? '' : ` CSP: ${s.violations.join('; ')}`);

    // The gallery page.
    await page.goto(`${base}/`);
    await page.locator('[data-testid=demo-card]').first().waitFor({ timeout: 30000 });
    await page.waitForTimeout(800);
    const gallery = await page.evaluate(() => ({
      line: document.querySelector('[data-testid=gallery-checked]')?.textContent?.trim() ?? null,
      linePaths: [...document.querySelectorAll('[data-testid=gallery-checked] svg path')].map((p) => p.getAttribute('d')),
      text: document.body.innerText,
      pictures: [...document.querySelectorAll('img[data-testid=day-picture]')].map((i) => i.complete && i.naturalWidth > 0),
      styled: getComputedStyle(document.querySelector('.gallery')).display,
      violations: [...window.__csp],
    }));
    check('gallery: says what opening a listed run compares, beside a dot, and claims no check it cannot make', gallery.line === 'A run opened from this list is compared byte for byte with the file this gallery lists. A file you open yourself is compared with nothing.' && gallery.linePaths.join('|') === 'M8 8h.01' && !/verif|tamper|altered/i.test(gallery.text), `${gallery.line} [${gallery.linePaths}]`);
    check('gallery under the policy: styled, pictures loaded, no violation', gallery.pictures.length > 0 && gallery.pictures.every(Boolean) && gallery.violations.length === 0, `${gallery.pictures.length} pictures; ${gallery.violations.join('; ') || 'no violations'}`);

    // A gallery replay, opened from the gallery.
    await page.locator(`[data-testid=demo-card][data-file="${NAIVE}"]`).click();
    const listed = await settle();
    check('gallery replay: "Matches the gallery record" beside the check in a shield, green', listed.phase === 'ready' && listed.word === 'Matches the gallery record' && listed.note === null && listed.state === 'matches-record' && drawn(listed.paths) === 'shield' && listed.tone === 'badge badge-ok' && listed.hint.startsWith('This is byte-for-byte the file listed in this gallery. matches the gallery record (60 keyframes)'), `${drawn(listed.paths)} "${listed.word}" [${listed.tone}] (${listed.hint})`);
    check('gallery replay: the known "Played by" label and the plain title', listed.playedBy === 'Played by: Naive program (hand-written, ignores safety)' && listed.title === 'Breakdown day 4', `${listed.title}; ${listed.playedBy}`);
    check('gallery replay under the policy: worker ran, WebGL context, no violation', listed.phase === 'ready' && listed.webgl && listed.violations.length === 0, `webgl ${listed.webgl};${clean(listed) || ' no violations'}`);
    await page.screenshot({ path: path.join(outDir, 'trust-gallery.png') });

    await page.goto(link(`/demo/${NAIVE}`, '&t=300&view=expert'));
    const expert = await settle();
    const markers = await page.locator('[data-testid=timeline-marker]').count();
    check('expert screen: the badge says what was checked and compared; timeline drawn; no violation', expert.text === 'matches the gallery record (60 keyframes)' && expert.tone === 'badge badge-ok' && markers > 0 && expert.violations.length === 0, `"${expert.text}"; ${markers} markers;${clean(expert) || ' no violations'}`);

    // The forged replay as a local file.
    await page.goto(`${base}/`);
    await page.locator('[data-testid=demo-card]').first().waitFor({ timeout: 30000 });
    await page.locator('[data-testid=gallery] [data-testid=replay-file-input]').setInputFiles({ name: 'f2-forged-resealed.cbr.jsonl.gz', mimeType: 'application/gzip', buffer: forged });
    await page.locator('[data-testid=simple-local-file]').waitFor({ timeout: 30000 });
    const local = await settle();
    check('forged local file: "Self-consistent" beside the neutral mark, with "Local file: not checked against any record"; no shield, not green', local.phase === 'ready' && local.word === 'Self-consistent' && local.note === 'Local file: not checked against any record' && local.noteShown === true && local.state === 'self-consistent' && drawn(local.paths) === 'info' && !local.paths.includes(SHIELD) && local.tone === 'badge badge-neutral', `${drawn(local.paths)} "${local.word}" / "${local.note}" [${local.tone}] (${local.hint})`);
    check('forged local file: the name and the day are only the file\'s word', local.playedBy === 'Played by: claude-code-opus-5-5 (as stated in the file)' && local.title === 'Breakdown day 4 (hidden-id, as stated in the file)' && !/unseen|Claude Code|AI-written/.test(`${local.title} ${local.playedBy}`), `${local.title}; ${local.playedBy} (${local.playedByHint})`);
    await page.screenshot({ path: path.join(outDir, 'trust-local-file.png') });

    // The forged bytes under a gallery entry's name.
    await page.route(`**/demo/${NAIVE}`, (route) => route.fulfill({ status: 200, contentType: 'application/gzip', body: forged }));
    await page.goto(link(`/demo/${NAIVE}`));
    const mismatch = await settle();
    await page.unroute(`**/demo/${NAIVE}`);
    check('other bytes under a gallery name: the red "Does not match the gallery record" beside a crossed shield, and no label from the gallery', mismatch.phase === 'ready' && mismatch.word === 'Does not match the gallery record' && mismatch.state === 'record-mismatch' && drawn(mismatch.paths) === 'shield-off' && mismatch.tone === 'badge badge-fail' && mismatch.hint.startsWith('Warning: this is not the file listed in this gallery.') && mismatch.playedBy === 'Played by: claude-code-opus-5-5 (as stated in the file)' && !/unseen/.test(mismatch.title), `${drawn(mismatch.paths)} "${mismatch.word}" [${mismatch.tone}]; ${mismatch.title}; ${mismatch.playedBy}`);

    // The forged bytes by a same-origin link outside the gallery.
    await page.route('**/demo/not-listed.cbr.jsonl.gz', (route) => route.fulfill({ status: 200, contentType: 'application/gzip', body: forged }));
    await page.goto(link('/demo/not-listed.cbr.jsonl.gz'));
    const unlisted = await settle();
    check('a link outside the gallery: "Self-consistent", "Not a gallery file: not checked against any record"', unlisted.phase === 'ready' && unlisted.word === 'Self-consistent' && unlisted.note === 'Not a gallery file: not checked against any record' && drawn(unlisted.paths) === 'info' && unlisted.playedBy === 'Played by: claude-code-opus-5-5 (as stated in the file)', `${drawn(unlisted.paths)} "${unlisted.word}" / "${unlisted.note}"; ${unlisted.playedBy}`);

    // Refusals before any check.
    await page.goto(link('/demo/missing.cbr.jsonl.gz'));
    const missing = await settle(60000);
    check('a missing replay: "Not checked" beside a dash in a ring', missing.phase === 'error' && missing.word === 'Not checked' && drawn(missing.paths) === 'unchecked' && missing.tone === 'badge badge-fail', `${drawn(missing.paths)} "${missing.word}" (${missing.hint})`);
    await page.goto(link('data:application/json,{}'));
    const dataLink = await settle(60000);
    check('a data: link is refused by its scheme, before any request', dataLink.phase === 'error' && dataLink.word === 'Not checked' && /data: links are not opened/.test(dataLink.hint ?? ''), `${dataLink.word} (${dataLink.hint})`);

    // The policy is enforced, not merely present.
    const enforced = await page.evaluate(async () => {
      window.__csp.length = 0;
      const s = document.createElement('script');
      s.textContent = 'window.__inlineRan = true';
      document.head.appendChild(s);
      let crossOrigin = 'not blocked';
      try {
        await fetch('http://127.0.0.2:9/x');
      } catch (e) {
        crossOrigin = String(e);
      }
      await new Promise((r) => setTimeout(r, 300));
      // In a task of the page's own (a devtools evaluation is itself exempt from the eval rule).
      let evalBlocked = false;
      try {
        window.eval('1');
      } catch {
        evalBlocked = true;
      }
      return { inlineRan: window.__inlineRan === true, evalBlocked, crossOrigin, violations: [...window.__csp] };
    });
    check('the policy blocks an inline script, eval and a fetch to another origin', !enforced.inlineRan && enforced.evalBlocked && enforced.crossOrigin !== 'not blocked' && enforced.violations.some((v) => v.startsWith('script-src')) && enforced.violations.some((v) => v.startsWith('connect-src')), JSON.stringify(enforced));
    const real = problems.filter((p) => !/missing\.cbr|127\.0\.0\.2|__inlineRan|unsafe-eval|inline script|404/.test(p));
    check('no page error and no unexpected console error', real.length === 0, real.join(' | ') || `${problems.length} expected messages (the 404 and the three blocked probes)`);
  } finally {
    await browser?.close();
    server.kill('SIGTERM');
    await exited;
  }
  console.log(failed === 0 ? 'trust-csp: all checks passed' : `trust-csp: ${failed} check(s) FAILED`);
  process.exitCode = failed === 0 ? 0 : 1;
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) await main();
