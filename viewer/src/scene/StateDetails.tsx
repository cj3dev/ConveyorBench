import { truckPose } from "./visualEncoding";
import { TRUCK_BOXES, TRUCK_WHEELS, type TruckPiece } from "./truckModel";

/** The truck's lit boxes and its lamps (unlit, see TruckPiece.lamp). */
const TRUCK_BODY = TRUCK_BOXES.filter((p) => !p.lamp);
const TRUCK_LAMPS = TRUCK_BOXES.filter((p) => p.lamp);
import { SCENE_DEBUG } from "./presentation";
import { useEffect, useMemo, useRef } from "react";
import { useFrame, useThree } from "@react-three/fiber";
import * as THREE from "three";
import type { Replay } from "../replay/model";
import { Reconstructor } from "../replay/reconstruct";
import { playhead, useViewer } from "../store";
import {
  machineScale,
  itemPosition,
  pointAlong,
  type LayoutGeometry,
  type Vec3,
} from "./layoutGeometry";
import { Parts, Labels, part, type Part, type Label } from "./primitives";
import type { Bay } from "./plantGeometry";
import {
  cachedColor,
  EFFECT_SECONDS,
  effectAge,
  pulseScale,
  presentedPosition,
} from "./presentation";
import { useReplayEffects } from "./effects";
import { Metal, useSurfaces } from "./surfaces";
import { ContactPads } from "./ContactShadows";

/** Approximate the concrete at the loading bays during a fade. */
const TRUCK_FLOOR = new THREE.Color("#62737b");

export function StateDetails({
  geo,
  replay,
}: {
  geo: LayoutGeometry;
  replay: Replay;
  bays: Bay[];
}) {
  const tick = useViewer((s) => s.tick),
    frames = useViewer((s) => s.frames);
  const history = useMemo(() => {
    const byNode = new Map<
      string,
      { t: number; to: string; source: string }[]
    >();
    const segments = new Map(
      replay.header.layout.segments.map((s) => [s.id, s]),
    );
    const maintenance = replay.ticks.flatMap((r) =>
      r.ev.filter((e) => e.kind === "ANNOUNCE_MAINTENANCE"),
    );
    for (const rec of replay.ticks)
      for (const tx of rec.tx)
        if (tx[3].startsWith("DIVERT")) {
          const node = segments.get(tx[1])?.to;
          if (!node) continue;
          const list = byNode.get(node) ?? [];
          list.push({ t: rec.t, to: tx[2], source: tx[3].slice(7) });
          byNode.set(node, list);
        }
    return { byNode, maintenance };
  }, [replay]);
  const details = useMemo(() => {
    const parts: Part[] = [],
      labels: Label[] = [];
    const state = frames?.frameAt(tick).state;
    if (!state) return { parts, labels };
    for (const node of replay.header.layout.nodes) {
      const p = geo.nodePos.get(node.id);
      if (!p) continue;
      const [x, , z] = p,
        selection = {
          kind: node.kind === "CHUTE" ? ("chute" as const) : ("node" as const),
          id: node.id,
        };
      if (node.kind === "DIVERT" || node.kind === "MERGE") {
        const scale = machineScale(geo, node.id),
          health = state.divHealth.get(node.id),
          stuck = health?.health === "STUCK";
        parts.push(
          part(
            [x - scale, 1.4, z - scale],
            [0.18, 1.04, 0.18],
            "#172b33",
            selection,
          ),
        );
        parts.push(
          part(
            [x - scale, 2.05, z - scale],
            [0.5, 0.35, 0.5],
            stuck ? "#de5149" : "#55c8ae",
            selection,
          ),
        );
        const last = history.byNode.get(node.id)?.findLast((e) => e.t <= tick);
        const exit =
          stuck && node.kind === "DIVERT" && health.exit !== null
            ? node.exits[health.exit]
            : last?.to;
        const seg = exit ? geo.segments.get(exit) : undefined;
        if (seg) {
          const end = pointAlong(seg, Math.min(2, seg.length)),
            angle = Math.atan2(end[0] - x, end[2] - z);
          // The flap retains the most recent recorded exit; STUCK overrides it immediately.
          parts.push(
            part(
              [x, 0.94, z],
              [0.28, 0.02, 1.6 * scale],
              stuck ? "#de5149" : "#c8dbdc",
              selection,
              angle,
            ),
          );
        }
        if (stuck)
          labels.push({
            text: `${node.id} · STUCK / exit ${health.exit}`,
            p: [x, 2.3, z],
            color: "#ffb1a5",
            priority: 6,
          });
      }
      if (node.kind === "INDUCT" || node.kind === "CHUTE") {
        const dock = node.kind === "INDUCT",
          count =
            (dock ? state.queues.get(node.id) : state.bins.get(node.id))
              ?.length ?? 0;
        const cap = dock ? node.queue_capacity : node.capacity,
          display = geo.binDisplay.get(node.id);
        const gx = x + (dock ? 1.2 : (display?.x ?? 0)),
          gz = z + (dock ? 0 : 2);
        parts.push(part([gx, 0.15, gz], [0.55, 0.2, 2], "#101e27", selection));
        const fill = Math.max(0.025, Math.min(1, count / cap)) * 1.8;
        parts.push(
          part(
            [gx, 0.28, gz + 0.9 - fill / 2],
            [0.35, 0.08, fill],
            "#64b7b1",
            selection,
          ),
        );
        // This is a live measurement. The optional destination name is separate in plantGeometry.
        labels.push({
          text: `${node.id}${dock ? "" : ` / ${node.dest}`} · ${count}/${cap}${count === cap ? " FULL" : ""}`,
          simpleText: count < cap ? undefined : `${dock ? node.id : node.dest} · Full`,
          p: [gx, 2, z],
          priority: count === cap ? 6 : count ? 3 : 1,
        });
        if (!dock && state.chuteStatus.get(node.id) === "BLOCKED") {
          parts.push(
            part([gx, 1.9, z], [Math.max(1, (display?.width ?? 3) - 0.2), 0.25, 0.4], "#f2695c", selection, -0.6),
            part([gx, 1.9, z], [Math.max(1, (display?.width ?? 3) - 0.2), 0.25, 0.4], "#f2695c", selection, 0.6),
          );
          labels.push({
            text: `${node.id} · BLOCKED`,
            simpleText: `${node.dest} · Blocked`,
            p: [gx, 2.4, z],
            color: "#ffb1a5",
            priority: 7,
          });
        }
      }
    }
    for (const maintenance of history.maintenance) {
      if (
        tick < maintenance.t ||
        tick >= maintenance.end ||
        !state.announced.has(maintenance.event)
      )
        continue;
      for (const id of maintenance.segments) {
        const seg = geo.segments.get(id);
        if (!seg) continue;
        const [x, lift, z] = pointAlong(seg, seg.length / 2);
        const active = state.segStatus.get(id) === "LOCKED_OUT";
        labels.push({
          text: active
            ? `${id} · LOCKED / ${maintenance.end - tick} ticks left`
            : `${id} · LOCKOUT IN ${maintenance.start - tick}`,
          p: [x, lift + 2.7, z],
          priority: 8,
          color: "#ffe39b",
        });
        for (let d = 0; d < seg.length; d += 2) {
          const p = pointAlong(seg, d),
            q = pointAlong(seg, Math.min(seg.length, d + 0.1));
          const angle = Math.atan2(q[0] - p[0], q[2] - p[2]);
          for (const side of [-1, 1])
            parts.push(
              part(
                [
                  p[0] + Math.cos(angle) * side * 1.25,
                  p[1] + 0.08,
                  p[2] - Math.sin(angle) * side * 1.25,
                ],
                [0.18, 0.06, 1],
                "#e6c66c",
                undefined,
                angle,
              ),
            );
        }
      }
    }
    for (const seg of geo.segments.values())
      if (state.segStatus.get(seg.id) === "LOCKED_OUT") {
        const [x, lift, z] = pointAlong(seg, seg.length / 2);
        for (const side of [-1, 1]) {
          parts.push(
            part([x + side * 1.4, lift + 0.75, z], [0.25, 1.5, 0.25], "#e6c66c"),
          );
          for (const y of [0.4, 0.9, 1.4])
            parts.push(
              part([x + side * 1.4, lift + y, z], [0.27, 0.18, 0.27], "#14232b"),
            );
        }
        parts.push(part([x, lift + 1.6, z], [0.7, 0.7, 0.3], "#e6c66c"));
        for (const side of [-1, 1])
          parts.push(
            part([x + side * 0.22, lift + 2.12, z], [0.12, 0.4, 0.12], "#dde7df"),
          );
        parts.push(part([x, lift + 2.32, z], [0.55, 0.12, 0.12], "#dde7df"));
      }
    return { parts, labels };
  }, [tick, frames, replay, geo, history]);
  return (
    <>
      <Parts parts={details.parts} preserveColors />
      <Labels labels={details.labels} />
      <DecisionArrows geo={geo} replay={replay} />
    </>
  );
}

function DecisionArrows({
  geo,
  replay,
}: {
  geo: LayoutGeometry;
  replay: Replay;
}) {
  const events = useMemo(() => {
    const segs = new Map(replay.header.layout.segments.map((s) => [s.id, s]));
    return replay.ticks.flatMap((r) =>
      r.tx
        .filter((tx) => tx[3].startsWith("DIVERT"))
        .flatMap((tx) => {
          const node = segs.get(tx[1])?.to,
            p = node ? geo.nodePos.get(node) : undefined,
            seg = geo.segments.get(tx[2]);
          return node && p && seg
            ? [
                {
                  t: r.t,
                  node,
                  p,
                  to: pointAlong(seg, Math.min(2, seg.length)),
                  source: tx[3].slice(7),
                },
              ]
            : [];
        }),
    );
  }, [geo, replay]);
  const active = useReplayEffects(events),
    ref = useRef<THREE.InstancedMesh>(null);
  const frames = useViewer((s) => s.frames);
  const labels = useMemo<Label[]>(
    () =>
      active.map((e) => ({
        text: `${e.node} → ${e.source[0]} / ${e.source}`,
        p: [e.p[0], 2.5, e.p[2]],
        priority: 5,
      })),
    [active],
  );
  const capacity = Math.max(1, active.length * 2);
  const asset = useMemo(() => {
    const geometry = new THREE.BoxGeometry(0.14, 0.08, 0.65);
    geometry.setAttribute(
      "fade",
      new THREE.InstancedBufferAttribute(new Float32Array(capacity), 1),
    );
    const material = new THREE.ShaderMaterial({
      transparent: true,
      depthTest: false,
      depthWrite: false,
      uniforms: { tint: { value: cachedColor("#d6eee8") } },
      vertexShader:
        "attribute float fade;varying float vFade;void main(){vFade=fade;gl_Position=projectionMatrix*modelViewMatrix*instanceMatrix*vec4(position,1.);}",
      fragmentShader:
        "uniform vec3 tint;varying float vFade;void main(){gl_FragColor=vec4(tint,vFade);\n#include <colorspace_fragment>\n}",
    });
    return { geometry, material, obj: new THREE.Object3D() };
  }, [capacity]);
  useEffect(
    () => () => {
      asset.geometry.dispose();
      asset.material.dispose();
    },
    [asset],
  );
  useFrame(() => {
    const mesh = ref.current;
    if (!mesh) return;
    const state = frames?.frameAt(playhead.tau).state;
    const fade = asset.geometry.getAttribute(
      "fade",
    ) as THREE.InstancedBufferAttribute;
    let count = 0;
    active.forEach((e, i) => {
      const hidden =
        state?.divHealth.get(e.node)?.health === "STUCK" &&
        e.source !== "STUCK";
      const opacity = hidden
        ? 0
        : Math.max(
            0,
            1 - effectAge(e.born, performance.now()) / EFFECT_SECONDS,
          );
      const label = labels[i];
      if (label) label.opacity = opacity;
      if (hidden) return;
      const angle = Math.atan2(e.to[0] - e.p[0], e.to[2] - e.p[2]);
      for (const side of [-1, 1]) {
        asset.obj.position.set(
          e.p[0] + Math.cos(angle) * side * 0.2 + Math.sin(angle) * 0.8,
          1.8,
          e.p[2] - Math.sin(angle) * side * 0.2 + Math.cos(angle) * 0.8,
        );
        asset.obj.rotation.set(0, angle - side * 0.7, 0);
        asset.obj.updateMatrix();
        mesh.setMatrixAt(count, asset.obj.matrix);
        fade.setX(count++, opacity);
      }
    });
    mesh.count = count;
    mesh.instanceMatrix.needsUpdate = true;
    fade.needsUpdate = true;
  });
  return (
    <>
      <instancedMesh
        ref={ref}
        args={[asset.geometry, asset.material, capacity]}
        frustumCulled={false}
        raycast={() => null}
      />
      <Labels labels={labels} />
    </>
  );
}

export function Trucks({ bays, replay }: { bays: Bay[]; replay: Replay }) {
  const { quality } = useSurfaces();
  const contacts = useRef<THREE.InstancedMesh>(null);
  const frames = useViewer((s) => s.frames),
    index = useViewer((s) => s.index),
    reduced = useViewer((s) => s.reducedMotion);
  const boxes = useRef<THREE.InstancedMesh>(null),
    lamps = useRef<THREE.InstancedMesh>(null),
    wheels = useRef<THREE.InstancedMesh>(null);
  const events = useMemo(
    () =>
      replay.ticks.flatMap((r) =>
        r.dep.flatMap((dep) => {
          const bay = bays.find((b) => b.dest === dep[0]);
          if (!bay) return [];
          let missed = 0;
          for (const facts of index?.items.values() ?? [])
            if (
              facts.dest === bay.dest &&
              facts.due_truck === dep[1] &&
              facts.arrival <= r.t
            ) {
              if (!(
                facts.loadedTruck !== null &&
                facts.loadedTruck <= dep[1] &&
                facts.outcomeT !== null &&
                facts.outcomeT <= r.t
              ))
                missed++;
            }
          return [
            {
              t: r.t,
              bay,
              loaded: dep[2].filter((v) => v[1] !== "MANUAL").length,
              missed,
            },
          ];
        }),
      ),
    [replay, bays, index],
  );
  const active = useReplayEffects(events);
  const labels = useMemo(
    () =>
      active.map((e) => ({
        text: `${e.bay.dest} · ${e.loaded} LOADED / ${e.missed} MISSED`,
        p: [e.bay.p[0], 3, e.bay.p[2]] as Vec3,
        color: "#b5dfd5",
        priority: 8,
      })),
    [active],
  );
  const asset = useMemo(() => ({ obj: new THREE.Object3D(), fade: new THREE.Color() }), []);
  useFrame(() => {
    const boxMesh = boxes.current,
      lampMesh = lamps.current,
      wheelMesh = wheels.current;
    if (!boxMesh || !lampMesh || !wheelMesh || !frames) return;
    const state = frames.frameAt(playhead.tau).state;
    let b = 0,
      l = 0,
      w = 0,
      shadows = 0;
    // One piece of the truck at a bay: position and size (a wheel turned onto its side), its colour faded toward the floor while it appears.
    const place = (target: THREE.InstancedMesh, i: number, bay: Bay, piece: TruckPiece, offset: number, opacity: number, roll: number) => {
      asset.obj.position.set(bay.p[0] + piece.p[0], piece.p[1], bay.p[2] + piece.p[2] + offset);
      asset.obj.rotation.set(0, 0, roll);
      asset.obj.scale.set(piece.s[0], piece.s[1], piece.s[2]);
      asset.obj.updateMatrix();
      target.setMatrixAt(i, asset.obj.matrix);
      // Fade toward the floor colour without a separate transparent draw per truck.
      target.setColorAt(i, opacity < 1 ? asset.fade.copy(TRUCK_FLOOR).lerp(cachedColor(piece.color), opacity) : cachedColor(piece.color));
    };
    for (const bay of bays) {
      const departure = active.findLast((e) => e.bay === bay),
        next = [...state.trucks.keys()].some((key) =>
          key.startsWith(`${bay.dest}#`),
        );
      const pose = truckPose(next, departure ? effectAge(departure.born, performance.now()) : null, reduced);
      if (!pose) continue;
      if (contacts.current && pose.offset > -5) {
        const obj = asset.obj;
        obj.position.set(bay.p[0] + 0.35, 0.06, bay.p[2] + pose.offset - 0.4);
        obj.rotation.set(-Math.PI / 2, 0, 0);
        // Fade the shadow before the cab reaches the edge of the floor.
        obj.scale.set(4.8, 8.8, pose.opacity * Math.min(1, (5 + pose.offset) / 2));
        obj.updateMatrix();
        contacts.current.setMatrixAt(shadows++, obj.matrix);
      }
      for (const piece of TRUCK_BODY) place(boxMesh, b++, bay, piece, pose.offset, pose.opacity, 0);
      for (const piece of TRUCK_LAMPS) place(lampMesh, l++, bay, piece, pose.offset, pose.opacity, 0);
      // A wheel is a cylinder laid on its side: a quarter turn about z puts its axle along x.
      for (const piece of TRUCK_WHEELS) place(wheelMesh, w++, bay, piece, pose.offset, pose.opacity, Math.PI / 2);
    }
    if (contacts.current) {
      contacts.current.count = shadows;
      contacts.current.instanceMatrix.needsUpdate = true;
    }
    for (const [target, count] of [[boxMesh, b], [lampMesh, l], [wheelMesh, w]] as const) {
      target.count = count;
      target.instanceMatrix.needsUpdate = true;
      if (target.instanceColor) target.instanceColor.needsUpdate = true;
    }
  });
  return (
    <>
      {quality !== "performance" && <ContactPads mesh={contacts} capacity={Math.max(1, bays.length)} />}
      <instancedMesh
        ref={boxes}
        args={[undefined, undefined, Math.max(1, bays.length * TRUCK_BODY.length)]}
        frustumCulled={false}
        raycast={() => null}
      >
        <boxGeometry />
        <Metal />
      </instancedMesh>
      <instancedMesh
        ref={lamps}
        args={[undefined, undefined, Math.max(1, bays.length * TRUCK_LAMPS.length)]}
        frustumCulled={false}
        raycast={() => null}
      >
        <boxGeometry />
        <meshBasicMaterial />
      </instancedMesh>
      <instancedMesh
        ref={wheels}
        args={[undefined, undefined, Math.max(1, bays.length * TRUCK_WHEELS.length)]}
        frustumCulled={false}
        raycast={() => null}
      >
        <cylinderGeometry args={[0.5, 0.5, 1, 18]} />
        <meshLambertMaterial />
      </instancedMesh>
      <Labels labels={labels} />
    </>
  );
}

export interface Incident {
  t: number;
  p: Vec3;
  label: string;
  kind: "s1" | "s2" | "fault" | "note";
  item?: number;
}
export function indexIncidents(replay: Replay, geo: LayoutGeometry) {
  const cursor = new Reconstructor(replay),
    incidents: Incident[] = [];
  let skipped = 0;
  for (const rec of replay.ticks) {
    if (
      !rec.vio.length &&
      !rec.note.length &&
      !rec.ev.some(
        (e) =>
          e.kind === "SEGMENT_FAULT_START" || e.kind === "DIVERTER_STUCK_START",
      )
    )
      continue;
    const state = cursor.stateAt(rec.t);
    for (const [code, item, segment] of rec.vio) {
      const seg = geo.segments.get(segment),
        p =
          itemPosition(geo, state, item) ??
          (seg ? pointAlong(seg, seg.length / 2) : null);
      if (!p) {
        skipped++;
        continue;
      }
      incidents.push({
        t: rec.t,
        p: [...p],
        label: code,
        kind: code.startsWith("S1_") ? "s1" : "s2",
        item,
      });
    }
    for (const event of rec.ev) {
      let p: Vec3 | undefined,
        label = "";
      if (event.kind === "SEGMENT_FAULT_START") {
        const seg = geo.segments.get(event.seg);
        if (seg) p = pointAlong(seg, seg.length / 2);
        label = `${event.seg} / FAULT ONSET`;
      }
      if (event.kind === "DIVERTER_STUCK_START") {
        p = geo.nodePos.get(event.node);
        label = `${event.node} / STUCK`;
      }
      if (!label) continue;
      if (!p) {
        skipped++;
        continue;
      }
      incidents.push({ t: rec.t, p: [...p], label, kind: "fault" });
    }
    for (const [text, anchor] of rec.note) {
      let p: Vec3 | null | undefined;
      if (anchor && "item" in anchor) p = itemPosition(geo, state, anchor.item);
      if (anchor && "node" in anchor) p = geo.nodePos.get(anchor.node);
      if (anchor && "seg" in anchor) {
        const seg = geo.segments.get(anchor.seg);
        if (seg) p = pointAlong(seg, seg.length / 2);
      }
      if (!p) {
        skipped++;
        continue;
      }
      incidents.push({
        t: rec.t,
        p: [...p],
        label: `NOTE · ${text}`,
        kind: "note",
        ...(anchor && "item" in anchor ? { item: anchor.item } : {}),
      });
    }
  }
  return { incidents, skipped };
}
export function Incidents({
  geo,
  replay,
}: {
  geo: LayoutGeometry;
  replay: Replay;
}) {
  const reduced = useViewer((s) => s.reducedMotion),
    frames = useViewer((s) => s.frames);
  const indexed = useMemo(() => indexIncidents(replay, geo), [replay, geo]);
  const active = useReplayEffects(indexed.incidents),
    rings = useRef<THREE.InstancedMesh>(null),
    sparks = useRef<THREE.InstancedMesh>(null);
  const tmp = useMemo(() => new THREE.Object3D(), []),
    { gl } = useThree();
  const labels = useMemo(
    () =>
      active.map((e) => ({
        text: e.label,
        p: [e.p[0], e.p[1] + 3.1, e.p[2]] as Vec3,
        color:
          e.kind === "s1" ? "#ffb0a9" : e.kind === "s2" ? "#ffe19b" : "#bde5ef",
        priority: 10,
      })),
    [active],
  );
  useFrame(() => {
    const mesh = rings.current;
    if (!mesh) return;
    const now = performance.now(),
      frame = frames?.frameAt(playhead.tau);
    let i = 0,
      j = 0;
    for (const e of active) {
      if (e.kind === "fault" && sparks.current && !reduced) {
        const age = effectAge(e.born, now);
        if (age < 0.7)
          for (let k = 0; k < 12; k++) {
            const angle = (k * Math.PI) / 6;
            tmp.position.set(
              e.p[0] + Math.cos(angle) * age * 3,
              e.p[1] + 1.2 + Math.sin((age / 0.7) * Math.PI) * 1.7,
              e.p[2] + Math.sin(angle) * age * 3,
            );
            tmp.scale.setScalar(0.12 * (1 - age / 0.7));
            tmp.rotation.set(0, angle, angle);
            tmp.updateMatrix();
            sparks.current.setMatrixAt(j++, tmp.matrix);
          }
      }
      if (e.kind === "note" || e.kind === "fault") continue;
      const p =
        frame && e.item !== undefined
          ? (presentedPosition(
              geo,
              frame,
              replay,
              e.item,
              useViewer.getState().playing,
            ) ?? e.p)
          : e.p;
      const label = labels[active.indexOf(e)];
      if (label) label.p = [p[0], p[1] + 3.1, p[2]];
      tmp.position.set(p[0], p[1] + 1.1, p[2]);
      tmp.rotation.set(-Math.PI / 2, 0, 0);
      tmp.scale.setScalar(pulseScale(effectAge(e.born, now), reduced));
      tmp.updateMatrix();
      mesh.setMatrixAt(i, tmp.matrix);
      mesh.setColorAt(
        i++,
        cachedColor(e.kind === "s1" ? "#ff5d62" : "#ffcb57"),
      );
    }
    if (sparks.current) {
      sparks.current.count = j;
      sparks.current.instanceMatrix.needsUpdate = true;
    }
    mesh.count = i;
    mesh.instanceMatrix.needsUpdate = true;
    if (mesh.instanceColor) mesh.instanceColor.needsUpdate = true;
    gl.domElement.dataset.skippedIncidents = String(indexed.skipped);
    if (SCENE_DEBUG)
      gl.domElement.dataset.activeIncidents = String(active.length);
  });
  return (
    <>
      <instancedMesh
        ref={rings}
        args={[undefined, undefined, Math.max(1, active.length)]}
        renderOrder={10}
        frustumCulled={false}
        raycast={() => null}
      >
        <ringGeometry args={[0.88, 1, 40]} />
        <meshBasicMaterial
          side={THREE.DoubleSide}
          depthTest={false}
          depthWrite={false}
        />
      </instancedMesh>
      <instancedMesh
        ref={sparks}
        args={[undefined, undefined, Math.max(1, active.length * 12)]}
        frustumCulled={false}
        raycast={() => null}
      >
        <boxGeometry />
        <meshBasicMaterial color="#ffcb57" depthTest={false} />
      </instancedMesh>
      <Labels labels={labels} />
    </>
  );
}

/** Geometry is allocated once per selection. Only draw ranges and the current endpoint change. */
export function RouteTrail({
  geo,
  replay,
}: {
  geo: LayoutGeometry;
  replay: Replay;
}) {
  const selection = useViewer((s) => s.selection),
    frames = useViewer((s) => s.frames);
  const asset = useMemo(() => {
    if (selection?.kind !== "item") return null;
    const points: THREE.Vector3[] = [],
      ends: { t: number; count: number }[] = [];
    for (const rec of replay.ticks)
      for (const tx of rec.tx)
        if (tx[0] === selection.id) {
          const seg = geo.segments.get(tx[1]);
          if (seg)
            for (let i = 1; i < seg.points.length; i++) {
              const a = seg.points[i - 1],
                b = seg.points[i];
              if (a && b)
                points.push(
                  new THREE.Vector3(a[0], a[1] + 1.12, a[2]),
                  new THREE.Vector3(b[0], b[1] + 1.12, b[2]),
                );
            }
          ends.push({ t: rec.t, count: points.length });
        }
    const geometry = new THREE.BufferGeometry().setFromPoints(points);
    const past = new THREE.LineSegments(
      geometry,
      new THREE.LineBasicMaterial({
        color: "#e4f5fa",
        depthWrite: false,
        transparent: true,
        opacity: 0.7,
      }),
    );
    const futureGeometry = new THREE.BufferGeometry();
    futureGeometry.setAttribute(
      "position",
      new THREE.BufferAttribute(
        new Float32Array(
          Math.max(
            2,
            [...geo.segments.values()].reduce(
              (n, s) => n + s.points.length * 2,
              0,
            ),
          ) * 3,
        ),
        3,
      ),
    );
    const future = new THREE.LineSegments(
      futureGeometry,
      new THREE.LineDashedMaterial({
        color: "#adcbe2",
        dashSize: 0.7,
        gapSize: 0.5,
        depthTest: false,
      }),
    );
    const currentGeometry = futureGeometry.clone();
    const current = new THREE.LineSegments(
      currentGeometry,
      new THREE.LineBasicMaterial({
        color: "#e4f5fa",
        depthWrite: false,
        transparent: true,
        opacity: 0.7,
      }),
    );
    return { past, future, current, ends, lastTick: -Infinity };
  }, [selection, geo, replay]);
  useEffect(
    () => () => {
      asset?.current.geometry.dispose();
      asset?.current.material.dispose();
      asset?.past.geometry.dispose();
      asset?.past.material.dispose();
      asset?.future.geometry.dispose();
      asset?.future.material.dispose();
    },
    [asset],
  );
  useFrame(() => {
    if (!asset || !frames || selection?.kind !== "item") return;
    const state = frames.frameAt(playhead.tau).state;
    if (state.t === asset.lastTick) return;
    asset.lastTick = state.t;
    const loc = state.loc.get(selection.id),
      currentAttr = asset.current.geometry.getAttribute(
        "position",
      ) as THREE.BufferAttribute;
    let currentCount = 0;
    if (loc?.kind === "seg") {
      const seg = geo.segments.get(loc.seg);
      if (seg) {
        const distance = ((loc.slot + 0.5) / seg.slots) * seg.length;
        for (let i = 1; i < seg.points.length; i++) {
          const a = seg.points[i - 1],
            b = seg.points[i];
          if (!a || !b || (seg.cum[i - 1] ?? 0) >= distance) break;
          const end =
            (seg.cum[i] ?? 0) <= distance ? b : pointAlong(seg, distance);
          currentAttr.setXYZ(currentCount++, a[0], a[1] + 1.12, a[2]);
          currentAttr.setXYZ(currentCount++, end[0], end[1] + 1.12, end[2]);
        }
      }
    }
    currentAttr.needsUpdate = true;
    asset.current.geometry.setDrawRange(0, currentCount);
    asset.past.geometry.setDrawRange(
      0,
      asset.ends.findLast((e) => e.t <= state.t)?.count ?? 0,
    );
    const attr = asset.future.geometry.getAttribute(
      "position",
    ) as THREE.BufferAttribute;
    let count = 0;
    for (const [key, exit] of state.routes)
      if (key.startsWith(`${selection.id}|`)) {
        const node = replay.header.layout.nodes.find(
          (n) => n.id === key.slice(key.indexOf("|") + 1),
        );
        const id = node?.kind === "DIVERT" ? node.exits[exit] : undefined,
          seg = id ? geo.segments.get(id) : undefined;
        if (seg)
          for (let i = 1; i < seg.points.length; i++)
            for (const p of [seg.points[i - 1], seg.points[i]])
              if (p) attr.setXYZ(count++, p[0], p[1] + 1.15, p[2]);
      }
    attr.needsUpdate = true;
    asset.future.geometry.setDrawRange(0, count);
    asset.future.computeLineDistances();
  });
  return asset ? (
    <>
      <primitive
        object={asset.past}
        frustumCulled={false}
        raycast={() => null}
      />
      <primitive
        object={asset.future}
        frustumCulled={false}
        raycast={() => null}
      />
      <primitive
        object={asset.current}
        frustumCulled={false}
        raycast={() => null}
      />
      <SelectionPin geo={geo} replay={replay} />
    </>
  ) : null;
}
function SelectionPin({
  geo,
  replay,
}: {
  geo: LayoutGeometry;
  replay: Replay;
}) {
  const ref = useRef<THREE.Mesh>(null),
    selection = useViewer((s) => s.selection),
    frames = useViewer((s) => s.frames);
  const index = useViewer((s) => s.index);
  const labels = useMemo<Label[]>(
    () => [
      {
        text: selection?.kind === "item" ? `PARCEL #${selection.id}` : "",
        p: [0, 0, 0],
        priority: 20,
      },
    ],
    [selection],
  );
  useFrame(() => {
    if (!ref.current || !frames || selection?.kind !== "item") return;
    const frame = frames.frameAt(playhead.tau),
      p = presentedPosition(
        geo,
        frame,
        replay,
        selection.id,
        useViewer.getState().playing,
      );
    ref.current.visible = !!p;
    if (p) {
      ref.current.position.set(p[0], p[1] + 0.945, p[2]);
      const info = frame.state.items.get(selection.id);
      const label = labels[0];
      if (label) {
        label.p = [p[0], p[1] + 2.5, p[2]];
        const s1 = index?.items
          .get(selection.id)
          ?.violations.some((v) => v.t <= frame.t && v.code.startsWith("S1_"));
        label.text = `${s1 ? "S1 · " : ""}#${selection.id} / ${info?.dest ?? ""}`;
        label.simpleText = `Parcel #${selection.id} · ${info?.dest ?? ""}${s1 ? " · Safety incident" : ""}`;
        label.color = s1 ? "#ffb0a9" : "#dfebef";
      }
    } else if (labels[0]) labels[0].p = [1e8, 0, 0];
  });
  return (
    <>
      <mesh
        ref={ref}
        rotation={[-Math.PI / 2, 0, 0]}
        renderOrder={9}
        raycast={() => null}
      >
        <ringGeometry args={[0.98, 1.055, 64]} />
        <meshBasicMaterial
          color="#ffffff"
          depthWrite={false}
          transparent
          opacity={0.78}
        />
      </mesh>
      <Labels labels={labels} />
    </>
  );
}
