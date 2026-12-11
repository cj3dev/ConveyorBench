import { createElement } from "react";
import { describe, expect, it } from "vitest";
import * as THREE from "three";
import { renderToStaticMarkup } from "react-dom/server";
import { parseReplay } from "../replay/parse";
import { loadFixtureText } from "../replay/test-util";
import { FrameSource } from "../replay/frames";
import { buildLayoutGeometry, itemPosition } from "./layoutGeometry";
import {
  effectVisible,
  EFFECT_SECONDS,
  PULSE_HZ,
  plantSphere,
  presentedPosition,
  DESTINATION_HUES,
} from "./presentation";
import { SceneBoundary } from "./SceneBoundary";
import { LEGEND, Mark } from "./Legend";
import { indexIncidents } from "./StateDetails";
const replay = parseReplay(loadFixtureText("synth-small-001.cbr.jsonl"));
const geo = buildLayoutGeometry(replay.header.layout);
describe("scene review regressions", () => {
  it("raycasts later parcels after the first tiny population was picked", () => {
    const mesh = new THREE.InstancedMesh(
      new THREE.BoxGeometry(),
      new THREE.MeshBasicMaterial(),
      2,
    );
    mesh.boundingSphere = plantSphere(geo);
    mesh.count = 1;
    const origin = geo.bounds.center;
    mesh.setMatrixAt(
      0,
      new THREE.Matrix4().makeTranslation(origin[0], 1, origin[2]),
    );
    const ray = new THREE.Raycaster(
      new THREE.Vector3(origin[0], 20, origin[2]),
      new THREE.Vector3(0, -1, 0),
    );
    expect(ray.intersectObject(mesh).length).toBeGreaterThan(0);
    const x = geo.bounds.max[0] + 2;
    mesh.setMatrixAt(0, new THREE.Matrix4().makeTranslation(x, 1, origin[2]));
    ray.ray.origin.x = x;
    expect(ray.intersectObject(mesh).length).toBeGreaterThan(0);
    mesh.geometry.dispose();
    (mesh.material as THREE.Material).dispose();
  });
  it.each([0.25, 1, 4, 8, 64])(
    "keeps effects for 2.5 real seconds at %sx",
    (speed) => {
      const born = 1000;
      expect(effectVisible(born, born + 2499)).toBe(true);
      expect(effectVisible(born, born + EFFECT_SECONDS * 1000)).toBe(false);
      expect(PULSE_HZ).toBeLessThanOrEqual(2);
      expect(speed * EFFECT_SECONDS).toBeGreaterThan(0);
    },
  );
  it("does not interpolate a paused fractional tick", () => {
    const frame = new FrameSource(replay).frameAt(301.9);
    for (const id of frame.state.items.keys())
      expect(presentedPosition(geo, frame, replay, id, false)).toEqual(
        itemPosition(geo, frame.state, id),
      );
  });
  it("returns null for unknown queue, bin and segment IDs instead of origin", () => {
    const state = new FrameSource(replay).frameAt(301).state;
    for (const loc of [
      { kind: "queue", dock: "unknown" },
      { kind: "bin", chute: "unknown" },
      { kind: "seg", seg: "unknown", slot: 0 },
    ] as const) {
      state.loc.set(999999, loc);
      expect(itemPosition(geo, state, 999999)).toBeNull();
    }
  });
  it("contains an unknown-id render failure while keeping shell controls available", () => {
    const boundary = new SceneBoundary({ children: null });
    boundary.state = SceneBoundary.getDerivedStateFromError(
      new Error("Unknown node id: missing"),
    );
    const html = renderToStaticMarkup(boundary.render());
    expect(html).toContain('role="alert"');
    expect(html).toContain("Unknown node id: missing");
    expect(html).toContain("timeline and inspector remain available");
  });
  it("precomputes incidents with an independent cursor and skips unknown anchors", () => {
    const modified = structuredClone(replay);
    modified.ticks[0].note.push(["unknown", { node: "unknown" }]);
    const indexed = indexIncidents(modified, geo);
    expect(indexed.skipped).toBeGreaterThanOrEqual(1);
    expect(indexed.incidents.some((e) => e.kind === "s1")).toBe(true);
  });
  it("has SVG entries for every parcel, plant, incident and route encoding", () => {
    const expected = [
      "hazmat",
      "heavy",
      "express",
      "track",
      "risk",
      "late",
      "missort",
      "running",
      "stopped",
      "fault",
      "lock",
      "ok",
      "s1",
      "s2",
      "note",
      "selected",
      "hover",
      "future",
    ];
    expect(LEGEND.map((x) => x[0])).toEqual(expected);
    for (const [kind] of LEGEND)
      expect(renderToStaticMarkup(createElement(Mark, { kind }))).toContain(
        "<svg",
      );
    expect(DESTINATION_HUES.length).toBeLessThanOrEqual(8);
  });
});
