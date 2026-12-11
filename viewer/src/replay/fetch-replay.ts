/**
 * Fetch a replay from this site only. `mode: 'same-origin'` makes a cross-origin
 * redirect fail the request, so a same-origin link cannot bounce to a replay
 * hosted elsewhere (integrity checks prove consistency, not provenance).
 */
export function fetchReplay(url: string, signal: AbortSignal): Promise<Response> {
  return fetch(url, { signal, mode: 'same-origin', credentials: 'same-origin' });
}
