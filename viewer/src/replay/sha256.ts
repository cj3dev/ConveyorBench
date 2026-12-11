/**
 * SHA-256 (FIPS 180-4) in plain TypeScript.
 *
 * Fallback for pages that are not a secure context (plain-HTTP origins other
 * than localhost), where WebCrypto's crypto.subtle does not exist. Replays are
 * still verified byte for byte; only the hashing implementation differs.
 */

const K = new Uint32Array([
  0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
  0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
  0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
  0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
  0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
  0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
  0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
  0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
]);

const INITIAL = [0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19];

const ror = (x: number, n: number): number => (x >>> n) | (x << (32 - n));

function compress(state: Uint32Array, w: Uint32Array, data: Uint8Array, offset: number): void {
  for (let i = 0; i < 16; i++) {
    const j = offset + 4 * i;
    w[i] =
      (((data[j] as number) << 24) |
        ((data[j + 1] as number) << 16) |
        ((data[j + 2] as number) << 8) |
        (data[j + 3] as number)) >>>
      0;
  }
  for (let i = 16; i < 64; i++) {
    const w15 = w[i - 15] as number;
    const w2 = w[i - 2] as number;
    const s0 = ror(w15, 7) ^ ror(w15, 18) ^ (w15 >>> 3);
    const s1 = ror(w2, 17) ^ ror(w2, 19) ^ (w2 >>> 10);
    w[i] = ((w[i - 16] as number) + s0 + (w[i - 7] as number) + s1) >>> 0;
  }
  let a = state[0] as number;
  let b = state[1] as number;
  let c = state[2] as number;
  let d = state[3] as number;
  let e = state[4] as number;
  let f = state[5] as number;
  let g = state[6] as number;
  let h = state[7] as number;
  for (let i = 0; i < 64; i++) {
    const t1 = (h + (ror(e, 6) ^ ror(e, 11) ^ ror(e, 25)) + ((e & f) ^ (~e & g)) + (K[i] as number) + (w[i] as number)) >>> 0;
    const t2 = ((ror(a, 2) ^ ror(a, 13) ^ ror(a, 22)) + ((a & b) ^ (a & c) ^ (b & c))) >>> 0;
    h = g;
    g = f;
    f = e;
    e = (d + t1) >>> 0;
    d = c;
    c = b;
    b = a;
    a = (t1 + t2) >>> 0;
  }
  state[0] = ((state[0] as number) + a) >>> 0;
  state[1] = ((state[1] as number) + b) >>> 0;
  state[2] = ((state[2] as number) + c) >>> 0;
  state[3] = ((state[3] as number) + d) >>> 0;
  state[4] = ((state[4] as number) + e) >>> 0;
  state[5] = ((state[5] as number) + f) >>> 0;
  state[6] = ((state[6] as number) + g) >>> 0;
  state[7] = ((state[7] as number) + h) >>> 0;
}

/** SHA-256 digest (32 bytes) of `data`. Full blocks are read in place; only the tail is copied. */
export function sha256(data: Uint8Array): Uint8Array {
  const state = new Uint32Array(INITIAL);
  const w = new Uint32Array(64);
  const length = data.length;
  const full = length - (length % 64);
  for (let offset = 0; offset < full; offset += 64) compress(state, w, data, offset);
  const remainder = length - full;
  const tail = new Uint8Array(remainder + 9 <= 64 ? 64 : 128);
  tail.set(data.subarray(full));
  tail[remainder] = 0x80;
  const bits = length * 8; // exact below 2^53
  const high = Math.floor(bits / 0x100000000);
  const low = bits >>> 0;
  const end = tail.length;
  tail[end - 8] = (high >>> 24) & 0xff;
  tail[end - 7] = (high >>> 16) & 0xff;
  tail[end - 6] = (high >>> 8) & 0xff;
  tail[end - 5] = high & 0xff;
  tail[end - 4] = (low >>> 24) & 0xff;
  tail[end - 3] = (low >>> 16) & 0xff;
  tail[end - 2] = (low >>> 8) & 0xff;
  tail[end - 1] = low & 0xff;
  for (let offset = 0; offset < end; offset += 64) compress(state, w, tail, offset);
  const out = new Uint8Array(32);
  for (let i = 0; i < 8; i++) {
    const v = state[i] as number;
    out[4 * i] = v >>> 24;
    out[4 * i + 1] = (v >>> 16) & 0xff;
    out[4 * i + 2] = (v >>> 8) & 0xff;
    out[4 * i + 3] = v & 0xff;
  }
  return out;
}

/**
 * SHA-256 over bytes that arrive in pieces (a file or a download being streamed): `update` each piece, then `hex`.
 * Used for the digest of a replay's bytes as they were fetched, which the page compares with the gallery's record.
 * A hasher is finished by `hex`; it cannot be updated afterwards.
 */
export class Sha256Stream {
  private readonly state = new Uint32Array(INITIAL);
  private readonly w = new Uint32Array(64);
  private readonly block = new Uint8Array(64);
  private filled = 0;
  private length = 0;
  private done: string | null = null;

  update(data: Uint8Array): this {
    if (this.done !== null) throw new Error('SHA-256 stream already finished');
    this.length += data.length;
    let offset = 0;
    if (this.filled > 0) {
      const take = Math.min(64 - this.filled, data.length);
      this.block.set(data.subarray(0, take), this.filled);
      this.filled += take;
      offset = take;
      if (this.filled < 64) return this;
      compress(this.state, this.w, this.block, 0);
      this.filled = 0;
    }
    for (; offset + 64 <= data.length; offset += 64) compress(this.state, this.w, data, offset);
    if (offset < data.length) {
      this.block.set(data.subarray(offset));
      this.filled = data.length - offset;
    }
    return this;
  }

  /** The digest as 64 lowercase hex characters. */
  hex(): string {
    if (this.done !== null) return this.done;
    const tail = new Uint8Array(this.filled + 9 <= 64 ? 64 : 128);
    tail.set(this.block.subarray(0, this.filled));
    tail[this.filled] = 0x80;
    const bits = this.length * 8; // exact below 2^53
    const high = Math.floor(bits / 0x100000000);
    const low = bits >>> 0;
    const end = tail.length;
    for (let i = 0; i < 4; i++) {
      tail[end - 8 + i] = (high >>> (24 - 8 * i)) & 0xff;
      tail[end - 4 + i] = (low >>> (24 - 8 * i)) & 0xff;
    }
    for (let offset = 0; offset < end; offset += 64) compress(this.state, this.w, tail, offset);
    let hex = '';
    for (let i = 0; i < 8; i++) hex += (this.state[i] as number).toString(16).padStart(8, '0');
    this.done = hex;
    return hex;
  }
}
