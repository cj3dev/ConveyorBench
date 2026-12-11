import { createHash } from 'node:crypto';
import { existsSync, readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { gunzipSync } from 'node:zlib';
import { describe, expect, it } from 'vitest';
import { buildIndex } from '../replay/derive';
import { parseReplay } from '../replay/parse';
import { entriesOf, type DemoEntry } from './galleryIndex';

/**
 * What the gallery says about each run, recomputed from the replay bytes (tools/gallery-cards.mjs writes it): the day,
 * who played and the goals the summary card counts. Runs the gallery shows as one day must be one scenario. The picture
 * cannot be re-rendered here: this checks that it is named after its own replay, that the replay it was made from is
 * these bytes and that the JPEG is the one the tool wrote (its hash); e2e/gallery-pictures.mjs re-renders each committed
 * picture in a browser and compares. GALLERY_DEMO_DIR checks another copy of the gallery, such as a deployed one.
 */
const here = path.dirname(fileURLToPath(import.meta.url));
const demo = process.env.GALLERY_DEMO_DIR ? path.resolve(process.env.GALLERY_DEMO_DIR) : path.resolve(here, '../../public/demo');
const entries = (JSON.parse(readFileSync(path.join(demo, 'index.json'), 'utf8')) as { replays: DemoEntry[] }).replays;
const sha256 = (bytes: Buffer) => createHash('sha256').update(bytes).digest('hex');

describe(`the gallery's entries match their replays (${path.relative(process.cwd(), demo) || demo})`, () => {
  const scenarioHashes = new Map<string, { hash: string; file: string }>();
  for (const entry of entries) {
    it(entry.file, () => {
      expect(entry.file).toMatch(/^[^/\\]+\.cbr\.jsonl(\.gz)?$/);
      expect(entriesOf({ replays: [entry] }), 'the gallery reads every fact of the entry, with nothing left over').toEqual([entry]);
      const bytes = readFileSync(path.join(demo, entry.file));
      const replay = parseReplay((entry.file.endsWith('.gz') ? gunzipSync(bytes) : bytes).toString('utf8'));
      const objectives = buildIndex(replay).summary.objectives;
      expect(entry.scenario, 'the day is the header’s scenario').toBe(replay.header.scenario_id);
      expect(entry.controller, 'who played is the header’s controller').toBe(replay.header.controller.name);
      expect(entry.goals, 'the goals are the summary card’s').toEqual({ met: objectives.filter((o) => o.ok).length, total: objectives.length, failed: objectives.filter((o) => !o.ok).map((o) => o.id) });
      const thumb = entry.thumb!;
      expect(thumb, 'the entry has a picture').toBeDefined();
      expect(thumb.replay_sha256, 'the picture was made from these bytes').toBe(sha256(bytes));
      // The record the viewer compares a loaded replay with (src/record.ts): the file's bytes, and the replay's text.
      expect(entry.record, 'the entry records its replay').toEqual({ sha256: sha256(bytes), content_sha256: sha256(entry.file.endsWith('.gz') ? gunzipSync(bytes) : bytes) });
      expect(thumb.file, 'the picture is named after its own replay').toBe(`thumbs/${entry.file.replace(/\.cbr\.jsonl(\.gz)?$/, '')}.jpg`);
      expect(existsSync(path.join(demo, thumb.file)), `${thumb.file} exists`).toBe(true);
      const jpeg = readFileSync(path.join(demo, thumb.file));
      expect([...jpeg.subarray(0, 3)], 'a JPEG').toEqual([0xff, 0xd8, 0xff]);
      expect(thumb.sha256, 'the JPEG is the one the tool wrote').toBe(sha256(jpeg));
      expect(Number.isInteger(thumb.t) && thumb.t >= 0 && thumb.t < replay.ticks.length, `tick ${thumb.t} is a tick of the run`).toBe(true);
      const seen = scenarioHashes.get(replay.header.scenario_id);
      if (seen) expect(replay.header.scenario_sha256, `the same day as ${seen.file}`).toBe(seen.hash);
      else scenarioHashes.set(replay.header.scenario_id, { hash: replay.header.scenario_sha256, file: entry.file });
    });
  }
});
