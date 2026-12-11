/**
 * Narrow, hand-written views over the generated wire types. Generated wire tuples are also available in types.ts. These views give application
 * code named tuple fields and non-optional dictionary values. The worker validates complete
 * nested records against the schema before handing records out under these types.
 */
import type {
  Action,
  ActionErrorCode,
  Counters,
  Event,
  Id,
  ItemId,
  KeyframeState as WireKeyframeState,
  Prio,
  ReplayFooter,
  ReplayHeader,
  TransferDetail,
  ViolationCode,
  Weight,
  Anchor,
} from './types';

export type { Action, ActionErrorCode, Counters, Event, Id, ItemId, Prio, ReplayFooter, ReplayHeader, Weight, Anchor };
export type { Layout, Node, Segment, Zone, Destination, Truck, DivertNode, MergeNode, InductNode, ChuteNode, PassNode, Objectives } from './types';

export type Transfer = [item: ItemId, from: Id, to: Id, detail: TransferDetail];
export type Delivery = [item: ItemId, chute: Id, outcome: 'OK' | 'MISSORTED'];
export type DepartureOutcome = 'ON_TIME' | 'LATE' | 'MANUAL';
export type Departure = [dest: Id, index: number, loaded: [ItemId, DepartureOutcome][]];
export type SegStatus = 'RUNNING' | 'STOPPED' | 'FAULTED' | 'LOCKED_OUT';
export type StatusChange =
  | ['seg', Id, SegStatus]
  | ['div', Id, 'OK' | 'STUCK', number | null]
  | ['chute', Id, 'OK' | 'BLOCKED']
  | ['merge', Id, 'ROUND_ROBIN' | 'PRIORITY', Id[] | null];
export type Violation = [code: ViolationCode, item: ItemId, seg: Id];
export type Note = [text: string, anchor: Anchor | null];
export type AcceptedAction = [index: number, action: Action];
export type RejectedAction = [index: number, code: ActionErrorCode, body: unknown];

export interface TickRecord {
  type: 'tick';
  t: number;
  ev: Event[];
  act: { ok: AcceptedAction[]; rej: RejectedAction[] };
  rf: ItemId[];
  mv: ItemId[];
  tx: Transfer[];
  dl: Delivery[];
  dep: Departure[];
  st: StatusChange[];
  vio: Violation[];
  note: Note[];
  h: string;
}

/** [dest, prio, hazmat, weight, due_truck, arrival] */
export type ItemTuple = [Id, Prio, boolean, Weight, number, number];

export interface KeyframeState extends Omit<WireKeyframeState, 'belts' | 'items' | 'ctrl' | 'faults' | 'trucks'> {
  belts: Record<string, [slot: number, item: ItemId][]>;
  items: Record<string, ItemTuple>;
  ctrl: {
    stopped: Id[];
    merges: Record<string, Id[]>;
    routes: [ItemId, Id, number][];
    tables: Record<string, Record<string, number>>;
  };
  faults: {
    seg: Record<string, Id[]>;
    stuck: Record<string, [Id, number]>;
    chute: Record<string, Id[]>;
    lockout: Record<string, Id[]>;
  };
  trucks: [Id, number, number][];
}

export interface KeyframeRecord {
  type: 'keyframe';
  t: number;
  state: KeyframeState;
  state_hash: string;
  h: string;
}

export interface Replay {
  header: ReplayHeader;
  ticks: TickRecord[];
  keyframes: Map<number, KeyframeRecord>;
  footer: ReplayFooter | null;
  /** Every record in file order (header, ticks and keyframes interleaved, footer last). */
  records: (ReplayHeader | TickRecord | KeyframeRecord | ReplayFooter)[];
}
