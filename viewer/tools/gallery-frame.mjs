/**
 * How the gallery pictures a run, shared by the tool that makes the pictures (tools/gallery-cards.mjs) and the browser
 * check that re-renders them (e2e/gallery-pictures.mjs), so both follow one procedure:
 *
 *  - the tick: the run's biggest pile-up when its key moments list one, otherwise the middle of the shift (the last
 *    key moment is the shift's last tick), read from the viewer's own key moments;
 *  - the frame: the viewer opened at that tick by link (`?replay=…&t=…`), the simple screen's overview camera, the 3D
 *    view filling a 960×540 page with labels, buttons and captions hidden from the first paint (`framePage`), so the
 *    camera frames that size from the start.
 */
export const FRAME = { width: 960, height: 540 };

const HIDE_CHROME = `.scene-wrap { position: fixed !important; inset: 0 !important; z-index: 1000; margin: 0 !important; border: 0 !important; border-radius: 0 !important; }
  .scene-wrap > :not(.scene), .scene-cameras, .scene-help, .plant-label, [data-testid=loading-overlay] { display: none !important; }`;

const framed = new WeakSet();

/**
 * Hides everything but the 3D view on every page this page loads, before the viewer draws: had the view grown to the
 * full page after the camera settled, the camera would keep the framing of the smaller view, depending on load speed.
 */
async function framePage(page) {
  if (framed.has(page)) return;
  framed.add(page);
  await page.addInitScript((css) => {
    const add = () => {
      const style = document.createElement('style');
      style.textContent = css;
      document.head.appendChild(style);
    };
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', add);
    else add();
  }, HIDE_CHROME);
}

/** A viewer link to a gallery replay at a tick; `base` is the site's root URL. */
export const frameUrl = (base, file, t) => new URL(`?replay=${encodeURIComponent(`/demo/${file}`)}&t=${t}`, base.endsWith('/') ? base : `${base}/`).href;

async function openVerified(page, base, file, t) {
  await page.goto(frameUrl(base, file, t));
  await page.locator('[data-testid=integrity-badge][data-ok=true]').first().waitFor({ timeout: 300000 });
}

/** The tick the gallery pictures for a run, by the rule above. */
export async function pictureTick(page, base, file) {
  await openVerified(page, base, file, 0);
  await page.locator('[data-testid=key-moment][data-kind=end]').first().waitFor({ timeout: 30000 });
  const moments = await page.locator('[data-testid=key-moment]').evaluateAll((rows) => rows.map((r) => ({ kind: r.dataset.kind, t: Number(r.dataset.t) })));
  const pileup = moments.find((m) => m.kind === 'pileup');
  const end = moments.find((m) => m.kind === 'end');
  if (pileup) return pileup.t;
  if (!end) throw new Error(`${file}: no end-of-shift moment`);
  return Math.floor((end.t + 1) / 2);
}

const cameraSettled = (page) => page.waitForFunction(() => document.querySelector('canvas')?.dataset.cameraSettled === 'true', null, { timeout: 60000 });

/**
 * A screenshot of the run's plant at tick t, as it stands once still; the page's viewport must be FRAME. Opening a
 * replay at t starts the short effects of that tick's own events on the wall clock (a truck driving off, a pulse;
 * EFFECT_SECONDS, 2.5 s), so the frame waits them out and then makes the scene draw again (the scene draws on demand):
 * a one-pixel resize and back.
 */
export async function renderFrame(page, base, file, t, screenshot) {
  await framePage(page);
  await openVerified(page, base, file, t);
  await page.waitForTimeout(1500);
  await cameraSettled(page);
  await page.waitForTimeout(3000);
  await page.setViewportSize({ width: FRAME.width, height: FRAME.height + 1 });
  await page.waitForTimeout(300);
  await page.setViewportSize(FRAME);
  await page.waitForTimeout(500);
  await cameraSettled(page);
  return page.screenshot(screenshot);
}

/**
 * How different two pictures are, two ways:
 *  - `share`: the share of pixels, compared at a quarter of the frame size, whose colour differs by more than 40 in some
 *    channel: a broad change (another day, another tick's belts, another look);
 *  - `blob`: the largest patch of touching pixels, at full size, whose colour differs by more than 96 in some channel:
 *    one thing drawn somewhere else (a parcel in another place).
 * Measured 2026-10-24 with the camera snapped (CameraRig): the same frame rendered twice differs by 0 and 0 px; each
 * committed picture from a fresh render of its frame by share 0 and blob 2–3 px (JPEG); safe-static's breakdown run
 * at 34:34 from naive's picture of that minute, one parcel elsewhere, by blob 38–41 px; a frame 60 ticks earlier by
 * share 0.005 and blob 172 px; one tick later by blob 136 px; another day by share 0.07.
 */
export async function pictureDifference(page, a, b) {
  return page.evaluate(async ([a, b]) => {
    const load = (src) => new Promise((resolve, reject) => {
      const img = new Image();
      img.onload = () => resolve(img);
      img.onerror = () => reject(new Error(`cannot load ${src.slice(0, 80)}`));
      img.src = src;
    });
    const [ia, ib] = await Promise.all([load(a), load(b)]);
    const pixels = (img, w, h) => {
      const c = document.createElement('canvas');
      c.width = w;
      c.height = h;
      const ctx = c.getContext('2d');
      ctx.drawImage(img, 0, 0, w, h);
      return ctx.getImageData(0, 0, w, h).data;
    };
    const differs = (pa, pb, i, by) => Math.max(Math.abs(pa[i] - pb[i]), Math.abs(pa[i + 1] - pb[i + 1]), Math.abs(pa[i + 2] - pb[i + 2])) > by;
    const qa = pixels(ia, 240, 135), qb = pixels(ib, 240, 135);
    let broad = 0;
    for (let i = 0; i < qa.length; i += 4) if (differs(qa, qb, i, 40)) broad++;
    const w = ia.naturalWidth, h = ia.naturalHeight;
    const fa = pixels(ia, w, h), cb = pixels(ib, w, h);
    const strong = new Uint8Array(w * h);
    for (let k = 0; k < w * h; k++) strong[k] = differs(fa, cb, k * 4, 96) ? 1 : 0;
    let blob = 0;
    const stack = [];
    for (let k = 0; k < w * h; k++) {
      if (strong[k] !== 1) continue;
      let size = 0;
      strong[k] = 2;
      stack.push(k);
      while (stack.length) {
        const q = stack.pop();
        size++;
        const x = q % w, y = (q - x) / w;
        for (let dy = -1; dy <= 1; dy++)
          for (let dx = -1; dx <= 1; dx++) {
            const nx = x + dx, ny = y + dy, r = ny * w + nx;
            if (nx >= 0 && ny >= 0 && nx < w && ny < h && strong[r] === 1) {
              strong[r] = 2;
              stack.push(r);
            }
          }
      }
      blob = Math.max(blob, size);
    }
    return { share: broad / (240 * 135), blob };
  }, [a, b]);
}

/** The most a picture may differ from a fresh render of its own frame (see pictureDifference). */
export const PICTURE_TOLERANCE = { share: 0.001, blob: 12 };

/** Within tolerance: the same frame, up to JPEG noise. */
export const samePicture = (d) => d.share <= PICTURE_TOLERANCE.share && d.blob <= PICTURE_TOLERANCE.blob;

export const dataUrl = (png) => `data:image/png;base64,${png.toString('base64')}`;
