/** Additional scene-only QA. Run through agent-build-scope.sh after the production e2e.
 * Uses Vite's module endpoint to set the existing store, without a production debug API.
 * Writes screenshots only; its temporary server and browser are closed in finally.
 */
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir, loadavg } from 'node:os';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { createServer } from 'vite';

if (loadavg()[0] >= 6) throw new Error('Wait for load average below 6 before browser QA');
if (!process.env.PLAYWRIGHT_MODULE) throw new Error('Source ~/.cache/delta-browser-gate/env.sh first');
const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
const cache = await mkdtemp(path.join(tmpdir(), 'cb-scene-look-'));
const { chromium } = await import(pathToFileURL(process.env.PLAYWRIGHT_MODULE).href);
let server, browser;
try {
  server = await createServer({ root, cacheDir: cache, server: { host: '127.0.0.1', port: 0 } });
  await server.listen();
  const base = server.resolvedUrls.local[0];
  browser = await chromium.launch({ headless: true, args: ['--disable-gpu-watchdog', '--disable-gpu-compositing', '--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist', '--disable-dev-shm-usage'] });
  const page = await browser.newPage({ viewport: { width: 1360, height: 860 }, deviceScaleFactor: 1 });
  const errors = [];
  page.on('pageerror', e => errors.push(String(e)));
  page.on('console', m => { if (m.type() === 'error') errors.push(m.text()); });
  const check = (condition, name) => { if (!condition) throw new Error(name); console.log('PASS', name); };
  const set = value => page.evaluate(async value => {
    const { useViewer } = await import('/src/store.ts');
    useViewer.setState(value);
  }, value);
  const seek = tick => page.evaluate(async tick => {
    const { useViewer } = await import('/src/store.ts');
    useViewer.getState().seek(tick);
  }, tick);
  // What a click on the first timeline marker of a kind does on the expert screen (pause, seek, select the recorded
  // entity), through the store: the simple screen has no timeline, so the marker cannot be clicked there.
  const jumpTo = kind => page.evaluate(async kind => {
    const { useViewer } = await import('/src/store.ts');
    const s = useViewer.getState();
    const e = s.index.events.find(e => e.kind === kind);
    if (!e) throw new Error(`no recorded ${kind} event`);
    s.pause();
    s.seek(e.t);
    if (e.anchor && e.anchor.kind !== 'dest' && e.anchor.kind !== 'dock') s.select(e.anchor);
  }, kind);
  const settle = async () => {
    await page.waitForTimeout(1500);
    await page.waitForFunction(() => document.querySelector('canvas')?.dataset.cameraSettled === 'true', null, { timeout: 60000 });
  };
  const shot = async name => { await settle(); await page.screenshot({ path: path.join(root, 'docs/screenshots', name) }); };
  const labels = () => page.locator('.plant-label').evaluateAll(nodes => nodes.filter(n => getComputedStyle(n).display !== 'none').map(n => n.textContent));
  const load = async file => {
    await page.goto(`${base}?debug&replay=/demo/${file}.cbr.jsonl.gz&t=451`);
    await page.locator('[data-testid=integrity-badge][data-ok=true]').first().waitFor({ timeout: 180000 });
    await set({ summaryOpen: false, selection: null });
  };
  await load('engine-dev-disrupt-004-naive');
  for (const uiMode of ['expert', 'simple']) {
    await set({ uiMode, selection: null, viewMode: '3d', colorMode: 'status' });
    await seek(451);
    await shot(`21-${uiMode}-overview.png`);
    const visible = await labels();
    check(visible.length > 0, `${uiMode}: labels render`);
    if (uiMode === 'simple') {
      const dests = await page.evaluate(async () => (await import('/src/store.ts')).useViewer.getState().replay.header.destinations.map(d => d.id));
      check(visible.every(text => dests.includes(text)), 'simple: only recorded short destinations without selection');
    }
    await set({ colorMode: 'destination', viewMode: 'top' });
    await shot(`22-${uiMode}-destinations.png`);
    await set({ viewMode: '3d', colorMode: 'status' });
    for (const kind of ['stuck', 'fault']) {
      await jumpTo(kind);
      await shot(`23-${uiMode}-${kind}.png`);
      if (uiMode === 'simple') check((await labels()).some(t => /^(Belt|Switch) /.test(t)), `simple: selected ${kind} has a label`);
    }
    await jumpTo('s1');
    await shot(`24-${uiMode}-parcel.png`);
    if (uiMode === 'simple') check((await labels()).some(t => /^Parcel #/.test(t)), 'simple: selected parcel has a label');
  }
  await load('synth-small-001');
  for (const uiMode of ['expert', 'simple']) {
    await set({ uiMode });
    await jumpTo('lockout');
    await shot(`25-${uiMode}-maintenance.png`);
  }
  for (const [fixture, tick] of [['engine-dev-disrupt-004-naive', 420], ['synth-shift-extreme-001', 588]]) {
    await load(fixture);
    for (const uiMode of ['expert', 'simple']) {
      await set({ uiMode, selection: null, speed: 16, colorMode: 'status', viewMode: '3d' });
      await seek(tick); await settle();
      await set({ playing: true });
      const fps = await page.evaluate(() => new Promise(resolve => {
        const start = performance.now(); let count = 0;
        const frame = () => { count++; const elapsed = performance.now() - start; if (elapsed >= 8000) resolve(count * 1000 / elapsed); else requestAnimationFrame(frame); };
        requestAnimationFrame(frame);
      }));
      await set({ playing: false });
      const calls = Number(await page.locator('canvas').getAttribute('data-draw-calls'));
      check(calls <= 100, `${uiMode} ${fixture}: ${calls} draw calls`);
      console.log('FPS', uiMode, fixture, fps, 'load', loadavg());
    }
  }
  check(errors.length === 0, `no browser errors: ${errors.join('; ')}`);
} finally {
  if (browser) await browser.close();
  if (server) await server.close();
  await rm(cache, { recursive: true, force: true });
}
