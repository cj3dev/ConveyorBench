// CHAOS mode is a just-for-fun toy and must stay apart from the benchmark viewer. This test enforces the boundary by
// reading the source files: what chaos code may import, that nothing else imports it, and that it touches no data.
import { readdirSync, readFileSync, statSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';

const chaosDir = path.dirname(fileURLToPath(import.meta.url));
const srcDir = path.resolve(chaosDir, '..');
const viewerDir = path.resolve(srcDir, '..');

/** Packages chaos code may import, and the one file outside src/chaos (the brand mark). */
export const ALLOWED_PACKAGES = ['react', 'react-dom', 'react-dom/client', 'react/jsx-runtime', 'three', '@react-three/fiber', '@react-three/drei'];
export const ALLOWED_OUTSIDE = ['../ui/Icons'];
/** Test files run in node and may also use the test runner and node built-ins. */
const TEST_ONLY = /^(vitest|node:[a-z/]+)$/;
/** Strings chaos code must not contain: no network, no storage, no workers, no replay files. */
export const FORBIDDEN = ['fetch(', 'XMLHttpRequest', 'localStorage', 'Worker(', '.fbr', '.cbr'];
/** The physics core stays deterministic: no wall clock, no unseeded randomness, no React or three.js. */
const CORE = ['engine.ts', 'plant.ts', 'incidents.ts', 'rng.ts', 'parts.ts'];
const CORE_FORBIDDEN = ['Math.random', 'Date.now', 'performance.now', "from 'react", "from 'three", "from '@react-three"];

function walk(dir: string): string[] {
  const out: string[] = [];
  for (const name of readdirSync(dir)) {
    const full = path.join(dir, name);
    if (statSync(full).isDirectory()) out.push(...walk(full));
    else if (/\.(ts|tsx|mts|js|jsx|mjs)$/.test(name)) out.push(full);
  }
  return out;
}

/** Every module specifier in a source: static imports and re-exports, side-effect imports, dynamic imports, require. */
export const withoutComments = (source: string): string => source.replace(/\/\*[\s\S]*?\*\//g, '').replace(/^\s*\/\/.*$/gm, '').replace(/\s\/\/ .*$/gm, '');

export function specifiers(source: string): string[] {
  const code = withoutComments(source);
  const found: string[] = [];
  const patterns = [
    /\b(?:import|export)\s+(?:type\s+)?[^'";]*?\bfrom\s*['"]([^'"]+)['"]/g,
    /\bimport\s*['"]([^'"]+)['"]/g,
    /\bimport\s*\(\s*['"`]([^'"`]+)['"`]\s*\)/g,
    /\brequire\s*\(\s*['"`]([^'"`]+)['"`]\s*\)/g,
  ];
  for (const re of patterns) for (const m of code.matchAll(re)) found.push(m[1] as string);
  return found;
}

/** Why a specifier in a chaos file breaks the rules, or null when it is allowed. */
export function chaosImportProblem(file: string, spec: string): string | null {
  if (ALLOWED_PACKAGES.includes(spec)) return null;
  if (/\.test\.ts$/.test(file) && TEST_ONLY.test(spec)) return null;
  if (spec.startsWith('.')) {
    const resolved = path.resolve(path.dirname(file), spec);
    const inside = resolved === chaosDir || resolved.startsWith(chaosDir + path.sep);
    if (inside) return null;
    const rel = path.relative(chaosDir, resolved).split(path.sep).join('/');
    if (path.dirname(file) === chaosDir && ALLOWED_OUTSIDE.includes(rel)) return null;
    return `${spec} leaves src/chaos`;
  }
  return `${spec} is not on the allowlist`;
}

/** Does a specifier in a file outside src/chaos point into it? */
export function importsChaos(file: string, spec: string): boolean {
  if (spec.startsWith('.')) {
    const resolved = path.resolve(path.dirname(file), spec);
    return resolved === chaosDir || resolved.startsWith(chaosDir + path.sep);
  }
  return /(^|\/)chaos(\/|$|\.)/.test(spec);
}

const chaosFiles = walk(chaosDir);
const otherFiles = walk(srcDir).filter((f) => !f.startsWith(chaosDir + path.sep));
const rel = (f: string) => path.relative(viewerDir, f);

describe('CHAOS mode stays segregated from the benchmark viewer', () => {
  it('finds the files it checks', () => {
    expect(chaosFiles.map((f) => path.basename(f))).toEqual(expect.arrayContaining(['main.tsx', 'engine.ts', 'ChaosApp.tsx', 'segregation.test.ts']));
    expect(otherFiles.length).toBeGreaterThan(50);
  });

  it('chaos code imports only itself, React, three.js, react-three and the brand mark', () => {
    const problems: string[] = [];
    for (const f of chaosFiles) for (const spec of specifiers(readFileSync(f, 'utf8'))) {
      const p = chaosImportProblem(f, spec);
      if (p) problems.push(`${rel(f)}: ${p}`);
    }
    expect(problems).toEqual([]);
  });

  it('nothing outside src/chaos imports chaos code', () => {
    const problems: string[] = [];
    for (const f of otherFiles) for (const spec of specifiers(readFileSync(f, 'utf8'))) if (importsChaos(f, spec)) problems.push(`${rel(f)} imports ${spec}`);
    expect(problems).toEqual([]);
  });

  it('the viewer page does not reference chaos; the chaos page loads only its own entry', () => {
    expect(readFileSync(path.join(viewerDir, 'index.html'), 'utf8').toLowerCase()).not.toContain('chaos');
    const html = readFileSync(path.join(viewerDir, 'chaos.html'), 'utf8');
    expect([...html.matchAll(/<script[^>]*src="([^"]+)"/g)].map((m) => m[1])).toEqual(['/src/chaos/main.tsx']);
    expect(html).toContain('<title>ConveyorBench CHAOS mode (just for fun)</title>');
  });

  it('chaos code fetches nothing, stores nothing, starts no workers and names no replay files', () => {
    const problems: string[] = [];
    for (const f of chaosFiles) {
      if (f === fileURLToPath(import.meta.url)) continue; // this file lists the forbidden strings
      const source = readFileSync(f, 'utf8');
      for (const bad of FORBIDDEN) if (source.includes(bad)) problems.push(`${rel(f)} contains ${bad}`);
      if (/Factory[B]ench/i.test(source)) problems.push(`${rel(f)} uses the old name`);
    }
    expect(problems).toEqual([]);
  });

  it('the physics core is deterministic and free of React and three.js', () => {
    const problems: string[] = [];
    for (const name of CORE) {
      const source = withoutComments(readFileSync(path.join(chaosDir, name), 'utf8'));
      for (const bad of CORE_FORBIDDEN) if (source.includes(bad)) problems.push(`${name} contains ${bad}`);
    }
    expect(problems).toEqual([]);
  });

  it('the checks themselves catch violations', () => {
    const inChaos = path.join(chaosDir, 'X.tsx');
    // Samples are assembled at run time so the scan of this very file does not see them as imports.
    const I = 'imp' + 'ort',
      E = 'exp' + 'ort';
    expect(specifiers(`${I} a from 'x';\n${I} { b } from "../store";\n${I} './c.css';\n${E} * from '../replay/parse';\nconst d = ${I}('../story');`)).toEqual([
      'x',
      '../store',
      '../replay/parse',
      './c.css',
      '../story',
    ]);
    expect(specifiers(`${I} type { World } from './engine';`)).toEqual(['./engine']);
    expect(withoutComments('const a = 1; // Math.random here is only a comment')).not.toContain('Math.random');
    expect(chaosImportProblem(inChaos, '../store')).not.toBeNull();
    expect(chaosImportProblem(inChaos, '../replay/parse')).not.toBeNull();
    expect(chaosImportProblem(inChaos, 'zustand')).not.toBeNull();
    expect(chaosImportProblem(inChaos, 'vitest')).not.toBeNull();
    expect(chaosImportProblem(inChaos, './engine')).toBeNull();
    expect(chaosImportProblem(inChaos, '../ui/Icons')).toBeNull();
    expect(chaosImportProblem(inChaos, '../ui/Gallery')).not.toBeNull();
    const inViewer = path.join(srcDir, 'App.tsx');
    expect(importsChaos(inViewer, './chaos/engine')).toBe(true);
    expect(importsChaos(inViewer, './chaos')).toBe(true);
    expect(importsChaos(path.join(srcDir, 'ui', 'Gallery.tsx'), '../chaos/ChaosApp')).toBe(true);
    expect(importsChaos(inViewer, './store')).toBe(false);
  });
});
