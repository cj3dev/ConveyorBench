/** Fetch or read, stream-decompress, validate and verify before publishing any replay. */
import { parseReplay, parseReplayStream, verifyChain, type ChainResult } from './parse';
import { verifyKeyframes, type KeyframeVerification } from './reconstruct';
import type { Replay } from './model';
import { LIMITS } from './limits';
import { fetchReplay } from './fetch-replay';
import { Sha256Stream } from './sha256';
import { NOT_RUN, VerificationFailure, chainOutcome, keyframeOutcome, type VerificationOutcome } from './verification';

/** `load` fetches a link, `file` reads a file the user opened; both take the same road from the first byte on. `parse` is plain text. */
export type WorkerRequest = { type:'load'; url:string } | { type:'file'; file:Blob } | { type:'parse'; text:string };
export type WorkerResponse =
  | {type:'progress'; phase:'fetch'|'read'|'decode'|'parse'|'chain'|'keyframes'; detail:string}
  /**
   * `digest`: SHA-256 (hex) of the bytes exactly as they were fetched or read, before any decompression here.
   * `contentDigest`: SHA-256 of the replay's text, i.e. of those bytes after gzip decompression (the same value when
   * they were not gzip). A server may send a `.gz` file with `Content-Encoding: gzip` (vite preview does); the browser
   * then hands over the decompressed text, and `digest` is the digest of that text, not of the file. Both are absent
   * for pasted text.
   */
  | {type:'done'; replay:Replay; chain:ChainResult; keyframes:KeyframeVerification; bytes:number; digest?:string; contentDigest?:string}
  | {type:'error'; message:string; verification:VerificationOutcome};
const post=(m:WorkerResponse)=>(self as unknown as Worker).postMessage(m);

/** The bytes of a link: same-origin only, refused up front when the response declares more than the compressed budget. */
async function openLink(url:string, signal:AbortSignal):Promise<ReadableStream<Uint8Array>> {
  post({type:'progress',phase:'fetch',detail:url});
  const res=await fetchReplay(url,signal);
  if(!res.ok) throw new Error(`HTTP ${res.status} for ${url}`);
  if(!res.body) throw new Error('empty response body');
  const length=Number(res.headers.get('content-length'));
  if(length>LIMITS.compressed) throw new Error('compressed byte limit exceeded');
  return res.body;
}

/** The bytes of a file (or any Blob) the user opened: refused up front when larger than the compressed budget, like a link. */
function openFile(file:Blob):ReadableStream<Uint8Array> {
  post({type:'progress',phase:'read',detail:`${'name' in file ? String(file.name) : 'blob'} (${file.size} bytes)`});
  if(file.size>LIMITS.compressed) throw new Error('compressed byte limit exceeded');
  return file.stream();
}

/**
 * Bytes to a replay, whatever their source: counted, cut off at the deadline, then parsed under the shared limits
 * (gzip sniffing and decompression, compressed/decompressed size, line, record and depth limits live in parseReplayStream).
 */
async function parseBytes(source:ReadableStream<Uint8Array>, signal:AbortSignal):Promise<{replay:Replay; bytes:number; digest:string; contentDigest:string}> {
  let bytes=0;
  // Every byte the parser is given is hashed on its way in (`hash`), and every byte of the text it splits into records (`content`).
  const hash=new Sha256Stream(), content=new Sha256Stream();
  // The signal is on the pipe, not only on the fetch: a file stream cannot be aborted any other way.
  const counted=source.pipeThrough(new TransformStream<Uint8Array,Uint8Array>({transform(chunk,c){bytes+=chunk.length;hash.update(chunk);c.enqueue(chunk);}}),{signal});
  post({type:'progress',phase:'parse',detail:'streaming bounded replay records'});
  // parseReplayStream returns only after the source is exhausted, so the digest covers the whole file.
  const replay=await parseReplayStream(counted,{},chunk=>{content.update(chunk);});
  return {replay,bytes,digest:hash.hex(),contentDigest:content.hex()};
}

/** Hash chain, then every keyframe; a failure is thrown together with what verification concluded. */
async function verify(replay:Replay):Promise<{chain:ChainResult; keyframes:KeyframeVerification}> {
  post({type:'progress',phase:'chain',detail:`${replay.records.length} records`});
  const chain=await verifyChain(replay);
  if(!chain.ok) throw new VerificationFailure(chain.verdict==='incomplete' ? chain.reason ?? 'incomplete replay' : `integrity: FAILED at tick ${chain.failedAt ?? '?'} (hash chain): ${chain.reason}`, chainOutcome(chain));
  post({type:'progress',phase:'keyframes',detail:`${replay.keyframes.size} keyframes`});
  const keyframes=await verifyKeyframes(replay,t=>post({type:'progress',phase:'keyframes',detail:`tick ${t}`}));
  if(!keyframes.ok) throw new VerificationFailure(`integrity: FAILED at tick ${keyframes.firstMismatch ?? '?'} (keyframe): ${keyframes.reason}`, keyframeOutcome(keyframes));
  return {chain,keyframes};
}

async function run(req:WorkerRequest):Promise<void> {
  const abort=new AbortController();
  const timer=setTimeout(()=>abort.abort(new Error('60 s replay load deadline exceeded')),LIMITS.deadlineMs);
  try {
    let replay:Replay, bytes=0, digest:string|undefined, contentDigest:string|undefined;
    if(req.type==='parse') {
      replay=parseReplay(req.text, count => {bytes=count;});
    } else {
      const source=req.type==='load' ? await openLink(req.url,abort.signal) : openFile(req.file);
      ({replay,bytes,digest,contentDigest}=await parseBytes(source,abort.signal));
    }
    const {chain,keyframes}=await verify(replay);
    post(digest===undefined || contentDigest===undefined ? {type:'done',replay,chain,keyframes,bytes} : {type:'done',replay,chain,keyframes,bytes,digest,contentDigest});
  } finally { clearTimeout(timer); abort.abort(); }
}
self.onmessage=(ev:MessageEvent<WorkerRequest>)=>{
  run(ev.data).catch((e:unknown)=>post({type:'error',message:e instanceof Error ? e.message : String(e),verification:e instanceof VerificationFailure ? e.outcome : NOT_RUN}));
};
