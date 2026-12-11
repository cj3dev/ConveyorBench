/**
 * Who played a run. The replay header names the controller; this table says how the simple screen and the gallery
 * introduce the names they know. A gallery entry may override the label, and an entry tagged "AI" marks an unknown
 * name as AI-written.
 *
 * A replay chooses its own controller name, so a name proves nothing by itself: the viewer shows a label from this
 * table only for a run whose bytes match the gallery's record (`playedByLine`), and the tables are `Map`s, never plain
 * objects, because a name such as `__proto__` or `constructor` is a member of every plain object.
 */
import { STR } from './strings';

/** A program known by name: what to call it and who wrote it. */
export interface Player {
  /** "Claude Code (Opus 5.5)", "Naive program". */
  name: string;
  /** An AI agent wrote it, or a person did (ConveyorBench's own yardsticks); unknown for a name nobody vouches for. */
  author?: 'ai' | 'hand-written';
  /** What a hand-written program is known for: "ignores safety". */
  note?: string;
}

export const PLAYERS: ReadonlyMap<string, Player> = new Map<string, Player>([
  ['conveyorbench-noop', { name: 'Do-nothing program', author: 'hand-written' }],
  ['conveyorbench-naive', { name: 'Naive program', author: 'hand-written', note: 'ignores safety' }],
  ['conveyorbench-safe-static', { name: 'Safe-static program', author: 'hand-written' }],
  ['claude-code-opus-5-5', { name: 'Claude Code (Opus 5.5)', author: 'ai' }],
  ['claude-code-sonnet-5-5', { name: 'Claude Code (Sonnet 5.5)', author: 'ai' }],
  ['codex-gpt-6-1-sol', { name: 'Codex CLI (GPT-6.1 Sol)', author: 'ai' }],
]);

const labelOf = (p: Player): string =>
  p.author === 'ai' ? `${p.name}, AI-written` : p.author === 'hand-written' ? `${p.name} (hand-written${p.note ? `, ${p.note}` : ''})` : p.name;

/** The "Played by" label of every known controller name: "Naive program (hand-written, ignores safety)". */
export const KNOWN_CONTROLLERS: ReadonlyMap<string, string> = new Map([...PLAYERS].map(([id, p]) => [id, labelOf(p)]));

/** The gallery tag that marks a run written by an AI. */
export const AI_TAG = 'AI';

export interface PlayedByEntry {
  /** A label the gallery chose for this run; wins over the table. */
  played_by?: string;
  tags?: string[];
}

/** Who played, for the gallery: the gallery's own label, else the table's entry, else the bare name. */
export function playerOf(controller: string, entry?: PlayedByEntry | null): Player {
  const known = PLAYERS.get(controller);
  const author = known?.author ?? (entry?.tags?.includes(AI_TAG) ? 'ai' : undefined);
  const player: Player = { name: entry?.played_by || known?.name || controller };
  if (author) player.author = author;
  if (known?.note && !entry?.played_by) player.note = known.note;
  return player;
}

/**
 * The label of a controller name for a run somebody vouches for (the gallery's own list, or a run whose bytes match the
 * gallery's record), with an optional gallery entry for the run. For a run nobody vouches for use `playedByLine`.
 */
export function playedBy(controller: string, entry?: PlayedByEntry | null): string {
  if (entry?.played_by) return entry.played_by;
  const known = KNOWN_CONTROLLERS.get(controller);
  if (known) return known;
  return entry?.tags?.includes(AI_TAG) ? `${controller}, AI-written` : controller;
}

/**
 * What stands after "Played by" on the viewer's screen. `vouch` is the gallery entry whose recorded bytes the loaded
 * replay matched; without one (a local file, a link outside the gallery, a mismatch, a check that did not run) the name
 * is only what the file says about itself, and is shown raw and marked as such: never a product label, never "AI-written".
 */
export function playedByLine(controller: string, vouch: PlayedByEntry | null | undefined): string {
  return vouch ? playedBy(controller, vouch) : STR.asStated(controller);
}
