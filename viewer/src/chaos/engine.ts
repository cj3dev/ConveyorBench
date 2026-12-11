/**
 * CHAOS mode (just for fun, not part of the benchmark): a small custom physics engine for a sorting plant gone wrong.
 *
 * Nothing here is scored, recorded, loaded or saved. The core is pure and deterministic: the caller passes a seeded
 * Rng, there is no Math.random and no clock, and it imports no React or three.js, so it runs in node tests.
 *
 * Model: parcels are axis-aligned boxes (their tumbling is cosmetic and settles flat), gravity, restitution and
 * friction, a uniform spatial hash for parcel-parcel contacts, static and moving solids, belt tops that drag what rests
 * on them, and kinematic diverter paddles that sweep (and, when they misbehave, bat) parcels. Speeds are clamped.
 */
import { BELT_TOP, HALL, binAt, buildPlant, type Belt, type Plant, type Solid } from './plant';
import { INCIDENT_KINDS, INCIDENT_SECONDS, incidentLine, jamBurstLine, type IncidentKind } from './incidents';
import type { Rng } from './rng';

export const DT = 1 / 60;
export const MAX_SPEED = 40;
export const MAX_PARCELS = 1500;
export const GRAVITY = 9.81;
export const PARCEL_COLORS = ['#b98b57', '#a7794a', '#c9a06a', '#8f6a45', '#d8cfbd', '#c4b08a', '#6f8ea6', '#b5604c'] as const;

const OFF = 0,
  QUEUED = 1,
  ACTIVE = 2;
const NONE = -1,
  FLOOR = -2,
  PARCEL = -3;
const CELL = 1.2;
const HASH_SIZE = 8192;
const HASH_MASK = HASH_SIZE - 1;
const ITERATIONS = 2;

export interface Incident {
  kind: IncidentKind;
  /** Belt, paddle or dock index; -1 when it targets everything (or nothing in particular). */
  target: number;
  start: number;
  end: number;
  /** Free parameters: the magnet's point, the wind's direction, the jam gate's place along the belt. */
  a: number;
  b: number;
}

export interface TickerEvent {
  id: number;
  t: number;
  text: string;
  tone: 'incident' | 'resolved' | 'user';
}

export interface Stats {
  airborne: number;
  flungOff: number;
  longestFlight: number;
  incidents: number;
  recycled: number;
  active: number;
}

export interface World {
  rng: Rng;
  plant: Plant;
  capacity: number;
  target: number;
  /** 0..1, how often incidents fire on their own. */
  chaos: number;
  t: number;
  steps: number;
  px: Float64Array;
  py: Float64Array;
  pz: Float64Array;
  vx: Float64Array;
  vy: Float64Array;
  vz: Float64Array;
  hx: Float64Array;
  hy: Float64Array;
  hz: Float64Array;
  invMass: Float64Array;
  /** Cosmetic rotation (Euler XYZ) and spin. */
  rx: Float64Array;
  ry: Float64Array;
  rz: Float64Array;
  wx: Float64Array;
  wy: Float64Array;
  wz: Float64Array;
  color: Uint8Array;
  state: Uint8Array;
  support: Int32Array;
  prevSupport: Int32Array;
  restT: Float64Array;
  airT: Float64Array;
  flightX: Float64Array;
  flightZ: Float64Array;
  fromBelt: Uint8Array;
  queue: number[];
  queueHead: number;
  paddleAngle: Float64Array;
  paddleOmega: Float64Array;
  paddleOpen: Uint8Array;
  paddleTimer: Float64Array;
  dockTimer: Float64Array;
  incidents: Incident[];
  events: TickerEvent[];
  eventId: number;
  stats: Stats;
  /** Earthquake camera shake, for the renderer. */
  shakeX: number;
  shakeZ: number;
  // Scratch for the spatial hash.
  cellStart: Int32Array;
  cellCount: Int32Array;
  sorted: Int32Array;
  cellOf: Int32Array;
}

export interface WorldOptions {
  capacity?: number;
  target?: number;
  chaos?: number;
  /** Put a share of the parcels straight onto the main loop so the hall is busy from the first frame. */
  prefill?: boolean;
}

/** Creates a world. All randomness comes from `rng`. */
export function createWorld(rng: Rng, options: WorldOptions = {}): World {
  const capacity = Math.max(1, Math.min(MAX_PARCELS, Math.floor(options.capacity ?? MAX_PARCELS)));
  const plant = buildPlant();
  const f = () => new Float64Array(capacity);
  const w: World = {
    rng,
    plant,
    capacity,
    target: 0,
    chaos: clamp01(options.chaos ?? 0.4),
    t: 0,
    steps: 0,
    px: f(),
    py: f(),
    pz: f(),
    vx: f(),
    vy: f(),
    vz: f(),
    hx: f(),
    hy: f(),
    hz: f(),
    invMass: f(),
    rx: f(),
    ry: f(),
    rz: f(),
    wx: f(),
    wy: f(),
    wz: f(),
    color: new Uint8Array(capacity),
    state: new Uint8Array(capacity),
    support: new Int32Array(capacity).fill(NONE),
    prevSupport: new Int32Array(capacity).fill(NONE),
    restT: f(),
    airT: f(),
    flightX: f(),
    flightZ: f(),
    fromBelt: new Uint8Array(capacity),
    queue: [],
    queueHead: 0,
    paddleAngle: new Float64Array(plant.paddles.length),
    paddleOmega: new Float64Array(plant.paddles.length),
    paddleOpen: new Uint8Array(plant.paddles.length),
    paddleTimer: new Float64Array(plant.paddles.length),
    dockTimer: new Float64Array(plant.docks.length),
    incidents: [],
    events: [],
    eventId: 0,
    stats: { airborne: 0, flungOff: 0, longestFlight: 0, incidents: 0, recycled: 0, active: 0 },
    shakeX: 0,
    shakeZ: 0,
    cellStart: new Int32Array(HASH_SIZE + 1),
    cellCount: new Int32Array(HASH_SIZE),
    sorted: new Int32Array(capacity),
    cellOf: new Int32Array(capacity),
  };
  for (let i = 0; i < capacity; i++) {
    // Mixed sizes: mostly cartons, some flat mailers, a few long tubes.
    const r = rng();
    let hx: number, hy: number, hz: number;
    if (r < 0.15) {
      hx = 0.25 + rng() * 0.2;
      hy = 0.06 + rng() * 0.05;
      hz = 0.18 + rng() * 0.15;
    } else if (r < 0.22) {
      hx = 0.45 + rng() * 0.1;
      hy = 0.1 + rng() * 0.05;
      hz = 0.1 + rng() * 0.05;
    } else {
      hx = 0.18 + rng() * 0.32;
      hy = 0.14 + rng() * 0.26;
      hz = 0.18 + rng() * 0.28;
    }
    w.hx[i] = hx;
    w.hy[i] = hy;
    w.hz[i] = hz;
    w.invMass[i] = 1 / (8 * hx * hy * hz * 150 + 0.6);
    w.color[i] = Math.floor(rng() * PARCEL_COLORS.length) % PARCEL_COLORS.length;
    w.py[i] = -100;
  }
  for (let p = 0; p < plant.paddles.length; p++) w.paddleTimer[p] = 0.5 + rng() * 3;
  for (let d = 0; d < plant.docks.length; d++) w.dockTimer[d] = rng() * 0.5;
  setTarget(w, options.target ?? 400);
  if (options.prefill ?? true) prefill(w);
  return w;
}

const clamp01 = (x: number) => (Number.isFinite(x) ? Math.max(0, Math.min(1, x)) : 0);

/** Sets how many parcels take part (the rest are switched off). */
export function setTarget(w: World, n: number): void {
  const target = Math.max(0, Math.min(w.capacity, Math.floor(Number.isFinite(n) ? n : 0)));
  w.target = target;
  for (let i = 0; i < w.capacity; i++) {
    if (i < target && w.state[i] === OFF) {
      w.state[i] = QUEUED;
      w.queue.push(i);
    } else if (i >= target && w.state[i] !== OFF) {
      w.state[i] = OFF;
      w.py[i] = -100;
      w.vx[i] = w.vy[i] = w.vz[i] = 0;
    }
  }
}

export function setChaos(w: World, chaos: number): void {
  w.chaos = clamp01(chaos);
}

function popQueue(w: World): number {
  while (w.queueHead < w.queue.length) {
    const i = w.queue[w.queueHead++] as number;
    if (w.state[i] === QUEUED) {
      compactQueue(w);
      return i;
    }
  }
  compactQueue(w);
  return -1;
}
function compactQueue(w: World) {
  if (w.queueHead > 2048 || (w.queueHead > 0 && w.queueHead === w.queue.length)) {
    w.queue.splice(0, w.queueHead);
    w.queueHead = 0;
  }
}

/** Puts parcel i, switched on, at a point with a velocity (used by docks, the cannon and tests). */
export function placeParcel(w: World, i: number, x: number, y: number, z: number, vx = 0, vy = 0, vz = 0): void {
  if (i < 0 || i >= w.capacity) return;
  w.state[i] = ACTIVE;
  w.px[i] = x;
  w.py[i] = y;
  w.pz[i] = z;
  w.vx[i] = vx;
  w.vy[i] = vy;
  w.vz[i] = vz;
  w.rx[i] = w.rz[i] = 0;
  w.ry[i] = w.rng() < 0.5 ? 0 : Math.PI;
  w.wx[i] = w.wy[i] = w.wz[i] = 0;
  w.support[i] = w.prevSupport[i] = NONE;
  w.restT[i] = 0;
  w.airT[i] = 0;
  w.flightX[i] = x;
  w.flightZ[i] = z;
  w.fromBelt[i] = 0;
}

/** Sends parcel i back to the dock queue. */
export function recycle(w: World, i: number): void {
  if (w.state[i] !== ACTIVE) return;
  w.state[i] = QUEUED;
  w.queue.push(i);
  w.px[i] = 0;
  w.py[i] = -100;
  w.pz[i] = 0;
  w.vx[i] = w.vy[i] = w.vz[i] = 0;
  w.wx[i] = w.wy[i] = w.wz[i] = 0;
  w.support[i] = w.prevSupport[i] = NONE;
  w.stats.recycled++;
}

function prefill(w: World) {
  const loop = w.plant.belts.filter((b) => !b.feeder);
  const n = Math.min(Math.floor(w.target * 0.45), 260);
  for (let k = 0; k < n; k++) {
    const i = popQueue(w);
    if (i < 0) break;
    const b = loop[Math.floor(w.rng() * loop.length) % loop.length] as Belt;
    const along = (w.rng() - 0.5) * 2 * 0.9;
    const across = (w.rng() - 0.5) * 2 * 0.45;
    const x = b.cx + (b.dx !== 0 ? along * b.hx : across * b.hx);
    const z = b.cz + (b.dz !== 0 ? along * b.hz : across * b.hz);
    placeParcel(w, i, x, BELT_TOP + (w.hy[i] as number) + 0.02 + w.rng() * 1.5, z, b.dx * b.speed, 0, b.dz * b.speed);
  }
}

function emit(w: World, text: string, tone: TickerEvent['tone']) {
  w.events.push({ id: ++w.eventId, t: w.t, text, tone });
  if (w.events.length > 200) w.events.splice(0, w.events.length - 200);
}

/** Adds a line to the ticker (for the buttons that are not incidents). */
export function announce(w: World, text: string, tone: TickerEvent['tone'] = 'user'): void {
  emit(w, text, tone);
}

/** Takes the ticker events produced since the last call. */
export function drainEvents(w: World): TickerEvent[] {
  return w.events.splice(0, w.events.length);
}

const isActive = (w: World, kind: IncidentKind) => w.incidents.some((x) => x.kind === kind);
const mainLoop = (w: World) => w.plant.belts.map((b, i) => (b.feeder ? -1 : i)).filter((i) => i >= 0);

/**
 * Fires an incident. `target` picks a belt, paddle or dock (-1: every belt, for "reverse"; otherwise random).
 * Returns false only when that incident cannot run right now (one robot, one jam gate at a time).
 */
export function fireIncident(w: World, kind: IncidentKind, target?: number, tone: TickerEvent['tone'] = 'incident'): boolean {
  const { plant, rng } = w;
  const loop = mainLoop(w);
  const choose = (n: number) => Math.floor(rng() * n) % Math.max(1, n);
  let t = target ?? -2;
  let what = '';
  let a = 0,
    b = 0;
  const seconds = INCIDENT_SECONDS[kind];
  switch (kind) {
    case 'reverse':
    case 'turbo':
    case 'sneeze':
      if (t === -2) t = choose(plant.belts.length);
      what = t === -1 ? 'all' : (plant.belts[t]?.name ?? '?');
      break;
    case 'jam':
    case 'robot': {
      if (isActive(w, kind)) return false;
      if (t < 0) t = loop[choose(loop.length)] as number;
      what = plant.belts[t]?.name ?? '?';
      a = 0.25 + rng() * 0.5;
      break;
    }
    case 'spasm':
      if (t < 0) t = choose(plant.paddles.length);
      what = plant.paddles[t]?.name ?? '?';
      a = rng() * Math.PI * 2;
      break;
    case 'cannon':
      if (t < 0) t = choose(plant.docks.length);
      what = plant.docks[t]?.name ?? '?';
      break;
    case 'wind':
      a = rng() * Math.PI * 2;
      t = -1;
      break;
    case 'magnet':
      a = (rng() - 0.5) * 50;
      b = (rng() - 0.5) * 30;
      t = -1;
      break;
    default:
      t = -1;
  }
  const end = w.t + seconds * (kind === 'reverse' && t === -1 ? 1.5 : 1);
  w.stats.incidents++;
  emit(w, incidentLine(kind, what, rng), tone);
  if (kind === 'sneeze') {
    sneeze(w, t);
    return true;
  }
  if (kind === 'trampoline')
    for (let i = 0; i < w.capacity; i++)
      if (w.state[i] === ACTIVE && w.support[i] === FLOOR) w.vy[i] = (w.vy[i] as number) + 4 + rng() * 3;
  w.incidents.push({ kind, target: t, start: w.t, end, a, b });
  return true;
}

/** Ends every incident at once (the "Calm down" button resets the world; this is its gentler core). */
export function calm(w: World): void {
  w.incidents.length = 0;
  w.plant.solids[w.plant.robot]!.active = false;
  w.plant.solids[w.plant.jam]!.active = false;
}

/** Changes parcel i's velocity by (dx, dy, dz) and sets it spinning. */
export function fling(w: World, i: number, dx: number, dy: number, dz: number): void {
  if (i < 0 || i >= w.capacity || w.state[i] !== ACTIVE) return;
  w.vx[i] = (w.vx[i] as number) + dx;
  w.vy[i] = (w.vy[i] as number) + dy;
  w.vz[i] = (w.vz[i] as number) + dz;
  spin(w, i, 6 + Math.hypot(dx, dy, dz) * 0.5);
  clampSpeed(w, i);
}

/** A radial blast: every parcel within `radius` of the point is pushed away from it, and up. */
export function blast(w: World, x: number, y: number, z: number, radius: number, strength: number): number {
  let hit = 0;
  for (let i = 0; i < w.capacity; i++) {
    if (w.state[i] !== ACTIVE) continue;
    const dx = (w.px[i] as number) - x,
      dy = (w.py[i] as number) - y,
      dz = (w.pz[i] as number) - z;
    const d = Math.hypot(dx, dy, dz);
    if (d > radius) continue;
    const k = strength * (1 - d / radius) + 1;
    const inv = d > 1e-6 ? 1 / d : 0;
    fling(w, i, dx * inv * k, Math.max(0.35, dy * inv + 0.6) * k, dz * inv * k);
    hit++;
  }
  return hit;
}

function spin(w: World, i: number, amount: number) {
  const r = w.rng;
  w.wx[i] = (w.wx[i] as number) + (r() - 0.5) * amount;
  w.wy[i] = (w.wy[i] as number) + (r() - 0.5) * amount;
  w.wz[i] = (w.wz[i] as number) + (r() - 0.5) * amount;
}

function clampSpeed(w: World, i: number) {
  const vx = w.vx[i] as number,
    vy = w.vy[i] as number,
    vz = w.vz[i] as number;
  const s2 = vx * vx + vy * vy + vz * vz;
  if (s2 > MAX_SPEED * MAX_SPEED) {
    const k = MAX_SPEED / Math.sqrt(s2);
    w.vx[i] = vx * k;
    w.vy[i] = vy * k;
    w.vz[i] = vz * k;
  }
}

function sneeze(w: World, belt: number) {
  for (let i = 0; i < w.capacity; i++) {
    if (w.state[i] !== ACTIVE) continue;
    const onIt = belt === -1 ? overBelt(w, i) >= 0 : overBelt(w, i) === belt;
    if (!onIt || (w.py[i] as number) > BELT_TOP + 2.5) continue;
    fling(w, i, (w.rng() - 0.5) * 4, 6 + w.rng() * 5, (w.rng() - 0.5) * 4);
  }
}

/** The belt whose strip lies under parcel i's centre, or -1. */
function overBelt(w: World, i: number): number {
  const x = w.px[i] as number,
    z = w.pz[i] as number;
  const belts = w.plant.belts;
  for (let b = 0; b < belts.length; b++) {
    const s = belts[b] as Belt;
    if (Math.abs(x - s.cx) <= s.hx && Math.abs(z - s.cz) <= s.hz) return b;
  }
  return -1;
}

/** A belt's current surface speed factor: reversed, at 5x, or normal. */
export function beltFactor(w: World, belt: number): number {
  let f = 1;
  for (const x of w.incidents) {
    if (x.kind === 'reverse' && (x.target === -1 || x.target === belt)) f = -f;
    else if (x.kind === 'turbo' && x.target === belt) f *= 5;
  }
  return f;
}

/** Paddle p's current angle and angular velocity, in the floor plane. */
export function paddlePose(w: World, p: number): { angle: number; omega: number } {
  const paddle = w.plant.paddles[p]!;
  return { angle: paddle.base + paddle.side * (w.paddleAngle[p] as number), omega: paddle.side * (w.paddleOmega[p] as number) };
}

function updateIncidents(w: World, dt: number) {
  // Random incidents: at full chaos about one every two seconds.
  if (w.chaos > 0 && w.rng() < w.chaos * 0.5 * dt) {
    for (let tries = 0; tries < 4; tries++) {
      const kind = INCIDENT_KINDS[Math.floor(w.rng() * INCIDENT_KINDS.length) % INCIDENT_KINDS.length] as IncidentKind;
      if (fireIncident(w, kind)) break;
    }
  }
  const { plant } = w;
  const robot = plant.solids[plant.robot] as Solid,
    jam = plant.solids[plant.jam] as Solid;
  robot.active = false;
  jam.active = false;
  robot.vx = robot.vy = robot.vz = 0;
  w.shakeX = w.shakeZ = 0;
  for (let k = w.incidents.length - 1; k >= 0; k--) {
    const x = w.incidents[k] as Incident;
    if (w.t >= x.end) {
      w.incidents.splice(k, 1);
      if (x.kind === 'jam') burstJam(w, x);
      continue;
    }
    const belt = plant.belts[x.target];
    if (x.kind === 'robot' && belt) {
      // The robot drives against the flow from one end of the belt to the other.
      const u = (w.t - x.start) / (x.end - x.start);
      const len = (belt.dx !== 0 ? belt.hx : belt.hz) * 2;
      const s = (0.5 - u) * len; // signed distance along the flow from the centre
      const cx = belt.cx + belt.dx * s,
        cz = belt.cz + belt.dz * s;
      const speed = len / (x.end - x.start);
      const halfAlong = 0.45,
        halfAcross = (belt.dx !== 0 ? belt.hz : belt.hx) + 0.25;
      const hx = belt.dx !== 0 ? halfAlong : halfAcross,
        hz = belt.dx !== 0 ? halfAcross : halfAlong;
      Object.assign(robot, { active: true, minX: cx - hx, maxX: cx + hx, minZ: cz - hz, maxZ: cz + hz, vx: -belt.dx * speed, vz: -belt.dz * speed, belt: x.target });
    } else if (x.kind === 'jam' && belt) {
      const len = (belt.dx !== 0 ? belt.hx : belt.hz) * 2;
      const s = (x.a - 0.5) * len;
      const cx = belt.cx + belt.dx * s,
        cz = belt.cz + belt.dz * s;
      const halfAlong = 0.15,
        halfAcross = (belt.dx !== 0 ? belt.hz : belt.hx) + 0.1;
      const hx = belt.dx !== 0 ? halfAlong : halfAcross,
        hz = belt.dx !== 0 ? halfAcross : halfAlong;
      Object.assign(jam, { active: true, minX: cx - hx, maxX: cx + hx, minZ: cz - hz, maxZ: cz + hz, belt: x.target });
    } else if (x.kind === 'earthquake') {
      const amp = 1 - (w.t - x.start) / (x.end - x.start);
      w.shakeX += amp * 0.35 * Math.sin(w.t * 41);
      w.shakeZ += amp * 0.35 * Math.sin(w.t * 37 + 1.7);
    }
  }
}

function burstJam(w: World, x: Incident) {
  const belt = w.plant.belts[x.target];
  if (!belt) return;
  emit(w, jamBurstLine(belt.name), 'resolved');
  const len = (belt.dx !== 0 ? belt.hx : belt.hz) * 2;
  const s = (x.a - 0.5) * len;
  const gx = belt.cx + belt.dx * s,
    gz = belt.cz + belt.dz * s;
  for (let i = 0; i < w.capacity; i++) {
    if (w.state[i] !== ACTIVE) continue;
    const dx = (w.px[i] as number) - gx,
      dz = (w.pz[i] as number) - gz;
    const along = dx * belt.dx + dz * belt.dz;
    const across = dx * belt.ox + dz * belt.oz;
    if (along > 0.5 || along < -9 || Math.abs(across) > 2.5) continue;
    fling(w, i, belt.dx * (7 + w.rng() * 6) + belt.ox * (w.rng() - 0.3) * 6, 5 + w.rng() * 6, belt.dz * (7 + w.rng() * 6) + belt.oz * (w.rng() - 0.3) * 6);
  }
}

function updatePaddles(w: World, dt: number) {
  const { paddles } = w.plant;
  for (let p = 0; p < paddles.length; p++) {
    const paddle = paddles[p]!;
    const before = w.paddleAngle[p] as number;
    const spasm = w.incidents.find((x) => x.kind === 'spasm' && x.target === p);
    let next: number;
    if (spasm) {
      const age = w.t - spasm.start;
      next = 0.7 + 1.15 * Math.sin(age * 17 + spasm.a) * Math.cos(age * 3.1);
    } else {
      w.paddleTimer[p] = (w.paddleTimer[p] as number) - dt;
      if ((w.paddleTimer[p] as number) <= 0) {
        const open = w.paddleOpen[p] ? 0 : 1;
        w.paddleOpen[p] = open;
        w.paddleTimer[p] = open ? 0.9 + w.rng() * 0.9 : 1.2 + w.rng() * 3;
      }
      const goal = w.paddleOpen[p] ? paddle.open : 0;
      const maxStep = 3.5 * dt;
      next = before + Math.max(-maxStep, Math.min(maxStep, goal - before));
    }
    w.paddleAngle[p] = next;
    w.paddleOmega[p] = (next - before) / dt;
  }
}

function releaseFromDocks(w: World, dt: number) {
  const { docks } = w.plant;
  for (let d = 0; d < docks.length; d++) {
    const dock = docks[d]!;
    const cannon = w.incidents.some((x) => x.kind === 'cannon' && x.target === d);
    w.dockTimer[d] = (w.dockTimer[d] as number) - dt;
    if ((w.dockTimer[d] as number) > 0) continue;
    if (cannon) {
      w.dockTimer[d] = 0.07;
      let i = popQueue(w);
      if (i < 0) {
        // Out of queued parcels: borrow one from somewhere in the hall.
        for (let tries = 0; tries < 12 && i < 0; tries++) {
          const j = Math.floor(w.rng() * w.target) % Math.max(1, w.target);
          if (w.state[j] === ACTIVE) i = j;
        }
        if (i < 0) continue;
      }
      const r = w.rng;
      placeParcel(w, i, dock.x - dock.dx * 1.5, 2.6, dock.z, dock.dx * (17 + r() * 9) + (r() - 0.5) * 3, 8 + r() * 7, dock.dz * (17 + r() * 9) + (r() - 0.5) * 9);
      spin(w, i, 14);
      continue;
    }
    w.dockTimer[d] = 0.7 + w.rng() * 0.6;
    // Bigger bursts while many parcels are waiting, so a raised parcel count fills the hall quickly.
    const waiting = w.queue.length - w.queueHead;
    const burst = 4 + Math.floor(w.rng() * 5) + Math.min(12, Math.floor(waiting / 60));
    for (let k = 0; k < burst; k++) {
      const i = popQueue(w);
      if (i < 0) break;
      const r = w.rng;
      const col = k % 3,
        row = Math.floor(k / 3);
      placeParcel(w, i, dock.x + dock.dx * (col * 1.2 + r() * 0.3), 1.8 + row * 0.8, dock.z + (r() - 0.5) * 1.1, dock.dx * 1.5, 0, (r() - 0.5) * 0.5);
      spin(w, i, 3);
    }
  }
}

function applyForces(w: World, dt: number) {
  let gravity = GRAVITY;
  let windX = 0,
    windZ = 0,
    quake = 0;
  let magnet: Incident | null = null;
  for (const x of w.incidents) {
    if (x.kind === 'lowGravity') gravity = GRAVITY * 0.15;
    else if (x.kind === 'wind') {
      windX += Math.cos(x.a) * 7;
      windZ += Math.sin(x.a) * 7;
    } else if (x.kind === 'earthquake') quake = Math.max(quake, 1 - (w.t - x.start) / (x.end - x.start));
    else if (x.kind === 'magnet') magnet = x;
  }
  const r = w.rng;
  for (let i = 0; i < w.capacity; i++) {
    if (w.state[i] !== ACTIVE) continue;
    const grounded = w.support[i] !== NONE;
    let vx = w.vx[i] as number,
      vy = (w.vy[i] as number) - gravity * dt,
      vz = w.vz[i] as number;
    if (windX || windZ) {
      const k = grounded ? 0.6 : 1;
      vx += windX * k * dt;
      vz += windZ * k * dt;
    }
    if (quake > 0 && grounded) {
      vx += (r() - 0.5) * 7 * quake * dt * 30;
      vz += (r() - 0.5) * 7 * quake * dt * 30;
      if (r() < 0.05 * quake) {
        vy += 2 + r() * 4;
        spin(w, i, 8);
      }
    }
    if (magnet) {
      const dx = magnet.a - (w.px[i] as number),
        dy = 7 - (w.py[i] as number),
        dz = magnet.b - (w.pz[i] as number);
      const d = Math.hypot(dx, dy, dz);
      if (d < 30 && d > 0.5) {
        const k = (gravity + 14 * (1 - d / 30)) * dt / d;
        vx += dx * k;
        vy += dy * k + gravity * dt * 0.6;
        vz += dz * k;
      }
    }
    w.vx[i] = vx;
    w.vy[i] = vy;
    w.vz[i] = vz;
    clampSpeed(w, i);
    w.px[i] = (w.px[i] as number) + (w.vx[i] as number) * dt;
    w.py[i] = (w.py[i] as number) + (w.vy[i] as number) * dt;
    w.pz[i] = (w.pz[i] as number) + (w.vz[i] as number) * dt;
    w.rx[i] = wrapAngle((w.rx[i] as number) + (w.wx[i] as number) * dt);
    w.ry[i] = wrapAngle((w.ry[i] as number) + (w.wy[i] as number) * dt);
    w.rz[i] = wrapAngle((w.rz[i] as number) + (w.wz[i] as number) * dt);
    w.prevSupport[i] = w.support[i] as number;
    w.support[i] = NONE;
  }
}

const TAU = Math.PI * 2;
const wrapAngle = (a: number) => (a > Math.PI ? a - TAU : a < -Math.PI ? a + TAU : a);

function trampolining(w: World) {
  return w.incidents.some((x) => x.kind === 'trampoline');
}

function solveSolids(w: World) {
  const solids = w.plant.solids;
  const r = w.rng;
  for (let i = 0; i < w.capacity; i++) {
    if (w.state[i] !== ACTIVE) continue;
    const hx = w.hx[i] as number,
      hy = w.hy[i] as number,
      hz = w.hz[i] as number;
    for (let s = 0; s < solids.length; s++) {
      const sd = solids[s] as Solid;
      if (!sd.active) continue;
      const px = w.px[i] as number,
        py = w.py[i] as number,
        pz = w.pz[i] as number;
      if (px + hx <= sd.minX || px - hx >= sd.maxX || pz + hz <= sd.minZ || pz - hz >= sd.maxZ || py + hy <= sd.minY || py - hy >= sd.maxY) continue;
      let nx = 0,
        ny = 0,
        nz = 0,
        pen: number;
      const bottom = py - hy;
      if (py > sd.maxY && bottom >= sd.maxY - 0.15) {
        ny = 1;
        pen = sd.maxY - bottom;
      } else {
        // Smallest way out through a side (or the top, or the bottom of a raised solid).
        pen = px + hx - sd.minX;
        nx = -1;
        const options: [number, number, number, number][] = [
          [sd.maxX - (px - hx), 1, 0, 0],
          [pz + hz - sd.minZ, 0, 0, -1],
          [sd.maxZ - (pz - hz), 0, 0, 1],
          [sd.maxY - bottom, 0, 1, 0],
        ];
        if (sd.minY > 0.01) options.push([py + hy - sd.minY, 0, -1, 0]);
        for (const [p, ox, oy, oz] of options)
          if (p < pen) {
            pen = p;
            nx = ox;
            ny = oy;
            nz = oz;
          }
      }
      pen = Math.min(pen, 0.6);
      w.px[i] = px + nx * pen;
      w.py[i] = py + ny * pen;
      w.pz[i] = pz + nz * pen;
      const rvx = (w.vx[i] as number) - sd.vx,
        rvy = (w.vy[i] as number) - sd.vy,
        rvz = (w.vz[i] as number) - sd.vz;
      const vn = rvx * nx + rvy * ny + rvz * nz;
      if (vn < 0) {
        const e = vn < -2.5 ? 0.3 : 0;
        w.vx[i] = (w.vx[i] as number) - (1 + e) * vn * nx;
        w.vy[i] = (w.vy[i] as number) - (1 + e) * vn * ny;
        w.vz[i] = (w.vz[i] as number) - (1 + e) * vn * nz;
        if (vn < -4) spin(w, i, -vn * 1.2);
        if (ny === 0) {
          // Side contact: a little friction along the wall.
          const k = 0.08;
          if (nx === 0) w.vx[i] = (w.vx[i] as number) * (1 - k);
          else w.vz[i] = (w.vz[i] as number) * (1 - k);
        }
      }
      if (ny > 0) w.support[i] = s;
      if (sd.kind === 'robot') {
        // The maintenance robot shoves parcels off the side of the belt.
        const belt = w.plant.belts[sd.belt];
        if (belt) {
          const lateral = (w.vx[i] as number) * belt.ox + (w.vz[i] as number) * belt.oz;
          if (lateral < 5) {
            w.vx[i] = (w.vx[i] as number) + belt.ox * 3;
            w.vz[i] = (w.vz[i] as number) + belt.oz * 3;
            w.vy[i] = Math.max(w.vy[i] as number, 2 + r() * 2);
            spin(w, i, 4);
          }
        }
      }
    }
  }
}

function solvePaddles(w: World) {
  const { paddles } = w.plant;
  for (let p = 0; p < paddles.length; p++) {
    const paddle = paddles[p]!;
    const { angle, omega } = paddlePose(w, p);
    const ux = Math.cos(angle),
      uz = Math.sin(angle);
    for (let i = 0; i < w.capacity; i++) {
      if (w.state[i] !== ACTIVE) continue;
      const py = w.py[i] as number,
        hy = w.hy[i] as number;
      if (py + hy < paddle.y0 || py - hy > paddle.y1) continue;
      const rx = (w.px[i] as number) - paddle.px,
        rz = (w.pz[i] as number) - paddle.pz;
      if (rx * rx + rz * rz > (paddle.length + 1) * (paddle.length + 1)) continue;
      const along = Math.max(0, Math.min(paddle.length, rx * ux + rz * uz));
      const cx = ux * along,
        cz = uz * along;
      let dx = rx - cx,
        dz = rz - cz;
      let d = Math.hypot(dx, dz);
      const radius = ((w.hx[i] as number) + (w.hz[i] as number)) * 0.5 + paddle.thickness * 0.5;
      if (d >= radius) continue;
      if (d < 1e-6) {
        dx = -uz;
        dz = ux;
        d = 1;
      }
      const nx = dx / d,
        nz = dz / d;
      const pen = Math.min(radius - d, 0.5);
      w.px[i] = (w.px[i] as number) + nx * pen;
      w.pz[i] = (w.pz[i] as number) + nz * pen;
      // Velocity of the paddle at the contact point: omega x r in the floor plane.
      const pvx = -omega * cz,
        pvz = omega * cx;
      const vn = ((w.vx[i] as number) - pvx) * nx + ((w.vz[i] as number) - pvz) * nz;
      if (vn < 0) {
        const e = Math.abs(omega) > 6 ? 0.6 : 0.05;
        w.vx[i] = (w.vx[i] as number) - (1 + e) * vn * nx;
        w.vz[i] = (w.vz[i] as number) - (1 + e) * vn * nz;
        if (vn < -5) {
          // A hard bat lofts the parcel.
          w.vy[i] = (w.vy[i] as number) + Math.min(14, -vn * 0.45);
          spin(w, i, -vn);
        }
        clampSpeed(w, i);
      }
    }
  }
}

function hashKey(ix: number, iy: number, iz: number): number {
  return (Math.imul(ix, 73856093) ^ Math.imul(iy, 19349663) ^ Math.imul(iz, 83492791)) & HASH_MASK;
}

function buildHash(w: World) {
  const { cellCount, cellStart, sorted, cellOf } = w;
  cellCount.fill(0);
  for (let i = 0; i < w.capacity; i++) {
    if (w.state[i] !== ACTIVE) {
      cellOf[i] = -1;
      continue;
    }
    const key = hashKey(Math.floor((w.px[i] as number) / CELL), Math.floor((w.py[i] as number) / CELL), Math.floor((w.pz[i] as number) / CELL));
    cellOf[i] = key;
    cellCount[key] = (cellCount[key] as number) + 1;
  }
  let sum = 0;
  for (let k = 0; k < HASH_SIZE; k++) {
    cellStart[k] = sum;
    sum += cellCount[k] as number;
  }
  cellStart[HASH_SIZE] = sum;
  cellCount.fill(0);
  for (let i = 0; i < w.capacity; i++) {
    const key = cellOf[i] as number;
    if (key < 0) continue;
    sorted[(cellStart[key] as number) + (cellCount[key] as number)] = i;
    cellCount[key] = (cellCount[key] as number) + 1;
  }
}

const visited = new Int32Array(27);

function solvePairs(w: World) {
  const { cellStart, cellCount, sorted } = w;
  const { px, py, pz, vx, vy, vz, hx, hy, hz, invMass } = w;
  for (let i = 0; i < w.capacity; i++) {
    if (w.state[i] !== ACTIVE) continue;
    const cx = Math.floor((px[i] as number) / CELL),
      cy = Math.floor((py[i] as number) / CELL),
      cz = Math.floor((pz[i] as number) / CELL);
    let nVisited = 0;
    for (let ox = -1; ox <= 1; ox++)
      for (let oy = -1; oy <= 1; oy++)
        for (let oz = -1; oz <= 1; oz++) {
          const key = hashKey(cx + ox, cy + oy, cz + oz);
          let seen = false;
          for (let v = 0; v < nVisited; v++)
            if (visited[v] === key) {
              seen = true;
              break;
            }
          if (seen) continue;
          visited[nVisited++] = key;
          const start = cellStart[key] as number,
            end = start + (cellCount[key] as number);
          for (let s = start; s < end; s++) {
            const j = sorted[s] as number;
            if (j <= i || w.state[j] !== ACTIVE) continue;
            const dx = (px[j] as number) - (px[i] as number),
              dy = (py[j] as number) - (py[i] as number),
              dz = (pz[j] as number) - (pz[i] as number);
            const ovx = (hx[i] as number) + (hx[j] as number) - Math.abs(dx);
            if (ovx <= 0) continue;
            const ovy = (hy[i] as number) + (hy[j] as number) - Math.abs(dy);
            if (ovy <= 0) continue;
            const ovz = (hz[i] as number) + (hz[j] as number) - Math.abs(dz);
            if (ovz <= 0) continue;
            let nx = 0,
              ny = 0,
              nz = 0,
              pen: number;
            // A slight preference for resting one on another keeps stacks calm.
            if (ovy * 0.8 <= ovx && ovy * 0.8 <= ovz) {
              ny = dy >= 0 ? 1 : -1;
              pen = ovy;
            } else if (ovx <= ovz) {
              nx = dx >= 0 ? 1 : -1;
              pen = ovx;
            } else {
              nz = dz >= 0 ? 1 : -1;
              pen = ovz;
            }
            pen = Math.min(pen, 0.4);
            const mi = invMass[i] as number,
              mj = invMass[j] as number;
            const total = mi + mj;
            const wi = mi / total,
              wj = mj / total;
            px[i] = (px[i] as number) - nx * pen * wi;
            py[i] = (py[i] as number) - ny * pen * wi;
            pz[i] = (pz[i] as number) - nz * pen * wi;
            px[j] = (px[j] as number) + nx * pen * wj;
            py[j] = (py[j] as number) + ny * pen * wj;
            pz[j] = (pz[j] as number) + nz * pen * wj;
            const rvx = (vx[j] as number) - (vx[i] as number),
              rvy = (vy[j] as number) - (vy[i] as number),
              rvz = (vz[j] as number) - (vz[i] as number);
            const vn = rvx * nx + rvy * ny + rvz * nz;
            if (vn < 0) {
              const e = vn < -3 ? 0.25 : 0;
              const jn = (-(1 + e) * vn) / total;
              vx[i] = (vx[i] as number) - nx * jn * mi;
              vy[i] = (vy[i] as number) - ny * jn * mi;
              vz[i] = (vz[i] as number) - nz * jn * mi;
              vx[j] = (vx[j] as number) + nx * jn * mj;
              vy[j] = (vy[j] as number) + ny * jn * mj;
              vz[j] = (vz[j] as number) + nz * jn * mj;
              if (vn < -5) {
                spin(w, i, -vn * 0.6);
                spin(w, j, -vn * 0.6);
              }
            }
            // Friction: pull the tangential velocities towards each other (strong when stacked).
            const f = ny !== 0 ? 0.25 : 0.05;
            const tvx = nx === 0 ? rvx : 0,
              tvy = ny === 0 ? rvy * 0.3 : 0,
              tvz = nz === 0 ? rvz : 0;
            vx[i] = (vx[i] as number) + tvx * f * wi;
            vy[i] = (vy[i] as number) + tvy * f * wi;
            vz[i] = (vz[i] as number) + tvz * f * wi;
            vx[j] = (vx[j] as number) - tvx * f * wj;
            vy[j] = (vy[j] as number) - tvy * f * wj;
            vz[j] = (vz[j] as number) - tvz * f * wj;
            if (ny > 0) {
              if (w.support[j] === NONE) w.support[j] = PARCEL;
            } else if (ny < 0 && w.support[i] === NONE) w.support[i] = PARCEL;
          }
        }
  }
}

function solveFloor(w: World) {
  const bouncy = trampolining(w);
  for (let i = 0; i < w.capacity; i++) {
    if (w.state[i] !== ACTIVE) continue;
    const hy = w.hy[i] as number;
    if ((w.py[i] as number) - hy >= HALL.floorY) continue;
    w.py[i] = HALL.floorY + hy;
    const vy = w.vy[i] as number;
    if (vy < 0) {
      const e = bouncy ? (vy < -0.8 ? 0.92 : 0) : vy < -2.5 ? 0.3 : 0;
      w.vy[i] = -vy * e;
      if (vy < -4) spin(w, i, -vy * 1.2);
    }
    w.support[i] = FLOOR;
  }
}

/** After contacts: belts drag what rests on them, friction, settling, flights, recycling. */
function afterContacts(w: World, dt: number) {
  const { plant } = w;
  const factors = plant.belts.map((_, b) => beltFactor(w, b));
  const bouncy = trampolining(w);
  const drag = Math.min(1, 12 * dt);
  const settle = Math.min(1, 10 * dt);
  let airborne = 0,
    active = 0;
  for (let i = 0; i < w.capacity; i++) {
    if (w.state[i] !== ACTIVE) continue;
    active++;
    const s = w.support[i] as number;
    const solid = s >= 0 ? plant.solids[s] : undefined;
    if (solid && solid.kind === 'belt') {
      const belt = plant.belts[solid.belt] as Belt;
      const speed = belt.speed * (factors[solid.belt] as number);
      w.vx[i] = (w.vx[i] as number) + (belt.dx * speed - (w.vx[i] as number)) * drag;
      w.vz[i] = (w.vz[i] as number) + (belt.dz * speed - (w.vz[i] as number)) * drag;
    } else if (s !== NONE && s !== PARCEL) {
      const k = Math.max(0, 1 - (bouncy ? 0.5 : 6) * dt);
      w.vx[i] = (w.vx[i] as number) * k;
      w.vz[i] = (w.vz[i] as number) * k;
    }
    // Cosmetic tumbling: spin while flying, settle flat when resting.
    if (s !== NONE) {
      const k = Math.max(0, 1 - 9 * dt);
      w.wx[i] = (w.wx[i] as number) * k;
      w.wy[i] = (w.wy[i] as number) * k;
      w.wz[i] = (w.wz[i] as number) * k;
      for (const arr of [w.rx, w.ry, w.rz]) {
        const a = arr[i] as number;
        arr[i] = a + (Math.round(a / Math.PI) * Math.PI - a) * settle;
      }
    } else {
      const k = 1 - 0.3 * dt;
      w.wx[i] = (w.wx[i] as number) * k;
      w.wy[i] = (w.wy[i] as number) * k;
      w.wz[i] = (w.wz[i] as number) * k;
    }
    clampSpeed(w, i);

    // Flights: from leaving a support to landing.
    const prev = w.prevSupport[i] as number;
    if (s === NONE) {
      if (prev !== NONE) {
        w.flightX[i] = w.px[i] as number;
        w.flightZ[i] = w.pz[i] as number;
        const ps = prev >= 0 ? plant.solids[prev] : undefined;
        w.fromBelt[i] = ps && ps.kind === 'belt' ? 1 : 0;
        w.airT[i] = 0;
      }
      w.airT[i] = (w.airT[i] as number) + dt;
      if ((w.py[i] as number) - (w.hy[i] as number) > 0.25) airborne++;
    } else if (prev === NONE && (w.airT[i] as number) > 0.15) {
      const dist = Math.hypot((w.px[i] as number) - (w.flightX[i] as number), (w.pz[i] as number) - (w.flightZ[i] as number));
      if (dist > w.stats.longestFlight) w.stats.longestFlight = dist;
      if (s === FLOOR && w.fromBelt[i] && binAt(plant, w.px[i] as number, w.pz[i] as number) < 0) w.stats.flungOff++;
      w.fromBelt[i] = 0;
      w.airT[i] = 0;
    }

    // Recycling: out of the hall, broken, or resting off the belts for a while.
    const x = w.px[i] as number,
      y = w.py[i] as number,
      z = w.pz[i] as number;
    if (
      !Number.isFinite(x + y + z + (w.vx[i] as number) + (w.vy[i] as number) + (w.vz[i] as number)) ||
      x < HALL.minX ||
      x > HALL.maxX ||
      z < HALL.minZ ||
      z > HALL.maxZ ||
      y < HALL.killY ||
      y > HALL.ceilingY
    ) {
      recycle(w, i);
      continue;
    }
    const v2 = (w.vx[i] as number) ** 2 + (w.vy[i] as number) ** 2 + (w.vz[i] as number) ** 2;
    const onBelt = solid?.kind === 'belt' || (s === PARCEL && overBelt(w, i) >= 0);
    if (s !== NONE && !onBelt && v2 < 0.25) {
      w.restT[i] = (w.restT[i] as number) + dt;
      const limit = binAt(plant, x, z) >= 0 ? 2 : 3.5;
      if ((w.restT[i] as number) > limit) recycle(w, i);
    } else w.restT[i] = 0;
  }
  w.stats.airborne = airborne;
  w.stats.active = active;
}

/** Advances the world by one fixed step. */
export function step(w: World, dt = DT): void {
  updateIncidents(w, dt);
  updatePaddles(w, dt);
  releaseFromDocks(w, dt);
  applyForces(w, dt);
  buildHash(w);
  for (let k = 0; k < ITERATIONS; k++) {
    solveSolids(w);
    solvePaddles(w);
    solvePairs(w);
    solveFloor(w);
  }
  afterContacts(w, dt);
  w.t += dt;
  w.steps++;
}

/** Index of the parcel nearest a point (within `radius`), or -1. */
export function parcelNear(w: World, x: number, y: number, z: number, radius: number): number {
  let best = -1,
    bestD = radius * radius;
  for (let i = 0; i < w.capacity; i++) {
    if (w.state[i] !== ACTIVE) continue;
    const d = ((w.px[i] as number) - x) ** 2 + ((w.py[i] as number) - y) ** 2 + ((w.pz[i] as number) - z) ** 2;
    if (d < bestD) {
      bestD = d;
      best = i;
    }
  }
  return best;
}

export const isParcelActive = (w: World, i: number): boolean => w.state[i] === ACTIVE;
export const isParcelQueued = (w: World, i: number): boolean => w.state[i] === QUEUED;
