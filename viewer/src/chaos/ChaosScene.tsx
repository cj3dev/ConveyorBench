/**
 * CHAOS mode (just for fun, not part of the benchmark): the three.js scene. It draws whatever the toy physics world
 * holds and steps it on a fixed clock. It knows nothing about replays, scores or the viewer's store.
 */
import { useEffect, useLayoutEffect, useMemo, useRef, type MutableRefObject, type ReactNode } from 'react';
import { Canvas, useFrame, useThree, type ThreeEvent } from '@react-three/fiber';
import { OrbitControls } from '@react-three/drei';
import * as THREE from 'three';
import { DT, PARCEL_COLORS, beltFactor, blast, fling, paddlePose, step, type World } from './engine';
import { BELT_TOP, HALL } from './plant';
import { CHAOS_COLORS, plantParts } from './parts';

export interface SimControl {
  world: MutableRefObject<World>;
  paused: MutableRefObject<boolean>;
  /** No camera shake when the reader asked for reduced motion. */
  calmCamera: boolean;
}

const MAX_SUBSTEPS = 3;

function softwareGl(): boolean {
  try {
    const probe = document.createElement('canvas');
    const ctx = probe.getContext('webgl2', { antialias: false });
    const info = ctx?.getExtension('WEBGL_debug_renderer_info');
    const name = ctx && info ? String(ctx.getParameter(info.UNMASKED_RENDERER_WEBGL)) : '';
    ctx?.getExtension('WEBGL_lose_context')?.loseContext();
    return /swiftshader|llvmpipe|software/i.test(name);
  } catch {
    return false;
  }
}

/** Steps the world on a fixed 1/60 s clock (at most a few steps per frame, so a slow frame never spirals). */
function Driver({ sim }: { sim: SimControl }) {
  const acc = useRef(0);
  useFrame((_, delta) => {
    if (sim.paused.current) {
      acc.current = 0;
      return;
    }
    acc.current = Math.min(acc.current + Math.min(delta, 0.1), DT * MAX_SUBSTEPS);
    while (acc.current >= DT) {
      step(sim.world.current);
      acc.current -= DT;
    }
  }, -1);
  return null;
}

function StaticPlant({ world, onBlast }: { world: World; onBlast: (e: ThreeEvent<MouseEvent>) => void }) {
  const ref = useRef<THREE.InstancedMesh>(null);
  const parts = useMemo(() => plantParts(world.plant), [world.plant]);
  useLayoutEffect(() => {
    const mesh = ref.current;
    if (!mesh) return;
    const m = new THREE.Matrix4(),
      q = new THREE.Quaternion(),
      p = new THREE.Vector3(),
      s = new THREE.Vector3(),
      c = new THREE.Color();
    parts.forEach((part, i) => {
      m.compose(p.set(...part.p), q, s.set(...part.s));
      mesh.setMatrixAt(i, m);
      mesh.setColorAt(i, c.set(part.color));
    });
    mesh.instanceMatrix.needsUpdate = true;
    if (mesh.instanceColor) mesh.instanceColor.needsUpdate = true;
    mesh.computeBoundingSphere();
  }, [parts]);
  return (
    <instancedMesh ref={ref} args={[undefined, undefined, parts.length]} onClick={onBlast}>
      <boxGeometry />
      <meshLambertMaterial />
    </instancedMesh>
  );
}

function floorTexture(): THREE.CanvasTexture {
  const canvas = document.createElement('canvas');
  canvas.width = canvas.height = 128;
  const c = canvas.getContext('2d');
  if (c) {
    c.fillStyle = CHAOS_COLORS.floor;
    c.fillRect(0, 0, 128, 128);
    c.strokeStyle = CHAOS_COLORS.floorLine;
    c.lineWidth = 2;
    c.strokeRect(1, 1, 127, 127);
  }
  const t = new THREE.CanvasTexture(canvas);
  t.colorSpace = THREE.SRGBColorSpace;
  t.wrapS = t.wrapT = THREE.RepeatWrapping;
  t.repeat.set((HALL.maxX - HALL.minX) / 4, (HALL.maxZ - HALL.minZ) / 4);
  t.anisotropy = 4;
  return t;
}

function Floor({ onBlast }: { onBlast: (e: ThreeEvent<MouseEvent>) => void }) {
  const texture = useMemo(floorTexture, []);
  useEffect(() => () => texture.dispose(), [texture]);
  return (
    <mesh position={[(HALL.minX + HALL.maxX) / 2, 0, (HALL.minZ + HALL.maxZ) / 2]} rotation={[-Math.PI / 2, 0, 0]} onClick={onBlast}>
      <planeGeometry args={[HALL.maxX - HALL.minX, HALL.maxZ - HALL.minZ]} />
      <meshLambertMaterial map={texture} />
    </mesh>
  );
}

/** The chevron pattern of a moving belt: rollers and an arrow pointing along +v (the direction of travel). */
function chevronTexture(): THREE.CanvasTexture {
  const canvas = document.createElement('canvas');
  canvas.width = 64;
  canvas.height = 64;
  const c = canvas.getContext('2d');
  if (c) {
    c.fillStyle = '#0f1a1f';
    c.fillRect(0, 0, 64, 64);
    c.fillStyle = '#1b2a31';
    for (let y = 0; y < 64; y += 16) c.fillRect(0, y, 64, 2);
    c.strokeStyle = '#6e9199';
    c.lineWidth = 6;
    c.lineCap = 'round';
    c.beginPath();
    c.moveTo(16, 44);
    c.lineTo(32, 26);
    c.lineTo(48, 44);
    c.stroke();
    c.fillStyle = '#38505a';
    c.fillRect(0, 0, 4, 64);
    c.fillRect(60, 0, 4, 64);
  }
  const t = new THREE.CanvasTexture(canvas);
  t.colorSpace = THREE.SRGBColorSpace;
  t.wrapS = t.wrapT = THREE.RepeatWrapping;
  t.anisotropy = 4;
  return t;
}

function BeltSurfaces({ sim, world, onBlast }: { sim: SimControl; world: World; onBlast: (e: ThreeEvent<MouseEvent>) => void }) {
  const base = useMemo(chevronTexture, []);
  const belts = useMemo(
    () =>
      world.plant.belts.map((b) => {
        const alongX = b.dx !== 0;
        const length = (alongX ? b.hx : b.hz) * 2;
        const width = (alongX ? b.hz : b.hx) * 2;
        const texture = base.clone();
        texture.repeat.set(1, length / width);
        texture.needsUpdate = true;
        return { b, length, width, texture, yaw: Math.atan2(-b.dx, -b.dz) };
      }),
    [world.plant, base],
  );
  useEffect(
    () => () => {
      base.dispose();
      for (const x of belts) x.texture.dispose();
    },
    [base, belts],
  );
  useFrame((_, delta) => {
    if (sim.paused.current) return;
    const w = sim.world.current;
    belts.forEach((x, i) => {
      const v = (x.b.speed * beltFactor(w, i) * Math.min(delta, 0.1)) / x.width;
      x.texture.offset.y = (x.texture.offset.y - v) % 1;
    });
  });
  return (
    <>
      {belts.map((x, i) => (
        <group key={i} position={[x.b.cx, BELT_TOP + 0.004, x.b.cz]} rotation={[0, x.yaw, 0]}>
          <mesh rotation={[-Math.PI / 2, 0, 0]} onClick={onBlast}>
            <planeGeometry args={[x.width - 0.08, x.length - 0.04]} />
            <meshLambertMaterial map={x.texture} />
          </mesh>
        </group>
      ))}
    </>
  );
}

/** Parcels: one InstancedMesh of boxes with a strip of packing tape. Parcels waiting at a dock are parked out of sight. */
function Parcels({ sim, world, onParcel }: { sim: SimControl; world: World; onParcel: (i: number, e: ThreeEvent<MouseEvent>) => void }) {
  const ref = useRef<THREE.InstancedMesh>(null);
  const capacity = world.capacity;
  const texture = useMemo(() => {
    const canvas = document.createElement('canvas');
    canvas.width = canvas.height = 64;
    const c = canvas.getContext('2d');
    if (c) {
      c.fillStyle = '#ffffff';
      c.fillRect(0, 0, 64, 64);
      c.fillStyle = '#e9dcc0';
      c.fillRect(26, 0, 12, 64);
      c.fillStyle = 'rgba(0,0,0,0.12)';
      c.fillRect(0, 0, 64, 2);
      c.fillRect(0, 62, 64, 2);
      c.fillRect(0, 0, 2, 64);
      c.fillRect(62, 0, 2, 64);
    }
    const t = new THREE.CanvasTexture(canvas);
    t.colorSpace = THREE.SRGBColorSpace;
    return t;
  }, []);
  useEffect(() => () => texture.dispose(), [texture]);
  const tmp = useMemo(() => ({ m: new THREE.Matrix4(), q: new THREE.Quaternion(), e: new THREE.Euler(), p: new THREE.Vector3(), s: new THREE.Vector3(), c: new THREE.Color() }), []);
  useLayoutEffect(() => {
    const mesh = ref.current;
    if (!mesh) return;
    for (let i = 0; i < capacity; i++) mesh.setColorAt(i, tmp.c.set(PARCEL_COLORS[world.color[i] ?? 0] ?? '#b98b57'));
    if (mesh.instanceColor) mesh.instanceColor.needsUpdate = true;
  }, [world, capacity, tmp]);
  useFrame(() => {
    const mesh = ref.current;
    if (!mesh) return;
    const w = sim.world.current;
    const { m, q, e, p, s } = tmp;
    for (let i = 0; i < capacity; i++) {
      if (w.state[i] === 2) {
        e.set(w.rx[i] as number, w.ry[i] as number, w.rz[i] as number);
        q.setFromEuler(e);
        m.compose(p.set(w.px[i] as number, w.py[i] as number, w.pz[i] as number), q, s.set((w.hx[i] as number) * 2, (w.hy[i] as number) * 2, (w.hz[i] as number) * 2));
      } else {
        q.identity();
        m.compose(p.set(0, -500, 0), q, s.set(0.001, 0.001, 0.001));
      }
      mesh.setMatrixAt(i, m);
    }
    mesh.instanceMatrix.needsUpdate = true;
    mesh.boundingSphere = null; // recomputed lazily, only when a click raycasts
  });
  return (
    <instancedMesh
      ref={ref}
      args={[undefined, undefined, capacity]}
      frustumCulled={false}
      onClick={(e) => {
        if (e.instanceId === undefined) return;
        e.stopPropagation();
        onParcel(e.instanceId, e);
      }}
    >
      <boxGeometry />
      <meshLambertMaterial map={texture} />
    </instancedMesh>
  );
}

/** Diverter paddles, the maintenance robot and the jam gate: the moving parts of the plant. */
function Machines({ sim, world }: { sim: SimControl; world: World }) {
  const paddles = useRef<THREE.InstancedMesh>(null);
  const robot = useRef<THREE.Group>(null);
  const jam = useRef<THREE.Mesh>(null);
  const count = world.plant.paddles.length;
  const tmp = useMemo(() => ({ m: new THREE.Matrix4(), q: new THREE.Quaternion(), p: new THREE.Vector3(), s: new THREE.Vector3(), y: new THREE.Vector3(0, 1, 0) }), []);
  useFrame(() => {
    const w = sim.world.current;
    const mesh = paddles.current;
    if (mesh) {
      w.plant.paddles.forEach((paddle, i) => {
        const { angle } = paddlePose(w, i);
        const ux = Math.cos(angle),
          uz = Math.sin(angle);
        tmp.q.setFromAxisAngle(tmp.y, -angle);
        tmp.m.compose(
          tmp.p.set(paddle.px + (ux * paddle.length) / 2, (paddle.y0 + paddle.y1) / 2, paddle.pz + (uz * paddle.length) / 2),
          tmp.q,
          tmp.s.set(paddle.length, paddle.y1 - paddle.y0, paddle.thickness * 1.6),
        );
        mesh.setMatrixAt(i, tmp.m);
      });
      mesh.instanceMatrix.needsUpdate = true;
    }
    const r = w.plant.solids[w.plant.robot];
    if (robot.current && r) {
      robot.current.visible = r.active;
      robot.current.position.set((r.minX + r.maxX) / 2, r.minY, (r.minZ + r.maxZ) / 2);
      robot.current.scale.set(r.maxX - r.minX, r.maxY - r.minY, r.maxZ - r.minZ);
    }
    const j = w.plant.solids[w.plant.jam];
    if (jam.current && j) {
      jam.current.visible = j.active;
      jam.current.position.set((j.minX + j.maxX) / 2, (j.minY + j.maxY) / 2, (j.minZ + j.maxZ) / 2);
      jam.current.scale.set(j.maxX - j.minX, j.maxY - j.minY, j.maxZ - j.minZ);
    }
  });
  return (
    <>
      <instancedMesh ref={paddles} args={[undefined, undefined, count]} frustumCulled={false}>
        <boxGeometry />
        <meshLambertMaterial color={CHAOS_COLORS.paddle} />
      </instancedMesh>
      <group ref={robot} visible={false}>
        <mesh position={[0, 0.4, 0]}>
          <boxGeometry args={[1, 0.8, 1]} />
          <meshLambertMaterial color={CHAOS_COLORS.robot} />
        </mesh>
        <mesh position={[0, 0.88, 0]}>
          <boxGeometry args={[0.7, 0.16, 0.6]} />
          <meshLambertMaterial color="#1b252c" />
        </mesh>
        <mesh position={[0, 0.98, 0]}>
          <boxGeometry args={[0.2, 0.05, 0.2]} />
          <meshBasicMaterial color="#ff8e3c" />
        </mesh>
      </group>
      <mesh ref={jam} visible={false}>
        <boxGeometry />
        <meshLambertMaterial color={CHAOS_COLORS.jam} />
      </mesh>
    </>
  );
}

/** Earthquake shake: the whole hall moves, the camera does not. */
function Shake({ sim, children }: { sim: SimControl; children: ReactNode }) {
  const ref = useRef<THREE.Group>(null);
  useFrame(() => {
    if (!ref.current) return;
    const w = sim.world.current;
    const k = sim.calmCamera ? 0 : 1;
    ref.current.position.set(w.shakeX * k, 0, w.shakeZ * k);
  });
  return <group ref={ref}>{children}</group>;
}

/** Frames the hall for the screen's shape: a portrait phone looks down the plant's long axis from the east. */
function Framing() {
  const { camera, size } = useThree();
  useEffect(() => {
    const aspect = size.width / Math.max(1, size.height);
    if (aspect < 0.8) camera.position.set(84, 80, 14);
    else if (aspect < 1.3) camera.position.set(44, 58, 66);
    else camera.position.set(29, 39, 46);
    camera.lookAt(0, 0, 0);
    camera.updateProjectionMatrix();
    // Only on first layout; later the reader owns the camera.
  }, []); // eslint-disable-line react-hooks/exhaustive-deps
  return null;
}

/** On-demand rendering (while paused) needs a nudge to start drawing again when the frame loop changes. */
function Kick({ frameloop }: { frameloop: string }) {
  const invalidate = useThree((s) => s.invalidate);
  useEffect(() => invalidate(), [frameloop, invalidate]);
  return null;
}

/** Exposes a few live numbers on the canvas for automated checks (steps advanced, parcels in the hall). */
function Telemetry({ sim }: { sim: SimControl }) {
  const gl = useThree((s) => s.gl);
  const last = useRef(0);
  useFrame(({ clock }) => {
    if (clock.elapsedTime - last.current < 0.5) return;
    last.current = clock.elapsedTime;
    const w = sim.world.current;
    gl.domElement.dataset.steps = String(w.steps);
    gl.domElement.dataset.active = String(w.stats.active);
  });
  return null;
}

export function ChaosScene({ sim, world, frameloop }: { sim: SimControl; world: World; frameloop: 'always' | 'demand' }) {
  const software = useMemo(softwareGl, []);
  const onBlast = (e: ThreeEvent<MouseEvent>) => {
    if (e.delta > 8) return; // that was a drag to orbit
    e.stopPropagation();
    const w = sim.world.current;
    blast(w, e.point.x, Math.max(0.3, e.point.y), e.point.z, 6, 14);
  };
  const onParcel = (i: number, e: ThreeEvent<MouseEvent>) => {
    if (e.delta > 8) return;
    const w = sim.world.current;
    const cam = e.camera.position;
    let dx = (w.px[i] as number) - cam.x,
      dz = (w.pz[i] as number) - cam.z;
    const d = Math.hypot(dx, dz) || 1;
    dx /= d;
    dz /= d;
    fling(w, i, dx * 10 + (Math.sin(w.t * 13) * 3), 11, dz * 10 + Math.cos(w.t * 11) * 3);
  };
  return (
    <Canvas
      className="cx-canvas"
      frameloop={frameloop}
      dpr={software ? 1 : [1, 2]}
      gl={{ antialias: !software, powerPreference: 'high-performance' }}
      camera={{ fov: 40, near: 0.5, far: 600, position: [34, 46, 54] }}
      data-testid="chaos-scene"
    >
      <color attach="background" args={[CHAOS_COLORS.background]} />
      <fog attach="fog" args={[CHAOS_COLORS.background, 140, 320]} />
      <hemisphereLight args={['#e0edf2', '#56606a', 1.2]} />
      <directionalLight position={[-30, 65, 25]} color="#fff0da" intensity={1.2} />
      <directionalLight position={[55, 35, -50]} color="#9dc5e7" intensity={0.45} />
      <Framing />
      <Kick frameloop={frameloop} />
      <Driver sim={sim} />
      <Telemetry sim={sim} />
      <Shake sim={sim}>
        <Floor onBlast={onBlast} />
        <StaticPlant world={world} onBlast={onBlast} />
        <BeltSurfaces sim={sim} world={world} onBlast={onBlast} />
        <Machines sim={sim} world={world} />
        <Parcels sim={sim} world={world} onParcel={onParcel} />
      </Shake>
      <OrbitControls makeDefault target={[0, 0, 0]} maxPolarAngle={Math.PI * 0.47} minDistance={12} maxDistance={220} enableDamping={!sim.calmCamera} />
    </Canvas>
  );
}
