import { useEffect, useRef, useState } from 'react';
import { Scene } from './scene/Scene';
import { advancePlayhead, playhead, useViewer } from './store';
import { Gallery } from './ui/Gallery';
import { Inspector } from './ui/Inspector';
import { LoadingOverlay } from './ui/LoadingOverlay';
import { MetricsStrip } from './ui/MetricsStrip';
import { PlaybackBar } from './ui/PlaybackBar';
import { SummaryCard } from './ui/SummaryCard';
import { useDropReplayFile } from './ui/OpenReplayFile';
import { SimpleScreen } from './ui/simple/SimpleScreen';
import { TopBar } from './ui/TopBar';
import { clearUrlState, readUrlState, writeUrlState } from './url';

/** `replayUrl` is the link the page was opened with; null when a file the user opened is what the viewer shows. */
function Viewer({ replayUrl }: { replayUrl: string | null }) {
  const load = useViewer((s) => s.load);
  const seek = useViewer((s) => s.seek);
  const select = useViewer((s) => s.select);
  const phase = useViewer((s) => s.phase);
  const localFile = useViewer((s) => s.localFile);
  const uiMode = useViewer((s) => s.uiMode);
  const initial = useRef(readUrlState());

  // Load the linked replay once; apply URL state (t, selection, view, colour, screen) before and after load.
  // A file the user opened is loaded by the store when it is opened, and is never given the link's position.
  useEffect(() => {
    if (!replayUrl) return;
    const u = initial.current;
    useViewer.setState({ tick: u.t, viewMode: u.view, colorMode: u.color, uiMode: u.ui });
    playhead.tau = u.t;
    load(replayUrl);
  }, [load, replayUrl]);
  useEffect(() => {
    if (phase !== 'ready' || localFile !== null) return;
    const u = initial.current;
    seek(u.t);
    if (u.selection) select(u.selection);
  }, [phase, localFile, seek, select]);

  // Animation loop (DOM side): advances the playhead and publishes the integer tick.
  useEffect(() => {
    let last = performance.now();
    let raf = 0;
    const loop = (now: number) => {
      const dt = Math.min((now - last) / 1000, 0.25);
      last = now;
      advancePlayhead(dt);
      raf = requestAnimationFrame(loop);
    };
    raf = requestAnimationFrame(loop);
    return () => cancelAnimationFrame(raf);
  }, []);

  // URL synchronization subscribes directly; a tick must not rerender the entire shell.
  // A file the user opened has no link: while it is shown, the address bar carries no replay (and no t or selection).
  useEffect(() => {
    if (localFile !== null) { clearUrlState(); return; }
    if (!replayUrl) return;
    let timer: ReturnType<typeof setTimeout>;
    const schedule = () => {
      clearTimeout(timer);
      timer = setTimeout(() => {
        const state = useViewer.getState();
        writeUrlState({ replay: replayUrl, t: state.tick, selection: state.selection, view: state.viewMode, color: state.colorMode, ui: state.uiMode });
      }, 300);
    };
    schedule();
    const unsubscribe = useViewer.subscribe((state, previous) => {
      if (state.tick !== previous.tick || state.selection !== previous.selection || state.viewMode !== previous.viewMode || state.colorMode !== previous.colorMode || state.uiMode !== previous.uiMode) schedule();
    });
    return () => { clearTimeout(timer); unsubscribe(); };
  }, [replayUrl, localFile]);

  // Keyboard controls.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null;
      // Space activates the focused control. Elsewhere it remains the playback shortcut.
      if (e.defaultPrevented || (e.key === ' ' && target instanceof Element && target.closest('button, summary'))) return;
      if (target && (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.isContentEditable)) {
        if (target.getAttribute('type') !== 'range') return;
      }
      const s = useViewer.getState();
      switch (e.key) {
        case ' ':
          e.preventDefault();
          s.togglePlay();
          break;
        case 'ArrowLeft':
          e.preventDefault();
          s.step(e.shiftKey ? -10 : -1);
          break;
        case 'ArrowRight':
          e.preventDefault();
          s.step(e.shiftKey ? 10 : 1);
          break;
        case 'Home':
          s.seek(0);
          break;
        case 'End':
          s.seek(s.horizon - 1);
          break;
        case 'j':
        case 'J':
          s.jumpEvent(-1);
          break;
        case 'k':
        case 'K':
          s.jumpEvent(1);
          break;
        case '[':
          s.speedStep(-1);
          break;
        case ']':
          s.speedStep(1);
          break;
        case 't':
        case 'T':
          s.setViewMode(s.viewMode === '3d' ? 'top' : '3d');
          break;
        case 'c':
        case 'C':
          s.setColorMode(s.colorMode === 'status' ? 'destination' : 'status');
          break;
        case 'm':
        case 'M':
          s.setReducedMotion(!s.reducedMotion);
          break;
        case 's':
        case 'S':
          s.setSummaryOpen(!s.summaryOpen);
          break;
        case 'Escape':
          if (s.summaryOpen && s.uiMode === 'expert') s.setSummaryOpen(false);
          else s.select(null);
          break;
        default:
          return;
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);

  if (uiMode === 'simple') return <SimpleScreen overlay={<LoadingOverlay />} />;
  return (
    <div className="viewer" data-testid="viewer" data-ui="expert" data-phase={phase}>
      <TopBar />
      <div className="main">
        <div className="scene-wrap">
          <Scene />
          <SummaryCard />
          <LoadingOverlay />
        </div>
        <Inspector />
      </div>
      <PlaybackBar />
      <MetricsStrip />
    </div>
  );
}

export function App() {
  // The screen (simple by default, `view=expert` for the expert one) is read once, before anything is shown, so that
  // a file opened from the gallery lands on the screen the address asked for.
  const [replayUrl] = useState(() => {
    const u = readUrlState();
    useViewer.getState().setUiMode(u.ui);
    return u.replay;
  });
  const localFile = useViewer((s) => s.localFile);
  useDropReplayFile();
  if (!replayUrl && localFile === null) return <Gallery />;
  return <Viewer replayUrl={replayUrl} />;
}
