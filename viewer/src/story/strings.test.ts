import { readdirSync, readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';
import { STR } from './strings';

const here = path.dirname(fileURLToPath(import.meta.url));
const simpleDir = path.resolve(here, '../ui/simple');

/** The JSX text children of a component source: what stands between a `>` and the next `<` once `{…}` expressions are removed. */
export function jsxText(source: string): string[] {
  let s = source.replace(/\/\*[\s\S]*?\*\//g, '').replace(/^\s*\/\/.*$/gm, '');
  for (let previous = ''; previous !== s; ) {
    previous = s;
    s = s.replace(/\{[^{}]*\}/g, '');
  }
  const found: string[] = [];
  for (const m of s.matchAll(/>([^<>]*)</g)) {
    const text = (m[1] as string).trim();
    if (/[A-Za-z]{2,}/.test(text)) found.push(text);
  }
  return found;
}

describe('every word of the simple screen and the gallery lives in src/story', () => {
  const sources = [...readdirSync(simpleDir).filter((f) => f.endsWith('.tsx')).map((f) => path.join(simpleDir, f)), path.resolve(here, '../ui/Gallery.tsx')];
  for (const file of sources) {
    it(`${path.basename(file)} renders no text of its own`, () => {
      expect(jsxText(readFileSync(file, 'utf8'))).toEqual([]);
    });
  }
  it('the check itself sees text that a component would render', () => {
    expect(jsxText('<b>Key moments</b>')).toEqual(['Key moments']);
    expect(jsxText('<b>{STR.keyMoments}</b>')).toEqual([]);
    expect(jsxText('<span>{m.map((x) => <i>{x}</i>)}</span>')).toEqual([]);
    expect(jsxText('<span title="Jump">{clock(t)} · {label}</span>')).toEqual([]);
    expect(jsxText('<p className="muted">\n  loading…\n</p>')).toEqual(['loading…']);
  });
  it('speaks of minutes and speeds without jargon', () => {
    expect(STR.speedHint(1)).toBe('Play at 1× speed: one minute of the shift takes a minute');
    expect(STR.speedHint(4)).toBe('Play at 4× speed: one minute of the shift takes 15 seconds');
    expect(STR.speedHint(64)).toBe('Play at 64× speed: one minute of the shift takes 1 second');
    expect(STR.clockLine('minute 7 of 60', 8)).toBe('minute 7 of 60 · 8×');
    expect(STR.badge.selfConsistent.word).toBe('Self-consistent'); // the mark beside it is drawn, not a character the fonts may lack
    expect(STR.asStated('my-controller')).toBe('my-controller (as stated in the file)');
    expect(STR.goalLine('at least 98%')).toBe('goal: at least 98%');
  });
});
