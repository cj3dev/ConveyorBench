import { describe, expect, it, vi } from 'vitest';
import { gzipSync } from 'node:zlib';
import { buildIndex } from './derive';
import { BUDGETS, LIMITS, checkHeaderBudget, checkTickBudget, scanJson } from './limits';
import { parseReplay, parseReplayStream } from './parse';
import { initialState } from './reconstruct';
import { loadFixtureText } from './test-util';

/**
 * Audit IN-04: the viewer's limits counted bytes, and a few kB of gzip became hundreds of MB of objects, hundreds of
 * thousands of timeline events and as many DOM nodes. These tests pin the budgets on parsed values, each at its boundary:
 * the largest input that is accepted and the smallest that is refused.
 */
const text = loadFixtureText('synth-small-001.cbr.jsonl');
const rs = () => text.trim().split('\n').map((s) => JSON.parse(s));
const encode = (records: unknown[]) => records.map((r) => JSON.stringify(r)).join('\n');
const rejections = (n: number, body: unknown = null) => Array.from({ length: n }, (_, i) => [i, 'E_SCHEMA', body]);

describe('the budgets are the documented ones', () => {
  it('pins every budget on parsed values', () => {
    expect(BUDGETS).toEqual({
      lineValues: 200000, fileValues: 8000000, actionsPerTick: 10001, rejectionBodyBytes: 1024, notesPerTick: 5, rejectionsPerFile: 200000,
      destinations: 1000, trucks: 5000, zones: 1000, timelineEvents: 20000, rejectionEventsPerTick: 3, timelineMarkers: 400, barDots: 300, historyRows: 400,
    });
    expect(Object.isFrozen(BUDGETS)).toBe(true);
  });
  it('leaves room for the replays the viewer ships: the largest record and file use a few percent of the budget', () => {
    const lines = text.trim().split('\n');
    const counts = lines.map((line) => scanJson(line));
    expect(Math.max(...counts)).toBeLessThan(BUDGETS.lineValues / 20);
    expect(counts.reduce((a, b) => a + b, 0)).toBeLessThan(BUDGETS.fileValues / 20);
  });
});

describe('values are counted before anything is parsed', () => {
  it('counts every container, string (keys included), number and literal once', () => {
    expect(scanJson('{"a":[1,"x",true,null,false,{"b":-0}]}')).toBe(11);
    expect(scanJson('[]')).toBe(1);
    expect(scanJson('"t f n [1,2] \\" {} true"')).toBe(1); // nothing inside a string is counted
    expect(scanJson('{"true":"null","false":[]}')).toBe(5);
  });
  it('accepts exactly the budget and refuses one value more, in one record', () => {
    const array = (values: number) => `[${Array(values - 1).fill('0').join(',')}]`; // the array itself is one value
    expect(scanJson(array(BUDGETS.lineValues))).toBe(BUDGETS.lineValues);
    expect(() => scanJson(array(BUDGETS.lineValues + 1))).toThrow('value count limit exceeded: more than 200000 JSON values in one record');
    const nested = (objects: number) => `[${Array(objects).fill('{}').join(',')}]`; // the audit's shape: one line of {}
    expect(scanJson(nested(BUDGETS.lineValues - 1))).toBe(BUDGETS.lineValues);
    expect(() => scanJson(nested(BUDGETS.lineValues))).toThrow(/value count limit exceeded/);
  });
  it('refuses a record over the budget before JSON.parse is called on it', () => {
    const parse = vi.spyOn(JSON, 'parse');
    try {
      const line = `{"type":"tick","x":[${Array(BUDGETS.lineValues).fill('{}').join(',')}]}`;
      expect(() => parseReplay(`${text.split('\n')[0]}\n${line}`)).toThrow(/line 2: value count limit exceeded: more than 200000 JSON values in one record/);
      expect(parse.mock.calls.some(([source]) => source === line)).toBe(false);
    } finally {
      parse.mockRestore();
    }
  });
  it('accepts a replay of exactly the file budget and refuses one value more (lowered budgets)', async () => {
    const lines = text.trim().split('\n');
    const counts = lines.map((line) => scanJson(line));
    const total = counts.reduce((a, b) => a + b, 0);
    const largest = Math.max(...counts);
    expect(parseReplay(text, undefined, { fileValues: total }).ticks.length).toBeGreaterThan(0);
    expect(() => parseReplay(text, undefined, { fileValues: total - 1 })).toThrow(new RegExp(`line ${lines.length}: value count limit exceeded: more than ${total - 1} JSON values in the replay`));
    expect(parseReplay(text, undefined, { lineValues: largest }).ticks.length).toBeGreaterThan(0);
    expect(() => parseReplay(text, undefined, { lineValues: largest - 1 })).toThrow(/value count limit exceeded: more than \d+ JSON values in one record/);
    // The streaming entry point (files and links) enforces the same budgets.
    const stream = () => new Blob([new Uint8Array(gzipSync(text))]).stream();
    expect((await parseReplayStream(stream(), { fileValues: total })).ticks.length).toBeGreaterThan(0);
    await expect(parseReplayStream(stream(), { fileValues: total - 1 })).rejects.toThrow(/JSON values in the replay/);
    // A caller cannot raise a production budget.
    expect(() => parseReplay(`${lines[0]}\n{"type":"tick","x":[${Array(BUDGETS.lineValues).fill('0').join(',')}]}`, undefined, { lineValues: 10 * BUDGETS.lineValues })).toThrow(/more than 200000 JSON values/);
  });
});

describe('the free-form parts of a tick are bounded', () => {
  it('accepts 10,001 recorded actions in one tick and refuses 10,002 (the audit\'s 209,616 rejections in one tick)', () => {
    const records = rs();
    records[2].act.rej = rejections(BUDGETS.actionsPerTick);
    expect(parseReplay(encode(records)).ticks[1]!.act.rej).toHaveLength(10001);
    records[2].act.rej = rejections(BUDGETS.actionsPerTick + 1);
    expect(() => parseReplay(encode(records))).toThrow('line 3: tick 1 records 10002 actions; the viewer opens at most 10001 per tick');
    // Accepted and rejected actions share the budget.
    const accepted = records[1].act.ok.length;
    expect(accepted).toBeGreaterThan(0);
    records[1].act.rej = rejections(BUDGETS.actionsPerTick - accepted);
    records[2].act.rej = [];
    expect(() => parseReplay(encode(records))).not.toThrow();
    records[1].act.rej = rejections(BUDGETS.actionsPerTick - accepted + 1);
    expect(() => parseReplay(encode(records))).toThrow(/tick 0 records 10002 actions/);
  });
  it('accepts a rejected action\'s body of 1024 canonical bytes and refuses 1025, counting bytes, not characters', () => {
    const tick = (body: unknown) => ({ t: 7, act: { ok: [], rej: [[0, 'E_SCHEMA', body]] }, note: [] });
    const body = (n: number, c = 'x') => ({ op: c.repeat(n) }); // {"op":"…"} is 9 bytes around the text
    expect(checkTickBudget(tick(body(1015)))).toBe(1);
    expect(() => checkTickBudget(tick(body(1016)))).toThrow("tick 7: a rejected action's body is 1025 bytes; the format allows at most 1024");
    expect(checkTickBudget(tick(body(507, 'é')))).toBe(1); // 9 + 1014 bytes
    expect(() => checkTickBudget(tick(body(508, 'é')))).toThrow(/1025 bytes/); // 517 characters
    expect(checkTickBudget(tick(null))).toBe(1); // a body too large to record is null
    // The audit's first shape: one body of two million empty objects (here 600: 1,801 bytes).
    const records = rs();
    records[2].act.rej = [[0, 'E_SCHEMA', Array(600).fill({})]];
    expect(() => parseReplay(encode(records))).toThrow(/line 3: tick 1: a rejected action's body is 1801 bytes; the format allows at most 1024/);
    records[2].act.rej = [[0, 'E_SCHEMA', body(1015)]];
    expect(() => parseReplay(encode(records))).not.toThrow();
  });
  it('accepts 5 notes in one tick and refuses 6', () => {
    const records = rs();
    records[2].note = Array(5).fill(['hello', null]);
    expect(parseReplay(encode(records)).ticks[1]!.note).toHaveLength(5);
    records[2].note = Array(6).fill(['hello', null]);
    expect(() => parseReplay(encode(records))).toThrow('line 3: tick 1 records 6 notes; the viewer opens at most 5 per tick');
  });
  it('accepts the file budget of rejected actions and refuses one more (lowered budget)', () => {
    const records = rs();
    const before = records.filter((r) => r.type === 'tick').reduce((n, r) => n + r.act.rej.length, 0);
    records[2].act.rej = rejections(40);
    records[3].act.rej = rejections(60);
    expect(() => parseReplay(encode(records), undefined, { rejectionsPerFile: before + 100 })).not.toThrow();
    expect(() => parseReplay(encode(records), undefined, { rejectionsPerFile: before + 99 })).toThrow(/the replay records more than \d+ rejected actions; the viewer does not open it/);
  });
});

describe('the header lists are bounded like nodes and segments', () => {
  const header = () => rs()[0];
  const many = <T extends { id: string }>(one: T, n: number, prefix: string): T[] => Array.from({ length: n }, (_, i) => ({ ...one, id: `${prefix}${i}` }));
  it('accepts 1,000 destinations and refuses 1,001', () => {
    const h = header();
    h.destinations = many(h.destinations[0], 1000, 'D');
    expect(() => checkHeaderBudget(h)).not.toThrow();
    h.destinations = many(h.destinations[0], 1001, 'D');
    expect(() => checkHeaderBudget(h)).toThrow('header budget exceeded: more than 1000 destinations');
  });
  it('accepts 5,000 trucks and refuses 5,001', () => {
    const h = header();
    h.trucks = Array.from({ length: 5000 }, (_, i) => ({ ...h.trucks[0], index: i }));
    expect(() => checkHeaderBudget(h)).not.toThrow();
    h.trucks.push({ ...h.trucks[0], index: 5000 });
    expect(() => checkHeaderBudget(h)).toThrow('header budget exceeded: more than 5000 trucks');
  });
  it('accepts 1,000 zones and refuses 1,001', () => {
    const h = header();
    h.layout.zones = many(h.layout.zones[0], 1000, 'Zone');
    h.layout.segments = h.layout.segments.map((s: any) => ({ ...s, zone: 'Zone0' }));
    expect(() => checkHeaderBudget(h)).not.toThrow();
    h.layout.zones = many(h.layout.zones[0], 1001, 'Zone');
    expect(() => checkHeaderBudget(h)).toThrow('layout entity budget exceeded: more than 1000 zones');
  });
  it('is enforced when a replay is parsed and when a state is built from a header directly', () => {
    const records = rs();
    records[0].layout.zones = many(records[0].layout.zones[0], 1001, 'Zone');
    expect(() => parseReplay(encode(records))).toThrow(/line 1: layout entity budget exceeded: more than 1000 zones/);
    const h = header();
    h.trucks = Array.from({ length: 5001 }, (_, i) => ({ ...h.trucks[0], index: i }));
    expect(() => initialState(h)).toThrow(/more than 5000 trucks/);
  });
});

describe('the index keeps a bounded number of timeline events', () => {
  const replay = parseReplay(text);
  const full = buildIndex(replay);
  it('keeps every event of a replay within the budget', () => {
    expect(full.eventsOmitted).toBe(0);
    expect(full.events.length).toBeLessThan(BUDGETS.timelineEvents);
    expect(full.events.at(-1)!.kind).toBe('end');
  });
  it('keeps exactly the budget and the end of the replay, counts the rest, and leaves counters and goals whole', () => {
    const recorded = full.events.length - 1; // without the end event
    const atBudget = buildIndex(replay, { timelineEvents: recorded, rejectionEventsPerTick: 3 });
    expect([atBudget.events.length, atBudget.eventsOmitted]).toEqual([recorded + 1, 0]);
    const over = buildIndex(replay, { timelineEvents: recorded - 1, rejectionEventsPerTick: 3 });
    expect([over.events.length, over.eventsOmitted]).toEqual([recorded, 1]);
    expect(over.events.at(-1)!.kind).toBe('end');
    const tiny = buildIndex(replay, { timelineEvents: 10, rejectionEventsPerTick: 3 });
    expect([tiny.events.length, tiny.eventsOmitted]).toEqual([11, recorded - 10]);
    expect(tiny.events.slice(0, 10)).toEqual(full.events.slice(0, 10)); // the earliest ones are the ones kept
    for (const index of [atBudget, over, tiny]) expect(index.summary).toEqual(full.summary);
  });
  it('tells a tick that rejects more than three actions as one event, and counts every rejection', () => {
    const edited = parseReplay(text);
    const before = full.summary.rejections;
    edited.ticks[1]!.act.rej = rejections(3) as never;
    edited.ticks[2]!.act.rej = rejections(4, { op: 'route' }) as never;
    const index = buildIndex(edited);
    expect(index.events.filter((e) => e.kind === 'rejection' && e.t === 1).map((e) => e.label)).toEqual(['action #0 (?) rejected: E_SCHEMA', 'action #1 (?) rejected: E_SCHEMA', 'action #2 (?) rejected: E_SCHEMA']);
    expect(index.events.filter((e) => e.kind === 'rejection' && e.t === 2).map((e) => e.label)).toEqual(['4 actions rejected (the first: #0 (route): E_SCHEMA)']);
    expect(index.summary.rejections).toBe(before + 7);
    // 10,001 rejections in each of ten ticks: ten events, not 100,010.
    for (let t = 10; t < 20; t++) edited.ticks[t]!.act.rej = rejections(BUDGETS.actionsPerTick) as never;
    const flood = buildIndex(edited);
    expect(flood.events.filter((e) => e.kind === 'rejection' && e.t >= 10 && e.t < 20)).toHaveLength(10);
    expect(flood.summary.rejections).toBe(before + 7 + 100010);
  });
  it('shows only a string as a rejected action\'s op: any other value is "?" and nothing throws', () => {
    const edited = parseReplay(text);
    const bare = Object.assign(Object.create(null), { op: Object.create(null) });
    edited.ticks[1]!.act.rej = [[0, 'E_SCHEMA', bare], [1, 'E_SCHEMA', { op: ['route'] }], [2, 'E_SCHEMA', ['op']]] as never;
    expect(buildIndex(edited).events.filter((e) => e.kind === 'rejection' && e.t === 1).map((e) => e.label)).toEqual(['action #0 (?) rejected: E_SCHEMA', 'action #1 (?) rejected: E_SCHEMA', 'action #2 (?) rejected: E_SCHEMA']);
  });
});

describe('the byte limits are unchanged', () => {
  it('still pins them', () => {
    expect(LIMITS).toEqual({ compressed: 33554432, decompressed: 268435456, line: 4194304, records: 50000, depth: 64, deadlineMs: 60000 });
  });
});
