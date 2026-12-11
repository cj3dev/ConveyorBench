/**
 * CHAOS mode: a just-for-fun physics toy on its own page. Not part of the benchmark: nothing here is scored,
 * recorded, loaded or saved, and it shares no code with the replay viewer apart from the brand mark.
 */
import { Component, useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import { BrandMark } from '../ui/Icons';
import { ChaosScene, type SimControl } from './ChaosScene';
import { MAX_PARCELS, announce, blast, createWorld, drainEvents, fireIncident, setChaos, setTarget, type Stats, type TickerEvent, type World } from './engine';
import { BELT_TOP } from './plant';
import { mulberry32 } from './rng';

const DEFAULT_PARCELS = 400;
const DEFAULT_CHAOS = 40;
const TICKER_LINES = 6;

const newSeed = () => Math.floor(Math.random() * 2 ** 31);
const makeWorld = (parcels: number, chaos: number) => createWorld(mulberry32(newSeed()), { capacity: MAX_PARCELS, target: parcels, chaos: chaos / 100 });

function prefersReducedMotion(): boolean {
  try {
    return window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  } catch {
    return false;
  }
}

const clock = (t: number) => {
  const s = Math.floor(t);
  return `${String(Math.floor(s / 60)).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`;
};

class SceneBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  override state = { failed: false };
  static getDerivedStateFromError() {
    return { failed: true };
  }
  override render() {
    if (this.state.failed)
      return <p className="cx-fallback">This browser could not start 3D graphics (WebGL), so the chaos stays off. The benchmark viewer is unaffected.</p>;
    return this.props.children;
  }
}

export function ChaosApp() {
  const reduced = useRef(prefersReducedMotion()).current;
  const [parcels, setParcels] = useState(DEFAULT_PARCELS);
  const [chaos, setChaosLevel] = useState(DEFAULT_CHAOS);
  const [world, setWorld] = useState<World>(() => makeWorld(DEFAULT_PARCELS, DEFAULT_CHAOS));
  const worldRef = useRef(world);
  worldRef.current = world;
  const [paused, setPaused] = useState(reduced);
  const pausedRef = useRef(paused);
  pausedRef.current = paused;
  const [started, setStarted] = useState(!reduced);
  const [stats, setStats] = useState<Stats>(world.stats);
  const [ticker, setTicker] = useState<TickerEvent[]>([]);
  const sim = useRef<SimControl>({ world: worldRef, paused: pausedRef, calmCamera: reduced }).current;

  // Counters and ticker refresh a few times a second; the simulation itself runs in the render loop.
  useEffect(() => {
    const id = window.setInterval(() => {
      const w = worldRef.current;
      setStats({ ...w.stats });
      const fresh = drainEvents(w);
      if (fresh.length) setTicker((old) => [...fresh.reverse(), ...old].slice(0, TICKER_LINES));
    }, 250);
    return () => window.clearInterval(id);
  }, []);

  const act = useCallback((fn: (w: World) => void) => fn(worldRef.current), []);
  const earthquake = () => act((w) => fireIncident(w, 'earthquake', undefined, 'user'));
  const reverseAll = () => act((w) => fireIncident(w, 'reverse', -1, 'user'));
  const cannon = () => act((w) => fireIncident(w, 'cannon', undefined, 'user'));
  const kaboom = () =>
    act((w) => {
      const belt = w.plant.belts[Math.floor(w.rng() * w.plant.belts.length)];
      if (!belt) return;
      blast(w, belt.cx + (w.rng() - 0.5) * belt.hx, BELT_TOP + 0.3, belt.cz + (w.rng() - 0.5) * belt.hz, 7, 15);
      announce(w, `Unscheduled pressure test on belt ${belt.name}. It went well, from the pressure's point of view.`);
    });
  const calmDown = () => {
    const w = makeWorld(parcels, chaos);
    announce(w, 'Calm restored. The incident report has been filed under "miscellaneous".', 'resolved');
    setWorld(w);
    setStats({ ...w.stats });
    setTicker([]);
  };
  const start = () => {
    setStarted(true);
    setPaused(false);
  };

  return (
    <div className="cx-root" data-testid="chaos" data-paused={paused}>
      <header className="cx-strip" role="banner">
        <a className="cx-brand" href="./" aria-label="ConveyorBench gallery">
          <BrandMark />
          <span>ConveyorBench</span>
        </a>
        <p className="cx-notice" data-testid="chaos-notice">
          <b>CHAOS mode:</b> just for fun. Not part of the benchmark. Nothing here is scored or recorded.
        </p>
        <a className="cx-back" href="./">
          Back to the gallery
        </a>
      </header>

      <main className="cx-stage">
        <SceneBoundary>
          <ChaosScene sim={sim} world={world} frameloop={paused ? 'demand' : 'always'} />
        </SceneBoundary>

        <div className="cx-hud">
        <section className="cx-ticker" aria-label="Incident ticker">
          <h2>Incident log</h2>
          <ol role="log" aria-live="off" data-testid="chaos-ticker">
            {ticker.length === 0 && <li className="cx-quiet">All quiet. Suspiciously quiet.</li>}
            {ticker.map((e) => (
              <li key={e.id} className={`cx-${e.tone}`}>
                <time>{clock(e.t)}</time> {e.text}
              </li>
            ))}
          </ol>
        </section>

        <section className="cx-stats" aria-label="Live counters" data-testid="chaos-stats">
          <div>
            <b>{stats.airborne}</b>
            <span>parcels airborne</span>
          </div>
          <div>
            <b>{stats.flungOff}</b>
            <span>flung off a belt</span>
          </div>
          <div>
            <b>{stats.longestFlight.toFixed(1)} m</b>
            <span>longest flight</span>
          </div>
          <div>
            <b>{stats.incidents}</b>
            <span>incidents</span>
          </div>
        </section>
        </div>

        {!started && (
          <div className="cx-reduced" role="dialog" aria-labelledby="cx-reduced-note">
            <p id="cx-reduced-note">Paused because your device asks for reduced motion. Lots of things fly around in here.</p>
            <button className="cx-btn cx-primary" onClick={start} autoFocus>
              Start the chaos
            </button>
          </div>
        )}

        <section className="cx-panel" aria-label="Chaos controls">
          <div className="cx-buttons">
            <button className="cx-btn" onClick={earthquake}>
              Earthquake
            </button>
            <button className="cx-btn" onClick={reverseAll}>
              Reverse everything
            </button>
            <button className="cx-btn" onClick={cannon}>
              Parcel cannon
            </button>
            <button className="cx-btn" onClick={kaboom}>
              Kaboom
            </button>
            <button className="cx-btn" onClick={calmDown}>
              Calm down
            </button>
            <button className="cx-btn cx-primary" onClick={() => (started ? setPaused((p) => !p) : start())} aria-pressed={paused}>
              {paused ? 'Resume' : 'Pause'}
            </button>
          </div>
          <div className="cx-sliders">
            <label htmlFor="cx-parcels">
              <span>
                Parcels <output htmlFor="cx-parcels">{parcels}</output>
              </span>
              <input
                id="cx-parcels"
                type="range"
                min={50}
                max={MAX_PARCELS}
                step={50}
                value={parcels}
                onChange={(e) => {
                  const n = Number(e.target.value);
                  setParcels(n);
                  setTarget(worldRef.current, n);
                }}
              />
            </label>
            <label htmlFor="cx-chaos">
              <span>
                Chaos <output htmlFor="cx-chaos">{chaos}%</output>
              </span>
              <input
                id="cx-chaos"
                type="range"
                min={0}
                max={100}
                step={5}
                value={chaos}
                onChange={(e) => {
                  const n = Number(e.target.value);
                  setChaosLevel(n);
                  setChaos(worldRef.current, n / 100);
                }}
              />
            </label>
          </div>
          <p className="cx-help">Click or tap a parcel to fling it, or the floor to blast. Drag to look around.</p>
        </section>
      </main>
    </div>
  );
}
