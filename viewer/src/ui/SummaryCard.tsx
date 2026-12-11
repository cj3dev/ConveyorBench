import { IntegrityBadge } from './TopBar';
import { useViewer } from '../store';

/** Run summary card: the landing view for a run (spec 09 section 4). Verdicts are viewer-computed from the trace. */
export function SummaryCard() {
  const open = useViewer((s) => s.summaryOpen);
  const setOpen = useViewer((s) => s.setSummaryOpen);
  const index = useViewer((s) => s.index);
  const replay = useViewer((s) => s.replay);
  const seek = useViewer((s) => s.seek);
  const pause = useViewer((s) => s.pause);
  const select = useViewer((s) => s.select);
  if (!open || !index || !replay) return null;
  const s = index.summary;
  const jump = (t: number | null, sel?: { kind: 'item'; id: number } | { kind: 'seg' | 'node' | 'chute'; id: string }) => {
    if (t === null) return;
    pause();
    seek(t);
    if (sel) select(sel);
    setOpen(false);
  };
  const firstS1Event = index.events.find((e) => e.kind === 's1');
  const firstFaultEvent = index.events.find((e) => e.kind === 'fault' || e.kind === 'stuck' || e.kind === 'chute_block');
  const fa = firstFaultEvent?.anchor;
  const faultAnchor = fa && (fa.kind === 'seg' || fa.kind === 'node' || fa.kind === 'chute') ? { kind: fa.kind, id: fa.id } : undefined;
  return (
    <div className="overlay" onClick={() => setOpen(false)}>
      <div className="card summary" data-testid="summary-card" onClick={(e) => e.stopPropagation()} role="dialog" aria-label="Run summary">
        <div className="card-head">
          <div>
            <div className="eyebrow">RUN SUMMARY · {replay.header.scenario_id} · {replay.header.controller.name}</div>
            <h2 className={s.success ? 'ok' : 'fail'} data-testid="verdict">{s.success ? 'SUCCESS' : 'FAIL'}</h2>
            {s.status !== 'OK' && (
              <p className="bad small" data-testid="aborted-status">
                {s.status}: partial trace ({replay.ticks.length} / {replay.header.horizon} ticks). Counts cover recorded arrivals only.
              </p>
            )}
            <div className="muted small">viewer-computed from the trace with the documented integer thresholds; the official verdict is cb-validator's</div>
          </div>
          <div className="card-side">
            <IntegrityBadge />
            <button className="btn" onClick={() => setOpen(false)} data-testid="close-summary">Close</button>
          </div>
        </div>
        <div className="summary-grid">
          <div>
            <h4>Objectives</h4>
            <table className="objectives">
              <tbody>
                {s.objectives.map((o) => (
                  <tr key={o.id} className={o.ok ? 'ok' : 'fail'} data-testid={`objective-${o.id}`}>
                    <td>{o.label}</td>
                    <td className="num">{o.value}</td>
                    <td className="thr">{o.threshold}</td>
                    <td className="mark">{o.ok ? 'pass' : 'FAIL'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div>
            <h4>Counts</h4>
            <dl className="facts compact">
              <dt>arrived</dt><dd>{s.counters.arrived}</dd>
              <dt>loaded on time (all parcels)</dt><dd data-testid="count-on-time-all">{s.counters.on_time}</dd>
              <dt>late</dt><dd>{s.counters.late}</dd>
              <dt>missorted</dt><dd>{s.counters.missorted}</dd>
              <dt>refused</dt><dd>{s.counters.refused}</dd>
              <dt>in plant at end</dt><dd>{s.inSystemAtEnd}</dd>
              <dt>eligible</dt><dd>{s.eligible.EXPRESS} express · {s.eligible.STANDARD} standard</dd>
              <dt>eligible, on time (scored)</dt><dd data-testid="count-on-time-eligible">{s.onTime.EXPRESS} express · {s.onTime.STANDARD} standard</dd>
              <dt>controller notes</dt><dd>{s.notes}</dd>
              <dt>rejected actions</dt><dd>{s.rejections}</dd>
            </dl>
            <h4>Violations</h4>
            {Object.keys(s.violationsByCode).length === 0 ? <p className="ok">none</p> : (
              <ul className="plain">
                {Object.entries(s.violationsByCode).map(([code, n]) => (
                  <li key={code} className={code.startsWith('S1') ? 'fail' : 'warn'} data-testid={`vio-${code}`}>{code}: {n}</li>
                ))}
              </ul>
            )}
          </div>
        </div>
        <h4>Jump to</h4>
        <div className="jumps">
          <button className="btn danger" disabled={s.firstS1 === null} data-testid="jump-first-s1" onClick={() => jump(s.firstS1, firstS1Event?.anchor?.kind === 'item' ? firstS1Event.anchor : undefined)}>
            first S1 {s.firstS1 !== null ? `(t=${s.firstS1})` : '(none)'}
          </button>
          <button className="btn" onClick={() => jump(s.largestBacklog.t)} data-testid="jump-backlog">largest backlog ({s.largestBacklog.n} at t={s.largestBacklog.t})</button>
          <button className="btn" disabled={s.firstFault === null} onClick={() => jump(s.firstFault, faultAnchor)}>
            first fault {s.firstFault !== null ? `(t=${s.firstFault})` : '(none)'}
          </button>
          <button className="btn" disabled={!s.worstDelayed} onClick={() => s.worstDelayed && jump(s.worstDelayed.t, { kind: 'item', id: s.worstDelayed.item })}>
            worst-delayed item {s.worstDelayed ? `(#${s.worstDelayed.item}, +${s.worstDelayed.lateTicks} ticks)` : '(none)'}
          </button>
          <button className="btn" onClick={() => jump(0)}>start</button>
        </div>
        <p className="muted small">Keys: space play · ← → step · J/K events · [ ] speed · T view · C colour · M reduced motion · S summary · Esc clear</p>
      </div>
    </div>
  );
}
