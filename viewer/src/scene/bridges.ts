/** The replay is a plan view. Height separates long return and bypass belts from the chutes
 * they cross. It has no role in routing, speed, slot spacing, safety or recorded events. */
import * as THREE from "three";
import type { Layout } from "../replay/model";
import { buildLayoutGeometry, pointAlong, type SegmentGeometry, type Vec3 } from "./layoutGeometry";

const DECK_LIFT = 1.9;
const TOE = 1.4;
const CREST = 7;

export function bridge(seg: SegmentGeometry): SegmentGeometry {
  const { length, cum } = seg;
  if (
    cum.length < 4 ||
    length < 2 * CREST + 2 ||
    cum[1]! < CREST + 1 ||
    length - cum[cum.length - 2]! < CREST + 1
  )
    return seg;
  // All distances remain in the original plan. Interpolate only the drawing height.
  const stations = [0, TOE, CREST, ...cum.slice(1, -1), length - CREST, length - TOE, length];
  const points = [
    pointAlong(seg, 0),
    pointAlong(seg, TOE),
    pointAlong(seg, CREST),
    ...seg.points.slice(1, -1).map(([x, , z]): Vec3 => [x, DECK_LIFT, z]),
    pointAlong(seg, length - CREST),
    pointAlong(seg, length - TOE),
    pointAlong(seg, length),
  ];
  points[2]![1] = points[points.length - 3]![1] = DECK_LIFT;
  return { ...seg, points, cum: stations };
}

/** Leave open spans over ground-level lanes so the uprights cannot stand on a live belt. */
export function aboveLane(segments: Iterable<SegmentGeometry>, x: number, z: number) {
  for (const seg of segments) {
    for (let i = 1; i < seg.points.length; i++) {
      const a = seg.points[i - 1]!,
        b = seg.points[i]!;
      if (a[1] > 0 || b[1] > 0) continue;
      const dx = b[0] - a[0],
        dz = b[2] - a[2];
      const t = Math.max(0, Math.min(1, ((x - a[0]) * dx + (z - a[2]) * dz) / (dx * dx + dz * dz || 1)));
      if (Math.hypot(x - a[0] - dx * t, z - a[2] - dz * t) < 1.22) return true;
    }
  }
  return false;
}

export function buildSceneGeometry(layout: Layout) {
  const geo = buildLayoutGeometry(layout);
  const nodes = new Map(layout.nodes.map((n) => [n.id, n.kind]));
  for (const s of layout.segments) {
    if (nodes.get(s.from) !== "DIVERT" || nodes.get(s.to) !== "MERGE") continue;
    const seg = geo.segments.get(s.id);
    if (seg) geo.segments.set(s.id, bridge(seg));
  }
  return geo;
}

/** Keep the carton, top decal and shadow together on the two straight inclines. */
export function beltNormal(seg: SegmentGeometry | undefined, p: Vec3, out: THREE.Vector3) {
  out.set(0, 1, 0);
  if (!seg || p[1] <= 0 || p[1] >= DECK_LIFT || seg.points.length < 8) return out;
  for (const i of [1, seg.points.length - 3]) {
    const a = seg.points[i]!,
      b = seg.points[i + 1]!;
    if (a[1] === b[1]) continue;
    const t = (p[1] - a[1]) / (b[1] - a[1]);
    const dx = b[0] - a[0],
      dz = b[2] - a[2];
    if (Math.hypot(p[0] - a[0] - t * dx, p[2] - a[2] - t * dz) > 0.001) continue;
    const slope = (a[1] - b[1]) / (dx * dx + dz * dz);
    return out.set(slope * dx, 1, slope * dz).normalize();
  }
  return out;
}
