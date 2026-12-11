/**
 * Plant state reconstruction from recorded deltas (spec 09 section 6.1, 07 section 5).
 *
 * The viewer NEVER re-simulates rules. `applyTick` only applies what the engine recorded:
 * events (ev), accepted actions (act.ok), refusals (rf), slot advances (mv), node crossings (tx),
 * bin entries (dl), departures (dep), status changes (st) and violations (vio). `verifyKeyframes`
 * hashes the reconstructed state with the canonical JSON of the schema's KeyframeState and compares
 * it with each keyframe's state_hash.
 */
import { canonicalHash, canonicalJson, compareCodePoints } from './canon';
import { checkHeaderBudget, checkLayoutBudget } from './limits';
import type {
  Action,
  Counters,
  Event,
  Id,
  ItemId,
  ItemTuple,
  KeyframeRecord,
  KeyframeState,
  Layout,
  Prio,
  Replay,
  ReplayHeader,
  SegStatus,
  TickRecord,
  Weight,
} from './model';

export interface ItemInfo {
  id: ItemId;
  dest: Id;
  prio: Prio;
  hazmat: boolean;
  weight: Weight;
  due_truck: number;
  arrival: number;
}

export type ItemLoc =
  | { kind: 'seg'; seg: Id; slot: number }
  | { kind: 'queue'; dock: Id }
  | { kind: 'bin'; chute: Id };

export interface DivHealth {
  health: 'OK' | 'STUCK';
  exit: number | null;
}
export interface MergePolicy {
  policy: 'ROUND_ROBIN' | 'PRIORITY';
  order: Id[] | null;
}

/** Mutable reconstructed plant state after tick `t` (t = -1 is the initial state). */
export interface PlantState {
  t: number;
  /** Segment id -> slots; 0 means empty. */
  belts: Map<Id, Float64Array>;
  /** Dock id -> queued items, head first. */
  queues: Map<Id, ItemId[]>;
  /** Chute id -> bin contents in entry order. */
  bins: Map<Id, ItemId[]>;
  items: Map<ItemId, ItemInfo>;
  loc: Map<ItemId, ItemLoc>;
  stopped: Set<Id>;
  merges: Map<Id, Id[]>;
  /** `${item}|${node}` -> exit */
  routes: Map<string, number>;
  tables: Map<Id, Record<string, number>>;
  faultSeg: Map<Id, Id[]>;
  stuck: Map<Id, [Id, number]>;
  faultChute: Map<Id, Id[]>;
  lockout: Map<Id, Id[]>;
  rr: Map<Id, number>;
  /** `${dest}#${index}` -> departs_at, trucks not yet departed. */
  trucks: Map<string, number>;
  announced: Set<Id>;
  counters: Counters;
  // Effective statuses reconstructed from authoritative control/fault state; st is checked against them.
  segStatus: Map<Id, SegStatus>;
  divHealth: Map<Id, DivHealth>;
  chuteStatus: Map<Id, 'OK' | 'BLOCKED'>;
  mergePolicy: Map<Id, MergePolicy>;
}

export interface LayoutIndex {
  nodeById: Map<Id, Layout['nodes'][number]>;
  segById: Map<Id, Layout['segments'][number]>;
  /** Segment id -> consumer node id (segment.to). */
  consumerOf: Map<Id, Id>;
  mergeInputs: Map<Id, Id[]>;
}

export function indexLayout(layout: Layout): LayoutIndex {
  checkLayoutBudget(layout);
  const nodeById = new Map(layout.nodes.map((n) => [n.id, n] as const));
  const segById = new Map(layout.segments.map((s) => [s.id, s] as const));
  const consumerOf = new Map(layout.segments.map((s) => [s.id, s.to] as const));
  const mergeInputs = new Map<Id, Id[]>();
  for (const n of layout.nodes) if (n.kind === 'MERGE') mergeInputs.set(n.id, n.in);
  return { nodeById, segById, consumerOf, mergeInputs };
}

export function initialState(header: ReplayHeader): PlantState {
  const layout = header.layout;
  checkHeaderBudget(header);
  const st: PlantState = {
    t: -1,
    belts: new Map(layout.segments.map((s) => [s.id, new Float64Array(s.length)])),
    queues: new Map(),
    bins: new Map(),
    items: new Map(),
    loc: new Map(),
    stopped: new Set(),
    merges: new Map(),
    routes: new Map(),
    tables: new Map(),
    faultSeg: new Map(),
    stuck: new Map(),
    faultChute: new Map(),
    lockout: new Map(),
    rr: new Map(),
    trucks: new Map(header.trucks.map((t) => [`${t.dest}#${t.index}`, t.departs_at])),
    announced: new Set(),
    counters: { arrived: 0, on_time: 0, late: 0, missorted: 0, refused: 0, s1: 0, s2: 0 },
    segStatus: new Map(layout.segments.map((s) => [s.id, 'RUNNING'])),
    divHealth: new Map(),
    chuteStatus: new Map(),
    mergePolicy: new Map(),
  };
  for (const n of layout.nodes) {
    if (n.kind === 'INDUCT') st.queues.set(n.id, []);
    else if (n.kind === 'CHUTE') {
      st.bins.set(n.id, []);
      st.chuteStatus.set(n.id, 'OK');
    } else if (n.kind === 'MERGE') {
      st.rr.set(n.id, -1);
      st.mergePolicy.set(n.id, { policy: 'ROUND_ROBIN', order: null });
    } else if (n.kind === 'DIVERT') st.divHealth.set(n.id, { health: 'OK', exit: null });
  }
  return st;
}

export function cloneState(s: PlantState): PlantState {
  return {
    t: s.t,
    belts: new Map([...s.belts].map(([k, v]) => [k, new Float64Array(v)])),
    queues: new Map([...s.queues].map(([k, v]) => [k, v.slice()])),
    bins: new Map([...s.bins].map(([k, v]) => [k, v.slice()])),
    items: new Map(s.items),
    loc: new Map(s.loc),
    stopped: new Set(s.stopped),
    merges: new Map([...s.merges].map(([k, v]) => [k, v.slice()])),
    routes: new Map(s.routes),
    tables: new Map([...s.tables].map(([k, v]) => [k, Object.assign(Object.create(null), v)])),
    faultSeg: new Map([...s.faultSeg].map(([k, v]) => [k, v.slice()])),
    stuck: new Map([...s.stuck].map(([k, v]) => [k, [v[0], v[1]] as [Id, number]])),
    faultChute: new Map([...s.faultChute].map(([k, v]) => [k, v.slice()])),
    lockout: new Map([...s.lockout].map(([k, v]) => [k, v.slice()])),
    rr: new Map(s.rr),
    trucks: new Map(s.trucks),
    announced: new Set(s.announced),
    counters: { ...s.counters },
    segStatus: new Map(s.segStatus),
    divHealth: new Map([...s.divHealth].map(([k, v]) => [k, { ...v }])),
    chuteStatus: new Map(s.chuteStatus),
    mergePolicy: new Map([...s.mergePolicy].map(([k, v]) => [k, { policy: v.policy, order: v.order ? v.order.slice() : null }])),
  };
}

function addEventId(map: Map<Id, Id[]>, key: Id, event: Id): void {
  const list = map.get(key) ?? [];
  if (!list.includes(event)) list.push(event);
  list.sort(compareCodePoints);
  map.set(key, list);
}
function removeEventId(map: Map<Id, Id[]>, key: Id, event: Id): void {
  const list = (map.get(key) ?? []).filter((e) => e !== event);
  if (list.length) map.set(key, list);
  else map.delete(key);
}

/** Load a full state from a keyframe record (display statuses derived from its faults/ctrl). */
export function stateFromKeyframe(header: ReplayHeader, kf: KeyframeRecord): PlantState {
  const st = initialState(header);
  const s = kf.state;
  st.t = kf.t;
  for (const [id, tuple] of Object.entries(s.items)) {
    const item = Number(id);
    const [dest, prio, hazmat, weight, due_truck, arrival] = tuple;
    st.items.set(item, { id: item, dest, prio, hazmat, weight, due_truck, arrival });
  }
  for (const [seg, cells] of Object.entries(s.belts)) {
    const arr = st.belts.get(seg);
    if (!arr) continue;
    for (const [slot, item] of cells) {
      arr[slot] = item;
      st.loc.set(item, { kind: 'seg', seg, slot });
    }
  }
  for (const [dock, items] of Object.entries(s.queues)) {
    st.queues.set(dock, items ? items.slice() : []);
    for (const item of items ?? []) st.loc.set(item, { kind: 'queue', dock });
  }
  for (const [chute, items] of Object.entries(s.bins)) {
    st.bins.set(chute, items ? items.slice() : []);
    for (const item of items ?? []) st.loc.set(item, { kind: 'bin', chute });
  }
  st.stopped = new Set(s.ctrl.stopped);
  st.merges = new Map(Object.entries(s.ctrl.merges).map(([k, v]) => [k, v.slice()]));
  for (const [item, node, exit] of s.ctrl.routes) st.routes.set(`${item}|${node}`, exit);
  st.tables = new Map(Object.entries(s.ctrl.tables).map(([k, v]) => [k, Object.assign(Object.create(null), v)]));
  st.faultSeg = new Map(Object.entries(s.faults.seg).map(([k, v]) => [k, v.slice()]));
  st.stuck = new Map(Object.entries(s.faults.stuck).map(([k, v]) => [k, [v[0], v[1]] as [Id, number]]));
  st.faultChute = new Map(Object.entries(s.faults.chute).map(([k, v]) => [k, v.slice()]));
  st.lockout = new Map(Object.entries(s.faults.lockout).map(([k, v]) => [k, v.slice()]));
  st.rr = new Map(Object.entries(s.rr).map(([k, v]) => [k, v ?? -1]));
  st.trucks = new Map(s.trucks.map(([dest, index, at]) => [`${dest}#${index}`, at]));
  st.announced = new Set(s.announced);
  st.counters = { ...s.counters };
  // Display statuses from the keyframe's own sets (precedence LOCKED_OUT > FAULTED > STOPPED > RUNNING).
  for (const seg of st.segStatus.keys()) st.segStatus.set(seg, effectiveSegStatus(st, seg));
  for (const [node, [, exit]] of st.stuck) st.divHealth.set(node, { health: 'STUCK', exit });
  for (const chute of st.faultChute.keys()) st.chuteStatus.set(chute, 'BLOCKED');
  for (const [node, order] of st.merges) st.mergePolicy.set(node, { policy: 'PRIORITY', order: order.slice() });
  return st;
}

/** A belt's effective status from the recorded control and fault state (precedence LOCKED_OUT > FAULTED > STOPPED > RUNNING). */
export const effectiveSegStatus = (st: PlantState, seg: Id): SegStatus =>
  st.lockout.has(seg) ? 'LOCKED_OUT' : st.faultSeg.has(seg) ? 'FAULTED' : st.stopped.has(seg) ? 'STOPPED' : 'RUNNING';
/** A diverter's effective health: stuck on an exit while a recorded stuck condition holds. */
export function effectiveDivHealth(st: PlantState, node: Id): DivHealth {
  const stuck = st.stuck.get(node);
  return { health: stuck ? 'STUCK' : 'OK', exit: stuck?.[1] ?? null };
}
/** A chute's effective status: blocked while any recorded block holds. */
export const effectiveChuteStatus = (st: PlantState, chute: Id): 'OK' | 'BLOCKED' => (st.faultChute.has(chute) ? 'BLOCKED' : 'OK');

export function applyEvent(st: PlantState, e: Event, refused: Set<ItemId>): void {
  switch (e.kind) {
    case 'ARRIVAL': {
      st.counters.arrived++;
      if (refused.has(e.item)) {
        st.counters.refused++;
        return;
      }
      st.items.set(e.item, { id: e.item, dest: e.dest, prio: e.prio, hazmat: e.hazmat, weight: e.weight, due_truck: e.due_truck, arrival: e.t });
      const q = st.queues.get(e.dock);
      if (q) q.push(e.item);
      else st.queues.set(e.dock, [e.item]);
      st.loc.set(e.item, { kind: 'queue', dock: e.dock });
      return;
    }
    case 'SEGMENT_FAULT_START':
      addEventId(st.faultSeg, e.seg, e.event);
      return;
    case 'SEGMENT_FAULT_END':
      removeEventId(st.faultSeg, e.seg, e.event);
      return;
    case 'DIVERTER_STUCK_START':
      st.stuck.set(e.node, [e.event, e.exit]);
      return;
    case 'DIVERTER_STUCK_END':
      st.stuck.delete(e.node);
      return;
    case 'CHUTE_BLOCK_START':
      addEventId(st.faultChute, e.chute, e.event);
      return;
    case 'CHUTE_BLOCK_END':
      removeEventId(st.faultChute, e.chute, e.event);
      return;
    case 'ANNOUNCE_MAINTENANCE':
      st.announced.add(e.event);
      return;
    case 'LOCKOUT_START':
      for (const seg of e.segments) addEventId(st.lockout, seg, e.event);
      return;
    case 'LOCKOUT_END':
      for (const seg of e.segments) removeEventId(st.lockout, seg, e.event);
      st.announced.delete(e.event);
      return;
    case 'TRUCK_UPDATE': {
      const key = `${e.dest}#${e.index}`;
      if (st.trucks.has(key)) st.trucks.set(key, e.departs_at);
      return;
    }
    default:
      return;
  }
}

export function applyAction(st: PlantState, a: Action): void {
  switch (a.op) {
    case 'route':
      st.routes.set(`${a.item}|${a.node}`, a.exit);
      return;
    case 'unroute':
      st.routes.delete(`${a.item}|${a.node}`);
      return;
    case 'set_table':
      st.tables.set(a.node, Object.assign(Object.create(null), a.table));
      return;
    case 'merge_policy':
      if (a.policy === 'PRIORITY') st.merges.set(a.node, a.order.slice());
      else st.merges.delete(a.node);
      return;
    case 'segment':
      if (a.run) st.stopped.delete(a.seg);
      else st.stopped.add(a.seg);
      return;
    default:
      return;
  }
}

function dropRoutesOf(st: PlantState, item: ItemId): void {
  const prefix = `${item}|`;
  for (const key of st.routes.keys()) if (key.startsWith(prefix)) st.routes.delete(key);
}

/**
 * Apply one tick record to the state after tick t-1. Returns warnings for recorded moves that
 * do not match the item's reconstructed location (an inconsistency the keyframe hash will also catch).
 */
export function applyTick(st: PlantState, rec: TickRecord, lx?: LayoutIndex, warnings?: string[]): void {
  const warn = (m: string) => warnings && warnings.length < 50 && warnings.push(`t=${rec.t}: ${m}`);
  const refused = new Set(rec.rf);
  for (const e of rec.ev) applyEvent(st, e, refused);
  for (const [, action] of rec.act.ok) applyAction(st, action);

  // Phase 5 (transport) is simultaneous: clear every source first, then place.
  type Placement = { item: ItemId; seg: Id; slot: number };
  const placements: Placement[] = [];
  const clearSource = (item: ItemId, expectSeg?: Id): void => {
    const loc = st.loc.get(item);
    if (!loc) {
      warn(`item ${item} moved but has no location`);
      return;
    }
    if (loc.kind === 'seg') {
      if (expectSeg !== undefined && loc.seg !== expectSeg) warn(`item ${item} recorded on ${expectSeg} but is on ${loc.seg}`);
      const arr = st.belts.get(loc.seg);
      if (arr && arr[loc.slot] === item) arr[loc.slot] = 0;
    } else if (loc.kind === 'queue') {
      const q = st.queues.get(loc.dock);
      if (q) {
        const i = q.indexOf(item);
        if (i >= 0) q.splice(i, 1);
      }
    } else {
      const b = st.bins.get(loc.chute);
      if (b) {
        const i = b.indexOf(item);
        if (i >= 0) b.splice(i, 1);
      }
    }
  };
  for (const item of rec.mv) {
    const loc = st.loc.get(item);
    if (!loc || loc.kind !== 'seg') {
      warn(`mv item ${item} is not on a segment`);
      continue;
    }
    clearSource(item);
    placements.push({ item, seg: loc.seg, slot: loc.slot + 1 });
  }
  for (const [item, from, to, detail] of rec.tx) {
    clearSource(item, detail === 'INDUCT' ? undefined : from);
    placements.push({ item, seg: to, slot: 0 });
    if (lx) {
      const node = lx.consumerOf.get(from);
      if (detail === 'MERGE' && node !== undefined) {
        const inputs = lx.mergeInputs.get(node);
        const idx = inputs ? inputs.indexOf(from) : -1;
        if (idx >= 0) st.rr.set(node, idx);
        else warn(`merge transfer from ${from} into ${to} with unknown merge input`);
      } else if (detail.startsWith('DIVERT') && node !== undefined) {
        // Crossing a diverter consumes the item's instruction at that node, whatever decided the exit.
        st.routes.delete(`${item}|${node}`);
      }
    }
  }
  for (const [item, chute, outcome] of rec.dl) {
    clearSource(item);
    const b = st.bins.get(chute);
    if (b) b.push(item);
    else st.bins.set(chute, [item]);
    st.loc.set(item, { kind: 'bin', chute });
    if (outcome === 'MISSORTED') st.counters.missorted++;
  }
  for (const p of placements) {
    const arr = st.belts.get(p.seg);
    if (!arr) {
      warn(`placement on unknown segment ${p.seg}`);
      continue;
    }
    if (p.slot >= arr.length) {
      warn(`placement of ${p.item} beyond ${p.seg} length`);
      continue;
    }
    if (arr[p.slot] !== 0) warn(`double occupancy at ${p.seg}[${p.slot}] by ${arr[p.slot]} and ${p.item}`);
    arr[p.slot] = p.item;
    st.loc.set(p.item, { kind: 'seg', seg: p.seg, slot: p.slot });
  }
  // Phase 6: departures
  for (const [dest, index, loaded] of rec.dep) {
    for (const [item, outcome] of loaded) {
      clearSource(item);
      st.items.delete(item);
      st.loc.delete(item);
      dropRoutesOf(st, item);
      if (outcome === 'ON_TIME') st.counters.on_time++;
      else if (outcome === 'LATE') st.counters.late++;
    }
    st.trucks.delete(`${dest}#${index}`);
  }
  // Phase 7: violations
  for (const [code] of rec.vio) {
    if (code.startsWith('S1')) st.counters.s1++;
    else if (code.startsWith('S2')) st.counters.s2++;
  }
  // Net status changes must exactly describe authoritative end-of-tick control/fault state.
  const expected: TickRecord['st'] = [];
  for (const id of [...st.segStatus.keys()].sort(compareCodePoints)) {
    const next = effectiveSegStatus(st, id);
    if (st.segStatus.get(id) !== next) expected.push(['seg', id, next]);
    st.segStatus.set(id, next);
  }
  for (const id of [...st.divHealth.keys()].sort(compareCodePoints)) {
    const next = effectiveDivHealth(st, id);
    if (canonicalJson(st.divHealth.get(id)) !== canonicalJson(next)) expected.push(['div', id, next.health, next.exit]);
    st.divHealth.set(id, next);
  }
  for (const id of [...st.chuteStatus.keys()].sort(compareCodePoints)) {
    const next = effectiveChuteStatus(st, id);
    if (st.chuteStatus.get(id) !== next) expected.push(['chute', id, next]);
    st.chuteStatus.set(id, next);
  }
  for (const id of [...st.mergePolicy.keys()].sort(compareCodePoints)) {
    const order = st.merges.get(id) ?? null;
    const next: MergePolicy = { policy: order ? 'PRIORITY' : 'ROUND_ROBIN', order };
    if (canonicalJson(st.mergePolicy.get(id)) !== canonicalJson(next)) expected.push(['merge', id, next.policy, order]);
    st.mergePolicy.set(id, next);
  }
  if (canonicalJson(rec.st) !== canonicalJson(expected)) warn('st status changes differ from authoritative state or ordering');
  st.t = rec.t;
}

/** Build the schema KeyframeState object from a reconstructed state (for hashing/comparison). */
export function toKeyframeState(st: PlantState): KeyframeState {
  const belts: KeyframeState['belts'] = Object.create(null);
  for (const [seg, arr] of st.belts) {
    const cells: [number, ItemId][] = [];
    for (let i = 0; i < arr.length; i++) if (arr[i] !== 0) cells.push([i, arr[i] as number]);
    if (cells.length) belts[seg] = cells;
  }
  const queues: KeyframeState['queues'] = Object.create(null);
  for (const [dock, q] of st.queues) if (q.length) queues[dock] = q.slice();
  const bins: KeyframeState['bins'] = Object.create(null);
  for (const [chute, b] of st.bins) if (b.length) bins[chute] = b.slice();
  const items: Record<string, ItemTuple> = Object.create(null);
  for (const [id, it] of st.items) items[String(id)] = [it.dest, it.prio, it.hazmat, it.weight, it.due_truck, it.arrival];
  const merges: Record<string, Id[]> = Object.create(null);
  for (const [m, order] of st.merges) merges[m] = order.slice();
  const routes: [ItemId, Id, number][] = [];
  for (const [key, exit] of st.routes) {
    const bar = key.indexOf('|');
    routes.push([Number(key.slice(0, bar)), key.slice(bar + 1), exit]);
  }
  routes.sort((a, b) => a[0] - b[0] || compareCodePoints(a[1], b[1]) || a[2] - b[2]);
  const tables: Record<string, Record<string, number>> = Object.create(null);
  for (const [n, tbl] of st.tables) tables[n] = Object.assign(Object.create(null), tbl);
  const obj = <V>(m: Map<string, V>): Record<string, V> => {
    const o: Record<string, V> = Object.create(null);
    for (const [k, v] of m) o[k] = Array.isArray(v) ? (v.slice() as V) : v;
    return o;
  };
  const trucks: [Id, number, number][] = [];
  for (const [key, at] of st.trucks) {
    const hash = key.lastIndexOf('#');
    trucks.push([key.slice(0, hash), Number(key.slice(hash + 1)), at]);
  }
  trucks.sort((a, b) => compareCodePoints(a[0], b[0]) || a[1] - b[1]);
  return {
    t: st.t,
    belts,
    queues,
    bins,
    items,
    ctrl: { stopped: [...st.stopped].sort(compareCodePoints), merges, routes, tables },
    faults: { seg: obj(st.faultSeg), stuck: obj(st.stuck), chute: obj(st.faultChute), lockout: obj(st.lockout) },
    rr: obj(st.rr),
    trucks,
    announced: [...st.announced].sort(compareCodePoints),
    counters: { ...st.counters },
  };
}

export interface KeyframeVerification {
  ok: boolean;
  checked: number;
  firstMismatch?: number;
  reason?: string;
  warnings: string[];
}

/** Reconstruct the whole replay from the initial state and compare every keyframe's state_hash. */
export async function verifyKeyframes(replay: Replay, onProgress?: (t: number) => void): Promise<KeyframeVerification> {
  const lx = indexLayout(replay.header.layout);
  const st = initialState(replay.header);
  const warnings: string[] = [];
  let checked = 0;
  for (const rec of replay.records) {
    if (rec.type === 'tick') {
      const before = warnings.length;
      applyTick(st, rec, lx, warnings);
      if (warnings.slice(before).some(w => w.includes('st status'))) return { ok:false, checked, firstMismatch:rec.t, reason:`tick t=${rec.t}: st status changes differ from authoritative state or ordering`, warnings };
      if (onProgress && rec.t % 300 === 0) onProgress(rec.t);
    } else if (rec.type === 'keyframe') {
      const own = await canonicalHash(rec.state);
      if (own !== rec.state_hash) {
        return { ok: false, checked, firstMismatch: rec.t, reason: `keyframe t=${rec.t}: state_hash is not the hash of its own state`, warnings };
      }
      const ours = await canonicalHash(toKeyframeState(st));
      if (ours !== rec.state_hash) {
        return { ok: false, checked, firstMismatch: rec.t, reason: `keyframe t=${rec.t}: reconstructed state differs from the recorded keyframe`, warnings };
      }
      checked++;
    }
  }
  return warnings.length ? {ok:false, checked, reason:warnings[0], warnings} : { ok: true, checked, warnings };
}

/**
 * Random-access reconstruction with a forward cursor. `stateAt(t)` restarts from the nearest
 * keyframe at or before t (or the initial state) unless the cursor is closer. The returned state is
 * owned by the Reconstructor: treat it as read-only and copy it (cloneState) if you need to keep it.
 */
export class Reconstructor {
  readonly warnings: string[] = [];
  private readonly lx: LayoutIndex;
  private readonly keyframeTicks: number[];
  private cursor: PlantState;

  constructor(readonly replay: Replay) {
    this.lx = indexLayout(replay.header.layout);
    this.keyframeTicks = [...replay.keyframes.keys()].sort((a, b) => a - b);
    this.cursor = initialState(replay.header);
  }

  get horizon(): number {
    return this.replay.ticks.length;
  }

  /** Largest keyframe tick <= t, or -1 for the initial state. */
  private nearestKeyframe(t: number): number {
    let lo = 0;
    let hi = this.keyframeTicks.length - 1;
    let best = -1;
    while (lo <= hi) {
      const mid = (lo + hi) >> 1;
      const kt = this.keyframeTicks[mid] as number;
      if (kt <= t) {
        best = kt;
        lo = mid + 1;
      } else hi = mid - 1;
    }
    return best;
  }

  stateAt(t: number): PlantState {
    const target = Math.max(-1, Math.min(t, this.horizon - 1));
    const kt = this.nearestKeyframe(target);
    const cursorUsable = this.cursor.t <= target && this.cursor.t >= kt;
    if (!cursorUsable) {
      if (kt < 0) this.cursor = initialState(this.replay.header);
      else {
        const kf = this.replay.keyframes.get(kt);
        if (!kf) throw new Error(`missing keyframe ${kt}`);
        this.cursor = stateFromKeyframe(this.replay.header, kf);
      }
    }
    while (this.cursor.t < target) {
      const rec = this.replay.ticks[this.cursor.t + 1];
      if (!rec) break;
      applyTick(this.cursor, rec, this.lx, this.warnings);
    }
    return this.cursor;
  }
}
