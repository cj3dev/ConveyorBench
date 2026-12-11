/** Time words for the simple screen. One tick is one simulated second; a shift is 60 minutes (3,600 ticks). */
export const TICKS_PER_MINUTE = 60;

/** "m:ss" for a tick: 49 -> "0:49", 3599 -> "59:59", 3600 -> "60:00". */
export function clock(tick: number): string {
  const t = Math.max(0, Math.floor(tick));
  return `${Math.floor(t / TICKS_PER_MINUTE)}:${String(t % TICKS_PER_MINUTE).padStart(2, '0')}`;
}

/** The minute the playhead is in, counted from 1 ("minute 1" covers ticks 0 to 59). */
export const minuteOf = (tick: number): number => Math.floor(Math.max(0, tick) / TICKS_PER_MINUTE) + 1;

/** How many minutes a shift of `ticks` ticks lasts (60 for the standard shift). */
export const shiftMinutes = (ticks: number): number => Math.max(1, Math.ceil(ticks / TICKS_PER_MINUTE));

/** "minute 7 of 60". */
export const minuteReadout = (tick: number, shiftTicks: number): string =>
  `minute ${Math.min(minuteOf(tick), shiftMinutes(shiftTicks))} of ${shiftMinutes(shiftTicks)}`;

/** A duration in plain words: "40 seconds", "1 minute", "4 minutes" (whole minutes from one minute up). */
export function duration(ticks: number): string {
  const t = Math.max(0, Math.round(ticks));
  if (t < TICKS_PER_MINUTE) return `${t} second${t === 1 ? '' : 's'}`;
  const m = Math.max(1, Math.round(t / TICKS_PER_MINUTE));
  return `${m} minute${m === 1 ? '' : 's'}`;
}
