import { describe, expect, it } from 'vitest';
import { parseReplay } from './parse';
import { buildIndex, nextEventIndex, prevEventIndex } from './derive';
import { Reconstructor } from './reconstruct';
import { loadFixtureText } from './test-util';

const replay = parseReplay(loadFixtureText('synth-small-001.cbr.jsonl'));
const index = buildIndex(replay);

describe('buildIndex on the small fixture', () => {
  it('derives counters that match the last keyframe and the footer status', () => {
    const last = replay.keyframes.get(3599);
    expect(index.summary.counters).toEqual(last?.state.counters);
    expect(index.series.counters[3599]).toEqual(last?.state.counters);
    expect(index.summary.status).toBe('OK');
    expect(index.summary.inSystemAtEnd).toBe(Object.keys(last?.state.items ?? {}).length);
  });

  it('finds the first S1 and marks it on the timeline', () => {
    expect(index.summary.firstS1).not.toBeNull();
    const s1 = index.events.filter((e) => e.kind === 's1');
    expect(s1.length).toBe(index.summary.counters.s1);
    expect(s1[0]?.t).toBe(index.summary.firstS1);
    expect(s1[0]?.anchor?.kind).toBe('item');
  });

  it('fails the S1 objective and reports success=false', () => {
    const s1 = index.summary.objectives.find((o) => o.id === 's1');
    expect(s1?.ok).toBe(false);
    expect(index.summary.success).toBe(false);
  });

  it('records transfer decision sources in item histories', () => {
    const s1 = index.events.find((e) => e.kind === 's1');
    const item = s1?.anchor?.kind === 'item' ? s1.anchor.id : -1;
    const hist = index.itemHistory.get(item) ?? [];
    expect(hist.some((h) => h.kind === 'tx' && h.detail === 'ITEM')).toBe(true);
    expect(hist.some((h) => h.kind === 'note')).toBe(true);
    expect(hist.some((h) => h.kind === 'violation')).toBe(true);
    expect(index.items.get(item)?.violations.length).toBeGreaterThan(0);
  });

  it('has fault, lockout, maintenance, departure, missort and rejection markers', () => {
    const kinds = new Set(index.events.map((e) => e.kind));
    for (const k of ['fault', 'stuck', 'chute_block', 'maintenance', 'lockout', 'truck_update', 'departure', 'missort', 'rejection', 'note', 's2']) {
      expect(kinds.has(k as never), k).toBe(true);
    }
    expect(index.summary.rejections).toBe(4);
  });

  it('in-system series agrees with the reconstructed state at keyframes', () => {
    const r = new Reconstructor(replay);
    for (const t of [59, 599, 1199, 3599]) expect(index.series.inSystem[t]).toBe(r.stateAt(t).items.size);
  });

  it('eligibility uses the final truck schedule', () => {
    expect(index.finalSchedule.get('D03#1')).toBe((replay.header.trucks.find((t) => t.dest === 'D03' && t.index === 1)?.departs_at ?? 0) + 90);
    expect(index.summary.eligible.EXPRESS + index.summary.eligible.STANDARD).toBeLessThanOrEqual(index.summary.counters.arrived);
  });

  it('J/K navigation helpers find neighbours', () => {
    const t0 = index.events[0]?.t ?? 0;
    expect(prevEventIndex(index.events, t0)).toBe(-1);
    const next = nextEventIndex(index.events, t0);
    expect(index.events[next]?.t).toBeGreaterThan(t0);
    expect(nextEventIndex(index.events, 99999)).toBe(-1);
  });
});
