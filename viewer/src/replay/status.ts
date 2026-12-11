/**
 * Presentation-only item status (spec 09 section 3.2): on track / at risk / late / missorted.
 * Derived from the reconstructed state's current truck schedule and the recorded bin entries;
 * it never feeds back into state.
 */
import type { ItemId } from './model';
import type { PlantState } from './reconstruct';
import type { ReplayIndex } from './derive';

export type ItemStatus = 'on_track' | 'at_risk' | 'late' | 'missorted';

/** Slack below which an item is shown as at risk (ticks). Matches the documented S_min of 120. */
export const AT_RISK_SLACK = 120;

export function dueTick(state: PlantState, item: ItemId): number | null {
  const info = state.items.get(item);
  if (!info) return null;
  const at = state.trucks.get(`${info.dest}#${info.due_truck}`);
  return at === undefined ? null : at;
}

export function itemStatus(state: PlantState, index: ReplayIndex | null, item: ItemId): ItemStatus {
  const facts = index?.items.get(item);
  if (facts && facts.outcome === 'MISSORTED' && facts.outcomeT !== null && facts.outcomeT <= state.t) return 'missorted';
  const due = dueTick(state, item);
  if (due === null) return 'late'; // the booked truck has already departed (or is unknown)
  const slack = due - state.t;
  if (slack < 0) return 'late';
  // Recorded `dl` OK into the bin it sits in: spec 03 section 3.5 loads it on the booked truck's
  // departure, so it is certain to be on time while that truck is still pending.
  const loc = state.loc.get(item);
  if (loc?.kind === 'bin' && facts && facts.chute === loc.chute && facts.outcome !== 'MISSORTED') return 'on_track';
  if (slack < AT_RISK_SLACK) return 'at_risk';
  return 'on_track';
}

/** Okabe-Ito derived, colour-blind-safe palette (spec 09 section 3.2). */
export const STATUS_COLORS: Record<ItemStatus, string> = {
  on_track: '#f1e7d0',
  at_risk: '#e69f00',
  late: '#d55e00',
  missorted: '#cc79a7',
};

export const DEST_PALETTE = ['#56b4e9', '#009e73', '#f0e442', '#0072b2', '#e69f00', '#cc79a7', '#d55e00', '#999999', '#8dd3c7', '#bebada', '#fb8072', '#80b1d3', '#fdb462', '#b3de69', '#fccde5', '#bc80bd', '#ccebc5', '#ffed6f', '#1b9e77', '#7570b3'];

export function destColor(destIds: readonly string[], dest: string): string {
  const i = destIds.indexOf(dest);
  return DEST_PALETTE[(i < 0 ? 0 : i) % DEST_PALETTE.length] as string;
}
