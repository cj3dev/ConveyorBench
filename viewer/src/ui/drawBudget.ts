/**
 * What is drawn from an index that holds more than the page should draw (audit IN-04): timeline markers and inspector
 * history rows are DOM nodes, and a replay within its parse budgets can still hold hundreds of thousands of events.
 * Nothing is dropped from the data; the screen draws a bounded number of nodes and says when it groups or leaves out.
 */
import type { EventKind, Severity, TimelineEvent } from '../replay/derive';
import { BUDGETS } from '../replay/limits';

export interface Marker {
  key: string;
  t: number;
  kind: EventKind;
  severity: Severity;
  /** The hover: one event's text, or what a grouped marker stands for. */
  title: string;
  /** How many events the marker stands for. */
  count: number;
  /** The event a click jumps to: the most severe of the group, the earliest among equals. */
  event: TimelineEvent;
}

export interface LaneMarkers {
  markers: Marker[];
  total: number;
  grouped: boolean;
}

const RANK: Record<Severity, number> = { info: 0, warn: 1, s2: 2, s1: 3 };

/**
 * The markers of one timeline lane: one per event up to `cap`; beyond it the lane is cut into at most `cap` equal
 * stretches of time and each stretch with events gets one marker, drawn as its most severe event.
 */
export function laneMarkers(events: readonly TimelineEvent[], max: number, cap: number = BUDGETS.timelineMarkers): LaneMarkers {
  if (events.length <= cap) {
    return { markers: events.map((e) => ({ key: `e${e.id}`, t: e.t, kind: e.kind, severity: e.severity, title: `t=${e.t}: ${e.label}`, count: 1, event: e })), total: events.length, grouped: false };
  }
  const width = Math.max(1, Math.ceil((max + 1) / Math.max(cap, 1)));
  const buckets = new Map<number, Marker>();
  for (const e of events) {
    const b = Math.min(Math.max(Math.floor(e.t / width), 0), Math.max(cap, 1) - 1);
    const m = buckets.get(b);
    if (!m) buckets.set(b, { key: `g${b}`, t: e.t, kind: e.kind, severity: e.severity, title: '', count: 1, event: e });
    else {
      m.count++;
      if (RANK[e.severity] > RANK[m.severity]) Object.assign(m, { t: e.t, kind: e.kind, severity: e.severity, event: e });
    }
  }
  const markers = [...buckets.entries()].sort((a, b) => a[0] - b[0]).map(([b, m]) => {
    const one = `t=${m.event.t}: ${m.event.label}`;
    m.title = m.count === 1 ? one : `t=${b * width}–${Math.min(b * width + width - 1, max)}: ${m.count} events grouped; drawn as the most severe one (${one})`;
    return m;
  });
  return { markers, total: events.length, grouped: true };
}

export interface HistoryWindow<T> {
  rows: readonly T[];
  /** Entries not listed before and after the rows. */
  before: number;
  after: number;
}

/** The rows of a history list: all of them up to `cap`; beyond it the `cap` entries around the playhead. */
export function historyWindow<T extends { t: number }>(entries: readonly T[], tick: number, cap: number = BUDGETS.historyRows): HistoryWindow<T> {
  if (entries.length <= cap) return { rows: entries, before: 0, after: 0 };
  // Entries are in tick order: the first one after the playhead.
  let lo = 0;
  let hi = entries.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if ((entries[mid] as T).t <= tick) lo = mid + 1;
    else hi = mid;
  }
  const start = Math.min(Math.max(lo - (cap >> 1), 0), entries.length - cap);
  return { rows: entries.slice(start, start + cap), before: start, after: entries.length - start - cap };
}
