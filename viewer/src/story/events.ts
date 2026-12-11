/**
 * What happened in a run, in plain words: the events the caption bar narrates. Built once per loaded replay from the
 * recorded facts in the replay and the viewer's index (`buildIndex`); nothing here re-simulates or re-scores.
 */
import type { ItemFacts, ReplayIndex } from '../replay/derive';
import type { Event, Id, ItemId, Replay } from '../replay/model';
import { applyAction, applyEvent, effectiveChuteStatus, effectiveDivHealth, effectiveSegStatus, initialState } from '../replay/reconstruct';
import type { Selection } from '../store';
import { cap, plantNames, type PlantNames } from './plant';
import { pillOf, statusWords } from './score';
import { clock, duration, TICKS_PER_MINUTE } from './time';

export type IconName = 'safety' | 'warning' | 'breakdown' | 'repair' | 'stop' | 'truck' | 'refused' | 'missort' | 'note' | 'pileup' | 'end' | 'start' | 'late';

export type StoryKind =
  | 'safety'
  | 'warning'
  | 'breakdown'
  | 'repaired'
  | 'still-down'
  | 'stopped'
  | 'repair-announced'
  | 'repair-start'
  | 'repair-end'
  | 'truck-delay'
  | 'truck'
  | 'refused'
  | 'missort'
  | 'note'
  | 'pileup'
  | 'end';

/** How kinds compete for the caption when several events fall in the same window (higher wins; the later one wins a tie). */
export const PRIORITY: Readonly<Record<StoryKind, number>> = {
  end: 10,
  safety: 9,
  breakdown: 7,
  pileup: 6,
  repaired: 6,
  'still-down': 6,
  'repair-start': 6,
  note: 5,
  stopped: 4,
  'repair-end': 5,
  'truck-delay': 5,
  truck: 4,
  warning: 4,
  'repair-announced': 4,
  missort: 3,
  refused: 2,
};

export interface StoryEvent {
  t: number;
  kind: StoryKind;
  icon: IconName;
  /** The caption sentence. */
  text: string;
  /** The caption's small line after the clock: "safety break 1 of 17". */
  tag: string;
  /** What the event involves: the parcel, belt, switch or chute to select on a jump. */
  selection?: Selection;
  /** Recording order, to keep same-tick events stable. */
  seq: number;
}

/** One recorded condition that stops a piece of equipment: a fault (belt, switch, chute), a repair closure or a program stop. */
export interface Breakdown {
  kind: 'belt' | 'switch' | 'chute' | 'repair' | 'stop';
  id: Id;
  start: number;
  /** Null when the recording ends before the condition does. */
  end: number | null;
  /** "belt SMain0", "switch DV1", "chute C06", "the Staff canteen bridge". */
  what: string;
  selection: Selection;
  /** The event that announced it (null for a program stop of equipment that was already down). */
  event: StoryEvent | null;
}

/** A fault on a belt, switch or chute (not a planned closure, not a program stop). */
export const isFault = (kind: Breakdown['kind']): boolean => kind === 'belt' || kind === 'switch' || kind === 'chute';

export interface Departure {
  t: number;
  dest: Id;
  index: number;
  /** Parcels loaded, on time or late. */
  onBoard: number;
  late: number;
  /** Wrongly sorted parcels taken off for manual handling. */
  manual: number;
  /** Parcels booked on this truck that were not on it: late on a later truck, wrongly sorted, turned away or never delivered. */
  missing: number;
  selection?: Selection;
  /** The event that narrates it. */
  event?: StoryEvent;
}

export interface StoryEvents {
  /** Sorted by tick, then recording order. */
  events: StoryEvent[];
  breakdowns: Breakdown[];
  departures: Departure[];
  names: PlantNames;
  /** Recorded ticks. */
  horizon: number;
  /** The shift's planned length in ticks (the header's horizon). */
  shiftTicks: number;
}

export const parcels = (n: number): string => `${n} parcel${n === 1 ? '' : 's'}`;

function safetyText(code: string, item: ItemId, seg: Id, names: PlantNames): string {
  const where = names.belt(seg);
  switch (code) {
    case 'S1_HAZMAT_ZONE':
      return `Hazardous parcel #${item} is on ${where}, a no-hazard zone.`;
    case 'S1_LOTO':
      return `Parcel #${item} is still on ${where} as it shuts down for repair: the repair crew is about to work there.`;
    case 'S2_OVERWEIGHT':
      return `Heavy parcel #${item} is on ${where}, which is for light loads only.`;
    default:
      return `Parcel #${item} breaks rule ${code} on ${where}.`;
  }
}

/**
 * A piece of equipment the captions talk about. What stops it is never kept here: it is read from the reconstruction's
 * own state (`reconstruct.ts`), so the words follow the effective status the viewer shows (run ∧ ¬fault ∧ ¬lockout).
 */
interface Equipment {
  kind: 'belt' | 'switch' | 'chute';
  id: Id;
  what: string;
  selection: Selection;
  /** When it last went from running to not running (at the end of a tick); null while it runs. */
  downSince: number | null;
}

/** What one tick did to a piece of equipment; worded only once all the tick's events and accepted actions are applied. */
interface TickChange {
  e: Equipment;
  /** Down at the start of the tick (the effective status after the previous tick). */
  wasDown: boolean;
  /** Stopped by the program at the start of the tick. */
  wasStopped: boolean;
  /** A fault on it ended during the tick. */
  faultEnded: boolean;
  /** A repair closure on it ended during the tick. */
  repairEnded: boolean;
}

const brokenWord = (kind: Equipment['kind']): string => (kind === 'belt' ? 'broken down' : kind === 'switch' ? 'jammed' : 'blocked');

function faultStartText(e: Equipment, wasDown: boolean, wasFaulted: boolean, why: string | null): string {
  if (!wasDown) {
    switch (e.kind) {
      case 'belt':
        return `${cap(e.what)} has broken down. Parcels on it are stuck until it is fixed.`;
      case 'switch':
        return `${cap(e.what)} is jammed: it pushes every parcel the same way, whatever its destination.`;
      default:
        return `${cap(e.what)} is blocked: nothing can drop into it.`;
    }
  }
  if (wasFaulted) return `Another fault hits ${e.what}, which is already ${brokenWord(e.kind)}.`;
  const broke = e.kind === 'belt' ? 'has broken down' : e.kind === 'switch' ? 'is jammed' : 'is blocked';
  return `${cap(e.what)} ${broke} (it was ${why} anyway).`;
}

function runningAgainText(e: Equipment, took: string): string {
  switch (e.kind) {
    case 'belt':
      return `${cap(e.what)} is running again after ${took}.`;
    case 'switch':
      return `${cap(e.what)} works again after ${took}.`;
    default:
      return `${cap(e.what)} is clear again after ${took}.`;
  }
}

export function truckText(d: Departure, names: PlantNames): string {
  const truck = cap(names.truck(d.dest, d.index));
  let text: string;
  if (d.onBoard === 0) {
    text = d.missing > 0 ? `${truck} leaves empty: ${parcels(d.missing)} booked on it missed it.` : `${truck} leaves empty: nothing was booked on it.`;
  } else {
    const late = d.late > 0 ? `, ${d.late} of them late` : '';
    text = d.missing > 0
      ? `${truck} leaves with ${parcels(d.onBoard)} on board${late}; ${parcels(d.missing)} booked on it missed it.`
      : `${truck} leaves with ${parcels(d.onBoard)} on board${late || ', all on time'}.`;
  }
  if (d.manual > 0) text += ` ${cap(parcels(d.manual))} in the wrong chute ${d.manual === 1 ? 'was' : 'were'} taken off by hand.`;
  return text;
}

export function storyEvents(replay: Replay, index: ReplayIndex): StoryEvents {
  const names = plantNames(replay.header.layout, replay.header.destinations);
  const summary = index.summary;
  const horizon = replay.ticks.length;
  const events: StoryEvent[] = [];
  const breakdowns: Breakdown[] = [];
  const departures: Departure[] = [];
  let seq = 0;
  const push = (t: number, kind: StoryKind, icon: IconName, tag: string, text: string, selection?: Selection): StoryEvent => {
    const e: StoryEvent = { t, kind, icon, text, tag, seq: seq++ };
    if (selection) e.selection = selection;
    events.push(e);
    return e;
  };

  // Totals for the "n of N" tags.
  let breakdownTotal = 0;
  let truckTotal = 0;
  for (const rec of replay.ticks) {
    for (const e of rec.ev) if (e.kind === 'SEGMENT_FAULT_START' || e.kind === 'DIVERTER_STUCK_START' || e.kind === 'CHUTE_BLOCK_START') breakdownTotal++;
    truckTotal += rec.dep.length;
  }
  const s1Total = summary.counters.s1;
  // Parcels booked on each truck, to count the ones that missed it.
  const booked = new Map<string, ItemFacts[]>();
  for (const f of index.items.values()) {
    const key = `${f.dest}#${f.due_truck}`;
    const list = booked.get(key);
    if (list) list.push(f);
    else booked.set(key, [f]);
  }

  const announced = new Map<Id, { start: number; end: number }>();
  const equipment = new Map<string, Equipment>();
  const open = new Map<string, Breakdown>();
  const refusedMinutes = new Set<string>();
  let s1 = 0;
  let breakdownsSeen = 0;
  let trucksSeen = 0;
  let missorts = 0;

  // The reconstruction's own fault, closure and control state, advanced by the same functions the viewer uses.
  const st = initialState(replay.header);
  const noRefusals = new Set<ItemId>();
  const faultCount = (e: Equipment): number =>
    e.kind === 'belt' ? (st.faultSeg.get(e.id)?.length ?? 0) : e.kind === 'switch' ? (st.stuck.has(e.id) ? 1 : 0) : (st.faultChute.get(e.id)?.length ?? 0);
  const lockoutsOf = (e: Equipment): Id[] => (e.kind === 'belt' ? (st.lockout.get(e.id) ?? []) : []);
  const programStopped = (e: Equipment): boolean => e.kind === 'belt' && st.stopped.has(e.id);
  const isDown = (e: Equipment): boolean =>
    e.kind === 'belt' ? effectiveSegStatus(st, e.id) !== 'RUNNING' : e.kind === 'switch' ? effectiveDivHealth(st, e.id).health !== 'OK' : effectiveChuteStatus(st, e.id) !== 'OK';
  /** "closed for repair", "broken down", "stopped by the program": the first reason, in the precedence of the effective status. */
  const downWords = (e: Equipment): string => (lockoutsOf(e).length > 0 ? 'closed for repair' : faultCount(e) > 0 ? brokenWord(e.kind) : 'stopped by the program');
  /** The latest planned end of the closures still on it, for "stays closed for repair until 12:40". */
  const closedUntil = (e: Equipment): number | null => {
    let until: number | null = null;
    for (const id of lockoutsOf(e)) {
      const w = announced.get(id);
      if (w && (until === null || w.end > until)) until = w.end;
    }
    return until;
  };

  const equip = (kind: Equipment['kind'], id: Id): Equipment => {
    const key = `${kind}|${id}`;
    let e = equipment.get(key);
    if (!e) {
      const what = kind === 'switch' ? names.node(id) : kind === 'chute' ? names.chute(id) : names.beltPart(id);
      const selection: Selection = kind === 'switch' ? { kind: 'node', id } : kind === 'chute' ? { kind: 'chute', id } : { kind: 'seg', id };
      e = { kind, id, what, selection, downSince: null };
      equipment.set(key, e);
    }
    return e;
  };
  const record = (kind: Breakdown['kind'], e: Equipment, key: string, t: number, event: StoryEvent | null) => {
    const b: Breakdown = { kind, id: e.id, start: t, end: null, what: e.what, selection: e.selection, event };
    breakdowns.push(b);
    open.set(key, b);
  };
  const close = (key: string, t: number): boolean => {
    const b = open.get(key);
    if (!b) return false;
    b.end = t;
    open.delete(key);
    return true;
  };

  /** Equipment changed in the current tick, with its state from before the tick (taken before the first change). */
  let changes = new Map<string, TickChange>();
  const touch = (kind: Equipment['kind'], id: Id): TickChange => {
    const key = `${kind}|${id}`;
    let c = changes.get(key);
    if (!c) {
      const e = equip(kind, id);
      c = { e, wasDown: isDown(e), wasStopped: programStopped(e), faultEnded: false, repairEnded: false };
      changes.set(key, c);
    }
    return c;
  };
  const faultStart = (kind: Equipment['kind'], id: Id, ev: Extract<Event, { event: Id }>, t: number) => {
    const { e } = touch(kind, id);
    const wasDown = isDown(e);
    const wasFaulted = faultCount(e) > 0;
    const why = wasDown ? downWords(e) : null;
    applyEvent(st, ev, noRefusals);
    breakdownsSeen++;
    record(kind, e, `${kind}|${ev.event}|${id}`, t, push(t, 'breakdown', 'breakdown', `breakdown ${breakdownsSeen} of ${breakdownTotal}`, faultStartText(e, wasDown, wasFaulted, why), e.selection));
  };
  const faultEnd = (kind: Equipment['kind'], id: Id, ev: Extract<Event, { event: Id }>, t: number) => {
    const c = touch(kind, id);
    applyEvent(st, ev, noRefusals);
    if (kind === 'switch') {
      // A switch holds one stuck condition: its end clears the switch, whichever start it answers (as the reconstruction does).
      for (const key of [...open.keys()]) if (key.startsWith('switch|') && key.endsWith(`|${id}`) && close(key, t)) c.faultEnded = true;
    } else if (close(`${kind}|${ev.event}|${id}`, t)) c.faultEnded = true;
  };

  /** The tick is applied: say, for each piece of equipment it changed, whether it runs again or what still stops it. */
  const settle = (t: number) => {
    for (const c of changes.values()) {
      const e = c.e;
      const down = isDown(e);
      const stopped = programStopped(e);
      const stopStarted = !c.wasStopped && stopped;
      const stopEnded = c.wasStopped && !stopped;
      if (stopEnded) close(`stop|${e.id}`, t);
      const ended = c.faultEnded || c.repairEnded || stopEnded;
      let stopEvent: StoryEvent | null = null;
      if (!down) {
        if (c.wasDown && ended) {
          const since = e.downSince ?? t;
          if (c.faultEnded) push(t, 'repaired', 'breakdown', 'breakdown fixed', runningAgainText(e, duration(t - since)), e.selection);
          else if (c.repairEnded) push(t, 'repair-end', 'repair', 'planned repair done', `${cap(e.what)} is open again after its repair.`, e.selection);
          else push(t, 'repaired', 'stop', 'started by the program', `${cap(e.what)} is running again: the program restarted it.`, e.selection);
        }
        e.downSince = null;
      } else {
        if (!c.wasDown) e.downSince = t;
        if (c.wasDown && ended) {
          const [icon, tag]: [IconName, string] = c.faultEnded ? ['breakdown', 'breakdown fixed, still down'] : c.repairEnded ? ['repair', 'planned repair done, still down'] : ['stop', 'started by the program, still down'];
          push(t, 'still-down', icon, tag, stillDownText(e, c, stopStarted), e.selection);
        } else if (!c.wasDown && e.kind === 'belt' && effectiveSegStatus(st, e.id) === 'STOPPED') {
          stopEvent = push(t, 'stopped', 'stop', 'stopped by the program', `The program has stopped ${e.what}.`, e.selection);
        }
      }
      if (stopStarted) record('stop', e, `stop|${e.id}`, t, stopEvent);
    }
    changes = new Map();
  };
  /** Something that stopped `e` ended this tick and it is still down: what ended, then what still stops it, closures first. */
  const stillDownText = (e: Equipment, c: TickChange, stopStarted: boolean): string => {
    if (!c.faultEnded && !c.repairEnded) return `The program would run ${e.what} again, but it is still ${downWords(e)}.`;
    const faults = faultCount(e);
    const closures = lockoutsOf(e).length;
    const until = closedUntil(e);
    const untilText = until === null ? '' : ` until ${clock(until)}`;
    const fixed = faults > 0 ? `One fault on ${e.what} is fixed` : `${cap(e.what)} is fixed`;
    const subject = c.faultEnded && c.repairEnded ? `${fixed} and its repair is done` : c.faultEnded ? fixed : closures > 0 ? `One repair on ${e.what} is done` : `The repair on ${e.what} is done`;
    if (closures > 0) return `${subject}, but ${c.repairEnded ? 'another repair keeps it closed' : 'it stays closed for repair'}${untilText}.`;
    if (faults > 0) return c.faultEnded ? `${subject}; ${faults === 1 ? 'another still keeps' : `${faults} others still keep`} it down.` : `${subject}, but it is still ${brokenWord(e.kind)}.`;
    return `${subject}, but the program ${stopStarted ? 'has stopped it' : 'keeps it stopped'}.`;
  };

  for (const rec of replay.ticks) {
    const t = rec.t;
    for (const e of rec.ev) {
      switch (e.kind) {
        case 'SEGMENT_FAULT_START':
          faultStart('belt', e.seg, e, t);
          break;
        case 'SEGMENT_FAULT_END':
          faultEnd('belt', e.seg, e, t);
          break;
        case 'DIVERTER_STUCK_START':
          faultStart('switch', e.node, e, t);
          break;
        case 'DIVERTER_STUCK_END':
          faultEnd('switch', e.node, e, t);
          break;
        case 'CHUTE_BLOCK_START':
          faultStart('chute', e.chute, e, t);
          break;
        case 'CHUTE_BLOCK_END':
          faultEnd('chute', e.chute, e, t);
          break;
        case 'ANNOUNCE_MAINTENANCE': {
          announced.set(e.event, { start: e.start, end: e.end });
          applyEvent(st, e, noRefusals);
          const belts = e.segments.map((s) => names.beltPart(s)).join(' and ');
          push(t, 'repair-announced', 'repair', 'planned repair announced', `Repair work is announced on ${belts} from ${clock(e.start)} to ${clock(e.end)}. Nothing may be on it when the work starts.`, { kind: 'seg', id: e.segments[0] });
          break;
        }
        case 'LOCKOUT_START': {
          const touched = e.segments.map((s) => touch('belt', s));
          applyEvent(st, e, noRefusals);
          const w = announced.get(e.event);
          for (const { e: belt } of touched) record('repair', belt, `repair|${e.event}|${belt.id}`, t, push(t, 'repair-start', 'repair', 'planned repair starts', `${cap(belt.what)} is closed for repair${w ? ` until ${clock(w.end)}` : ''}.`, belt.selection));
          break;
        }
        case 'LOCKOUT_END': {
          const touched = e.segments.map((s) => touch('belt', s));
          applyEvent(st, e, noRefusals);
          for (const c of touched) if (close(`repair|${e.event}|${c.e.id}`, t)) c.repairEnded = true;
          break;
        }
        case 'TRUCK_UPDATE': {
          const chute = names.chuteOf(e.dest);
          push(t, 'truck-delay', 'truck', 'truck delayed', `${cap(names.truck(e.dest, e.index))} is delayed: it now leaves at ${clock(e.departs_at)}.`, chute ? { kind: 'chute', id: chute } : undefined);
          break;
        }
        default:
          break;
      }
    }
    for (const [, action] of rec.act.ok) {
      if (action.op === 'segment') {
        touch('belt', action.seg);
        applyAction(st, action);
        continue;
      }
      if (action.op !== 'note') continue;
      const a = action.anchor;
      const selection: Selection | undefined = a ? ('item' in a ? { kind: 'item', id: a.item } : 'node' in a ? { kind: 'node', id: a.node } : { kind: 'seg', id: a.seg }) : undefined;
      push(t, 'note', 'note', 'the program speaks', `The program says: “${action.text}”`, selection);
    }
    settle(t);
    for (const item of rec.rf) {
      const dock = index.items.get(item)?.dock;
      if (!dock) continue;
      const key = `${dock}|${Math.floor(t / TICKS_PER_MINUTE)}`;
      if (refusedMinutes.has(key)) continue;
      refusedMinutes.add(key);
      push(t, 'refused', 'refused', 'dock full', `${cap(names.dock(dock))} is full: parcels are being turned away.`, { kind: 'node', id: dock });
    }
    for (const [item, chute, outcome] of rec.dl) {
      if (outcome !== 'MISSORTED') continue;
      missorts++;
      const dest = index.items.get(item)?.dest;
      const chuteDest = names.destOfChute(chute);
      push(t, 'missort', 'missort', `wrong chute (${missorts} so far)`, `Parcel #${item} dropped into the wrong chute: it was going to ${dest ?? 'another destination'} but landed in ${names.chute(chute)}${chuteDest ? ` (for ${chuteDest})` : ''}.`, { kind: 'item', id: item });
    }
    for (const [dest, idx, loaded] of rec.dep) {
      let on = 0;
      let late = 0;
      let manual = 0;
      for (const [, outcome] of loaded) {
        if (outcome === 'ON_TIME') on++;
        else if (outcome === 'LATE') late++;
        else manual++;
      }
      const missing = (booked.get(`${dest}#${idx}`) ?? []).filter((f) => f.outcome !== 'ON_TIME').length;
      const chute = names.chuteOf(dest);
      const d: Departure = { t, dest, index: idx, onBoard: on + late, late, manual, missing };
      if (chute) d.selection = { kind: 'chute', id: chute };
      departures.push(d);
      trucksSeen++;
      d.event = push(t, 'truck', 'truck', `truck ${trucksSeen} of ${truckTotal} leaves`, truckText(d, names), d.selection);
    }
    for (const [code, item, seg] of rec.vio) {
      if (code.startsWith('S1')) {
        s1++;
        push(t, 'safety', 'safety', `safety break ${s1} of ${s1Total}`, safetyText(code, item, seg, names), { kind: 'item', id: item });
      } else {
        push(t, 'warning', 'warning', 'safety warning (not counted in the score)', safetyText(code, item, seg, names), { kind: 'item', id: item });
      }
    }
  }

  if (summary.largestBacklog.n > 0) {
    push(summary.largestBacklog.t, 'pileup', 'pileup', 'biggest pile-up', `Biggest pile-up of the shift: ${parcels(summary.largestBacklog.n)} waiting.`);
  }
  const pill = pillOf(summary);
  const endText = summary.status === 'OK' ? `Shift over: ${pill.words}.` : `The run stopped early at ${clock(horizon)}: ${statusWords(summary.status)}. ${cap(pill.words)}.`;
  push(Math.max(horizon - 1, 0), 'end', 'end', 'end of shift', endText);

  events.sort((a, b) => a.t - b.t || a.seq - b.seq);
  return { events, breakdowns, departures, names, horizon, shiftTicks: replay.header.horizon };
}
