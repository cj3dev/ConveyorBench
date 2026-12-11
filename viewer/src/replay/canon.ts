import { sha256 } from './sha256';
/**
 * Canonical JSON and hashing: the TypeScript twin of `conveyorbench.canon` (spec 03 section 4.4,
 * 07 section 5). Output bytes must equal Python's
 * `json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)`.
 * Pinned by test-fixtures/canon-parity.json, which was produced by the Python implementation.
 */

export class CanonicalError extends Error {
  override name = 'CanonicalError';
}

export type Canonical = null | boolean | number | string | Canonical[] | { [key: string]: Canonical };

/** Python's sort_keys sorts by Unicode code point; JS `<` compares UTF-16 code units. */
export function compareCodePoints(a: string, b: string): number {
  const la = a.length;
  const lb = b.length;
  let i = 0;
  let j = 0;
  while (i < la && j < lb) {
    const ca = a.codePointAt(i) as number;
    const cb = b.codePointAt(j) as number;
    if (ca !== cb) return ca < cb ? -1 : 1;
    i += ca > 0xffff ? 2 : 1;
    j += cb > 0xffff ? 2 : 1;
  }
  if (i < la) return 1;
  if (j < lb) return -1;
  return 0;
}

function encodeString(s: string): string {
  // JSON.stringify escapes exactly the characters Python escapes with ensure_ascii=False:
  // '"', '\\' and control characters below U+0020 (short forms for \b \f \n \r \t).
  // Python leaves U+007F and all non-ASCII characters unescaped, as does JSON.stringify.
  // Lone surrogates are not representable in UTF-8 and cannot appear in valid replay text.
  for (let i = 0; i < s.length; i++) {
    const c = s.charCodeAt(i);
    if (c >= 0xd800 && c <= 0xdfff) {
      const next = s.charCodeAt(i + 1);
      if (c <= 0xdbff && next >= 0xdc00 && next <= 0xdfff) {
        i++;
        continue;
      }
      throw new CanonicalError('lone surrogate in string');
    }
  }
  return JSON.stringify(s);
}

function write(value: unknown, out: string[], path: string): void {
  if (value === null) {
    out.push('null');
    return;
  }
  switch (typeof value) {
    case 'boolean':
      out.push(value ? 'true' : 'false');
      return;
    case 'number':
      if (!Number.isSafeInteger(value)) {
        throw new CanonicalError(`non-integer or unsafe number at ${path}: ${String(value)}`);
      }
      out.push(Object.is(value, -0) ? '0' : String(value));
      return;
    case 'string':
      out.push(encodeString(value));
      return;
    case 'object': {
      if (Array.isArray(value)) {
        out.push('[');
        for (let i = 0; i < value.length; i++) {
          if (i > 0) out.push(',');
          write(value[i], out, `${path}[${i}]`);
        }
        out.push(']');
        return;
      }
      const obj = value as Record<string, unknown>;
      const keys = Object.keys(obj).sort(compareCodePoints);
      out.push('{');
      for (let i = 0; i < keys.length; i++) {
        const k = keys[i] as string;
        if (i > 0) out.push(',');
        out.push(encodeString(k), ':');
        write(obj[k], out, `${path}.${k}`);
      }
      out.push('}');
      return;
    }
    default:
      throw new CanonicalError(`unsupported type ${typeof value} at ${path}`);
  }
}

/** Canonical JSON text (UTF-8 when encoded with TextEncoder). Throws on floats, bigints, undefined. */
export function canonicalJson(value: unknown): string {
  const out: string[] = [];
  write(value, out, '$');
  return out.join('');
}

const encoder = new TextEncoder();

/** WebCrypto when the page is a secure context; otherwise null (plain-HTTP origins). */
function subtle(): SubtleCrypto | null {
  const c = globalThis.crypto as Crypto | undefined;
  return c && c.subtle ? c.subtle : null;
}

export function hexOf(bytes: ArrayBuffer | Uint8Array): string {
  const u = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
  let s = '';
  for (let i = 0; i < u.length; i++) s += (u[i] as number).toString(16).padStart(2, '0');
  return s;
}

export function bytesOfHex(hex: string): Uint8Array {
  if (hex.length % 2 !== 0 || /[^0-9a-f]/.test(hex)) throw new CanonicalError(`bad hex: ${hex}`);
  const out = new Uint8Array(hex.length / 2);
  for (let i = 0; i < out.length; i++) out[i] = parseInt(hex.slice(2 * i, 2 * i + 2), 16);
  return out;
}

/** SHA-256 hex digest of a UTF-8 text (WebCrypto, or the built-in implementation without it). */
export async function sha256Hex(text: string): Promise<string> {
  return sha256HexBytes(encoder.encode(text));
}

export async function sha256HexBytes(bytes: Uint8Array): Promise<string> {
  const webCrypto = subtle();
  if (webCrypto) return hexOf(await webCrypto.digest('SHA-256', bytes as BufferSource));
  return hexOf(sha256(bytes));
}

/** SHA-256(canonical_json(value)): scenario identity and keyframe state_hash. */
export async function canonicalHash(value: unknown): Promise<string> {
  return sha256Hex(canonicalJson(value));
}

/** Replay chain step: SHA-256(bytes.fromhex(prev) || canonical_json(record without 'h')). */
export async function chainHash(prevHex: string, recordWithoutH: Record<string, unknown>): Promise<string> {
  if ('h' in recordWithoutH) throw new CanonicalError("record passed to chainHash must not contain 'h'");
  const prev = bytesOfHex(prevHex);
  const body = encoder.encode(canonicalJson(recordWithoutH));
  const joined = new Uint8Array(prev.length + body.length);
  joined.set(prev, 0);
  joined.set(body, prev.length);
  return sha256HexBytes(joined);
}

/**
 * Footer seal (cbr/0.2): SHA-256(bytes.fromhex(footer.fingerprint) || canonical_json(footer without 'seal')).
 * The chain step applied to the footer body, so its ticks, status and engine_metrics are bound to the chain;
 * `fingerprint` stays the last chained h. Unkeyed, like the chain: it shows the file is consistent with itself.
 */
export async function footerSeal(footer: { fingerprint: string }): Promise<string> {
  const { seal: _seal, ...body } = footer as { fingerprint: string; seal?: unknown } & Record<string, unknown>;
  return chainHash(footer.fingerprint, body);
}
