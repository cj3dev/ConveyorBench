/**
 * Frame source for presentation: the state at floor(tau) and at floor(tau)+1, so the scene can
 * interpolate positions (spec 09 section 6.1). Interpolation is presentation only; both states are
 * reconstructed from recorded deltas and nothing flows back.
 */
import type { Replay } from './model';
import { Reconstructor, applyTick, cloneState, indexLayout, type LayoutIndex, type PlantState } from './reconstruct';

export interface Frame {
  /** Integer tick whose state is `state`. */
  t: number;
  /** Fraction of the way from `state` (tick t) to `next` (tick t+1), in [0, 1). */
  frac: number;
  state: PlantState;
  /** State after tick t+1, or null at the end of the replay. */
  next: PlantState | null;
}

export class FrameSource {
  private readonly recon: Reconstructor;
  private readonly lx: LayoutIndex;
  private a: PlantState | null = null;
  private b: PlantState | null = null;

  constructor(readonly replay: Replay) {
    this.recon = new Reconstructor(replay);
    this.lx = indexLayout(replay.header.layout);
  }

  get horizon(): number {
    return this.replay.ticks.length;
  }

  private nextOf(state: PlantState): PlantState | null {
    const rec = this.replay.ticks[state.t + 1];
    if (!rec) return null;
    const n = cloneState(state);
    applyTick(n, rec, this.lx, this.recon.warnings);
    return n;
  }

  /** Reconstructed, read-only state at integer tick t (the Reconstructor's cursor). */
  stateAt(t: number): PlantState {
    return this.recon.stateAt(t);
  }

  frameAt(tau: number): Frame {
    const maxT = this.horizon - 1;
    if (maxT < 0) return {t:-1, frac:0, state:this.recon.stateAt(-1), next:null};
    const clamped = Math.min(Math.max(tau, 0), maxT);
    const t = Math.floor(clamped);
    const frac = t >= maxT ? 0 : clamped - t;
    if (this.a && this.a.t === t) {
      return { t, frac, state: this.a, next: this.b };
    }
    if (this.a && this.b && this.b.t === t) {
      this.a = this.b;
      this.b = this.nextOf(this.a);
    } else {
      this.a = cloneState(this.recon.stateAt(t));
      this.b = this.nextOf(this.a);
    }
    return { t, frac, state: this.a, next: this.b };
  }
}
