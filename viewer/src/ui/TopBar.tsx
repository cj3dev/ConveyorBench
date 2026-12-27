import type { ComponentType } from 'react';
import { useViewer } from '../store';
import { STR } from '../story';
import { BrandMark, IconBack, IconBroken, IconInfo, IconPending, IconShield, IconShieldOff, IconSimple, IconSummary, IconUnchecked, IconWarn } from './Icons';
import { OpenReplayFile } from './OpenReplayFile';
import { trustBadge, type TrustMark } from './trust';

const MARKS: Record<TrustMark, ComponentType> = {
  pending: IconPending, info: IconInfo, shield: IconShield, 'shield-off': IconShieldOff, broken: IconBroken, warn: IconWarn, unchecked: IconUnchecked,
};

/**
 * The trust badge. What it says is decided in `trust.ts`; this draws it. The expert screen shows the full text; the
 * simple screen (`short`) shows a mark, a word and, for a file that only agrees with itself, what it was not compared
 * with, and keeps the full text for the hover. `data-ok` says whether the file's own checks passed (nothing about where
 * the file comes from); `data-state` names the state.
 */
export function IntegrityBadge({ short = false }: { short?: boolean } = {}) {
  const phase = useViewer((s) => s.phase);
  const integrity = useViewer((s) => s.integrity);
  const error = useViewer((s) => s.error);
  const refusal = useViewer((s) => s.refusal);
  const record = useViewer((s) => s.record);
  const badge = trustBadge({ phase, integrity, error, refusal, record });
  const cls = `badge badge-${badge.tone}`;
  if (short) {
    const Mark = MARKS[badge.mark];
    return (
      <span className={cls} data-testid="integrity-badge" data-ok={badge.consistent} data-state={badge.state} title={`${badge.hint} ${badge.text}${badge.detail ? ` — ${badge.detail}` : ''}`}>
        <Mark />
        <span className="badge-word" data-testid="badge-word">{badge.word}</span>
        {badge.note !== null && ' '}
        {badge.note !== null && <span className="badge-note" data-testid="badge-note">{badge.note}</span>}
      </span>
    );
  }
  return (
    <span className={cls} data-testid="integrity-badge" data-ok={badge.consistent} data-state={badge.state} title={badge.detail}>
      {badge.text}
    </span>
  );
}

export function TopBar() {
  const replay = useViewer((s) => s.replay);
  const index = useViewer((s) => s.index);
  const localFile = useViewer((s) => s.localFile);
  const colorMode = useViewer((s) => s.colorMode);
  const viewMode = useViewer((s) => s.viewMode);
  const reducedMotion = useViewer((s) => s.reducedMotion);
  const setColorMode = useViewer((s) => s.setColorMode);
  const setViewMode = useViewer((s) => s.setViewMode);
  const setReducedMotion = useViewer((s) => s.setReducedMotion);
  const setSummaryOpen = useViewer((s) => s.setSummaryOpen);
  const setUiMode = useViewer((s) => s.setUiMode);
  const h = replay?.header;
  return (
    <header className="topbar" data-testid="topbar">
      <div className="brand">
        <BrandMark />
        <span className="brand-name">ConveyorBench</span>
        <span className="brand-sub">SortHub replay</span>
      </div>
      <div className="run-identity" data-testid="run-identity">
        {localFile !== null && (
          <>
            <span className="id-chip file-chip" data-testid="local-file" title={`${localFile}\nOpened from this computer: a local file has no link, so it cannot be shared`}>{localFile}</span>
            <span className="id-sep">·</span>
          </>
        )}
        {h ? (
          <>
            <span className="id-chip" title="scenario id, as stated in the file">{h.scenario_id}</span>
            <span className="id-sep">·</span>
            <span className="controller-name" title={`Controller as stated in the file: ${h.controller.name}`}>{h.controller.name}</span>
            <span className="id-sep">·</span>
            <span title="episode status">{index?.summary.status ?? '…'}</span>
            <span className="muted run-versions" title={`Engine ${h.engine_version} · rules ${h.rules_version}`}>
              · engine {h.engine_version} · rules {h.rules_version}
            </span>
          </>
        ) : (
          <span className="muted">no replay loaded</span>
        )}
      </div>
      <IntegrityBadge />
      <div className="toggles">
        <div className="seg" role="group" aria-label="Colour mode">
          <button className={colorMode === 'status' ? 'on' : ''} aria-pressed={colorMode === 'status'} onClick={() => setColorMode('status')} title="Colour packages by status (C)">Status</button>
          <button className={colorMode === 'destination' ? 'on' : ''} aria-pressed={colorMode === 'destination'} onClick={() => setColorMode('destination')} title="Colour packages by destination (C)">Destination</button>
        </div>
        <div className="seg" role="group" aria-label="View">
          <button className={viewMode === '3d' ? 'on' : ''} aria-pressed={viewMode === '3d'} onClick={() => setViewMode('3d')} title="Perspective view (T)">3D</button>
          <button className={viewMode === 'top' ? 'on' : ''} aria-pressed={viewMode === 'top'} onClick={() => setViewMode('top')} title="Orthographic top-down view (T)">Top</button>
        </div>
        <label className="chk" title="No camera flights, flashing or particles (M)">
          <input type="checkbox" checked={reducedMotion} onChange={(e) => setReducedMotion(e.target.checked)} /> reduced motion
        </label>
        <button className="btn" onClick={() => setSummaryOpen(true)} data-testid="open-summary" title="Run summary (S)"><IconSummary />Summary</button>
        <OpenReplayFile />
        <a className="btn" href={location.pathname} title="Demo gallery"><IconBack />Gallery</a>
        <button className="btn" onClick={() => setUiMode('simple')} data-testid="simple-view" title={STR.simpleHint}><IconSimple />{STR.simpleView}</button>
      </div>
    </header>
  );
}
