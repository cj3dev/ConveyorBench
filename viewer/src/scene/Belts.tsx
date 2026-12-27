import { useEffect, useMemo, useRef } from "react";
import { useFrame, useThree, type ThreeEvent } from "@react-three/fiber";
import * as THREE from "three";
import { playhead, useViewer } from "../store";
import type { Replay } from "../replay/model";
import { machineScale, pointAlong, type LayoutGeometry } from "./layoutGeometry";
import { Labels, Parts, part, type Label, type Part } from "./primitives";
import { buildBeltGeometry, beltAtFace } from "./beltGeometry";
import { BELT_FRAGMENT, BELT_VERTEX } from "./beltShader";
import { beltStatusText, segmentSigns } from "./signs";
import { Metal, useSurfaces } from "./surfaces";
import { aboveLane } from "./bridges";

export function Belts({
  geo,
  replay,
}: {
  geo: LayoutGeometry;
  replay: Replay;
}) {
  const { invalidate } = useThree();
  const { tile } = useSurfaces();
  const uniforms = useMemo(() => ({ surfaceMap: { value: tile } }), [tile]);
  const frames = useViewer((s) => s.frames),
    tick = useViewer((s) => s.tick),
    selection = useViewer((s) => s.selection);
  const reduced = useViewer((s) => s.reducedMotion);
  const hover = useRef<string | null>(null);
  const asset = useMemo(() => {
    const parts: Part[] = [];
    // Leave the transfer plates clear so the rails end at the opening, not across the exit.
    const openings = new Map<string, number>();
    for (const n of replay.header.layout.nodes)
      if (n.kind === "DIVERT" || n.kind === "MERGE" || n.kind === "PASS")
        openings.set(n.id, (n.kind === "PASS" ? 0.7 : 1.4) * machineScale(geo, n.id));
      else if (n.kind === "CHUTE") openings.set(n.id, 1.3);
    const ends = new Map<string, [number, number]>();
    for (const s of replay.header.layout.segments)
      ends.set(s.id, [openings.get(s.from) ?? 0, openings.get(s.to) ?? 0]);
    const belts = buildBeltGeometry(geo.segments.values(), ends);
    const clocks = new Map<string, Float32Array>();
    for (const seg of geo.segments.values()) {
      const clock = new Float32Array(replay.ticks.length + 1);
      let running = true;
      for (let t = 0; t < replay.ticks.length; t++) {
        for (const st of replay.ticks[t]?.st ?? [])
          if (st[0] === "seg" && st[1] === seg.id)
            running = st[2] === "RUNNING";
        clock[t + 1] = (clock[t] ?? 0) + (running ? 1 : 0);
      }
      clocks.set(seg.id, clock);
      for (let i = 1; i < seg.points.length; i++) {
        const a = seg.points[i - 1],
          b = seg.points[i];
        if (!a || !b) continue;
        const length = Math.hypot(b[0] - a[0], b[2] - a[2]);
        if (length < 0.001) continue;
        const yaw = Math.atan2(b[0] - a[0], b[2] - a[2]);
        const sel = { kind: "seg" as const, id: seg.id };
        for (let d = 1; d < length; d += 5) {
          const x = a[0] + ((b[0] - a[0]) * d) / length,
            z = a[2] + ((b[2] - a[2]) * d) / length;
          // Keep the sloping approaches clear for the lower belt. Support the span from both sides.
          if (a[1] !== b[1]) continue;
          const height = a[1] + 0.6;
          const offset = a[1] > 0 ? 1.22 : 0.7;
          if (a[1] > 0 && aboveLane(geo.segments.values(), x, z)) continue;
          if (a[1] > 0)
            parts.push(part([x, height - 0.17, z], [2.65, 0.16, 0.28], "#4f6571", sel, yaw));
          for (const side of [-1, 1]) {
            const px = x + Math.cos(yaw) * side * offset;
            const pz = z - Math.sin(yaw) * side * offset;
            parts.push(
              part([px, height / 2, pz], [0.18, height, 0.24], "#627884", sel, yaw),
              part([px, 0.04, pz], [0.34, 0.10, 0.44], "#29363e", sel, yaw),
            );
          }
        }
      }
    }
    return { parts, ...belts, clocks };
  }, [geo, replay]);
  useEffect(
    () => () => {
      asset.surface.dispose();
      asset.frame.dispose();
    },
    [asset],
  );
  useFrame(() => {
    if (!frames) return;
    const state = frames.frameAt(playhead.tau).state;
    const status = asset.surface.getAttribute(
      "status",
    ) as THREE.BufferAttribute;
    const phase = asset.surface.getAttribute("phase") as THREE.BufferAttribute;
    const picked = asset.surface.getAttribute(
      "picked",
    ) as THREE.BufferAttribute;
    asset.ranges.forEach((s) => {
      const st = state.segStatus.get(s.id) ?? "RUNNING";
      const statusValue =
        st === "RUNNING" ? 0 : st === "STOPPED" ? 1 : st === "FAULTED" ? 2 : 3;
      const clock = asset.clocks.get(s.id);
      const phaseValue = reduced
        ? 0
        : (clock?.[state.t] ?? 0) +
          (st === "RUNNING" && useViewer.getState().playing
            ? playhead.tau - state.t
            : 0);
      const pickedValue =
        hover.current === s.id ||
        (selection?.kind === "seg" && selection.id === s.id)
          ? 1
          : 0;
      for (let i = s.start; i < s.start + s.count; i++) {
        status.setX(i, statusValue);
        phase.setX(i, phaseValue);
        picked.setX(i, pickedValue);
      }
    });
    status.needsUpdate = phase.needsUpdate = picked.needsUpdate = true;
  });
  const labels = useMemo(() => {
    const out: Label[] = [];
    const state = frames?.stateAt(tick);
    for (const seg of geo.segments.values()) {
      const st = state?.segStatus.get(seg.id) ?? "RUNNING";
      if (st === "RUNNING") continue;
      const p = pointAlong(seg, seg.length * 0.5);
      out.push({
        text: beltStatusText(
          seg.id,
          st,
          state ? segmentSigns(state, seg.id).fault : false,
        ),
        p: [p[0], p[1] + 1.15, p[2] + 1.5],
        width: 8,
        height: 1,
        color:
          st === "LOCKED_OUT"
            ? "#f5ce61"
            : st === "FAULTED"
              ? "#ff8e7e"
              : "#accee5",
        background: "#17232c",
      });
    }
    return out;
  }, [frames, tick, geo]);
  function hit(
    e: ThreeEvent<PointerEvent | MouseEvent>,
    click: boolean,
    frame = false,
  ) {
    const id = beltAtFace(asset.ranges, e.faceIndex, frame);
    if (!id) return;
    e.stopPropagation();
    if (click) useViewer.getState().select({ kind: "seg", id });
    else {
      hover.current = id;
      invalidate();
    }
  }
  return (
    <>
      <Parts parts={asset.parts} />
      <mesh
        geometry={asset.frame}
        frustumCulled={false}
        onClick={(e) => hit(e, true, true)}
        onPointerMove={(e) => hit(e, false, true)}
        onPointerOut={() => {
          hover.current = null;
          invalidate();
        }}
      >
        <Metal rail />
      </mesh>
      <mesh
        geometry={asset.surface}
        frustumCulled={false}
        onClick={(e) => hit(e, true)}
        onPointerMove={(e) => hit(e, false)}
        onPointerOut={() => {
          hover.current = null;
          invalidate();
        }}
      >
        <shaderMaterial vertexShader={BELT_VERTEX} fragmentShader={BELT_FRAGMENT}
          side={THREE.DoubleSide} uniforms={uniforms} />
      </mesh>
      <Labels labels={labels} />
    </>
  );
}
