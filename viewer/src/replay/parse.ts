import { canonicalHash, chainHash, footerSeal } from './canon';
import type { KeyframeRecord, Replay, TickRecord } from './model';
import type { ReplayFooter, ReplayHeader } from './types';
import { BUDGETS, LIMITS, checkHeaderBudget, checkTickBudget, scanJson } from './limits';
import { validateRecord } from './validate';

/** The only replay format this viewer reads. cbr/0.2 sealed the footer into the hash chain (ReplayFooter.seal). */
export const REPLAY_FORMAT = 'cbr/0.2';
/** Formats that used to be read: refused with a message that says the file is older, not that it is broken. */
export const OLDER_REPLAY_FORMATS: readonly string[] = ['fbr/0.1'];
export function formatRefusal(found: unknown): string {
  return typeof found === 'string' && OLDER_REPLAY_FORMATS.includes(found)
    ? `older replay format ${found}: this viewer reads ${REPLAY_FORMAT} only (its footer is sealed into the hash chain); record the run again`
    : `unsupported replay format ${found}`;
}

export class ReplayParseError extends Error {
  override name = 'ReplayParseError';
  constructor(message: string, public readonly line: number) { super(`line ${line}: ${message}`); }
}
function need(cond: unknown, msg: string, line: number): asserts cond {
  if (!cond) throw new ReplayParseError(msg, line);
}

/** Everything the builder enforces on parsed records: the record and depth limits, and the budgets on values. */
type ParseLimits = Record<'records' | 'depth' | 'lineValues' | 'fileValues' | 'actionsPerTick' | 'rejectionBodyBytes' | 'notesPerTick' | 'rejectionsPerFile', number>;
const PARSE_LIMITS: ParseLimits = { ...LIMITS, ...BUDGETS };

class ReplayBuilder {
  private header: ReplayHeader | null = null;
  private footer: ReplayFooter | null = null;
  private ticks: TickRecord[] = [];
  private keyframes = new Map<number, KeyframeRecord>();
  private records: Replay['records'] = [];
  private lineNo = 0;
  /** JSON values scanned so far, and rejected actions recorded so far, over the whole replay. */
  private values = 0;
  private rejections = 0;
  constructor(private limits: ParseLimits = PARSE_LIMITS) {}
  line(line: string): void {
    const n = ++this.lineNo;
    if (!line.trim()) return;
    need(this.records.length < this.limits.records, 'record count limit exceeded', n);
    let r: Replay['records'][number];
    try {
      // Counted before JSON.parse allocates anything: a record or a replay over its value budget is never built.
      this.values += scanJson(line, this.limits.depth, this.limits.lineValues);
      if (this.values > this.limits.fileValues) throw new Error(`value count limit exceeded: more than ${this.limits.fileValues} JSON values in the replay`);
      const raw = JSON.parse(line, (_key,value) => {
        if(typeof value==='number' && value===0) return 0; // Python parses integer -0 as 0.
        if(value && typeof value==='object' && !Array.isArray(value)) Object.setPrototypeOf(value,null);
        return value;
      });
      if (raw?.type === 'header' && raw.format !== REPLAY_FORMAT) throw new Error(formatRefusal(raw.format));
      validateRecord(raw);
      r = raw;
      if (r.type === 'header') checkHeaderBudget(r);
      if (r.type === 'tick') {
        this.rejections += checkTickBudget(r, this.limits);
        if (this.rejections > this.limits.rejectionsPerFile) throw new Error(`the replay records more than ${this.limits.rejectionsPerFile} rejected actions; the viewer does not open it`);
      }
    } catch (e) { throw new ReplayParseError(e instanceof Error ? e.message : String(e), n); }
    need(!this.footer, 'record after footer', n);
    const prev = this.records.at(-1);
    // A nonperiodic keyframe is legal only at the end; a periodic one is mandatory immediately.
    if (prev?.type === 'keyframe' && (prev.t + 1) % 60 !== 0) need(r.type === 'footer', 'extra non-final keyframe', n);
    if (prev?.type === 'tick' && (prev.t + 1) % 60 === 0) need(r.type === 'keyframe', `missing periodic keyframe t=${prev.t}`, n);
    switch (r.type) {
      case 'header':
        need(!this.header && this.records.length === 0, 'header must be first and unique', n);
        this.header = r;
        break;
      case 'tick':
        need(this.header, 'tick before header', n);
        need(r.t === this.ticks.length, `expected tick ${this.ticks.length}, got ${r.t}`, n);
        need(r.t < this.header.horizon, 'tick exceeds header horizon', n);
        this.ticks.push(r);
        break;
      case 'keyframe':
        need(this.header, 'keyframe before header', n);
        need(prev?.type === 'tick' && prev.t === r.t, `keyframe t=${r.t} must be immediately after its tick`, n);
        need(r.state.t === r.t, 'keyframe.state.t must equal keyframe.t', n);
        need(!this.keyframes.has(r.t), 'duplicate keyframe', n);
        this.keyframes.set(r.t, r);
        break;
      case 'footer':
        need(this.header, 'footer before header', n);
        need(r.ticks === this.ticks.length, 'footer.ticks does not match recorded ticks', n);
        need(!this.ticks.length || prev?.type === 'keyframe', 'missing final keyframe', n);
        need(r.status !== 'OK' || r.ticks === this.header.horizon, 'OK footer before header horizon', n);
        this.footer = r;
        break;
    }
    this.records.push(r);
  }
  finish(): Replay {
    need(this.header, 'replay has no header', 0);
    return { header:this.header, ticks:this.ticks, keyframes:this.keyframes, footer:this.footer, records:this.records };
  }
}

/** Synchronous text entry point for tests/local text; no whole-text split allocation. */
export function parseReplay(text: string, onBytes?: (bytes:number)=>void, overrides: Overrides = {}): Replay {
  need(text.length <= LIMITS.decompressed, 'decompressed byte limit exceeded',0);
  const builder = new ReplayBuilder(limitsWith(overrides));
  const encoder = new TextEncoder();
  let start=0, total=0;
  while (start < text.length) {
    let end = text.indexOf('\n',start); if (end < 0) end=text.length;
    need(end-start <= LIMITS.line, 'line byte limit exceeded',0);
    const line=text.slice(start,end);
    const bytes=encoder.encode(line).length;
    need(bytes <= LIMITS.line, 'line byte limit exceeded',0);
    total += bytes + (end < text.length ? 1 : 0);
    need(total <= LIMITS.decompressed, 'decompressed byte limit exceeded',0);
    builder.line(line);
    start=end+1;
  }
  onBytes?.(total);
  return builder.finish();
}

export interface ChainResult { ok: boolean; verdict?: 'verified' | 'incomplete' | 'failed'; failedAt?: number; reason?: string; fingerprint: string }
export async function verifyChain(replay: Replay): Promise<ChainResult> {
  let h=await canonicalHash(replay.header);
  for (const rec of replay.records) {
    if (rec.type === 'header' || rec.type === 'footer') continue;
    const {h:recorded,...body}=rec;
    const expected=await chainHash(h,body);
    if (expected!==recorded) return {ok:false,verdict:'failed',failedAt:rec.t,reason:`${rec.type} t=${rec.t}: h does not recompute`,fingerprint:h};
    h=expected;
  }
  if (!replay.footer) return {ok:false,verdict:'incomplete',reason:'incomplete replay: missing footer',fingerprint:h};
  if (replay.footer.fingerprint!==h) return {ok:false,verdict:'failed',failedAt:replay.ticks.length-1,reason:'footer fingerprint does not match the last h',fingerprint:h};
  // The footer comes after the last h, so the chain alone does not cover its ticks, status and engine_metrics.
  // The seal does: it is the chain step applied to the footer itself. A missing or wrong seal fails the check.
  const seal: unknown = replay.footer.seal;
  if (typeof seal !== 'string') return {ok:false,verdict:'failed',failedAt:replay.ticks.length-1,reason:'footer has no seal',fingerprint:h};
  if (seal !== await footerSeal(replay.footer)) return {ok:false,verdict:'failed',failedAt:replay.ticks.length-1,reason:'footer seal does not recompute: status, tick count or counts differ from what was recorded',fingerprint:h};
  return {ok:true,verdict:'verified',fingerprint:h};
}

type Overrides = Partial<Record<keyof typeof LIMITS | keyof ParseLimits, number>>;
/** Lower limits are injectable for cheap boundary tests; callers cannot raise production limits. */
function limitsWith(overrides: Overrides) {
  return Object.fromEntries(Object.entries({...LIMITS,...BUDGETS}).map(([k,v])=>[k, Math.min(v,overrides[k as keyof Overrides] ?? v)])) as Record<keyof typeof LIMITS | keyof typeof BUDGETS,number>;
}

/**
 * Bounded gzip sniffing, decompression and byte-based line splitting. Cancels upstream on failure.
 * `onContent` sees every byte of the replay's text exactly as it is split into lines (after decompression, if any).
 */
async function* replayLines(input: ReadableStream<Uint8Array>, overrides: Overrides = {}, onContent?: (chunk: Uint8Array) => void): AsyncGenerator<string> {
  const limits=limitsWith(overrides);
  const source=input.getReader();
  let compressed=0;
  const take=async () => {
    const r=await source.read();
    if (!r.done) { compressed+=r.value.byteLength; if(compressed>limits.compressed) throw new Error('compressed byte limit exceeded'); }
    return r;
  };
  let reader: ReadableStreamDefaultReader<Uint8Array> | undefined;
  try {
    const prefix: Uint8Array[]=[];
    let size=0;
    while(size<2) { const r=await take(); if(r.done) break; prefix.push(r.value); size+=r.value.length; }
    const magic=prefix.flatMap(c=>Array.from(c.subarray(0,2))).slice(0,2);
    let pi=0;
    const bounded=new ReadableStream<Uint8Array>({
      async pull(controller) {
        try {
          if(pi<prefix.length) { controller.enqueue(prefix[pi++]!); return; }
          const r=await take(); if(r.done) controller.close(); else controller.enqueue(r.value);
        } catch(e) { controller.error(e); }
      },
      cancel(reason) { return source.cancel(reason); },
    }, {highWaterMark:0});
    const gz=magic[0]===0x1f && magic[1]===0x8b;
    reader=(gz ? (bounded as ReadableStream<BufferSource>).pipeThrough(new DecompressionStream('gzip')) : bounded).getReader();
    const decoder=new TextDecoder('utf-8',{fatal:true, ignoreBOM:true});
    let total=0, length=0;
    // A single growing line buffer bounds overhead even with one-byte network chunks.
    let buffer=new Uint8Array(Math.min(4096,limits.line+1));
    const append=(piece:Uint8Array, newline:boolean) => {
      const wanted=length+piece.length;
      if(wanted-(newline?1:0)>limits.line) throw new Error('line byte limit exceeded');
      if(wanted>buffer.length) {
        const next=new Uint8Array(Math.min(limits.line+1,Math.max(wanted,buffer.length*2)));
        next.set(buffer.subarray(0,length)); buffer=next;
      }
      buffer.set(piece,length);length=wanted;
    };
    while(true) {
      const r=await reader.read(); if(r.done) break;
      const chunk=r.value;
      total+=chunk.byteLength;
      if(total>limits.decompressed) throw new Error('decompressed byte limit exceeded');
      onContent?.(chunk);
      let start=0;
      for(let i=0;i<chunk.length;i++) {
        if(chunk[i]!==10) continue;
        append(chunk.subarray(start,i+1),true);
        yield decoder.decode(buffer.subarray(0,length));
        length=0; start=i+1;
      }
      if(start<chunk.length) append(chunk.subarray(start),false);
    }
    if(length) yield decoder.decode(buffer.subarray(0,length));
  } finally {
    await reader?.cancel().catch(()=>{});
    await source.cancel().catch(()=>{});
    source.releaseLock();
  }
}

export async function parseReplayStream(input: ReadableStream<Uint8Array>, overrides: Overrides = {}, onContent?: (chunk: Uint8Array) => void): Promise<Replay> {
  const builder=new ReplayBuilder(limitsWith(overrides));
  for await (const line of replayLines(input,overrides,onContent)) builder.line(line);
  return builder.finish();
}

/** Compatibility helper; the worker consumes lines directly and never collects decompressed text. */
export async function decodeReplayBytes(bytes: Uint8Array, overrides: Overrides = {}): Promise<string> {
  const parts:string[]=[];
  for await(const line of replayLines(new Blob([bytes as BlobPart]).stream(),overrides)) parts.push(line);
  return parts.join('');
}
