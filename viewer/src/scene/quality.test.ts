import { afterEach, describe, expect, it, vi } from "vitest";
import { graphicsKey, pixelRatio, PRESETS, readGraphics, type Quality } from "./quality";
import { surfacePixels } from "./surfaces";

describe("graphics settings", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("uses the chosen resolution without multiplying by device density twice", () => {
    vi.stubGlobal("devicePixelRatio", 3);
    expect(pixelRatio("performance", 1000, 800)).toBe(0.75);
    expect(pixelRatio("balanced", 1000, 800)).toBe(1.25);
    expect(pixelRatio("high", 1000, 800)).toBe(2);
  });

  it.each(Object.keys(PRESETS) as Quality[])("limits %s by both area and edge length", (quality) => {
    for (const [width, height] of [
      [3840, 2160],
      [5120, 1440],
      [10000, 800],
      [240, 15000],
    ] as const) {
      const dpr = pixelRatio(quality, width, height);
      expect(dpr).toBeGreaterThan(0);
      expect(Math.max(width, height) * dpr).toBeLessThanOrEqual(8192);
      expect(Math.floor(dpr * width) * Math.floor(dpr * height)).toBeLessThanOrEqual(PRESETS[quality].pixels);
    }
    for (const n of [0, -1, NaN, Infinity]) expect(pixelRatio(quality, n, 300)).toBe(1);
  });

  it("accepts only known options and literal false to hide location labels", () => {
    const getItem = vi
      .fn()
      .mockReturnValueOnce('{"quality":"high","locations":false,"extra":2}')
      .mockReturnValueOnce('{"quality":"performance","locations":"false"}');
    vi.stubGlobal("sessionStorage", { getItem });
    expect(readGraphics()).toEqual({ quality: "high", locations: false });
    expect(getItem).toHaveBeenCalledWith(graphicsKey);
    expect(readGraphics()).toEqual({ quality: "performance", locations: true });
  });

  it("recovers from invalid, missing or blocked storage", () => {
    const defaults = { quality: "balanced", locations: true };
    for (const value of [null, "{", '{"quality":"toString"}', '{"quality":0}', '{"quality":"unknown"}']) {
      vi.stubGlobal("sessionStorage", { getItem: () => value });
      expect(readGraphics()).toEqual(defaults);
    }
    vi.stubGlobal("sessionStorage", {
      getItem: () => {
        throw Error("blocked");
      },
    });
    expect(readGraphics()).toEqual(defaults);
  });

  it("generates four distinct material channels from a fixed seed", () => {
    const size = PRESETS.performance.texture;
    const pixels = surfacePixels(size);
    expect(pixels.length).toBe(4 * size * size);
    expect(surfacePixels(size).every((v, i) => v === pixels[i])).toBe(true);
    const channels = [0, 1, 2, 3].map((c) => pixels.filter((_, i) => i % 4 === c));
    for (const channel of channels) expect(new Set(channel).size).toBeGreaterThan(75);
    expect(new Set(channels.map((c) => c.slice(0, 128).join(","))).size).toBe(4);
  });
});
