import { readFileSync } from 'node:fs';
import path from 'node:path';
import { gunzipSync } from 'node:zlib';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { buildIndex } from './derive';
import { parseReplay, verifyChain } from './parse';
import { verifyKeyframes } from './reconstruct';
import { fixturesDir } from './test-util';
import { playhead, useViewer } from '../store';

// Genuine engine aborts: a controller that crashes on its first step (tick 0) or its second (tick 1) ends the episode
// through Engine.abort("CONTROLLER_CRASH"). Produced by tools/gen-aborted-fixtures.py; the scorer's Results for them
// are pinned in test-fixtures/scorer-results.json (tools/score-engine-replays.py).
const pinned = JSON.parse(readFileSync(path.join(fixturesDir, 'scorer-results.json'), 'utf8'));
const load = (name: string) => parseReplay(gunzipSync(readFileSync(path.join(fixturesDir, name))).toString('utf8'));
const FIXTURES = [
  { name: 'engine-aborted-S-dev-nominal-001-crash-at-tick-0.cbr.jsonl.gz', ticks: 0, keyframes: 0 },
  { name: 'engine-aborted-S-dev-nominal-001-crash-at-tick-1.cbr.jsonl.gz', ticks: 1, keyframes: 1 },
];

describe('genuine engine aborts (CONTROLLER_CRASH)', () => {
  for (const { name, ticks, keyframes } of FIXTURES) {
    it(`${ticks}-tick abort verifies and summarizes like the official scorer`, async () => {
      const replay = load(name);
      expect(replay.ticks).toHaveLength(ticks);
      expect(replay.footer?.status).toBe('CONTROLLER_CRASH');
      expect(await verifyChain(replay)).toMatchObject({ ok: true, verdict: 'verified' });
      expect(await verifyKeyframes(replay)).toMatchObject({ ok: true, checked: keyframes });
      const summary = buildIndex(replay).summary;
      const scorer = pinned.replays[name].result;
      expect(summary.status).toBe(scorer.status);
      expect(summary.success).toBe(scorer.success);
      expect(summary.objectives.filter((o) => !o.ok).map((o) => o.id).sort()).toEqual([...scorer.failed_objectives].sort());
      expect(summary.counters.arrived).toBe(scorer.counts.arrived);
    });
  }
});

class FakeWorker {
  static latest: FakeWorker;
  onmessage: ((ev: { data: unknown }) => void) | null = null;
  onerror: unknown = null;
  constructor() {
    FakeWorker.latest = this;
  }
  postMessage() {}
  terminate() {}
}
afterEach(() => vi.unstubAllGlobals());

describe('the playhead of a zero-tick replay', () => {
  it('stays at 0 however the controls and shared links move it', async () => {
    vi.stubGlobal('Worker', FakeWorker);
    const replay = load(FIXTURES[0]!.name);
    useViewer.getState().loadText('ignored by the fake worker', 'zero-tick');
    FakeWorker.latest.onmessage?.({ data: { type: 'done', replay, bytes: 1, chain: { ok: true, fingerprint: 'a'.repeat(64) }, keyframes: { ok: true, checked: 0, warnings: [] } } });
    expect(useViewer.getState().phase).toBe('ready');
    expect(useViewer.getState().horizon).toBe(0);
    useViewer.getState().step(1); // ArrowRight
    expect(useViewer.getState().tick).toBe(0);
    expect(playhead.tau).toBe(0);
    useViewer.getState().seek(451); // ?t=451 on a link to an aborted run
    expect(useViewer.getState().tick).toBe(0);
    expect(playhead.tau).toBe(0);
  });
});
