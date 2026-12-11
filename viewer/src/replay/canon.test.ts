import { describe, expect, it } from 'vitest';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import { CanonicalError, canonicalHash, canonicalJson, chainHash, compareCodePoints, sha256Hex } from './canon';

const here = path.dirname(fileURLToPath(import.meta.url));
type Case = { name: string; value: unknown; canonical: string; sha256: string };
type Parity = {
  cases: Case[];
  chain: { header: Record<string, unknown>; h0: string; record: Record<string, unknown>; h1: string; h2: string };
};
const nodeCanon = await import('../../tools/canon.mjs');
const parity = JSON.parse(readFileSync(path.join(here, '../../test-fixtures/canon-parity.json'), 'utf8')) as Parity;

describe('canonicalJson parity with conveyorbench.canon (Python)', () => {
  for (const c of parity.cases) {
    it(`matches Python bytes: ${c.name}`, async () => {
      expect(canonicalJson(c.value)).toBe(c.canonical);
      expect(nodeCanon.canonicalJson(c.value)).toBe(c.canonical);
      expect(nodeCanon.canonicalHash(c.value)).toBe(c.sha256);
      expect(await canonicalHash(c.value)).toBe(c.sha256);
    });
  }

  it('recomputes the chain fixture', async () => {
    const { header, h0, record, h1, h2 } = parity.chain;
    expect(await canonicalHash(header)).toBe(h0);
    expect(await chainHash(h0, record)).toBe(h1);
    expect(nodeCanon.canonicalHash(header)).toBe(h0);
    expect(nodeCanon.chainHash(h0,record)).toBe(h1);
    const kf = { type: 'keyframe', t: 0, state: { a: 1 }, state_hash: await canonicalHash({ a: 1 }) };
    expect(await chainHash(h1, kf)).toBe(h2);
    expect(nodeCanon.chainHash(h1,kf)).toBe(h2);
  });
});

describe('canonicalJson rejects non-canonical data', () => {
  it('rejects floats', () => {
    expect(() => canonicalJson({ a: [1, 2.5] })).toThrow(CanonicalError);
  });
  it('rejects unsafe integers and NaN', () => {
    expect(() => canonicalJson({ a: 2 ** 53 })).toThrow(CanonicalError);
    expect(() => canonicalJson({ a: Number.NaN })).toThrow(CanonicalError);
  });
  it('rejects undefined and bigint', () => {
    expect(() => canonicalJson({ a: undefined })).toThrow(CanonicalError);
    expect(() => canonicalJson({ a: 1n })).toThrow(CanonicalError);
  });
  it('refuses a record that already has h in chainHash', async () => {
    await expect(chainHash('00'.repeat(32), { h: 'x' })).rejects.toThrow(CanonicalError);
  });
  it('sorts keys by code point, not UTF-16 unit', () => {
    // U+FF5E (fullwidth tilde, one UTF-16 unit) vs U+1F600 (astral, surrogate pair starting 0xD83D)
    expect(compareCodePoints('\u{1F600}', '～')).toBe(1);
    expect(canonicalJson({ '～': 1, '\u{1F600}': 2 })).toBe('{"～":1,"\u{1F600}":2}');
  });
  it('sha256Hex of empty string is the known digest', async () => {
    expect(await sha256Hex('')).toBe('e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855');
  });
});
