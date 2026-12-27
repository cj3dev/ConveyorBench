import { describe, expect, it } from 'vitest';
import { FLAG_EXPRESS, FLAG_HAZMAT, FLAG_HEAVY, labelForMode, parcelFlags, truckPose } from './visualEncoding';
import { parseReplay } from '../replay/parse';
import { loadFixtureText } from '../replay/test-util';
import { buildLayoutGeometry } from './layoutGeometry';
import { buildPlant } from './plantGeometry';

describe('mode-specific scene labels', () => {
  it.each(['DV01', 'C02 / D01 · 0/100', 'OUTBOUND / DISPATCH', 's12 / FAULTED'])('hides the expert label %s in simple mode', text => {
    expect(labelForMode({ text }, 'simple')).toBeNull();
    expect(labelForMode({ text }, 'expert')).toBe(text);
  });
  it('shows only the recorded destination while preserving the expert counter', () => {
    const label = { text: 'C02 / D01 · 0/100', simpleText: 'D01' };
    expect(labelForMode(label, 'simple')).toBe('D01');
    expect(labelForMode(label, 'expert')).toBe('C02 / D01 · 0/100');
  });
  it('allows selected labels without adding labels to expert mode', () => {
    const label = { text: '', simpleOnly: true, simpleText: 'Switch DV01 · stuck' };
    expect(labelForMode(label, 'simple')).toBe('Switch DV01 · stuck');
    expect(labelForMode(label, 'expert')).toBeNull();
  });
});

describe('recorded-departure truck presentation', () => {
  it('shows a truck only if a pending recorded departure exists', () => {
    expect(truckPose(true, null, false)).toEqual({ offset: 0, opacity: 1, phase: 'docked' });
    expect(truckPose(false, null, false)).toBeNull();
  });
  it('drives away from the dock after a recorded departure', () => {
    expect(truckPose(false, 0, false)?.offset).toBeCloseTo(0);
    expect(truckPose(false, .8, false)?.offset).toBeLessThan(truckPose(false, .2, false)!.offset);
    expect(truckPose(false, 1.26, false)).toBeNull();
  });
  it('fades in only a truck that remains in the current schedule, without driving it in', () => {
    const early = truckPose(true, 1.3, false)!, late = truckPose(true, 2.4, false)!;
    expect(early.phase).toBe('appearing');
    expect(early.offset).toBe(0);
    expect(late.offset).toBe(0);
    expect(early.opacity).toBeGreaterThan(0);
    expect(late.opacity).toBeGreaterThan(early.opacity);
    expect(late.opacity).toBeLessThan(1);
    expect(truckPose(true, 2.5, false)).toEqual({ offset: 0, opacity: 1, phase: 'docked' });
    expect(truckPose(false, 2.4, false)).toBeNull();
  });
  it('cuts directly to recorded schedule state under reduced motion', () => {
    expect(truckPose(true, .5, true)).toEqual({ offset: 0, opacity: 1, phase: 'docked' });
    expect(truckPose(false, .5, true)).toBeNull();
  });
});

describe('parcel flag encoding', () => {
  const base = { hazmat: false, weight: 'L', prio: 'STANDARD' };
  it('encodes each recorded attribute on its own decal bit', () => {
    expect(parcelFlags(base)).toBe(0);
    expect(parcelFlags({ ...base, hazmat: true })).toBe(FLAG_HAZMAT);
    expect(parcelFlags({ ...base, weight: 'H' })).toBe(FLAG_HEAVY);
    expect(parcelFlags({ ...base, prio: 'EXPRESS' })).toBe(FLAG_EXPRESS);
    expect(parcelFlags({ hazmat: true, weight: 'H', prio: 'EXPRESS' })).toBe(7);
  });
  it('keeps the bits the shader and atlas decode', () => {
    expect([FLAG_HAZMAT, FLAG_HEAVY, FLAG_EXPRESS]).toEqual([1, 2, 4]);
  });
});

describe('simple-mode plant labels', () => {
  const replay = parseReplay(loadFixtureText('synth-small-001.cbr.jsonl'));
  const { labels } = buildPlant(replay.header, buildLayoutGeometry(replay.header.layout));
  it('hides zone banners in simple mode', () => {
    const banners = labels.filter(l => replay.header.layout.zones.some(z => z.tags.length && l.text.startsWith(z.name.toUpperCase())));
    expect(banners.length).toBeGreaterThan(0);
    for (const b of banners) {
      expect(labelForMode(b, 'simple')).toBeNull();
      expect(labelForMode(b, 'expert')).toBe(b.text);
    }
  });
  it('shows only destination ids in simple mode', () => {
    const shown = labels.map(l => labelForMode(l, 'simple')).filter(Boolean);
    expect(new Set(shown)).toEqual(new Set(replay.header.destinations.map(d => d.id)));
    const chutes = replay.header.layout.nodes.filter(n => n.kind === 'CHUTE');
    expect(shown).toHaveLength(chutes.length);
    expect(labels.filter(l => l.simpleText).every(l => l.location === true)).toBe(true);
  });
});
