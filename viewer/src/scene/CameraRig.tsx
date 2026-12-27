import { useEffect, useMemo, useRef, type ComponentRef } from "react";
import { useFrame, useThree } from "@react-three/fiber";
import {
  OrbitControls,
  OrthographicCamera,
  PerspectiveCamera,
} from "@react-three/drei";
import * as THREE from "three";
import { playhead, useViewer } from "../store";
import { pointAlong, type LayoutGeometry, type Vec3 } from "./layoutGeometry";
import { presentedPosition } from "./presentation";
export type CameraMode = "overview" | "focus" | "follow";
export function CameraRig({
  geo,
  mode,
  revision,
}: {
  geo: LayoutGeometry;
  mode: CameraMode;
  revision: number;
}) {
  const view = useViewer((s) => s.viewMode),
    selection = useViewer((s) => s.selection),
    reduced = useViewer((s) => s.reducedMotion),
    frames = useViewer((s) => s.frames);
  const controls = useRef<ComponentRef<typeof OrbitControls>>(null);
  const { camera, size, gl, invalidate } = useThree();
  const saved = useRef(
    new Map<
      string,
      { position: THREE.Vector3; target: THREE.Vector3; zoom: number }
    >(),
  );
  const previousRevision = useRef(revision),
    previousView = useRef(view);
  const moving = useRef(true);
  const tmp = useMemo(
    () => ({
      target: new THREE.Vector3(),
      position: new THREE.Vector3(),
      a: [0, 0, 0] as Vec3,
      b: [0, 0, 0] as Vec3,
    }),
    [],
  );
  useEffect(() => {
    const prior = saved.current.get(view),
      c = controls.current;
    if (
      prior &&
      c &&
      previousView.current !== view &&
      previousRevision.current === revision
    ) {
      camera.position.copy(prior.position);
      camera.zoom = prior.zoom;
      camera.updateProjectionMatrix();
      c.target.copy(prior.target);
      c.update();
      moving.current = false;
    } else moving.current = true;
    previousRevision.current = revision;
    previousView.current = view;
    gl.domElement.dataset.cameraSettled = String(!moving.current);
    invalidate();
    return () => {
      const c = controls.current;
      if (c)
        saved.current.set(view, {
          position: camera.position.clone(),
          target: c.target.clone(),
          zoom: camera.zoom,
        });
    };
  }, [view, mode, selection, revision, camera, gl, invalidate]);
  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if ((e.target as HTMLElement)?.closest("input,textarea,select,.graphics:has(.graphics-panel)")) return;
      const c = controls.current;
      if (!c) return;
      if (e.shiftKey && e.key.startsWith("Arrow")) {
        e.preventDefault();
        e.stopImmediatePropagation();
        moving.current = false;
        const dx =
            e.key === "ArrowLeft" ? -0.12 : e.key === "ArrowRight" ? 0.12 : 0,
          dy = e.key === "ArrowUp" ? -0.12 : e.key === "ArrowDown" ? 0.12 : 0;
        if (view === "top") {
          camera.position.x += dx * 20;
          camera.position.z += dy * 20;
          c.target.x += dx * 20;
          c.target.z += dy * 20;
        } else {
          const offset = camera.position.clone().sub(c.target),
            s = new THREE.Spherical().setFromVector3(offset);
          s.theta -= dx;
          s.phi = THREE.MathUtils.clamp(s.phi + dy, 0.1, Math.PI * 0.47);
          camera.position
            .copy(c.target)
            .add(new THREE.Vector3().setFromSpherical(s));
        }
      } else if (e.key === "+" || e.key === "=" || e.key === "-") {
        e.preventDefault();
        moving.current = false;
        const factor = e.key === "-" ? 1.15 : 1 / 1.15;
        if (camera instanceof THREE.OrthographicCamera) {
          camera.zoom /= factor;
          camera.updateProjectionMatrix();
        } else
          camera.position.sub(c.target).multiplyScalar(factor).add(c.target);
      } else return;
      c.update();
      gl.domElement.dataset.cameraSettled = "true";
      invalidate();
    };
    window.addEventListener("keydown", key, true);
    return () => window.removeEventListener("keydown", key, true);
  }, [camera, view, gl, invalidate]);
  useFrame((_, dt) => {
    const c = controls.current;
    if (!c || (!moving.current && mode !== "follow")) return;
    let focused = false;
    tmp.target.set(geo.bounds.center[0], 0, geo.bounds.center[2]);
    if (mode !== "overview" && selection && frames) {
      const frame = frames.frameAt(playhead.tau);
      let p: Vec3 | null = null;
      if (selection.kind === "item") {
        const replay = useViewer.getState().replay;
        if (replay)
          p = presentedPosition(
            geo,
            frame,
            replay,
            selection.id,
            useViewer.getState().playing,
            tmp.a,
          );
      } else if (selection.kind === "seg") {
        const seg = geo.segments.get(selection.id);
        if (seg) p = pointAlong(seg, seg.length / 2, tmp.a);
      } else p = geo.nodePos.get(selection.id) ?? null;
      if (p) {
        tmp.target.set(p[0], p[1], p[2]);
        focused = true;
      }
    }
    if (mode === "follow" && !moving.current) {
      tmp.position.copy(tmp.target).sub(c.target);
      camera.position.add(tmp.position);
      c.target.copy(tmp.target);
      c.update();
      return;
    }
    const aspect = size.width / Math.max(1, size.height);
    const width = geo.bounds.max[0] - geo.bounds.min[0] + 19;
    const depth = geo.bounds.max[2] - geo.bounds.min[2] + 23;
    const span = focused
      ? 20
      : Math.max(width / aspect, depth * 0.87 + width * 0.12) * 1.15;
    const alpha = reduced ? 1 : 1 - Math.exp(-dt * 7);
    let zoomSettled = true;
    if (view === "top") {
      tmp.position.copy(tmp.target);
      tmp.position.y += 160;
      tmp.position.z += 0.001;
      if (camera instanceof THREE.OrthographicCamera) {
        camera.zoom = THREE.MathUtils.lerp(
          camera.zoom,
          size.height / (focused ? 22 : Math.max(width / aspect, depth) * 1.12),
          alpha,
        );
        camera.updateProjectionMatrix();
        zoomSettled =
          Math.abs(
            camera.zoom -
              size.height /
                (focused ? 22 : Math.max(width / aspect, depth) * 1.12),
          ) < 0.001;
      }
    } else {
      const distance = span / (2 * Math.tan((38 * Math.PI) / 360));
      tmp.position.copy(tmp.target);
      tmp.position.x += distance * (focused ? 0.34 : 0.095);
      tmp.position.y += distance * (focused ? 0.65 : 0.86);
      tmp.position.z += distance * (focused ? 0.72 : 0.62);
    }
    c.target.lerp(tmp.target, alpha);
    camera.position.lerp(tmp.position, alpha);
    c.update();
    invalidate();
    if (
      zoomSettled &&
      camera.position.distanceToSquared(tmp.position) < 0.0001 &&
      c.target.distanceToSquared(tmp.target) < 0.0001
    ) {
      // Snap the last hundredth of a unit: a settled camera stands exactly where it was going, so on one host and
      // renderer the overview of one tick renders the same frame each time (the gallery compares its pictures with
      // fresh renders). The top view's orthographic zoom still eases to within 0.001.
      camera.position.copy(tmp.position);
      c.target.copy(tmp.target);
      c.update();
      moving.current = false;
      gl.domElement.dataset.cameraSettled = "true";
    }
  });
  return (
    <>
      {view === "top" ? (
        <OrthographicCamera
          makeDefault
          position={[geo.bounds.center[0], 160, geo.bounds.center[2] + 0.001]}
          near={0.1}
          far={2000}
        />
      ) : (
        <PerspectiveCamera
          makeDefault
          position={[geo.bounds.center[0], 140, geo.bounds.center[2] + 120]}
          fov={38}
          near={0.1}
          far={2000}
        />
      )}
      <OrbitControls
        ref={controls}
        makeDefault
        target={geo.bounds.center}
        enableDamping={false}
        dampingFactor={0.12}
        enableRotate={view !== "top"}
        maxPolarAngle={Math.PI * 0.47}
        minDistance={5}
        maxDistance={800}
        onStart={() => {
          moving.current = false;
          gl.domElement.dataset.cameraSettled = "true";
        }}
      />
    </>
  );
}
