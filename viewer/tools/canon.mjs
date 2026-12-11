// Node-only canonical JSON + SHA-256 for the fixture generator (plain JS, no TypeScript build).
// Must produce the same bytes as src/replay/canon.ts and conveyorbench.canon (Python);
// Both implementations are exercised directly by review-fixes.test.ts.
import { createHash } from 'node:crypto';

export function compareCodePoints(a, b) {
  let i = 0;
  let j = 0;
  while (i < a.length && j < b.length) {
    const ca = a.codePointAt(i);
    const cb = b.codePointAt(j);
    if (ca !== cb) return ca < cb ? -1 : 1;
    i += ca > 0xffff ? 2 : 1;
    j += cb > 0xffff ? 2 : 1;
  }
  if (i < a.length) return 1;
  if (j < b.length) return -1;
  return 0;
}

function write(value, out, path) {
  if (value === null) return out.push('null');
  switch (typeof value) {
    case 'boolean':
      return out.push(value ? 'true' : 'false');
    case 'number':
      if (!Number.isSafeInteger(value)) throw new Error(`non-integer at ${path}: ${value}`);
      return out.push(Object.is(value, -0) ? '0' : String(value));
    case 'string':
      for (let i=0;i<value.length;i++) {
        const c=value.charCodeAt(i);
        if(c>=0xd800 && c<=0xdfff) {
          const next=value.charCodeAt(i+1);
          if(c<=0xdbff && next>=0xdc00 && next<=0xdfff) { i++; continue; }
          throw new Error('lone surrogate in string');
        }
      }
      return out.push(JSON.stringify(value));
    case 'object': {
      if (Array.isArray(value)) {
        out.push('[');
        value.forEach((v, i) => {
          if (i) out.push(',');
          write(v, out, `${path}[${i}]`);
        });
        return out.push(']');
      }
      const keys = Object.keys(value).sort(compareCodePoints);
      out.push('{');
      keys.forEach((k, i) => {
        if (i) out.push(',');
        write(k, out, path);
        out.push(':');
        write(value[k], out, `${path}.${k}`);
      });
      return out.push('}');
    }
    default:
      throw new Error(`unsupported type ${typeof value} at ${path}`);
  }
}

export function canonicalJson(value) {
  const out = [];
  write(value, out, '$');
  return out.join('');
}

export function sha256Hex(text) {
  return createHash('sha256').update(text, 'utf8').digest('hex');
}

export function canonicalHash(value) {
  return sha256Hex(canonicalJson(value));
}

export function chainHash(prevHex, recordWithoutH) {
  if ('h' in recordWithoutH) throw new Error("record must not contain 'h'");
  return createHash('sha256')
    .update(Buffer.from(prevHex, 'hex'))
    .update(canonicalJson(recordWithoutH), 'utf8')
    .digest('hex');
}

// Footer seal (cbr/0.2): the chain step applied to the footer without its `seal` field.
export function footerSeal(footer) {
  const { seal: _seal, ...body } = footer;
  return chainHash(footer.fingerprint, body);
}
