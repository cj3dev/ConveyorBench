import { describe, expect, it } from 'vitest';
import { TRUCK_BOXES, TRUCK_WHEELS, type TruckPiece } from './truckModel';

// The bay a truck parks in (plantGeometry.ts): lines 2.5 m either side of its centre, 7 m long, and the line nearest
// the plant at +3.5 m. The truck may overhang the bay's far end a little (its cab), never the plant side.
const BAY_HALF_WIDTH = 2.5;
const BAY_PLANT_SIDE = 3.5;

const extent = (p: TruckPiece, wheel: boolean) => {
  // A wheel is a cylinder on its side: s = [diameter, width, diameter], its width along x.
  const [sx, sy, sz] = wheel ? [p.s[1], p.s[0], p.s[2]] : p.s;
  return { x: [p.p[0] - sx / 2, p.p[0] + sx / 2], y: [p.p[1] - sy / 2, p.p[1] + sy / 2], z: [p.p[2] - sz / 2, p.p[2] + sz / 2] };
};
const all = [...TRUCK_BOXES.map((p) => ({ p, wheel: false })), ...TRUCK_WHEELS.map((p) => ({ p, wheel: true }))];

describe('the parked truck', () => {
  it('stays inside its bay, above the floor and short of the plant', () => {
    for (const { p, wheel } of all) {
      const e = extent(p, wheel);
      expect(Math.max(Math.abs(e.x[0]), Math.abs(e.x[1])), JSON.stringify(p)).toBeLessThanOrEqual(BAY_HALF_WIDTH);
      expect(e.y[0], JSON.stringify(p)).toBeGreaterThanOrEqual(0);
      expect(e.z[1], JSON.stringify(p)).toBeLessThan(BAY_PLANT_SIDE);
      expect(e.z[0], JSON.stringify(p)).toBeGreaterThan(-BAY_PLANT_SIDE - 1);
    }
  });

  it('stands on four round wheels at the corners, each tyre on the floor', () => {
    const tyres = TRUCK_WHEELS.filter((w) => w.s[0] >= 0.8);
    expect(tyres).toHaveLength(4);
    for (const tyre of tyres) expect(tyre.p[1] - tyre.s[0] / 2).toBeCloseTo(0, 6);
    expect(new Set(tyres.map((w) => Math.sign(w.p[0])))).toEqual(new Set([-1, 1]));
    expect(new Set(tyres.map((w) => w.p[2])).size).toBe(2);
    // Hubs and axle caps sit on the tyres' axles and stand a little proud of them.
    for (const w of TRUCK_WHEELS.filter((w) => w.s[0] < 0.8)) {
      const tyre = tyres.find((t) => t.p[0] === w.p[0] && t.p[2] === w.p[2]);
      expect(tyre, JSON.stringify(w)).toBeDefined();
      expect(w.p[1]).toBe(tyre!.p[1]);
      expect(w.s[1]).toBeGreaterThan(tyre!.s[1]);
    }
  });

  it('drives off cab first: headlamps on the front, tail lamps on the back, all lamps unlit', () => {
    const lamps = TRUCK_BOXES.filter((p) => p.lamp);
    const front = Math.min(...TRUCK_BOXES.map((p) => p.p[2] - p.s[2] / 2));
    const back = Math.max(...TRUCK_BOXES.map((p) => p.p[2] + p.s[2] / 2));
    const white = lamps.filter((p) => p.color === '#fff4cf');
    const red = lamps.filter((p) => p.color === '#d0463b');
    expect(white).toHaveLength(2);
    expect(red).toHaveLength(2);
    for (const p of white) expect(p.p[2]).toBeLessThan(front + 0.3);
    for (const p of red) expect(p.p[2]).toBeGreaterThan(back - 0.3);
  });
});
