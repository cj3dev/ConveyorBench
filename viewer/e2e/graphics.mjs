/** Follow a gallery picture into a replay. Use the actual gallery manifest as the reference. */
async function checkGalleryUI({ page, base, check, shot }) {
  const { replays } = await (await page.request.get(`${base}/demo/index.json`)).json();
  await page.goto(`${base}/`);
  const runs = replays.filter(e => !e.tags?.includes('synthetic'));
  await page.getByTestId('gallery-filter-all').waitFor();
  for (const [key, pass] of [['pass', true], ['fail', false]]) {
    const filter = page.getByTestId('gallery-filter-' + key);
    const matching = runs.filter(e => e.goals?.total > 0 && (e.goals.met === e.goals.total) === pass);
    if (!matching.length) {
      check('empty result filter is disabled: ' + key, await filter.isDisabled());
      continue;
    }
    await filter.click();
    const rows = await page.getByTestId('demo-card').evaluateAll(links => links.map(l => l.dataset.file));
    check('gallery filter shows only the matching public runs: ' + key,
      await filter.getAttribute('aria-pressed') === 'true' &&
      JSON.stringify(rows.sort()) === JSON.stringify(matching.map(e => e.file).sort()), JSON.stringify(rows));
  }
  await page.getByTestId('gallery-filter-all').click();
  await page.mouse.move(1, 1);
  const day = page.getByTestId('gallery-day').first();
  await day.getByTestId('day-picture').evaluate(img => img.decode());
  await shot(page, 'graphics-gallery.png');
  const entry = runs.findLast(e => e.thumb && e.scenario === runs[0].scenario);
  const row = day.locator(`[data-file="${entry.file}"]`);
  await row.focus();
  const preview = day.getByTestId('day-preview');
  await day.locator(`img[src$="${entry.thumb.file}"]`).waitFor();
  const link = new URL(await preview.getAttribute('href'), page.url());
  check('focusing a row updates the picture and the destination together',
    link.searchParams.get('replay')?.endsWith('/' + entry.file) && link.searchParams.get('t') === String(entry.thumb.t) &&
    new URL(await row.getAttribute('href'), page.url()).searchParams.get('t') === '0');
  await preview.click();
  await page.locator('[data-testid=viewer][data-phase=ready]').waitFor({ timeout: 180000 });
  check('opening the preview lands at the pictured moment in a matching gallery replay',
    await page.getByTestId('simple-player').getAttribute('data-tick') === String(entry.thumb.t) &&
    await page.getByTestId('integrity-badge').first().getAttribute('data-state') === 'matches-record');
}

/** Drive the real WebGL drawing buffer on a paused replay. No simulated viewer state. */
export async function checkGraphics({ page, base, check, results, shot }) {
  await page.setViewportSize({ width: 1360, height: 860 });
  await checkGalleryUI({ page, base, check, shot });
  await page.goto(`${base}/?debug&replay=/demo/engine-dev-disrupt-004-naive.cbr.jsonl.gz&t=49&sel=item:23`);
  const viewer = page.getByTestId('viewer');
  const panel = page.getByTestId('graphics-panel');
  const toggle = page.getByTestId('graphics-toggle');
  const canvas = page.locator('canvas');
  const current = async () => ({
    tick: await page.getByTestId('simple-player').getAttribute('data-tick'),
    selection: await viewer.getAttribute('data-selection'),
    verified: await page.getByTestId('integrity-badge').first().getAttribute('data-ok'),
    camera: await page.getByTestId('scene').getAttribute('data-camera'),
    caption: await page.getByTestId('caption-text').textContent(),
  });
  const ready = async () => {
    await page.locator('[data-testid=viewer][data-ui=simple][data-phase=ready]').waitFor({ timeout: 180000 });
    await page.locator('canvas[data-camera-settled=true]').waitFor({ timeout: 60000 });
  };
  await ready();
  const start = await current();
  check('graphics test starts on the verified safety incident at tick 49',
    start.verified === 'true' && start.tick === '49' && start.selection === 'item:23' && start.camera === 'focus',
    JSON.stringify(start));
  const showGoals = page.getByTestId('toggle-goals');
  const details = page.getByTestId('toggle-details');
  await showGoals.press('Space');
  check('Space on a focused results button opens it without starting playback',
    await showGoals.getAttribute('aria-expanded') === 'true' &&
    await page.getByTestId('simple-play').getAttribute('aria-pressed') === 'false');
  const goals = page.locator('#shift-goals > [data-met]');
  check('expanded shift results include six goals and the same three misses as the verdict',
    await goals.count() === 6 && await page.locator('#shift-goals > [data-met=false]').count() === 3 &&
    await showGoals.getAttribute('aria-expanded') === 'true' && await page.getByTestId('play-time').textContent() === '0:49');
  const initialWidth = await canvas.evaluate(c => c.clientWidth);
  await details.press('Space');
  await page.waitForFunction(w => document.querySelector('canvas').clientWidth > w, initialWidth);
  check('wide view hides the results without changing the replay or selected parcel',
    await details.getAttribute('aria-expanded') === 'false' && !await showGoals.isVisible() &&
    JSON.stringify(await current()) === JSON.stringify(start));
  await details.click();
  await page.waitForFunction(w => document.querySelector('canvas').clientWidth === w, initialWidth);
  check('restoring the sidebar keeps its expanded results and selected moment',
    await goals.count() === 6 && await showGoals.isVisible() && JSON.stringify(await current()) === JSON.stringify(start));
  await showGoals.click();
  const caption = page.getByTestId('caption');
  await caption.press('Space');
  check('Space expands a focused caption without advancing the playhead',
    await caption.getAttribute('data-expanded') === 'true' && (await current()).tick === start.tick);
  await caption.press('Enter');
  await toggle.focus();
  await page.keyboard.press('Enter');
  const balanced = page.getByTestId('graphics-balanced');
  await balanced.waitFor();
  check('graphics opens on Balanced and focuses the active quality',
    await balanced.evaluate(b => b === document.activeElement && b.getAttribute('aria-pressed') === 'true'));
  const dimensions = {};
  for (const [quality, scale] of [['balanced', 1.25], ['performance', 0.75], ['high', 2]]) {
    const option = page.getByTestId('graphics-' + quality);
    await option.click();
    await page.waitForFunction(scale => {
      const c = document.querySelector('canvas');
      return Math.abs(c.width - c.getBoundingClientRect().width * scale) <= 1 &&
        Math.abs(c.height - c.getBoundingClientRect().height * scale) <= 1 &&
        Number(c.dataset.renderScale) === scale;
    }, scale, { timeout: 60000 });
    dimensions[quality] = await canvas.evaluate(c => [c.width, c.height]);
    check(`${quality} reports the actual scene resolution`,
      await panel.getByTestId('render-resolution').textContent() === dimensions[quality].join(' × ') &&
      await option.getAttribute('aria-pressed') === 'true', dimensions[quality].join(' × '));
  }
  results.graphics = dimensions;
  await shot(page, 'graphics-quality.png');
  const wayfinding = page.locator('.plant-label:visible').filter({ hasText: /^D\d+$/ });
  const warning = page.locator('.plant-label:visible').filter({ hasText: /Parcel #23.*Safety incident/ });
  check('chute labels and the safety incident are visible by default', await wayfinding.count() > 0 && await warning.count() === 1);
  const locations = panel.getByLabel('Location labels');
  await locations.uncheck();
  await wayfinding.first().waitFor({ state: 'hidden' });
  check('hiding locations keeps the selected parcel and safety warning', await warning.count() === 1);
  const motion = panel.getByLabel('Reduce motion');
  const oldMotion = await motion.isChecked();
  await motion.click();
  check('motion has its own setting', await motion.isChecked() !== oldMotion);
  await motion.click();
  await page.keyboard.press('Escape');
  check('Escape closes graphics and returns focus without clearing the selection',
    !await panel.isVisible() && await toggle.evaluate(b => b === document.activeElement));
  const end = await current();
  check('all three presets preserve the replay, tick, selection, verification and caption',
    JSON.stringify(end) === JSON.stringify(start), JSON.stringify(end));
  await page.reload();
  await ready();
  await toggle.click();
  check('quality and location preference survive a tab reload',
    await page.getByTestId('graphics-high').getAttribute('aria-pressed') === 'true' && !await locations.isChecked());
  await balanced.click();
  await locations.check();
  await wayfinding.first().waitFor({ timeout: 60000 });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.waitForFunction(() => document.querySelector('canvas')?.width < 500);
  await shot(page, 'graphics-phone.png');
  const fits = await panel.evaluate(p => {
    const r = p.getBoundingClientRect();
    const c = document.querySelector('canvas').getBoundingClientRect();
    return r.left >= c.left && r.right <= c.right && r.top >= c.top && r.bottom <= c.bottom &&
      p.scrollWidth <= p.clientWidth && p.scrollHeight <= p.clientHeight;
  });
  check('phone controls fit inside the scene without covering the timeline or requiring scrolling', fits);
  await panel.getByRole('button', { name: 'Close graphics settings' }).click();
  check('phone graphics closes without changing the replay time', !await panel.isVisible() && (await current()).tick === start.tick);
  await shot(page, 'graphics-mobile-replay.png');
  await page.getByTestId('expert-view').click();
  await page.locator('[data-ui=expert] canvas[data-camera-settled=true]').waitFor({ timeout: 90000 });
  const summary = page.getByTestId('close-summary');
  if (await summary.isVisible()) await summary.click();
  for (const width of [390, 320, 860]) {
    await page.setViewportSize({ width, height: 844 });
    const fits = await viewer.evaluate(v => {
      const visible = ['.topbar', '.toggles', '.playback', '.transport', '.metrics'].every(selector => {
        const el = v.querySelector(selector);
        return el.clientHeight > 0 && el.scrollHeight <= el.clientHeight + 1 && el.scrollWidth <= el.clientWidth + 1;
      });
      return visible && v.clientWidth >= v.scrollWidth - 1;
    });
    await page.getByTestId('play').click({ trial: true });
    await page.getByTestId('simple-view').click({ trial: true });
    check(`expert toolbar, playback and metrics are reachable at ${width}px`, fits);
  }
  await page.setViewportSize({ width: 1360, height: 860 });
  const counts = page.locator('.plant-label:visible').filter({ hasText: / · \d+\/\d+$/ });
  await counts.first().waitFor({ timeout: 60000 });
  const occupancy = await counts.allTextContents();
  await toggle.click();
  await locations.uncheck();
  await toggle.click();
  await page.locator('canvas[data-camera-settled=true]').waitFor({ timeout: 60000 });
  check('turning off location labels in expert view preserves recorded dock and chute counts',
    occupancy.length > 0 && JSON.stringify(occupancy) === JSON.stringify(await counts.allTextContents()),
    JSON.stringify(occupancy));
  await toggle.click();
  await locations.check();
  await toggle.click();
  await page.getByTestId('simple-view').click();
  await ready();
  check('switching screens keeps the same playhead and parcel',
    (await current()).tick === start.tick && (await current()).selection === start.selection);
}
