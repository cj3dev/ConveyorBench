import { Vector3 } from "three";
import { describe, expect, it } from "vitest";
import { parseReplay } from "../replay/parse";
import { loadFixtureText } from "../replay/test-util";
import { aboveLane, beltNormal, bridge, buildSceneGeometry } from "./bridges";
import { buildLayoutGeometry, pointAlong, slotPosition, type SegmentGeometry } from "./layoutGeometry";

const route: SegmentGeometry = {
  id: "return",
  slots: 23,
  length: 98,
  cum: [0, 10, 88, 98],
  points: [
    [20, 0, -20],
    [20, 0, -10],
    [98, 0, -10],
    [98, 0, -20],
  ],
};

describe("drawing a conveyor above a crossing", () => {
  it("only changes height, preserving every slot, bend, endpoint and recorded distance", () => {
    const original = structuredClone(route);
    const raised = bridge(route);
    expect(route).toEqual(original);
    expect(raised.length).toBe(route.length);
    expect(raised.slots).toBe(route.slots);
    for (const d of [0, 1.4, 96.6, 98]) expect(pointAlong(raised, d)).toEqual(pointAlong(route, d));
    for (const d of [7, 10, 88, 91]) expect(pointAlong(raised, d)[1]).toBe(1.9);
    for (let i = 0; i < route.slots; i++) {
      const [x, y, z] = slotPosition(raised, i);
      const [oldX, , oldZ] = slotPosition(route, i);
      expect(x).toBeCloseTo(oldX, 10);
      expect(z).toBeCloseTo(oldZ, 10);
      expect(y).toBeGreaterThanOrEqual(0);
      expect(y).toBeLessThanOrEqual(1.9);
    }
  });

  it("orients parcels on both ramps and keeps them level on the deck", () => {
    const raised = bridge(route);
    for (const d of [4, 94]) {
      const normal = beltNormal(raised, pointAlong(raised, d), new Vector3());
      const tangent = new Vector3(...pointAlong(raised, d + 1)).sub(new Vector3(...pointAlong(raised, d)));
      expect(normal.dot(tangent)).toBeCloseTo(0, 10);
      expect(normal.length()).toBeCloseTo(1);
      expect(normal.y).toBeGreaterThan(0);
    }
    for (const d of [0, 11, 98]) {
      expect(beltNormal(raised, pointAlong(raised, d), new Vector3()).toArray()).toEqual([0, 1, 0]);
    }
  });

  it("leaves clearance for a lower belt and skips short runs", () => {
    expect(aboveLane([route], 50, -9.1)).toBe(true);
    expect(aboveLane([route], 50, -4)).toBe(false);
    expect(aboveLane([bridge(route)], 50, -10)).toBe(false);
    const short = { ...route, cum: [0, 3, 81, 91], length: 91 };
    expect(bridge(short)).toBe(short);
  });

  it("raises only long divert-to-merge routes without changing the saved layout", () => {
    const layout = parseReplay(loadFixtureText("synth-small-001.cbr.jsonl")).header.layout;
    const dock = layout.segments[0];
    dock.path = [
      [20, 20],
      [20, 10],
      [98, 10],
      [98, 20],
    ];
    layout.segments.push({ ...dock, id: "return", from: "DV1", to: "M0" });
    const before = structuredClone(layout);
    const plan = buildLayoutGeometry(layout);
    const scene = buildSceneGeometry(layout);
    expect(layout).toEqual(before);
    expect(scene.segments.get(dock.id)).toEqual(plan.segments.get(dock.id));
    expect(scene.segments.get("return")).toEqual(bridge(plan.segments.get("return")!));
    expect(scene.nodePos).toEqual(plan.nodePos);
    expect(scene.bounds).toEqual(plan.bounds);
  });
});
