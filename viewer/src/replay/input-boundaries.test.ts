import { afterEach, describe, expect, it, vi } from 'vitest';
import { gzipSync } from 'node:zlib';
import { parseReplay, parseReplayStream, decodeReplayBytes, verifyChain } from './parse';
import { checkLayoutBudget, LIMITS } from './limits';
import { canonicalHash, chainHash, footerSeal } from './canon';
import { initialState, toKeyframeState, verifyKeyframes } from './reconstruct';
import { loadFixtureText } from './test-util';
import { useViewer } from '../store';

const text=loadFixtureText('synth-small-001.cbr.jsonl');
const rs=()=>text.trim().split('\n').map(s=>JSON.parse(s));
const encode=(records:unknown[])=>records.map(JSON.stringify).join('\n');
const bytes=(s:string)=>new TextEncoder().encode(s);
const stream=(u:Uint8Array,size=7,onCancel=()=>{})=>{
  let i=0;return new ReadableStream<Uint8Array>({pull(c){if(i===u.length)c.close();else {c.enqueue(u.slice(i,i+size));i=Math.min(u.length,i+size);}},cancel:onCancel},{highWaterMark:0});
};
afterEach(()=>{vi.unstubAllGlobals();vi.useRealTimers();});

describe('streaming input boundaries',()=>{
  it('pins production budgets',()=>{
    expect(LIMITS).toEqual({compressed:33554432,decompressed:268435456,line:4194304,records:50000,depth:64,deadlineMs:60000});
  });
  it('streams plain/gzip with magic bytes and UTF-8 code points split across chunks',async()=>{
    const h=rs()[0];h.engine_version='é😀';const str=encode([h]);
    for(const u of [bytes(str),new Uint8Array(gzipSync(str))]) {
      const replay=await parseReplayStream(stream(u,1));expect(replay.header.engine_version).toBe('é😀');
    }
  });
  it('enforces compressed and decompressed limits and cancels upstream',async()=>{
    let cancelled=false;
    await expect(parseReplayStream(stream(bytes(text),7,()=>{cancelled=true;}),{compressed:20})).rejects.toThrow(/compressed byte limit/);
    expect(cancelled).toBe(true);
    await expect(decodeReplayBytes(new Uint8Array(gzipSync('a'.repeat(200))),{decompressed:100,line:1000})).rejects.toThrow(/decompressed byte limit/);
  });
  it('enforces byte line boundaries rather than character counts',async()=>{
    expect(await decodeReplayBytes(bytes('éé\n'),{line:4})).toBe('éé\n');
    await expect(decodeReplayBytes(bytes('ééa\n'),{line:4})).rejects.toThrow(/line byte limit/);
    await expect(parseReplayStream(stream(bytes('abcde'),1),{line:4})).rejects.toThrow(/line byte limit/);
  });
  it('accepts depth 64 and refuses 65 before parsing',()=>{
    const records=rs();records[1].act.rej=[[0,'E_SCHEMA',JSON.parse('['.repeat(60)+'0'+']'.repeat(60))]];
    // root object / act object / rej array / tuple / 60 arrays = 64 containers.
    expect(()=>parseReplay(encode(records))).not.toThrow();
    records[1].act.rej[0][2]=JSON.parse('['.repeat(61)+'0'+']'.repeat(61));
    expect(()=>parseReplay(encode(records))).toThrow(/depth limit/);
  });
  it('ignores number-like strings, supports -0, and rejects rounded integers/escaped lone surrogates',()=>{
    const records=rs();records[0].engine_version='3600.0 1e-400 +01 \\" 123';
    expect(()=>parseReplay(encode(records))).not.toThrow();
    expect(parseReplay(text.replace('"controller_seed":0','"controller_seed":-0')).header.controller_seed).toBe(0);
    records[0].engine_version='\ud800';expect(()=>parseReplay(encode(records))).toThrow(/surrogate/);
  });
  it('rejects truncated UTF-8, overlong encoding, and a BOM instead of repairing bytes',async()=>{
    for(const u of [new Uint8Array([0xe2,0x82]),new Uint8Array([0xc0,0xaf])])await expect(decodeReplayBytes(u)).rejects.toThrow();
    await expect(parseReplayStream(stream(bytes('\ufeff'+text)))).rejects.toThrow();
  });
});

describe('layout and record validation boundaries',()=>{
  it('checks every layout budget including aggregate capacities',()=>{
    const base=rs()[0].layout;
    for(const edit of [
      (l:any)=>{l.nodes=Array.from({length:1001},(_,i)=>({...l.nodes[0],id:`n${i}`}));},
      (l:any)=>{l.segments=Array.from({length:2001},(_,i)=>({...l.segments[0],id:`s${i}`}));},
      (l:any)=>{l.nodes[0].queue_capacity=100001;},
      (l:any)=>{l.nodes[0].queue_capacity=99999;},
    ]) {const layout=structuredClone(base);edit(layout);expect(()=>checkLayoutBudget(layout)).toThrow(/budget/);}
    const layout=structuredClone(base);layout.segments[0].id=layout.nodes[0].id;expect(()=>checkLayoutBudget(layout)).toThrow(/duplicate/);
  });
  it.each([
    ['action', (r:any[])=>{r[1].act.ok=[[0,{op:'route',item:1,node:'DV1',exit:'1'}]];}],
    ['event', (r:any[])=>{r[1].ev=[{kind:'ARRIVAL',t:0,item:1}];}],
    ['keyframe', (r:any[])=>{r.find(x=>x.type==='keyframe').state.ctrl.routes=[[1,'DV1','0']];}],
    ['dictionary key', (r:any[])=>{r.find(x=>x.type==='keyframe').state.belts['__proto__']=[[0,1]];Object.defineProperty(r.find(x=>x.type==='keyframe').state.belts,'__proto__',{value:[[0,1]],enumerable:true});}],
    ['status', (r:any[])=>{r[1].st=[['div','DV1','STUCK',null]];}],
    ['footer', (r:any[])=>{r.at(-1).status='BOGUS';}],
    ['extra property', (r:any[])=>{r[1].unexpected=true;}],
  ])('rejects malformed nested %s',(_name,edit)=>{const records=rs();edit(records);expect(()=>parseReplay(encode(records))).toThrow();});
  it('checks mandatory periodic/final keyframes after rehashing a short abort',async()=>{
    const h=rs()[0],tick={...rs()[1],ev:[],act:{ok:[],rej:[]},st:[],t:0};
    const state=toKeyframeState(initialState(h));state.t=0;
    let prev=await canonicalHash(h);const {h:_,...body}=tick;tick.h=await chainHash(prev,body);prev=tick.h;
    const kf={type:'keyframe',t:0,state,state_hash:await canonicalHash(state)};
    const kfh=await chainHash(prev,kf);
    const unsealed={type:'footer',ticks:1,status:'CONTROLLER_CRASH',fingerprint:kfh,engine_metrics:{}};
    const footer={...unsealed,seal:await footerSeal(unsealed)};
    const replay=parseReplay(encode([h,tick,{...kf,h:kfh},footer]));
    expect((await verifyChain(replay)).ok).toBe(true);expect((await verifyKeyframes(replay)).ok).toBe(true);
    expect(()=>parseReplay(encode([h,tick,{...footer,fingerprint:prev}]))).toThrow(/final keyframe/);
    expect(()=>parseReplay(encode([h,tick,{...kf,h:kfh},unsealed]))).toThrow(/schema/);
  });
});

describe('worker refuses hostile input before publication',()=>{
  it('posts a clear error, never a done replay, for malformed nested input',async()=>{
    const messages:any[]=[];vi.stubGlobal('self',{postMessage:(m:unknown)=>messages.push(m)});
    await import('./worker');
    const records=rs();records[1].act.ok=[[0,{op:'set_table',node:'DV1'}]];
    (self as any).onmessage({data:{type:'parse',text:encode(records)}});
    await vi.waitFor(()=>expect(messages.some(m=>m.type==='error')).toBe(true));
    expect(messages.some(m=>m.type==='done')).toBe(false);expect(messages.at(-1).message).toMatch(/schema/);
  });
  it('replaces a failed worker and ignores messages from the terminated load',()=>{
    const workers:any[]=[];
    class WorkerMock {onmessage:any;onerror:any;terminated=false;constructor(){workers.push(this);}postMessage(){}terminate(){this.terminated=true;}}
    vi.stubGlobal('Worker',WorkerMock);
    useViewer.getState().loadText(text,'one');const first=workers[0],stale=first.onmessage;
    first.onerror({message:'bad worker'});expect(useViewer.getState().phase).toBe('error');expect(first.terminated).toBe(true);
    useViewer.getState().loadText(text,'two');expect(workers).toHaveLength(2);
    stale({data:{type:'error',message:'stale'}});expect(useViewer.getState().phase).toBe('loading');
    workers[1].onerror({message:'cleanup'});
  });
});
