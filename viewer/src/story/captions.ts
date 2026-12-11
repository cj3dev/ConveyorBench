/** The caption bar: what is happening around the playhead, in one or two plain lines. */
import type { ReplayIndex } from '../replay/derive';
import type { Selection } from '../store';
import { PRIORITY, isFault, parcels, type Breakdown, type StoryEvent, type StoryEvents, type StoryKind } from './events';
import { clock } from './time';

export interface Caption {
  /** The small first line, "Minute 0:49 · safety break 1 of 17"; empty for the calm status line. */
  small: string;
  text: string;
  tone: 'calm' | 'info' | 'warn' | 'safety' | 'end';
  /** The tick of the event shown, or null for the calm line. */
  eventT: number | null;
  selection?: Selection;
}

/** An event stays in the caption for up to this many ticks after it happened, until a newer one replaces it. */
export const CAPTION_WINDOW = 45;
/** For this many ticks after it happened an event is only replaced by a more important one, not by any newer one. */
export const CAPTION_HOLD = 20;

const TONE: Readonly<Record<StoryKind, Caption['tone']>> = {
  safety: 'safety',
  warning: 'warn',
  breakdown: 'warn',
  repaired: 'info',
  'still-down': 'warn',
  stopped: 'info',
  'repair-announced': 'info',
  'repair-start': 'warn',
  'repair-end': 'info',
  'truck-delay': 'info',
  truck: 'info',
  refused: 'warn',
  missort: 'warn',
  note: 'info',
  pileup: 'warn',
  end: 'end',
};

/** Index of the last event at or before `tick`, or -1. */
function lastAtOrBefore(events: StoryEvent[], tick: number): number {
  let lo = 0;
  let hi = events.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if ((events[mid] as StoryEvent).t <= tick) lo = mid + 1;
    else hi = mid;
  }
  return lo - 1;
}

const isAbout = (e: StoryEvent, selection: Selection | null): boolean => !!selection && !!e.selection && e.selection.kind === selection.kind && e.selection.id === selection.id;

/**
 * The event the caption shows at `tick`: of the last CAPTION_HOLD ticks, the one about the selected parcel, belt, switch
 * or chute if any, else the most important one (the latest on a tie); else the latest one of the last CAPTION_WINDOW
 * ticks; else nothing.
 */
export function eventAt(story: StoryEvents, tick: number, selection: Selection | null = null): StoryEvent | null {
  const last = lastAtOrBefore(story.events, tick);
  const newest = last >= 0 ? (story.events[last] as StoryEvent) : null;
  if (!newest || newest.t <= tick - CAPTION_WINDOW) return null;
  let best: StoryEvent | null = null;
  for (let i = last; i >= 0; i--) {
    const e = story.events[i] as StoryEvent;
    if (e.t <= tick - CAPTION_HOLD) break;
    if (!best) best = e;
    else {
      const about = isAbout(e, selection);
      if (about !== isAbout(best, selection) ? about : PRIORITY[e.kind] > PRIORITY[best.kind]) best = e;
    }
  }
  return best ?? newest;
}

/** Breakdowns and repair closures in progress at `tick`. */
export const ongoingAt = (story: StoryEvents, tick: number): Breakdown[] => story.breakdowns.filter((b) => b.start <= tick && (b.end === null || tick < b.end));

/** The calm line's account of what is not running: one phrase per piece of equipment, however many conditions stop it. */
function ongoingWords(ongoing: Breakdown[]): string {
  const byEquipment = new Map<string, Breakdown[]>();
  for (const b of ongoing) {
    const list = byEquipment.get(b.what);
    if (list) list.push(b);
    else byEquipment.set(b.what, [b]);
  }
  const down: string[] = [];
  const closed: string[] = [];
  const stopped: string[] = [];
  for (const [what, list] of byEquipment) {
    const fault = list.find((b) => isFault(b.kind));
    if (fault) down.push(`${what} ${fault.kind === 'belt' ? 'is broken down' : fault.kind === 'switch' ? 'is jammed' : 'is blocked'}`);
    else if (list.some((b) => b.kind === 'repair')) closed.push(`${what} is closed for repair`);
    else stopped.push(`${what} is stopped by the program`);
  }
  const parts: string[] = [];
  if (down.length === 1) parts.push(down[0] as string);
  else if (down.length > 1) parts.push(`${down.length} breakdowns in progress`);
  if (closed.length === 1) parts.push(closed[0] as string);
  else if (closed.length > 1) parts.push(`${closed.length} belts are closed for repair`);
  if (stopped.length === 1) parts.push(stopped[0] as string);
  else if (stopped.length > 1) parts.push(`${stopped.length} belts are stopped by the program`);
  return parts.join(' · ');
}

/** The caption an event makes on its own (the running count of turned-away parcels is added by captionAt). */
export function captionOfEvent(e: StoryEvent): Caption {
  const caption: Caption = { small: `Minute ${clock(e.t)} · ${e.tag}`, text: e.text, tone: TONE[e.kind], eventT: e.t };
  if (e.selection) caption.selection = e.selection;
  return caption;
}

export function captionAt(story: StoryEvents, index: ReplayIndex, tick: number, selection: Selection | null = null): Caption {
  const e = eventAt(story, tick, selection);
  if (e) {
    const caption = captionOfEvent(e);
    if (e.kind === 'refused') caption.text += ` ${parcels(index.series.counters[tick]?.refused ?? 0)} turned away so far.`;
    return caption;
  }
  const inPlant = index.series.inSystem[tick] ?? 0;
  const ongoing = ongoingWords(ongoingAt(story, tick));
  return { small: '', text: `Minute ${clock(tick)} · ${parcels(inPlant)} in the building · ${ongoing || 'all fine'}`, tone: ongoing ? 'warn' : 'calm', eventT: null };
}
