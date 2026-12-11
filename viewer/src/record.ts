/**
 * The one thing the viewer can say about where a replay comes from: whether its bytes are the ones this gallery lists.
 *
 * A replay's hash chain has no key, so a file that passes every check is only consistent with itself; anyone can edit
 * a replay and seal it again. The gallery's index (`demo/index.json`, served with the viewer) records two SHA-256
 * digests of each replay it lists (`record`, written by tools/gallery-cards.mjs and checked against the committed bytes
 * by gallery-index.test.ts): of the file's bytes, and of the replay's text (those bytes after gzip decompression).
 * A replay whose fetched bytes have exactly the first digest is the listed file. The second is needed because a server
 * may send a `.gz` file with `Content-Encoding: gzip` (vite preview does): the browser then hands the page the
 * decompressed text and the file's own bytes never reach it; a replay whose text has exactly the second digest is the
 * listed replay, byte for byte, in whatever gzip wrapping it travelled. For every other replay nothing is known beyond
 * the file's own say-so. This is a statement about the gallery's list, not about who produced the run: the index is as
 * trustworthy as the site that serves it, no more.
 */
import { entriesOf, type DemoEntry } from './ui/galleryIndex';

export type { Digests as ReplayDigests };

/** What comparing a loaded replay with the gallery's record concluded. Only `match` is positive. */
export type RecordCheck =
  /** Nothing compared yet (a load is in flight), or the load was refused before any comparison. */
  | { state: 'pending' }
  /** A file opened from this computer: there is no record to compare it with. */
  | { state: 'local' }
  /** A link that is not an entry of the gallery. */
  | { state: 'not-gallery' }
  /** A gallery link, but the comparison could not be made: the list could not be read, or carries no usable digest. */
  | { state: 'unavailable' }
  /** The fetched bytes are exactly the ones the gallery lists. */
  | { state: 'match'; entry: DemoEntry }
  /** The gallery lists this file, and the fetched bytes are different ones. */
  | { state: 'mismatch'; entry: DemoEntry };

export const PENDING_RECORD: RecordCheck = { state: 'pending' };
export const LOCAL_RECORD: RecordCheck = { state: 'local' };

/** What the gallery's list says about a link, before any bytes are compared. */
export type GalleryLookup = { kind: 'not-gallery' } | { kind: 'unavailable' } | { kind: 'entry'; entry: DemoEntry };

const DIGEST = /^[0-9a-f]{64}$/;
const isDigest = (v: unknown): v is string => typeof v === 'string' && DIGEST.test(v);

/** The gallery file a replay link points at (`<base>demo/<file>`), or null for a link to anywhere else. */
export function demoFileOf(replayUrl: string | null, base: string = import.meta.env.BASE_URL, href: string = typeof location === 'undefined' ? 'http://localhost/' : location.href): string | null {
  if (!replayUrl) return null;
  let pathname: string;
  try {
    pathname = new URL(replayUrl, href).pathname;
  } catch {
    return null;
  }
  const prefix = `${new URL(base, href).pathname}demo/`;
  if (!pathname.startsWith(prefix)) return null;
  const file = pathname.slice(prefix.length);
  if (!file || file.includes('/')) return null;
  try {
    return decodeURIComponent(file);
  } catch {
    return null;
  }
}

/** The digests of the bytes the worker read: as they arrived, and of the replay's text (after gzip decompression). */
export interface Digests {
  bytes?: unknown;
  content?: unknown;
}

/**
 * The digests the gallery records for an entry: of the replay file's bytes (`record.sha256`, or the older
 * `thumb.replay_sha256`) and of the replay's text (`record.content_sha256`). A digest that is not 64 lowercase hex
 * characters is no record.
 */
export function pinnedDigests(entry: DemoEntry): { file: string | null; content: string | null } {
  const file = entry.record ? entry.record.sha256 : entry.thumb?.replay_sha256;
  return { file: isDigest(file) ? file : null, content: isDigest(entry.record?.content_sha256) ? entry.record.content_sha256 : null };
}

/**
 * Compare the digests of the bytes that were read with the gallery's record. `match` needs a listed entry and one pair
 * of well-formed, equal digests of the same kind: the fetched bytes against the recorded file, or the replay's text
 * against the recorded text. With a usable pair and no equal one it is a `mismatch`; with no usable pair (nothing
 * recorded, nothing computed, anything malformed) it is `unavailable`, never a match.
 */
export function checkRecord(lookup: GalleryLookup, digests: Digests | null | undefined): RecordCheck {
  if (lookup.kind !== 'entry') return { state: lookup.kind };
  const pinned = pinnedDigests(lookup.entry);
  const pairs = [[pinned.file, digests?.bytes], [pinned.content, digests?.content]].filter((pair): pair is [string, string] => pair[0] !== null && isDigest(pair[1]));
  if (pairs.length === 0) return { state: 'unavailable' };
  return { state: pairs.some(([recorded, read]) => recorded === read) ? 'match' : 'mismatch', entry: lookup.entry };
}

export interface LookupOptions {
  base?: string;
  href?: string;
  fetch?: typeof fetch;
  /** How long the gallery's list may take; after that the comparison is `unavailable`. */
  timeoutMs?: number;
}

/**
 * The gallery's entry for a replay link, read from the list as served now. Never rejects: a list that cannot be fetched
 * or read is `unavailable`, a link outside `demo/` or a file the list does not name is `not-gallery`.
 */
export async function lookupGalleryEntry(replayUrl: string, options: LookupOptions = {}): Promise<GalleryLookup> {
  const base = options.base ?? import.meta.env.BASE_URL;
  const href = options.href ?? (typeof location === 'undefined' ? 'http://localhost/' : location.href);
  const file = demoFileOf(replayUrl, base, href);
  if (file === null) return { kind: 'not-gallery' };
  const abort = new AbortController();
  const timer = setTimeout(() => abort.abort(), options.timeoutMs ?? 10000);
  try {
    const response = await (options.fetch ?? fetch)(new URL(`${base}demo/index.json`, href).href, { signal: abort.signal, mode: 'same-origin', credentials: 'same-origin' });
    if (!response.ok) return { kind: 'unavailable' };
    const entry = entriesOf(await response.json()).find((e) => e.file === file);
    return entry ? { kind: 'entry', entry } : { kind: 'not-gallery' };
  } catch {
    return { kind: 'unavailable' };
  } finally {
    clearTimeout(timer);
  }
}
