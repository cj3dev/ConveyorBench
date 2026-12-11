import { describe, expect, it } from 'vitest';
import { gunzipSync } from 'node:zlib';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { canonicalHash } from './canon';
import { parseReplay } from './parse';
import { Reconstructor, applyTick, indexLayout, initialState, stateFromKeyframe, toKeyframeState, verifyKeyframes } from './reconstruct';
import { fixturesDir, loadFixtureText } from './test-util';
import type { TickRecord } from './model';

const small = parseReplay(loadFixtureText('synth-small-001.cbr.jsonl'));
const largeText = gunzipSync(readFileSync(path.resolve(fixturesDir, '../public/demo/synth-shift-extreme-001.cbr.jsonl.gz'))).toString('utf8');
const large = parseReplay(largeText);
const smallIndex = indexLayout(small.header.layout);

describe('keyframe conformance (reconstruction from deltas only)', () => {
  it('reconstructs every keyframe of the small fixture with a matching state_hash', async () => {
    const res = await verifyKeyframes(small);
    expect(res.firstMismatch).toBeUndefined();
    expect(res.ok).toBe(true);
    expect(res.checked).toBe(60);
  });

  it('reconstructs every keyframe of the shift-extreme fixture', async () => {
    const res = await verifyKeyframes(large);
    expect(res.reason).toBeUndefined();
    expect(res.ok).toBe(true);
    expect(res.checked).toBe(60);
  });

  it('applying ticks 0..59 to the initial state equals keyframe 59 structurally', () => {
    const st = initialState(small.header);
    for (let t = 0; t <= 59; t++) applyTick(st, small.ticks[t] as TickRecord, smallIndex);
    const kf = small.keyframes.get(59);
    expect(kf).toBeDefined();
    expect(toKeyframeState(st)).toEqual(kf?.state);
  });

  it('a state loaded from a keyframe round-trips to the same canonical state', async () => {
    const kf = small.keyframes.get(599);
    expect(kf).toBeDefined();
    if (!kf) return;
    const st = stateFromKeyframe(small.header, kf);
    expect(toKeyframeState(st)).toEqual(kf.state);
    expect(await canonicalHash(toKeyframeState(st))).toBe(kf.state_hash);
  });

  it('reports the first mismatching keyframe when a delta is corrupted (negative case)', async () => {
    const corrupted = parseReplay(loadFixtureText('synth-small-001.cbr.jsonl'));
    // A tick right before a keyframe, so the dropped advance cannot be masked by a later recorded transfer.
    const tick = corrupted.ticks.find((r) => r.t > 60 && r.t % 60 === 59 && r.mv.length > 0);
    expect(tick).toBeDefined();
    if (!tick) return;
    tick.mv = tick.mv.slice(1);
    const res = await verifyKeyframes(corrupted);
    expect(res.ok).toBe(false);
    expect(res.firstMismatch).toBe(Math.floor(tick.t / 60) * 60 + 59);
  });

  it('reports a keyframe whose own state_hash is inconsistent', async () => {
    const corrupted = parseReplay(loadFixtureText('synth-small-001.cbr.jsonl'));
    const kf = corrupted.keyframes.get(179);
    if (!kf) throw new Error('missing keyframe');
    kf.state_hash = '0'.repeat(64);
    const res = await verifyKeyframes(corrupted);
    expect(res.ok).toBe(false);
    expect(res.firstMismatch).toBe(179);
  });
});

describe('Reconstructor random access', () => {
  it('random-access states equal sequential states and keyframes', async () => {
    const r = new Reconstructor(small);
    const seq = initialState(small.header);
    let seqT = -1;
    const sample = [0, 1, 58, 59, 60, 61, 119, 120, 777, 1234, 2399, 3598, 3599];
    for (const t of sample) {
      while (seqT < t) applyTick(seq, small.ticks[++seqT] as TickRecord, smallIndex);
      const state = r.stateAt(t);
      expect(state.t).toBe(t);
      expect(toKeyframeState(state)).toEqual(toKeyframeState(seq));
      const kf = small.keyframes.get(t);
      if (kf) expect(await canonicalHash(toKeyframeState(state))).toBe(kf.state_hash);
    }
    // Backwards and forwards again (cursor invalidation).
    const back = r.stateAt(100);
    const fresh = new Reconstructor(small).stateAt(100);
    expect(toKeyframeState(back)).toEqual(toKeyframeState(fresh));
    expect(r.warnings).toEqual([]);
  });

  it('exposes display statuses from st records', () => {
    const r = new Reconstructor(small);
    const faulted = r.stateAt(450);
    expect(faulted.segStatus.get('main_3')).toBe('FAULTED');
    expect(r.stateAt(530).segStatus.get('main_3')).toBe('RUNNING');
    expect(r.stateAt(520).faultSeg.has('main_3')).toBe(false);
    expect(r.stateAt(519).faultSeg.get('main_3')).toEqual(['F1']);
    expect(r.stateAt(720).divHealth.get('DV4')).toEqual({ health: 'STUCK', exit: 0 });
    expect(r.stateAt(550).segStatus.get('feed_D05')).toBe('LOCKED_OUT');
    expect(r.stateAt(170).segStatus.get('dock_2')).toBe('STOPPED');
  });
});
