// Review Focus 5: seeking anywhere in a 3600-tick replay must reach any tick in < 1 s,
// matching keyframe hashes.
import { describe, expect, it } from 'vitest';
import { gunzipSync } from 'node:zlib';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { canonicalHash } from './canon';
import { parseReplay } from './parse';
import { Reconstructor, toKeyframeState } from './reconstruct';
import { fixturesDir, loadFixtureText, sequentialReference } from './test-util';

function lcg(seed: number): () => number {
  let s = seed >>> 0;
  return () => {
    s = (Math.imul(s, 1664525) + 1013904223) >>> 0;
    return s / 4294967296;
  };
}

async function seekAll(name: string, text: string): Promise<void> {
  const replay = parseReplay(text);
  const horizon = replay.ticks.length;
  expect(horizon).toBe(3600);
  const r = new Reconstructor(replay);
  const rand = lcg(42);
  let worstMs = 0;
  let worstT = -1;
  const ticks: number[] = [3599, 0, 1800, 59, 60, 3540, 3541];
  for (let i = 0; i < 300; i++) ticks.push(Math.floor(rand() * horizon));
  const expected = sequentialReference(replay, new Set(ticks));
  for (const t of ticks) {
    const t0 = performance.now();
    const state = r.stateAt(t);
    const ms = performance.now() - t0;
    expect(state.t).toBe(t);
    if (ms > worstMs) {
      worstMs = ms;
      worstT = t;
    }
    expect(ms, `seek to t=${t} in ${name} took ${ms.toFixed(1)} ms`).toBeLessThan(1000);
    expect(toKeyframeState(state), `independent sequential state t=${t}`).toEqual(expected.get(t));
    const kf = replay.keyframes.get(t);
    if (kf) expect(await canonicalHash(toKeyframeState(state))).toBe(kf.state_hash);
  }
  // eslint-disable-next-line no-console
  console.log(`${name}: ${ticks.length} random seeks, worst ${worstMs.toFixed(2)} ms at t=${worstT}`);
}

describe('seek performance (Review Focus 5)', () => {
  it('small fixture: 300 random seeks each < 1 s', async () => {
    await seekAll('synth-small-001', loadFixtureText('synth-small-001.cbr.jsonl'));
  });
  it('shift-extreme fixture: 300 random seeks each < 1 s', async () => {
    const text = gunzipSync(readFileSync(path.resolve(fixturesDir, '../public/demo/synth-shift-extreme-001.cbr.jsonl.gz'))).toString('utf8');
    await seekAll('synth-shift-extreme-001', text);
  });
});
