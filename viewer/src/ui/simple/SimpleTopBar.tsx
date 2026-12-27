import { STR, playedByLine, runTitle, type Story } from '../../story';
import { useViewer } from '../../store';
import { BrandMark, IconBack, IconCheck, IconCross, IconPanels } from '../Icons';
import { OpenReplayFile } from '../OpenReplayFile';
import { IntegrityBadge } from '../TopBar';
import { vouchingEntry } from '../trust';

/**
 * The simple top bar, one slim line: back to the gallery, the friendly title and who played, the result, the short trust
 * badge, two buttons.
 *
 * A replay names its own program and its own day. The known-product label ("Claude Code (Opus 5.5), AI-written") and the
 * word "unseen" are shown only for a replay whose bytes match the gallery's record; for every other replay the name is
 * shown raw and marked "as stated in the file", and no day is called unseen.
 */
export function SimpleTopBar({ story, details, onToggleDetails }: {
  story: Story | null;
  details?: boolean;
  onToggleDetails?: () => void;
}) {
  const localFile = useViewer((s) => s.localFile);
  const phase = useViewer((s) => s.phase);
  const setUiMode = useViewer((s) => s.setUiMode);
  const integrity = useViewer((s) => s.integrity);
  const error = useViewer((s) => s.error);
  const refusal = useViewer((s) => s.refusal);
  const record = useViewer((s) => s.record);
  const vouch = vouchingEntry({ phase, integrity, error, refusal, record });
  const title = story ? runTitle(story.scenarioId, vouch !== null) : phase === 'error' ? STR.cannotOpen : phase === 'loading' ? STR.loading : STR.nothingOpen;
  return (
    <header className="s-top" data-testid="simple-topbar">
      <BrandMark />
      <a className="btn ghost s-back" href={location.pathname} title={STR.galleryHint}>
        <IconBack />
        {STR.gallery}
      </a>
      <div className="s-title">
        <b data-testid="run-title" data-vouched={story ? vouch !== null : undefined} title={story ? (vouch ? STR.scenarioHint(story.scenarioId) : STR.asStated(STR.scenarioHint(story.scenarioId))) : undefined}>{title}</b>
        {story && (
          <span data-testid="played-by" data-vouched={vouch !== null} title={vouch ? STR.controllerNameHint(story.controller) : STR.selfDeclaredHint}>
            {STR.playedBy}: {playedByLine(story.controller, vouch)}
          </span>
        )}
        {localFile !== null && (
          <span className="s-file" data-testid="simple-local-file" title={STR.fromThisComputer}>
            {localFile}
          </span>
        )}
      </div>
      <div className="s-status">
        {story && (
          <span className={`s-pill ${story.pill.allMet ? 'ok' : 'bad'}`} data-testid="goals-pill" data-met={story.pill.met} data-total={story.pill.total} title={story.goalsText}>
            {story.pill.allMet ? <IconCheck /> : <IconCross />}
            {story.pill.text}
          </span>
        )}
        <IntegrityBadge short />
      </div>
      <div className="s-buttons">
        {story && onToggleDetails && (
          <button type="button" className="btn s-toggle" data-testid="toggle-details"
            aria-controls="run-details" aria-expanded={details} onClick={onToggleDetails}
            title={details ? STR.hideDetails : STR.showDetails}
            aria-label={details ? STR.hideDetails : STR.showDetails}>
            <svg width="17" height="17" viewBox="0 0 18 18" fill="none" stroke="currentColor"
              strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <rect x="1.75" y="2.75" width="14.5" height="12.5" rx="2" />
              <path d="M11 3v12" />
              <path d={details ? 'm5.5 6.5 2.5 2.5-2.5 2.5' : 'm8 6.5-2.5 2.5L8 11.5'} />
            </svg>
          </button>
        )}
        <OpenReplayFile label={STR.openFile} hint={STR.openFileHint} />
        <button type="button" className="btn" data-testid="expert-view" onClick={() => setUiMode('expert')} title={STR.expertHint}>
          <IconPanels />
          {STR.expertView}
        </button>
      </div>
    </header>
  );
}
