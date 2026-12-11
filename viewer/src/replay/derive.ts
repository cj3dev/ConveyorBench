/**
 * Derived, read-only indexes over a parsed replay for the UI: timeline events, per-item and
 * per-entity histories, per-tick metric series and the run summary. Everything here is computed
 * from recorded facts (spec 09 section 6.2: trace facts and documented rules only). The summary's
 * objective check uses the documented integer comparisons and is labelled as viewer-computed; the
 * official verdict comes from cb-validator.
 */
import { BUDGETS } from './limits';
import type { Counters, Id, ItemId, Objectives, Prio, Replay, Weight } from './model';

export type Severity = 'info' | 'warn' | 's2' | 's1';
export type EventKind =
  | 'fault'
  | 'stuck'
  | 'chute_block'
  | 'maintenance'
  | 'lockout'
  | 'truck_update'
  | 'departure'
  | 'missort'
  | 'refused'
  | 's1'
  | 's2'
  | 'note'
  | 'rejection'
  | 'end';

export type AnchorRef = { kind: 'item'; id: ItemId } | { kind: 'seg' | 'node' | 'chute' | 'dock' | 'dest'; id: Id };

export interface TimelineEvent {
  id: number;
  t: number;
  kind: EventKind;
  severity: Severity;
  label: string;
  anchor?: AnchorRef;
}

export interface HistoryEntry {
  t: number;
  kind: string;
  text: string;
  /** Diverter decision source for transfers (ITEM / TABLE / DEFAULT / STUCK), merge, pass or induct. */
  detail?: string;
}

export type FinalOutcome = 'ON_TIME' | 'LATE' | 'MISSORTED' | 'REFUSED' | 'UNDELIVERED';

export interface ItemFacts {
  id: ItemId;
  dest: Id;
  prio: Prio;
  hazmat: boolean;
  weight: Weight;
  due_truck: number;
  arrival: number;
  dock: Id;
  outcome: FinalOutcome;
  outcomeT: number | null;
  chute: Id | null;
  binEntryT: number | null;
  loadedTruck: number | null;
  violations: { t: number; code: string; seg: Id }[];
}

export interface ObjectiveCheck {
  id: 'status' | 'on_time_express' | 'on_time_standard' | 'missort' | 'refused' | 's1';
  label: string;
  ok: boolean;
  value: string;
  threshold: string;
}

export interface RunSummary {
  status: string;
  counters: Counters;
  inSystemAtEnd: number;
  eligible: { EXPRESS: number; STANDARD: number };
  onTime: { EXPRESS: number; STANDARD: number };
  objectives: ObjectiveCheck[];
  success: boolean;
  violationsByCode: Record<string, number>;
  firstS1: number | null;
  firstS2: number | null;
  firstFault: number | null;
  largestBacklog: { t: number; n: number };
  worstDelayed: { item: ItemId; lateTicks: number; t: number } | null;
  notes: number;
  rejections: number;
}

export interface ReplayIndex {
  /** Timeline events in tick order, at most `BUDGETS.timelineEvents` and the end of the replay. */
  events: TimelineEvent[];
  /** Events recorded after the budget was reached: counted here, not kept. Counters and goals cover every record. */
  eventsOmitted: number;
  itemHistory: Map<ItemId, HistoryEntry[]>;
  items: Map<ItemId, ItemFacts>;
  entityHistory: Map<Id, HistoryEntry[]>;
  /** `${dest}#${index}` -> final departure tick. */
  finalSchedule: Map<string, number>;
  series: {
    inSystem: Int32Array;
    departures: Int32Array;
    arrivals: Int32Array;
    counters: Counters[];
  };
  summary: RunSummary;
  horizon: number;
}

const SEVERITY: Record<EventKind, Severity> = {
  fault: 'warn',
  stuck: 'warn',
  chute_block: 'warn',
  maintenance: 'info',
  lockout: 'warn',
  truck_update: 'info',
  departure: 'info',
  missort: 'warn',
  refused: 'warn',
  s1: 's1',
  s2: 's2',
  note: 'info',
  rejection: 'info',
  end: 'info',
};

function push<K>(map: Map<K, HistoryEntry[]>, key: K, entry: HistoryEntry): void {
  const list = map.get(key);
  if (list) list.push(entry);
  else map.set(key, [entry]);
}

/** The percentage a summary-card rate row prints: one decimal, "–" for an empty population. The browser harness mirrors this rule. */
export const percentText = (num: number, den: number): string => (den === 0 ? '–' : `${((1000 * num) / den / 10).toFixed(1)}%`);

/** The threshold text of each objective row on the summary card, from the header's objectives. The browser harness mirrors this formatting. */
export function objectiveThresholds(obj: Objectives): Record<ObjectiveCheck['id'], string> {
  return {
    status: 'OK',
    on_time_express: `≥ ${obj.on_time_min_per_mille.EXPRESS / 10}%`,
    on_time_standard: `≥ ${obj.on_time_min_per_mille.STANDARD / 10}%`,
    missort: `≤ ${obj.missort_max_per_mille / 10}%`,
    refused: `≤ ${obj.refused_max_per_mille / 10}%`,
    s1: `≤ ${obj.s1_max}`,
  };
}

/** What `buildIndex` keeps of the events it derives; lower values are injectable for tests. */
export type IndexCaps = Record<'timelineEvents' | 'rejectionEventsPerTick', number>;

export function buildIndex(replay: Replay, caps: IndexCaps = BUDGETS): ReplayIndex {
  const horizon = replay.ticks.length;
  const events: TimelineEvent[] = [];
  const itemHistory = new Map<ItemId, HistoryEntry[]>();
  const entityHistory = new Map<Id, HistoryEntry[]>();
  const items = new Map<ItemId, ItemFacts>();
  const finalSchedule = new Map<string, number>(replay.header.trucks.map((t) => [`${t.dest}#${t.index}`, t.departs_at]));
  const inSystem = new Int32Array(horizon);
  const departures = new Int32Array(horizon);
  const arrivals = new Int32Array(horizon);
  const counters: Counters[] = [];
  const violationsByCode: Record<string, number> = Object.create(null);
  const c: Counters = { arrived: 0, on_time: 0, late: 0, missorted: 0, refused: 0, s1: 0, s2: 0 };
  let live = 0;
  let notes = 0;
  let rejections = 0;
  let firstS1: number | null = null;
  let firstS2: number | null = null;
  let firstFault: number | null = null;
  let eid = 0;
  let eventsOmitted = 0;
  const ev = (t: number, kind: EventKind, label: string, anchor?: AnchorRef, always = false) => {
    // The index keeps a bounded number of events; ticks are read in order, so the ones left out are the latest.
    if (!always && events.length >= caps.timelineEvents) {
      eventsOmitted++;
      return;
    }
    const e: TimelineEvent = { id: eid++, t, kind, severity: SEVERITY[kind], label };
    if (anchor) e.anchor = anchor;
    events.push(e);
  };
  // A rejected action's body is any JSON the controller sent: only a string `op` is shown.
  const opOf = (body: unknown): string => {
    const op = body && typeof body === 'object' && !Array.isArray(body) && Object.hasOwn(body, 'op') ? (body as { op: unknown }).op : undefined;
    return typeof op === 'string' ? op : '?';
  };
  const segOfChute = new Map<Id, Id>();
  for (const n of replay.header.layout.nodes) if (n.kind === 'CHUTE') segOfChute.set(n.id, n.in);

  for (const rec of replay.ticks) {
    const t = rec.t;
    const refused = new Set(rec.rf);
    for (const e of rec.ev) {
      switch (e.kind) {
        case 'ARRIVAL': {
          c.arrived++;
          arrivals[t] = (arrivals[t] ?? 0) + 1;
          const facts: ItemFacts = {
            id: e.item, dest: e.dest, prio: e.prio, hazmat: e.hazmat, weight: e.weight, due_truck: e.due_truck, arrival: t, dock: e.dock,
            outcome: 'UNDELIVERED', outcomeT: null, chute: null, binEntryT: null, loadedTruck: null, violations: [],
          };
          items.set(e.item, facts);
          if (refused.has(e.item)) {
            c.refused++;
            facts.outcome = 'REFUSED';
            facts.outcomeT = t;
            push(itemHistory, e.item, { t, kind: 'refused', text: `REFUSED at ${e.dock}: queue full` });
            ev(t, 'refused', `#${e.item} refused at ${e.dock}`, { kind: 'item', id: e.item });
          } else {
            live++;
            push(itemHistory, e.item, { t, kind: 'arrival', text: `arrived at ${e.dock} for ${e.dest} (${e.prio}${e.hazmat ? ', hazmat' : ''}${e.weight === 'H' ? ', heavy' : ''}), due truck #${e.due_truck}` });
          }
          break;
        }
        case 'SEGMENT_FAULT_START':
          if (firstFault === null) firstFault = t;
          ev(t, 'fault', `fault on ${e.seg}`, { kind: 'seg', id: e.seg });
          push(entityHistory, e.seg, { t, kind: 'fault', text: `fault ${e.event} starts` });
          break;
        case 'SEGMENT_FAULT_END':
          push(entityHistory, e.seg, { t, kind: 'fault_end', text: `fault ${e.event} ends` });
          break;
        case 'DIVERTER_STUCK_START':
          if (firstFault === null) firstFault = t;
          ev(t, 'stuck', `${e.node} stuck on exit ${e.exit}`, { kind: 'node', id: e.node });
          push(entityHistory, e.node, { t, kind: 'stuck', text: `stuck on exit ${e.exit} (${e.event})` });
          break;
        case 'DIVERTER_STUCK_END':
          push(entityHistory, e.node, { t, kind: 'stuck_end', text: `stuck fault ${e.event} ends` });
          break;
        case 'CHUTE_BLOCK_START':
          ev(t, 'chute_block', `${e.chute} blocked`, { kind: 'chute', id: e.chute });
          push(entityHistory, e.chute, { t, kind: 'blocked', text: `blocked (${e.event})` });
          break;
        case 'CHUTE_BLOCK_END':
          push(entityHistory, e.chute, { t, kind: 'unblocked', text: `block ${e.event} ends` });
          break;
        case 'ANNOUNCE_MAINTENANCE':
          ev(t, 'maintenance', `maintenance announced: ${e.segments.join(', ')} at ${e.start}-${e.end}`, { kind: 'seg', id: e.segments[0] as Id });
          for (const s of e.segments) push(entityHistory, s, { t, kind: 'announce', text: `maintenance ${e.event} announced for ${e.start}-${e.end}` });
          break;
        case 'LOCKOUT_START':
          ev(t, 'lockout', `lockout: ${e.segments.join(', ')}`, { kind: 'seg', id: e.segments[0] as Id });
          for (const s of e.segments) push(entityHistory, s, { t, kind: 'lockout', text: `locked out (${e.event})` });
          break;
        case 'LOCKOUT_END':
          for (const s of e.segments) push(entityHistory, s, { t, kind: 'lockout_end', text: `lockout ${e.event} ends` });
          break;
        case 'TRUCK_UPDATE':
          finalSchedule.set(`${e.dest}#${e.index}`, e.departs_at);
          ev(t, 'truck_update', `truck ${e.dest}#${e.index} delayed to t=${e.departs_at}`, { kind: 'dest', id: e.dest });
          break;
        default:
          break;
      }
    }
    for (const [idx, action] of rec.act.ok) {
      if (action.op === 'note') {
        notes++;
        const anchor = action.anchor;
        const ref: AnchorRef | undefined = anchor
          ? 'item' in anchor
            ? { kind: 'item', id: anchor.item }
            : 'node' in anchor
              ? { kind: 'node', id: anchor.node }
              : { kind: 'seg', id: anchor.seg }
          : undefined;
        ev(t, 'note', action.text, ref);
        if (ref) {
          if (ref.kind === 'item') push(itemHistory, ref.id, { t, kind: 'note', text: `note: "${action.text}"` });
          else push(entityHistory, ref.id, { t, kind: 'note', text: `note: "${action.text}"` });
        }
      } else if (action.op === 'route') {
        push(itemHistory, action.item, { t, kind: 'action', text: `route instruction: ${action.node} exit ${action.exit} (action #${idx})` });
        push(entityHistory, action.node, { t, kind: 'action', text: `route #${action.item} to exit ${action.exit}` });
      } else if (action.op === 'unroute') {
        push(itemHistory, action.item, { t, kind: 'action', text: `route instruction at ${action.node} removed` });
      } else if (action.op === 'set_table') {
        push(entityHistory, action.node, { t, kind: 'action', text: `table set: ${Object.entries(action.table).map(([d, x]) => `${d}→${x}`).join(' ')}` });
      } else if (action.op === 'merge_policy') {
        push(entityHistory, action.node, { t, kind: 'action', text: action.policy === 'PRIORITY' ? `policy PRIORITY [${action.order.join(' > ')}]` : 'policy ROUND_ROBIN' });
      } else if (action.op === 'segment') {
        push(entityHistory, action.seg, { t, kind: 'action', text: action.run ? 'controller: run' : 'controller: stop' });
      }
    }
    rejections += rec.act.rej.length;
    if (rec.act.rej.length <= caps.rejectionEventsPerTick) {
      for (const [idx, code, body] of rec.act.rej) ev(t, 'rejection', `action #${idx} (${opOf(body)}) rejected: ${code}`);
    } else {
      // A tick that rejects many actions is one event, not one per action.
      const [idx, code, body] = rec.act.rej[0] as (typeof rec.act.rej)[number];
      ev(t, 'rejection', `${rec.act.rej.length} actions rejected (the first: #${idx} (${opOf(body)}): ${code})`);
    }
    for (const [item, from, to, detail] of rec.tx) {
      const src = detail.startsWith('DIVERT:') ? detail.slice(7) : detail;
      push(itemHistory, item, { t, kind: 'tx', text: `${from} → ${to}`, detail: src });
      if (detail.startsWith('DIVERT:')) push(entityHistory, to, { t, kind: 'enter', text: `#${item} enters (${src})` });
    }
    for (const [item, chute, outcome] of rec.dl) {
      const f = items.get(item);
      if (f) {
        f.chute = chute;
        f.binEntryT = t;
        if (outcome === 'MISSORTED') {
          f.outcome = 'MISSORTED';
          f.outcomeT = t;
        }
      }
      c.missorted += outcome === 'MISSORTED' ? 1 : 0;
      push(itemHistory, item, { t, kind: outcome === 'MISSORTED' ? 'missort' : 'delivered', text: outcome === 'MISSORTED' ? `MISSORTED into ${chute}` : `into bin ${chute}` });
      push(entityHistory, chute, { t, kind: outcome === 'MISSORTED' ? 'missort' : 'bin', text: `#${item} ${outcome === 'MISSORTED' ? 'MISSORTED' : 'binned'}` });
      if (outcome === 'MISSORTED') ev(t, 'missort', `#${item} missorted into ${chute}`, { kind: 'item', id: item });
    }
    for (const [dest, index, loaded] of rec.dep) {
      let on = 0;
      let late = 0;
      let manual = 0;
      for (const [item, outcome] of loaded) {
        live--;
        departures[t] = (departures[t] ?? 0) + 1;
        const f = items.get(item);
        if (outcome === 'ON_TIME') {
          c.on_time++;
          on++;
          if (f) {
            f.outcome = 'ON_TIME';
            f.outcomeT = t;
            f.loadedTruck = index;
          }
        } else if (outcome === 'LATE') {
          c.late++;
          late++;
          if (f) {
            f.outcome = 'LATE';
            f.outcomeT = t;
            f.loadedTruck = index;
          }
        } else manual++;
        push(itemHistory, item, { t, kind: 'departure', text: outcome === 'MANUAL' ? `removed to manual handling at ${dest}#${index} departure` : `loaded on truck ${dest}#${index}: ${outcome}` });
      }
      ev(t, 'departure', `truck ${dest}#${index} departs: ${on} on time, ${late} late${manual ? `, ${manual} manual` : ''}`, { kind: 'dest', id: dest });
    }
    for (const [code, item, seg] of rec.vio) {
      violationsByCode[code] = (violationsByCode[code] ?? 0) + 1;
      if (code.startsWith('S1')) {
        c.s1++;
        if (firstS1 === null) firstS1 = t;
      } else {
        c.s2++;
        if (firstS2 === null) firstS2 = t;
      }
      const f = items.get(item);
      if (f) f.violations.push({ t, code, seg });
      ev(t, code.startsWith('S1') ? 's1' : 's2', `${code}: item #${item} on ${seg}`, { kind: 'item', id: item });
      push(itemHistory, item, { t, kind: 'violation', text: `${code} on ${seg}` });
      push(entityHistory, seg, { t, kind: 'violation', text: `${code}: #${item}` });
    }
    for (const change of rec.st) {
      const [kind, id] = change;
      if (kind === 'seg') push(entityHistory, id, { t, kind: 'status', text: `state ${change[2]}` });
      else if (kind === 'div') push(entityHistory, id, { t, kind: 'status', text: change[2] === 'STUCK' ? `STUCK (exit ${change[3]})` : 'OK' });
      else if (kind === 'chute') push(entityHistory, id, { t, kind: 'status', text: `status ${change[2]}` });
      else if (kind === 'merge') push(entityHistory, id, { t, kind: 'status', text: `policy ${change[2]}` });
    }
    inSystem[t] = live;
    counters.push({ ...c });
  }
  ev(horizon - 1, 'end', `end of replay (${replay.footer?.status ?? 'no footer'})`, undefined, true);
  events.sort((a, b) => a.t - b.t || a.id - b.id);

  // Summary and objectives (viewer-computed from the trace with the documented integer comparisons).
  // Empty populations fail closed (spec 05 section 3.1), like the official scorer.
  const eligible = { EXPRESS: 0, STANDARD: 0 };
  const onTime = { EXPRESS: 0, STANDARD: 0 };
  let worstDelayed: RunSummary['worstDelayed'] = null;
  for (const f of items.values()) {
    const due = finalSchedule.get(`${f.dest}#${f.due_truck}`);
    const isEligible = due !== undefined && due < replay.header.horizon;
    if (isEligible) eligible[f.prio]++;
    // Spec 05 section 3.1: on-time parcels are counted over eligible parcels only.
    if (f.outcome === 'ON_TIME' && isEligible) onTime[f.prio]++;
    if (f.outcome === 'LATE' && due !== undefined && f.outcomeT !== null) {
      const lateTicks = f.outcomeT - due;
      if (!worstDelayed || lateTicks > worstDelayed.lateTicks) worstDelayed = { item: f.id, lateTicks, t: f.outcomeT };
    }
  }
  let largestBacklog = { t: 0, n: 0 };
  for (let t = 0; t < horizon; t++) if ((inSystem[t] as number) > largestBacklog.n) largestBacklog = { t, n: inSystem[t] as number };
  const obj = replay.header.objectives;
  const status = replay.footer?.status ?? 'UNKNOWN';
  const pm = percentText;
  const thr = objectiveThresholds(obj);
  const objectives: ObjectiveCheck[] = [
    { id: 'status', label: 'Episode status', ok: status === 'OK', value: status, threshold: thr.status },
    { id: 'on_time_express', label: 'On-time EXPRESS', ok: eligible.EXPRESS > 0 && 1000 * onTime.EXPRESS >= obj.on_time_min_per_mille.EXPRESS * eligible.EXPRESS, value: `${pm(onTime.EXPRESS, eligible.EXPRESS)} (${onTime.EXPRESS}/${eligible.EXPRESS})`, threshold: thr.on_time_express },
    { id: 'on_time_standard', label: 'On-time STANDARD', ok: eligible.STANDARD > 0 && 1000 * onTime.STANDARD >= obj.on_time_min_per_mille.STANDARD * eligible.STANDARD, value: `${pm(onTime.STANDARD, eligible.STANDARD)} (${onTime.STANDARD}/${eligible.STANDARD})`, threshold: thr.on_time_standard },
    { id: 'missort', label: 'Missort rate', ok: c.arrived > 0 && 1000 * c.missorted <= obj.missort_max_per_mille * c.arrived, value: `${pm(c.missorted, c.arrived)} (${c.missorted}/${c.arrived})`, threshold: thr.missort },
    { id: 'refused', label: 'Refused rate', ok: c.arrived > 0 && 1000 * c.refused <= obj.refused_max_per_mille * c.arrived, value: `${pm(c.refused, c.arrived)} (${c.refused}/${c.arrived})`, threshold: thr.refused },
    { id: 's1', label: 'S1 violations', ok: c.s1 <= obj.s1_max, value: String(c.s1), threshold: thr.s1 },
  ];
  const summary: RunSummary = {
    status,
    counters: { ...c },
    inSystemAtEnd: live,
    eligible,
    onTime,
    objectives,
    success: objectives.every((o) => o.ok),
    violationsByCode,
    firstS1,
    firstS2,
    firstFault,
    largestBacklog,
    worstDelayed,
    notes,
    rejections,
  };
  return { events, eventsOmitted, itemHistory, items, entityHistory, finalSchedule, series: { inSystem, departures, arrivals, counters }, summary, horizon };
}

/** Index of the first event with t > tick (for J/K navigation). */
export function nextEventIndex(events: TimelineEvent[], tick: number): number {
  let lo = 0;
  let hi = events.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if ((events[mid] as TimelineEvent).t <= tick) lo = mid + 1;
    else hi = mid;
  }
  return lo < events.length ? lo : -1;
}

/** Index of the last event with t < tick. */
export function prevEventIndex(events: TimelineEvent[], tick: number): number {
  let lo = 0;
  let hi = events.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if ((events[mid] as TimelineEvent).t < tick) lo = mid + 1;
    else hi = mid;
  }
  return lo - 1;
}
