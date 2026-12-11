import { describe, expect, it } from "vitest";
import { parseReplay } from "../replay/parse";
import { loadFixtureText } from "../replay/test-util";
import { Reconstructor, cloneState, type PlantState } from "../replay/reconstruct";
import { buildLayoutGeometry, pointAlong } from "./layoutGeometry";
import { beltStatusText, segmentSigns, warningSigns } from "./signs";

const replay = parseReplay(loadFixtureText("synth-small-001.cbr.jsonl"));
const geo = buildLayoutGeometry(replay.header.layout);
const nodes = replay.header.layout.nodes;
const seg = [...geo.segments.values()][0]!;
const divert = nodes.find((n) => n.kind === "DIVERT")!;
const chute = nodes.find((n) => n.kind === "CHUTE")!;

function clean(): PlantState {
  const s = cloneState(new Reconstructor(replay).stateAt(0));
  for (const id of s.segStatus.keys()) s.segStatus.set(id, "RUNNING");
  s.faultSeg.clear();
  s.lockout.clear();
  return s;
}

describe("warning selection", () => {
  it("shows nothing on a clean plant", () => {
    expect(warningSigns(clean(), geo, nodes)).toEqual([]);
  });
  it("does not warn on a belt merely stopped by the controller", () => {
    const s = clean();
    s.segStatus.set(seg.id, "STOPPED");
    s.stopped.add(seg.id);
    expect(warningSigns(s, geo, nodes)).toEqual([]);
  });
  it("warns on a faulted belt and shows a padlock for maintenance", () => {
    const s = clean();
    s.segStatus.set(seg.id, "FAULTED");
    s.faultSeg.set(seg.id, ["F1"]);
    expect(warningSigns(s, geo, nodes)).toEqual([{ p: pointAlong(seg, seg.length / 2), locked: false }]);
    const l = clean();
    l.segStatus.set(seg.id, "LOCKED_OUT");
    l.lockout.set(seg.id, ["M1"]);
    expect(warningSigns(l, geo, nodes)).toEqual([{ p: pointAlong(seg, seg.length / 2), locked: true }]);
  });
  it("shows both the fault warning and the padlock on a faulted belt that is locked out", () => {
    const s = clean();
    s.segStatus.set(seg.id, "LOCKED_OUT");
    s.lockout.set(seg.id, ["M1"]);
    s.faultSeg.set(seg.id, ["F1"]);
    expect(segmentSigns(s, seg.id)).toEqual({ fault: true, locked: true });
    const signs = warningSigns(s, geo, nodes);
    expect(signs.map((x) => x.locked)).toEqual([false, true]);
    expect(signs[0]!.p).not.toEqual(signs[1]!.p);
    expect(beltStatusText(seg.id, "LOCKED_OUT", true)).toContain("[FAULT]");
    expect(beltStatusText(seg.id, "LOCKED_OUT", false)).not.toContain("FAULT");
  });
  it("warns on a stuck switch and a blocked chute", () => {
    const s = clean();
    s.divHealth.set(divert.id, { health: "STUCK", exit: null });
    s.chuteStatus.set(chute.id, "BLOCKED");
    const signs = warningSigns(s, geo, nodes);
    expect(signs).toHaveLength(2);
    expect(signs.every((x) => !x.locked)).toBe(true);
  });
});
