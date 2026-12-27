/** Batched procedural parts and a local-font text atlas. No asset/CDN dependencies. */
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import type { ThreeEvent } from "@react-three/fiber";
import * as THREE from "three";
import type { Selection } from "../store";
import { useViewer } from "../store";
import type { Vec3 } from "./layoutGeometry";
import { Metal } from "./surfaces";

export interface Part {
  p: Vec3;
  s: Vec3;
  color: string;
  yaw?: number;
  select?: Selection;
}
export const part = (
  p: Vec3,
  s: Vec3,
  color: string,
  select?: Selection,
  yaw = 0,
): Part => ({ p, s, color, select, yaw });
export function Parts({
  parts,
  preserveColors = false,
}: {
  parts: Part[];
  preserveColors?: boolean;
}) {
  const ref = useRef<THREE.InstancedMesh>(null);
  const selection = useViewer((s) => s.selection);
  const [hover, setHover] = useState<Selection | null>(null);
  useLayoutEffect(() => {
    const mesh = ref.current;
    if (!mesh) return;
    const obj = new THREE.Object3D(),
      color = new THREE.Color(),
      highlight = new THREE.Color("#c9ecff");
    parts.forEach((p, i) => {
      obj.position.set(...p.p);
      obj.scale.set(...p.s);
      obj.rotation.set(0, p.yaw ?? 0, 0);
      obj.updateMatrix();
      mesh.setMatrixAt(i, obj.matrix);
      const active =
        p.select &&
        [selection, hover].some(
          (s) => s?.kind === p.select?.kind && s?.id === p.select?.id,
        );
      color.set(p.color);
      if (active && !preserveColors) color.lerp(highlight, 0.4);
      mesh.setColorAt(i, color);
    });
    mesh.count = parts.length;
    mesh.instanceMatrix.needsUpdate = true;
    if (mesh.instanceColor) mesh.instanceColor.needsUpdate = true;
  }, [parts, selection, hover, preserveColors]);
  function hit(e: ThreeEvent<PointerEvent | MouseEvent>, click: boolean) {
    const p = e.instanceId === undefined ? null : parts[e.instanceId];
    if (!p?.select) return;
    e.stopPropagation();
    if (click) useViewer.getState().select(p.select);
    else setHover(p.select);
  }
  return (
    <instancedMesh
      ref={ref}
      args={[undefined, undefined, Math.max(1, parts.length)]}
      frustumCulled={false}
      onClick={(e) => hit(e, true)}
      onPointerMove={(e) => hit(e, false)}
      onPointerOut={() => setHover(null)}
    >
      <boxGeometry />
      {preserveColors ? <meshLambertMaterial /> : <Metal />}
    </instancedMesh>
  );
}

export { Labels, LabelLayer, loadSceneFont } from "./Labels";
export type { Label } from "./Labels";
