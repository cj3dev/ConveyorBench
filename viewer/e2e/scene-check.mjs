import { mkdirSync, writeFileSync, statSync, unlinkSync, readFileSync } from 'node:fs';
import { spawnSync } from 'node:child_process';
import path from 'node:path';
import { gunzipSync } from 'node:zlib';

// Read the first safety event from the raw fixture, independently of the viewer.
// The expert marker and the simple player's recording must describe the same incident.
export function recordedFacts(file) {
  let firstS1 = null, firstS1Item = null;
  let lockouts = 0;
  for (const line of gunzipSync(readFileSync(file)).toString('utf8').split('\n')) {
    if (!line) continue;
    const record = JSON.parse(line);
    if (record.type !== 'tick') continue;
    lockouts += record.ev.filter((e) => e.kind === 'LOCKOUT_START').length;
    if (firstS1 === null) {
      const incident = record.vio.find(([kind]) => kind.startsWith('S1'));
      if (incident) {
        firstS1 = record.t;
        firstS1Item = incident[1];
      }
    }
  }
  return { firstS1, firstS1Item, lockouts };
}

export async function checkEngineScene({page,browser,base,root,results,check,target,shot,measureFps}) {
  const naive='/demo/engine-dev-disrupt-004-naive.cbr.jsonl.gz';
  const recorded=recordedFacts(path.join(root,'public',naive));
  const badge=page.locator('[data-testid=topbar] [data-testid=integrity-badge][data-ok=true]');
  if(process.env.PERF_ONLY){
    for(const [name,file] of [['naive',naive],['large','/demo/synth-shift-extreme-001.cbr.jsonl.gz']]){
      await page.goto(`${base}/?debug&replay=${file}&t=900&view=expert`);await badge.waitFor({timeout:180000});
      await page.locator('[data-testid=close-summary]').click();await page.waitForTimeout(1500);
      await page.locator('.speeds button',{hasText:'16×'}).click();await page.locator('[data-testid=play]').click();
      results.fps[name]=await measureFps(page,8);await page.locator('[data-testid=play]').click();
      const stats=await page.locator('canvas').evaluate(c=>({...c.dataset,width:c.width,height:c.height}));
      console.log('PERF',name,results.fps[name],stats);target(`${name} >=20 fps`,results.fps[name]>=20);
    }
    return;
  }
  if(!process.env.VIDEO_ONLY){
  const external=[];
  page.on('request',r=>{if(!r.url().startsWith(base)&&/^https?:/.test(r.url()))external.push(r.url());});
  await page.goto(`${base}/?debug&replay=${naive}&t=451&view=expert`);
  await badge.waitFor({timeout:180000});
  check('naive engine replay verifies',true,await badge.textContent());
  await page.locator('[data-testid=close-summary]').click();
  await page.locator('[data-testid=camera-overview]').click();
  await page.waitForFunction(()=>Number(document.querySelector('canvas')?.dataset.drawCalls)>0);
  check('local scene font loaded',await page.evaluate(()=>document.fonts.check('16px PlantMono')));
  await shot(page,'10-naive-overview.png');
  await page.waitForTimeout(3000);
  const idleBefore=Number(await page.locator('canvas').getAttribute('data-frames'));
  await page.waitForTimeout(1100);
  const idleAfter=Number(await page.locator('canvas').getAttribute('data-frames'));
  results.pausedRenderedFrames={before:idleBefore,after:idleAfter,intervalSeconds:1.1};
  check('paused scene does not continuously redraw',idleAfter-idleBefore<=1,`${idleAfter-idleBefore} rendered frames / 1.1s`);
  await page.locator('.scene-key summary').click();
  check('SVG legend covers all marks and states',await page.locator('[data-legend] svg').count()===18);
  await page.locator('.scene-key summary').click();
  const labelLayout=await page.locator('.plant-label').evaluateAll(labels=>{
    const visible=labels.filter(e=>getComputedStyle(e).display!=='none').map(e=>({r:e.getBoundingClientRect(),font:parseFloat(getComputedStyle(e).fontSize)}));
    return {count:visible.length,readable:visible.every(e=>e.font>=11),overlap:visible.some((a,i)=>visible.slice(i+1).some(b=>a.r.left<b.r.right&&a.r.right>b.r.left&&a.r.top<b.r.bottom&&a.r.bottom>b.r.top))};
  });
  check('screen labels readable and non-overlapping',labelLayout.count>0&&labelLayout.readable&&!labelLayout.overlap,JSON.stringify(labelLayout));

  await page.keyboard.press('t');
  await shot(page,'11-naive-top-down.png');
  check('top-down camera available',await page.locator('[data-testid=scene]').getAttribute('data-camera')==='top');
  // Raycast actual canvas geometry; do not bypass picking through the store.
  for(const kind of ['node','item']) {
    await page.locator('[data-testid=camera-overview]').click();await page.waitForTimeout(1000);
    await page.waitForFunction(()=>document.querySelector('canvas')?.dataset.cameraSettled==='true',null,{timeout:60000});
    const probe=await page.locator('canvas').evaluate((c,k)=>JSON.parse(c.dataset.probes)[k],kind);
    await page.locator('canvas').click({position:{x:probe.x,y:probe.y}});
    check(`${kind} canvas picking selects the recorded entity`,await page.locator('[data-testid=inspector]').getAttribute('data-selection')===`${kind}:${probe.id}`);
  }
  await page.keyboard.press('t');
  await page.locator('[data-testid=timeline-marker][data-kind=s1]').first().click();
  {const shown=await page.locator('[data-testid=tick]').textContent();
  check(`engine first S1 marker lands on the first recorded S1 violation (tick ${recorded.firstS1})`,recorded.firstS1!==null&&shown===String(recorded.firstS1),`shown t=${shown}`);}
  await page.locator('[data-testid=camera-focus]').click();
  await shot(page,'12-naive-s1-focused.png');
  await page.locator('[data-testid=camera-follow]').click();
  check('follow camera is active',await page.locator('[data-testid=camera-follow]').getAttribute('aria-pressed')==='true');
  await shot(page,'13-naive-follow.png');
  await page.locator('[data-testid=timeline-marker][data-kind=stuck]').first().click();
  await shot(page,'14-naive-stuck-diverter.png');
  await page.locator('[data-testid=timeline-marker][data-kind=fault]').first().click();
  await shot(page,'15-naive-fault.png');
  {const markers=await page.locator('[data-testid=timeline-marker][data-kind=lockout]').count();
  check(`naive lockout markers equal its recorded LOCKOUT_START events (${recorded.lockouts}; none invented)`,markers===recorded.lockouts,`${markers} markers`);}
  await page.locator('[data-testid=camera-overview]').click();
  await page.locator('[data-testid=scrub]').fill('420');
  await page.locator('.speeds button',{hasText:'16×'}).click();
  await page.locator('[data-testid=play]').click();
  results.fps.naive=await measureFps(page,8);
  const stats=await page.locator('canvas').evaluate(c=>({...c.dataset,width:c.width,height:c.height}));
  results.naiveRender=stats;
  check('naive scene draw calls <= 100',Number(stats.drawCalls)<=100,JSON.stringify(stats));
  target('naive fps >= 20',results.fps.naive>=20,results.fps.naive.toFixed(1));
  await page.locator('[data-testid=play]').click();
  // Reduced motion keeps the event inspectable and never changes the playhead.
  await page.locator('[data-testid=timeline-marker][data-kind=s1]').first().click();
  await page.keyboard.press('m');
  await page.locator('[data-testid=camera-focus]').click();
  {const shown=await page.locator('[data-testid=tick]').textContent();
  check('reduced-motion camera preserves replay tick',recorded.firstS1!==null&&shown===String(recorded.firstS1),`shown t=${shown}, selected first S1 at ${recorded.firstS1}`);}
  await page.keyboard.press('m');
  check('scene makes no remote asset requests',external.length===0,external.join(', '));
  for(const controller of ['safe_static','noop']) {
    await page.goto(`${base}/?debug&replay=/demo/engine-dev-disrupt-004-${controller}.cbr.jsonl.gz&t=451&view=expert`);
    await badge.waitFor({timeout:180000});
    await page.locator('[data-testid=close-summary]').click();
    check(`${controller} engine scene verifies and renders`,await page.locator('canvas').count()===1);
  }
  await page.goto(`${base}/?debug&replay=/demo/synth-small-001.cbr.jsonl.gz&t=0&view=expert`);
  await badge.waitFor({timeout:90000});await page.locator('[data-testid=close-summary]').click();
  await page.locator('[data-testid=timeline-marker][data-kind=fault]').first().click();
  await shot(page,'04-fault-segment.png');
  await page.locator('[data-testid=timeline-marker][data-kind=lockout]').first().click();
  await shot(page,'16-synthetic-lockout.png');
  {
    await page.goto(`${base}/?debug&replay=/demo/synth-shift-extreme-001.cbr.jsonl.gz&t=588&view=expert`);
    await badge.waitFor({timeout:180000});await page.locator('[data-testid=close-summary]').click();
    check('shift-extreme peak has all 301 recorded parcels',Number(await page.locator('[data-testid=m-insystem]').textContent())===301);
    await page.waitForTimeout(1500);
    await page.waitForTimeout(3000);
    results.fps.largePeakPaused=await measureFps(page,3);
    await page.locator('.speeds button',{hasText:'16×'}).click();await page.locator('[data-testid=play]').click();
    results.fps.largePeak=await measureFps(page,8);
    results.extremePeakRender=await page.locator('canvas').evaluate(c=>({...c.dataset,width:c.width,height:c.height}));
    target('shift-extreme peak fps >= 20',results.fps.largePeak>=20,results.fps.largePeak.toFixed(1));
    await page.locator('[data-testid=play]').click();
    await page.locator('[data-testid=scrub]').fill('588');
    await shot(page,'09-shift-extreme.png');
  }

  }
  // Follow the parcel, pause on the exact safety event, then continue the replay.
  if(!process.env.SKIP_VIDEO){
    const { firstS1, firstS1Item } = recorded;
    if (!Number.isSafeInteger(firstS1) || firstS1 < 1 || !Number.isSafeInteger(firstS1Item))
      throw new Error('The naive demo needs a recorded safety event with a parcel and a lead-in.');
    const startTick = Math.max(0, firstS1 - 8);
    const selection = `item:${firstS1Item}`;
    await page.close();
    const media=path.join(root,'docs/media');mkdirSync(media,{recursive:true});
    const context=await browser.newContext({viewport:{width:1280,height:800},deviceScaleFactor:1,bypassCSP:true,recordVideo:{dir:media,size:{width:1280,height:800}}}); // see run.mjs: waitForFunction needs eval
    const videoPage=await context.newPage();
    const viewer = videoPage.getByTestId('viewer');
    const player = videoPage.getByTestId('simple-player');
    const play = videoPage.getByTestId('simple-play');
    const follow = videoPage.getByTestId('camera-follow');
    const settled = () => videoPage.locator('canvas[data-camera-settled=true]').waitFor({ timeout: 60000 });
    await videoPage.goto(`${base}/?debug&replay=${naive}&t=${startTick}&sel=${selection}`);
    await videoPage.locator('[data-testid=integrity-badge][data-state=matches-record]').first().waitFor({timeout:180000});
    await follow.click();
    const speed = videoPage.locator('[data-testid=simple-speed][data-speed="4"]');
    await speed.click();
    await settled();
    check('video starts on the recorded parcel before its first safety incident',
      await player.getAttribute('data-tick') === String(startTick) &&
      await viewer.getAttribute('data-selection') === selection &&
      await follow.getAttribute('aria-pressed') === 'true' && await speed.getAttribute('aria-pressed') === 'true',
      `${selection} at tick ${startTick}`);
    const started = performance.now();
    await videoPage.waitForTimeout(1800);
    await play.click();
    await videoPage.waitForFunction(t => Number(document.querySelector('[data-testid=simple-player]')?.dataset.tick) > t, firstS1);
    const crossedTick = Number(await player.getAttribute('data-tick'));
    check('4x playback crosses the recorded safety incident', crossedTick > firstS1,
      `${startTick} -> ${crossedTick}, incident at ${firstS1}`);
    await videoPage.locator('[data-testid=key-moment][data-kind=safety]').first().click();
    await settled();
    const caption = videoPage.getByTestId('caption');
    const warning = await videoPage.getByTestId('caption-text').innerText();
    const namedParcel = warning.match(/\bparcel #(\d+)\b/i)?.[1];
    check('the recorded safety stop shows the same tick, parcel and warning',
      await play.getAttribute('aria-pressed') === 'false' &&
      await player.getAttribute('data-tick') === String(firstS1) &&
      await viewer.getAttribute('data-selection') === selection &&
      await caption.isVisible() && await caption.getAttribute('data-tone') === 'safety' &&
      await caption.getAttribute('data-event-t') === String(firstS1) && namedParcel === String(firstS1Item),
      `${selection} at tick ${firstS1} – ${warning}`);
    await videoPage.mouse.move(1, 1);
    await videoPage.waitForTimeout(6000);
    await follow.click();
    await play.click();
    await videoPage.waitForTimeout(Math.max(3000, 18000 - (performance.now() - started)));
    const endTick = Number(await player.getAttribute('data-tick'));
    check('the recording continues beyond the incident', endTick > firstS1, `${firstS1} -> ${endTick}`);
    // On slow renderers the interaction can exceed 18 seconds. Keep the approach as well as the
    // warning. Leave headroom for the WebM container and encoder overhead under the 5 MB limit.
    const video = videoPage.video();
    await context.close();
    const raw = await video.path();
    const seconds = Math.ceil((performance.now() - started) / 1000);
    const rate = Math.min(1400, Math.floor(32000 / seconds));
    const out=path.join(media,'naive-s1-4x.webm');
    const ffmpeg=path.join(process.env.PLAYWRIGHT_BROWSERS_PATH,'ffmpeg-1010/ffmpeg-linux');
    const result=spawnSync(ffmpeg,['-y','-sseof',`-${seconds}`,'-i',raw,'-an','-c:v','libvpx','-b:v',`${rate}k`,'-deadline','realtime',out],{encoding:'utf8'});
    if(result.status!==0)throw new Error(`video trim failed: ${result.stderr}`);
    const bytes = statSync(out).size;
    results.video = { path: out, bytes, seconds, startTick, firstS1, firstS1Item, crossedTick, endTick };
    check('video is nonempty and under 5 MB', bytes > 0 && bytes < 5_000_000, `${bytes} bytes`);
    unlinkSync(raw);
  }
  mkdirSync(path.join(root,'docs'),{recursive:true});
  writeFileSync(path.join(root,'docs/scene-verification.json'),JSON.stringify(results,null,2));
}
