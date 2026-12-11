/**
 * CHAOS mode (just for fun, not part of the benchmark): a small seeded PRNG for the toy physics core.
 * The core never calls Math.random or reads the clock; whoever builds a world passes one of these in.
 */
export type Rng = () => number;

/** mulberry32: a tiny 32-bit generator, returns floats in [0, 1). Same seed, same sequence. */
export function mulberry32(seed: number): Rng {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}
