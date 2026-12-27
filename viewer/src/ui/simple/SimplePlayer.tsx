import { useEffect } from 'react';
import { STR, clock, minuteReadout, type Story } from '../../story';
import { useViewer } from '../../store';
import { IconPause, IconPlay } from '../Icons';

/** The speeds the simple player offers (the expert transport has more). */
export const SIMPLE_SPEEDS: readonly number[] = [1, 4, 16, 64];
/** The speed the simple player falls back to when the current one is not one of its four. */
export const SIMPLE_DEFAULT_SPEED = 4;

/** A big play button, one progress bar with red (safety) and amber (breakdown) dots, the minute and four speeds. */
export function SimplePlayer({ story }: { story: Story | null }) {
  const tick = useViewer((s) => s.tick);
  const horizon = useViewer((s) => s.horizon);
  const playing = useViewer((s) => s.playing);
  const speed = useViewer((s) => s.speed);
  const togglePlay = useViewer((s) => s.togglePlay);
  const seek = useViewer((s) => s.seek);
  const pause = useViewer((s) => s.pause);
  const pin = useViewer((s) => s.pin);
  const select = useViewer((s) => s.select);
  const setSpeed = useViewer((s) => s.setSpeed);
  // On arrival the speed snaps to one of the four buttons, so the screen never shows a speed it cannot name.
  useEffect(() => {
    if (!SIMPLE_SPEEDS.includes(useViewer.getState().speed)) setSpeed(SIMPLE_DEFAULT_SPEED);
  }, [setSpeed]);
  const ready = horizon > 0;
  const max = Math.max(horizon - 1, 0);
  const span = Math.max(max, 1);
  const shiftTicks = story?.shiftTicks ?? horizon;
  return (
    <section className="s-player" data-testid="simple-player" data-tick={tick} data-ready={ready}>
      <button type="button" className="s-play" data-testid="simple-play" aria-pressed={playing} disabled={!ready} onClick={togglePlay} title={playing ? STR.pause : STR.play}>
        {playing ? <IconPause /> : <IconPlay />}
      </button>
      <div className="s-bar" data-testid="simple-bar">
        <div className="s-done" style={{ width: `${ready ? (100 * tick) / span : 0}%` }} />
        {story?.dots.map((d, i) => (
          <button
            key={`${d.kind}-${d.t}-${i}`}
            type="button"
            className={`s-dot ${d.kind}`}
            style={{ left: `${(100 * d.t) / span}%` }}
            data-testid="bar-dot"
            data-kind={d.kind}
            data-t={d.t}
            title={d.more ? STR.dotGroupHint(clock(d.t), STR.dot[d.kind], d.more) : STR.dotHint(clock(d.t), STR.dot[d.kind])}
            data-more={d.more ?? 0}
            onClick={() => {
              pause();
              seek(d.t);
              select(d.selection ?? null);
              pin({ key: `dot:${d.kind}@${d.t}:${i}`, seekTo: d.t, caption: d.caption });
            }}
          />
        ))}
        <input className="s-range" type="range" min={0} max={max} value={tick} disabled={!ready} data-testid="simple-scrub" aria-label={STR.playhead} aria-valuetext={clock(tick)} onChange={(e) => seek(Number(e.target.value))} />
      </div>
      <div className="s-readout">
        <span className="s-time" data-testid="play-time">{clock(tick)}</span>
        <span className="s-clock" data-testid="simple-clock">
          {STR.clockLine(minuteReadout(tick, shiftTicks), speed)}
        </span>
      </div>
      <div className="s-speeds" role="group" aria-label={STR.speedChoice}>
        {SIMPLE_SPEEDS.map((v) => (
          <button key={v} type="button" className={v === speed ? 'on' : ''} data-testid="simple-speed" data-speed={v} aria-pressed={v === speed} onClick={() => setSpeed(v)} title={STR.speedHint(v)}>
            {STR.speed(v)}
          </button>
        ))}
      </div>
    </section>
  );
}
