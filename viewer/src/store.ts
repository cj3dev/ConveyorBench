/**
 * Viewer store (zustand). Holds the loaded replay, its derived index, integrity verdicts and all
 * UI state. The playhead's fractional time lives in `playhead` (mutable, read every frame by the
 * scene); the integer `tick` in the store drives the DOM.
 */
import { create } from 'zustand';
import { buildIndex, nextEventIndex, prevEventIndex, type ReplayIndex } from './replay/derive';
import { FrameSource } from './replay/frames';
import { LIMITS } from './replay/limits';
import type { Replay } from './replay/model';
import type { ChainResult } from './replay/parse';
import type { KeyframeVerification } from './replay/reconstruct';
import type { WorkerRequest, WorkerResponse } from './replay/worker';
import type { Caption } from './story/captions';
import { resolveReplayUrl } from './replay/resolve-url';
import { LOCAL_RECORD, PENDING_RECORD, checkRecord, lookupGalleryEntry, type RecordCheck, type ReplayDigests } from './record';
import { INCOMPLETE, NOT_RUN, VERIFIED, chainOutcome, keyframeOutcome, type VerificationOutcome } from './replay/verification';

export type Selection = { kind: 'item'; id: number } | { kind: 'seg' | 'node' | 'chute'; id: string };
export type ColorMode = 'status' | 'destination';
export type ViewMode = '3d' | 'top';
/** Who the screen is for: `simple` (plain language, the default) or `expert` (every panel). */
export type UiMode = 'simple' | 'expert';
export type LoadPhase = 'idle' | 'loading' | 'ready' | 'error';
export const SPEEDS = [0.25, 0.5, 1, 2, 4, 8, 16, 32, 64] as const;

export interface Integrity {
  chain: ChainResult | null;
  keyframes: KeyframeVerification | null;
}

/** Fractional playback time in ticks. Mutated by the animation loop; read by the scene each frame. */
export const playhead = { tau: 0 };

/**
 * The moment the viewer clicked on the simple screen (a key-moment row or a dot on the bar): while the playhead stands at
 * its tick, the caption tells about it and its row stays highlighted, whatever else happened around that tick. It lives
 * in the store, so a switch to the expert view and back keeps it; it belongs to the replay it was made on and is dropped
 * when the playhead moves or another replay or file is opened.
 */
export interface PinnedMoment {
  key: string;
  seekTo: number;
  caption: Caption;
  /** The replay the moment belongs to (identity). */
  replay: Replay;
}

export interface ViewerState {
  /** The link being shown; null for a file the user opened, and before anything is loaded. */
  replayUrl: string | null;
  /** The name of the file the user opened; null for a link. A file has no link: the address bar cannot reopen it. */
  localFile: string | null;
  phase: LoadPhase;
  progress: string;
  error: string | null;
  /** What verification concluded when the replay was refused (null otherwise); the badge shows this, never `error`. */
  refusal: VerificationOutcome | null;
  replay: Replay | null;
  index: ReplayIndex | null;
  frames: FrameSource | null;
  integrity: Integrity;
  /**
   * Whether the loaded bytes are the ones the gallery lists. `integrity` only says that a file agrees with itself; this is
   * the only thing that vouches for what a file says about itself (who played, which day). Final once `phase` is `ready`.
   */
  record: RecordCheck;
  bytes: number;
  horizon: number;
  tick: number;
  playing: boolean;
  speed: number;
  colorMode: ColorMode;
  viewMode: ViewMode;
  uiMode: UiMode;
  reducedMotion: boolean;
  selection: Selection | null;
  summaryOpen: boolean;
  pinned: PinnedMoment | null;

  load: (url: string) => void;
  /** Open a file from this computer: the same bounded, verified pipeline as a link, in the same worker. */
  loadFile: (file: File) => void;
  /** Refuse something that cannot be opened as one replay (several dropped files): the load in flight is cancelled. */
  refuseFile: (name: string, reason: string) => void;
  loadText: (text: string, name: string) => void;
  seek: (t: number) => void;
  step: (delta: number) => void;
  play: () => void;
  pause: () => void;
  togglePlay: () => void;
  setSpeed: (speed: number) => void;
  speedStep: (direction: 1 | -1) => void;
  jumpEvent: (direction: 1 | -1) => void;
  select: (sel: Selection | null) => void;
  /** Pin a clicked moment of the loaded replay at its tick (seek there first). */
  pin: (moment: Omit<PinnedMoment, 'replay'>) => void;
  setColorMode: (m: ColorMode) => void;
  setViewMode: (m: ViewMode) => void;
  setUiMode: (m: UiMode) => void;
  setReducedMotion: (on: boolean) => void;
  setSummaryOpen: (open: boolean) => void;
  /** Used by the animation loop: publish the integer tick when it changes. */
  publishTick: (t: number) => void;
}

let worker: Worker | null = null;
let cancelLoad: (() => void) | null = null;

/** The store from the moment a load starts: nothing of the previous replay survives. */
const loadingState = (replayUrl: string | null, localFile: string | null): Partial<ViewerState> => ({
  replayUrl, localFile, phase: 'loading', progress: 'starting', error: null, refusal: null,
  replay: null, index: null, frames: null, integrity: { chain: null, keyframes: null }, record: PENDING_RECORD, selection: null, playing: false, pinned: null,
});
/** The store of a refused replay: what verification concluded is in `refusal`, and nothing is shown. */
const refusedState = (message: string, refusal: VerificationOutcome): Partial<ViewerState> => ({
  phase: 'error', error: `Replay refused: ${message}`, refusal, progress: '',
  replay: null, index: null, frames: null, record: PENDING_RECORD, horizon: 0, tick: 0, playing: false, pinned: null,
});

/**
 * `recordOf` turns the digest of the bytes the worker read into the record check: at once for a local file, after the
 * gallery's list has been read for a link. The replay is published only together with its final record check, so no
 * screen ever shows a replay whose provenance line could still change.
 */
function startWorker(req: WorkerRequest, set: (p: Partial<ViewerState>) => void, get: () => ViewerState, recordOf: (digests: ReplayDigests) => RecordCheck | Promise<RecordCheck>): void {
  cancelLoad?.();
  let active: Worker;
  let timer: ReturnType<typeof setTimeout>;
  const dispose = () => {
    clearTimeout(timer);
    if (active) { active.onmessage = null; active.onerror = null; active.terminate(); }
    if (worker === active) worker = null;
    cancelLoad = null;
  };
  const fail = (message: string, refusal: VerificationOutcome = NOT_RUN) => {
    dispose();
    set(refusedState(message, refusal));
  };
  // What the badge may say if this load fails from here on: nothing was verified until the worker's result arrives.
  let verification: VerificationOutcome = NOT_RUN;
  try {
    active = new Worker(new URL('./replay/worker.ts', import.meta.url), { type:'module' });
    worker = active;
    cancelLoad = dispose;
    timer = setTimeout(() => fail('60 s load deadline exceeded'), LIMITS.deadlineMs);
    active.onmessage = (ev: MessageEvent<WorkerResponse>) => {
      if (worker !== active) return;
      const msg = ev.data;
      try {
        if (msg.type === 'progress') set({ progress:`${msg.phase}: ${msg.detail}` });
        else if (msg.type === 'error') fail(msg.message, msg.verification);
        else {
          if (!msg.chain.ok || !msg.replay.footer) {
            set({integrity:{chain:msg.chain,keyframes:msg.keyframes}});
            fail(msg.chain.reason ?? 'incomplete or failed hash chain', msg.chain.ok ? INCOMPLETE : chainOutcome(msg.chain)); return;
          }
          if (!msg.keyframes.ok) {
            set({integrity:{chain:msg.chain,keyframes:msg.keyframes}});
            fail(msg.keyframes.reason ?? 'keyframe verification failed', keyframeOutcome(msg.keyframes)); return;
          }
          verification = VERIFIED; // a failure to index or present the replay from here on is not an integrity failure
          const index = buildIndex(msg.replay);
          const frames = new FrameSource(msg.replay);
          const horizon = msg.replay.ticks.length;
          const t = horizon ? Math.min(Math.max(get().tick,0),horizon-1) : 0;
          frames.frameAt(t); // Initialization errors belong to the load error state too.
          const publish = (record: RecordCheck) => {
            playhead.tau = t;
            set({phase:'ready',progress:'',replay:msg.replay,index,frames,integrity:{chain:msg.chain,keyframes:msg.keyframes},record,bytes:msg.bytes,horizon,tick:t,summaryOpen:true,playing:false});
            dispose();
          };
          const record = recordOf({ bytes: msg.digest, content: msg.contentDigest });
          if (!(record instanceof Promise)) { publish(record); return; }
          // The worker's part is over, but this load stays the one in flight (and cancellable) until the record is known.
          active.onmessage = null;
          set({ progress: 'record: comparing with the gallery record' });
          const settle = (r: RecordCheck) => {
            if (worker !== active) return; // another load, or a refusal, took over meanwhile
            try { publish(r); } catch(e) { fail(e instanceof Error ? e.message : String(e), verification); }
          };
          record.then(settle, () => settle({ state: 'unavailable' }));
        }
      } catch(e) { fail(e instanceof Error ? e.message : String(e), verification); }
    };
    active.onerror = e => fail(e.message || 'worker error');
    active.postMessage(req);
  } catch(e) { fail(e instanceof Error ? e.message : String(e)); }
}

export const useViewer = create<ViewerState>((set, get) => ({
  replayUrl: null,
  localFile: null,
  phase: 'idle',
  progress: '',
  error: null,
  refusal: null,
  replay: null,
  index: null,
  frames: null,
  integrity: { chain: null, keyframes: null },
  record: PENDING_RECORD,
  bytes: 0,
  horizon: 0,
  tick: 0,
  playing: false,
  speed: 8,
  colorMode: 'status',
  viewMode: '3d',
  uiMode: 'simple',
  reducedMotion: typeof matchMedia === 'function' && matchMedia('(prefers-reduced-motion: reduce)').matches,
  selection: null,
  summaryOpen: false,
  pinned: null,

  load: (url) => {
    // Cancel any load in flight first, so a refused URL stays authoritative.
    cancelLoad?.();
    set(loadingState(url, null));
    let resolved: string;
    try {
      resolved = resolveReplayUrl(url, location.href);
    } catch (error) {
      set({ phase: 'error', error: `Replay refused: ${(error as Error).message}`, refusal: NOT_RUN, progress: '' });
      return;
    }
    // The gallery's list is read while the replay loads; the comparison needs the digest of the bytes the worker fetched.
    const lookup = lookupGalleryEntry(resolved);
    startWorker({ type: 'load', url: resolved }, set, get, (digests) => lookup.then((found) => checkRecord(found, digests)));
  },
  loadFile: (file) => {
    cancelLoad?.();
    // A file starts from the beginning: nothing of the previous replay's position carries over (a link's `t` is applied by the page).
    set({ ...loadingState(null, file.name), horizon: 0, tick: 0, bytes: 0 });
    startWorker({ type: 'file', file }, set, get, () => LOCAL_RECORD);
  },
  refuseFile: (name, reason) => {
    cancelLoad?.(); // a refusal must stay authoritative: the load in flight may not replace it
    set({ replayUrl: null, localFile: name, ...refusedState(reason, NOT_RUN) });
  },
  loadText: (text, name) => {
    set(loadingState(null, name));
    startWorker({ type: 'parse', text }, set, get, () => LOCAL_RECORD);
  },
  seek: (t) => {
    const { horizon } = get();
    // A zero-tick replay (crash before the first tick completed) has only the initial plant: the playhead stays at 0.
    const clamped = Math.min(Math.max(Math.round(t), 0), Math.max(horizon - 1, 0));
    playhead.tau = clamped;
    const { pinned } = get();
    set(pinned && pinned.seekTo !== clamped ? { tick: clamped, pinned: null } : { tick: clamped });
  },
  step: (delta) => {
    get().pause();
    get().seek(Math.floor(playhead.tau) + delta);
  },
  play: () => {
    const { horizon, tick } = get();
    if (get().phase !== 'ready' || horizon === 0) return;
    if (tick >= horizon - 1) get().seek(0);
    set({ playing: true });
  },
  pause: () => set({ playing: false }),
  togglePlay: () => (get().playing ? get().pause() : get().play()),
  setSpeed: (speed) => set({ speed }),
  speedStep: (direction) => {
    const i = SPEEDS.indexOf(get().speed as (typeof SPEEDS)[number]);
    const j = Math.min(Math.max((i < 0 ? 4 : i) + direction, 0), SPEEDS.length - 1);
    set({ speed: SPEEDS[j] as number });
  },
  jumpEvent: (direction) => {
    const { index } = get();
    if (!index) return;
    const tick = Math.floor(playhead.tau);
    const i = direction > 0 ? nextEventIndex(index.events, tick) : prevEventIndex(index.events, tick);
    if (i < 0) return;
    const e = index.events[i];
    if (!e) return;
    get().pause();
    get().seek(e.t);
    if (e.anchor && e.anchor.kind !== 'dest' && e.anchor.kind !== 'dock') set({ selection: e.anchor as Selection });
  },
  select: (selection) => set({ selection }),
  pin: (moment) => {
    const { replay } = get();
    set({ pinned: replay ? { ...moment, replay } : null });
  },
  setColorMode: (colorMode) => set({ colorMode }),
  setViewMode: (viewMode) => set({ viewMode }),
  setUiMode: (uiMode) => set({ uiMode }),
  setReducedMotion: (reducedMotion) => set({ reducedMotion }),
  setSummaryOpen: (summaryOpen) => set({ summaryOpen }),
  publishTick: (t) => {
    const { tick, pinned } = get();
    if (tick !== t) set(pinned && pinned.seekTo !== t ? { tick: t, pinned: null } : { tick: t });
  },
}));

/** Advance the playhead by `dtSeconds` of wall time (1x = one tick per second). */
export function advancePlayhead(dtSeconds: number): void {
  const s = useViewer.getState();
  if (!s.playing || s.horizon === 0) return;
  let tau = playhead.tau + dtSeconds * s.speed;
  if (tau >= s.horizon - 1) {
    tau = s.horizon - 1;
    playhead.tau = tau;
    s.publishTick(Math.floor(tau));
    s.pause();
    return;
  }
  playhead.tau = tau;
  s.publishTick(Math.floor(tau));
}

/** The pin the simple screen shows now: made on the loaded replay, with the playhead at its tick. */
export const activePin = (s: Pick<ViewerState, 'pinned' | 'replay' | 'tick'>): PinnedMoment | null =>
  s.pinned !== null && s.pinned.replay === s.replay && s.pinned.seekTo === s.tick ? s.pinned : null;
