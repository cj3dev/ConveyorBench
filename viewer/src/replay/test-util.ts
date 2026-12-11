import { mkdirSync, mkdtempSync, readFileSync } from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
export const fixturesDir = path.resolve(here, '../../test-fixtures');

/** A fresh temporary directory; falls back to a project-local one where the system temp directory is read-only. */
export function tempDir(prefix: string): string {
  try {
    return mkdtempSync(path.join(os.tmpdir(), prefix));
  } catch {
    const base = path.resolve(here, '../../node_modules/.cache/viewer-tests');
    mkdirSync(base, { recursive: true });
    return mkdtempSync(path.join(base, prefix));
  }
}

export function loadFixtureText(name: string): string {
  return readFileSync(path.join(fixturesDir, name), 'utf8');
}

import type { Replay, KeyframeState } from './model';

/** Independent test oracle: item positions + plain wire dictionaries, no production reducer,
 * keyframe loading, seeking, frame source, cloning or serialization. Only recorded deltas. */
export function sequentialReference(replay: Replay, targets: Set<number>): Map<number, KeyframeState> {
  const dict = () => Object.create(null);
  const s: KeyframeState = {t:0,belts:dict(),queues:dict(),bins:dict(),items:dict(),
    ctrl:{stopped:[],merges:dict(),routes:[],tables:dict()},faults:{seg:dict(),stuck:dict(),chute:dict(),lockout:dict()},
    rr:dict(),trucks:replay.header.trucks.map(t=>[t.dest,t.index,t.departs_at]),announced:[],
    counters:{arrived:0,on_time:0,late:0,missorted:0,refused:0,s1:0,s2:0}};
  for(const n of replay.header.layout.nodes) if(n.kind==='MERGE') s.rr[n.id]=-1;
  const pos=new Map<number,{seg:string;slot:number}>();
  const out=new Map<number,KeyframeState>();
  const add=(o:Record<string,string[]>,id:string,event:string)=>{o[id]=[...new Set([...(o[id]??[]),event])].sort();};
  const remove=(o:Record<string,string[]>,id:string,event:string)=>{o[id]=(o[id]??[]).filter(e=>e!==event);if(!o[id].length)delete o[id];};
  const detach=(id:number)=>{
    pos.delete(id);
    for(const o of [s.queues,s.bins]) for(const k of Object.keys(o)) { o[k]=o[k]!.filter(x=>x!==id); if(!o[k]!.length)delete o[k]; }
  };
  for(const r of replay.ticks) {
    s.t=r.t;
    for(const e of r.ev) {
      switch(e.kind) {
        case 'ARRIVAL':
          s.counters.arrived++;
          if(r.rf.includes(e.item)) {s.counters.refused++;break;}
          s.items[e.item]=[e.dest,e.prio,e.hazmat,e.weight,e.due_truck,e.t];
          (s.queues[e.dock]??=[]).push(e.item);break;
        case 'SEGMENT_FAULT_START':add(s.faults.seg,e.seg,e.event);break;
        case 'SEGMENT_FAULT_END':remove(s.faults.seg,e.seg,e.event);break;
        case 'DIVERTER_STUCK_START':s.faults.stuck[e.node]=[e.event,e.exit];break;
        case 'DIVERTER_STUCK_END':delete s.faults.stuck[e.node];break;
        case 'CHUTE_BLOCK_START':add(s.faults.chute,e.chute,e.event);break;
        case 'CHUTE_BLOCK_END':remove(s.faults.chute,e.chute,e.event);break;
        case 'ANNOUNCE_MAINTENANCE':s.announced=[...new Set([...s.announced,e.event])].sort();break;
        case 'LOCKOUT_START':for(const id of e.segments)add(s.faults.lockout,id,e.event);break;
        case 'LOCKOUT_END':for(const id of e.segments)remove(s.faults.lockout,id,e.event);s.announced=s.announced.filter(id=>id!==e.event);break;
        case 'TRUCK_UPDATE':for(const t of s.trucks)if(t[0]===e.dest&&t[1]===e.index)t[2]=e.departs_at;break;
      }
    }
    for(const [,a] of r.act.ok) {
      switch(a.op) {
        case 'segment':s.ctrl.stopped=s.ctrl.stopped.filter(id=>id!==a.seg);if(!a.run)s.ctrl.stopped.push(a.seg);s.ctrl.stopped.sort();break;
        case 'merge_policy':if(a.policy==='ROUND_ROBIN')delete s.ctrl.merges[a.node];else s.ctrl.merges[a.node]=a.order.slice();break;
        case 'set_table':s.ctrl.tables[a.node]={...a.table};break;
        case 'unroute':case 'route':s.ctrl.routes=s.ctrl.routes.filter(x=>!(x[0]===a.item&&x[1]===a.node));if(a.op==='route')s.ctrl.routes.push([a.item,a.node,a.exit]);break;
      }
    }
    // Item-position arithmetic is independent of belt-array clear/place reconstruction.
    for(const id of r.mv) {const p=pos.get(id);if(!p)throw Error('bad oracle move');p.slot++;}
    for(const [id,from,to,detail] of r.tx) {
      detach(id);pos.set(id,{seg:to,slot:0});
      const n=replay.header.layout.nodes.find(n=>n.id===replay.header.layout.segments.find(s=>s.id===from)?.to);
      if(detail==='MERGE'&&n?.kind==='MERGE')s.rr[n.id]=n.in.indexOf(from);
      if(detail.startsWith('DIVERT')&&n)s.ctrl.routes=s.ctrl.routes.filter(x=>!(x[0]===id&&x[1]===n.id));
    }
    for(const [id,chute,outcome] of r.dl) {detach(id);(s.bins[chute]??=[]).push(id);if(outcome==='MISSORTED')s.counters.missorted++;}
    for(const [dest,index,loaded] of r.dep) {
      s.trucks=s.trucks.filter(x=>!(x[0]===dest&&x[1]===index));
      for(const [id,outcome] of loaded) {
        detach(id);delete s.items[id];s.ctrl.routes=s.ctrl.routes.filter(x=>x[0]!==id);
        if(outcome==='ON_TIME')s.counters.on_time++;if(outcome==='LATE')s.counters.late++;
      }
    }
    for(const [code] of r.vio)if(code.startsWith('S1'))s.counters.s1++;else s.counters.s2++;
    if(targets.has(r.t)) {
      s.belts=dict();
      for(const [id,p] of pos)(s.belts[p.seg]??=[]).push([p.slot,id]);
      for(const belt of Object.values(s.belts))belt.sort((a,b)=>a[0]-b[0]);
      s.ctrl.routes.sort((a,b)=>a[0]-b[0]||(a[1]<b[1]?-1:a[1]>b[1]?1:0)||a[2]-b[2]);
      s.trucks.sort((a,b)=>(a[0]<b[0]?-1:a[0]>b[0]?1:0)||a[1]-b[1]);
      out.set(r.t,JSON.parse(JSON.stringify(s)));
    }
  }
  return out;
}
