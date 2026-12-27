import { useLayoutEffect, useRef, useState } from 'react';
import { captionAt, type Story } from '../../story';
import { activePin, useViewer } from '../../store';

/**
 * The caption over the 3D view: what is happening around the playhead, in plain words, preferring what is about the
 * selected parcel, belt, switch or chute; the clicked moment's own words while the playhead stands at it. Long text is
 * clamped to a few lines; a tap (or Enter) expands it, hover shows it all.
 */
export function Caption({ story }: { story: Story }) {
  const index = useViewer((s) => s.index);
  const tick = useViewer((s) => s.tick);
  const selection = useViewer((s) => s.selection);
  const pinned = useViewer(activePin);
  const [expanded, setExpanded] = useState(false);
  const [shownFor, setShownFor] = useState<string | null>(null);
  const box = useRef<HTMLDivElement>(null);
  // Publish the caption's height on the view, so that the picture key above it keeps to the room that is left.
  useLayoutEffect(() => {
    const el = box.current;
    const view = el?.parentElement;
    if (!el || !view) return;
    const publish = () => view.style.setProperty('--s-caption-h', `${Math.ceil(el.getBoundingClientRect().height)}px`);
    publish();
    if (typeof ResizeObserver !== 'function') return;
    const observer = new ResizeObserver(publish);
    observer.observe(el);
    return () => {
      observer.disconnect();
      view.style.removeProperty('--s-caption-h');
    };
  }, [index]);
  if (!index) return null;
  const isPinned = pinned !== null;
  const c = pinned ? pinned.caption : captionAt(story, index, tick, selection);
  if (shownFor !== c.text) {
    // New words: fold the box back up.
    setShownFor(c.text);
    if (expanded) setExpanded(false);
  }
  const toggle = () => setExpanded((x) => !x);
  return (
    <div
      ref={box}
      className={`s-caption tone-${c.tone}${expanded ? ' expanded' : ''}`}
      data-testid="caption"
      data-tone={c.tone}
      data-event-t={c.eventT ?? ''}
      data-pinned={isPinned}
      data-expanded={expanded}
      role="button"
      tabIndex={0}
      title={c.text}
      aria-expanded={expanded}
      onClick={toggle}
      onKeyDown={(e) => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          toggle();
        }
      }}
    >
      {c.small && <small data-testid="caption-small">{c.small}</small>}
      <div className="s-caption-text" data-testid="caption-text">
        {c.text}
      </div>
    </div>
  );
}
