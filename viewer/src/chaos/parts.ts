/**
 * CHAOS mode (just for fun, not part of the benchmark): the plant as a list of coloured boxes for one InstancedMesh.
 * Colours follow the replay viewer's plant (dark teal belts, slate frames, brass diverters), copied here on purpose.
 */
import { BELT_TOP, HALL, type Plant } from './plant';

export interface Part {
  p: [number, number, number];
  s: [number, number, number];
  color: string;
}

export const CHAOS_COLORS = {
  background: '#18232d',
  floor: '#3c4a50',
  floorLine: '#46555b',
  slab: '#202d37',
  frame: '#516774',
  leg: '#34444e',
  rail: '#c9a14a',
  housing: '#af8550',
  housingTop: '#78939e',
  paddle: '#d7a84d',
  binFloor: '#14232b',
  binWall: '#6f8793',
  dock: '#53636a',
  trailer: '#2b3a44',
  trailerDoor: '#536c7c',
  robot: '#f5ce61',
  jam: '#e04b3c',
  hallLine: '#7a7760',
} as const;

const box = (minX: number, minY: number, minZ: number, maxX: number, maxY: number, maxZ: number, color: string): Part => ({
  p: [(minX + maxX) / 2, (minY + maxY) / 2, (minZ + maxZ) / 2],
  s: [Math.max(0.001, maxX - minX), Math.max(0.001, maxY - minY), Math.max(0.001, maxZ - minZ)],
  color,
});

/** Static boxes: belt frames and legs, rails, bins, docks, trailers, diverter cabinets, hall markings. */
export function plantParts(plant: Plant): Part[] {
  const C = CHAOS_COLORS;
  const parts: Part[] = [];
  // Hall slab under the floor, and a painted line where the hall ends (parcels past it are recycled).
  parts.push(box(HALL.minX - 1, -1, HALL.minZ - 1, HALL.maxX + 1, -0.02, HALL.maxZ + 1, C.slab));
  for (const z of [HALL.minZ + 0.5, HALL.maxZ - 0.5]) parts.push(box(HALL.minX + 0.5, 0, z - 0.06, HALL.maxX - 0.5, 0.02, z + 0.06, C.hallLine));
  for (const x of [HALL.minX + 0.5, HALL.maxX - 0.5]) parts.push(box(x - 0.06, 0, HALL.minZ + 0.5, x + 0.06, 0.02, HALL.maxZ - 0.5, C.hallLine));

  for (const s of plant.solids) {
    switch (s.kind) {
      case 'belt': {
        // Side skirts and the deck underside; the moving surface is drawn separately.
        parts.push(box(s.minX + 0.04, 0.32, s.minZ + 0.04, s.maxX - 0.04, BELT_TOP - 0.01, s.maxZ - 0.04, C.frame));
        const alongX = s.maxX - s.minX > s.maxZ - s.minZ;
        const len = alongX ? s.maxX - s.minX : s.maxZ - s.minZ;
        for (let d = 0.4; d < len; d += 3) {
          for (const side of [0, 1]) {
            const x = alongX ? s.minX + d : side ? s.maxX - 0.22 : s.minX + 0.08;
            const z = alongX ? (side ? s.maxZ - 0.22 : s.minZ + 0.08) : s.minZ + d;
            parts.push(box(x, 0, z, x + 0.14, 0.33, z + 0.14, C.leg));
          }
        }
        break;
      }
      case 'rail':
        parts.push(box(s.minX, BELT_TOP + 0.08, s.minZ, s.maxX, s.maxY, s.maxZ, C.rail));
        parts.push(box(s.minX, 0, s.minZ, s.maxX, BELT_TOP + 0.08, s.maxZ, C.leg));
        break;
      case 'bin':
        parts.push(box(s.minX, 0, s.minZ, s.maxX, s.maxY, s.maxZ, C.binWall));
        break;
      case 'housing':
        parts.push(box(s.minX, 0, s.minZ, s.maxX, s.maxY, s.maxZ, C.housing));
        parts.push(box(s.minX - 0.06, s.maxY, s.minZ - 0.06, s.maxX + 0.06, s.maxY + 0.12, s.maxZ + 0.06, C.housingTop));
        break;
      case 'dock':
        parts.push(box(s.minX, 0, s.minZ, s.maxX, s.maxY, s.maxZ, C.dock));
        break;
      case 'trailer': {
        parts.push(box(s.minX, 0.9, s.minZ, s.maxX, s.maxY, s.maxZ, C.trailer));
        const doorX = s.minX < 0 ? s.maxX : s.minX;
        parts.push(box(doorX - 0.1, 0.9, s.minZ - 0.05, doorX + 0.1, s.maxY + 0.05, s.maxZ + 0.05, C.trailerDoor));
        // Wheels.
        const wx = s.minX < 0 ? s.minX + 1.5 : s.maxX - 2.5;
        for (const z of [s.minZ + 0.1, s.maxZ - 0.5]) parts.push(box(wx, 0, z, wx + 1, 0.9, z + 0.4, '#11171c'));
        break;
      }
      default:
        break; // robot and jam gate are drawn live
    }
  }
  // Bin floors with a coloured stripe on the far wall, like the viewer's chute markers.
  for (const b of plant.bins) {
    parts.push(box(b.minX, 0, b.minZ, b.maxX, 0.03, b.maxZ, C.binFloor));
    const farZ = b.minZ < 0 ? b.minZ - 0.17 : b.maxZ + 0.17;
    parts.push(box(b.minX + 0.2, 0.75, farZ - 0.03, b.maxX - 0.2, 1.0, farZ + 0.03, b.color));
  }
  // Paddle pivots.
  for (const p of plant.paddles) parts.push(box(p.px - 0.14, BELT_TOP - 0.05, p.pz - 0.14, p.px + 0.14, p.y1 + 0.15, p.pz + 0.14, C.housingTop));
  return parts;
}
