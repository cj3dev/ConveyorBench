import { useMemo, useRef, useState } from "react";
import { useFrame } from "@react-three/fiber";
import { playhead, useViewer } from "../store";
import { effectVisible } from "./presentation";
export type Timed<T> = T & { born: number };
/** Birth times use wall time, independent of playback rate. Scrubs show only the selected tick. */
export function useReplayEffects<T extends { t: number }>(events: T[]) {
  const byTick = useMemo(() => {
    const map = new Map<number, T[]>();
    for (const e of events) {
      const row = map.get(e.t) ?? [];
      row.push(e);
      map.set(e.t, row);
    }
    return map;
  }, [events]);
  const live = useRef<Timed<T>[]>([]),
    previous = useRef<number | null>(null);
  const [shown, setShown] = useState<Timed<T>[]>([]);
  useFrame(({ invalidate }) => {
    const t = Math.floor(playhead.tau),
      now = performance.now();
    let next = live.current.filter((e) => effectVisible(e.born, now));
    if (previous.current !== t) {
      const sequential =
        useViewer.getState().playing &&
        previous.current !== null &&
        t > previous.current &&
        t - previous.current <= 64;
      const start = sequential ? (previous.current ?? t) + 1 : t;
      if (!sequential) next = [];
      for (let at = start; at <= t; at++)
        for (const event of byTick.get(at) ?? [])
          next.push({ ...event, born: now });
      previous.current = t;
    }
    if (
      next.length !== live.current.length ||
      next.some((e, i) => e !== live.current[i])
    ) {
      live.current = next;
      setShown(next);
    }
    if (next.length) invalidate();
  });
  return shown;
}
