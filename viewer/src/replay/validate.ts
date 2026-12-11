// Runtime interpreter for the authoritative schema's used vocabulary; no generated type casts
// substitute for validation. Schema additions with unsupported keywords fail closed.
import wire from '../../../schemas/conveyorbench-0.1.schema.json';
import { ID } from './limits';
import { canonicalJson } from './canon';

type Schema = { [key: string]: any };
const defs: Record<string, Schema> = wire.$defs;
const has = (o: object, k: string) => Object.hasOwn(o, k);
const supported = new Set(['$ref','type','oneOf','const','enum','minimum','maximum','pattern','maxLength','minItems','maxItems','uniqueItems','prefixItems','items','required','properties','additionalProperties','description','title']);

function validate(v: unknown, s: Schema, path: string): void {
  const fail = (detail: string): never => { throw new Error(`schema ${path}: ${detail}`); };
  for (const k of Object.keys(s)) if (!supported.has(k)) fail(`unsupported schema keyword ${k}`);
  if (s.$ref) { const name = s.$ref.split('/').at(-1); if (!has(defs,name)) fail('unknown schema ref'); validate(v, defs[name]!, `${path} (${name})`); return; }
  if (s.oneOf) {
    let count = 0;
    for (const branch of s.oneOf) { try { validate(v,branch,path); count++; } catch { /* try next shape */ } }
    if (count !== 1) fail('expected exactly one union shape');
  }
  if (has(s,'const') && v !== s.const) fail(`expected ${s.const}`);
  if (s.enum && !s.enum.includes(v)) fail('invalid enum');
  if (s.type) {
    const valid = s.type === 'array' ? Array.isArray(v) : s.type === 'object' ? typeof v === 'object' && v !== null && !Array.isArray(v) : s.type === 'integer' ? typeof v === 'number' && Number.isSafeInteger(v) : s.type === 'null' ? v === null : typeof v === s.type;
    if (!valid) fail(`expected ${s.type}`);
  }
  if (typeof v === 'number') {
    if (!Number.isSafeInteger(v) || (s.minimum !== undefined && v < s.minimum) || (s.maximum !== undefined && v > s.maximum)) fail('integer out of range');
  } else if (typeof v === 'string') {
    if (s.pattern && !new RegExp(s.pattern).test(v)) fail('string pattern');
    if (s.maxLength !== undefined && [...v].length > s.maxLength) fail('string too long');
  } else if (Array.isArray(v)) {
    if ((s.minItems !== undefined && v.length < s.minItems) || (s.maxItems !== undefined && v.length > s.maxItems)) fail('tuple/array length');
    if (s.uniqueItems && new Set(v.map(x=>canonicalJson(x))).size !== v.length) fail('duplicate array entries');
    for (let i=0; i<v.length; i++) {
      const child = s.prefixItems?.[i] ?? s.items;
      if (child === false) fail('extra tuple item');
      if (child && typeof child === 'object') validate(v[i],child,`${path}[${i}]`);
    }
  } else if (typeof v === 'object' && v !== null) {
    const obj = v as Record<string,unknown>;
    for (const k of s.required ?? []) if (!has(obj,k)) fail(`missing ${k}`);
    for (const k of Object.keys(obj)) {
      if (s.properties && has(s.properties,k)) validate(obj[k],s.properties[k],`${path}.${k}`);
      else if (s.additionalProperties === false) fail(`extra property ${k}`);
      else if (s.additionalProperties && typeof s.additionalProperties === 'object') validate(obj[k],s.additionalProperties,`${path}.${k}`);
    }
  }
}

export function validateRecord(record: unknown): void {
  // Also rejects lone escaped surrogates, unsafe numbers in free-form rejected bodies/metrics.
  canonicalJson(record);
  const r = record as Record<string, any>;
  const names: Record<string,string> = {header:'ReplayHeader',tick:'ReplayTick',keyframe:'ReplayKeyframe',footer:'ReplayFooter'};
  if (!r || typeof r !== 'object' || !has(names,r.type)) throw new Error('record must have a known type');
  validate(r, defs[names[r.type]!]!, '$');
  const keys = (o: object) => { for (const id of Object.keys(o)) if (!ID.test(id)) throw new Error(`invalid dictionary id ${id}`); };
  if (r.type === 'keyframe') {
    const s=r.state;
    for (const o of [s.belts,s.queues,s.bins,s.ctrl.merges,s.ctrl.tables,s.faults.seg,s.faults.stuck,s.faults.chute,s.faults.lockout,s.rr]) keys(o);
    for (const table of Object.values(s.ctrl.tables)) keys(table as object);
    for (const id of Object.keys(s.items)) if (!/^[1-9][0-9]*$/.test(id) || !Number.isSafeInteger(Number(id))) throw new Error('invalid item dictionary id');
  }
  if (r.type === 'tick') {
    for (const [,action] of r.act.ok) if (action.op === 'set_table') keys(action.table);
    for (const s of r.st) {
      if (!ID.test(s[1])) throw new Error('invalid status id');
      const valid = s[0] === 'seg' ? s.length===3 && ['RUNNING','STOPPED','FAULTED','LOCKED_OUT'].includes(s[2])
        : s[0] === 'chute' ? s.length===3 && ['OK','BLOCKED'].includes(s[2])
        : s[0] === 'div' ? s.length===4 && (s[2]==='OK' ? s[3]===null : s[2]==='STUCK' && Number.isSafeInteger(s[3]) && s[3]>=0)
        : s[0] === 'merge' ? s.length===4 && (s[2]==='ROUND_ROBIN' ? s[3]===null : s[2]==='PRIORITY' && Array.isArray(s[3]) && s[3].every((x:unknown)=> typeof x==='string' && ID.test(x))) : false;
      if (!valid) throw new Error('invalid status tuple');
    }
  }
}
