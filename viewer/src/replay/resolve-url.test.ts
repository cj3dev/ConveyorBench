import { describe, expect, it } from 'vitest';
import { resolveReplayUrl } from './resolve-url';

describe('resolveReplayUrl', () => {
  const page = 'http://viewer.example:8790/?replay=demo/a.cbr.jsonl.gz&t=3';
  it('resolves relative and root-relative paths against the page, not the worker script', () => {
    expect(resolveReplayUrl('demo/a.cbr.jsonl.gz', page)).toBe('http://viewer.example:8790/demo/a.cbr.jsonl.gz');
    expect(resolveReplayUrl('/demo/a.cbr.jsonl.gz', page)).toBe('http://viewer.example:8790/demo/a.cbr.jsonl.gz');
    expect(resolveReplayUrl('demo/a.gz', 'http://h/sub/index.html')).toBe('http://h/sub/demo/a.gz');
  });
  it('refuses cross-origin replay links', () => {
    expect(() => resolveReplayUrl('https://elsewhere.example/x.cbr.jsonl.gz', page)).toThrow(/served from this site/);
    expect(() => resolveReplayUrl('//elsewhere.example/x.gz', page)).toThrow(/served from this site/);
  });
});

// IN-06: an opaque page origin serialises as "null", and so does the origin of every data:, file: and javascript: URL,
// so an origin comparison alone lets them through.
describe('resolveReplayUrl: opaque origins and non-http schemes', () => {
  const page = 'http://localhost:4173/?replay=x';
  const data = 'data:application/json,%7B%7D';
  it('refuses to load a linked replay at all when the page origin is opaque (file://, a sandboxed frame)', () => {
    for (const opaque of ['file:///home/u/viewer/index.html', 'data:text/html,<p>x</p>', 'about:blank']) {
      for (const url of [data, 'file:///etc/passwd', 'demo/a.cbr.jsonl.gz', 'javascript:alert(1)', 'http://localhost:4173/demo/a.cbr.jsonl.gz']) {
        expect(() => resolveReplayUrl(url, opaque), `${opaque} + ${url}`).toThrow(/no origin of its own/);
      }
    }
  });
  it('refuses data:, file:, blob: and javascript: links by scheme, before any origin comparison', () => {
    for (const url of [data, 'file:///etc/passwd', 'blob:http://localhost:4173/7c1e-uuid', 'javascript:alert(1)', 'DATA:text/plain,x', ' data:text/plain,x']) {
      expect(() => resolveReplayUrl(url, page), url).toThrow(/links are not opened/);
    }
    // blob: carries the page's own origin, so the origin rule alone would let it pass.
    expect(new URL('blob:http://localhost:4173/7c1e-uuid').origin).toBe('http://localhost:4173');
  });
  it('still accepts same-origin http(s) links, and names the site in a cross-origin refusal', () => {
    expect(resolveReplayUrl('/demo/a.cbr.jsonl.gz', page)).toBe('http://localhost:4173/demo/a.cbr.jsonl.gz');
    expect(resolveReplayUrl('https://h.example/demo/a.gz', 'https://h.example/v/')).toBe('https://h.example/demo/a.gz');
    expect(() => resolveReplayUrl('ftp://localhost:4173/a.gz', page)).toThrow(/links are not opened/);
    expect(() => resolveReplayUrl('http://localhost:4174/a.gz', page)).toThrow(/served from this site \(http:\/\/localhost:4173\)/);
  });
});
