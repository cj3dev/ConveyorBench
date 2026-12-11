import { readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';
import config, { CONTENT_SECURITY_POLICY } from '../vite.config';

/**
 * The policy the built viewer carries (vite.config.ts injects it into dist/index.html). That the app works under it is
 * checked in a browser by e2e/trust-csp.mjs; this pins what it allows.
 */
const directives = new Map(CONTENT_SECURITY_POLICY.split('; ').map((d) => [d.split(' ')[0] as string, d.split(' ').slice(1)]));

describe('the built viewer\'s Content-Security-Policy', () => {
  it('allows the viewer\'s own scripts, worker, stylesheet, pictures, font and fetches, and nothing else', () => {
    expect(Object.fromEntries(directives)).toEqual({
      'default-src': ["'none'"],
      'script-src': ["'self'"],
      'worker-src': ["'self'"],
      'style-src': ["'self'"],
      'style-src-attr': ["'unsafe-inline'"],
      'img-src': ["'self'", 'data:', 'blob:'],
      'font-src': ["'self'"],
      'connect-src': ["'self'"],
      'base-uri': ["'none'"],
      'form-action': ["'none'"],
      'object-src': ["'none'"],
    });
  });
  it('allows no inline script, no eval and no other origin', () => {
    expect(CONTENT_SECURITY_POLICY).not.toMatch(/unsafe-eval|wasm-unsafe-eval|https?:|\*/);
    for (const [name, sources] of directives) if (name !== 'style-src-attr') expect(sources, name).not.toContain("'unsafe-inline'");
  });
  it('is injected by a build-only plugin, and the source index.html has no inline script for it to forbid', () => {
    const plugin = (config.plugins ?? []).flat().find((p) => p && typeof p === 'object' && 'name' in p && p.name === 'viewer-content-security-policy') as { apply?: unknown } | undefined;
    expect(plugin?.apply).toBe('build');
    const html = readFileSync(path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../index.html'), 'utf8');
    expect(html).not.toMatch(/<script(?![^>]*\bsrc=)[^>]*>/); // every script has a src
    expect(html).not.toMatch(/<style|\son[a-z]+=|javascript:/i);
  });
});
