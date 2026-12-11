// CHAOS mode (just for fun, not part of the benchmark): tests of the toy physics core, in node.
import { describe, expect, it } from 'vitest';
import {
  MAX_SPEED,
  beltFactor,
  createWorld,
  drainEvents,
  fireIncident,
  fling,
  isParcelActive,
  placeParcel,
  setTarget,
  step,
  type World,
} from './engine';
import { INCIDENT_KINDS } from './incidents';
import { BELT_TOP } from './plant';
import { mulberry32 } from './rng';

const snapshot = (w: World) => [w.px, w.py, w.pz, w.vx, w.vy, w.vz, w.rx, w.ry, w.rz].map((a) => Array.from(a));

/** A quiet world: one parcel, no incidents, no prefill; parcel 0 is placed by the test. */
function quiet(seed = 1): World {
  const w = createWorld(mulberry32(seed), { capacity: 4, target: 1, chaos: 0, prefill: false });
  return w;
}

describe('CHAOS physics core', () => {
  it('is deterministic: the same seed and inputs give the identical state', () => {
    const run = () => {
      const w = createWorld(mulberry32(42), { capacity: 600, target: 400, chaos: 1 });
      for (let s = 0; s < 900; s++) {
        if (s === 100) fireIncident(w, 'earthquake');
        if (s === 300) fling(w, 5, 3, 12, -2);
        step(w);
      }
      return { state: snapshot(w), stats: { ...w.stats }, events: drainEvents(w).map((e) => e.text) };
    };
    const a = run(),
      b = run();
    expect(a.stats.incidents).toBeGreaterThan(0);
    expect(a.stats).toEqual(b.stats);
    expect(a.events).toEqual(b.events);
    expect(a.state).toEqual(b.state);
    // A different seed really differs (the comparison above can fail).
    const c = createWorld(mulberry32(43), { capacity: 600, target: 400, chaos: 1 });
    for (let s = 0; s < 900; s++) step(c);
    expect(snapshot(c)).not.toEqual(a.state);
  });

  it('stays stable with 1,500 parcels for 3,000 steps with every incident fired', () => {
    const w = createWorld(mulberry32(7), { capacity: 1500, target: 1500, chaos: 1 });
    const fired = new Set<string>();
    for (let s = 0; s < 3000; s++) {
      if (s % 120 === 0) {
        const kind = INCIDENT_KINDS[(s / 120) % INCIDENT_KINDS.length]!;
        if (fireIncident(w, kind)) fired.add(kind);
      }
      if (s === 1500) fireIncident(w, 'reverse', -1);
      step(w);
    }
    expect([...fired].sort()).toEqual([...INCIDENT_KINDS].sort());
    expect(w.capacity).toBe(1500);
    expect(w.px.length).toBe(1500);
    let active = 0,
      queued = 0;
    for (let i = 0; i < w.capacity; i++) {
      for (const a of [w.px, w.py, w.pz, w.vx, w.vy, w.vz, w.rx, w.ry, w.rz]) expect(Number.isFinite(a[i])).toBe(true);
      const speed = Math.hypot(w.vx[i]!, w.vy[i]!, w.vz[i]!);
      expect(speed).toBeLessThanOrEqual(MAX_SPEED + 1e-9);
      if (w.state[i] === 2) active++;
      else if (w.state[i] === 1) queued++;
    }
    // Every parcel is either in the hall or waiting at a dock: none lost, none duplicated.
    expect(active + queued).toBe(1500);
    expect(active).toBeGreaterThan(500);
    expect(w.stats.longestFlight).toBeGreaterThan(3);
  }, 120000);

  it('recycles a parcel thrown out of the hall back to a dock', () => {
    const w = quiet();
    placeParcel(w, 0, 0, 5, 0, 0, 0, 0);
    fling(w, 0, 39, 5, 0);
    let recycledAt = -1;
    for (let s = 0; s < 600 && recycledAt < 0; s++) {
      step(w);
      if (w.stats.recycled > 0) recycledAt = s;
    }
    expect(recycledAt).toBeGreaterThan(0);
    // It drops back in at one of the docks.
    for (let s = 0; s < 120 && !isParcelActive(w, 0); s++) step(w);
    expect(isParcelActive(w, 0)).toBe(true);
    const nearDock = w.plant.docks.some((d) => Math.abs(w.px[0]! - d.x) < 4 && Math.abs(w.pz[0]! - d.z) < 2);
    expect(nearDock).toBe(true);
  });

  it('recycles a parcel resting on the floor away from the belts', () => {
    const w = quiet();
    placeParcel(w, 0, 0, 0.5, 0);
    for (let s = 0; s < 60 * 5; s++) step(w);
    expect(w.stats.recycled).toBe(1);
  });

  it('belts convey: a parcel resting on a belt moves along it', () => {
    const w = quiet();
    const y = BELT_TOP + w.hy[0]!;
    placeParcel(w, 0, -20, y, -10); // on S1, which runs towards +x
    for (let s = 0; s < 60; s++) step(w);
    expect(w.px[0]! - -20).toBeGreaterThan(1.5);
    expect(Math.abs(w.pz[0]! - -10)).toBeLessThan(0.2);
    expect(Math.abs(w.py[0]! - y)).toBeLessThan(0.05);
    // Reversed, it comes back.
    fireIncident(w, 'reverse', 0);
    expect(beltFactor(w, 0)).toBe(-1);
    const x = w.px[0]!;
    for (let s = 0; s < 60; s++) step(w);
    expect(w.px[0]!).toBeLessThan(x - 1);
  });

  it('a fling impulse sends a parcel flying', () => {
    const w = quiet();
    placeParcel(w, 0, 0, 0.5, 0);
    for (let s = 0; s < 10; s++) step(w);
    const x = w.px[0]!;
    fling(w, 0, 6, 8, 0);
    for (let s = 0; s < 20; s++) step(w);
    expect(w.py[0]!).toBeGreaterThan(1.5);
    expect(w.px[0]! - x).toBeGreaterThan(1.5);
    for (let s = 0; s < 120; s++) step(w);
    expect(w.stats.longestFlight).toBeGreaterThan(3);
  });

  it('parcels rest on the floor and on belts without sinking', () => {
    const w = createWorld(mulberry32(3), { capacity: 400, target: 400, chaos: 0 });
    for (let s = 0; s < 600; s++) step(w);
    for (let i = 0; i < w.capacity; i++) {
      if (!isParcelActive(w, i)) continue;
      expect(w.py[i]! - w.hy[i]!).toBeGreaterThan(-0.02);
    }
  });

  it('changing the parcel count keeps every parcel accounted for', () => {
    const w = createWorld(mulberry32(5), { capacity: 1500, target: 400, chaos: 0.5 });
    for (let s = 0; s < 200; s++) step(w);
    setTarget(w, 100);
    for (let s = 0; s < 50; s++) step(w);
    let on = 0;
    for (let i = 0; i < w.capacity; i++) if (w.state[i] !== 0) on++;
    expect(on).toBe(100);
    setTarget(w, 1500);
    for (let s = 0; s < 50; s++) step(w);
    on = 0;
    for (let i = 0; i < w.capacity; i++) if (w.state[i] !== 0) on++;
    expect(on).toBe(1500);
  });
});
