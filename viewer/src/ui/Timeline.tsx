import { memo, useMemo } from 'react';
import type { EventKind, TimelineEvent } from '../replay/derive';
import { BUDGETS } from '../replay/limits';
import { useViewer, type Selection } from '../store';
import { laneMarkers, type LaneMarkers, type Marker } from './drawBudget';

const SHAPE: Record<EventKind, string> = {
  fault: 'tri', stuck: 'tri', chute_block: 'tri', maintenance: 'hollow', lockout: 'square', truck_update: 'dot-small', departure: 'bar',
  missort: 'dot', refused: 'dot', s1: 'diamond', s2: 'diamond', note: 'tag', rejection: 'cross', end: 'bar',
};

type Lane = { name: string } & LaneMarkers;

/** What the timeline does not draw one by one, in words; null when every event has its own marker. */
export function timelineNote(lanes: readonly Lane[], eventsOmitted: number): string | null {
  const grouped = lanes.filter((l) => l.grouped).map((l) => `${l.name}: ${l.total} events drawn as ${l.markers.length} markers`);
  const parts = [
    grouped.length ? `Grouped by time (a marker stands for every event in its stretch): ${grouped.join('; ')}.` : '',
    eventsOmitted > 0 ? `${eventsOmitted} later events are not drawn (the timeline keeps the first ${BUDGETS.timelineEvents}); counts and goals cover the whole run.` : '',
  ].filter(Boolean);
  return parts.length ? parts.join(' ') : null;
}

/** Marker lanes only depend on the index, not on the playhead, so they are memoised. */
const Lanes = memo(function Lanes({ lanes, max, onClick }: { lanes: Lane[]; max: number; onClick: (e: TimelineEvent) => void }) {
  return (
    <>
      {lanes.map((lane) => (
        <div className="lane" key={lane.name}>
          <span className="lane-name">{lane.name}</span>
          <div className="lane-track">
            {lane.markers.map((m: Marker) => (
              <button
                key={m.key}
                className={`marker sev-${m.severity} kind-${m.kind} shape-${SHAPE[m.kind]}`}
                style={{ left: `${(100 * m.t) / max}%` }}
                title={m.title}
                data-testid="timeline-marker"
                data-kind={m.kind}
                data-t={m.t}
                data-count={m.count}
                onClick={() => onClick(m.event)}
              >
                <i />
              </button>
            ))}
          </div>
        </div>
      ))}
    </>
  );
});

/** Timeline markers below the scrub bar. Notes, departures and rejections are grouped per lane to keep it readable. */
export function Timeline() {
  const index = useViewer((s) => s.index);
  const horizon = useViewer((s) => s.horizon);
  const tick = useViewer((s) => s.tick);
  const seek = useViewer((s) => s.seek);
  const pause = useViewer((s) => s.pause);
  const select = useViewer((s) => s.select);
  const max = Math.max(horizon - 1, 1);
  const lanes = useMemo<Lane[]>(() => {
    const ev = index?.events ?? [];
    // At most BUDGETS.timelineMarkers buttons per lane, however many events the index holds.
    const lane = (name: string, kinds: EventKind[]): Lane => ({ name, ...laneMarkers(ev.filter((e) => kinds.includes(e.kind)), max) });
    return [
      lane('violations', ['s1', 's2', 'missort', 'refused']),
      lane('plant', ['fault', 'stuck', 'chute_block', 'lockout', 'maintenance']),
      lane('trucks', ['departure', 'truck_update']),
      lane('controller', ['note', 'rejection']),
    ];
  }, [index, max]);
  const onClick = useMemo(
    () => (e: TimelineEvent) => {
      pause();
      seek(e.t);
      if (e.anchor && e.anchor.kind !== 'dest' && e.anchor.kind !== 'dock') select(e.anchor as Selection);
    },
    [pause, seek, select],
  );
  if (!index || horizon === 0) return <div className="timeline empty" />;
  const note = timelineNote(lanes, index.eventsOmitted);
  return (
    <div className="timeline" data-testid="timeline">
      <Lanes lanes={lanes} max={max} onClick={onClick} />
      {note !== null && <p className="timeline-note" data-testid="timeline-note">{note}</p>}
      <div className="playhead-line" style={{ left: `calc(var(--lane-label) + (100% - var(--lane-label)) * ${tick / max})` }} />
    </div>
  );
}
