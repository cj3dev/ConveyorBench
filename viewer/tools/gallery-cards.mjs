/**
 * What the gallery shows of each run, read from the replay by the viewer itself: the day (the header's scenario id), who
 * played (the header's controller name), the goals the summary card counts, and a picture of the plant.
 *
 *   source ~/.cache/delta-browser-gate/env.sh
 *   agent-build-scope.sh -- node tools/gallery-cards.mjs [--demo DIR] [--only FILE,FILE]
 *
 * DIR (default public/demo) holds index.json and the replays. Each entry gains `scenario`, `controller`, `goals`,
 * `thumb: { file, t, replay_sha256, sha256 }` and `record: { sha256, content_sha256 }`: the picture is
 * DIR/thumbs/<replay name>.jpg, `t` its tick, `replay_sha256` the SHA-256 of the replay bytes it was rendered from and
 * `sha256` that of the JPEG; `record` holds the SHA-256 of the replay file and of its text (after gzip decompression),
 * which the viewer compares a loaded replay with before it says "Matches the gallery record". The tick and the
 * frame follow tools/gallery-frame.mjs. src/ui/gallery-index.test.ts recomputes the facts from the replay bytes and checks
 * the picture's name and hashes; e2e/gallery-pictures.mjs re-renders each committed picture and compares. Software GL
 * (the build host has no GPU); the temporary Vite server and browser are closed in finally.
 */
import { createHash } from 'node:crypto';
import { mkdir, mkdtemp, readFile, rm, symlink, writeFile } from 'node:fs/promises';
import { loadavg, tmpdir } from 'node:os';
import { gunzipSync } from 'node:zlib';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { createServer } from 'vite';
import { FRAME, pictureTick, renderFrame } from './gallery-frame.mjs';

const args = process.argv.slice(2);
const opt = (name) => {
  const i = args.indexOf(name);
  return i >= 0 ? args[i + 1] : undefined;
};
const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const demo = path.resolve(opt('--demo') ?? path.join(root, 'public/demo'));
const only = opt('--only')?.split(',');
const sha256 = (bytes) => createHash('sha256').update(bytes).digest('hex');
/**
 * The gallery's record of a replay, which the viewer compares a loaded replay with (src/record.ts): the digest of the
 * file's bytes and the digest of its text (the bytes after gzip decompression; a server may send the file either way).
 */
export const recordOf = (bytes) => ({ sha256: sha256(bytes), content_sha256: sha256(bytes[0] === 0x1f && bytes[1] === 0x8b ? gunzipSync(bytes) : bytes) });

if (loadavg()[0] >= 6) throw new Error('Wait for load average below 6 before rendering');
if (!process.env.PLAYWRIGHT_MODULE) throw new Error('Source ~/.cache/delta-browser-gate/env.sh first');

const indexPath = path.join(demo, 'index.json');
const index = JSON.parse(await readFile(indexPath, 'utf8'));
const entries = index.replays.filter((e) => !only || only.includes(e.file));
if (only && entries.length !== only.length) throw new Error(`not in ${indexPath}: ${only.filter((f) => !entries.some((e) => e.file === f))}`);

const work = await mkdtemp(path.join(tmpdir(), 'cb-gallery-cards-'));
const { chromium } = await import(pathToFileURL(process.env.PLAYWRIGHT_MODULE).href);
let server, browser;
try {
  // The viewer's own source, serving DIR as /demo/ (a link in an otherwise empty public directory).
  await mkdir(path.join(work, 'public'));
  await symlink(demo, path.join(work, 'public/demo'));
  server = await createServer({ root, publicDir: path.join(work, 'public'), cacheDir: path.join(work, 'vite'), logLevel: 'error', server: { host: '127.0.0.1', port: 0 } });
  await server.listen();
  const base = server.resolvedUrls.local[0];
  browser = await chromium.launch({ headless: true, args: ['--disable-gpu-watchdog', '--disable-gpu-compositing', '--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist', '--disable-dev-shm-usage'] });
  const page = await browser.newPage({ viewport: FRAME, deviceScaleFactor: 1 });
  const errors = [];
  page.on('pageerror', (e) => errors.push(String(e)));
  await mkdir(path.join(demo, 'thumbs'), { recursive: true });
  for (const entry of entries) {
    const bytes = await readFile(path.join(demo, entry.file));
    const t = await pictureTick(page, base, entry.file);
    const facts = await page.evaluate(async () => {
      const { useViewer } = await import('/src/store.ts');
      const s = useViewer.getState();
      const objectives = s.index.summary.objectives;
      return {
        scenario: s.replay.header.scenario_id,
        controller: s.replay.header.controller.name,
        goals: { met: objectives.filter((o) => o.ok).length, total: objectives.length, failed: objectives.filter((o) => !o.ok).map((o) => o.id) },
      };
    });
    const name = `${entry.file.replace(/\.cbr\.jsonl(\.gz)?$/, '')}.jpg`;
    const jpeg = await renderFrame(page, base, entry.file, t, { type: 'jpeg', quality: 82 });
    await writeFile(path.join(demo, 'thumbs', name), jpeg);
    Object.assign(entry, facts, { thumb: { file: `thumbs/${name}`, t, replay_sha256: sha256(bytes), sha256: sha256(jpeg) }, record: recordOf(bytes) });
    console.log(`${entry.file}: ${facts.scenario}, ${facts.controller}, ${facts.goals.met}/${facts.goals.total} goals; picture at t=${t}`);
  }
  if (errors.length) throw new Error(`page errors:\n${errors.join('\n')}`);
  await writeFile(indexPath, `${JSON.stringify(index, null, 2)}\n`);
} finally {
  await browser?.close();
  await server?.close();
  await rm(work, { recursive: true, force: true });
}
