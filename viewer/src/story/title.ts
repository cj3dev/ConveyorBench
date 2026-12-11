/**
 * Friendly run titles from scenario ids (`S-{split}-{family}-{index}`, spec 03 section 4).
 *
 * A replay chooses its own scenario id. The tables are `Map`s (an id part such as `constructor` is a member of every
 * plain object), and what a split means ("unseen") is said only where somebody other than the file vouches for the id:
 * the gallery's own list, or a replay whose bytes match the gallery's record.
 */
import { STR } from './strings';

const FAMILY_TITLES: ReadonlyMap<string, string> = new Map([
  ['nominal', 'Normal day'],
  ['surge', 'Rush-hour day'],
  ['disrupt', 'Breakdown day'],
]);

/** What the documented splits say about their days (spec 03 section 4, Splits). Any other split is named, never interpreted. */
const SPLITS: ReadonlyMap<string, { unseen: boolean; unusualLayout: boolean }> = new Map([
  ['dev', { unseen: false, unusualLayout: false }],
  ['hidden-id', { unseen: true, unusualLayout: false }],
  ['hidden-shift', { unseen: true, unusualLayout: true }],
]);

/**
 * What a day is, read from its scenario id: "S-hidden-shift-disrupt-025" is breakdown day 25 of the hidden-shift split.
 * `unseen` and `unusualLayout` are what the id claims; show them only for an id somebody other than the file vouches for.
 */
export interface Day {
  /** "Breakdown day 25"; a split the spec does not document is named: "Normal day 1 (dev-shift)". */
  title: string;
  family: 'nominal' | 'surge' | 'disrupt';
  /** The split as the id names it: "dev", "hidden-id", "hidden-shift". */
  split: string;
  /** A hidden split: the programs' authors never saw the day. */
  unseen: boolean;
  /** The hidden-shift split: plant sizes and loads drawn from the wider shift ranges. */
  unusualLayout: boolean;
}

/** The day a scenario id names, or null for an id of another shape (a synthetic fixture, an unknown family). */
export function dayOf(scenarioId: string): Day | null {
  const m = /^S-(.+)-([A-Za-z]+)-(\d+)$/.exec(scenarioId);
  if (!m) return null;
  const family = (m[2] as string).toLowerCase();
  const name = FAMILY_TITLES.get(family);
  if (!name) return null;
  const split = m[1] as string;
  const documented = SPLITS.get(split);
  return {
    title: documented ? `${name} ${Number(m[3])}` : `${name} ${Number(m[3])} (${split})`,
    family: family as Day['family'],
    split,
    unseen: documented?.unseen ?? false,
    unusualLayout: documented?.unusualLayout ?? false,
  };
}

/**
 * "S-dev-disrupt-004" -> "Breakdown day 4". An id of another shape is shown as it is.
 *
 * `vouched` says that the id is the gallery's own record of the run (the loaded bytes match it). Only then does a hidden
 * day say so: "S-hidden-shift-disrupt-025" -> "Breakdown day 25, unseen, unusual layout". Without it the split is only
 * what the file says: "Breakdown day 25 (hidden-shift, as stated in the file)", and nothing is called unseen.
 */
export function runTitle(scenarioId: string, vouched: boolean = false): string {
  const day = dayOf(scenarioId);
  if (!day) return scenarioId;
  if (!vouched) {
    // Any split other than the practice one is a claim about the day, and a file may name its split anything
    // (even "unseen"). Without a voucher the name is always shown as the file's own statement.
    if (day.split === 'dev') return day.title;
    const plain = SPLITS.has(day.split) ? day.title : day.title.slice(0, -` (${day.split})`.length);
    return `${plain} (${STR.splitAsStated(day.split)})`;
  }
  return [day.title, day.unseen ? 'unseen' : '', day.unusualLayout ? 'unusual layout' : ''].filter(Boolean).join(', ');
}
