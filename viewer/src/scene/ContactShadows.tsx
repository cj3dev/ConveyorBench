import { useEffect, useLayoutEffect, useMemo, useRef } from "react";
import * as THREE from "three";
import type { LayoutGeometry } from "./layoutGeometry";
/** Soft analytic contact shading: one batched draw, no runtime shadow-map passes. */
export function ContactShadows({ geo }: { geo: LayoutGeometry }) {
  const mesh = useRef<THREE.InstancedMesh>(null);
  const material = useMemo(
    () =>
      new THREE.ShaderMaterial({
        transparent: true,
        depthWrite: false,
        vertexShader:
          "varying vec2 vUv;void main(){vUv=uv;gl_Position=projectionMatrix*modelViewMatrix*instanceMatrix*vec4(position,1.);}",
        fragmentShader:
          "varying vec2 vUv;void main(){float a=1.-smoothstep(.0,.5,length(vUv-.5));gl_FragColor=vec4(.015,.025,.035,a*.32);}",
      }),
    [],
  );
  useEffect(() => () => material.dispose(), [material]);
  useLayoutEffect(() => {
    const target = mesh.current;
    if (!target) return;
    const obj = new THREE.Object3D();
    let i = 0;
    for (const p of geo.nodePos.values()) {
      obj.position.set(p[0], 0.008, p[2]);
      obj.rotation.set(-Math.PI / 2, 0, 0);
      obj.scale.set(7, 7, 1);
      obj.updateMatrix();
      target.setMatrixAt(i++, obj.matrix);
    }
    target.count = i;
    target.instanceMatrix.needsUpdate = true;
  }, [geo]);
  return (
    <instancedMesh
      ref={mesh}
      args={[undefined, material, Math.max(1, geo.nodePos.size)]}
      frustumCulled={false}
      raycast={() => null}
    >
      <planeGeometry />
    </instancedMesh>
  );
}
