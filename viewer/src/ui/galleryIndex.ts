/** The gallery's index (public/demo/index.json): its entries and how they are read. */

export interface DemoEntry {
  title: string;
  file: string;
  description: string;
  /** "AI" marks a run whose program an AI wrote; "synthetic" a made-up test replay. */
  tags?: string[];
  /** The controller's name, as the replay header records it, for the "Played by" line. */
  controller?: string;
  /** A "Played by" label of the gallery's choosing, shown instead of the name. */
  played_by?: string;
  /** The replay header's scenario id: runs with one id are one day (gallery-index.test.ts checks ids against headers). */
  scenario?: string;
  /** The run's goals as its summary card counts them: met, of how many, and the missed ones by id in the card's order. */
  goals?: { met: number; total: number; failed: string[] };
  /** One short line of the gallery's own about the run. */
  note?: string;
  /** A frame of the plant rendered from this replay at tick t (tools/gallery-cards.mjs), with the replay's and the JPEG's SHA-256. */
  thumb?: { file: string; t: number; replay_sha256: string; sha256: string };
  /**
   * The gallery's record of the replay it lists (tools/gallery-cards.mjs): `sha256` of the file's bytes, and
   * `content_sha256` of the replay's text (the file's bytes after gzip decompression; the same value for a plain file).
   * The viewer shows "Matches the gallery record" only for a replay whose bytes have one of these digests (src/record.ts).
   */
  record?: { sha256: string; content_sha256: string };
}

const isText = (v: unknown): v is string => typeof v === 'string';
const isCount = (v: unknown): v is number => typeof v === 'number' && Number.isInteger(v) && v >= 0;

/**
 * The gallery's entries as served. An entry needs a file; each optional fact is kept only when it is well formed, so a
 * malformed one shows nothing rather than breaking the page or saying something the replay does not.
 */
export function entriesOf(json: unknown): DemoEntry[] {
  const list = json && typeof json === 'object' ? (json as { replays?: unknown }).replays : undefined;
  if (!Array.isArray(list)) throw new Error('no list of replays');
  const entries: DemoEntry[] = [];
  for (const raw of list) {
    if (!raw || typeof raw !== 'object') continue;
    const r = raw as Record<string, unknown>;
    if (!isText(r.file) || !r.file) continue;
    const e: DemoEntry = { file: r.file, title: isText(r.title) ? r.title : '', description: isText(r.description) ? r.description : '' };
    if (Array.isArray(r.tags) && r.tags.every(isText)) e.tags = r.tags;
    if (isText(r.controller)) e.controller = r.controller;
    if (isText(r.played_by)) e.played_by = r.played_by;
    if (isText(r.scenario)) e.scenario = r.scenario;
    if (isText(r.note)) e.note = r.note;
    const g = r.goals && typeof r.goals === 'object' ? (r.goals as Record<string, unknown>) : null;
    if (g && isCount(g.met) && isCount(g.total) && g.met <= g.total && Array.isArray(g.failed) && g.failed.every(isText) && g.failed.length === g.total - g.met) {
      e.goals = { met: g.met, total: g.total, failed: g.failed };
    }
    const th = r.thumb && typeof r.thumb === 'object' ? (r.thumb as Record<string, unknown>) : null;
    if (th && isText(th.file) && isCount(th.t) && isText(th.replay_sha256) && isText(th.sha256)) {
      e.thumb = { file: th.file, t: th.t, replay_sha256: th.replay_sha256, sha256: th.sha256 };
    }
    const rec = r.record && typeof r.record === 'object' ? (r.record as Record<string, unknown>) : null;
    if (rec && isText(rec.sha256) && isText(rec.content_sha256)) e.record = { sha256: rec.sha256, content_sha256: rec.content_sha256 };
    entries.push(e);
  }
  return entries;
}
