import { describe, expect, it } from "vitest";
import * as THREE from "three";
import { beltAtFace, beltSections, buildBeltGeometry } from "./beltGeometry";
import type { SegmentGeometry, Vec3 } from "./layoutGeometry";

function segment(points: Vec3[], id = "bend"): SegmentGeometry {
  const cum = [0];
  for (let i = 1; i < points.length; i++)
    cum.push(
      cum[i - 1]! +
        Math.hypot(
          points[i]![0] - points[i - 1]![0],
          points[i]![2] - points[i - 1]![2],
        ),
    );
  return { id, points, cum, length: cum.at(-1)!, slots: 4 };
}
function hits(geometry: THREE.BufferGeometry, x: number, z: number) {
  const mesh = new THREE.Mesh(geometry, new THREE.MeshBasicMaterial());
  const ray = new THREE.Raycaster(
    new THREE.Vector3(x, 3, z),
    new THREE.Vector3(0, -1, 0),
  );
  const result = ray.intersectObject(mesh);
  mesh.material.dispose();
  return result;
}

describe("continuous conveyor corners", () => {
  for (const side of [-1, 1])
    it(`fills the exposed outside corner on a ${side === 1 ? "right" : "left"} turn`, () => {
      const seg = segment([
        [0, 0, 0],
        [10, 0, 0],
        [10, 0, side * 10],
      ]);
      const before = structuredClone(seg);
      const { surface, frame, ranges } = buildBeltGeometry([seg]);
      // The two previous rectangular belt pieces leave this outer quadrant uncovered.
      const corner = hits(surface, 10.6, -side * 0.6)[0];
      expect(corner).toBeDefined();
      expect(beltAtFace(ranges, corner!.faceIndex)).toBe("bend");
      // The outside guide rail also reaches the corner, with an upward-facing top.
      const rail = hits(frame, 10.91, -side * 0.91)[0];
      expect(rail?.point.y).toBeCloseTo(1.1);
      expect(rail?.face?.normal.y).toBeGreaterThan(0.99);
      expect(beltAtFace(ranges, rail!.faceIndex, true)).toBe("bend");
      // Both stretches share exactly the same seam vertices and texture distance.
      const p = surface.getAttribute("position"),
        uv = surface.getAttribute("uv");
      expect([p.getX(1), p.getZ(1)]).toEqual([p.getX(6), p.getZ(6)]);
      expect([p.getX(5), p.getZ(5)]).toEqual([p.getX(8), p.getZ(8)]);
      expect(uv.getY(1)).toBeCloseTo(9.025);
      expect(uv.getY(6)).toBeCloseTo(9.025);
      expect(seg).toEqual(before);
      surface.dispose();
      frame.dispose();
    });
  it("keeps physical texture distance exact across straight spans beside a bend", () => {
    const { surface, frame } = buildBeltGeometry([
      segment([
        [0, 0, 0],
        [10, 0, 0],
        [10, 0, 10],
      ]),
    ]);
    for (const x of [1, 4.5, 7, 8.8])
      for (const z of [-0.6, 0, 0.6]) {
        const hit = hits(surface, x, z)[0];
        expect(hit?.uv?.y).toBeCloseTo(x, 5);
      }
    for (const z of [1.2, 3, 7, 9])
      for (const x of [9.4, 10, 10.6]) {
        const hit = hits(surface, x, z)[0];
        expect(hit?.uv?.y).toBeCloseTo(10 + z, 5);
      }
    surface.dispose();
    frame.dispose();
  });
  it("keeps inner rail tops facing up on short U and S bends", () => {
    for (const points of [
      [
        [0, 0, 0],
        [10, 0, 0],
        [10, 0, 2],
        [0, 0, 2],
      ],
      [
        [0, 0, 0],
        [10, 0, 0],
        [10, 0, 1.5],
        [20, 0, 1.5],
      ],
    ] as Vec3[][]) {
      const { surface, frame } = buildBeltGeometry([segment(points)]);
      const p = frame.getAttribute("position"),
        normal = frame.getAttribute("normal");
      let tops = 0;
      for (let i = 0; i < p.count; i += 3)
        if ([0, 1, 2].every((j) => Math.abs(p.getY(i + j) - 1.1) < 0.00001)) {
          const area =
            (p.getX(i + 1) - p.getX(i)) * (p.getZ(i + 2) - p.getZ(i)) -
            (p.getZ(i + 1) - p.getZ(i)) * (p.getX(i + 2) - p.getX(i));
          if (Math.abs(area) < 0.000001) continue; // A square meets the outer miter at one vertex.
          expect(normal.getY(i)).toBeGreaterThan(0.99);
          tops++;
        }
      expect(tops).toBeGreaterThan(0);
      // Omitting the short leg's square section must not shear its long neighbour.
      for (const z of [-0.6, 0, 0.6])
        expect(hits(surface, 7, z)[0]?.uv?.y).toBeCloseTo(7, 5);
      surface.dispose();
      frame.dispose();
    }
  });
  it("retains straight-belt dimensions and picks the right segment after batching", () => {
    const { surface, frame, ranges } = buildBeltGeometry([
      segment(
        [
          [0, 0, 0],
          [10, 0, 0],
        ],
        "first",
      ),
      segment(
        [
          [20, 0, 0],
          [20, 0, 10],
        ],
        "second",
      ),
    ]);
    expect(hits(surface, 5, 0.82)).toHaveLength(1);
    expect(hits(surface, 5, 0.83)).toHaveLength(0);
    const second = hits(surface, 20, 5)[0]!;
    expect(beltAtFace(ranges, second.faceIndex)).toBe("second");
    expect(beltAtFace(ranges, undefined)).toBeUndefined();
    expect(beltAtFace(ranges, 100000)).toBeUndefined();
    const normals = frame.getAttribute("normal");
    expect(Array.from(normals.array).every(Number.isFinite)).toBe(true);
    surface.dispose();
    frame.dispose();
  });
  it("handles diagonal and repeated points, with bounded sharp and reversing joints", () => {
    for (const points of [
      [
        [0, 0, 0],
        [10, 0, 10],
        [10, 0, 10],
        [20, 0, 0],
      ],
      [
        [0, 0, 0],
        [10, 0, 0],
        [0, 0, 0],
      ],
      [
        [0, 0, 0],
        [10, 0, 0],
        [0, 0, 0.01],
      ],
      [
        [0, 0, 0],
        [0, 0, 0],
      ],
    ] as Vec3[][]) {
      const sections = beltSections(segment(points));
      expect(sections.every((s) => s.normal.every(Number.isFinite))).toBe(true);
      expect(sections.every((s) => Math.hypot(...s.normal) <= 2.500001)).toBe(
        true,
      );
      const { surface, frame } = buildBeltGeometry([segment(points)]);
      expect(
        Array.from(surface.getAttribute("position").array).every(
          Number.isFinite,
        ),
      ).toBe(true);
      surface.dispose();
      frame.dispose();
    }
  });
});
