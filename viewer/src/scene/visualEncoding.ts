/** Presentation choices only: inputs must be recorded state, never predicted outcomes. */
export function labelForMode(
  label: { text: string; simpleText?: string; simpleOnly?: boolean },
  mode: 'simple' | 'expert',
): string | null {
  return mode === 'simple' ? (label.simpleText ?? null) : label.simpleOnly ? null : label.text;
}

/** Parcel decal bits, decoded by the parcel shader and the mark atlas in Items.tsx. */
export const FLAG_HAZMAT = 1;
export const FLAG_HEAVY = 2;
export const FLAG_EXPRESS = 4;
export function parcelFlags(info: { hazmat: boolean; weight: string; prio: string }) {
  return (info.hazmat ? FLAG_HAZMAT : 0) + (info.weight === "H" ? FLAG_HEAVY : 0) + (info.prio === "EXPRESS" ? FLAG_EXPRESS : 0);
}

export const TRUCK_LEAVE_SECONDS = 1.25;
export const TRUCK_FADE_SECONDS = 1.25;
export type TruckPose = { offset: number; opacity: number; phase: 'docked' | 'departing' | 'appearing' };

/**
 * Schematic dock presentation around an observed departure. The replay records the departure and
 * which trucks are still due, never an arrival, so the departing truck drives off and the next
 * pending one fades in at the bay; nothing drives in.
 */
export function truckPose(hasNext: boolean, departureAge: number | null, reduced: boolean): TruckPose | null {
  if (reduced || departureAge === null || departureAge >= TRUCK_LEAVE_SECONDS + TRUCK_FADE_SECONDS)
    return hasNext ? { offset: 0, opacity: 1, phase: 'docked' } : null;
  if (departureAge < TRUCK_LEAVE_SECONDS)
    return { offset: -12 * (departureAge / TRUCK_LEAVE_SECONDS) ** 2, opacity: 1, phase: 'departing' };
  return hasNext
    ? { offset: 0, opacity: (departureAge - TRUCK_LEAVE_SECONDS) / TRUCK_FADE_SECONDS, phase: 'appearing' }
    : null;
}
