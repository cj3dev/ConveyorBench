/// <reference types="vitest/config" />
import { defineConfig, type Plugin } from 'vite';
import react from '@vitejs/plugin-react';
import { fileURLToPath } from 'node:url';

/**
 * The Content-Security-Policy of the built viewer, delivered as a <meta> tag in dist/index.html.
 *
 * The viewer needs: its own module scripts and its module worker, its own stylesheet, the gallery's pictures, its font
 * file, and same-origin fetches (replays, the gallery index). It needs no inline script, no eval, no frame, no form and
 * no other origin. No injection sink was found in the audit; this is a second line of defence, and it also stops a
 * replay link from reaching another origin if the origin rule in `resolve-url.ts` ever regressed.
 *
 * Injected at build time only: the dev server (which tools/gallery-cards.mjs and e2e/gallery-pictures.mjs also use)
 * serves React's refresh preamble as an inline script, which this policy forbids. `style-src-attr 'unsafe-inline'`
 * covers `style="…"` attributes in markup; no `<style>` element or inline script is allowed.
 */
export const CONTENT_SECURITY_POLICY = [
  "default-src 'none'",
  "script-src 'self'",
  "worker-src 'self'",
  "style-src 'self'",
  "style-src-attr 'unsafe-inline'",
  "img-src 'self' data: blob:",
  "font-src 'self'",
  "connect-src 'self'",
  "base-uri 'none'",
  "form-action 'none'",
  "object-src 'none'",
].join('; ');

function contentSecurityPolicy(): Plugin {
  return {
    name: 'viewer-content-security-policy',
    apply: 'build',
    transformIndexHtml: {
      order: 'post',
      handler: () => [{ tag: 'meta', attrs: { 'http-equiv': 'Content-Security-Policy', content: CONTENT_SECURITY_POLICY }, injectTo: 'head-prepend' }],
    },
  };
}

export default defineConfig({
  plugins: [react(), contentSecurityPolicy()],
  build: {
    target: 'es2022',
    chunkSizeWarningLimit: 1500,
    // Two pages, two bundles: the replay viewer, and CHAOS mode (a just-for-fun toy, kept apart from the benchmark).
    rollupOptions: {
      input: {
        main: fileURLToPath(new URL('./index.html', import.meta.url)),
        chaos: fileURLToPath(new URL('./chaos.html', import.meta.url)),
      },
    },
  },
  worker: { format: 'es' },
  test: {
    environment: 'node',
    include: ['src/**/*.test.ts'],
    testTimeout: 60000,
    hookTimeout: 120000,
  },
});
