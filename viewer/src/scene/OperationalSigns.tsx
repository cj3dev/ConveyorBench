import { useEffect, useMemo, useRef } from 'react';
import { useFrame } from '@react-three/fiber';
import * as THREE from 'three';
import { useViewer } from '../store';
import type { Replay } from '../replay/model';
import { pointAlong, type LayoutGeometry } from './layoutGeometry';
import { Labels, Parts, part, type Label } from './primitives';
import { warningSigns } from './signs';

/** Persistent, shape-coded warnings from the current reconstructed state only. */
export function OperationalSigns({ geo, replay }: { geo: LayoutGeometry; replay: Replay }) {
  const frames = useViewer(s => s.frames), tick = useViewer(s => s.tick);
  const selection = useViewer(s => s.selection);
  const mesh = useRef<THREE.InstancedMesh>(null);
  const signs = useMemo(() => {
    const state = frames?.stateAt(tick);
    return state ? warningSigns(state, geo, replay.header.layout.nodes) : [];
  }, [frames, tick, geo, replay]);
  const poles = useMemo(() => signs.map(({ p, locked }) =>
    part([p[0], p[1] + 2.1, p[2]], [0.15, 2.2, 0.15], locked ? '#f4ce64' : '#f47c68')),
  [signs]);
  const labels = useMemo<Label[]>(() => {
    if (!selection || selection.kind === 'item') return [];
    const seg = selection.kind === 'seg' ? geo.segments.get(selection.id) : null;
    const pos = seg ? pointAlong(seg, seg.length / 2) : geo.nodePos.get(selection.id);
    if (!pos) return [];
    const state = frames?.stateAt(tick);
    const node = replay.header.layout.nodes.find(n => n.id === selection.id);
    const name = seg ? 'Belt' : node?.kind === 'DIVERT' ? 'Switch' : node?.kind === 'MERGE' ? 'Merge' : node?.kind === 'CHUTE' ? 'Chute' : node?.kind === 'INDUCT' ? 'Dock' : 'Junction';
    const status = seg ? state?.segStatus.get(selection.id) : node?.kind === 'CHUTE' ? state?.chuteStatus.get(selection.id) : state?.divHealth.get(selection.id)?.health;
    return [{ text: '', simpleOnly: true, simpleText: `${name} ${selection.id}${status ? ` · ${status.replaceAll('_', ' ').toLowerCase()}` : ''}`,
      p: [pos[0] + (node?.kind === 'CHUTE' ? geo.binDisplay.get(node.id)?.x ?? 0 : 0), pos[1] + 4.5, pos[2]], priority: 30 }];
  }, [selection, geo, frames, tick, replay]);
  // A belt can be faulted and locked out at once (two signs); a node has at most one.
  const capacity = Math.max(1, 2 * geo.segments.size + replay.header.layout.nodes.length);
  const asset = useMemo(() => {
    const canvas = document.createElement('canvas');
    canvas.width = 256; canvas.height = 128;
    const c = canvas.getContext('2d');
    if (!c) throw new Error('Warning decal context unavailable');
    c.lineJoin = 'round'; c.lineWidth = 8;
    c.beginPath(); c.moveTo(64, 9); c.lineTo(119, 112); c.lineTo(9, 112); c.closePath();
    c.fillStyle = '#f16d59'; c.fill(); c.strokeStyle = '#fff3dd'; c.stroke();
    c.fillStyle = '#17232b'; c.fillRect(59, 42, 10, 36); c.fillRect(59, 88, 10, 10);
    c.fillStyle = '#ffd56b'; c.fillRect(146, 55, 92, 63);
    c.strokeStyle = '#ffd56b'; c.lineWidth = 13;
    c.beginPath(); c.arc(192, 49, 26, Math.PI, 0); c.lineTo(218, 62); c.stroke();
    c.fillStyle = '#17232b'; c.beginPath(); c.arc(192, 80, 8, 0, Math.PI * 2); c.fill(); c.fillRect(188, 80, 8, 20);
    const texture = new THREE.CanvasTexture(canvas); texture.colorSpace = THREE.SRGBColorSpace;
    const geometry = new THREE.PlaneGeometry(1, 1);
    geometry.setAttribute('locked', new THREE.InstancedBufferAttribute(new Float32Array(capacity), 1));
    const material = new THREE.ShaderMaterial({
      transparent: true, depthWrite: false, uniforms: { atlas: { value: texture } },
      vertexShader: 'attribute float locked; varying vec2 vUv; void main(){vUv=vec2((uv.x+locked)*.5,uv.y);gl_Position=projectionMatrix*modelViewMatrix*instanceMatrix*vec4(position,1.);}',
      fragmentShader: 'uniform sampler2D atlas; varying vec2 vUv; void main(){gl_FragColor=texture2D(atlas,vUv);if(gl_FragColor.a<.1)discard;\n#include <colorspace_fragment>\n}',
    });
    return { geometry, material, texture, obj: new THREE.Object3D() };
  }, [capacity]);
  useEffect(() => () => { asset.geometry.dispose(); asset.material.dispose(); asset.texture.dispose(); }, [asset]);
  useFrame(({ camera }) => {
    if (!mesh.current) return;
    const attr = asset.geometry.getAttribute('locked') as THREE.InstancedBufferAttribute;
    signs.forEach(({ p, locked }, i) => {
      asset.obj.position.set(p[0], p[1] + 4, p[2]); asset.obj.quaternion.copy(camera.quaternion);
      asset.obj.scale.setScalar(2.5); asset.obj.updateMatrix();
      mesh.current!.setMatrixAt(i, asset.obj.matrix); attr.setX(i, locked ? 1 : 0);
    });
    mesh.current.count = signs.length; mesh.current.instanceMatrix.needsUpdate = true; attr.needsUpdate = true;
  });
  return <><Parts parts={poles} preserveColors /><Labels labels={labels} />
    <instancedMesh ref={mesh} args={[asset.geometry, asset.material, capacity]} frustumCulled={false} raycast={() => null} />
  </>;
}
