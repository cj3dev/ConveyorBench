import { describe, it, expect } from "vitest";
import { parseReplay } from "../replay/parse";
import { loadFixtureText } from "../replay/test-util";
import { FrameSource } from "../replay/frames";
import { toKeyframeState } from "../replay/reconstruct";
import {
  buildLayoutGeometry,
  itemPosition,
  pointAlong,
  slotPosition,
} from "./layoutGeometry";
const replay = parseReplay(loadFixtureText("synth-small-001.cbr.jsonl"));
describe("scene presentation coordinates", () => {
  it("preserves the world axis convention and follows bends rather than cutting across them", () => {
    const layout = structuredClone(replay.header.layout);
    layout.nodes[0].xy = [3, 7];
    const geo = buildLayoutGeometry(layout);
    expect(geo.nodePos.get(layout.nodes[0].id)).toEqual([3, 0, -7]);
    const bend = {
      id: "bend",
      points: [
        [0, 0, 0],
        [10, 0, 0],
        [10, 0, -10],
      ] as [number, number, number][],
      cum: [0, 10, 20],
      length: 20,
      slots: 4,
    };
    expect([0, 1, 2, 3].map((i) => slotPosition(bend, i))).toEqual([
      [2.5, 0, 0],
      [7.5, 0, 0],
      [10, 0, -2.5],
      [10, 0, -7.5],
    ]);
    expect(pointAlong(bend, -1)).toEqual([0, 0, 0]);
    expect(pointAlong(bend, 21)).toEqual([10, 0, -10]);
  });
  it("reading both interpolation endpoints never changes either reconstructed state", () => {
    const frames = new FrameSource(replay),
      geo = buildLayoutGeometry(replay.header.layout),
      frame = frames.frameAt(301.5);
    const before = structuredClone(toKeyframeState(frame.state)),
      next = structuredClone(toKeyframeState(frame.next!));
    for (const id of frame.state.items.keys()) {
      itemPosition(geo, frame.state, id);
      itemPosition(geo, frame.next!, id);
    }
    expect(toKeyframeState(frame.state)).toEqual(before);
    expect(toKeyframeState(frame.next!)).toEqual(next);
    expect(itemPosition(geo, frame.state, 999999)).toBeNull();
  });
  it("does not invent a path from the origin when a segment endpoint is unknown", () => {
    const layout = structuredClone(replay.header.layout);
    const segment = layout.segments[0];
    segment.from = "missing-node";
    delete segment.path;
    const geometry = buildLayoutGeometry(layout);
    expect(geometry.segments.has(segment.id)).toBe(false);
  });
});
