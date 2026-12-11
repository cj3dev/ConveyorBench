/** Continuous, miter-joined conveyor ribbons. The replay centreline never moves. */
import * as THREE from "three";
import type { SegmentGeometry, Vec3 } from "./layoutGeometry";

export interface BeltRange {
  id: string;
  start: number;
  count: number;
  frameStart: number;
  frameCount: number;
}

/** Offset directions shared by both stretches at a bend, rather than two square end caps. */
export function beltSections(seg: SegmentGeometry) {
  const points = seg.points.flatMap((p, i) =>
    i &&
    Math.hypot(p[0] - seg.points[i - 1]![0], p[2] - seg.points[i - 1]![2]) <
      0.001
      ? []
      : [{ p, d: seg.cum[i] ?? 0 }],
  );
  const direction = (a: Vec3, b: Vec3) => {
    const length = Math.hypot(b[0] - a[0], b[2] - a[2]);
    return [(b[0] - a[0]) / length, (b[2] - a[2]) / length];
  };
  if (points.length < 2) return [];
  return points.flatMap(({ p, d }, i) => {
    const incoming = direction(
      points[Math.max(0, i - 1)]!.p,
      points[i ? i : 1]!.p,
    );
    const outgoing =
      i + 1 < points.length ? direction(p, points[i + 1]!.p) : incoming;
    const denominator =
      1 + incoming[0]! * outgoing[0]! + incoming[1]! * outgoing[1]!;
    let x: number, z: number;
    if (denominator < 0.001) {
      // A reversal has no finite miter. Keep it bounded instead of creating a spike/NaN.
      x = outgoing[1]!;
      z = -outgoing[0]!;
    } else {
      x = (incoming[1]! + outgoing[1]!) / denominator;
      z = -(incoming[0]! + outgoing[0]!) / denominator;
      const scale = Math.min(1, 2.5 / Math.hypot(x, z));
      x *= scale;
      z *= scale;
    }
    const joint = { p, d, normal: [x, 0, z] as Vec3 };
    if (i === 0 || i === points.length - 1) return [joint];
    // Keep all straight spans rectangular. A single trapezoid would shear the UVs
    // along the entire span, displacing slot dividers from the recorded parcels.
    const cross = incoming[0]! * outgoing[1]! - incoming[1]! * outgoing[0]!;
    if (Math.abs(cross) < 0.001) return [joint];
    const trim = (0.975 * Math.abs(cross)) / Math.max(denominator, 0.001);
    const square = (direction: number[], distance: number) => ({
      p: [
        p[0] + direction[0]! * distance,
        p[1],
        p[2] + direction[1]! * distance,
      ] as Vec3,
      d: d + distance,
      normal: [direction[1]!, 0, -direction[0]!] as Vec3,
    });
    // A shortened square section can cross an inner rail at a tight bend. Omit
    // that section instead: only the short leg blends its texture, while its
    // adjoining long leg still has a square section and undistorted markings.
    return [
      ...(trim <= (d - points[i - 1]!.d) * 0.45
        ? [square(incoming, -trim)]
        : []),
      joint,
      ...(trim <= (points[i + 1]!.d - d) * 0.45
        ? [square(outgoing, trim)]
        : []),
    ];
  });
}

export function buildBeltGeometry(segments: Iterable<SegmentGeometry>) {
  const positions: number[] = [],
    uv: number[] = [],
    slotSizes: number[] = [];
  const framePositions: number[] = [],
    colors: number[] = [];
  const ranges: BeltRange[] = [];
  const deck = new THREE.Color("#293c48"),
    rail = new THREE.Color("#778e98");
  const triangle = (target: number[], a: Vec3, b: Vec3, c: Vec3) =>
    target.push(...a, ...b, ...c);
  for (const seg of segments) {
    const sections = beltSections(seg);
    const start = positions.length / 3,
      frameStart = framePositions.length / 3;
    const at = (i: number, offset: number, y: number): Vec3 => {
      const { p, normal } = sections[i]!;
      return [p[0] + normal[0] * offset, y, p[2] + normal[2] * offset];
    };
    for (let i = 1; i < sections.length; i++) {
      // Identical cross sections at shared points close both the inner and outer corner.
      const a = at(i - 1, -0.825, 0.91),
        b = at(i - 1, 0.825, 0.91);
      const c = at(i, -0.825, 0.91),
        d = at(i, 0.825, 0.91);
      triangle(positions, a, c, b);
      triangle(positions, b, c, d);
      const from = sections[i - 1]!.d,
        to = sections[i]!.d;
      uv.push(1, from, 1, to, 0, from, 0, from, 1, to, 0, to);
      slotSizes.push(...Array<number>(6).fill(seg.length / seg.slots));
    }
    // Sweep the deck and both rails over the same cross sections. No caps at internal bends.
    for (const [left, right, bottom, top, color] of [
      [-0.875, 0.875, 0.45, 0.85, deck],
      [-0.975, -0.845, 0.86, 1.1, rail],
      [0.845, 0.975, 0.86, 1.1, rail],
    ] as const) {
      const quad = (a: Vec3, b: Vec3, c: Vec3, d: Vec3) => {
        triangle(framePositions, a, c, b);
        triangle(framePositions, a, d, c);
        for (let v = 0; v < 6; v++) colors.push(color.r, color.g, color.b);
      };
      for (let i = 1; i < sections.length; i++) {
        const a = at(i - 1, left, bottom),
          b = at(i - 1, right, bottom);
        const c = at(i - 1, right, top),
          d = at(i - 1, left, top);
        const e = at(i, left, bottom),
          f = at(i, right, bottom);
        const g = at(i, right, top),
          h = at(i, left, top);
        quad(d, c, g, h);
        quad(a, e, f, b);
        quad(a, d, h, e);
        quad(b, f, g, c);
        if (i === 1) quad(a, b, c, d);
        if (i === sections.length - 1) quad(e, h, g, f);
      }
    }
    ranges.push({
      id: seg.id,
      start,
      count: positions.length / 3 - start,
      frameStart,
      frameCount: framePositions.length / 3 - frameStart,
    });
  }
  const surface = new THREE.BufferGeometry();
  surface.setAttribute(
    "position",
    new THREE.Float32BufferAttribute(positions, 3),
  );
  surface.setAttribute("uv", new THREE.Float32BufferAttribute(uv, 2));
  surface.setAttribute(
    "slotSize",
    new THREE.Float32BufferAttribute(slotSizes, 1),
  );
  // UV.y is already cumulative distance, so the existing shader uses a unit span and zero offset.
  surface.setAttribute(
    "span",
    new THREE.Float32BufferAttribute(
      new Float32Array(slotSizes.length).fill(1),
      1,
    ),
  );
  for (const name of ["offset", "phase", "status", "picked"])
    surface.setAttribute(
      name,
      new THREE.Float32BufferAttribute(new Float32Array(slotSizes.length), 1),
    );
  const frame = new THREE.BufferGeometry();
  frame.setAttribute(
    "position",
    new THREE.Float32BufferAttribute(framePositions, 3),
  );
  frame.setAttribute("color", new THREE.Float32BufferAttribute(colors, 3));
  frame.computeVertexNormals();
  return { surface, frame, ranges };
}

/** Non-indexed triangles retain their owning recorded segment for picking. */
export function beltAtFace(
  ranges: BeltRange[],
  face: number | undefined | null,
  frame = false,
) {
  if (face == null) return undefined;
  const vertex = face * 3;
  return ranges.find((r) =>
    frame
      ? vertex >= r.frameStart && vertex < r.frameStart + r.frameCount
      : vertex >= r.start && vertex < r.start + r.count,
  )?.id;
}
