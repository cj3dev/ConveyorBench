import { SPEEDS, useViewer } from '../store';
import { Timeline } from './Timeline';
import { IconNextEvent, IconPause, IconPlay, IconPrevEvent, IconStepBack, IconStepFwd } from './Icons';

export function PlaybackBar() {
  const tick = useViewer((s) => s.tick);
  const horizon = useViewer((s) => s.horizon);
  const playing = useViewer((s) => s.playing);
  const speed = useViewer((s) => s.speed);
  const togglePlay = useViewer((s) => s.togglePlay);
  const step = useViewer((s) => s.step);
  const seek = useViewer((s) => s.seek);
  const setSpeed = useViewer((s) => s.setSpeed);
  const jumpEvent = useViewer((s) => s.jumpEvent);
  const ready = horizon > 0;
  const max = Math.max(horizon - 1, 0);
  return (
    <section className="playback" data-testid="playback">
      <div className="transport">
        <button className="btn icon" onClick={() => jumpEvent(-1)} disabled={!ready} title="Previous event (J)"><IconPrevEvent /></button>
        <button className="btn icon" onClick={() => step(-1)} disabled={!ready} title="Step back one tick (←)"><IconStepBack /></button>
        <button className="btn icon play" onClick={togglePlay} disabled={!ready} data-testid="play" aria-pressed={playing} title="Play / pause (space)">
          {playing ? <IconPause /> : <IconPlay />}
        </button>
        <button className="btn icon" onClick={() => step(1)} disabled={!ready} title="Step forward one tick (→)"><IconStepFwd /></button>
        <button className="btn icon" onClick={() => jumpEvent(1)} disabled={!ready} title="Next event (K)"><IconNextEvent /></button>
        <div className="speeds" role="group" aria-label="Playback speed">
          {SPEEDS.map((v) => (
            <button key={v} className={v === speed ? 'on' : ''} aria-pressed={v === speed} onClick={() => setSpeed(v)} title={`${v}× (one tick = ${(1 / v).toFixed(3)} s)`}>
              {v}×
            </button>
          ))}
        </div>
        <div className="tick-readout" data-testid="tick-readout">
          t = <strong data-testid="tick">{tick}</strong> / {max}
        </div>
      </div>
      <div className="scrub-row">
        <input
          className="scrub"
          type="range"
          min={0}
          max={max}
          value={tick}
          disabled={!ready}
          data-testid="scrub"
          aria-label="Playhead"
          onChange={(e) => seek(Number(e.target.value))}
        />
      </div>
      <Timeline />
    </section>
  );
}
