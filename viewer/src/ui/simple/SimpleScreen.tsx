import { useMemo, useState, type ReactNode } from 'react';
import { Scene } from '../../scene/Scene';
import { storyFor } from '../../story';
import { useViewer } from '../../store';
import { Caption } from './Caption';
import { KeyMoments } from './KeyMoments';
import { ScoreStrip } from './ScoreStrip';
import { SimplePlayer } from './SimplePlayer';
import { SimpleTopBar } from './SimpleTopBar';
import './simple.css';

/**
 * The plain-language screen: the default view of a run. The expert screen is one button away and unchanged. A clicked
 * moment's pin lives in the store (`pinned`), so it survives a switch to the expert screen and back.
 *
 * Layout: a slim top bar; the 3D view with the player under it; beside them (below them on a phone) the three numbers
 * and the key moments.
 */
export function SimpleScreen({ overlay }: { overlay: ReactNode }) {
  const replay = useViewer((s) => s.replay);
  const index = useViewer((s) => s.index);
  const phase = useViewer((s) => s.phase);
  const selection = useViewer((s) => s.selection);
  const [details, setDetails] = useState(true);
  const story = useMemo(() => (replay && index ? storyFor(replay, index) : null), [replay, index]);
  return (
    <div className="viewer simple" data-testid="viewer" data-ui="simple" data-phase={phase} data-selection={selection ? `${selection.kind}:${selection.id}` : ''}>
      <SimpleTopBar story={story} details={details} onToggleDetails={() => setDetails((v) => !v)} />
      <div className="s-main" data-wide={!details || !story}>
        <div className="s-stage">
          <div className="scene-wrap s-view">
            <Scene />
            {story && <Caption story={story} />}
            {overlay}
          </div>
          <SimplePlayer story={story} />
        </div>
        {story && (
          <div id="run-details" className="s-side">
            <ScoreStrip story={story} />
            <KeyMoments story={story} />
          </div>
        )}
      </div>
    </div>
  );
}
