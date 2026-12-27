import { STR, clock, minuteOf, type KeyMoment, type Story } from '../../story';
import { activePin, useViewer } from '../../store';
import { StoryIcon } from './StoryIcons';

/**
 * Five to eight moments of the run; a click takes the playhead there, selects what was involved and pins the moment so
 * that its own row stays highlighted and its own caption shows, even when another moment shares its tick.
 */
export function KeyMoments({ story }: { story: Story }) {
  const tick = useViewer((s) => s.tick);
  const seek = useViewer((s) => s.seek);
  const pause = useViewer((s) => s.pause);
  const select = useViewer((s) => s.select);
  const pin = useViewer((s) => s.pin);
  const pinnedKey = useViewer(activePin)?.key ?? null;
  let active = -1;
  story.moments.forEach((m, i) => {
    if (pinnedKey !== null ? m.key === pinnedKey : m.seekTo <= tick) active = i;
  });
  const jump = (m: KeyMoment) => {
    pause();
    seek(m.seekTo);
    select(m.selection ?? null);
    pin({ key: m.key, seekTo: m.seekTo, caption: m.caption });
  };
  return (
    <aside className="s-moments" data-testid="key-moments">
      <h2>{STR.keyMoments}</h2>
      {story.moments.map((m, i) => (
        <button
          key={m.key}
          type="button"
          className={`s-m${i === active ? ' active' : ''}`}
          data-testid="key-moment"
          data-key={m.key}
          data-kind={m.kind}
          data-t={m.seekTo}
          data-minute={minuteOf(m.seekTo)}
          data-selection={m.selection ? `${m.selection.kind}:${m.selection.id}` : ''}
          aria-current={i === active ? 'time' : undefined}
          title={STR.jumpHint}
          onClick={() => jump(m)}
        >
          <time>{clock(m.t)}</time>
          <span>
            <StoryIcon name={m.icon} />
            {m.label}
          </span>
        </button>
      ))}
    </aside>
  );
}
