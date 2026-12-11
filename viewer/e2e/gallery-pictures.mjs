/**
 * Browser check of the gallery's pictures (scene phase of e2e/run.mjs): each committed picture is what the viewer renders
 * for its own replay at its tick, and the tick is the gallery's rule (the biggest pile-up, else the middle of the shift).
 * Both follow tools/gallery-frame.mjs, the procedure the tool that made the pictures used. Two controls show that the
 * comparison is not blind: a frame 60 ticks away must differ from the picture, and where two runs of one day are
 * pictured at the same tick, each run's fresh frame must differ from the other run's picture (unless the two runs draw
 * the identical plant at that tick, when the pictures are interchangeable and say nothing false).
 */
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { FRAME, PICTURE_TOLERANCE, dataUrl, pictureDifference, pictureTick, renderFrame, samePicture } from '../tools/gallery-frame.mjs';

const shown = (d) => `share ${d.share.toFixed(5)}, blob ${d.blob} px`;

export async function checkGalleryPictures({ browser, base, root, check, results }) {
  const entries = JSON.parse(readFileSync(path.join(root, 'public/demo/index.json'), 'utf8')).replays.filter((e) => e.thumb);
  check('the gallery has pictures to check', entries.length > 0, `${entries.length} pictured entries`);
  // The comparison draws data: images into a canvas on the page, which the shipped Content-Security-Policy forbids.
  const page = await browser.newPage({ viewport: FRAME, deviceScaleFactor: 1, bypassCSP: true });
  const pictureUrl = (entry) => new URL(`demo/${entry.thumb.file}`, base.endsWith('/') ? base : `${base}/`).href;
  const tolerance = `tolerance share ${PICTURE_TOLERANCE.share}, blob ${PICTURE_TOLERANCE.blob} px`;
  results.galleryPictures = { tolerance: PICTURE_TOLERANCE, entries: {}, controls: [] };
  try {
    const fresh = new Map();
    for (const entry of entries) {
      const rule = await pictureTick(page, base, entry.file);
      const frame = dataUrl(await renderFrame(page, base, entry.file, entry.thumb.t, { type: 'png' }));
      fresh.set(entry.file, frame);
      const difference = await pictureDifference(page, frame, pictureUrl(entry));
      results.galleryPictures.entries[entry.file] = { t: entry.thumb.t, rule, difference };
      check(`${entry.file}: the picture is the replay at tick ${entry.thumb.t}, the gallery's rule`, rule === entry.thumb.t && samePicture(difference), `rule tick ${rule}; ${shown(difference)} (${tolerance})`);
    }
    const away = entries.find((e) => e.thumb.t >= 60);
    check('control: the gallery has a picture at least 60 ticks into its run', !!away, away?.file ?? 'none');
    if (away) {
      const elsewhere = dataUrl(await renderFrame(page, base, away.file, away.thumb.t - 60, { type: 'png' }));
      const difference = await pictureDifference(page, elsewhere, pictureUrl(away));
      results.galleryPictures.controls.push({ kind: 'tick-60', file: away.file, difference });
      check(`control: ${away.file} 60 ticks earlier is told apart from its picture`, !samePicture(difference), shown(difference));
    }
    for (const a of entries)
      for (const b of entries) {
        if (a === b || a.scenario !== b.scenario || a.thumb.t !== b.thumb.t) continue;
        const between = await pictureDifference(page, fresh.get(a.file), fresh.get(b.file));
        const swapped = await pictureDifference(page, fresh.get(a.file), pictureUrl(b));
        results.galleryPictures.controls.push({ kind: 'same-day', file: a.file, other: b.file, between, swapped });
        const identical = between.share === 0 && between.blob === 0;
        check(`control: ${a.file} is told apart from ${b.file}'s picture of the same tick`, identical || !samePicture(swapped), `runs' frames: ${shown(between)}; ${a.file} against the other picture: ${shown(swapped)}`);
      }
  } finally {
    await page.close();
  }
}
