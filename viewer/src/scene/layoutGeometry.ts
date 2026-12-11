/**
 * Shared layout geometry for the scene: layout `xy` grid units map to world units with
 * world = [x, 0, -y] (so +y in the layout points "up" in the top-down view). Slot i of a segment of
 * length L sits at parameter (i + 0.5) / L along the segment's `path` polyline (or the straight line
 * from producer to consumer when no path is given).
 */
import type { Layout, Segment } from "../replay/model";
import type { ItemLoc, PlantState } from "../replay/reconstruct";

export type Vec3 = [number, number, number];

export interface SegmentGeometry {
  id: string;
  points: Vec3[];
  /** Cumulative length at each point. */
  cum: number[];
  length: number;
  slots: number;
}

export interface LayoutGeometry {
  nodePos: Map<string, Vec3>;
  /** Sub-bin presentation offsets for chutes sharing an exact recorded anchor. */
  binDisplay: Map<string, { x: number; width: number }>;
  segments: Map<string, SegmentGeometry>;
  bounds: { min: Vec3; max: Vec3; center: Vec3; radius: number };
}

export const toWorld = (
  xy: readonly [unknown, unknown] | readonly number[],
): Vec3 => [Number(xy[0]), 0, -Number(xy[1])];

function polyline(seg: Segment, nodePos: Map<string, Vec3>): Vec3[] {
  const pts =
    seg.path && seg.path.length >= 2
      ? seg.path.map((p) => toWorld(p as [number, number]))
      : [];
  if (pts.length < 2) {
    const a = nodePos.get(seg.from);
    const b = nodePos.get(seg.to);
    return a&&b ? [a, b] : [];
  }
  return pts;
}

export function buildLayoutGeometry(layout: Layout): LayoutGeometry {
  const nodePos = new Map<string, Vec3>();
  for (const n of layout.nodes)
    nodePos.set(n.id, toWorld(n.xy as [number, number]));
  const binDisplay = new Map<string, { x: number; width: number }>();
  const groups = new Map<string, string[]>();
  for (const n of layout.nodes)
    if (n.kind === "CHUTE") {
      const key = String(n.xy),
        group = groups.get(key) ?? [];
      group.push(n.id);
      groups.set(key, group);
    }
  for (const group of groups.values())
    group.forEach((id, i) =>
      binDisplay.set(id, {
        x: -1.5 + (3 / group.length) * (i + 0.5),
        width: 3 / group.length,
      }),
    );
  const segments = new Map<string, SegmentGeometry>();
  const min: Vec3 = [Infinity, 0, Infinity];
  const max: Vec3 = [-Infinity, 0, -Infinity];
  const grow = (p: Vec3) => {
    min[0] = Math.min(min[0], p[0]);
    min[2] = Math.min(min[2], p[2]);
    max[0] = Math.max(max[0], p[0]);
    max[2] = Math.max(max[2], p[2]);
  };
  for (const p of nodePos.values()) grow(p);
  for (const seg of layout.segments) {
    const points = polyline(seg, nodePos);
    if(points.length<2)continue;
    const cum = [0];
    for (let i = 1; i < points.length; i++) {
      const a = points[i - 1] as Vec3;
      const b = points[i] as Vec3;
      cum.push((cum[i - 1] as number) + Math.hypot(b[0] - a[0], b[2] - a[2]));
      grow(b);
    }
    grow(points[0] as Vec3);
    segments.set(seg.id, {
      id: seg.id,
      points,
      cum,
      length: cum[cum.length - 1] as number,
      slots: seg.length,
    });
  }
  if (!Number.isFinite(min[0])) {
    min[0] = min[2] = -1;
    max[0] = max[2] = 1;
  }
  const center: Vec3 = [(min[0] + max[0]) / 2, 0, (min[2] + max[2]) / 2];
  const radius = Math.max(max[0] - min[0], max[2] - min[2]) / 2 + 2;
  return {
    nodePos,
    binDisplay,
    segments,
    bounds: { min, max, center, radius },
  };
}

/** Point at distance `d` along a segment polyline. */
export function pointAlong(
  seg: SegmentGeometry,
  d: number,
  out: Vec3 = [0, 0, 0],
): Vec3 {
  const dist = Math.min(Math.max(d, 0), seg.length);
  let i = 1;
  while (i < seg.cum.length - 1 && (seg.cum[i] as number) < dist) i++;
  const a = seg.points[i - 1] as Vec3;
  const b = seg.points[i] as Vec3;
  const span = (seg.cum[i] as number) - (seg.cum[i - 1] as number);
  const f = span > 0 ? (dist - (seg.cum[i - 1] as number)) / span : 0;
  out[0] = a[0] + (b[0] - a[0]) * f;
  out[1] = a[1] + (b[1] - a[1]) * f;
  out[2] = a[2] + (b[2] - a[2]) * f;
  return out;
}

/** World position of slot `slot` (0 = entry) on a segment. */
export function slotPosition(
  seg: SegmentGeometry,
  slot: number,
  out?: Vec3,
): Vec3 {
  return pointAlong(seg, ((slot + 0.5) / seg.slots) * seg.length, out);
}

/** World position of an item location; queue items line up behind their dock, bin items stack on the chute. */
export function locPosition(
  geo: LayoutGeometry,
  state: PlantState,
  item: number,
  loc: ItemLoc,
  out: Vec3 = [0, 0, 0],
): Vec3 | null {
  if (loc.kind === "seg") {
    const seg = geo.segments.get(loc.seg);
    if (seg&&loc.slot>=0&&loc.slot<seg.slots) return slotPosition(seg, loc.slot, out);
  } else if (loc.kind === "queue") {
    const p = geo.nodePos.get(loc.dock);
    const idx = positionIndex(state).get(item);
    if (idx === undefined) return null;
    if (p) {
      out[0] = p[0] - 2.8 - (idx % 6) * 1.05;
      out[1] = Math.floor(idx / 36) * 0.8;
      out[2] = p[2] + ((Math.floor(idx / 6) % 6) - 2.5) * 1.05;
      return out;
    }
  } else {
    const p = geo.nodePos.get(loc.chute);
    const idx = positionIndex(state).get(item);
    if (idx === undefined || idx >= 18) return null; // Remaining bin contents are represented by the exact count badge.
    if (p) {
      const display = geo.binDisplay.get(loc.chute);
      out[0] =
        p[0] +
        (display?.x ?? 0) +
        ((idx % 3) - 1) * Math.min(0.7, (display?.width ?? 3) / 4);
      out[1] = Math.floor(idx / 9) * 0.8;
      out[2] = p[2] + ((Math.floor(idx / 3) % 3) - 1) * 0.7;
      return out;
    }
  }
  return null;
}

/** World position of an item in a state, or null when the item is not in the plant. */
export function itemPosition(
  geo: LayoutGeometry,
  state: PlantState,
  item: number,
  out: Vec3 = [0, 0, 0],
): Vec3 | null {
  const loc = state.loc.get(item);
  if (!loc) return null;
  return locPosition(geo, state, item, loc, out);
}

/** Machinery scales down for dense synthetic layouts; authoritative anchors never move. */
export function machineScale(geo: LayoutGeometry, id: string): number {
  const p = geo.nodePos.get(id);
  if (!p) return 1;
  let gap = Infinity;
  for (const [other, q] of geo.nodePos)
    if (other !== id) {
      const d = Math.hypot(q[0] - p[0], q[2] - p[2]);
      if (d > 0.01) gap = Math.min(gap, d);
    }
  return Math.max(0.45, Math.min(1, gap / 6));
}

const positions = new WeakMap<
  PlantState,
  { tick: number; indices: Map<number, number> }
>();
function positionIndex(state: PlantState) {
  const previous = positions.get(state);
  if (previous?.tick === state.t) return previous.indices;
  const indices = new Map<number, number>();
  for (const group of [state.queues, state.bins])
    for (const ids of group.values())
      ids.forEach((id, i) => indices.set(id, i));
  positions.set(state, { tick: state.t, indices });
  return indices;
}
