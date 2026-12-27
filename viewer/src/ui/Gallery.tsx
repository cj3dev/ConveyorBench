import { useEffect, useState } from 'react';
import { GALLERY, clock, dayOf, playerOf, type Day } from '../story';
import { entriesOf, type DemoEntry } from './galleryIndex';
import { OpenReplayFile } from './OpenReplayFile';
import { BrandMark } from './Icons';
import './gallery.css';

export { entriesOf, type DemoEntry } from './galleryIndex';

/** Every run of one scenario, in the gallery's order. */
export interface DayGroup {
  scenario: string;
  day: Day;
  runs: DemoEntry[];
}

export interface Sections {
  days: DayGroup[];
  /** Runs whose scenario the gallery cannot name as a day. */
  others: DemoEntry[];
  /** Made-up replays the viewer is tested with. */
  tests: DemoEntry[];
}

/** One section per day, in order of first appearance; then runs of no known day; test replays last. */
export function sectionsOf(entries: readonly DemoEntry[]): Sections {
  const days = new Map<string, DayGroup>();
  const others: DemoEntry[] = [];
  const tests: DemoEntry[] = [];
  for (const e of entries) {
    const day = e.scenario ? dayOf(e.scenario) : null;
    if (e.tags?.includes('synthetic')) tests.push(e);
    else if (day && e.scenario) {
      const group = days.get(e.scenario);
      if (group) group.runs.push(e);
      else days.set(e.scenario, { scenario: e.scenario, day, runs: [e] });
    } else others.push(e);
  }
  return { days: [...days.values()], others, tests };
}

export interface RunResult {
  pass: boolean;
  /** "All 6 goals met", "3 of 6 goals met". */
  text: string;
  /** The missed goals by name, in the summary card's order: "Missed: express on time · wrong-chute limit"; empty for a pass. */
  missed: string;
}

/** A run's result as its summary card counts it; null when the gallery does not say. */
export function resultOf(entry: DemoEntry): RunResult | null {
  const g = entry.goals;
  if (!g || g.total === 0) return null;
  const pass = g.met === g.total;
  const names = g.failed.map((id) => (Object.hasOwn(GALLERY.goals, id) ? (GALLERY.goals[id] as string) : id)); // ids come from the served index: own keys only
  return { pass, text: pass ? GALLERY.allMet(g.total) : GALLERY.someMet(g.met, g.total), missed: names.length ? GALLERY.missed(names.join(' · ')) : '' };
}

/** Line icons drawn inline (the host fonts may lack ✓, ✗ and ▸). */
const ICONS = { check: 'M3.5 8.5l3 3 6-7', cross: 'M4.5 4.5l7 7M11.5 4.5l-7 7', go: 'M6 3.5 10.5 8 6 12.5', dot: 'M8 8h.01' } as const;
function Icon({ name }: { name: keyof typeof ICONS }) {
  return (
    <svg className="g-ico" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={2.2} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d={ICONS[name]} />
    </svg>
  );
}

/** The one link to CHAOS mode, a separate just-for-fun page that is not part of the benchmark. */
const CHAOS_LINK = { text: 'Chaos mode', title: 'Chaos mode: a just-for-fun physics toy, not part of the benchmark' } as const;

const demoUrl = (file: string): string => `${import.meta.env.BASE_URL}demo/${file}`;
const linkOf = (entry: DemoEntry, tick = 0): string => `?replay=${encodeURIComponent(demoUrl(entry.file))}&t=${tick}`;
const nameOf = (entry: DemoEntry): string => playerOf(entry.controller ?? '', entry).name || entry.title || entry.file;

const filters = { all: 'All runs', pass: 'Passed', fail: 'Failed' } as const;
type Filter = keyof typeof filters;

/** Unscored entries are never counted as failures. Keep test fixtures separate. */
export function filteredGallery(entries: DemoEntry[], filter: Filter) {
  const runs = entries.filter((entry) => !entry.tags?.includes('synthetic'));
  const matches = (entry: DemoEntry, pass: boolean) => resultOf(entry)?.pass === pass;
  const pass = runs.filter((entry) => matches(entry, true));
  const fail = runs.filter((entry) => matches(entry, false));
  return {
    counts: { all: runs.length, pass: pass.length, fail: fail.length },
    ...sectionsOf(filter === 'all' ? entries : filter === 'pass' ? pass : fail),
  };
}

/** The gallery: the runs of each day side by side, each a link to the viewer. Lists public/demo/index.json. */
export function Gallery() {
  const [entries, setEntries] = useState<DemoEntry[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [filter, setFilter] = useState<Filter>('all');
  useEffect(() => {
    fetch(demoUrl('index.json'))
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error(`HTTP ${r.status}`))))
      .then((j: unknown) => setEntries(entriesOf(j)))
      .catch((e: Error) => setError(e.message));
  }, []);
  const sections = entries ? filteredGallery(entries, filter) : null;
  return (
    <main className="gallery" data-testid="gallery">
      <div className="g-page">
        <header className="g-top">
          <div className="brand"><BrandMark /> ConveyorBench</div>
          <div className="g-open">
            <a className="g-chaos" href="./chaos.html" title={CHAOS_LINK.title} aria-label={CHAOS_LINK.title}>
              <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                <path d="M2 4h2c3 0 5 8 8 8h2m-2-2 2 2-2 2M2 12h2c1 0 2-1 2.5-2M10 5c.6-.8 1.3-1 2-1h2l-2-2m2 2-2 2"/>
              </svg>
              {CHAOS_LINK.text}
            </a>
            <OpenReplayFile />
          </div>
        </header>
        <section className="g-hero">
          <div>
            <h1>{GALLERY.title}</h1>
            <p className="g-lead">{GALLERY.intro}</p>
          </div>
          {sections && sections.counts.all > 0 && (
            <div className="g-filter" role="group" aria-label="Filter runs by result">
              {(Object.keys(filters) as Filter[]).map((key) => (
                <button key={key} type="button" aria-pressed={filter === key}
                  disabled={!sections.counts[key]} data-testid={`gallery-filter-${key}`}
                  onClick={() => setFilter(key)}>
                  {filters[key]} <span>{sections.counts[key]}</span>
                </button>
              ))}
            </div>
          )}
        </section>
        <p className="g-checked" data-testid="gallery-checked"><Icon name="dot" /> {GALLERY.checked}</p>
        {error && <p className="bad">{GALLERY.cannotLoad(error)}</p>}
        {!entries && !error && <p className="muted">{GALLERY.loading}</p>}
        {sections?.days.map((group) => <DaySection key={`${filter}-${group.scenario}`} group={group} />)}
        {sections && sections.others.length > 0 && (
          <section className="g-list" data-testid="gallery-others">
            <h2>{GALLERY.otherRuns}</h2>
            <ol className="g-runs">{sections.others.map((e) => <RunRow key={e.file} entry={e} />)}</ol>
          </section>
        )}
        {sections && sections.tests.length > 0 && (
          <details className="g-list g-tests" data-testid="gallery-tests">
            <summary>
              {GALLERY.tests} <span className="muted">· {GALLERY.runs(sections.tests.length)}</span>
            </summary>
            <p className="muted">{GALLERY.testsHint}</p>
            <ol className="g-runs">{sections.tests.map((e) => <RunRow key={e.file} entry={e} titled />)}</ol>
          </details>
        )}
        <footer className="g-foot muted">
          <span>Open your own replay {GALLERY.dropHint}.</span>
          <span>{GALLERY.developers} <code>{GALLERY.linkPattern}</code></span>
        </footer>
      </div>
    </main>
  );
}

/** One day: a picture of its plant beside the runs that played it. Pointing at a run shows that run's picture. */
export function DaySection({ group }: { group: DayGroup }) {
  const [shown, setShown] = useState<DemoEntry | null>(() => group.runs.find((r) => r.thumb) ?? null);
  const thumb = shown?.thumb;
  return (
    <section className="g-day" data-testid="gallery-day" data-scenario={group.scenario} data-family={group.day.family} data-single={group.runs.length === 1}>
      <figure className="g-pic">
        {shown && thumb ? (
          <>
            <a className="g-preview" href={linkOf(shown, thumb.t)} data-testid="day-preview"
              aria-label={`Open ${nameOf(shown)} at ${clock(thumb.t)} on ${group.day.title}`}>
              <img src={demoUrl(thumb.file)} alt={GALLERY.pictureAlt(group.day.title, nameOf(shown), clock(thumb.t))} width={960} height={540} loading="lazy" data-testid="day-picture" />
              <span className="g-play" aria-hidden="true">
                <svg width="18" height="18" viewBox="0 0 18 18" fill="currentColor"><path d="M4.6 3.2a1 1 0 0 1 1.5-.86l9.1 5.8a1 1 0 0 1 0 1.72l-9.1 5.8a1 1 0 0 1-1.5-.86Z"/></svg>
              </span>
            </a>
            <figcaption>{GALLERY.pictureOf(nameOf(shown), clock(thumb.t))}</figcaption>
          </>
        ) : (
          <div className="g-pic-empty" aria-hidden="true" />
        )}
      </figure>
      <div className="g-day-body">
        <header className="g-day-head">
          <svg className="g-family" width="18" height="18" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <path d={group.day.family === 'disrupt' ? 'M11 1 3.5 11H9l-1 8L16.5 8H11z' : group.day.family === 'surge' ? 'm3 13 7-6 7 6M3 8l7-6 7 6M3 18l7-6 7 6' : 'M1 10h4l3-7 4 14 3-7h4'}/>
          </svg>
          <h2 data-testid="day-title">{group.day.title}</h2>
          {group.day.unusualLayout && <span className="g-tag" title={GALLERY.unusualLayoutHint}>{GALLERY.unusualLayout}</span>}
          {group.day.unseen && <span className="g-tag g-tag-unseen" title={GALLERY.unseenHint}>{GALLERY.unseen}</span>}
          <span className="g-count">{GALLERY.runs(group.runs.length)}</span>
        </header>
        <p className="g-what">
          {GALLERY.family[group.day.family]}
          {(group.day.unseen || group.day.unusualLayout) && <span className="g-about"> {GALLERY.aboutDay(group.day.unseen, group.day.unusualLayout)}</span>}
        </p>
        <ol className="g-runs">
          {group.runs.map((e) => (
            <RunRow key={e.file} entry={e} shown={shown === e} onShow={e.thumb ? () => setShown(e) : undefined} />
          ))}
        </ol>
      </div>
    </section>
  );
}

/** One run: who played and whether every goal was met (the missed ones underneath), and a link to watch it. */
export function RunRow({ entry, shown = false, onShow, titled = false }: { entry: DemoEntry; shown?: boolean; onShow?: () => void; titled?: boolean }) {
  const player = playerOf(entry.controller ?? '', entry);
  const result = resultOf(entry);
  const name = titled ? entry.title || entry.file : nameOf(entry);
  const verdict = result ? (result.pass ? 'g-pass' : 'g-fail') : 'g-unknown';
  return (
    <li>
      <a
        className={`g-run ${verdict}${shown ? ' shown' : ''}`}
        href={linkOf(entry)}
        title={entry.description || undefined}
        data-testid="demo-card"
        data-file={entry.file}
        onMouseEnter={onShow}
        onFocus={onShow}
      >
        <span className="g-mark">
          <Icon name={result ? (result.pass ? 'check' : 'cross') : 'dot'} />
        </span>
        <span className="g-who">
          <span className="g-line">
            <b className="g-name" data-testid="demo-player">{name}</b>
            {!titled && player.author === 'ai' && <span className="chip chip-ai" title={GALLERY.aiHint}>{GALLERY.ai}</span>}
            {!titled && player.author === 'hand-written' && (
              <span className="g-hand" title={GALLERY.handWrittenHint}>
                {player.note ? `${GALLERY.handWritten}, ${player.note}` : GALLERY.handWritten}
              </span>
            )}
          </span>
          {result?.missed && <span className="g-missed">{result.missed}</span>}
          {entry.note && <span className="g-note">{entry.note}</span>}
        </span>
        {result && (
          <span className="g-total">
            <span className="g-score" data-testid="demo-result" data-pass={result.pass}>{result.text}</span>
            {entry.goals?.total === 6 && (
              <span className="g-meter" aria-hidden="true">
                {[1, 2, 3, 4, 5, 6].map((n) => <i key={n} className={n <= entry.goals!.met ? 'met' : undefined} />)}
              </span>
            )}
          </span>
        )}
        <span className="g-watch" aria-hidden="true">
          {GALLERY.watch}
          <Icon name="go" />
        </span>
      </a>
    </li>
  );
}
