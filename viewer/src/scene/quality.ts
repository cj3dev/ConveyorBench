/** Presentation only. Pixel budgets also apply to very wide monitors and high-DPI phones. */
export const PRESETS = {
  performance: {
    title: "Performance",
    hint: "Lower resolution for smoother playback",
    scale: 0.75,
    pixels: 1_600_000,
    texture: 128,
    anisotropy: 1,
  },
  balanced: {
    title: "Balanced",
    hint: "Detailed materials and soft shadows",
    scale: 1.25,
    pixels: 3_600_000,
    texture: 512,
    anisotropy: 4,
  },
  high: {
    title: "High",
    hint: "Sharper edges and fine surface detail",
    scale: 2,
    pixels: 8_294_400,
    texture: 1024,
    anisotropy: 8,
  },
} as const;
export type Quality = keyof typeof PRESETS;

export function pixelRatio(quality: Quality, width: number, height: number) {
  const { scale, pixels } = PRESETS[quality];
  if (!(width > 0 && height > 0 && Number.isFinite(width * height))) return 1;
  return Math.min(scale, Math.sqrt(pixels / (width * height)), 8192 / Math.max(width, height));
}

export interface GraphicsSettings {
  quality: Quality;
  locations: boolean;
}

export const graphicsKey = "conveyorbench.viewer.graphics.v1";
export function readGraphics(): GraphicsSettings {
  try {
    const saved = JSON.parse(sessionStorage.getItem(graphicsKey) ?? "null");
    if (typeof saved?.quality === "string" && Object.hasOwn(PRESETS, saved.quality))
      return { quality: saved.quality, locations: saved.locations !== false };
  } catch {
    // Storage can be blocked for embedded or local viewers.
  }
  return { quality: "balanced", locations: true };
}
