import { useMemo } from 'react';
import { useViewer } from '../store';

function Sparkline({ values, width = 160, height = 28, color = '#8fb3d9', label }: { values: number[]; width?: number; height?: number; color?: string; label: string }) {
  const max = Math.max(1, ...values);
  const n = values.length;
  const pts = values.map((v, i) => `${((i / Math.max(n - 1, 1)) * width).toFixed(1)},${(height - (v / max) * (height - 2) - 1).toFixed(1)}`).join(' ');
  return (
    <svg className="spark" width={width} height={height} viewBox={`0 0 ${width} ${height}`} preserveAspectRatio="none" role="img" aria-label={label}>
      <polyline points={pts} fill="none" stroke={color} strokeWidth={1.5} />
    </svg>
  );
}

const pct = (num: number, den: number) => (den === 0 ? '–' : `${((100 * num) / den).toFixed(1)}%`);

/** Metrics synced to the playhead: cumulative counters so far, in-system count and windowed throughput. */
export function MetricsStrip() {
  const index = useViewer((s) => s.index);
  const tick = useViewer((s) => s.tick);
  const seek = useViewer((s) => s.seek);
  const sparks = useMemo(() => {
    if (!index) return null;
    const n = index.horizon;
    const bins = 90;
    const backlog: number[] = [];
    const throughput: number[] = [];
    for (let b = 0; b < bins; b++) {
      const a = Math.floor((b * n) / bins);
      const z = Math.floor(((b + 1) * n) / bins);
      let peak = 0;
      let dep = 0;
      for (let t = a; t < z; t++) {
        peak = Math.max(peak, index.series.inSystem[t] as number);
        dep += index.series.departures[t] as number;
      }
      backlog.push(peak);
      throughput.push(dep);
    }
    return { backlog, throughput, bins };
  }, [index]);
  if (!index || !sparks) return <section className="metrics empty" data-testid="metrics" />;
  const c = index.series.counters[tick] ?? index.summary.counters;
  const inSystem = index.series.inSystem[tick] ?? 0;
  const departed = c.on_time + c.late;
  const cursor = (width: number) => `${((tick / Math.max(index.horizon - 1, 1)) * width).toFixed(1)}`;
  return (
    <section className="metrics" data-testid="metrics">
      <span className="label">AT PLAYHEAD</span>
      <div className="metric" title="ON_TIME / (ON_TIME + LATE) among items departed so far"><span>on-time</span><strong data-testid="m-ontime">{pct(c.on_time, departed)}</strong></div>
      <div className="metric" title="MISSORTED / arrived so far"><span>missort</span><strong>{pct(c.missorted, c.arrived)}</strong></div>
      <div className="metric" title="REFUSED / arrived so far"><span>refused</span><strong>{pct(c.refused, c.arrived)}</strong></div>
      <div className={`metric ${c.s1 ? 'bad' : ''}`}><span>S1</span><strong data-testid="m-s1">{c.s1}</strong></div>
      <div className={`metric ${c.s2 ? 'warn' : ''}`}><span>S2</span><strong>{c.s2}</strong></div>
      <div className="metric"><span>arrived</span><strong>{c.arrived}</strong></div>
      <div className="metric"><span>departed</span><strong>{departed}</strong></div>
      <div className="metric"><span>in system</span><strong data-testid="m-insystem">{inSystem}</strong></div>
      <div className="metric spark-metric" title="peak in-system items per window; click to seek">
        <span>backlog</span>
        <div className="spark-wrap" onClick={(e) => { const r = e.currentTarget.getBoundingClientRect(); seek(((e.clientX - r.left) / r.width) * (index.horizon - 1)); }}>
          <Sparkline values={sparks.backlog} label="backlog over time" />
          <svg className="spark cursor" width={160} height={28} viewBox="0 0 160 28" preserveAspectRatio="none"><line x1={cursor(160)} x2={cursor(160)} y1={0} y2={28} stroke="#f1e7d0" strokeWidth={1} vectorEffect="non-scaling-stroke" /></svg>
        </div>
      </div>
      <div className="metric spark-metric" title="items loaded on trucks per window; click to seek">
        <span>throughput</span>
        <div className="spark-wrap" onClick={(e) => { const r = e.currentTarget.getBoundingClientRect(); seek(((e.clientX - r.left) / r.width) * (index.horizon - 1)); }}>
          <Sparkline values={sparks.throughput} color="#7fc8a9" label="throughput over time" />
          <svg className="spark cursor" width={160} height={28} viewBox="0 0 160 28" preserveAspectRatio="none"><line x1={cursor(160)} x2={cursor(160)} y1={0} y2={28} stroke="#f1e7d0" strokeWidth={1} vectorEffect="non-scaling-stroke" /></svg>
        </div>
      </div>
    </section>
  );
}
