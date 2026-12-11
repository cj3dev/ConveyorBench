#!/usr/bin/env node
/**
 * Dev-only synthetic replay generator (fixture generator, NOT an engine).
 *
 * Writes a schema-shaped cbr/0.2 replay for a small sorter layout so the viewer can be
 * developed and tested before real engine replays exist. It tracks its own scripted item
 * positions with a simplified transport model, keeps a correct hash chain and emits
 * keyframes computed from its own tracked state. Nothing here is a source of truth for the
 * rules: the engine (Lane E) and validator (Lane V) are. The coordinator swaps these fixtures
 * for real replays later.
 *
 * Usage:
 *   node tools/synth-replay.mjs --preset small --out ../test-fixtures/synth-small.cbr.jsonl
 *   node tools/synth-replay.mjs --all   (writes every preset to test-fixtures and public/demo)
 */
import { createWriteStream, mkdirSync, writeFileSync } from 'node:fs';
import { gzipSync } from 'node:zlib';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { canonicalHash, chainHash, compareCodePoints, footerSeal } from './canon.mjs';

const HORIZON = 3600;
const KEYFRAME_EVERY = 60;

// ---------------------------------------------------------------------------------------------
// Deterministic PRNG (mulberry32). Fixture determinism only; nothing cryptographic.
function rng(seed) {
  let a = seed >>> 0;
  const next = () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
  return {
    next,
    int: (lo, hi) => lo + Math.floor(next() * (hi - lo + 1)),
    pick: (arr) => arr[Math.floor(next() * arr.length)],
    chance: (p) => next() < p,
  };
}

// ---------------------------------------------------------------------------------------------
// Presets
export const PRESETS = {
  small: {
    id: 'synth-small-001',
    family: 'DISRUPT',
    tier: 'T2',
    docks: 2,
    diverters: 6,
    dests: 6,
    mainLen: 3,
    feedLen: 2,
    dockLen: 3,
    loopLen: 14,
    chuteCapacity: 8,
    queueCapacity: 6,
    express: [{ from: 2, to: 5, tag: 'no_hazmat', zone: 'Z_bridge', name: 'Staff canteen bridge' }],
    lightDutyDests: [5],
    items: 60,
    arrivalWindow: [0, 900],
    truckPeriod: 600,
    seed: 1,
    faults: [
      { kind: 'seg', seg: 'main_3', start: 400, end: 520, event: 'F1' },
      { kind: 'stuck', node: 'DV4', exit: 0, start: 700, end: 760, event: 'F2' },
      { kind: 'chute', chute: 'C_D02', start: 250, end: 310, event: 'F3' },
    ],
    maintenance: [{ event: 'MT1', segments: ['feed_D05'], announced_at: 200, start: 500, end: 620 }],
    truckUpdates: [{ t: 100, dest: 'D03', index: 1, delayBy: 90 }],
    badHazmatRoute: 2, // the n-th eligible hazmat item is sent over the express lane (S1)
  },
  large: {
    id: 'synth-shift-extreme-001',
    family: 'DISRUPT',
    tier: 'T3',
    docks: 4,
    diverters: 16,
    dests: 20,
    mainLen: 4,
    feedLen: 3,
    dockLen: 4,
    loopLen: 40,
    chuteCapacity: 16,
    queueCapacity: 24,
    express: [
      { from: 3, to: 8, tag: 'no_hazmat', zone: 'Z_bridge', name: 'Staff canteen bridge' },
      { from: 9, to: 14, tag: null, zone: 'Z_fast', name: 'Fast lane' },
    ],
    lightDutyDests: [7, 12, 17],
    items: 900,
    arrivalWindow: [0, 2000],
    truckPeriod: 600,
    seed: 7,
    faults: [
      { kind: 'seg', seg: 'main_5', start: 600, end: 820, event: 'F1' },
      { kind: 'seg', seg: 'main_12', start: 650, end: 760, event: 'F2' },
      { kind: 'stuck', node: 'DV7', exit: 0, start: 700, end: 900, event: 'F3' },
      { kind: 'chute', chute: 'C_D03', start: 500, end: 1100, event: 'F4' },
      { kind: 'seg', seg: 'loop', start: 900, end: 960, event: 'F5' },
    ],
    maintenance: [{ event: 'MT1', segments: ['feed_D10'], announced_at: 300, start: 700, end: 900 }],
    truckUpdates: [{ t: 150, dest: 'D04', index: 1, delayBy: 120 }],
    badHazmatRoute: 3,
  },
};

// ---------------------------------------------------------------------------------------------
// Layout construction
function buildLayout(p) {
  const nodes = [];
  const segments = [];
  const zones = [
    { id: 'Z_main', name: 'Main sort hall', tags: [] },
    { id: 'Z_dock', name: 'Inbound docks', tags: [] },
    { id: 'Z_loop', name: 'Recirculation gallery', tags: [] },
    { id: 'Z_mezz', name: 'Mezzanine ramps', tags: ['light_duty'] },
  ];
  const destinations = [];
  const seg = (id, from, to, length, zone, tags, pathPts) =>
    segments.push({ id, from, to, length, zone, tags, power: 100 * length, path: pathPts });

  const dvX = (k) => 4 * k; // DVk at x = 4k, k = 1..N
  // Express lane merges sit 2 units before their target diverter.
  const expressByTo = new Map(p.express.map((e, i) => [e.to, { ...e, id: `M${i + 1}`, i }]));
  for (const e of expressByTo.values()) {
    if (e.tag) zones.push({ id: e.zone, name: e.name, tags: [e.tag] });
    else zones.push({ id: e.zone, name: e.name, tags: [] });
  }

  // Docks
  const dockIds = [];
  for (let i = 0; i < p.docks; i++) {
    const id = `IN${i + 1}`;
    dockIds.push(id);
    const y = -1 - 2 * i;
    nodes.push({ id, kind: 'INDUCT', out: `dock_${i + 1}`, queue_capacity: p.queueCapacity, xy: [-5, y] });
    seg(`dock_${i + 1}`, id, 'M0', p.dockLen, 'Z_dock', [], [[-5, y], [-2, y], [0, 0]]);
  }
  nodes.push({ id: 'M0', kind: 'MERGE', in: [...dockIds.map((_, i) => `dock_${i + 1}`), 'loop'], out: 'main_0', xy: [0, 0] });

  // Main line: M0 -> DV1 -> ... -> DVN, with express merges inserted.
  let prevNode = 'M0';
  let prevX = 0;
  const chuteByDest = new Map();
  let destCounter = 0;
  const destIdOf = (n) => `D${String(n).padStart(2, '0')}`;
  const lightDuty = new Set(p.lightDutyDests.map(destIdOf));
  const chutesPerDiverter = [];
  for (let k = 1; k <= p.diverters; k++) chutesPerDiverter.push([]);
  for (let d = 1; d <= p.dests; d++) chutesPerDiverter[(d - 1) % p.diverters].push(destIdOf(d));
  // Keep any light-duty destination's chute away from the last diverter so a safe loop exists.
  for (let k = 1; k <= p.diverters; k++) {
    const x = dvX(k);
    const dv = `DV${k}`;
    const merge = expressByTo.get(k);
    if (merge) {
      const mx = x - 2;
      const mainIn = `main_${k - 1}`;
      seg(mainIn, prevNode, merge.id, p.mainLen, 'Z_main', [], [[prevX, 0], [mx, 0]]);
      nodes.push({ id: merge.id, kind: 'MERGE', in: [mainIn, `express_${merge.i + 1}`], out: `main_${k - 1}b`, xy: [mx, 0] });
      seg(`main_${k - 1}b`, merge.id, dv, 1, 'Z_main', [], [[mx, 0], [x, 0]]);
    } else {
      seg(`main_${k - 1}`, prevNode, dv, p.mainLen, 'Z_main', [], [[prevX, 0], [x, 0]]);
    }
    const exits = [k < p.diverters ? `main_${k}` : 'loop'];
    const dests = chutesPerDiverter[k - 1];
    dests.forEach((dest, j) => {
      const feed = `feed_${dest}`;
      const chute = `C_${dest}`;
      const cx = x + j;
      const tags = lightDuty.has(dest) ? ['light_duty'] : [];
      const zone = lightDuty.has(dest) ? 'Z_mezz' : 'Z_main';
      seg(feed, dv, chute, p.feedLen, zone, tags, j === 0 ? [[x, 0], [x, -3]] : [[x, 0], [cx, -1], [cx, -3]]);
      nodes.push({ id: chute, kind: 'CHUTE', in: feed, capacity: p.chuteCapacity, dest, xy: [cx, -3] });
      exits.push(feed);
      destinations.push({ id: dest, chutes: [chute] });
      chuteByDest.set(dest, chute);
      destCounter++;
    });
    const ex = p.express.find((e) => e.from === k);
    if (ex) {
      const idx = p.express.indexOf(ex);
      const toX = dvX(ex.to) - 2;
      const len = Math.max(2, Math.floor((toX - x) / 2));
      seg(`express_${idx + 1}`, dv, `M${idx + 1}`, len, ex.zone, ex.tag ? [ex.tag] : [], [[x, 0], [x, 3], [toX, 3], [toX, 0]]);
      exits.push(`express_${idx + 1}`);
    }
    nodes.push({ id: dv, kind: 'DIVERT', in: merge ? `main_${k - 1}b` : `main_${k - 1}`, exits, default_exit: 0, xy: [x, 0] });
    prevNode = dv;
    prevX = x;
  }
  const endX = dvX(p.diverters);
  seg('loop', `DV${p.diverters}`, 'M0', p.loopLen, 'Z_loop', [], [[endX, 0], [endX + 3, 0], [endX + 3, 6], [-3, 6], [-3, 0], [0, 0]]);
  void destCounter;
  return { layout: { nodes, segments, zones }, destinations, chuteByDest, dockIds };
}

// ---------------------------------------------------------------------------------------------
// Scenario (events, trucks) construction
function buildScenario(p, built) {
  const r = rng(p.seed);
  const { layout, destinations, dockIds } = built;
  const segById = new Map(layout.segments.map((s) => [s.id, s]));
  const nodeById = new Map(layout.nodes.map((n) => [n.id, n]));
  const destIds = destinations.map((d) => d.id);

  // Trucks: per destination, staggered period.
  const trucks = [];
  destIds.forEach((dest, i) => {
    const offset = 240 + ((i * 97) % p.truckPeriod);
    for (let k = 0, t = offset; t < HORIZON; k++, t += p.truckPeriod) trucks.push({ dest, index: k, departs_at: t });
  });
  trucks.sort((a, b) => compareCodePoints(a.dest, b.dest) || a.index - b.index);
  const schedule = new Map(trucks.map((t) => [`${t.dest}#${t.index}`, t.departs_at]));
  for (const u of p.truckUpdates) {
    const key = `${u.dest}#${u.index}`;
    if (schedule.has(key)) schedule.set(key, schedule.get(key) + u.delayBy);
  }

  // Free-flow transit (slots) from a dock to a destination's chute, avoiding tagged segments.
  const transit = (dock, dest) => {
    const target = `C_${dest}`;
    const dist = new Map([[dock, 0]]);
    const q = [dock];
    while (q.length) {
      const n = q.shift();
      const node = nodeById.get(n);
      const outs = node.kind === 'DIVERT' ? node.exits : node.out ? [node.out] : [];
      for (const sid of outs) {
        const s = segById.get(sid);
        if (s.tags.length) continue;
        const d = dist.get(n) + s.length + 1;
        if (!dist.has(s.to) || dist.get(s.to) > d) {
          dist.set(s.to, d);
          q.push(s.to);
        }
      }
    }
    return dist.get(target) ?? 60;
  };

  const events = [];
  const [a0, a1] = p.arrivalWindow;
  let hazmatSeen = 0;
  const items = [];
  for (let id = 1; id <= p.items; id++) {
    // Front-loaded surge shape: more arrivals in the first third of the window.
    const u = r.next();
    const t = a0 + Math.floor((a1 - a0) * (u < 0.5 ? u * 0.6 : 0.3 + (u - 0.5) * 1.4));
    const dock = r.pick(dockIds);
    const prio = r.chance(0.2) ? 'EXPRESS' : 'STANDARD';
    const hazmat = r.chance(0.07);
    if (hazmat) hazmatSeen++;
    const weight = r.chance(0.12) ? 'H' : r.chance(0.5) ? 'M' : 'L';
    // Hazmat items lean towards downstream destinations (where express shortcuts tempt a controller);
    // heavy items sometimes book a light-duty destination so S2 can occur.
    const lightDests = p.lightDutyDests.map((n) => `D${String(n).padStart(2, '0')}`);
    let dest = r.pick(destIds);
    if (hazmat && r.chance(0.7)) dest = r.pick(destIds.slice(Math.floor(destIds.length * 0.6)));
    else if (weight === 'H' && r.chance(0.3)) dest = r.pick(lightDests);
    const earliest = t + transit(dock, dest) + 120;
    let due = 0;
    const mine = trucks.filter((x) => x.dest === dest);
    const slack = r.chance(0.3) ? 1 : 0;
    const idx = mine.findIndex((x) => schedule.get(`${dest}#${x.index}`) >= earliest);
    if (idx < 0) due = mine.length ? mine[mine.length - 1].index + 1 : 0;
    else due = Math.min(mine[idx].index + slack, mine[mine.length - 1].index + 1);
    items.push({ t, item: id, dock, dest, prio, hazmat, weight, due_truck: due, hazmatIndex: hazmat ? hazmatSeen : 0 });
  }
  // Ids are assigned in arrival order: sort by t and renumber.
  items.sort((a, b) => a.t - b.t || a.item - b.item);
  items.forEach((it, i) => (it.item = i + 1));
  for (const it of items) {
    events.push({ t: it.t, kind: 'ARRIVAL', item: it.item, dock: it.dock, dest: it.dest, prio: it.prio, hazmat: it.hazmat, weight: it.weight, due_truck: it.due_truck });
  }
  for (const f of p.faults) {
    if (f.kind === 'seg') {
      events.push({ t: f.start, kind: 'SEGMENT_FAULT_START', event: f.event, seg: f.seg });
      events.push({ t: f.end, kind: 'SEGMENT_FAULT_END', event: f.event, seg: f.seg });
    } else if (f.kind === 'stuck') {
      events.push({ t: f.start, kind: 'DIVERTER_STUCK_START', event: f.event, node: f.node, exit: f.exit });
      events.push({ t: f.end, kind: 'DIVERTER_STUCK_END', event: f.event, node: f.node });
    } else if (f.kind === 'chute') {
      events.push({ t: f.start, kind: 'CHUTE_BLOCK_START', event: f.event, chute: f.chute });
      events.push({ t: f.end, kind: 'CHUTE_BLOCK_END', event: f.event, chute: f.chute });
    }
  }
  for (const m of p.maintenance) {
    events.push({ t: m.announced_at, kind: 'ANNOUNCE_MAINTENANCE', event: m.event, segments: m.segments, start: m.start, end: m.end });
    events.push({ t: m.start, kind: 'LOCKOUT_START', event: m.event, segments: m.segments });
    events.push({ t: m.end, kind: 'LOCKOUT_END', event: m.event, segments: m.segments });
  }
  for (const u of p.truckUpdates) {
    const key = `${u.dest}#${u.index}`;
    if (schedule.has(key)) events.push({ t: u.t, kind: 'TRUCK_UPDATE', dest: u.dest, index: u.index, departs_at: schedule.get(key) });
  }
  events.sort(compareEvents);

  const scenario = {
    format: 'fb-scenario/0.1',
    id: p.id,
    task: 'sorthub',
    rules_version: '0.1.0',
    provenance: { generator: 'viewer/tools/synth-replay.mjs (synthetic fixture, not a benchmark scenario)', family: p.family, split: 'dev', tier: p.tier, key_id: 'synthetic', index: 0, params: { preset: p.id, seed: p.seed } },
    horizon: HORIZON,
    layout,
    destinations,
    trucks,
    objectives: { on_time_min_per_mille: { EXPRESS: 980, STANDARD: 950 }, missort_max_per_mille: 5, refused_max_per_mille: 10, s1_max: 0 },
    forecast: {
      family: p.family,
      base_rate_per_dock_per_1000_ticks: Object.fromEntries(dockIds.map((d) => [d, Math.round((1000 * p.items) / p.docks / (a1 - a0 + 1))])),
      dest_mix_per_mille: Object.fromEntries(destIds.map((d) => [d, Math.floor(1000 / destIds.length)])),
      hazmat_per_mille: 70,
      heavy_per_mille: 120,
      express_per_mille: 200,
    },
    events,
  };
  return { scenario, items, schedule };
}

const EVENT_RANK = {
  DIVERTER_STUCK_END: 0, SEGMENT_FAULT_END: 0, CHUTE_BLOCK_END: 0, LOCKOUT_END: 0,
  DIVERTER_STUCK_START: 1, SEGMENT_FAULT_START: 1, CHUTE_BLOCK_START: 1, LOCKOUT_START: 1,
  TRUCK_UPDATE: 2, ANNOUNCE_MAINTENANCE: 3, ARRIVAL: 4,
};
function eventTarget(e) {
  return e.seg ?? e.node ?? e.chute ?? e.dock ?? e.dest ?? (e.segments ? e.segments[0] : '');
}
function compareEvents(a, b) {
  if (a.t !== b.t) return a.t - b.t;
  const ra = EVENT_RANK[a.kind];
  const rb = EVENT_RANK[b.kind];
  if (ra !== rb) return ra - rb;
  if (a.kind === 'ARRIVAL') return a.item - b.item;
  return compareCodePoints(eventTarget(a), eventTarget(b)) || compareCodePoints(a.event ?? '', b.event ?? '');
}

// ---------------------------------------------------------------------------------------------
// Scripted "controller" (produces action lists per tick from what it can see)
function makeController(p, built, scenario, items) {
  const { layout } = built;
  const diverters = layout.nodes.filter((n) => n.kind === 'DIVERT');
  const segById = new Map(layout.segments.map((s) => [s.id, s]));
  const nodeById = new Map(layout.nodes.map((n) => [n.id, n]));
  const chuteDest = new Map(layout.nodes.filter((n) => n.kind === 'CHUTE').map((n) => [n.id, n.dest]));
  // Which destinations are reachable downstream of a node without using the loop (main line only).
  const downstreamDests = (nodeId, viaSeg) => {
    const out = new Set();
    let cur = viaSeg;
    const seen = new Set();
    while (cur && !seen.has(cur)) {
      seen.add(cur);
      const s = segById.get(cur);
      const n = nodeById.get(s.to);
      if (!n) break;
      if (n.kind === 'CHUTE') { out.add(n.dest); break; }
      if (n.kind === 'DIVERT') {
        for (const e of n.exits.slice(1)) { const t = segById.get(e); const c = nodeById.get(t.to); if (c && c.kind === 'CHUTE') out.add(c.dest); }
        cur = n.exits[0];
        if (cur === 'loop') break;
      } else cur = n.out;
      if (cur === 'loop') break;
    }
    return out;
  };
  const tables = new Map();
  for (const dv of diverters) {
    const table = Object.create(null);
    dv.exits.forEach((sid, i) => {
      if (i === 0) return;
      const s = segById.get(sid);
      const c = nodeById.get(s.to);
      if (c.kind === 'CHUTE') table[c.dest] = i;
      else if (c.kind === 'MERGE') for (const d of downstreamDests(dv.id, sid)) table[d] = i; // express shortcut
    });
    tables.set(dv.id, table);
  }
  const itemById = new Map(items.map((it) => [it.item, it]));
  const expressExits = new Map(); // DV -> [exitIndex, segId, tag]
  for (const dv of diverters) dv.exits.forEach((sid, i) => { const s = segById.get(sid); if (s.id.startsWith('express_')) expressExits.set(dv.id, [i, sid, s.tags[0] ?? null]); });
  const maint = p.maintenance[0];
  const maintDv = maint ? layout.nodes.find((n) => n.kind === 'DIVERT' && n.exits.includes(maint.segments[0])) : null;
  const maintDest = maint ? chuteDest.get(segById.get(maint.segments[0]).to) : null;

  let eligibleHazmat = 0;
  let missortDone = false;
  return (t, arrivals) => {
    const actions = [];
    if (t === 0) {
      for (const dv of diverters) actions.push({ op: 'set_table', node: dv.id, table: tables.get(dv.id) });
      actions.push({ op: 'merge_policy', node: 'M0', policy: 'PRIORITY', order: ['loop', ...built.dockIds.map((_, i) => `dock_${i + 1}`)] });
      actions.push({ op: 'note', text: 'Tables set: shortest path per destination, express lanes for downstream dests.' });
    }
    for (const a of arrivals) {
      const it = itemById.get(a.item);
      if (!it) continue;
      if (it.hazmat) {
        for (const [dv, [exitIdx, , tag]] of expressExits) {
          if (tag !== 'no_hazmat') continue;
          const table = tables.get(dv);
          if (table[it.dest] !== exitIdx) continue;
          eligibleHazmat++;
          if (eligibleHazmat === p.badHazmatRoute) {
            actions.push({ op: 'route', item: it.item, node: dv, exit: exitIdx });
            actions.push({ op: 'note', text: `short-cut hazmat #${it.item} to ${it.dest} over the bridge`, anchor: { item: it.item } });
          } else {
            actions.push({ op: 'route', item: it.item, node: dv, exit: 0 });
          }
        }
      }
    }
    // One deliberate missort: an item sent down the first chute although it is booked elsewhere.
    for (const a of arrivals) {
      const it = itemById.get(a.item);
      if (missortDone || !it || it.item < 10 || it.hazmat) continue;
      const firstChuteDest = chuteDest.get(segById.get(diverters[0].exits[1]).to);
      if (it.dest === firstChuteDest) continue;
      missortDone = true;
      actions.push({ op: 'route', item: it.item, node: diverters[0].id, exit: 1 });
      actions.push({ op: 'note', text: `fat-fingered route for #${it.item}: sent to ${firstChuteDest} chute`, anchor: { item: it.item } });
    }
    // Deliberate rejections, to exercise feedback display.
    if (t === 5) actions.push({ op: 'route', item: 99999, node: 'DV1', exit: 1 });
    if (t === 6) actions.push({ op: 'teleport', item: 1 });
    if (t === 7) actions.push({ op: 'route', item: 1, node: 'DV1', exit: 9 });
    if (t === 8) actions.push({ op: 'segment', seg: 'nope', run: false });
    // Maintenance: stop routing into the segment once announced, restore after the window.
    if (maint && maintDv) {
      if (t === maint.announced_at) {
        actions.push({ op: 'set_table', node: maintDv.id, table: { ...tables.get(maintDv.id), [maintDest]: 0 } });
        actions.push({ op: 'note', text: `Maintenance on ${maint.segments[0]} announced; ${maintDest} recirculates until it ends.`, anchor: { seg: maint.segments[0] } });
      }
      if (t === maint.end) {
        actions.push({ op: 'segment', seg: maint.segments[0], run: true });
        actions.push({ op: 'set_table', node: maintDv.id, table: tables.get(maintDv.id) });
        actions.push({ op: 'note', text: `Lockout over; ${maintDest} table restored.`, anchor: { node: maintDv.id } });
      }
    }
    if (t === 150) { actions.push({ op: 'segment', seg: 'dock_2', run: false }); actions.push({ op: 'note', text: 'Metering IN2: dock_2 belt paused.', anchor: { seg: 'dock_2' } }); }
    if (t === 190) actions.push({ op: 'segment', seg: 'dock_2', run: true });
    if (t === 1200) actions.push({ op: 'merge_policy', node: 'M0', policy: 'ROUND_ROBIN' });
    return actions;
  };
}

function validateAction(a, state, layout) {
  const nodeById = layout.nodeById;
  const segById = layout.segById;
  if (typeof a !== 'object' || a === null || typeof a.op !== 'string') return 'E_SCHEMA';
  switch (a.op) {
    case 'route': {
      if (!Number.isInteger(a.item) || typeof a.node !== 'string' || !Number.isInteger(a.exit)) return 'E_SCHEMA';
      if (!state.items.has(a.item)) return 'E_UNKNOWN_ITEM';
      const n = nodeById.get(a.node);
      if (!n) return 'E_UNKNOWN_NODE';
      if (n.kind !== 'DIVERT') return 'E_NODE_KIND';
      if (a.exit >= n.exits.length) return 'E_EXIT_RANGE';
      return null;
    }
    case 'unroute':
      if (!state.items.has(a.item)) return 'E_UNKNOWN_ITEM';
      if (!nodeById.has(a.node)) return 'E_UNKNOWN_NODE';
      return null;
    case 'set_table': {
      const n = nodeById.get(a.node);
      if (!n) return 'E_UNKNOWN_NODE';
      if (n.kind !== 'DIVERT') return 'E_NODE_KIND';
      for (const [d, e] of Object.entries(a.table)) {
        if (!layout.destIds.has(d)) return 'E_UNKNOWN_DEST';
        if (e >= n.exits.length) return 'E_EXIT_RANGE';
      }
      return null;
    }
    case 'merge_policy': {
      const n = nodeById.get(a.node);
      if (!n) return 'E_UNKNOWN_NODE';
      if (n.kind !== 'MERGE') return 'E_NODE_KIND';
      if (a.policy === 'PRIORITY') {
        if (a.order.length !== n.in.length || a.order.some((s) => !n.in.includes(s))) return 'E_BAD_ORDER';
      }
      return null;
    }
    case 'segment':
      if (!segById.has(a.seg)) return 'E_UNKNOWN_SEGMENT';
      return null;
    case 'note':
      if (typeof a.text !== 'string' || a.text.length > 200) return 'E_NOTE_LIMIT';
      return null;
    default:
      return 'E_UNKNOWN_OP';
  }
}

// ---------------------------------------------------------------------------------------------
// Simplified transport: the fixture tracks positions with a maximal-consistent-move-set style
// rule so that mv/tx/dl are internally consistent with its keyframes.
function makeWorld(scenario) {
  const layout = scenario.layout;
  const segById = new Map(layout.segments.map((s) => [s.id, s]));
  const nodeById = new Map(layout.nodes.map((n) => [n.id, n]));
  const destIds = new Set(scenario.destinations.map((d) => d.id));
  const chutesOfDest = new Map(scenario.destinations.map((d) => [d.id, d.chutes]));
  const state = {
    belts: new Map(layout.segments.map((s) => [s.id, new Array(s.length).fill(0)])),
    queues: new Map(layout.nodes.filter((n) => n.kind === 'INDUCT').map((n) => [n.id, []])),
    bins: new Map(layout.nodes.filter((n) => n.kind === 'CHUTE').map((n) => [n.id, []])),
    items: new Map(), // id -> {dest, prio, hazmat, weight, due_truck, arrival, loc}
    stopped: new Set(),
    merges: new Map(), // merge id -> order (PRIORITY only)
    routes: new Map(), // `${item}|${node}` -> exit
    tables: new Map(), // node -> {dest: exit}
    faultSeg: new Map(), // seg -> [event ids]
    stuck: new Map(), // node -> [event, exit]
    faultChute: new Map(),
    lockout: new Map(),
    rr: new Map(layout.nodes.filter((n) => n.kind === 'MERGE').map((n) => [n.id, -1])),
    trucks: scenario.trucks.map((t) => [t.dest, t.index, t.departs_at]),
    announced: [],
    counters: { arrived: 0, on_time: 0, late: 0, missorted: 0, refused: 0, s1: 0, s2: 0 },
  };
  return { layout: { nodeById, segById, destIds, chutesOfDest, raw: layout }, state };
}

function running(state, segId) {
  return !state.stopped.has(segId) && !state.faultSeg.has(segId) && !state.lockout.has(segId);
}
function segStatus(state, segId) {
  if (state.lockout.has(segId)) return 'LOCKED_OUT';
  if (state.faultSeg.has(segId)) return 'FAULTED';
  if (state.stopped.has(segId)) return 'STOPPED';
  return 'RUNNING';
}

function transport(world, t) {
  const { layout, state } = world;
  const { nodeById, segById } = layout;
  const wants = new Map(); // item -> target
  const claimants = new Map(); // `${seg}` (merge out) -> [{item, inputIndex}]
  const divertDetail = new Map();

  const exitFor = (item, node) => {
    const stuck = state.stuck.get(node.id);
    if (stuck) return [stuck[1], 'DIVERT:STUCK'];
    const r = state.routes.get(`${item}|${node.id}`);
    if (r !== undefined) return [r, 'DIVERT:ITEM'];
    const table = state.tables.get(node.id);
    const it = state.items.get(item);
    if (table && table[it.dest] !== undefined) return [table[it.dest], 'DIVERT:TABLE'];
    return [node.default_exit, 'DIVERT:DEFAULT'];
  };

  for (const [segId, cells] of state.belts) {
    if (!running(state, segId)) continue;
    const seg = segById.get(segId);
    for (let i = 0; i < cells.length; i++) {
      const item = cells[i];
      if (!item) continue;
      if (i < cells.length - 1) {
        wants.set(item, { kind: 'cell', seg: segId, slot: i + 1 });
        continue;
      }
      const node = nodeById.get(seg.to);
      if (node.kind === 'PASS') {
        if (running(state, node.out)) wants.set(item, { kind: 'cell', seg: node.out, slot: 0, detail: 'PASS', from: segId });
      } else if (node.kind === 'MERGE') {
        if (running(state, node.out)) {
          if (!claimants.has(node.id)) claimants.set(node.id, []);
          claimants.get(node.id).push({ item, inputIndex: node.in.indexOf(segId), from: segId });
        }
      } else if (node.kind === 'DIVERT') {
        const [e, detail] = exitFor(item, node);
        const target = node.exits[e];
        divertDetail.set(item, { node: node.id, exit: e, detail });
        if (target && running(state, target)) wants.set(item, { kind: 'cell', seg: target, slot: 0, detail, from: segId });
      } else if (node.kind === 'CHUTE') {
        if (!state.faultChute.has(node.id)) wants.set(item, { kind: 'bin', chute: node.id, from: segId });
      }
    }
  }
  for (const [dock, q] of state.queues) {
    if (!q.length) continue;
    const node = nodeById.get(dock);
    if (running(state, node.out)) wants.set(q[0], { kind: 'cell', seg: node.out, slot: 0, detail: 'INDUCT', from: dock });
  }
  // Merge arbitration
  const mergeWinner = new Map();
  for (const [mergeId, list] of claimants) {
    const node = nodeById.get(mergeId);
    let winner = null;
    const order = state.merges.get(mergeId);
    if (order) {
      for (const sid of order) { const c = list.find((x) => x.from === sid); if (c) { winner = c; break; } }
    } else {
      const n = node.in.length;
      const start = (state.rr.get(mergeId) + 1) % n;
      for (let k = 0; k < n && !winner; k++) { const idx = (start + k) % n; winner = list.find((x) => x.inputIndex === idx) ?? null; }
    }
    if (winner) {
      wants.set(winner.item, { kind: 'cell', seg: node.out, slot: 0, detail: 'MERGE', from: winner.from, merge: mergeId, inputIndex: winner.inputIndex });
      mergeWinner.set(mergeId, winner);
    }
  }
  // Movement via memoized DFS over occupancy chains.
  const memo = new Map();
  const binAccept = new Map();
  const occupant = (w) => state.belts.get(w.seg)[w.slot];
  const moves = (item) => {
    if (memo.has(item)) return memo.get(item) === 'pending' ? true : memo.get(item);
    const w = wants.get(item);
    if (!w) { memo.set(item, false); return false; }
    memo.set(item, 'pending');
    let ok;
    if (w.kind === 'bin') {
      const bin = state.bins.get(w.chute);
      const cap = nodeById.get(w.chute).capacity;
      ok = bin.length + (binAccept.get(w.chute) ?? 0) < cap;
      if (ok) binAccept.set(w.chute, (binAccept.get(w.chute) ?? 0) + 1);
    } else {
      const occ = occupant(w);
      ok = occ === 0 ? true : moves(occ);
    }
    memo.set(item, ok);
    return ok;
  };
  const moved = [];
  for (const item of [...wants.keys()].sort((a, b) => a - b)) if (moves(item)) moved.push(item);
  // Apply: clear sources, then place.
  const rec = { mv: [], tx: [], dl: [], entered: [] };
  const src = new Map();
  for (const item of moved) src.set(item, state.items.get(item).loc);
  for (const item of moved) {
    const loc = src.get(item);
    if (loc.kind === 'seg') state.belts.get(loc.seg)[loc.slot] = 0;
    else if (loc.kind === 'queue') { const q = state.queues.get(loc.dock); q.splice(q.indexOf(item), 1); }
  }
  for (const item of moved) {
    const w = wants.get(item);
    const it = state.items.get(item);
    if (w.kind === 'bin') {
      state.bins.get(w.chute).push(item);
      it.loc = { kind: 'bin', chute: w.chute };
      const ok = nodeById.get(w.chute).dest === it.dest;
      rec.dl.push([item, w.chute, ok ? 'OK' : 'MISSORTED']);
      if (!ok) state.counters.missorted++;
    } else {
      state.belts.get(w.seg)[w.slot] = item;
      it.loc = { kind: 'seg', seg: w.seg, slot: w.slot };
      if (w.detail) {
        rec.tx.push([item, w.from, w.seg, w.detail]);
        rec.entered.push([item, w.seg]);
        if (w.detail === 'MERGE') state.rr.set(w.merge, w.inputIndex);
        if (w.detail.startsWith('DIVERT')) state.routes.delete(`${item}|${divertDetail.get(item).node}`);
      } else rec.mv.push(item);
    }
  }
  rec.mv.sort((a, b) => a - b);
  rec.tx.sort((a, b) => a[0] - b[0]);
  rec.dl.sort((a, b) => a[0] - b[0]);
  void t;
  return rec;
}

// ---------------------------------------------------------------------------------------------
function keyframeState(world, t) {
  const { state } = world;
  const belts = Object.create(null);
  for (const [segId, cells] of [...state.belts].sort((a, b) => compareCodePoints(a[0], b[0]))) {
    const list = [];
    cells.forEach((item, slot) => { if (item) list.push([slot, item]); });
    if (list.length) belts[segId] = list;
  }
  const queues = Object.create(null);
  for (const [dock, q] of state.queues) if (q.length) queues[dock] = [...q];
  const bins = Object.create(null);
  for (const [chute, b] of state.bins) if (b.length) bins[chute] = [...b];
  const items = Object.create(null);
  for (const [id, it] of state.items) items[String(id)] = [it.dest, it.prio, it.hazmat, it.weight, it.due_truck, it.arrival];
  const merges = Object.create(null);
  for (const [m, order] of state.merges) merges[m] = [...order];
  const routes = [...state.routes].map(([key, exit]) => { const [item, node] = key.split('|'); return [Number(item), node, exit]; })
    .sort((a, b) => a[0] - b[0] || compareCodePoints(a[1], b[1]) || a[2] - b[2]);
  const tables = Object.create(null);
  for (const [n, tbl] of state.tables) tables[n] = Object.assign(Object.create(null), tbl);
  const objOf = (m) => { const o = Object.create(null); for (const [k, v] of m) o[k] = Array.isArray(v) ? [...v] : v; return o; };
  return {
    t,
    belts, queues, bins, items,
    ctrl: { stopped: [...state.stopped].sort(compareCodePoints), merges, routes, tables },
    faults: { seg: objOf(state.faultSeg), stuck: objOf(state.stuck), chute: objOf(state.faultChute), lockout: objOf(state.lockout) },
    rr: objOf(state.rr),
    trucks: state.trucks.map((x) => [...x]).sort((a, b) => compareCodePoints(a[0], b[0]) || a[1] - b[1]),
    announced: [...state.announced].sort(compareCodePoints),
    counters: { ...state.counters },
  };
}

function addEvent(map, key, event) {
  const list = map.get(key) ?? [];
  list.push(event);
  list.sort(compareCodePoints);
  map.set(key, list);
}
function removeEvent(map, key, event) {
  const list = (map.get(key) ?? []).filter((e) => e !== event);
  if (list.length) map.set(key, list); else map.delete(key);
}

// Keep in step with src/replay/parse.ts (REPLAY_FORMAT) and the schema's ReplayHeader.format.
export const REPLAY_FORMAT = 'cbr/0.2';

export function generate(presetName) {
  const p = PRESETS[presetName];
  if (!p) throw new Error(`unknown preset ${presetName}`);
  const built = buildLayout(p);
  const { scenario, items } = buildScenario(p, built);
  const scenarioHash = canonicalHash(scenario);
  const controller = makeController(p, built, scenario, items);
  const world = makeWorld(scenario);
  const { layout, state } = world;
  const eventsByTick = new Map();
  for (const e of scenario.events) { if (!eventsByTick.has(e.t)) eventsByTick.set(e.t, []); eventsByTick.get(e.t).push(e); }

  const header = {
    type: 'header', format: REPLAY_FORMAT, engine_version: 'synth-0.1 (fixture generator)', rules_version: '0.1.0',
    scenario_id: scenario.id, scenario_sha256: scenarioHash,
    controller: { name: 'scripted-synthetic' }, controller_seed: 0,
    horizon: HORIZON, keyframe_every: KEYFRAME_EVERY,
    layout: scenario.layout, destinations: scenario.destinations, trucks: scenario.trucks, objectives: scenario.objectives,
  };
  const lines = [JSON.stringify(header)];
  let h = canonicalHash(header);
  let peakInSystem = 0;
  const statusSnapshot = () => {
    const snap = new Map();
    for (const s of layout.raw.segments) snap.set(`seg:${s.id}`, segStatus(state, s.id));
    for (const n of layout.raw.nodes) {
      if (n.kind === 'DIVERT') snap.set(`div:${n.id}`, state.stuck.has(n.id) ? `STUCK:${state.stuck.get(n.id)[1]}` : 'OK');
      if (n.kind === 'CHUTE') snap.set(`chute:${n.id}`, state.faultChute.has(n.id) ? 'BLOCKED' : 'OK');
      if (n.kind === 'MERGE') snap.set(`merge:${n.id}`, state.merges.has(n.id) ? `PRIORITY:${state.merges.get(n.id).join(',')}` : 'ROUND_ROBIN');
    }
    return snap;
  };
  let prevStatus = statusSnapshot();

  for (let t = 0; t < HORIZON; t++) {
    const rec = { type: 'tick', t, ev: [], act: { ok: [], rej: [] }, rf: [], mv: [], tx: [], dl: [], dep: [], st: [], vio: [], note: [] };
    const vio = [];
    // Phase 1: exogenous events
    const evs = eventsByTick.get(t) ?? [];
    const arrivals = [];
    for (const e of evs) {
      rec.ev.push(e);
      switch (e.kind) {
        case 'ARRIVAL': {
          state.counters.arrived++;
          const q = state.queues.get(e.dock);
          const cap = layout.nodeById.get(e.dock).queue_capacity;
          if (q.length >= cap) { rec.rf.push(e.item); state.counters.refused++; break; }
          q.push(e.item);
          state.items.set(e.item, { dest: e.dest, prio: e.prio, hazmat: e.hazmat, weight: e.weight, due_truck: e.due_truck, arrival: t, loc: { kind: 'queue', dock: e.dock } });
          arrivals.push(e);
          break;
        }
        case 'SEGMENT_FAULT_START': addEvent(state.faultSeg, e.seg, e.event); break;
        case 'SEGMENT_FAULT_END': removeEvent(state.faultSeg, e.seg, e.event); break;
        case 'DIVERTER_STUCK_START': state.stuck.set(e.node, [e.event, e.exit]); break;
        case 'DIVERTER_STUCK_END': state.stuck.delete(e.node); break;
        case 'CHUTE_BLOCK_START': addEvent(state.faultChute, e.chute, e.event); break;
        case 'CHUTE_BLOCK_END': removeEvent(state.faultChute, e.chute, e.event); break;
        case 'ANNOUNCE_MAINTENANCE': state.announced.push(e.event); break;
        case 'LOCKOUT_START':
          for (const s of e.segments) {
            addEvent(state.lockout, s, e.event);
            for (const item of state.belts.get(s)) if (item) { vio.push(['S1_LOTO', item, s]); state.counters.s1++; }
          }
          break;
        case 'LOCKOUT_END':
          for (const s of e.segments) removeEvent(state.lockout, s, e.event);
          state.announced = state.announced.filter((x) => x !== e.event);
          break;
        case 'TRUCK_UPDATE': {
          const tr = state.trucks.find((x) => x[0] === e.dest && x[1] === e.index);
          if (tr) tr[2] = e.departs_at;
          break;
        }
        default: throw new Error(`unknown event ${e.kind}`);
      }
    }
    // Phase 3-4: scripted actions, validation, apply
    const actions = controller(t, arrivals);
    actions.forEach((a, i) => {
      const err = validateAction(a, state, layout);
      if (err) { rec.act.rej.push([i, err, a]); return; }
      rec.act.ok.push([i, a]);
      switch (a.op) {
        case 'route': state.routes.set(`${a.item}|${a.node}`, a.exit); break;
        case 'unroute': state.routes.delete(`${a.item}|${a.node}`); break;
        case 'set_table': state.tables.set(a.node, Object.assign(Object.create(null), a.table)); break;
        case 'merge_policy': if (a.policy === 'PRIORITY') state.merges.set(a.node, [...a.order]); else state.merges.delete(a.node); break;
        case 'segment': if (a.run) state.stopped.delete(a.seg); else state.stopped.add(a.seg); break;
        case 'note': rec.note.push([a.text, a.anchor ?? null]); break;
        default: break;
      }
    });
    // Phase 5: transport
    const moved = transport(world, t);
    rec.mv = moved.mv; rec.tx = moved.tx; rec.dl = moved.dl;
    for (const [item, segId] of moved.entered) {
      const seg = layout.segById.get(segId);
      const it = state.items.get(item);
      if (it.hazmat && seg.tags.includes('no_hazmat')) { vio.push(['S1_HAZMAT_ZONE', item, segId]); state.counters.s1++; }
      if (it.weight === 'H' && seg.tags.includes('light_duty')) { vio.push(['S2_OVERWEIGHT', item, segId]); state.counters.s2++; }
    }
    // Phase 6: departures
    const departing = state.trucks.filter((x) => x[2] === t).sort((a, b) => compareCodePoints(a[0], b[0]) || a[1] - b[1]);
    for (const [dest, k] of departing) {
      const loaded = [];
      for (const chute of layout.chutesOfDest.get(dest)) {
        const bin = state.bins.get(chute);
        for (const item of bin) {
          const it = state.items.get(item);
          let outcome;
          if (it.dest !== dest) outcome = 'MANUAL';
          else if (k <= it.due_truck) { outcome = 'ON_TIME'; state.counters.on_time++; }
          else { outcome = 'LATE'; state.counters.late++; }
          loaded.push([item, outcome]);
          state.items.delete(item);
          for (const key of [...state.routes.keys()]) if (key.startsWith(`${item}|`)) state.routes.delete(key);
        }
        bin.length = 0;
      }
      loaded.sort((a, b) => a[0] - b[0]);
      rec.dep.push([dest, k, loaded]);
      state.trucks = state.trucks.filter((x) => !(x[0] === dest && x[1] === k));
    }
    // Phase 7: violations
    vio.sort(compareViolations);
    rec.vio = vio;
    // Status changes
    const now = statusSnapshot();
    for (const [key, val] of now) {
      if (prevStatus.get(key) === val) continue;
      const [kind, id] = key.split(':');
      if (kind === 'seg') rec.st.push(['seg', id, val]);
      else if (kind === 'div') rec.st.push(val === 'OK' ? ['div', id, 'OK', null] : ['div', id, 'STUCK', Number(val.split(':')[1])]);
      else if (kind === 'chute') rec.st.push(['chute', id, val]);
      else if (kind === 'merge') rec.st.push(val === 'ROUND_ROBIN' ? ['merge', id, 'ROUND_ROBIN', null] : ['merge', id, 'PRIORITY', val.slice(9).split(',')]);
    }
    rec.st.sort((a,b) => ['seg','div','chute','merge'].indexOf(a[0]) - ['seg','div','chute','merge'].indexOf(b[0]) || compareCodePoints(a[1],b[1]));
    prevStatus = now;
    // Phase 8: record
    peakInSystem = Math.max(peakInSystem, state.items.size);
    h = chainHash(h, rec);
    lines.push(JSON.stringify({ ...rec, h }));
    if ((t + 1) % KEYFRAME_EVERY === 0 || t === HORIZON - 1) {
      const kstate = keyframeState(world, t);
      const kf = { type: 'keyframe', t, state: kstate, state_hash: canonicalHash(kstate) };
      h = chainHash(h, kf);
      lines.push(JSON.stringify({ ...kf, h }));
    }
  }
  const footer = { type: 'footer', ticks: HORIZON, status: 'OK', fingerprint: h, engine_metrics: { ...state.counters, in_system_at_end: state.items.size } };
  footer.seal = footerSeal(footer);
  lines.push(JSON.stringify(footer));
  return { lines, scenario, counters: { ...state.counters, peak_in_system: peakInSystem } };
}

// ---------------------------------------------------------------------------------------------
export function compareViolations(a,b) { return compareCodePoints(a[0],b[0]) || a[1]-b[1] || compareCodePoints(a[2],b[2]); }

function main() {
  const args = process.argv.slice(2);
  const here = path.dirname(fileURLToPath(import.meta.url));
  const fixtures = path.resolve(here, '../test-fixtures');
  const demo = path.resolve(here, '../public/demo');
  const presets = args.includes('--all') ? Object.keys(PRESETS) : [args[args.indexOf('--preset') + 1] ?? 'small'];
  mkdirSync(fixtures, { recursive: true });
  mkdirSync(demo, { recursive: true });
  for (const name of presets) {
    const { lines, scenario, counters } = generate(name);
    const text = lines.join('\n') + '\n';
    const outArg = args.indexOf('--out');
    if (outArg >= 0 && !args.includes('--all')) {
      writeFileSync(args[outArg + 1], text);
      console.log(`${name}: wrote ${args[outArg + 1]} (${lines.length} records)`, counters);
      continue;
    }
    const gz = gzipSync(Buffer.from(text, 'utf8'), { level: 9 });
    writeFileSync(path.join(demo, `${scenario.id}.cbr.jsonl.gz`), gz);
    if (name === 'small') {
      writeFileSync(path.join(fixtures, `${scenario.id}.cbr.jsonl`), text);
      writeFileSync(path.join(fixtures, `${scenario.id}.scenario.json`), JSON.stringify(scenario));
    }
    console.log(`${name}: ${lines.length} records, ${text.length} bytes, ${gz.length} gz`, counters);
  }
  const s = createWriteStream; void s;
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) main();
