import { readFileSync } from 'node:fs';
import path from 'node:path';
import { gunzipSync } from 'node:zlib';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { buildIndex } from '../../replay/derive';
import { parseReplay } from '../../replay/parse';
import { fixturesDir } from '../../replay/test-util';
import { storyFor } from '../../story';
import { useViewer } from '../../store';
import { DaySection, Gallery, RunRow, entriesOf, filteredGallery, resultOf, sectionsOf, type DemoEntry } from '../Gallery';
import { GALLERY, goalsOf } from '../../story';
import { Legend } from '../../scene/Legend';
import { IntegrityBadge } from '../TopBar';
import { Caption } from './Caption';
import { KeyMoments } from './KeyMoments';
import { ScoreStrip } from './ScoreStrip';
import { SimplePlayer } from './SimplePlayer';
import { SimpleTopBar } from './SimpleTopBar';
import { demoFileOf } from '../../record';

// Server rendering uses a snapshot hook so the assertions observe the current store, not Zustand's initial SSR snapshot.
vi.mock('../../store', async (original) => {
  const actual = await original<typeof import('../../store')>();
  return { ...actual, useViewer: Object.assign((select: any) => select(actual.useViewer.getState()), actual.useViewer) };
});
vi.stubGlobal('location', { pathname: '/viewer/', search: '', href: 'http://site.example/viewer/' });

const pins = JSON.parse(readFileSync(path.join(fixturesDir, 'scorer-results.json'), 'utf8'));
const NAIVE = 'engine-dev-disrupt-004-naive.cbr.jsonl.gz';
const replay = parseReplay(gunzipSync(readFileSync(path.join(fixturesDir, '..', 'public/demo', NAIVE))).toString('utf8'));
const index = buildIndex(replay);
const story = storyFor(replay, index);
const GALLERY_ENTRY = { title: 'Naive router', file: NAIVE, description: '', controller: 'conveyorbench-naive', scenario: 'S-dev-disrupt-004' };
const markup = (component: (props: any) => unknown, props: Record<string, unknown> = {}) => renderToStaticMarkup(createElement(component as never, props as never));
const text = (html: string) => html.replace(/<[^>]+>/g, '');
/** The ring of the marks that are not shields, and the neutral "i" mark, as they are rendered. */
const RING = '<path d="M8 2\\.2a5\\.8 5\\.8 0 1 0 0 11\\.6a5\\.8 5\\.8 0 0 0 0-11\\.6z"></path>';
const INFO = `<svg class="ui-ico" data-icon="info"[^>]*>${RING}<path d="M8 7\\.4v3\\.3M8 5\\.2v\\.1"></path></svg>`;

beforeEach(() => {
  useViewer.setState({
    phase: 'ready', replay, index, horizon: replay.ticks.length, tick: 0, replayUrl: `/demo/${NAIVE}`, localFile: null, selection: null, playing: false, speed: 8,
    integrity: { chain: { ok: true, verdict: 'verified', fingerprint: 'f'.repeat(64) }, keyframes: { ok: true, checked: 60, warnings: [] } },
    // The replay is the gallery's own naive run: its bytes match the gallery's record.
    record: { state: 'match', entry: GALLERY_ENTRY },
  } as any);
});
afterEach(() => useViewer.setState({ pinned: null, phase: 'idle', replay: null, index: null, horizon: 0, tick: 0, replayUrl: null, localFile: null, integrity: { chain: null, keyframes: null }, record: { state: 'pending' } } as any));

describe('the simple top bar', () => {
  it('shows the friendly title, who played, the result pill and the short badge', () => {
    const html = markup(SimpleTopBar, { story });
    expect(html).toMatch(/data-testid="run-title" data-vouched="true" title="Scenario S-dev-disrupt-004">Breakdown day 4</);
    expect(html).toMatch(/data-testid="played-by" data-vouched="true" title="The program&#x27;s name in the replay: conveyorbench-naive">Played by: Naive program \(hand-written, ignores safety\)</);
    const failed: string[] = pins.replays[NAIVE].result.failed_objectives;
    // The pill's mark and the badge's shield are drawn (aria-hidden), the words carry the meaning; each mark is checked
    // by what it draws (Icons.test.ts pins every drawing), not only by the name it gives itself.
    expect(html).toMatch(new RegExp(`data-testid="goals-pill" data-met="${6 - failed.length}" data-total="6"[^>]*><svg class="ui-ico" data-icon="cross"[^>]*aria-hidden="true"><path d="M4\\.5 4\\.5l7 7M11\\.5 4\\.5l-7 7"></path></svg>${6 - failed.length} of 6 goals met<`));
    expect(html).toMatch(/class="s-pill bad"/);
    // A run that meets every goal gets the check mark and the green pill.
    const passed = markup(SimpleTopBar, { story: { ...story, pill: { ...story.pill, met: 6, allMet: true, text: 'All 6 goals met' } } });
    expect(passed).toMatch(/class="s-pill ok" data-testid="goals-pill" data-met="6" data-total="6"[^>]*><svg class="ui-ico" data-icon="check"[^>]*><path d="M3\.5 8\.5l3 3 6-7"><\/path><\/svg>All 6 goals met</);
    // The gallery's own replay: the one state that draws the check in the shield, with the words of what was compared.
    expect(html).toMatch(new RegExp(`class="badge badge-ok" data-testid="integrity-badge" data-ok="true" data-state="matches-record" title="This is byte-for-byte the file listed in this gallery\\. matches the gallery record \\(60 keyframes\\) — This is byte-for-byte the file listed in this gallery\\. The file&#x27;s own records agree with each other \\(hash chain ok\\)\\. fingerprint ffffffffffffffff…"><svg class="ui-ico" data-icon="shield"[^>]*aria-hidden="true"><path d="M8 1\\.8l5 1\\.9v3\\.9c0 3\\.1-2\\.1 5\\.4-5 6\\.6-2\\.9-1\\.2-5-3\\.5-5-6\\.6V3\\.7z"></path><path d="M5\\.7 8l1\\.6 1\\.6 3-3\\.2"></path></svg><span class="badge-word" data-testid="badge-word">Matches the gallery record</span></span>`));
    expect(html).toMatch(/data-testid="open-replay-file"[^>]*><svg[\s\S]*?<\/svg>Open file</);
    expect(html).toMatch(/<a class="btn ghost s-back" href="\/viewer\/"[^>]*><svg[\s\S]*?<\/svg>Gallery</);
    expect(html).toMatch(/data-testid="expert-view"[^>]*><svg[\s\S]*?<\/svg>Expert view</);
    expect(html).not.toMatch(/S1|S2|S-dev-disrupt-004</); // the scenario id is a hover, not a label
  });
  it('names a file opened from this computer and says what to expect while nothing is open', () => {
    useViewer.setState({ localFile: 'run.cbr.jsonl.gz', replayUrl: null, record: { state: 'local' } } as any);
    const local = markup(SimpleTopBar, { story });
    expect(local).toMatch(/data-testid="simple-local-file"[^>]*>run\.cbr\.jsonl\.gz</);
    // The same replay opened from disk: nothing vouches for its name, and the badge is the neutral one.
    expect(local).toMatch(/data-testid="played-by" data-vouched="false" title="This name is what the file says about itself\. Nothing here confirms who made the file or which program played\.">Played by: conveyorbench-naive \(as stated in the file\)</);
    expect(local).toMatch(new RegExp(`class="badge badge-neutral" data-testid="integrity-badge" data-ok="true" data-state="self-consistent"[^>]*>${INFO}<span class="badge-word" data-testid="badge-word">Self-consistent</span> <span class="badge-note" data-testid="badge-note">Local file: not checked against any record</span></span>`));
    useViewer.setState({ phase: 'loading', replay: null, index: null } as any);
    const loading = markup(SimpleTopBar, { story: null });
    expect(text(loading)).toContain('Opening the run…');
    // Before the checks have run, the badge draws a clock: no shield, no check mark.
    expect(loading).toMatch(new RegExp(`data-testid="integrity-badge" data-ok="pending" data-state="pending"[^>]*><svg class="ui-ico" data-icon="pending"[^>]*>${RING}<path d="M8 4\\.9V8l2 1\\.3"></path></svg><span class="badge-word" data-testid="badge-word">Checking…</span></span>`));
    useViewer.setState({ phase: 'error', error: 'Replay refused: x', refusal: { verdict: 'not run' } } as any);
    const html = markup(SimpleTopBar, { story: null });
    expect(text(html)).toContain('This run could not be opened');
    // A refusal before any check draws a dash in a ring; a check that ran and failed draws a cross in a ring and says so.
    expect(html).toMatch(new RegExp(`data-testid="integrity-badge" data-ok="false" data-state="not-checked"[^>]*><svg class="ui-ico" data-icon="unchecked"[^>]*>${RING}<path d="M5\\.6 8h4\\.8"></path></svg><span class="badge-word" data-testid="badge-word">Not checked<`));
    useViewer.setState({ refusal: { verdict: 'failed', check: 'hash chain', tick: 700 } } as any);
    expect(markup(SimpleTopBar, { story: null })).toMatch(new RegExp(`title="This file&#x27;s records do not agree with each other, so it is not shown\\. integrity: FAILED at tick 700 \\(hash chain\\) — Replay refused: x"><svg class="ui-ico" data-icon="broken"[^>]*>${RING}<path d="M6 6l4 4M10 6l-4 4"></path></svg><span class="badge-word" data-testid="badge-word">Inconsistent file<`));
  });
  it('says on the expert badge what the checks cover and what the file was compared with', () => {
    expect(text(markup(IntegrityBadge))).toBe('matches the gallery record (60 keyframes)');
    expect(markup(IntegrityBadge)).toContain('title="This is byte-for-byte the file listed in this gallery. The file&#x27;s own records agree with each other (hash chain ok). fingerprint ffffffffffffffff…"');
    useViewer.setState({ record: { state: 'local' } } as any);
    expect(text(markup(IntegrityBadge))).toBe('self-consistent (60 keyframes) · local file');
    expect(markup(IntegrityBadge)).toContain('title="Local file: not checked against any record. This file&#x27;s records agree with each other. That does not show who made it or that it was never edited. Hash chain ok. fingerprint ffffffffffffffff…"');
    useViewer.setState({ record: { state: 'not-gallery' } } as any);
    expect(text(markup(IntegrityBadge))).toBe('self-consistent (60 keyframes) · not a gallery file');
  });
});

describe('the key moments, score strip, caption and player', () => {
  it('lists the moments with the minute each jump lands in, and marks the current one', () => {
    useViewer.setState({ tick: 49 } as any);
    const html = markup(KeyMoments, { story });
    const rows = [...html.matchAll(/<button[^>]*data-testid="key-moment"[^>]*>/g)].map((m) => m[0]);
    expect(rows).toHaveLength(story.moments.length);
    expect(rows[0]).toMatch(/data-kind="safety" data-t="49" data-minute="1" data-selection="item:23"/);
    expect(rows[0]).toMatch(/class="s-m active"/);
    expect(rows.filter((r) => /active/.test(r))).toHaveLength(1);
    expect(text(html)).toContain('Key moments');
    expect(text(html)).toContain('0:49First safety break (17 in all)');
    expect(text(html)).toContain('60:00Shift ends: 3 of 6 goals met');
  });
  it('shows three numbers, red where the goal is missed', () => {
    const html = markup(ScoreStrip, { story });
    expect(html).toMatch(/data-testid="score-on_time_express" data-met="false"[^>]*><b>97\.6%<\/b><span>express on time<small>goal: at least 98%<\/small><\/span>/);
    expect(html).toMatch(/data-testid="score-missort" data-met="false"[^>]*><b>2\.6%<\/b><span>wrong chute<small>goal: at most 0\.5%<\/small><\/span>/);
    expect(html).toMatch(/data-testid="score-s1" data-met="false"[^>]*><b>17<\/b><span>safety breaks<small>goal: none<\/small><\/span>/);
    expect(html.match(/class="s-box bad"/g)).toHaveLength(3);
  });
  it('captions the playhead', () => {
    useViewer.setState({ tick: 49 } as any);
    const html = markup(Caption, { story });
    expect(html).toMatch(/^<div class="s-caption tone-safety" data-testid="caption" data-tone="safety" data-event-t="49" data-pinned="false" data-expanded="false" role="button" tabindex="0" title="Hazardous parcel #23 is on the Staff canteen bridge, a no-hazard zone\."/);
    expect(html).toContain('<small data-testid="caption-small">Minute 0:49 · safety break 1 of 17</small><div class="s-caption-text" data-testid="caption-text">Hazardous parcel #23 is on the Staff canteen bridge, a no-hazard zone.</div>');
    useViewer.setState({ tick: 300 } as any);
    expect(text(markup(Caption, { story }))).toMatch(/^Minute 5:00 · \d+ parcels in the building · all fine$/);
  });
  it('shows a clicked moment’s own caption at its tick, and the automatic one once the playhead moves', () => {
    const jam = story.moments.find((m) => m.kind === 'breakdown' && m.seekTo === 2172)!;
    useViewer.setState({ tick: 2172 } as any);
    expect(text(markup(Caption, { story }))).toMatch(/Hazardous parcel/);
    useViewer.getState().pin({ key: jam.key, seekTo: jam.seekTo, caption: jam.caption });
    const html = markup(Caption, { story });
    expect(html).toContain('data-pinned="true"');
    expect(text(html)).toBe('Minute 36:12 · breakdown 2 of 3Switch DV1 is jammed: it pushes every parcel the same way, whatever its destination.');
    useViewer.setState({ tick: 2173 } as any); // the pin stays in the store but no longer applies
    expect(markup(Caption, { story })).toContain('data-pinned="false"');
    useViewer.setState({ pinned: null } as any);
    // Without a pin, the selected switch makes the automatic rule prefer the jam over the safety break just before it.
    useViewer.setState({ tick: 2172, selection: { kind: 'node', id: 'DV1' } } as any);
    expect(text(markup(Caption, { story }))).toBe('Minute 36:12 · breakdown 2 of 3Switch DV1 is jammed: it pushes every parcel the same way, whatever its destination.');
    useViewer.setState({ selection: null } as any);
  });
  it('keeps the clicked row highlighted when another row shares its tick', () => {
    const truck = story.moments.find((m) => m.kind === 'truck')!;
    const late = story.moments.find((m) => m.kind === 'late')!;
    expect(truck.seekTo).toBe(late.seekTo);
    useViewer.setState({ tick: truck.seekTo } as any);
    const rows = (html: string) => [...html.matchAll(/<button[^>]*data-testid="key-moment"[^>]*>/g)].map((m) => m[0]);
    const automatic = rows(markup(KeyMoments, { story }));
    expect(automatic.filter((r) => /active/.test(r)).map((r) => /data-kind="(\w+)"/.exec(r)![1])).toEqual(['late']); // the last row at that tick
    useViewer.getState().pin({ key: truck.key, seekTo: truck.seekTo, caption: truck.caption });
    const pinnedRows = rows(markup(KeyMoments, { story }));
    useViewer.setState({ pinned: null } as any);
    expect(pinnedRows.filter((r) => /active/.test(r)).map((r) => /data-kind="(\w+)"/.exec(r)![1])).toEqual(['truck']);
    expect(pinnedRows.every((r) => /data-key="[^"]+"/.test(r))).toBe(true);
  });
  it('wraps any word and keeps the full text reachable: the stylesheet and the markup agree', () => {
    const css = readFileSync(path.join(fixturesDir, '..', 'src/ui/simple/simple.css'), 'utf8');
    expect(css).toMatch(/\.s-caption \{[^}]*overflow-wrap: anywhere/);
    expect(css).toMatch(/\.s-caption-text \{[^}]*-webkit-line-clamp/);
    expect(css).toMatch(/\.s-caption\.expanded/);
    expect(css).not.toMatch(/\.s-caption \{[^}]*pointer-events: none/); // a tap must reach it
    const long = { ...story, events: [...story.events] };
    const note = { t: 300, kind: 'note' as const, icon: 'note' as const, text: `The program says: “${'x'.repeat(200)}”`, tag: 'the program speaks', seq: 99999 };
    long.events.push(note);
    long.events.sort((a, b) => a.t - b.t || a.seq - b.seq);
    useViewer.setState({ tick: 300 } as any);
    const html = markup(Caption, { story: long });
    expect(html).toContain(`title="The program says: “${'x'.repeat(200)}”"`);
    expect(html).toContain('data-expanded="false"');
  });
  it('has a big play button, the dots, the minute readout and four speeds', () => {
    useViewer.setState({ tick: 419 } as any);
    const html = markup(SimplePlayer, { story });
    expect(html).toMatch(/data-testid="simple-play" aria-pressed="false"/);
    expect(html.match(/data-testid="bar-dot" data-kind="safety"/g)).toHaveLength(17);
    expect(html.match(/data-testid="bar-dot" data-kind="breakdown"/g)).toHaveLength(3);
    expect(html).toMatch(/data-testid="simple-clock">minute 7 of 60 · 8×</);
    expect([...html.matchAll(/data-speed="(\d+)"/g)].map((m) => m[1])).toEqual(['1', '4', '16', '64']);
    expect(html).toMatch(/data-testid="simple-scrub" aria-label="Where you are in the shift"/);
  });
});

describe('a clicked moment’s pin lives as long as its replay', () => {
  const rows = (html: string) => [...html.matchAll(/<button[^>]*data-testid="key-moment"[^>]*>/g)].map((m) => m[0]);
  const activeKinds = (html: string) => rows(html).filter((r) => /active/.test(r)).map((r) => /data-kind="(\w+)"/.exec(r)![1]);
  /** What a click on a key-moment row does. */
  const click = (m: (typeof story.moments)[number]) => {
    const s = useViewer.getState();
    s.pause();
    s.seek(m.seekTo);
    s.select(m.selection ?? null);
    s.pin({ key: m.key, seekTo: m.seekTo, caption: m.caption });
  };
  afterEach(() => useViewer.setState({ uiMode: 'simple', selection: null } as any));

  it('keeps the most delayed parcel’s caption and row across a switch to the expert view and back', () => {
    const late = story.moments.find((m) => m.kind === 'late')!;
    click(late);
    useViewer.getState().setUiMode('expert');
    useViewer.getState().setUiMode('simple');
    useViewer.getState().seek(late.seekTo); // the simple screen reapplies the address's tick: the same one
    expect(text(markup(Caption, { story }))).toBe(`${late.caption.small}${late.caption.text}`);
    expect(markup(Caption, { story })).toContain('data-pinned="true"');
    expect(activeKinds(markup(KeyMoments, { story }))).toEqual(['late']);
    useViewer.getState().seek(late.seekTo + 1);
    expect(markup(Caption, { story })).toContain('data-pinned="false"');
    expect(useViewer.getState().pinned).toBeNull();
  });

  it('does not carry a pin into another replay that stands at the same tick', () => {
    const nominal = parseReplay(gunzipSync(readFileSync(path.join(fixturesDir, 'engine-dev-nominal-001-safe_static.cbr.jsonl.gz'))).toString('utf8'));
    const nominalIndex = buildIndex(nominal);
    const nominalStory = storyFor(nominal, nominalIndex);
    useViewer.setState({ replay: nominal, index: nominalIndex, horizon: nominal.ticks.length, tick: 0 } as any);
    click(nominalStory.moments.find((m) => m.kind === 'start')!);
    expect(text(markup(Caption, { story: nominalStory }))).toContain('The shift starts');
    const crashed = parseReplay(gunzipSync(readFileSync(path.join(fixturesDir, 'engine-aborted-S-dev-nominal-001-crash-at-tick-0.cbr.jsonl.gz'))).toString('utf8'));
    const crashedIndex = buildIndex(crashed);
    const crashedStory = storyFor(crashed, crashedIndex);
    useViewer.setState({ replay: crashed, index: crashedIndex, horizon: crashed.ticks.length, tick: 0 } as any);
    expect(text(markup(Caption, { story: crashedStory }))).toMatch(/^Minute 0:00 · end of shiftThe run stopped early/);
    expect(markup(Caption, { story: crashedStory })).toContain('data-pinned="false"');
    expect(activeKinds(markup(KeyMoments, { story: crashedStory }))).toEqual(['end']);
  });

  it('is dropped when another replay starts loading or is refused', () => {
    click(story.moments[0]!);
    expect(useViewer.getState().pinned).not.toBeNull();
    useViewer.getState().refuseFile('two.cbr.jsonl.gz', 'one file at a time');
    expect(useViewer.getState().pinned).toBeNull();
  });
});

describe('the gallery and the entry a link points at', () => {
  it('counts outcomes per run, keeping unscored and synthetic entries out of both result filters', () => {
    const base = { title: '', description: '', scenario: 'S-dev-disrupt-004' };
    const pass = { ...base, file: 'p', goals: { met: 6, total: 6, failed: [] } };
    const fail = { ...base, file: 'f', goals: { met: 5, total: 6, failed: ['missort'] } };
    const other = { ...base, file: 'other' };
    const test = { ...pass, file: 'test', tags: ['synthetic'] };
    const empty = { ...base, file: 'empty', goals: { met: 0, total: 0, failed: [] } };
    const runs = [pass, fail, test, other, empty];
    const all = filteredGallery(runs, 'all');
    expect(all.counts).toEqual({ all: 4, pass: 1, fail: 1 });
    expect(all.days[0]?.runs).toEqual([pass, fail, other, empty]);
    expect(all.tests).toEqual([test]);
    expect(filteredGallery(runs, 'pass').days[0]?.runs).toEqual([pass]);
    expect(filteredGallery(runs, 'fail').days[0]?.runs).toEqual([fail]);
    expect(filteredGallery(runs, 'pass').tests).toEqual([]);
  });
  it('finds the gallery file of a demo link and nothing for other links', () => {
    expect(demoFileOf('/demo/engine-x.cbr.jsonl.gz', '/', 'http://site.example/')).toBe('engine-x.cbr.jsonl.gz');
    expect(demoFileOf('http://site.example/demo/engine-x.cbr.jsonl.gz', '/', 'http://site.example/')).toBe('engine-x.cbr.jsonl.gz');
    expect(demoFileOf('/viewer/demo/a%20b.cbr.jsonl.gz', '/viewer/', 'http://site.example/viewer/')).toBe('a b.cbr.jsonl.gz');
    expect(demoFileOf('/other/engine-x.cbr.jsonl.gz', '/', 'http://site.example/')).toBeNull();
    expect(demoFileOf('/demo/sub/engine-x.cbr.jsonl.gz', '/', 'http://site.example/')).toBeNull();
    expect(demoFileOf('/demo/', '/', 'http://site.example/')).toBeNull();
    expect(demoFileOf(null)).toBeNull();
  });
  it('introduces each run on its row: the table’s name with an AI or hand-written mark, or the gallery’s own label', () => {
    const ai: DemoEntry = { title: 'Claude Code', file: 'engine-dev-disrupt-004-claude-code.cbr.jsonl.gz', description: 'd', tags: ['engine', 'AI'], controller: 'claude-code-opus-5-5' };
    expect(markup(RunRow, { entry: ai })).toMatch(/data-testid="demo-player">Claude Code \(Opus 5\.5\)<\/b><span class="chip chip-ai"[^>]*>AI</);
    expect(markup(RunRow, { entry: { ...ai, controller: 'codex-gpt-6-1-sol', tags: [] } })).toMatch(/data-testid="demo-player">Codex CLI \(GPT-6\.1 Sol\)<\/b><span class="chip chip-ai"/);
    expect(markup(RunRow, { entry: { ...ai, controller: 'gpt-next' } })).toMatch(/data-testid="demo-player">gpt-next<\/b><span class="chip chip-ai"/);
    expect(markup(RunRow, { entry: { ...ai, controller: undefined, played_by: 'Our first AI contestant' } })).toMatch(/data-testid="demo-player">Our first AI contestant</);
    const naive: DemoEntry = { title: 'Naive', file: NAIVE, description: 'd', controller: 'conveyorbench-naive' };
    expect(markup(RunRow, { entry: naive })).toMatch(/data-testid="demo-player">Naive program<\/b><span class="g-hand"[^>]*>hand-written, ignores safety</);
    expect(markup(RunRow, { entry: naive })).not.toContain('chip-ai');
    expect(markup(RunRow, { entry: { title: 'A run', file: 'f', description: 'd' } })).toMatch(/data-testid="demo-player">A run</);
    expect(markup(RunRow, { entry: ai })).toMatch(/href="\?replay=%2Fdemo%2Fengine-dev-disrupt-004-claude-code\.cbr\.jsonl\.gz&amp;t=0"/);
    expect(renderToStaticMarkup(createElement(Gallery))).toContain('data-testid="gallery"');
  });
  it('says whether a run met every goal and names the missed goals, never what happened', () => {
    const run = (goals?: DemoEntry['goals']): DemoEntry => ({ title: 't', file: 'f', description: 'd', controller: 'conveyorbench-naive', ...(goals ? { goals } : {}) });
    const failed = run({ met: 3, total: 6, failed: ['on_time_express', 'missort', 's1'] });
    expect(resultOf(failed)).toEqual({ pass: false, text: '3 of 6 goals met', missed: 'Missed: express on time · wrong-chute limit · safety limit' });
    expect(markup(RunRow, { entry: failed })).toMatch(/class="g-run g-fail"[\s\S]*d="M4\.5 4\.5l7 7M11\.5 4\.5l-7 7"/); // a cross
    expect(text(markup(RunRow, { entry: failed }))).toBe('Naive programhand-written, ignores safetyMissed: express on time · wrong-chute limit · safety limit3 of 6 goals metWatch');
    const passed = run({ met: 6, total: 6, failed: [] });
    expect(resultOf(passed)).toEqual({ pass: true, text: 'All 6 goals met', missed: '' });
    expect(markup(RunRow, { entry: passed })).toMatch(/class="g-run g-pass"[\s\S]*d="M3\.5 8\.5l3 3 6-7"[\s\S]*data-pass="true">All 6 goals met<\/span>/); // a check mark
    expect(markup(RunRow, { entry: passed })).not.toContain('g-missed');
    // A crash before the first parcel misses the rate goals on empty populations: the row names goals, not incidents.
    const crashed = resultOf(run({ met: 1, total: 6, failed: ['status', 'on_time_express', 'on_time_standard', 'missort', 'refused'] }));
    expect(crashed?.missed).toBe('Missed: a full shift · express on time · standard on time · wrong-chute limit · turned-away limit');
    expect(crashed?.missed).not.toMatch(/late|wrong chutes|turned away\b(?! limit)|safety breaks|stopped/);
    expect(resultOf(run({ met: 4, total: 6, failed: ['status', 'mystery'] }))?.missed).toBe('Missed: a full shift · mystery');
    const empty = run({ met: 0, total: 0, failed: [] });
    expect(resultOf(empty)).toBeNull();
    expect(markup(RunRow, { entry: empty })).not.toContain('demo-result');
    expect(resultOf(run())).toBeNull();
    expect(markup(RunRow, { entry: run() })).toMatch(/class="g-run g-unknown"/);
    expect(markup(RunRow, { entry: run() })).not.toContain('demo-result');
  });
  it('has a name for every goal the summary card counts', () => {
    expect(goalsOf(index.summary, replay.header.objectives).map((g) => g.id).filter((id) => !GALLERY.goals[id])).toEqual([]);
  });
  it('reads the served index defensively: a malformed fact shows nothing instead of breaking the page', () => {
    const good = { title: 'g', file: 'g.cbr.jsonl.gz', description: 'd', tags: ['AI'], controller: 'c', scenario: 'S-dev-nominal-001', goals: { met: 6, total: 6, failed: [] }, thumb: { file: 'thumbs/g.jpg', t: 3, replay_sha256: 'a', sha256: 'b' } };
    expect(entriesOf({ replays: [good] })).toEqual([good]);
    const partial = entriesOf({ replays: [{ ...good, goals: { met: 3, total: 6 } }] })[0]!; // no list of missed goals
    expect(partial.goals).toBeUndefined();
    expect(markup(RunRow, { entry: partial })).toMatch(/class="g-run g-unknown"/);
    for (const goals of [{ met: 7, total: 6, failed: [] }, { met: 3, total: 6, failed: ['s1'] }, { met: -1, total: 6, failed: [] }, { met: 1.5, total: 6, failed: [] }, 'all', null]) {
      expect(entriesOf({ replays: [{ ...good, goals }] })[0]!.goals).toBeUndefined();
    }
    for (const thumb of [{ file: 'thumbs/g.jpg', t: 0.5, replay_sha256: 'a', sha256: 'b' }, { file: 'thumbs/g.jpg', t: 3, replay_sha256: 'a' }, { file: 7, t: 3, replay_sha256: 'a', sha256: 'b' }]) {
      expect(entriesOf({ replays: [{ ...good, thumb }] })[0]!.thumb).toBeUndefined();
    }
    const odd = entriesOf({ replays: [{ ...good, tags: 'AI', controller: 5, title: null }] })[0]!;
    expect([odd.tags, odd.controller, odd.title]).toEqual([undefined, undefined, '']);
    expect(entriesOf({ replays: [null, 7, { title: 'no file' }, { file: '' }, good] }).map((e) => e.file)).toEqual(['g.cbr.jsonl.gz']);
    for (const json of [null, [], { replays: 'x' }, 'index']) expect(() => entriesOf(json)).toThrow('no list of replays');
  });
  it('groups runs by day in order of first appearance; test replays and runs of no known day stand apart', () => {
    const e = (file: string, scenario?: string, tags?: string[]): DemoEntry => ({ title: file, file, description: '', ...(scenario ? { scenario } : {}), ...(tags ? { tags } : {}) });
    const s = sectionsOf([e('a', 'S-dev-disrupt-004'), e('b', 'S-dev-nominal-001'), e('c', 'S-dev-disrupt-004'), e('t', 'synth-small-001', ['synthetic']), e('u', 'S-dev-mystery-001'), e('v'), e('d', 'S-hidden-shift-disrupt-025')]);
    expect(s.days.map((d) => [d.day.title, d.runs.map((r) => r.file)])).toEqual([['Breakdown day 4', ['a', 'c']], ['Normal day 1', ['b']], ['Breakdown day 25', ['d']]]);
    expect(s.tests.map((r) => r.file)).toEqual(['t']);
    expect(s.others.map((r) => r.file)).toEqual(['u', 'v']);
    // a test replay stays a test replay even when its id reads like a day
    expect(sectionsOf([e('x', 'S-dev-disrupt-004', ['synthetic'])]).tests.map((r) => r.file)).toEqual(['x']);
  });
  it('shows a day’s plant from its first pictured run and says whose run and when; an unseen, unusual day says so', () => {
    const thumb = (file: string, t: number) => ({ file: `thumbs/${file}.jpg`, t, replay_sha256: '0'.repeat(64), sha256: '1'.repeat(64) });
    const runs: DemoEntry[] = [
      { title: 'n', file: 'n.cbr.jsonl.gz', description: '', controller: 'conveyorbench-naive' },
      { title: 'c', file: 'c.cbr.jsonl.gz', description: '', controller: 'codex-gpt-6-1-sol', thumb: thumb('c', 2074) },
      { title: 's', file: 's.cbr.jsonl.gz', description: '', controller: 'claude-code-sonnet-5-5', thumb: thumb('s', 60) },
    ];
    const group = sectionsOf(runs.map((r) => ({ ...r, scenario: 'S-hidden-shift-disrupt-025' }))).days[0]!;
    const html = markup(DaySection, { group });
    expect(html).toContain('href="?replay=%2Fdemo%2Fc.cbr.jsonl.gz&amp;t=2074" data-testid="day-preview"');
    expect(html).toMatch(/<img src="\/demo\/thumbs\/c\.jpg" alt="The plant on Breakdown day 25 during Codex CLI \(GPT-6\.1 Sol\)&#x27;s run, minute 34:34"/);
    expect(html).toMatch(/<figcaption>Codex CLI \(GPT-6\.1 Sol\), minute 34:34<\/figcaption>/);
    expect(html).toMatch(/data-testid="day-title">Breakdown day 25</);
    expect(html).toMatch(/title="This plant is drawn from wider ranges[^"]*">Unusual layout</);
    expect(html).toMatch(/title="From the hidden set: the AIs never saw this day[^"]*">Unseen day</);
    expect(html).toContain('Things go wrong: switches can jam, and belts can break down or close for planned repairs.');
    expect(text(html)).toContain('The AIs never saw this day while they wrote their programs. Its plant is drawn from wider ranges than the practice days.');
    expect(html.match(/data-testid="demo-card"/g)).toHaveLength(3);
    expect(html).toMatch(/class="g-run g-unknown shown"[^>]*data-file="c\.cbr\.jsonl\.gz"/);
    const practice = markup(DaySection, { group: sectionsOf(runs.map((r) => ({ ...r, scenario: 'S-dev-nominal-001' }))).days[0]! });
    expect(practice).not.toMatch(/Unusual layout|Unseen day|never saw|wider ranges/);
    const undocumented = markup(DaySection, { group: sectionsOf(runs.map((r) => ({ ...r, scenario: 'S-dev-shift-nominal-001' }))).days[0]! });
    expect(undocumented).toMatch(/data-testid="day-title">Normal day 1 \(dev-shift\)</);
    expect(undocumented).not.toMatch(/Unusual layout|Unseen day|never saw|wider ranges/);
    const unpictured = markup(DaySection, { group: sectionsOf([{ ...runs[0]!, scenario: 'S-dev-nominal-001' }]).days[0]! });
    expect(unpictured).toContain('class="g-pic-empty"');
    expect(unpictured).not.toContain('<img');
  });
});

describe('the picture key on the simple screen', () => {
  it('is a collapsed "What do the colours mean?" box with plain entries and no engineering notes', () => {
    useViewer.setState({ uiMode: 'simple', colorMode: 'status' } as any);
    const html = markup(Legend);
    expect(html).toMatch(/<details class="scene-key scene-key-simple"[^>]*><summary[^>]*>What do the colours mean\?/);
    expect(html).not.toMatch(/<details[^>]* open/);
    for (const entry of ['Hazardous · striped wrap', 'Heavy · squat box', 'Express · twin bands', 'Late · red rim', 'Wrong destination · pink rim', 'Broken, stuck or blocked', 'Locked for maintenance']) expect(text(html)).toContain(entry);
    expect(text(html)).toContain('Drag to turn the view · scroll to zoom');
    expect(text(html)).not.toMatch(/hues|disambiguate|Diverter decision|Floor stripes|parcel numbers identify/);
    useViewer.setState({ uiMode: 'expert' } as any);
    expect(markup(Legend)).toMatch(/<summary[^>]*>Visual key/);
    useViewer.setState({ uiMode: 'simple' } as any);
  });
  it('fits above the caption and scrolls, however tall its entries are (a phone with destination colours)', () => {
    const css = readFileSync(path.join(fixturesDir, '..', 'src/ui/simple/simple.css'), 'utf8');
    const rule = /\.viewer\.simple \.scene-key-simple \{([^}]*)\}/.exec(css)?.[1] ?? '';
    expect(rule).toMatch(/max-height: [^;]*var\(--s-caption-h/); // bounded by the room the caption leaves
    expect(rule).toMatch(/overflow-y: auto/);
    // The caption measures itself for that bound.
    const caption = readFileSync(path.join(fixturesDir, '..', 'src/ui/simple/Caption.tsx'), 'utf8');
    expect(caption).toMatch(/setProperty\('--s-caption-h'/);
  });
  it('is not hidden by the simple stylesheet', () => {
    const css = readFileSync(path.join(fixturesDir, '..', 'src/ui/simple/simple.css'), 'utf8');
    expect(css).not.toMatch(/\.viewer\.simple \.scene-key[^{]*\{[^}]*display: none/);
    expect(css).toMatch(/\.viewer\.simple \.scene-key-simple \{/);
  });
});
