import { useEffect, useLayoutEffect, useMemo, useRef, type RefObject } from "react";
import * as THREE from "three";
import type { LayoutGeometry } from "./layoutGeometry";

/** One soft rectangular contact per moving object. The plane's unused Z scale carries opacity. */
export function ContactPads({ mesh, capacity }: {
  mesh: RefObject<THREE.InstancedMesh | null>;
  capacity: number;
}) {
  return (
    <instancedMesh ref={mesh} args={[undefined, undefined, capacity]}
      frustumCulled={false} raycast={() => null}>
      <planeGeometry />
      <shaderMaterial transparent depthWrite={false}
        vertexShader={`varying vec2 vUv; varying float vAlpha;
          void main(){
            vUv=uv;
            vAlpha=length(instanceMatrix[2].xyz);
            gl_Position=projectionMatrix*modelViewMatrix*instanceMatrix*vec4(position,1.);
          }`}
        fragmentShader={`varying vec2 vUv; varying float vAlpha;
          void main(){
            vec2 p=abs(vUv-.5);
            float a=1.-smoothstep(.26,.5,length(max(p-.17,0.))+.17);
            gl_FragColor=vec4(.02,.04,.055,a*.52*vAlpha);
          }`} />
    </instancedMesh>
  );
}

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
