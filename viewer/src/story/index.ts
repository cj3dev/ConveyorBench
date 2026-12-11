/**
 * The story module owns every plain-language string of the simple screen and the choice of its key moments:
 * titles, who played, captions, moments, goals and the clock. Components render what it returns.
 */
import type { ReplayIndex } from '../replay/derive';
import { BUDGETS } from '../replay/limits';
import type { Replay } from '../replay/model';
import type { Selection } from '../store';
import { captionOfEvent, type Caption } from './captions';
import { isFault, storyEvents, type StoryEvent, type StoryEvents } from './events';
import { keyMoments, type KeyMoment } from './moments';
import { goalsList, goalsOf, pillOf, stripOf, type Goal, type Pill } from './score';
import { runTitle } from './title';

export { AI_TAG, KNOWN_CONTROLLERS, PLAYERS, playedBy, playedByLine, playerOf, type PlayedByEntry, type Player } from './controllers';
export { CAPTION_HOLD, CAPTION_WINDOW, captionAt, captionOfEvent, eventAt, ongoingAt, type Caption } from './captions';
export { PRIORITY, isFault, parcels, storyEvents, truckText, type Breakdown, type Departure, type IconName, type StoryEvent, type StoryEvents, type StoryKind } from './events';
export { MAX_MOMENTS, MIN_MOMENTS, keyMoments, type KeyMoment, type MomentKind } from './moments';
export { cap, ordinal, plantNames, type PlantNames } from './plant';
export { STATUS_WORDS, STRIP_IDS, goalsList, goalsOf, pillOf, statusWords, stripOf, type Goal, type Pill } from './score';
export { GALLERY, STR } from './strings';
export { TICKS_PER_MINUTE, clock, duration, minuteOf, minuteReadout, shiftMinutes } from './time';
export { dayOf, runTitle, type Day } from './title';

export interface Story extends StoryEvents {
  /** The run's title as far as the file's own word goes: no day is called unseen here (see `runTitle`). */
  title: string;
  scenarioId: string;
  /** The controller's name as the replay header records it. */
  controller: string;
  moments: KeyMoment[];
  goals: Goal[];
  /** The goals, one per line, for the pill's hover text. */
  goalsText: string;
  pill: Pill;
  /** The three big numbers. */
  strip: Goal[];
  /** Ticks of the safety breaks (S1) and of the breakdown starts, for the progress bar's dots. */
  safetyTicks: number[];
  breakdownTicks: number[];
  /** The progress bar's dots: red for a safety break, amber for a breakdown, each with what to select on a click. */
  dots: BarDot[];
}

export interface BarDot {
  t: number;
  kind: 'safety' | 'breakdown';
  /** What the caption says when the dot is clicked. */
  caption: Caption;
  selection?: Selection;
  /** Marks of the same kind close by that this dot also stands for (the bar draws a bounded number of dots). */
  more?: number;
}

/**
 * The dots the bar draws: all of them up to `cap`; beyond it the shift is cut into `cap / 2` equal stretches and each
 * stretch keeps the first dot of each of the two kinds (so at most `cap` dots), which then says how many more it stands for.
 */
export function barDots(dots: readonly BarDot[], horizon: number, cap: number = BUDGETS.barDots): BarDot[] {
  if (dots.length <= cap) return [...dots];
  const width = Math.max(1, Math.ceil(Math.max(horizon, 1) / Math.max(cap >> 1, 1)));
  const kept = new Map<string, BarDot>();
  for (const d of dots) {
    const key = `${d.kind}|${Math.floor(d.t / width)}`;
    const first = kept.get(key);
    if (first) first.more = (first.more ?? 0) + 1;
    else kept.set(key, { ...d });
  }
  return [...kept.values()].sort((a, b) => a.t - b.t);
}

export function buildStory(replay: Replay, index: ReplayIndex): Story {
  const events = storyEvents(replay, index);
  const goals = goalsOf(index.summary, replay.header.objectives);
  const dots: BarDot[] = [
    ...events.events.filter((e) => e.kind === 'safety').map((e): BarDot => (e.selection ? { t: e.t, kind: 'safety', caption: captionOfEvent(e), selection: e.selection } : { t: e.t, kind: 'safety', caption: captionOfEvent(e) })),
    ...events.breakdowns.filter((b) => isFault(b.kind) && b.event).map((b): BarDot => ({ t: b.start, kind: 'breakdown', caption: captionOfEvent(b.event as StoryEvent), selection: b.selection })),
  ].sort((a, b) => a.t - b.t);
  return {
    dots: barDots(dots, replay.ticks.length),
    ...events,
    title: runTitle(replay.header.scenario_id),
    scenarioId: replay.header.scenario_id,
    controller: replay.header.controller.name,
    moments: keyMoments(index, events),
    goals,
    goalsText: goalsList(goals),
    pill: pillOf(index.summary),
    strip: stripOf(goals),
    safetyTicks: events.events.filter((e) => e.kind === 'safety').map((e) => e.t),
    breakdownTicks: events.breakdowns.filter((b) => isFault(b.kind)).map((b) => b.start),
  };
}

const cache = new WeakMap<ReplayIndex, Story>();

/** The story of a loaded replay, built once per index. */
export function storyFor(replay: Replay, index: ReplayIndex): Story {
  const hit = cache.get(index);
  if (hit) return hit;
  const story = buildStory(replay, index);
  cache.set(index, story);
  return story;
}
