import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as THREE from "three";
import type { Label } from "./Labels";
import type { LabelEntry } from "./labelFrame";

const camera = new THREE.PerspectiveCamera(50, 1.25, 0.1, 500);
camera.position.set(0, 40, 40);
camera.lookAt(0, 0, 0);
camera.updateMatrixWorld();
const size = { width: 1000, height: 800 };

/** Stand-in for the label div; counts tooltip writes. */
function entry(label: Label) {
  let title = "",
    titleWrites = 0;
  const el = {
    style: {} as Record<string, string>,
    firstElementChild: { textContent: "" },
    get title() {
      return title;
    },
    set title(v: string) {
      title = v;
      titleWrites++;
    },
  };
  return { e: { label, el: el as unknown as HTMLDivElement } as LabelEntry, el, writes: () => titleWrites };
}

describe("label layer", () => {
  beforeEach(() => vi.stubGlobal("location", { href: "http://site.example/viewer/", search: "" }));
  afterEach(() => vi.unstubAllGlobals());

  it("follows the store's UI mode", async () => {
    const { useViewer } = await import("../store");
    const { placeLabels } = await import("./labelFrame");
    const code = entry({ text: "DV01", p: [-10, 0, 0] });
    const dest = entry({ text: "C02 / D01 · 0/100", simpleText: "D01", p: [10, 0, 0] });
    useViewer.setState({ uiMode: "simple" });
    placeLabels([code.e, dest.e], camera, size);
    expect(code.el.style.display).toBe("none");
    expect(dest.el.style.display).toBe("block");
    expect(dest.el.firstElementChild.textContent).toBe("D01");
    useViewer.setState({ uiMode: "expert" });
    placeLabels([code.e, dest.e], camera, size);
    expect(code.el.style.display).toBe("block");
    expect(code.el.firstElementChild.textContent).toBe("DV01");
    expect(dest.el.firstElementChild.textContent).toBe("C02 / D01 · 0/100");
  });

  it("can hide location captions without losing the selection or a full-bin warning", async () => {
    const { useViewer } = await import("../store");
    const { placeLabels } = await import("./labelFrame");
    const location = entry({ text: "D01", simpleText: "D01", location: true, p: [-13, 0, 0] });
    const warning = entry({ text: "D02 FULL", simpleText: "D02 FULL", p: [13, 0, 0] });
    const selected = entry({ text: "#87", simpleText: "Parcel #87", p: [0, 0, 0] });
    const labels = [location.e, warning.e, selected.e];
    for (const uiMode of ["simple", "expert"] as const) {
      useViewer.setState({ uiMode });
      expect(placeLabels(labels, camera, size)).toBe(3);
      expect(placeLabels(labels, camera, size, undefined, false)).toBe(2);
      expect(location.el.style.display).toBe("none");
      expect(warning.el.style.display).toBe("block");
      expect(selected.el.style.display).toBe("block");
    }
  });

  it("writes the tooltip only when the shown text changes", async () => {
    const { useViewer } = await import("../store");
    const { placeLabels } = await import("./labelFrame");
    const dest = entry({ text: "C02 / D01 · 0/100", simpleText: "D01", p: [0, 0, 0] });
    useViewer.setState({ uiMode: "simple" });
    for (let i = 0; i < 5; i++) placeLabels([dest.e], camera, size);
    expect(dest.el.title).toBe("D01");
    expect(dest.writes()).toBe(1);
    useViewer.setState({ uiMode: "expert" });
    for (let i = 0; i < 5; i++) placeLabels([dest.e], camera, size);
    expect(dest.el.title).toBe("C02 / D01 · 0/100");
    expect(dest.writes()).toBe(2);
  });
});
