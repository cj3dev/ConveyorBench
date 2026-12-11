/** The key moments of a run: five to eight rows a first-time viewer can click through. */
import type { ReplayIndex } from '../replay/derive';
import type { Selection } from '../store';
import { captionOfEvent, type Caption } from './captions';
import { isFault, parcels, type Departure, type IconName, type StoryEvent, type StoryEvents } from './events';
import { ordinal } from './plant';
import { pillOf, statusWords } from './score';
import { clock, duration } from './time';

export type MomentKind = 'start' | 'safety' | 'warning' | 'breakdown' | 'repair' | 'pileup' | 'truck' | 'late' | 'end';

export interface KeyMoment {
  /** Distinct per moment, stable across renders: "breakdown@2172". */
  key: string;
  /** The time shown; the end of a completed shift shows the shift's length ("60:00"), one past the last tick. */
  t: number;
  /** Where clicking the row takes the playhead. */
  seekTo: number;
  kind: MomentKind;
  icon: IconName;
  label: string;
  /** What the caption says for this moment itself (not whatever else happened around its tick). */
  caption: Caption;
  /** The parcel, belt, switch or chute involved, selected on the jump; nothing for the pile-up and the shift's end. */
  selection?: Selection;
}
type Draft = Omit<KeyMoment, 'key'>;

export const MIN_MOMENTS = 5;
export const MAX_MOMENTS = 8;

const BREAKDOWN_LABEL = { belt: 'A belt breaks down', switch: 'A switch jams', chute: 'A chute gets blocked', repair: 'A belt closes for planned repair', stop: 'The program stops a belt' } as const;
/** Same-tick order: what started the moment comes before what it led to. */
const ORDER: Record<MomentKind, number> = { start: 0, breakdown: 1, repair: 1, safety: 2, warning: 3, pileup: 4, truck: 5, late: 6, end: 7 };

const worstDeparture = (departures: Departure[]): Departure | null =>
  departures.reduce<Departure | null>((worst, d) => (!worst || d.missing > worst.missing || (d.missing === worst.missing && d.late > worst.late) ? d : worst), null);

export function keyMoments(index: ReplayIndex, story: StoryEvents): KeyMoment[] {
  const summary = index.summary;
  const last = Math.max(story.horizon - 1, 0);
  const pill = pillOf(summary);
  const chosen: KeyMoment[] = [];
  const add = (m: Draft) => {
    if (!chosen.some((c) => c.seekTo === m.seekTo && c.kind === m.kind)) chosen.push({ key: `${m.kind}@${m.seekTo}`, ...m });
  };
  const eventCaption = (e: StoryEvent | null | undefined, fallback: Caption): Caption => (e ? captionOfEvent(e) : fallback);
  const plain = (t: number, tag: string, text: string, tone: Caption['tone'], selection?: Selection): Caption => {
    const caption: Caption = { small: `Minute ${clock(t)} · ${tag}`, text, tone, eventT: t };
    if (selection) caption.selection = selection;
    return caption;
  };

  // The end of the shift and its result, always.
  const endEvent = story.events.find((e) => e.kind === 'end');
  if (summary.status === 'OK') add({ t: story.horizon, seekTo: last, kind: 'end', icon: 'end', label: `Shift ends: ${pill.words}`, caption: eventCaption(endEvent, plain(last, 'end of shift', `Shift over: ${pill.words}.`, 'end')) });
  else add({ t: last, seekTo: last, kind: 'end', icon: 'end', label: `Run stops early: ${statusWords(summary.status)}`, caption: eventCaption(endEvent, plain(last, 'end of shift', `The run stopped early: ${statusWords(summary.status)}.`, 'end')) });
  // The first safety break.
  const firstSafety = story.events.find((e) => e.kind === 'safety');
  if (firstSafety) {
    const n = summary.counters.s1;
    add({ t: firstSafety.t, seekTo: firstSafety.t, kind: 'safety', icon: 'safety', label: n > 1 ? `First safety break (${n} in all)` : 'The only safety break', caption: captionOfEvent(firstSafety), selection: firstSafety.selection });
  }
  // The biggest pile-up.
  const pile = summary.largestBacklog;
  const pileEvent = story.events.find((e) => e.kind === 'pileup');
  if (pile.n > 0) add({ t: pile.t, seekTo: pile.t, kind: 'pileup', icon: 'pileup', label: `Biggest pile-up: ${parcels(pile.n)} waiting`, caption: eventCaption(pileEvent, plain(pile.t, 'biggest pile-up', `Biggest pile-up of the shift: ${parcels(pile.n)} waiting.`, 'warn')) });
  // The worst truck departure: the one most booked parcels missed, then the one with most late parcels on it.
  const worst = worstDeparture(story.departures);
  if (worst && (worst.missing > 0 || worst.late > 0)) {
    add({ t: worst.t, seekTo: worst.t, kind: 'truck', icon: 'truck', label: worst.missing > 0 ? `Worst truck: ${parcels(worst.missing)} missed it` : `Worst truck: ${parcels(worst.late)} on it late`, caption: eventCaption(worst.event, plain(worst.t, 'worst truck', `${parcels(worst.missing)} missed this truck.`, 'warn', worst.selection)), selection: worst.selection });
  }
  // The most delayed parcel, when it finally leaves.
  const delayed = summary.worstDelayed;
  if (delayed) {
    const facts = index.items.get(delayed.item);
    const truck = facts && facts.loadedTruck !== null ? `, on the ${ordinal(facts.loadedTruck + 1)} truck to ${facts.dest}` : '';
    const selection: Selection = { kind: 'item', id: delayed.item };
    add({ t: delayed.t, seekTo: delayed.t, kind: 'late', icon: 'late', label: `Most delayed parcel: ${duration(delayed.lateTicks)} late`, caption: plain(delayed.t, 'most delayed parcel', `Parcel #${delayed.item} finally leaves ${duration(delayed.lateTicks)} late${truck}.`, 'warn', selection), selection });
  }
  // Each breakdown, in order, while there is room (planned closures and program stops are not breakdowns).
  for (const b of story.breakdowns) {
    if (!isFault(b.kind)) continue;
    if (chosen.length >= MAX_MOMENTS) break;
    add({ t: b.start, seekTo: b.start, kind: 'breakdown', icon: 'breakdown', label: BREAKDOWN_LABEL[b.kind], caption: eventCaption(b.event, plain(b.start, 'breakdown', `${BREAKDOWN_LABEL[b.kind]}: ${b.what}.`, 'warn', b.selection)), selection: b.selection });
  }
  // A quiet shift still gets five rows.
  const first = story.departures[0];
  const lastTruck = story.departures[story.departures.length - 1];
  const repair = story.breakdowns.find((b) => b.kind === 'repair');
  const warning = story.events.find((e) => e.kind === 'warning');
  const truckCaption = (d: Departure, tag: string) => eventCaption(d.event, plain(d.t, tag, `A truck to ${d.dest} leaves.`, 'info', d.selection));
  const fillers: (Draft | null)[] = [
    { t: 0, seekTo: 0, kind: 'start', icon: 'start', label: 'Shift starts', caption: plain(0, 'start of shift', 'The shift starts: the first parcels arrive at the docks.', 'info') },
    first ? { t: first.t, seekTo: first.t, kind: 'truck', icon: 'truck', label: 'First truck leaves', caption: truckCaption(first, 'first truck'), selection: first.selection } : null,
    repair ? { t: repair.start, seekTo: repair.start, kind: 'repair', icon: 'repair', label: BREAKDOWN_LABEL.repair, caption: eventCaption(repair.event, plain(repair.start, 'planned repair starts', `${BREAKDOWN_LABEL.repair}: ${repair.what}.`, 'warn', repair.selection)), selection: repair.selection } : null,
    warning ? { t: warning.t, seekTo: warning.t, kind: 'warning', icon: 'warning', label: 'First safety warning', caption: captionOfEvent(warning), selection: warning.selection } : null,
    lastTruck && story.departures.length > 1 ? { t: lastTruck.t, seekTo: lastTruck.t, kind: 'truck', icon: 'truck', label: 'Last truck leaves', caption: truckCaption(lastTruck, 'last truck'), selection: lastTruck.selection } : null,
  ];
  for (const m of fillers) {
    if (chosen.length >= MIN_MOMENTS) break;
    if (m) add(m);
  }

  chosen.sort((a, b) => a.t - b.t || ORDER[a.kind] - ORDER[b.kind]);
  return chosen;
}
