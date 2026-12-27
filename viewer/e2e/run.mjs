#!/usr/bin/env node
/**
 * Browser check for the viewer shell. Plain Node + the workspace browser gate's Playwright.
 *
 *   source ~/.cache/delta-browser-gate/env.sh && npm run build && node e2e/run.mjs
 *
 * Starts `vite preview` on a free localhost port for the duration of this script only, loads the
 * demo fixtures, asserts DOM state (integrity badge, timeline markers, summary card, jump-to-S1,
 * inspector, gallery, a tampered replay shows FAILED, refused cross-origin links, a missing replay, engine
 * demos against the independent scorer, aborted episodes, replays opened from a local file: see shell-gaps.mjs; the
 * simple screen, the default view: see simple-view.mjs; the gallery's pictures re-rendered: see gallery-pictures.mjs),
 * measures fps while playing,
 * writes screenshots to docs/screenshots/ and receipts to docs/scene-verification*.json, then stops the server.
 */
import { spawn } from 'node:child_process';
import { mkdirSync, writeFileSync, unlinkSync, readFileSync, existsSync } from 'node:fs';
import net from 'node:net';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { checkShellGaps } from './shell-gaps.mjs';
import { checkSimpleView } from './simple-view.mjs';

const here = path.dirname(fileURLToPath(import.meta.url));
const root = path.resolve(here, '..');
const shots = path.join(root, 'docs', 'screenshots');
mkdirSync(shots, { recursive: true });

const pwPath = process.env.PLAYWRIGHT_MODULE;
if (!pwPath) {
  console.error('PLAYWRIGHT_MODULE is not set; source ~/.cache/delta-browser-gate/env.sh first');
  process.exit(2);
}
const { chromium } = await import(pathToFileURL(pwPath).href);

const freePort = () =>
  new Promise((resolve, reject) => {
    const srv = net.createServer();
    srv.listen(0, '127.0.0.1', () => {
      const { port } = srv.address();
      srv.close(() => resolve(port));
    });
    srv.on('error', reject);
  });

import os from 'node:os';
const results = { ok: true, checks: [], fps: {}, screenshots: [], loadavg: os.loadavg(), cpus: os.cpus().length };
const check = (name, cond, detail = '') => {
  results.checks.push({ name, ok: !!cond, detail });
  if (!cond) results.ok = false;
  console.log(`${cond ? 'PASS' : 'FAIL'} ${name}${detail ? ` — ${detail}` : ''}`);
};
// Frame-rate targets are reported, not gated: headless SwiftShader fps on this shared 4-vCPU host
// depends on the load other lanes put on it (see results.loadavg).
const target = (name, cond, detail = '') => {
  results.checks.push({ name, ok: !!cond, target: !!cond, detail });
  console.log(`${cond ? 'MET ' : 'MISS'} ${name}${detail ? ` — ${detail}` : ''} [load ${results.loadavg.map((x) => x.toFixed(1)).join(' ')} on ${results.cpus} cpus]`);
};

const port = await freePort();
const base = `http://127.0.0.1:${port}`;
const server = spawn(process.execPath, [path.join(root, 'node_modules/vite/bin/vite.js'), 'preview', '--port', String(port), '--strictPort', '--host', '127.0.0.1'], {
  cwd: root,
  stdio: ['ignore', 'pipe', 'pipe'],
  env: { ...process.env, NO_COLOR: '1' },
});
const serverExit = new Promise(resolve => server.once('exit', resolve));
let serverLog = '';
server.stdout.on('data', (d) => (serverLog += d));
server.stderr.on('data', (d) => (serverLog += d));
const stopServer = () => {
  if (!server.killed) server.kill('SIGTERM');
};
process.on('exit', stopServer);
process.on('SIGINT', () => {
  stopServer();
  process.exit(130);
});

async function waitForServer() {
  // Up to 60 s: Vite can start slowly when the shared host is loaded.
  for (let i = 0; i < 600; i++) {
    try {
      const r = await fetch(base + '/');
      if (r.ok) return;
    } catch {
      /* not up yet */
    }
    await new Promise((r) => setTimeout(r, 100));
  }
  throw new Error(`vite preview did not start:\n${serverLog}`);
}

async function measureFps(page, seconds) {
  const session=process.env.PROFILE_SCENE?await page.context().newCDPSession(page):null;
  if(session){await session.send('Profiler.enable');await session.send('Profiler.start');}
  const fps=await page.evaluate((s)=>new Promise(resolve=>{
    let frames=0;const start=performance.now();
    const tick=()=>{frames++;if(performance.now()-start<s*1000)requestAnimationFrame(tick);else resolve(frames/((performance.now()-start)/1000));};requestAnimationFrame(tick);
  }),seconds);
  if(session){
    const {profile}=await session.send('Profiler.stop');await session.detach();
    const nodes=new Map(profile.nodes.map(n=>[n.id,n])),totals=new Map();
    profile.samples.forEach((id,i)=>{const n=nodes.get(id),key=n.callFrame.functionName+' '+n.callFrame.url;totals.set(key,(totals.get(key)||0)+profile.timeDeltas[i]);});
    console.log('CPU PROFILE',JSON.stringify([...totals].sort((a,b)=>b[1]-a[1]).slice(0,12)));
  }
  return fps;
}

async function shot(page, name) {
  await page.waitForTimeout(1200);
  if(await page.locator('canvas').count())await page.waitForFunction(()=>document.querySelector('canvas')?.dataset.cameraSettled==='true',null,{timeout:60000});
  const file = path.join(shots, name);
  await page.screenshot({ path: file });
  results.screenshots.push(file);
  console.log(`shot ${file}`);
}

const tamperedName = 'tampered-for-e2e.cbr.jsonl';
const tamperedPath = path.join(root, 'dist', 'demo', tamperedName);
// Files copied into dist/demo for this run (the tampered replay, the aborted fixtures); removed in `finally`.
const tempServed = [tamperedPath];

let browser;
process.on('SIGTERM', async()=>{stopServer();try{if(browser)await browser.close();}finally{process.exit(143);}});
try {
  await waitForServer();
  browser = await chromium.launch({
    headless: true,
    args: ['--disable-gpu-watchdog', '--disable-gpu-compositing', '--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist', '--disable-dev-shm-usage'],
  });
  // The built viewer carries a Content-Security-Policy without 'unsafe-eval', and Playwright's waitForFunction evaluates
  // its predicate with eval: this harness bypasses the policy. e2e/trust-csp.mjs runs the pages under the policy.
  const context = await browser.newContext({ viewport: { width: 1360, height: 860 }, deviceScaleFactor: 1, bypassCSP: true });
  const pageErrors = [];
  const openPage = async () => {
    const page = await context.newPage();
    page.on('pageerror', (e) => pageErrors.push(String(e)));
    page.on('console', (m) => {
      if (m.type() === 'error') pageErrors.push(`console.error: ${m.text()}`);
    });
    return page;
  };
  const page = await openPage();

  if (!process.env.SCENE_ONLY && !process.env.VIDEO_ONLY) {
  // --- Small fixture -------------------------------------------------------------------------
  // The checks of the expert screen open every link with view=expert (the simple screen is the default; see simple-view.mjs).
  await page.goto(`${base}/?debug&replay=/demo/synth-small-001.cbr.jsonl.gz&t=300&view=expert`);
  const badge = page.locator('[data-testid=topbar] [data-testid=integrity-badge]');
  await badge.and(page.locator('[data-ok=true]')).waitFor({ timeout: 90000 });
  const badgeText = await badge.textContent();
  check('the badge says the gallery replay is self-consistent and matches the gallery record', /^matches the gallery record \(\d+ keyframes\)$/.test(badgeText), badgeText);
  check('WebGL canvas present', (await page.locator('canvas').count()) === 1);

  const summary = page.locator('[data-testid=summary-card]');
  await summary.waitFor({ timeout: 5000 });
  const verdict = await page.locator('[data-testid=verdict]').textContent();
  check('summary card shows FAIL (S1 present)', verdict === 'FAIL', verdict);
  check('summary lists S1_HAZMAT_ZONE', (await page.locator('[data-testid=vio-S1_HAZMAT_ZONE]').count()) === 1);
  const s1Objective = await page.locator('[data-testid=objective-s1]').getAttribute('class');
  check('S1 objective row is marked fail', s1Objective === 'fail', s1Objective);
  await shot(page, '01-summary-card.png');

  const markers = page.locator('[data-testid=timeline-marker]');
  const markerCount = await markers.count();
  check('timeline markers exist', markerCount > 20, `${markerCount} markers`);
  const s1Markers = page.locator('[data-testid=timeline-marker][data-kind=s1]');
  const s1Count = await s1Markers.count();
  check('timeline has an S1 marker', s1Count >= 1, `${s1Count}`);
  const firstS1Tick = Number(await s1Markers.first().getAttribute('data-t'));

  const tickBefore = Number(await page.locator('[data-testid=tick]').textContent());
  await page.locator('[data-testid=jump-first-s1]').click();
  await page.waitForFunction((t) => document.querySelector('[data-testid=tick]')?.textContent === String(t), firstS1Tick, { timeout: 5000 });
  const tickAfter = Number(await page.locator('[data-testid=tick]').textContent());
  check('jump to first S1 moves the playhead', tickAfter === firstS1Tick && tickAfter !== tickBefore, `${tickBefore} -> ${tickAfter}`);
  check('summary closes after jump', (await summary.count()) === 0);
  const sel = await page.locator('[data-testid=inspector]').getAttribute('data-selection');
  check('inspector shows the violating item', /^item:\d+$/.test(sel ?? ''), sel ?? '');
  check('inspector history shows an ITEM decision source', (await page.locator('[data-testid=history] .src-ITEM').count()) >= 1);
  // URL sync is throttled (300 ms); wait for it.
  await page.waitForFunction(() => /sel=item/.test(location.href), null, { timeout: 5000 }).catch(() => undefined);
  check('URL carries t and selection', /[?&]t=\d+/.test(page.url()) && /sel=item/.test(page.url()), page.url());
  await page.waitForTimeout(300);
  await shot(page, '02-first-s1-inspector.png');

  // Keyboard: top-down toggle, K next event, speed.
  await page.keyboard.press('t');
  await page.waitForTimeout(400);
  await shot(page, '03-top-down.png');
  await page.keyboard.press('t');
  await page.keyboard.press('k');
  const tickK = Number(await page.locator('[data-testid=tick]').textContent());
  check('K jumps to the next event', tickK > firstS1Tick, `${firstS1Tick} -> ${tickK}`);
  await page.keyboard.press('j');
  const tickJ = Number(await page.locator('[data-testid=tick]').textContent());
  check('J jumps back to the previous event', tickJ < tickK, `${tickK} -> ${tickJ}`);

  // Click a fault marker: inspector shows the segment.
  await page.locator('[data-testid=timeline-marker][data-kind=fault]').first().click();
  const faultSel = await page.locator('[data-testid=inspector]').getAttribute('data-selection');
  check('fault marker selects the segment', /^seg:/.test(faultSel ?? ''), faultSel ?? '');
  check('segment panel reports FAULTED', (await page.locator('[data-testid=inspector-seg] .state-FAULTED').count()) >= 1);
  await shot(page, '04-fault-segment.png');

  // Rendering cost at rest, then play at 16x and measure fps over 5 s.
  await page.locator('[data-testid=scrub]').fill('200');
  await page.waitForTimeout(3000);
  results.fps.smallPaused = await measureFps(page, 2);
  console.log(`fps paused (small): ${results.fps.smallPaused.toFixed(1)}`);
  await page.locator('.speeds button', { hasText: '16×' }).click();
  await page.locator('[data-testid=play]').click();
  const fpsSmall = await measureFps(page, 5);
  results.fps.small = fpsSmall;
  const tickPlaying = Number(await page.locator('[data-testid=tick]').textContent());
  check('playback advances the tick', tickPlaying > 200, `t=${tickPlaying}`);
  target('fps >= 20 on the small fixture (target)', fpsSmall >= 20, `${fpsSmall.toFixed(1)} fps playing, ${results.fps.smallPaused.toFixed(1)} paused`);
  await shot(page, '05-playing.png');
  await page.locator('[data-testid=play]').click();
  check('metrics strip shows S1 count', (await page.locator('[data-testid=m-s1]').textContent()) !== null);

  // Destination colour mode.
  await page.keyboard.press('c');
  await page.waitForTimeout(300);
  await shot(page, '06-destination-colours.png');

  // --- Gallery -------------------------------------------------------------------------------
  await page.goto(`${base}/`);
  await page.locator('[data-testid=demo-card]').first().waitFor({ timeout: 10000 });
  const galleryIndex = JSON.parse(readFileSync(path.join(root, 'public/demo/index.json'), 'utf8')).replays;
  check('gallery lists the demo replays', (await page.locator('[data-testid=demo-card]').count()) === galleryIndex.length);
  // One section per day, in order of first appearance; each shows a picture that loads (scrolled into view: they are lazy).
  await page.evaluate(async () => {
    for (const img of document.querySelectorAll('[data-testid=day-picture]')) {
      img.scrollIntoView();
      await new Promise((r) => setTimeout(r, 50));
    }
    document.querySelector('[data-testid=gallery]').scrollTop = 0;
  });
  await page.waitForFunction(() => [...document.querySelectorAll('[data-testid=day-picture]')].every((i) => i.complete && i.naturalWidth > 0), null, { timeout: 30000 }).catch(() => undefined);
  const days = await page.evaluate(() => [...document.querySelectorAll('[data-testid=gallery-day]')].map((d) => ({ scenario: d.dataset.scenario, picture: d.querySelector('[data-testid=day-picture]')?.naturalWidth ?? 0 })));
  const expectedDays = [...new Set(galleryIndex.filter((e) => !(e.tags ?? []).includes('synthetic')).map((e) => e.scenario))];
  check('gallery groups the runs by day, in index order, each day with a picture that loaded', JSON.stringify(days.map((d) => d.scenario)) === JSON.stringify(expectedDays) && days.every((d) => d.picture === 960), JSON.stringify(days));
  await shot(page, '07-gallery.png');

  // --- Tampered replay shows FAILED ----------------------------------------------------------
  const srcLines = readFileSync(path.join(root, 'test-fixtures', 'synth-small-001.cbr.jsonl'), 'utf8').split('\n');
  const i = srcLines.findIndex((l) => l.startsWith('{"type":"tick","t":700,'));
  srcLines[i] = srcLines[i].replace('"rf":[]', '"rf":[424242]');
  writeFileSync(tamperedPath, srcLines.join('\n'));
  await page.goto(`${base}/?debug&replay=/demo/${tamperedName}&t=10&view=expert`);
  await badge.and(page.locator('[data-ok=false]')).waitFor({ timeout: 90000 });
  const failText = await badge.textContent();
  check('tampered replay shows FAILED at tick 700', /FAILED at tick 700/.test(failText), failText);
  await shot(page, '08-integrity-failed.png');

  // --- Refused links, missing replays, scorer parity of the engine demos, aborted episodes ----------
  await checkShellGaps({ page, context, base, root, results, check, shot, tempServed, pageErrors });

  // --- The simple screen (the default view) ---------------------------------------------------
  await checkSimpleView({ page, context, base, root, results, check, shot, tempServed, pageErrors });

  // --- Shift-extreme fixture -----------------------------------------------------------------
  await page.goto(`${base}/?debug&replay=/demo/synth-shift-extreme-001.cbr.jsonl.gz&t=900&view=expert`);
  await badge.and(page.locator('[data-ok=true]')).waitFor({ timeout: 180000 });
  check('shift-extreme replay is self-consistent and matches the gallery record', (await badge.getAttribute('data-ok')) === 'true' && /^matches the gallery record \(\d+ keyframes\)$/.test(await badge.textContent()), await badge.textContent());
  await page.locator('[data-testid=close-summary]').click();
  const inSystem = Number(await page.locator('[data-testid=m-insystem]').textContent());
  check('shift-extreme has a large in-system count at t=900', inSystem >= 150, `${inSystem} items`);
  await page.waitForTimeout(3000);
  results.fps.largePaused = await measureFps(page, 2);
  console.log(`fps paused (large): ${results.fps.largePaused.toFixed(1)}`);
  await page.locator('.speeds button', { hasText: '16×' }).click();
  await page.locator('[data-testid=play]').click();
  const fpsLarge = await measureFps(page, 5);
  results.fps.large = fpsLarge;
  results.extremeRender=await page.locator('canvas').evaluate(c=>({...c.dataset,width:c.width,height:c.height}));
  check('extreme draw calls <= 100',Number(results.extremeRender.drawCalls)<=100,JSON.stringify(results.extremeRender));
  target('fps >= 20 on the shift-extreme fixture (target)', fpsLarge >= 20, `${fpsLarge.toFixed(1)} fps playing, ${results.fps.largePaused.toFixed(1)} paused`);
  await page.locator('[data-testid=play]').click();
  await page.waitForTimeout(300);
  await shot(page, '09-shift-extreme.png');

  }
  if(!process.env.SHELL_ONLY){
    const { checkEngineScene } = await import('./scene-check.mjs');
    await checkEngineScene({ page, browser, base, root, results, check, target, shot, measureFps });
    if (!process.env.VIDEO_ONLY && !process.env.PERF_ONLY) {
      const { checkGalleryPictures } = await import('./gallery-pictures.mjs');
      await checkGalleryPictures({ browser, base, root, check, results });
      const { checkGraphics } = await import('./graphics.mjs');
      // Recording closes the scene page. A new tab also gives the preferences test a fresh session.
      if (!page.isClosed()) await page.close();
      await checkGraphics({ page: await openPage(), base, check, results, shot });
    }
  }

  check('no uncaught page errors', pageErrors.length === 0, pageErrors.slice(0, 3).join(' | '));
} catch (e) {
  results.ok = false;
  results.error = String(e && e.stack ? e.stack : e);
  console.error(results.error);
} finally {
  if (browser) await browser.close();
  stopServer();
  await Promise.race([serverExit, new Promise(resolve=>setTimeout(resolve,3000))]);
  if(server.exitCode===null&&server.signalCode===null){server.kill('SIGKILL');await serverExit;}
  results.serverStopped=server.exitCode!==null||server.signalCode!==null;
  for (const served of tempServed) if (existsSync(served)) unlinkSync(served);
  results.phase=process.env.SHELL_ONLY?'shell':process.env.VIDEO_ONLY?'video':process.env.SCENE_ONLY?'scene':'all';
  const performanceChecks=results.checks.filter(c=>'target' in c);
  results.performanceTargetMet=performanceChecks.length?performanceChecks.every(c=>c.target):null;
  writeFileSync(path.join(here, 'results.json'), JSON.stringify(results, null, 2));
  writeFileSync(path.join(root, 'docs/scene-verification.json'), JSON.stringify(results, null, 2));
  writeFileSync(path.join(root, `docs/scene-verification-${results.phase}.json`), JSON.stringify(results, null, 2));
  console.log(`\n${results.ok ? 'FUNCTIONAL CHECKS PASSED' : 'CHECKS FAILED'}; performance targets ${results.performanceTargetMet===null?'NOT MEASURED':results.performanceTargetMet?'MET':'MISSED'}; fps small=${results.fps.small?.toFixed(1)} large=${results.fps.large?.toFixed(1)}`);
  process.exit(results.ok ? 0 : 1);
}
