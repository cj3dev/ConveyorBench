/**
 * CHAOS mode (just for fun, not part of the benchmark): the procedurally built toy plant.
 * Pure data, no React or three.js, shared by the physics core and the renderer.
 *
 * Axes: y is up, the floor is y = 0. Every belt runs along x or z, so solids are axis-aligned boxes.
 * Angles in the floor plane are measured from +x towards +z: direction (cos a, sin a).
 */

export const BELT_TOP = 0.9;
export const BELT_SPEED = 2.2;
export const FEEDER_SPEED = 3;
export const RAIL_TOP = 1.32;
export const BIN_WALL_TOP = 1.15;
/** Parcels that cross these limits leave the hall and are recycled to a dock. */
export const HALL = { minX: -56, maxX: 56, minZ: -36, maxZ: 36, floorY: 0, killY: -4, ceilingY: 80 } as const;

export type SolidKind = 'belt' | 'rail' | 'bin' | 'dock' | 'trailer' | 'housing' | 'robot' | 'jam';

export interface Solid {
  kind: SolidKind;
  minX: number;
  minY: number;
  minZ: number;
  maxX: number;
  maxY: number;
  maxZ: number;
  /** Index into `belts` when kind is 'belt', else -1. */
  belt: number;
  /** Robots and jam gates switch on and off; everything else stays active. */
  active: boolean;
  /** A moving solid (the maintenance robot) carries its velocity into contacts. */
  vx: number;
  vy: number;
  vz: number;
}

export interface Belt {
  name: string;
  /** Centre and half extents of the conveying strip in the floor plane. */
  cx: number;
  cz: number;
  hx: number;
  hz: number;
  /** Unit direction of travel. */
  dx: number;
  dz: number;
  speed: number;
  /** Unit vector pointing to the belt's "outer" side (where a diverter pushes, or where a sweep throws). */
  ox: number;
  oz: number;
  feeder: boolean;
  solid: number;
}

export interface Paddle {
  name: string;
  belt: number;
  /** Pivot on the belt edge. */
  px: number;
  pz: number;
  /** Angle of the closed paddle (pointing downstream along the edge). */
  base: number;
  /** +1 or -1: which way an increasing swing turns, chosen so it sweeps across the belt to the bin side. */
  side: number;
  length: number;
  thickness: number;
  y0: number;
  y1: number;
  /** The normal opening angle. */
  open: number;
}

export interface Dock {
  name: string;
  /** Where parcels drop in, above the start of the dock's feeder belt. */
  x: number;
  z: number;
  /** Direction of the feeder (parcels from a parcel cannon fly this way). */
  dx: number;
  dz: number;
  feeder: number;
}

export interface Bin {
  name: string;
  minX: number;
  maxX: number;
  minZ: number;
  maxZ: number;
  color: string;
}

export interface Plant {
  belts: Belt[];
  solids: Solid[];
  paddles: Paddle[];
  docks: Dock[];
  bins: Bin[];
  /** Index of the maintenance robot's solid and of the jam gate's solid (both start inactive). */
  robot: number;
  jam: number;
}

const BIN_COLORS = ['#8ab4f8', '#4fb286', '#e69f00', '#cc79a7', '#56b4e9', '#e0d36a'];

function solid(kind: SolidKind, minX: number, minY: number, minZ: number, maxX: number, maxY: number, maxZ: number, belt = -1): Solid {
  return { kind, minX, minY, minZ, maxX, maxY, maxZ, belt, active: true, vx: 0, vy: 0, vz: 0 };
}

/** Builds the plant: a rectangular main loop, three west docks and one east dock, six diverters with bins. */
export function buildPlant(): Plant {
  const belts: Belt[] = [];
  const solids: Solid[] = [];
  const paddles: Paddle[] = [];
  const docks: Dock[] = [];
  const bins: Bin[] = [];

  function addBelt(name: string, minX: number, maxX: number, minZ: number, maxZ: number, dx: number, dz: number, ox: number, oz: number, feeder = false): number {
    const index = belts.length;
    const s = solids.length;
    solids.push(solid('belt', minX, 0, minZ, maxX, BELT_TOP, maxZ, index));
    belts.push({
      name,
      cx: (minX + maxX) / 2,
      cz: (minZ + maxZ) / 2,
      hx: (maxX - minX) / 2,
      hz: (maxZ - minZ) / 2,
      dx,
      dz,
      speed: feeder ? FEEDER_SPEED : BELT_SPEED,
      ox,
      oz,
      feeder,
      solid: s,
    });
    return index;
  }
  const rail = (minX: number, minZ: number, maxX: number, maxZ: number) => solids.push(solid('rail', minX, 0, minZ, maxX, RAIL_TOP, maxZ));

  // The main loop, clockwise seen from above with +z towards the viewer: south runs +x, east +z, north -x, west -z.
  // Each belt owns the corner square it turns out of.
  const south = addBelt('S1', -25, 23, -11, -9, 1, 0, 0, -1);
  addBelt('E1', 23, 25, -11, 9, 0, 1, 1, 0);
  const north = addBelt('N1', -23, 25, 9, 11, -1, 0, 0, 1);
  addBelt('W1', -25, -23, -9, 11, 0, -1, -1, 0);
  // Corner rails on the outside of each turn, inner rails where docks feed in.
  rail(25, -11.25, 25.25, -6.5); // SE, east face
  rail(21, -11.25, 25.25, -11); // SE, south face
  rail(25, 6.5, 25.25, 11.25); // NE
  rail(21, 11, 25.25, 11.25);
  rail(-25.25, 6.5, -25, 11.25); // NW
  rail(-25.25, 11, -21, 11.25);
  rail(-25.25, -11.25, -25, -6.5); // SW
  rail(-25.25, -11.25, -21, -11);
  rail(-23, -8.6, -22.75, 8.6); // west inner rail (the docks push across it)
  rail(22.75, -8.6, 23, 8.6); // east inner rail

  // Diverters: the pivot sits on the inner edge, the closed paddle points downstream along it, and opening swings it
  // across the belt towards the bin on the outer side.
  let binIndex = 0;
  for (const x of [-14, -2, 10]) {
    paddles.push({ name: `D${paddles.length + 1}`, belt: south, px: x, pz: -9.05, base: 0, side: -1, length: 2.7, thickness: 0.12, y0: BELT_TOP - 0.05, y1: BELT_TOP + 0.75, open: 0.72 });
    const minX = x + 0.2,
      maxX = x + 4.6,
      minZ = -15.2,
      maxZ = -11;
    bins.push({ name: `Bin ${binIndex + 1}`, minX, maxX, minZ, maxZ, color: BIN_COLORS[binIndex++ % BIN_COLORS.length] as string });
    solids.push(solid('bin', minX - 0.15, 0, minZ, minX, BIN_WALL_TOP, maxZ));
    solids.push(solid('bin', maxX, 0, minZ, maxX + 0.15, BIN_WALL_TOP, maxZ));
    solids.push(solid('bin', minX - 0.15, 0, minZ - 0.15, maxX + 0.15, BIN_WALL_TOP, minZ));
  }
  for (const x of [14, 2, -10]) {
    paddles.push({ name: `D${paddles.length + 1}`, belt: north, px: x, pz: 9.05, base: Math.PI, side: -1, length: 2.7, thickness: 0.12, y0: BELT_TOP - 0.05, y1: BELT_TOP + 0.75, open: 0.72 });
    const minX = x - 4.6,
      maxX = x - 0.2,
      minZ = 11,
      maxZ = 15.2;
    bins.push({ name: `Bin ${binIndex + 1}`, minX, maxX, minZ, maxZ, color: BIN_COLORS[binIndex++ % BIN_COLORS.length] as string });
    solids.push(solid('bin', minX - 0.15, 0, minZ, minX, BIN_WALL_TOP, maxZ));
    solids.push(solid('bin', maxX, 0, minZ, maxX + 0.15, BIN_WALL_TOP, maxZ));
    solids.push(solid('bin', minX - 0.15, 0, maxZ, maxX + 0.15, BIN_WALL_TOP, maxZ + 0.15));
  }
  // Diverter housings: a small cabinet behind each pivot, on the inner side.
  for (const p of paddles) {
    const inward = p.pz < 0 ? 1 : -1;
    const z0 = p.pz + inward * 0.05,
      z1 = p.pz + inward * 1.05;
    solids.push(solid('housing', p.px - 0.6, 0, Math.min(z0, z1), p.px + 0.6, 1.5, Math.max(z0, z1)));
  }

  // Docks: a trailer, a dock plate and a feeder belt that tips parcels onto the loop.
  for (const [i, z] of [-5, 1, 7].entries()) {
    const feeder = addBelt(`F${i + 1}`, -34, -25, z - 0.9, z + 0.9, 1, 0, 0, 1, true);
    solids.push(solid('dock', -40, 0, z - 2.2, -34, 1.2, z + 2.2));
    solids.push(solid('trailer', -50, 0.9, z - 1.3, -40.2, 3.6, z + 1.3));
    docks.push({ name: `Dock ${i + 1}`, x: -32.6, z, dx: 1, dz: 0, feeder });
  }
  {
    const z = -2;
    const feeder = addBelt('F4', 25, 34, z - 0.9, z + 0.9, -1, 0, 0, -1, true);
    solids.push(solid('dock', 34, 0, z - 2.2, 40, 1.2, z + 2.2));
    solids.push(solid('trailer', 40.2, 0.9, z - 1.3, 50, 3.6, z + 1.3));
    docks.push({ name: 'Dock 4', x: 32.6, z, dx: -1, dz: 0, feeder });
  }

  // The maintenance robot and the jam gate exist from the start, switched off until an incident needs them.
  const robot = solids.length;
  solids.push({ ...solid('robot', 0, BELT_TOP, 0, 1, BELT_TOP + 1.3, 1), active: false });
  const jam = solids.length;
  solids.push({ ...solid('jam', 0, BELT_TOP, 0, 1, BELT_TOP + 1.1, 1), active: false });

  return { belts, solids, paddles, docks, bins, robot, jam };
}

/** Is the floor point inside one of the bins? */
export function binAt(plant: Plant, x: number, z: number): number {
  for (let i = 0; i < plant.bins.length; i++) {
    const b = plant.bins[i] as Bin;
    if (x >= b.minX && x <= b.maxX && z >= b.minZ && z <= b.maxZ) return i;
  }
  return -1;
}
