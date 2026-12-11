import { createHash, randomBytes } from 'node:crypto';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { hexOf, sha256Hex, sha256HexBytes } from './canon';
import { sha256 } from './sha256';

const enc = new TextEncoder();
const nodeHex = (bytes: Uint8Array) => createHash('sha256').update(bytes).digest('hex');

describe('pure SHA-256 (FIPS 180-4)', () => {
  it.each([
    ['', 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855'],
    ['abc', 'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad'],
    [
      'abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq',
      '248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1',
    ],
  ])('NIST vector %j', (text, digest) => {
    expect(hexOf(sha256(enc.encode(text)))).toBe(digest);
  });

  it('one million "a" (NIST long-message vector)', () => {
    expect(hexOf(sha256(new Uint8Array(1_000_000).fill(0x61)))).toBe(
      'cdc76e5c9914fb9281a1c7e284d73e67f1809a48a497200e046d39ccc7112cd0',
    );
  });

  it('matches node:crypto on every length around block and padding boundaries and on random data', () => {
    for (let n = 0; n <= 200; n++) {
      const data = randomBytes(n);
      expect(hexOf(sha256(data))).toBe(nodeHex(data));
    }
    const big = randomBytes(3 * 1024 * 1024 + 17);
    expect(hexOf(sha256(big))).toBe(nodeHex(big));
  });

  it('does not depend on the input view offset', () => {
    const backing = randomBytes(300);
    const view = backing.subarray(37, 37 + 150);
    expect(hexOf(sha256(view))).toBe(nodeHex(view));
  });
});

describe('hashing without WebCrypto (plain-HTTP origins)', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('sha256Hex and sha256HexBytes fall back to the pure implementation', async () => {
    vi.stubGlobal('crypto', {});
    expect(await sha256Hex('abc')).toBe('ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad');
    const data = randomBytes(1000);
    expect(await sha256HexBytes(data)).toBe(nodeHex(data));
  });
});
