import { afterEach, describe, expect, it, vi } from 'vitest';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { buildIndex, type TimelineEvent } from '../replay/derive';
import { BUDGETS } from '../replay/limits';
import { parseReplay } from '../replay/parse';
import { loadFixtureText } from '../replay/test-util';
import { barDots, storyFor, type BarDot } from '../story';
import { useViewer } from '../store';
import { historyWindow, laneMarkers } from './drawBudget';
import { LoadingOverlay } from './LoadingOverlay';
import { SimplePlayer } from './simple/SimplePlayer';
import { Timeline } from './Timeline';

/**
 * Audit IN-04, the page's side: a replay within its parse budgets can still hold far more events than the page should
 * draw. The timeline, the progress bar and the inspector draw a bounded number of nodes, and say so when they group.
 */
vi.mock('../store', async (original) => {
  const actual = await original<typeof import('../store')>();
  return { ...actual, useViewer: Object.assign((select: any) => select(actual.useViewer.getState()), actual.useViewer) };
});
vi.stubGlobal('location', { pathname: '/viewer/', search: '', href: 'http://site.example/viewer/' });

const text = loadFixtureText('synth-small-001.cbr.jsonl');
const event = (id: number, t: number, severity: TimelineEvent['severity'] = 'info', kind: TimelineEvent['kind'] = 'note'): TimelineEvent => ({ id, t, kind, severity, label: `event ${id}` });
const count = (html: string, testid: string) => html.split(`data-testid="${testid}"`).length - 1;

afterEach(() => {
  useViewer.setState({ phase: 'idle', replay: null, index: null, horizon: 0, tick: 0, error: null, refusal: null, localFile: null, replayUrl: null } as any);
  delete (globalThis as any).Worker;
});

describe('timeline markers per lane', () => {
  it('draws one marker per event up to the budget', () => {
    const events = Array.from({ length: BUDGETS.timelineMarkers }, (_, i) => event(i, i));
    const lane = laneMarkers(events, 3599);
    expect([lane.markers.length, lane.grouped, lane.total]).toEqual([400, false, 400]);
    expect(lane.markers[7]).toEqual({ key: 'e7', t: 7, kind: 'note', severity: 'info', title: 't=7: event 7', count: 1, event: events[7] });
  });
  it('groups by stretch of time from one event over the budget, never drawing more than the budget', () => {
    const events = Array.from({ length: BUDGETS.timelineMarkers + 1 }, (_, i) => event(i, i));
    const lane = laneMarkers(events, 3599);
    expect(lane.grouped).toBe(true);
    expect(lane.markers.length).toBeLessThanOrEqual(BUDGETS.timelineMarkers);
    expect(lane.markers.reduce((n, m) => n + m.count, 0)).toBe(401); // every event is in exactly one group
    for (const n of [401, 5000, 200000]) {
      const many = laneMarkers(Array.from({ length: n }, (_, i) => event(i, i % 3600)), 3599);
      expect(many.markers.length, String(n)).toBeLessThanOrEqual(BUDGETS.timelineMarkers);
      expect(many.markers.reduce((sum, m) => sum + m.count, 0), String(n)).toBe(n);
    }
  });
  it('draws a group as its most severe event, the earliest among equals, and says what it stands for', () => {
    const events = [event(0, 0), event(1, 1, 'warn', 'fault'), event(2, 2, 's1', 's1'), event(3, 3, 's1', 's1'), event(4, 4, 's2', 's2'), event(5, 20), event(6, 21)];
    const lane = laneMarkers(events, 39, 4); // four stretches of ten ticks
    expect(lane.markers.map((m) => [m.t, m.kind, m.count])).toEqual([[2, 's1', 5], [20, 'note', 2]]);
    expect(lane.markers[0]!.event).toBe(events[2]);
    expect(lane.markers[0]!.title).toBe('t=0–9: 5 events grouped; drawn as the most severe one (t=2: event 2)');
  });
});

describe('the expert timeline', () => {
  const replay = parseReplay(text);
  it('draws every event of an ordinary replay and says nothing about grouping', () => {
    const index = buildIndex(replay);
    useViewer.setState({ phase: 'ready', replay, index, horizon: replay.ticks.length, tick: 0 } as any);
    const html = renderToStaticMarkup(createElement(Timeline));
    expect(count(html, 'timeline-marker')).toBe(index.events.filter((e) => e.kind !== 'end').length);
    expect(html).not.toContain('timeline-note');
  });
  it('draws at most the budget per lane for a replay with 30,000 recorded notes, and says what it grouped and left out', () => {
    const edited = parseReplay(text);
    for (const tick of edited.ticks) tick.act.ok = [...tick.act.ok, ...Array.from({ length: 9 }, (_, i) => [100 + i, { op: 'note', text: `n${i}` }])] as never;
    const index = buildIndex(edited);
    expect(index.events.length).toBe(BUDGETS.timelineEvents + 1);
    expect(index.eventsOmitted).toBeGreaterThan(10000);
    useViewer.setState({ phase: 'ready', replay: edited, index, horizon: edited.ticks.length, tick: 0 } as any);
    const html = renderToStaticMarkup(createElement(Timeline));
    expect(count(html, 'timeline-marker')).toBeLessThanOrEqual(4 * BUDGETS.timelineMarkers);
    const note = /data-testid="timeline-note">([^<]*)</.exec(html)![1] as string;
    expect(note).toMatch(/^Grouped by time \(a marker stands for every event in its stretch\): controller: \d+ events drawn as \d+ markers\. \d+ later events are not drawn \(the timeline keeps the first 20000\); counts and goals cover the whole run\.$/);
    expect(note).toContain(`${index.eventsOmitted} later events are not drawn`);
  });
});

describe('the simple screen\'s progress bar', () => {
  const dot = (t: number, kind: BarDot['kind'] = 'safety'): BarDot => ({ t, kind, caption: { text: `at ${t}` } as never });
  it('draws every dot up to the budget', () => {
    const dots = Array.from({ length: BUDGETS.barDots }, (_, i) => dot(i * 10));
    expect(barDots(dots, 3600)).toEqual(dots);
  });
  it('groups by stretch of time and kind from one dot over the budget, and each kept dot says how many more it stands for', () => {
    const dots = [...Array.from({ length: BUDGETS.barDots }, (_, i) => dot(i)), dot(3000, 'breakdown')];
    const drawn = barDots(dots, 3600);
    expect(drawn.length).toBeLessThanOrEqual(BUDGETS.barDots);
    expect(drawn.reduce((n, d) => n + 1 + (d.more ?? 0), 0)).toBe(301);
    expect(drawn.at(-1)).toMatchObject({ t: 3000, kind: 'breakdown' }); // a kind is never swallowed by the other
    expect(drawn[0]).toMatchObject({ t: 0, kind: 'safety', more: 23 }); // 3600 ticks in 150 stretches of 24
    for (const n of [301, 5000, 100000]) expect(barDots(Array.from({ length: n }, (_, i) => dot(i % 3600, i % 2 ? 'safety' : 'breakdown')), 3600).length, String(n)).toBeLessThanOrEqual(BUDGETS.barDots);
  });
  it('renders a bounded number of dots for a run with 5,000 safety breaks, with the grouping in the hover', () => {
    const replay = parseReplay(text);
    const story = storyFor(replay, buildIndex(replay));
    const flood = { ...story, dots: barDots(Array.from({ length: 5000 }, (_, i) => dot(i % 3600)), 3600) };
    useViewer.setState({ phase: 'ready', replay, horizon: replay.ticks.length, tick: 0, playing: false, speed: 4 } as any);
    const html = renderToStaticMarkup(createElement(SimplePlayer, { story: flood } as never));
    expect(count(html, 'bar-dot')).toBeLessThanOrEqual(BUDGETS.barDots);
    expect(html).toMatch(/title="0:00 · safety break \(and \d+ more close by\)" data-more="\d+"/);
  });
});

describe('inspector history rows', () => {
  const entries = (n: number) => Array.from({ length: n }, (_, i) => ({ t: i, text: `e${i}` }));
  it('lists everything up to the budget', () => {
    const all = entries(BUDGETS.historyRows);
    expect(historyWindow(all, 0)).toEqual({ rows: all, before: 0, after: 0 });
  });
  it('lists the budget around the playhead from one entry over it, and counts the rest', () => {
    const all = entries(BUDGETS.historyRows + 1);
    expect(historyWindow(all, 0)).toMatchObject({ before: 0, after: 1 });
    expect(historyWindow(all, 0).rows).toHaveLength(400);
    const many = entries(10000);
    const middle = historyWindow(many, 5000);
    expect([middle.rows.length, middle.before, middle.after, middle.rows[0]!.t, middle.rows.at(-1)!.t]).toEqual([400, 4801, 4799, 4801, 5200]);
    expect(historyWindow(many, 99999)).toMatchObject({ before: 9600, after: 0 });
  });
});

describe('an over-budget file is refused with a message that names the limit', () => {
  // The real worker code runs here in node: it talks to its owner through `self`.
  const posted: any[] = [];
  const fakeSelf: any = { postMessage: (message: unknown) => posted.push(message), onmessage: null };
  class FakeWorker {
    static latest: FakeWorker;
    onmessage: ((ev: { data: unknown }) => void) | null = null;
    onerror: unknown = null;
    constructor() {
      FakeWorker.latest = this;
    }
    postMessage() {}
    terminate() {}
  }
  it('a tick with 10,002 rejected actions: no replay is published, and the screen says why', async () => {
    vi.stubGlobal('self', fakeSelf);
    await import('../replay/worker');
    const records = text.trim().split('\n').map((line) => JSON.parse(line));
    records[2].act.rej = Array.from({ length: BUDGETS.actionsPerTick + 1 }, (_, i) => [i, 'E_SCHEMA', null]);
    const file = new File([records.map((r) => JSON.stringify(r)).join('\n')], 'flood.cbr.jsonl');
    fakeSelf.onmessage({ data: { type: 'file', file } });
    await vi.waitFor(() => expect(posted.some((m) => m.type === 'done' || m.type === 'error')).toBe(true), { timeout: 60000 });
    const message = posted.find((m) => m.type === 'done' || m.type === 'error');
    expect(message).toEqual({ type: 'error', message: 'line 3: tick 1 records 10002 actions; the viewer opens at most 10001 per tick', verification: { verdict: 'not run' } });

    vi.stubGlobal('Worker', FakeWorker);
    useViewer.getState().loadFile(file);
    FakeWorker.latest.onmessage?.({ data: message });
    expect(useViewer.getState()).toMatchObject({ phase: 'error', replay: null, index: null });
    const overlay = renderToStaticMarkup(createElement(LoadingOverlay)).replace(/<[^>]+>/g, ' ');
    expect(overlay).toContain('Could not load replay');
    expect(overlay).toContain('Replay refused: line 3: tick 1 records 10002 actions; the viewer opens at most 10001 per tick');
  });
});
