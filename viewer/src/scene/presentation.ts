/** Presentation helpers: no writes to the replay, and no inferred plant decisions. */
import * as THREE from "three";
import type { Replay, TickRecord, Transfer } from "../replay/model";
import type { Frame } from "../replay/frames";
import {
  itemPosition,
  pointAlong,
  type LayoutGeometry,
  type Vec3,
} from "./layoutGeometry";

export const EFFECT_SECONDS = 2.5;
export const PULSE_HZ = 1;
export const DESTINATION_HUES = [
  "#83b9df",
  "#749fd4",
  "#a6a9e0",
  "#b6c5ed",
  "#69bcb8",
  "#92c7bc",
  "#91acc3",
  "#bacbd5",
];
export const destinationColor = (ids: string[], id: string) =>
  DESTINATION_HUES[Math.max(0, ids.indexOf(id)) % DESTINATION_HUES.length] ??
  "#bacbd5";
const colors = new Map<string, THREE.Color>();
export function cachedColor(hex: string) {
  let c = colors.get(hex);
  if (!c) {
    c = new THREE.Color(hex);
    colors.set(hex, c);
  }
  return c;
}
export function plantSphere(geo: LayoutGeometry) {
  const { min, max, center } = geo.bounds;
  // Include queue aprons, bin layers and parcel height, even before the first parcel arrives.
  return new THREE.Sphere(
    new THREE.Vector3(center[0], 2, center[2]),
    Math.hypot((max[0] - min[0]) / 2 + 12, (max[2] - min[2]) / 2 + 12, 12),
  );
}
export function effectAge(born: number, now: number) {
  return Math.max(0, (now - born) / 1000);
}
export function effectVisible(born: number, now: number) {
  return effectAge(born, now) < EFFECT_SECONDS;
}
export function pulseScale(age: number, reduced: boolean) {
  return reduced ? 1.8 : 1.8 + 0.25 * Math.sin(age * Math.PI * 2 * PULSE_HZ);
}

/** Interpolate only recorded movement, walking polylines through bends and transfer endpoints. */
export function presentedPosition(
  geo: LayoutGeometry,
  frame: Frame,
  replay: Replay,
  id: number,
  playing: boolean,
  out: Vec3 = [0, 0, 0],
): Vec3 | null {
  const a = itemPosition(geo, frame.state, id, out);
  if (!a || !playing || !frame.next || frame.frac === 0) return a;
  const from = frame.state.loc.get(id),
    to = frame.next.loc.get(id);
  const rec = replay.ticks[frame.t + 1];
  if (!rec || !from || !to) return a;
  let moves = movement.get(rec);
  if (!moves) {
    moves = {
      advances: new Set(rec.mv),
      transfers: new Map(rec.tx.map((tx) => [tx[0], tx])),
    };
    movement.set(rec, moves);
  }
  if (
    from.kind === "seg" &&
    to.kind === "seg" &&
    from.seg === to.seg &&
    moves.advances.has(id)
  ) {
    const seg = geo.segments.get(from.seg);
    if (seg)
      return pointAlong(
        seg,
        ((from.slot + 0.5 + (to.slot - from.slot) * frame.frac) / seg.slots) *
          seg.length,
        out,
      );
  }
  const transfer = moves.transfers.get(id);
  if (!transfer) return a;
  const b = itemPosition(geo, frame.next, id);
  if (!b) return a;
  const points: Vec3[] = [[...a]];
  if (from.kind === "seg") {
    const seg = geo.segments.get(from.seg);
    if (seg) points.push(pointAlong(seg, seg.length));
  }
  if (to.kind === "seg") {
    const seg = geo.segments.get(to.seg);
    if (seg) points.push(pointAlong(seg, 0));
  }
  points.push(b);
  const lengths = points
    .slice(1)
    .map((p, i) =>
      Math.hypot(
        p[0] - (points[i]?.[0] ?? p[0]),
        p[1] - (points[i]?.[1] ?? p[1]),
        p[2] - (points[i]?.[2] ?? p[2]),
      ),
    );
  let distance = lengths.reduce((s, n) => s + n, 0) * frame.frac;
  for (let i = 0; i < lengths.length; i++) {
    const length = lengths[i] ?? 0,
      start = points[i],
      end = points[i + 1];
    if (!start || !end) continue;
    if (distance <= length || i === lengths.length - 1) {
      const f = length ? distance / length : 0;
      out[0] = start[0] + (end[0] - start[0]) * f;
      out[1] = start[1] + (end[1] - start[1]) * f;
      out[2] = start[2] + (end[2] - start[2]) * f;
      return out;
    }
    distance -= length;
  }
  return a;
}

const movement = new WeakMap<
  TickRecord,
  { advances: Set<number>; transfers: Map<number, Transfer> }
>();

export const SCENE_DEBUG =
  typeof location !== "undefined" &&
  new URLSearchParams(location.search).has("debug");
