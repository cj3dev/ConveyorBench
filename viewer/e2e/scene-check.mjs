import { mkdirSync, writeFileSync, statSync, unlinkSync, readFileSync } from 'node:fs';
import { spawnSync } from 'node:child_process';
import path from 'node:path';
import { gunzipSync } from 'node:zlib';

// The scene checks drive the expert screen (view=expert); the simple screen is the default view.
// Facts read straight from the replay file, independent of the viewer. The engine demo replays were regenerated on
// 2026-10-22 (62f9404), so no tick or event count of the naive replay is hard-coded in the checks below any more.
function recordedFacts(file) {
  let firstS1 = null;
  let lockouts = 0;
  for (const line of gunzipSync(readFileSync(file)).toString('utf8').split('\n')) {
    if (!line) continue;
    const record = JSON.parse(line);
    if (record.type !== 'tick') continue;
    lockouts += record.ev.filter((e) => e.kind === 'LOCKOUT_START').length;
    if (firstS1 === null && record.vio.some((v) => v[0].startsWith('S1'))) firstS1 = record.t;
  }
  return { firstS1, lockouts };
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
  // Video captured by Playwright, then trimmed to the last 18 seconds (load time excluded).
  if(!process.env.SKIP_VIDEO){
    await page.close();
    const media=path.join(root,'docs/media');mkdirSync(media,{recursive:true});
    const context=await browser.newContext({viewport:{width:1280,height:800},deviceScaleFactor:1,bypassCSP:true,recordVideo:{dir:media,size:{width:1280,height:800}}}); // see run.mjs: waitForFunction needs eval
    const videoPage=await context.newPage();
    await videoPage.goto(`${base}/?debug&replay=${naive}&t=448&sel=item:247&view=expert`);
    await videoPage.locator('[data-testid=topbar] [data-testid=integrity-badge][data-ok=true]').waitFor({timeout:180000});
    await videoPage.locator('[data-testid=close-summary]').click();
    await videoPage.locator('[data-testid=camera-follow]').click();
    await videoPage.waitForFunction(()=>document.querySelector('canvas')?.dataset.cameraSettled==='true',null,{timeout:60000});
    await videoPage.getByRole('button',{name:'4×',exact:true}).click();
    await videoPage.locator('[data-testid=play]').click();
    await videoPage.waitForTimeout(14000);
    const endTick=Number(await videoPage.locator('[data-testid=tick]').textContent());
    check('4x video crosses S1 tick',endTick>451,`448 -> ${endTick}`);
    const video=videoPage.video();await context.close();const raw=await video.path();
    const out=path.join(media,'naive-s1-4x.webm');
    const ffmpeg=path.join(process.env.PLAYWRIGHT_BROWSERS_PATH,'ffmpeg-1010/ffmpeg-linux');
    const result=spawnSync(ffmpeg,['-y','-sseof','-18','-i',raw,'-t','18','-an','-c:v','libvpx','-b:v','650k','-deadline','realtime',out],{encoding:'utf8'});
    if(result.status!==0)throw new Error(`video trim failed: ${result.stderr}`);
    unlinkSync(raw);results.video={path:out,bytes:statSync(out).size,endTick};
    check('video under 5 MB',statSync(out).size<5_000_000,`${statSync(out).size} bytes`);
  }
  mkdirSync(path.join(root,'docs'),{recursive:true});
  writeFileSync(path.join(root,'docs/scene-verification.json'),JSON.stringify(results,null,2));
}
