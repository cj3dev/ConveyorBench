/** Persistent warning selection from the current reconstructed state only. */
import type { Replay } from "../replay/model";
import type { PlantState } from "../replay/reconstruct";
import { pointAlong, type LayoutGeometry, type Vec3 } from "./layoutGeometry";

export interface WarningSign {
  p: Vec3;
  /** Padlock (maintenance lockout) instead of the triangular warning. */
  locked: boolean;
}

/**
 * A recorded fault stays visible under a lockout: segStatus reads LOCKED_OUT by precedence, but the
 * fault event is still open in `faultSeg`. A controller STOP is neither.
 */
export function segmentSigns(state: PlantState, seg: string) {
  const status = state.segStatus.get(seg);
  const locked = status === "LOCKED_OUT";
  return {
    fault: status === "FAULTED" || (locked && state.faultSeg.has(seg)),
    locked,
  };
}

/** Expert belt label; a lockout over an open fault names both. */
export function beltStatusText(seg: string, status: string, fault: boolean) {
  if (status === "LOCKED_OUT" && fault) return `[LOCK] [FAULT] ${seg} / LOCKED OUT + FAULTED`;
  const tag = status === "LOCKED_OUT" ? "[LOCK]" : status === "FAULTED" ? "[FAULT]" : "[STOP]";
  return `${tag} ${seg} / ${status.replace("_", " ")}`;
}

/** Separation of the warning and the padlock on one belt (sign width is 2.5). */
const PAIR_OFFSET = 1.5;

/** Only faults, stuck switches and blocked chutes warn; lockouts show a padlock. */
export function warningSigns(
  state: PlantState,
  geo: LayoutGeometry,
  nodes: Replay["header"]["layout"]["nodes"],
): WarningSign[] {
  const out: WarningSign[] = [];
  for (const seg of geo.segments.values()) {
    const { fault, locked } = segmentSigns(state, seg.id);
    const mid = seg.length / 2,
      shift = fault && locked ? PAIR_OFFSET : 0;
    if (fault)
      out.push({ p: pointAlong(seg, Math.max(0, mid - shift)), locked: false });
    if (locked)
      out.push({
        p: pointAlong(seg, Math.min(seg.length, mid + shift)),
        locked: true,
      });
  }
  for (const node of nodes) {
    const p = geo.nodePos.get(node.id);
    if (!p) continue;
    if (state.divHealth.get(node.id)?.health === "STUCK")
      out.push({ p, locked: false });
    if (state.chuteStatus.get(node.id) === "BLOCKED")
      out.push({
        p: [p[0] + (geo.binDisplay.get(node.id)?.x ?? 0), p[1], p[2]],
        locked: false,
      });
  }
  return out;
}
