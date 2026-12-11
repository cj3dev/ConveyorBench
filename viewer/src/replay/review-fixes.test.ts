import { afterEach, describe, expect, it, vi } from 'vitest';
import { readFileSync } from 'node:fs';
import ts from 'typescript';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { SummaryCard } from '../ui/SummaryCard';
import { gzipSync, gunzipSync } from 'node:zlib';
import { parseReplay, decodeReplayBytes, verifyChain } from './parse';
import { initialState, applyTick, indexLayout, toKeyframeState, verifyKeyframes } from './reconstruct';
import { FrameSource } from './frames';
import { buildIndex } from './derive';
import { canonicalJson, canonicalHash, footerSeal } from './canon';
import { loadFixtureText } from './test-util';
import { useViewer } from '../store';
import * as parser from './parse';

// Server rendering uses a snapshot hook so assertions observe the loaded store, not Zustand's initial SSR snapshot.
vi.mock('../store', async (original) => {
  const actual=await original<typeof import('../store')>();
  return {...actual,useViewer:Object.assign((select:any)=>select(actual.useViewer.getState()),actual.useViewer)};
});

const text = loadFixtureText('synth-small-001.cbr.jsonl');
const records = () => text.trim().split('\n').map((s) => JSON.parse(s));
const encode = (rs: unknown[]) => rs.map((r) => JSON.stringify(r)).join('\n');
const mutated = (f: (rs: any[]) => void) => { const rs = records(); f(rs); return encode(rs); };
/** A footer as the engine writes it: sealed (cbr/0.2). */
const sealed = async (footer: any) => ({ ...footer, seal: await footerSeal(footer) });

class FakeWorker {
  static latest: FakeWorker;
  onmessage: any;
  onerror: any;
  terminated = false;
  constructor() { FakeWorker.latest = this; }
  postMessage() {}
  terminate() { this.terminated = true; }
  deliver(data: unknown) { this.onmessage({ data }); }
}
const workerLoad = () => { vi.stubGlobal('Worker', FakeWorker); useViewer.getState().loadText(text, 'test'); return FakeWorker.latest; };
const done = (replay = parseReplay(text)) => ({ type: 'done', replay, bytes: 1, chain: { ok: true, fingerprint: 'a'.repeat(64) }, keyframes: { ok: true, checked: 60, warnings: [] } });
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); });

describe('independent review regressions', () => {
  it('F01 bounds decompression, lines, depth and records during streaming', async () => {
    await expect(decodeReplayBytes(new Uint8Array(gzipSync('x'.repeat(4 * 1024 * 1024 + 1))))).rejects.toThrow(/line.*limit/i);
    expect(() => parseReplay('{"x":' + '['.repeat(65) + '0' + ']'.repeat(65) + '}')).toThrow(/depth.*limit/i);
    const streamParse = (parser as any).parseReplayStream;
    expect(streamParse).toBeTypeOf('function');
    await expect(streamParse(new Blob([text]).stream(), { records: 2 })).rejects.toThrow(/record.*limit/i);
    vi.useFakeTimers(); const w = workerLoad(); vi.advanceTimersByTime(60000);
    expect(useViewer.getState().phase).toBe('error'); expect(w.terminated).toBe(true);
  });
  it('F02 rejects per-layout and aggregate allocation budgets before constructing state', () => {
    expect(() => parseReplay(mutated(rs => { rs[0].layout.segments[0].length = 1000000000; }))).toThrow(/budget/i);
    const h = records()[0]; h.layout.segments = Array.from({length: 100}, (_, i) => ({...h.layout.segments[0], id: `s${i}`, length: 201}));
    expect(() => initialState(h)).toThrow(/budget/i);
  });
  it('F03 rejects non-integer tokens before JSON.parse erases their spelling', () => {
    for (const n of ['3600.0', '36e2', '1e-400', '9007199254740993', '+3600', '03600']) {
      expect(() => parseReplay(text.replace('"horizon":3600', `"horizon":${n}`)), n).toThrow();
    }
  });
  it('F04 rejects invalid UTF-8 in plain and compressed input', async () => {
    for (const bytes of [new Uint8Array([0xff]), new Uint8Array(gzipSync(new Uint8Array([0xff])))]) await expect(decodeReplayBytes(bytes)).rejects.toThrow();
  });
  it('F05 labels a chain-valid truncated stream incomplete', async () => {
    const rs = records(); const i = rs.findIndex(r => r.type === 'keyframe');
    const verdict = await verifyChain(parseReplay(encode(rs.slice(0, i + 1))));
    expect(verdict.ok).toBe(false); expect(verdict.reason).toMatch(/incomplete.*footer/i);
  });
  it('F06 enforces every periodic and final keyframe and forbids extras', () => {
    expect(() => parseReplay(encode(records().filter(r => r.type !== 'keyframe')))).toThrow(/keyframe/i);
    expect(() => parseReplay(mutated(rs => { rs.splice(2, 0, {...rs.find(r => r.type === 'keyframe'), t: 0}); }))).toThrow(/keyframe/i);
    const rs = records(); const end = rs.findIndex(r => r.type === 'tick' && r.t === 61); const short = rs.slice(0,end);
    short.push({...rs.at(-1), ticks: 61, status: 'CONTROLLER_CRASH'});
    expect(() => parseReplay(encode(short))).toThrow(/keyframe/i);
  });
  it('F07 rejects invalid IDs and serializes prototype-like valid IDs as own keys', () => {
    expect(() => parseReplay(mutated(rs => { rs[0].layout.segments[0].id = '__proto__'; }))).toThrow(/Id|id/i);
    const st = initialState(records()[0]); st.belts.set('constructor', new Float64Array([1]));
    expect(Object.getPrototypeOf(toKeyframeState(st).belts)).toBeNull();
    expect(Object.hasOwn(toKeyframeState(st).belts, 'constructor')).toBe(true);
  });
  it('F08 refuses missing status changes even when keyframe states match', async () => {
    const replay = parseReplay(mutated(rs => { for (const r of rs) if(r.type === 'tick') r.st = []; }));
    const verdict = await verifyKeyframes(replay);
    expect(verdict.ok).toBe(false); expect(verdict.reason).toMatch(/status|st /i);
  });
  it('F08 sequential playback and seeking have identical display maps at non-keyframes', () => {
    const replay=parseReplay(text), sequential=new FrameSource(replay);
    for(let t=0;t<=920;t++) {
      const frame=sequential.frameAt(t);
      if(![61,170,450,519,520,550,700,720,900,901].includes(t))continue;
      const fresh=new FrameSource(replay).frameAt(t);
      for(const key of ['segStatus','divHealth','chuteStatus','mergePolicy'] as const)expect(frame.state[key]).toEqual(fresh.state[key]);
    }
  });
  it('F09 validates nested action/event/keyframe fields and catches indexing failures', () => {
    expect(() => parseReplay(mutated(rs => { rs[1].act.ok = [[0, {op:'set_table', node:'DV1'}]]; }))).toThrow(/Action|table|schema/i);
    const w = workerLoad(); const msg = done(); msg.replay.ticks[0].act.ok = [[0, {op:'set_table', node:'DV1'} as any]];
    expect(() => w.deliver(msg)).not.toThrow(); expect(useViewer.getState().phase).toBe('error');
  });
  it('F10 refuses failed integrity and terminates failed workers', () => {
    const w = workerLoad(); const msg = done(); msg.chain.ok = false;
    w.deliver(msg); expect(useViewer.getState().phase).toBe('error'); expect(useViewer.getState().replay).toBeNull(); expect(w.terminated).toBe(true);
    useViewer.getState().play(); expect(useViewer.getState().playing).toBe(false);
  });
  it('F11 preserves every safe-integer item ID on belts', () => {
    for (const id of [4294967296, Number.MAX_SAFE_INTEGER]) {
      const h = records()[0], st = initialState(h), seg = h.layout.segments[0].id, dock = h.layout.nodes.find((n:any)=> n.kind==='INDUCT').id;
      const rec = {...records()[1], ev: [{t:0, kind:'ARRIVAL', item:id, dock, dest:'D01', prio:'STANDARD', hazmat:false, weight:'M', due_truck:0}], tx:[[id,dock,seg,'INDUCT']], mv:[], dl:[], dep:[], st:[]};
      applyTick(st, rec, indexLayout(h.layout)); expect(st.belts.get(seg)?.[0]).toBe(id);
    }
  });
  it('F12 uses declared horizon for aborted eligibility and accepts zero-tick crashes', async () => {
    const replay = parseReplay(text); replay.ticks = replay.ticks.slice(0,1); replay.ticks[0].ev = [{t:0,kind:'ARRIVAL',item:1,dock:'IN1',dest:replay.header.trucks[0].dest,prio:'STANDARD',hazmat:false,weight:'M',due_truck:replay.header.trucks[0].index}];
    expect(buildIndex(replay).summary.eligible.STANDARD).toBe(1);
    const h=records()[0]; const zero = parseReplay(encode([h,await sealed({type:'footer',ticks:0,status:'CONTROLLER_CRASH',fingerprint:await canonicalHash(h),engine_metrics:{}})]));
    expect((await verifyChain(zero)).ok).toBe(true); expect(buildIndex(zero).summary.status).toBe('CONTROLLER_CRASH'); expect(new FrameSource(zero).frameAt(0).state.t).toBe(-1);
  });
  it('F12 aborted summary explicitly labels counts as partial', async () => {
    const h=records()[0],zero=parseReplay(encode([h,await sealed({type:'footer',ticks:0,status:'CONTROLLER_CRASH',fingerprint:await canonicalHash(h),engine_metrics:{}})]));
    const w=workerLoad();const msg=done(zero);msg.keyframes.checked=0;w.deliver(msg);
    expect(useViewer.getState().phase).toBe('ready');
    expect(renderToStaticMarkup(createElement(SummaryCard))).toMatch(/partial.*0.*3600/i);
  });
  it('F13 generated wire types reject invalid tuples and status unions', () => {
    const config = ts.readConfigFile(new URL('../../tsconfig.json', import.meta.url).pathname, ts.sys.readFile);
    const parsed = ts.parseJsonConfigFileContent(config.config, ts.sys, new URL('../../', import.meta.url).pathname);
    const diagnostics = ts.getPreEmitDiagnostics(ts.createProgram([new URL('./type-contract.ts',import.meta.url).pathname], {...parsed.options,types:[]}));
    expect(diagnostics.map(d => ts.flattenDiagnosticMessageText(d.messageText, '\n'))).toEqual([]);
  });
  it('F14 synthetic st and vio use the required independent ordering', async () => {
    const large = gunzipSync(readFileSync(new URL('../../public/demo/synth-shift-extreme-001.cbr.jsonl.gz', import.meta.url))).toString();
    const rank = ['seg','div','chute','merge'];
    for(const r of large.trim().split('\n').map(JSON.parse).filter((r:any)=>r.type==='tick')) {
      expect(r.vio).toEqual([...r.vio].sort((a,b)=>(a[0]<b[0]?-1:a[0]>b[0]?1:0)||a[1]-b[1]||(a[2]<b[2]?-1:a[2]>b[2]?1:0)));
      expect(r.st).toEqual([...r.st].sort((a,b)=>rank.indexOf(a[0])-rank.indexOf(b[0]) || (a[1]<b[1]?-1:a[1]>b[1]?1:0)));
    }
    const synth = await import('../../tools/synth-replay.mjs');
    const vio = [['S2_OVERWEIGHT',1,'s'],['S1_LOTO',2,'s'],['S1_LOTO',1,'z'],['S1_LOTO',1,'a']];
    expect(synth.compareViolations).toBeTypeOf('function');
    expect([...vio].sort(synth.compareViolations)).toEqual([vio[3],vio[2],vio[1],vio[0]]);
  });
  it('F15 directly exercises both canonicalizers and replaces the constant e2e assertion', async () => {
    const tool = await import('../../tools/canon.mjs');
    const value = {'😀':[-0,Number.MAX_SAFE_INTEGER], '\uE000':'é'};
    expect(tool.canonicalJson(value)).toBe(canonicalJson(value));
    for (const bad of [1.5, Number.MAX_SAFE_INTEGER+1, '\ud800']) { expect(()=>canonicalJson(bad)).toThrow(); expect(()=>tool.canonicalJson(bad)).toThrow(); }
    expect(readFileSync(new URL('../../e2e/run.mjs', import.meta.url),'utf8')).not.toMatch(/check\('shift-extreme replay verifies', true,/);
  });
});
