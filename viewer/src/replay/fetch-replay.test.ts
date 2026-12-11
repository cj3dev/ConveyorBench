import { afterEach, describe, expect, it, vi } from 'vitest';
import { fetchReplay } from './fetch-replay';

describe('fetchReplay', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('only follows same-origin responses (a cross-origin redirect must fail the load)', async () => {
    const calls: RequestInit[] = [];
    vi.stubGlobal('fetch', async (_url: string, init: RequestInit) => {
      calls.push(init);
      return new Response('x');
    });
    const abort = new AbortController();
    await fetchReplay('http://site.example/demo/a.cbr.jsonl.gz', abort.signal);
    expect(calls).toHaveLength(1);
    expect(calls[0]?.mode).toBe('same-origin');
    expect(calls[0]?.credentials).toBe('same-origin');
    expect(calls[0]?.signal).toBe(abort.signal);
  });
});
