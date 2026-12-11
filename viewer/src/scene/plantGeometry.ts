import type { ReplayHeader } from "../replay/model";
import { destinationColor as destColor } from "./presentation";
import { machineScale, type LayoutGeometry, type Vec3 } from "./layoutGeometry";
import { part, type Part, type Label } from "./primitives";

export interface Bay {
  dest: string;
  p: Vec3;
}
export function buildPlant(header: ReplayHeader, geo: LayoutGeometry) {
  const parts: Part[] = [],
    labels: Label[] = [],
    bays: Bay[] = [];
  const { min, max, center } = geo.bounds;
  const dests = header.destinations.map((d) => d.id);
  const width = max[0] - min[0] + 24,
    depth = max[2] - min[2] + 30;
  parts.push(
    part([center[0], -0.55, center[2] + 1], [width, 1, depth], "#202d37"),
  );
  parts.push(
    part(
      [center[0], -1.15, center[2] + 1],
      [width + 0.5, 0.25, depth + 0.5],
      "#0c131c",
    ),
  );
  // Painted perimeter and circulation aisles, below all recorded transport paths.
  for (const z of [min[2] - 9, max[2] + 11]) {
    parts.push(part([center[0], 0.012, z], [width - 5, 0.025, 0.1], "#7a7760"));
    for (let x = min[0] - 6; x < max[0] + 7; x += 5)
      parts.push(part([x, 0.025, z + 1.2], [2, 0.025, 0.1], "#56616a"));
  }
  labels.push({
    text: "CONVEYORBENCH  /  SORTATION HALL",
    p: [center[0], 0.03, max[2] + 13],
    width: 34,
    height: 1.4,
    color: "#7f969f",
  });
  labels.push({
    text: "INBOUND",
    p: [min[0] - 4, 0.035, min[2] + 1],
    width: 7,
    height: 1.4,
  });
  labels.push({
    text: "OUTBOUND  /  DISPATCH",
    p: [center[0], 0.035, min[2] - 11],
    width: 26,
    height: 1.4,
  });

  for (const n of header.layout.nodes) {
    const p = geo.nodePos.get(n.id);
    if (!p) continue;
    const [x, , z] = p;
    const sel = {
      kind: n.kind === "CHUTE" ? ("chute" as const) : ("node" as const),
      id: n.id,
    };
    if (n.kind === "CHUTE") {
      const display = geo.binDisplay.get(n.id);
      if (!display) continue;
      // Shared coordinates retain the single scene-wide sub-bin presentation mapping.
      const w = display.width,
        bx = x + display.x;
      const c = destColor(dests, n.dest);
      parts.push(part([bx, 0.45, z], [w - 0.12, 0.5, 2.7], "#14232b", sel));
      parts.push(
        part([bx, 1, z + 1.25], [w - 0.12, 1.2, 0.18], "#6f8793", sel),
      );
      for (const s of [-1, 1])
        parts.push(
          part(
            [bx + s * (w / 2 - 0.12), 1, z],
            [0.15, 1.2, 2.5],
            "#6f8793",
            sel,
          ),
        );
      parts.push(
        part(
          [bx, 1.65, z + 1.36],
          [Math.max(0.2, w - 0.3), 0.22, 0.06],
          c,
          sel,
        ),
      );
    } else if (n.kind === "INDUCT") {
      parts.push(part([x - 5.5, 0.35, z], [8, 0.7, 7.3], "#53636a", sel));
      parts.push(part([x - 1.7, 1.75, z], [0.6, 3.5, 4.2], "#536c7c", sel));
      for (let k = 0; k < 9; k++)
        parts.push(
          part(
            [x - 1.32, 0.4 + k * 0.34, z],
            [0.18, 0.26, 3.6],
            k % 2 ? "#7c8b92" : "#99a7ad",
            sel,
          ),
        );
      for (const s of [-1, 1])
        parts.push(
          part([x - 1.1, 1.7, z + s * 2.1], [0.5, 3.4, 0.25], "#d7a84d", sel),
        );
      parts.push(part([x - 1.05, 3.5, z], [0.6, 0.3, 4.5], "#253946", sel));
    } else {
      const w = (n.kind === "PASS" ? 1.4 : 2.8) * machineScale(geo, n.id);
      parts.push(
        part(
          [x, 0.65, z],
          [w, 1.1, w],
          n.kind === "DIVERT" ? "#af8550" : "#4c7481",
          sel,
        ),
      );
      parts.push(
        part([x, 1.27, z], [w + 0.16, 0.15, w + 0.16], "#344651", sel),
      );
      parts.push(part([x, 1.4, z], [w * 0.72, 0.12, w * 0.72], "#78939e", sel));
      if (n.kind !== "PASS")
        labels.push({
          text: n.id,
          detail: true,
          p: [x, 0.04, z + 2.5],
          width: 3.4,
          height: 1.15,
        });
    }
  }
  header.destinations.forEach((d, i) => {
    const x =
      min[0] +
      9 +
      ((max[0] - min[0] - 7) * (i + 0.5)) / header.destinations.length;
    const z = min[2] - 5.5;
    bays.push({ dest: d.id, p: [x, 0, z] });
    for (const side of [-1, 1])
      parts.push(part([x + side * 2.5, 0.025, z], [0.1, 0.03, 7], "#768b88"));
    parts.push(part([x, 0.03, z + 3.5], [5, 0.03, 0.1], "#768b88"));
    labels.push({
      text: d.id,
      simpleText: d.id,
      p: [x, 0.04, z + 4.6],
      width: 3.5,
      height: 1.1,
      color: destColor(dests, d.id),
    });
  });
  for (const zone of header.layout.zones) {
    if (!zone.tags.length) continue;
    const paths = header.layout.segments
      .filter((s) => s.zone === zone.id)
      .flatMap((s) => geo.segments.get(s.id)?.points ?? []);
    if (!paths.length) continue; // A named zone without geometry has no invented location.
    let longest: [Vec3, Vec3] | null = null,
      length = 0;
    for (const s of header.layout.segments.filter((s) => s.zone === zone.id)) {
      const pts = geo.segments.get(s.id)?.points ?? [];
      for (let i = 1; i < pts.length; i++) {
        const a = pts[i - 1],
          b = pts[i];
        if (!a || !b) continue;
        const l = Math.hypot(b[0] - a[0], b[2] - a[2]);
        if (l > length) {
          length = l;
          longest = [a, b];
        }
      }
    }
    if (!longest) continue;
    const [a, b] = longest,
      x = (a[0] + b[0]) / 2,
      z = (a[2] + b[2]) / 2 + 2.3;
    const w = Math.min(length - 1, 40);
    parts.push(part([x, 0.022, z], [w + 1, 0.025, 2.2], "#32362d"));
    for (let dx = -w / 2; dx < w / 2; dx += 1.4)
      parts.push(
        part(
          [x + dx, 0.042, z + 1.15],
          [0.55, 0.025, 0.45],
          "#be9f54",
          undefined,
          -0.45,
        ),
      );
    labels.push({
      text: `${zone.name.toUpperCase()} - ${zone.tags.map((t) => t.replaceAll("_", " ").toUpperCase()).join(" / ")}`,
      p: [x, 0.055, z],
      width: w,
      height: 1.3,
      color: "#e7cb86",
      priority: 2,
    });
  }
  return { parts, labels, bays, width, depth };
}
