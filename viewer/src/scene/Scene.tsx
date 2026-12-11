import { sceneRenderer } from "./renderer";
import { SCENE_DEBUG } from "./presentation";
/** Read-only replay presentation. Only user selection gestures call the store. */
import * as THREE from "three";
import { Canvas, useFrame, useThree } from "@react-three/fiber";
import { memo, useEffect, useMemo, useRef, useState } from "react";
import { playhead, useViewer } from "../store";
import {
  buildLayoutGeometry,
  itemPosition,
  pointAlong,
  type LayoutGeometry,
} from "./layoutGeometry";
import { buildPlant } from "./plantGeometry";
import { Parts, Labels, LabelLayer } from "./primitives";
import { Belts } from "./Belts";
import { Items } from "./Items";
import { StateDetails, Trucks, Incidents, RouteTrail } from "./StateDetails";
import { CameraRig, type CameraMode } from "./CameraRig";
import "./scene.css";
import { SceneBoundary } from "./SceneBoundary";
import { ContactShadows } from "./ContactShadows";
import { OperationalSigns } from "./OperationalSigns";
import { Legend } from "./Legend";

function FloorGrid({
  width,
  depth,
  x,
  z,
}: {
  width: number;
  depth: number;
  x: number;
  z: number;
}) {
  const texture = useMemo(() => {
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = 128;
    const c = canvas.getContext("2d");
    if (!c) throw new Error("Canvas text context unavailable");
    c.fillStyle = "#3c4a50";
    c.fillRect(0, 0, 128, 128);
    c.strokeStyle = "#414f55";
    c.lineWidth = 1;
    c.beginPath();
    c.moveTo(0.5, 128);
    c.lineTo(0.5, 0.5);
    c.lineTo(128, 0.5);
    c.stroke();
    const t = new THREE.CanvasTexture(canvas);
    t.colorSpace = THREE.SRGBColorSpace;
    t.wrapS = t.wrapT = THREE.RepeatWrapping;
    t.repeat.set(width / 5, depth / 5);
    t.anisotropy = 4;
    return t;
  }, [width, depth]);
  useEffect(() => () => texture.dispose(), [texture]);
  return (
    <mesh
      position={[x, -0.015, z + 1]}
      rotation={[-Math.PI / 2, 0, 0]}
      raycast={() => null}
    >
      <planeGeometry args={[width, depth]} />
      <meshBasicMaterial map={texture} />
    </mesh>
  );
}

/** Actual rendered-frame telemetry, separate from the DOM requestAnimationFrame counter. */
function RenderStats({ geo }: { geo: LayoutGeometry }) {
  const gl = useThree((s) => s.gl);
  const count = useRef(0),
    last = useRef(0);
  const tmp = useMemo(() => new THREE.Vector3(), []);
  useEffect(() => {
    const ctx = gl.getContext();
    const ext = ctx.getExtension("WEBGL_debug_renderer_info");
    const renderer = ext
      ? String(ctx.getParameter(ext.UNMASKED_RENDERER_WEBGL))
      : "unknown";
    gl.domElement.dataset.renderer = renderer;
  }, [gl]);
  useFrame(({ clock, camera, size }) => {
    count.current++;
    if (clock.elapsedTime - last.current >= 0) {
      gl.domElement.dataset.frames = String(count.current);
      gl.domElement.dataset.renderScale = String(gl.getPixelRatio());
      gl.domElement.dataset.drawCalls = String(gl.info.render.calls);
      gl.domElement.dataset.triangles = String(gl.info.render.triangles);
      const viewer = useViewer.getState(),
        state = viewer.frames?.frameAt(playhead.tau).state;
      const probes: Record<
        string,
        { id: string | number; x: number; y: number }
      > = {};
      function project(
        kind: string,
        id: string | number,
        p: readonly number[] | undefined,
        height: number,
      ) {
        if (!p || p[0] === undefined || p[2] === undefined) return;
        tmp.set(p[0], height, p[2]).project(camera);
        probes[kind] = {
          id,
          x: ((tmp.x + 1) * size.width) / 2,
          y: ((1 - tmp.y) * size.height) / 2,
        };
      }
      const node = viewer.replay?.header.layout.nodes.find(
        (n) => n.kind === "DIVERT",
      );
      if (node) project("node", node.id, geo.nodePos.get(node.id), 1.5);
      const chute = viewer.replay?.header.layout.nodes.find(
        (n) => n.kind === "CHUTE",
      );
      if (chute) project("chute", chute.id, geo.nodePos.get(chute.id), 0.8);
      const seg = geo.segments.values().next().value;
      if (seg) project("seg", seg.id, pointAlong(seg, seg.length * 0.3), 0.92);
      if (state)
        for (const [id, loc] of state.loc)
          if (loc.kind === "seg") {
            const p = itemPosition(geo, state, id);
            if (p) {
              project("item", id, p, 1.6);
              break;
            }
          }
      gl.domElement.dataset.probes = JSON.stringify(probes);
      last.current = clock.elapsedTime;
    }
  });
  return null;
}
function SceneContent() {
  const replay = useViewer((s) => s.replay),
    selection = useViewer((s) => s.selection),
    view = useViewer((s) => s.viewMode);
  const [mode, setMode] = useState<CameraMode>("overview"),
    [revision, setRevision] = useState(0);
  const geo = useMemo(
    () => (replay ? buildLayoutGeometry(replay.header.layout) : null),
    [replay],
  );
  const plant = useMemo(
    () => (replay && geo ? buildPlant(replay.header, geo) : null),
    [replay, geo],
  );
  useEffect(() => {
    setMode(selection ? "focus" : "overview");
  }, [selection]);
  useEffect(() => {
    setMode("overview");
    setRevision((v) => v + 1);
  }, [replay]);
  if (!replay || !geo || !plant) return <div className="scene-empty" />;
  const choose = (m: CameraMode) => {
    setMode(m);
    setRevision((v) => v + 1);
  };
  return (
    <>
      <Canvas
        className="scene"
        flat
        frameloop="demand"
        dpr={[1, 2]}
        gl={sceneRenderer}
        onPointerMissed={() => useViewer.getState().select(null)}
        data-testid="scene"
        data-camera={view === "top" ? "top" : mode}
      >
        <LabelLayer>
          <color attach="background" args={["#18232d"]} />
          <hemisphereLight args={["#e0edf2", "#56606a", 1.15]} />
          <directionalLight
            position={[-30, 65, 25]}
            color="#fff0da"
            intensity={1.15}
          />
          <directionalLight
            position={[55, 35, -50]}
            color="#9dc5e7"
            intensity={0.4}
          />
          <Parts parts={plant.parts} />
          <ContactShadows geo={geo} />
          <Labels labels={plant.labels} />
          <FloorGrid
            width={plant.width}
            depth={plant.depth}
            x={geo.bounds.center[0]}
            z={geo.bounds.center[2]}
          />
          <Belts geo={geo} replay={replay} />
          <StateDetails geo={geo} replay={replay} bays={plant.bays} />
          <OperationalSigns geo={geo} replay={replay} />
          <Trucks bays={plant.bays} replay={replay} />
          <Items geo={geo} />
          <RouteTrail geo={geo} replay={replay} />
          <Incidents geo={geo} replay={replay} />
          <CameraRig geo={geo} mode={mode} revision={revision} />
          <DemandFrames />
          {SCENE_DEBUG && <RenderStats geo={geo} />}
        </LabelLayer>
      </Canvas>
      <div className="scene-cameras" role="group" aria-label="Scene camera">
        <span className="scene-eyebrow">
          {view === "top" ? "PLAN / ORTHOGRAPHIC" : "PLANT / PERSPECTIVE"}
        </span>
        <div>
          <button
            data-testid="camera-overview"
            aria-pressed={mode === "overview"}
            onClick={() => choose("overview")}
          >
            Overview
          </button>
          <button
            data-testid="camera-focus"
            aria-pressed={mode === "focus"}
            disabled={!selection}
            onClick={() => choose("focus")}
          >
            Focus selection
          </button>
          <button
            data-testid="camera-follow"
            aria-pressed={mode === "follow"}
            disabled={selection?.kind !== "item"}
            onClick={() => choose("follow")}
          >
            Follow parcel
          </button>
        </div>
      </div>
      <div className="scene-vignette" />
      <Legend />
      <div className="scene-help">
        Drag to orbit · Scroll to zoom · Shift + arrows orbit/pan · + / − zoom ·
        T plan
      </div>
    </>
  );
}

function DemandFrames() {
  const invalidate = useThree((s) => s.invalidate);
  useEffect(() => useViewer.subscribe(() => invalidate()), [invalidate]);
  useFrame(() => {
    if (useViewer.getState().playing) invalidate();
  });
  return null;
}
export const Scene = memo(function Scene() {
  const replay = useViewer((s) => s.replay);
  return (
    <SceneBoundary key={replay?.header.scenario_id}>
      <SceneContent />
    </SceneBoundary>
  );
});
