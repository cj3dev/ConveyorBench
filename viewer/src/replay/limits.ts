import { canonicalJson, type Canonical } from './canon';
import type { Layout } from './types';

/** Byte, record, depth and time limits, enforced while streaming, before anything is accumulated. */
export const LIMITS = Object.freeze({ compressed: 32 * 1024 * 1024, decompressed: 256 * 1024 * 1024,
  line: 4 * 1024 * 1024, records: 50000, depth: 64, deadlineMs: 60000 });
export type ReadLimits = typeof LIMITS;

/**
 * Budgets on parsed VALUES (audit IN-04). Bytes alone do not bound what a replay costs: 4 MiB of `{}` is two million
 * objects, and every rejected action became a timeline event and a DOM node. A replay over any of these is refused with
 * a message that names the limit; nothing is silently dropped from a replay that is shown, because every record takes
 * part in the hash chain. The last four cap what is DRAWN from a replay that is within budget; the screen says so when
 * they apply.
 *
 * Headroom, measured on the engine and synthetic replays in public/demo (3,600 ticks each): at most 5,081 values in
 * one record and 515,474 in a file; no tick with more than 18 actions or 1 note; at most 2,058 timeline events.
 */
export const BUDGETS = Object.freeze({
  /** JSON values in one record: every array, object, string (keys included), number and literal counts as one. */
  lineValues: 200_000,
  /** JSON values in the whole replay. */
  fileValues: 8_000_000,
  /** Accepted plus rejected actions in one tick: the engine inspects 10,000 and records one E_TOO_MANY_ACTIONS (spec 04). */
  actionsPerTick: 10_001,
  /** Canonical JSON bytes of one rejected action's body; the schema says a larger body is recorded as null. */
  rejectionBodyBytes: 1024,
  /** Notes in one tick (spec 04: at most 5 per tick). */
  notesPerTick: 5,
  /** Rejected actions in the whole replay. */
  rejectionsPerFile: 200_000,
  /** Header lists, like the layout's nodes (1,000) and segments (2,000). */
  destinations: 1000,
  trucks: 5000,
  zones: 1000,
  /** Timeline events kept in the index; later ones are counted, not kept. */
  timelineEvents: 20_000,
  /** Rejected actions of one tick that get a timeline event each; more are told as one event. */
  rejectionEventsPerTick: 3,
  /** Markers drawn in one timeline lane; more are grouped by stretch of time. */
  timelineMarkers: 400,
  /** Dots drawn on the simple screen's progress bar; more are grouped by stretch of time. */
  barDots: 300,
  /** Rows listed in an inspector history; the rest is counted. */
  historyRows: 400,
});
export type Budgets = typeof BUDGETS;

export const ID = /^[A-Za-z][A-Za-z0-9_-]{0,31}$/;

/** Run before any state/geometry allocations, including direct reconstruction entry points. */
export function checkLayoutBudget(layout: Layout): void {
  if (layout.nodes.length > 1000 || layout.segments.length > 2000) throw new Error('layout entity budget exceeded');
  if (layout.zones.length > BUDGETS.zones) throw new Error(`layout entity budget exceeded: more than ${BUDGETS.zones} zones`);
  let slots = 0, capacity = 0;
  const ids = new Set<string>();
  for (const entity of [...layout.nodes, ...layout.segments, ...layout.zones]) {
    if (!ID.test(entity.id) || ids.has(entity.id)) throw new Error(`invalid or duplicate layout id ${entity.id}`);
    ids.add(entity.id);
  }
  for (const s of layout.segments) {
    if (!Number.isSafeInteger(s.length) || s.length < 1) throw new Error('invalid segment length');
    slots += s.length;
    if (slots > 20000) throw new Error('layout belt slot budget exceeded');
  }
  for (const n of layout.nodes) {
    const c = n.kind === 'INDUCT' ? n.queue_capacity : n.kind === 'CHUTE' ? n.capacity : 0;
    if (!Number.isSafeInteger(c) || c < 0) throw new Error('invalid queue/chute capacity');
    capacity += c;
    if (capacity > 100000) throw new Error('layout queue/chute capacity budget exceeded');
  }
}

/**
 * The header's lists that the layout budget does not cover: the scene builds parts per destination, and every state
 * clone copies the truck map. Run with `checkLayoutBudget` before anything is built from a header.
 */
export function checkHeaderBudget(header: { layout: Layout; destinations: readonly unknown[]; trucks: readonly unknown[] }): void {
  checkLayoutBudget(header.layout);
  if (header.destinations.length > BUDGETS.destinations) throw new Error(`header budget exceeded: more than ${BUDGETS.destinations} destinations`);
  if (header.trucks.length > BUDGETS.trucks) throw new Error(`header budget exceeded: more than ${BUDGETS.trucks} trucks`);
}

export type TickBudgets = Record<'actionsPerTick' | 'rejectionBodyBytes' | 'notesPerTick', number>;
const utf8 = new TextEncoder();

/**
 * The free-form parts of one tick: how many actions and notes it records, and how large each rejected action's body is
 * (the one place of a tick where the schema allows any JSON). Returns the number of rejected actions, for the file total.
 */
export function checkTickBudget(tick: { t: number; act: { ok: readonly unknown[]; rej: readonly (readonly unknown[])[] }; note: readonly unknown[] }, budgets: TickBudgets = BUDGETS): number {
  const actions = tick.act.ok.length + tick.act.rej.length;
  if (actions > budgets.actionsPerTick) throw new Error(`tick ${tick.t} records ${actions} actions; the viewer opens at most ${budgets.actionsPerTick} per tick`);
  if (tick.note.length > budgets.notesPerTick) throw new Error(`tick ${tick.t} records ${tick.note.length} notes; the viewer opens at most ${budgets.notesPerTick} per tick`);
  for (const rejection of tick.act.rej) {
    const body = rejection[2];
    if (body === null || body === undefined) continue;
    const bytes = utf8.encode(canonicalJson(body as Canonical)).length;
    if (bytes > budgets.rejectionBodyBytes) throw new Error(`tick ${tick.t}: a rejected action's body is ${bytes} bytes; the format allows at most ${budgets.rejectionBodyBytes}`);
  }
  return tick.act.rej.length;
}

/**
 * String-aware lexical check BEFORE JSON.parse loses numeric spelling/precision, and before it allocates anything:
 * depth, plain safe integers, and the number of values (containers, strings with keys included, numbers, literals).
 * Returns that number.
 */
export function scanJson(text: string, maxDepth: number = LIMITS.depth, maxValues: number = BUDGETS.lineValues): number {
  let depth = 0, values = 0;
  const count = () => { if (++values > maxValues) throw new Error(`value count limit exceeded: more than ${maxValues} JSON values in one record`); };
  for (let i = 0; i < text.length; i++) {
    const c = text[i]!;
    if (c === '"') {
      count();
      for (i++; i < text.length; i++) {
        if (text[i] === '\\') { i++; continue; }
        if (text[i] === '"') break;
      }
    } else if (c === '[' || c === '{') {
      count();
      if (++depth > maxDepth) throw new Error('JSON depth limit exceeded');
    } else if (c === ']' || c === '}') depth--;
    else if (c === 't' || c === 'f' || c === 'n') {
      // true, false, null: one value each (only their first letter is t, f or n).
      count();
      while (i + 1 < text.length && /[a-z]/.test(text[i + 1]!)) i++;
    } else if (/[0-9.+-]/.test(c)) {
      count();
      let end = i + 1;
      while (end < text.length && !/[\s,\]}:]/.test(text[end]!)) end++;
      const token = text.slice(i, end);
      if (!/^-?(0|[1-9][0-9]*)$/.test(token) || !Number.isSafeInteger(Number(token))) throw new Error('numeric token must be a safe plain integer');
      i = end - 1;
    }
  }
  return values;
}
