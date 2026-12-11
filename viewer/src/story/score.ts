/**
 * The six goals of a shift in plain words, the result pill and the three big numbers. Whether a goal is met comes
 * from the summary card's own objective checks (`buildIndex`, the documented integer comparisons), never recomputed.
 */
import { objectiveThresholds, percentText, type ObjectiveCheck, type RunSummary } from '../replay/derive';
import type { Objectives } from '../replay/model';

export interface Goal {
  id: ObjectiveCheck['id'];
  /** "Express parcels on time". */
  label: string;
  /** The label of a score box: "express on time". */
  short: string;
  value: string;
  /** "at least 98%", "at most 0.5%", "none", "yes". */
  goal: string;
  /** The label of a score box with its goal: "express on time (goal: at least 98%)". */
  caption: string;
  met: boolean;
}

export interface Pill {
  /** "All 6 goals met" or "3 of 6 goals met"; the pill draws a check or a cross beside it. */
  text: string;
  /** The same inside a sentence: "all 6 goals met", "3 of 6 goals met". */
  words: string;
  met: number;
  total: number;
  allMet: boolean;
}

/** A `Map`, not a plain object: the status is read from the replay's footer. */
export const STATUS_WORDS: ReadonlyMap<string, string> = new Map([
  ['OK', 'the program ran the whole shift'],
  ['CONTROLLER_CRASH', 'the program crashed'],
  ['CONTROLLER_TIMEOUT', 'the program took too long to answer'],
  ['PROTOCOL_ERROR', 'the program sent something the factory could not understand'],
  ['RESOURCE_LIMIT', 'the program used more computer resources than allowed'],
  ['EVAL_INFRA_ERROR', "the test rig failed (not the program's fault)"],
]);

export const statusWords = (status: string): string => STATUS_WORDS.get(status) ?? `the run ended with status ${status}`;

const atLeast = (threshold: string) => `at least ${threshold.replace(/^≥\s*/, '')}`;
const atMost = (threshold: string) => `at most ${threshold.replace(/^≤\s*/, '')}`;

export function goalsOf(summary: RunSummary, objectives: Objectives): Goal[] {
  const ok = new Map(summary.objectives.map((o) => [o.id, o.ok]));
  const met = (id: ObjectiveCheck['id']) => ok.get(id) === true;
  const thr = objectiveThresholds(objectives);
  const c = summary.counters;
  const goal = (id: ObjectiveCheck['id'], label: string, short: string, value: string, target: string): Goal => ({ id, label, short, value, goal: target, caption: `${short} (goal: ${target})`, met: met(id) });
  return [
    goal('status', 'The program ran the whole shift', 'ran the whole shift', summary.status === 'OK' ? 'yes' : `no: ${statusWords(summary.status)}`, 'yes'),
    goal('on_time_express', 'Express parcels on time', 'express on time', percentText(summary.onTime.EXPRESS, summary.eligible.EXPRESS), atLeast(thr.on_time_express)),
    goal('on_time_standard', 'Standard parcels on time', 'standard on time', percentText(summary.onTime.STANDARD, summary.eligible.STANDARD), atLeast(thr.on_time_standard)),
    goal('missort', 'Parcels in the wrong chute', 'wrong chute', percentText(c.missorted, c.arrived), atMost(thr.missort)),
    goal('refused', 'Parcels turned away at a full dock', 'turned away', percentText(c.refused, c.arrived), atMost(thr.refused)),
    goal('s1', 'Safety breaks', 'safety breaks', String(c.s1), objectives.s1_max === 0 ? 'none' : atMost(thr.s1)),
  ];
}

export function pillOf(summary: RunSummary): Pill {
  const total = summary.objectives.length;
  const met = summary.objectives.filter((o) => o.ok).length;
  const allMet = total > 0 && met === total;
  const words = allMet ? `all ${total} goals met` : `${met} of ${total} goals met`;
  return { text: allMet ? `All ${total} goals met` : words, words, met, total, allMet };
}

/** The three goals the score strip shows, in order. */
export const STRIP_IDS: readonly ObjectiveCheck['id'][] = ['on_time_express', 'missort', 's1'];
export const stripOf = (goals: Goal[]): Goal[] => goals.filter((g) => STRIP_IDS.includes(g.id));

/** One line per goal for the pill's hover text. */
export const goalsList = (goals: Goal[]): string => goals.map((g) => `${g.met ? '✓' : '✗'} ${g.label}: ${g.value} (goal: ${g.goal})`).join('\n');
