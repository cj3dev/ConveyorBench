/**
 * Resolve a replay URL against the page before handing it to the worker.
 *
 * A Web Worker resolves relative URLs against the worker script (…/assets/worker-*.js),
 * not the page, so `?replay=demo/x.cbr.jsonl.gz` would otherwise 404. Only same-origin
 * http(s) replays are loaded from links: the checks a replay passes show that it is
 * internally consistent, not where it came from.
 *
 * Two rules come before the origin comparison, because an opaque origin serialises as the
 * string "null" and so compares equal to every other opaque origin:
 *  - a page without an origin of its own (opened as file://, or inside a sandboxed frame)
 *    loads no linked replay at all;
 *  - a link must be http: or https:. data:, file: and javascript: URLs have an opaque
 *    origin, and a blob: URL carries the origin of the page that made it.
 */
const LINK_SCHEMES = new Set(['http:', 'https:']);

export function resolveReplayUrl(url: string, pageHref: string): string {
  const page = new URL(pageHref);
  if (page.origin === 'null' || !LINK_SCHEMES.has(page.protocol)) {
    throw new Error('this page has no origin of its own (it was opened as a file or in a sandboxed frame), so it opens no linked replay; use "Open replay file"');
  }
  const resolved = new URL(url, page);
  if (!LINK_SCHEMES.has(resolved.protocol)) throw new Error(`${resolved.protocol} links are not opened; a replay link must be an http(s) address on this site`);
  if (resolved.origin === 'null' || resolved.origin !== page.origin) throw new Error(`replay must be served from this site (${page.origin})`);
  return resolved.href;
}
