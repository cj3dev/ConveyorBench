import { useViewer } from '../store';

/** The loading and refusal overlay over the view, shared by the simple and the expert screen. */
export function LoadingOverlay() {
  const phase = useViewer((s) => s.phase);
  const progress = useViewer((s) => s.progress);
  const error = useViewer((s) => s.error);
  const name = useViewer((s) => s.localFile ?? s.replayUrl); // the file's name stands where a link's address does
  if (phase === 'ready') return null;
  return (
    <div className="overlay" data-testid="loading">
      <div className="card loading">
        {phase === 'error' ? (
          <>
            <h2 className="fail">Could not load replay</h2>
            <p className="bad">{error}</p>
            <p className="muted small">{name}</p>
            <a className="btn" href={location.pathname}>Back to gallery</a>
          </>
        ) : (
          <>
            <h2>Loading replay</h2>
            <p className="muted small">{name}</p>
            <p data-testid="progress">{progress || 'starting'}</p>
            <p className="muted small">Parsing, recomputing the hash chain and reconstructing every keyframe from deltas before anything is shown.</p>
          </>
        )}
      </div>
    </div>
  );
}
