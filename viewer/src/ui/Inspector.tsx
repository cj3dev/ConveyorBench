import { memo } from 'react';
import type { HistoryEntry } from '../replay/derive';
import type { Layout, Node, Segment } from '../replay/model';
import type { PlantState } from '../replay/reconstruct';
import { STATUS_COLORS, dueTick, itemStatus } from '../replay/status';
import { useViewer, type Selection } from '../store';
import { historyWindow } from './drawBudget';

function History({ entries, tick, onJump }: { entries: HistoryEntry[]; tick: number; onJump: (t: number) => void }) {
  if (!entries.length) return <p className="muted">no recorded history</p>;
  // A bounded number of rows around the playhead; what is not listed is counted.
  const shown = historyWindow(entries, tick);
  return (
    <ol className="history" data-testid="history">
      {shown.before > 0 && <li className="muted" data-testid="history-before">{shown.before} earlier entries not listed</li>}
      {shown.rows.map((h, i) => (
        <li key={shown.before + i} className={`${h.t <= tick ? 'past' : 'future'} h-${h.kind}`}>
          <button className="tlink" onClick={() => onJump(h.t)} title="jump to this tick">t={h.t}</button>
          <span>{h.text}</span>
          {h.detail && <span className={`src src-${h.detail}`}>{h.detail}</span>}
        </li>
      ))}
      {shown.after > 0 && <li className="muted" data-testid="history-after">{shown.after} later entries not listed</li>}
    </ol>
  );
}

function locText(state: PlantState, id: number): string {
  const loc = state.loc.get(id);
  if (!loc) return 'not in the plant';
  if (loc.kind === 'seg') return `on ${loc.seg} slot ${loc.slot}`;
  if (loc.kind === 'queue') return `in ${loc.dock} queue (position ${(state.queues.get(loc.dock) ?? []).indexOf(id)})`;
  return `in bin ${loc.chute}`;
}

function ItemPanel({ id, state, tick }: { id: number; state: PlantState; tick: number }) {
  const index = useViewer((s) => s.index);
  const seek = useViewer((s) => s.seek);
  const facts = index?.items.get(id);
  const live = state.items.get(id);
  if (!facts) return <p className="muted">Item #{id} is not in this replay.</p>;
  const status = live ? itemStatus(state, index, id) : null;
  const due = live ? dueTick(state, id) : null;
  const pendingRoutes = [...state.routes].filter(([k]) => k.startsWith(`${id}|`)).map(([k, exit]) => `${k.split('|')[1]} → exit ${exit}`);
  return (
    <div data-testid="inspector-item">
      <h3>
        Item #{id} <span className="chip">{facts.prio}</span>
        {facts.hazmat && <span className="chip hazmat">hazmat</span>}
        {facts.weight === 'H' && <span className="chip heavy">heavy</span>}
      </h3>
      <dl className="facts">
        <dt>destination</dt><dd>{facts.dest}</dd>
        <dt>arrived</dt><dd>t={facts.arrival} at {facts.dock}</dd>
        <dt>due truck</dt><dd>#{facts.due_truck}{due !== null ? ` (departs t=${due})` : facts.outcome === 'REFUSED' ? '' : ' (departed)'}</dd>
        <dt>weight</dt><dd>{facts.weight}</dd>
        <dt>now (t={tick})</dt><dd>{live ? locText(state, id) : facts.outcomeT !== null && facts.outcomeT <= tick ? `left the plant (${facts.outcome})` : 'not yet arrived'}</dd>
        {status && (
          <>
            <dt>status</dt>
            <dd><span className="swatch" style={{ background: STATUS_COLORS[status] }} /> {status.replace('_', ' ')}</dd>
          </>
        )}
        <dt>final outcome</dt><dd>{facts.outcome}{facts.outcomeT !== null ? ` at t=${facts.outcomeT}` : ''}</dd>
        {pendingRoutes.length > 0 && (<><dt>pending routes</dt><dd>{pendingRoutes.join('; ')}</dd></>)}
        {facts.violations.length > 0 && (
          <>
            <dt>violations</dt>
            <dd className="vio">{facts.violations.slice(0, 20).map((v) => `${v.code} on ${v.seg} (t=${v.t})`).join('; ')}{facts.violations.length > 20 ? `; and ${facts.violations.length - 20} more` : ''}</dd>
          </>
        )}
      </dl>
      <h4>History and decision sources</h4>
      <History entries={index?.itemHistory.get(id) ?? []} tick={tick} onJump={seek} />
    </div>
  );
}

function SegmentPanel({ seg, state, tick }: { seg: Segment; state: PlantState; tick: number }) {
  const index = useViewer((s) => s.index);
  const seek = useViewer((s) => s.seek);
  const select = useViewer((s) => s.select);
  const cells = state.belts.get(seg.id);
  const occupants: number[] = [];
  if (cells) for (let i = cells.length - 1; i >= 0; i--) if (cells[i]) occupants.push(cells[i] as number);
  const zone = index ? useViewer.getState().replay?.header.layout.zones.find((z) => z.id === seg.zone) : undefined;
  return (
    <div data-testid="inspector-seg">
      <h3>Segment {seg.id}</h3>
      <dl className="facts">
        <dt>route</dt><dd>{seg.from} → {seg.to}</dd>
        <dt>length</dt><dd>{seg.length} slots</dd>
        <dt>zone</dt><dd>{zone ? `${zone.name} (${zone.id})` : seg.zone}</dd>
        <dt>tags</dt><dd>{seg.tags.length ? seg.tags.map((t) => <span key={t} className={`chip tag-${t}`}>{t}</span>) : 'none'}</dd>
        <dt>state (t={tick})</dt><dd className={`state-${state.segStatus.get(seg.id)}`}>{state.segStatus.get(seg.id)}</dd>
        <dt>controller run</dt><dd>{state.stopped.has(seg.id) ? 'stopped' : 'run'}</dd>
        <dt>active faults</dt><dd>{(state.faultSeg.get(seg.id) ?? []).join(', ') || 'none'}</dd>
        <dt>lockouts</dt><dd>{(state.lockout.get(seg.id) ?? []).join(', ') || 'none'}</dd>
        <dt>occupancy</dt>
        <dd>
          {occupants.length}/{seg.length}
          {occupants.length > 0 && (
            <span className="occupants">
              {' '}(head first:{' '}
              {occupants.map((id) => (
                <button key={id} className="tlink" onClick={() => select({ kind: 'item', id })}>#{id}</button>
              ))}
              )
            </span>
          )}
        </dd>
        <dt>power</dt><dd>{seg.power} milli-units / running tick</dd>
      </dl>
      <h4>History</h4>
      <History entries={index?.entityHistory.get(seg.id) ?? []} tick={tick} onJump={seek} />
    </div>
  );
}

function NodePanel({ node, state, tick }: { node: Node; state: PlantState; tick: number }) {
  const index = useViewer((s) => s.index);
  const seek = useViewer((s) => s.seek);
  const select = useViewer((s) => s.select);
  return (
    <div data-testid="inspector-node">
      <h3>{node.kind} {node.id}</h3>
      <dl className="facts">
        {node.kind === 'DIVERT' && (
          <>
            <dt>input</dt><dd>{node.in}</dd>
            <dt>exits</dt><dd>{node.exits.map((e, i) => `${i}: ${e}${i === node.default_exit ? ' (default)' : ''}`).join(' · ')}</dd>
            <dt>health</dt><dd className={state.divHealth.get(node.id)?.health === 'STUCK' ? 'bad' : ''}>{state.divHealth.get(node.id)?.health ?? 'OK'}{state.divHealth.get(node.id)?.health === 'STUCK' ? ` on exit ${state.divHealth.get(node.id)?.exit}` : ''}</dd>
            <dt>table</dt><dd>{state.tables.has(node.id) ? Object.entries(state.tables.get(node.id) ?? {}).map(([d, x]) => `${d}→${x}`).join(' ') : 'none'}</dd>
            <dt>pending routes</dt>
            <dd>
              {[...state.routes].filter(([k]) => k.endsWith(`|${node.id}`)).map(([k, exit]) => (
                <span key={k}><button className="tlink" onClick={() => select({ kind: 'item', id: Number(k.split('|')[0]) })}>#{k.split('|')[0]}</button>→{exit} </span>
              ))}
              {[...state.routes].some(([k]) => k.endsWith(`|${node.id}`)) ? '' : 'none'}
            </dd>
          </>
        )}
        {node.kind === 'MERGE' && (
          <>
            <dt>inputs</dt><dd>{node.in.join(', ')}</dd>
            <dt>output</dt><dd>{node.out}</dd>
            <dt>policy</dt><dd>{state.mergePolicy.get(node.id)?.policy ?? 'ROUND_ROBIN'}{state.merges.has(node.id) ? ` [${(state.merges.get(node.id) ?? []).join(' > ')}]` : ''}</dd>
            <dt>round-robin pointer</dt><dd>{state.rr.get(node.id) ?? -1}</dd>
          </>
        )}
        {node.kind === 'INDUCT' && (
          <>
            <dt>out</dt><dd>{node.out}</dd>
            <dt>queue</dt><dd>{(state.queues.get(node.id) ?? []).length}/{node.queue_capacity}{(state.queues.get(node.id) ?? []).length > 0 && <> · head #{(state.queues.get(node.id) ?? [])[0]}</>}</dd>
          </>
        )}
        {node.kind === 'PASS' && (<><dt>in → out</dt><dd>{node.in} → {node.out}</dd></>)}
        {node.kind === 'CHUTE' && (
          <>
            <dt>destination</dt><dd>{node.dest}</dd>
            <dt>feed</dt><dd>{node.in}</dd>
            <dt>status</dt><dd className={state.chuteStatus.get(node.id) === 'BLOCKED' ? 'bad' : ''}>{state.chuteStatus.get(node.id) ?? 'OK'}</dd>
            <dt>fill</dt><dd>{(state.bins.get(node.id) ?? []).length}/{node.capacity}</dd>
            <dt>bin</dt>
            <dd>
              {(state.bins.get(node.id) ?? []).map((id) => (
                <button key={id} className={`tlink ${state.items.get(id)?.dest !== node.dest ? 'bad' : ''}`} onClick={() => select({ kind: 'item', id })}>#{id}</button>
              ))}
              {(state.bins.get(node.id) ?? []).length === 0 && 'empty'}
            </dd>
            <dt>next truck</dt>
            <dd>{[...state.trucks].filter(([k]) => k.startsWith(`${node.dest}#`)).sort((a, b) => a[1] - b[1]).slice(0, 1).map(([k, at]) => `${k} at t=${at}`).join('') || 'none left'}</dd>
          </>
        )}
        <dt>position</dt><dd>({node.xy[0] as number}, {node.xy[1] as number})</dd>
      </dl>
      <h4>History</h4>
      <History entries={index?.entityHistory.get(node.id) ?? []} tick={tick} onJump={seek} />
    </div>
  );
}

/** Node/segment chip lists re-render only when a segment status changes, not every tick. */
const EntityChips = memo(function EntityChips({ layout, segSignature, select }: { layout: Layout; segSignature: string; select: (s: Selection) => void }) {
  const statuses = segSignature.split(',');
  return (
    <>
      <h4>Nodes</h4>
      <div className="chips">
        {layout.nodes.map((n) => (
          <button key={n.id} className={`chip kind-${n.kind}`} onClick={() => select({ kind: n.kind === 'CHUTE' ? 'chute' : 'node', id: n.id })}>{n.id}</button>
        ))}
      </div>
      <h4>Segments</h4>
      <div className="chips">
        {layout.segments.map((s, i) => (
          <button key={s.id} className={`chip state-${statuses[i]}`} onClick={() => select({ kind: 'seg', id: s.id })}>{s.id}</button>
        ))}
      </div>
    </>
  );
});

function Overview({ state, tick }: { state: PlantState; tick: number }) {
  const replay = useViewer((s) => s.replay);
  const select = useViewer((s) => s.select);
  if (!replay) return null;
  const layout = replay.header.layout;
  const active: { label: string; sel: Selection }[] = [];
  for (const [seg, evs] of state.faultSeg) active.push({ label: `fault on ${seg} (${evs.join(', ')})`, sel: { kind: 'seg', id: seg } });
  for (const [seg, evs] of state.lockout) active.push({ label: `lockout on ${seg} (${evs.join(', ')})`, sel: { kind: 'seg', id: seg } });
  for (const [node, [ev, exit]] of state.stuck) active.push({ label: `${node} stuck on exit ${exit} (${ev})`, sel: { kind: 'node', id: node } });
  for (const [chute, evs] of state.faultChute) active.push({ label: `${chute} blocked (${evs.join(', ')})`, sel: { kind: 'chute', id: chute } });
  for (const seg of state.stopped) active.push({ label: `${seg} stopped by controller`, sel: { kind: 'seg', id: seg } });
  const trucks = [...state.trucks].sort((a, b) => a[1] - b[1]).slice(0, 5);
  return (
    <div data-testid="inspector-overview">
      <h3>Plant at t={tick}</h3>
      <p className="muted">Click an item, segment, node or chute in the scene, a timeline marker, or a link below.</p>
      <dl className="facts">
        <dt>in system</dt><dd>{state.items.size} items ({[...state.queues.values()].reduce((n, q) => n + q.length, 0)} queued, {[...state.bins.values()].reduce((n, b) => n + b.length, 0)} binned)</dd>
        <dt>layout</dt><dd>{layout.nodes.length} nodes · {layout.segments.length} segments · {layout.zones.length} zones</dd>
        <dt>announced</dt><dd>{state.announced.size ? [...state.announced].join(', ') : 'none'}</dd>
      </dl>
      <h4>Active conditions</h4>
      {active.length === 0 ? <p className="muted">nominal</p> : (
        <ul className="plain">{active.map((a) => <li key={a.label}><button className="tlink" onClick={() => select(a.sel)}>{a.label}</button></li>)}</ul>
      )}
      <h4>Next departures</h4>
      <ul className="plain">{trucks.map(([k, at]) => <li key={k}>{k} at t={at}</li>)}{trucks.length === 0 && <li className="muted">none</li>}</ul>
      <EntityChips layout={layout} segSignature={[...layout.segments].map((s) => state.segStatus.get(s.id) ?? 'RUNNING').join(',')} select={select} />
    </div>
  );
}

export function Inspector() {
  const selection = useViewer((s) => s.selection);
  const select = useViewer((s) => s.select);
  const tick = useViewer((s) => s.tick);
  const frames = useViewer((s) => s.frames);
  const replay = useViewer((s) => s.replay);
  if (!frames || !replay) {
    return <aside className="inspector" data-testid="inspector"><h3>Inspector</h3><p className="muted">Load a replay to inspect it.</p></aside>;
  }
  const state = frames.stateAt(tick);
  let body: React.ReactNode;
  if (!selection) body = <Overview state={state} tick={tick} />;
  else if (selection.kind === 'item') body = <ItemPanel id={selection.id} state={state} tick={tick} />;
  else if (selection.kind === 'seg') {
    const seg = replay.header.layout.segments.find((s) => s.id === selection.id);
    body = seg ? <SegmentPanel seg={seg} state={state} tick={tick} /> : <p className="muted">unknown segment</p>;
  } else {
    const node = replay.header.layout.nodes.find((n) => n.id === selection.id);
    body = node ? <NodePanel node={node} state={state} tick={tick} /> : <p className="muted">unknown node</p>;
  }
  return (
    <aside className="inspector" data-testid="inspector" data-selection={selection ? `${selection.kind}:${selection.id}` : ''}>
      <div className="inspector-head">
        <span className="label">INSPECTOR</span>
        {selection && <button className="btn small" onClick={() => select(null)} title="Clear selection (Esc)">clear</button>}
      </div>
      {body}
    </aside>
  );
}
