import { readFileSync } from 'node:fs';
import path from 'node:path';
import { gunzipSync } from 'node:zlib';
import { describe, expect, it } from 'vitest';
import { buildIndex, percentText } from '../replay/derive';
import { applyTick, initialState, type PlantState } from '../replay/reconstruct';
import type { StoryEvents, StoryKind } from './events';
import { parseReplay } from '../replay/parse';
import { fixturesDir, loadFixtureText } from '../replay/test-util';
import {
  CAPTION_HOLD, CAPTION_WINDOW, MAX_MOMENTS, MIN_MOMENTS, buildStory, captionAt, clock, duration, eventAt, keyMoments, minuteOf, minuteReadout, ongoingAt, ordinal, playedBy, playedByLine, playerOf, dayOf,
  runTitle, shiftMinutes, storyFor, type Story,
} from './index';
import type { Selection } from '../store';

const viewerRoot = path.join(fixturesDir, '..');
const pins = JSON.parse(readFileSync(path.join(fixturesDir, 'scorer-results.json'), 'utf8'));
const gz = (file: string) => parseReplay(gunzipSync(readFileSync(file)).toString('utf8'));
const story = (replay: ReturnType<typeof parseReplay>) => {
  const index = buildIndex(replay);
  return { replay, index, story: buildStory(replay, index) };
};
const synth = story(parseReplay(loadFixtureText('synth-small-001.cbr.jsonl')));
const naive = story(gz(path.join(viewerRoot, 'public/demo/engine-dev-disrupt-004-naive.cbr.jsonl.gz')));
const noop = story(gz(path.join(viewerRoot, 'public/demo/engine-dev-disrupt-004-noop.cbr.jsonl.gz')));
const nominal = story(gz(path.join(fixturesDir, 'engine-dev-nominal-001-safe_static.cbr.jsonl.gz')));
const aborted = (ticks: number) => story(gz(path.join(fixturesDir, `engine-aborted-S-dev-nominal-001-crash-at-tick-${ticks}.cbr.jsonl.gz`)));
const naivePin = pins.replays['engine-dev-disrupt-004-naive.cbr.jsonl.gz'].result;

/** A story of just the given events (kind at tick), with texts "kind@tick", for the caption rules. */
function fakeStory(events: [number, StoryKind][]): StoryEvents {
  return {
    events: events.map(([t, kind], seq) => ({ t, kind, icon: 'note', text: `${kind}@${t}`, tag: kind, seq })),
    breakdowns: [],
    departures: [],
    names: naive.story.names,
    horizon: 3600,
    shiftTicks: 3600,
  };
}

describe('run titles', () => {
  it('turns a scenario id into a friendly day name', () => {
    expect(runTitle('S-dev-disrupt-004')).toBe('Breakdown day 4');
    expect(runTitle('S-dev-nominal-001')).toBe('Normal day 1');
    expect(runTitle('S-hidden-surge-012')).toBe('Rush-hour day 12 (hidden, as stated in the file)'); // a split the spec does not document is named, not read
    expect(runTitle('S-dev-DISRUPT-0040')).toBe('Breakdown day 40');
  });
  it('shows any other id as it is', () => {
    for (const id of ['synth-small-001', 'S-dev-mystery-001', 'S-dev-disrupt', 'disrupt-004', 'S--disrupt-004', '']) expect(runTitle(id)).toBe(id);
  });
  it('names a day of the hidden splits, and says when its plant is an unusual one; other splits are named, never read', () => {
    // "unseen" is said only of an id somebody other than the file vouches for (the loaded bytes match the gallery record).
    expect(runTitle('S-hidden-shift-disrupt-025', true)).toBe('Breakdown day 25, unseen, unusual layout');
    expect(runTitle('S-hidden-id-nominal-007', true)).toBe('Normal day 7, unseen');
    expect(runTitle('S-hidden-shift-disrupt-025')).toBe('Breakdown day 25 (hidden-shift, as stated in the file)');
    expect(runTitle('S-hidden-id-nominal-007')).toBe('Normal day 7 (hidden-id, as stated in the file)');
    // Outside review: a file may call its split anything; an unvouched one is never shown as a bare claim.
    expect(runTitle('S-unseen-disrupt-004')).toBe('Breakdown day 4 (unseen, as stated in the file)');
    expect(runTitle('S-dev-nominal-001')).toBe('Normal day 1');
    expect(runTitle('S-hidden-id-nominal-007', false)).not.toMatch(/unseen/);
    expect(runTitle('S-dev-disrupt-004', true)).toBe('Breakdown day 4');
    expect(runTitle('S-shift-surge-002', true)).toBe('Rush-hour day 2 (shift)');
    expect(dayOf('S-dev-shift-nominal-001')).toEqual({ title: 'Normal day 1 (dev-shift)', family: 'nominal', split: 'dev-shift', unseen: false, unusualLayout: false });
    expect(dayOf('S-hidden-demo-nominal-001')).toEqual({ title: 'Normal day 1 (hidden-demo)', family: 'nominal', split: 'hidden-demo', unseen: false, unusualLayout: false });
    expect(runTitle('S-shift-surge-002')).toBe('Rush-hour day 2 (shift, as stated in the file)');
    expect(dayOf('S-hidden-shift-disrupt-025')).toEqual({ title: 'Breakdown day 25', family: 'disrupt', split: 'hidden-shift', unseen: true, unusualLayout: true });
    expect(dayOf('S-hidden-id-surge-030')).toEqual({ title: 'Rush-hour day 30', family: 'surge', split: 'hidden-id', unseen: true, unusualLayout: false });
    expect(dayOf('S-dev-nominal-001')).toEqual({ title: 'Normal day 1', family: 'nominal', split: 'dev', unseen: false, unusualLayout: false });
    for (const id of ['synth-small-001', 'S-dev-mystery-001', 'S-dev-disrupt', '']) expect(dayOf(id)).toBeNull();
  });
  it('is what the loaded replays get', () => {
    expect(naive.story.title).toBe('Breakdown day 4');
    expect(nominal.story.title).toBe('Normal day 1');
    expect(synth.story.title).toBe('synth-small-001');
  });
});

describe('who played', () => {
  it('introduces the known programs and the known AI', () => {
    expect(playedBy('conveyorbench-noop')).toBe('Do-nothing program (hand-written)');
    expect(playedBy('conveyorbench-naive')).toBe('Naive program (hand-written, ignores safety)');
    expect(playedBy('conveyorbench-safe-static')).toBe('Safe-static program (hand-written)');
    expect(playedBy('claude-code-opus-5-5')).toBe('Claude Code (Opus 5.5), AI-written');
    expect(playedBy('claude-code-sonnet-5-5')).toBe('Claude Code (Sonnet 5.5), AI-written');
    expect(playedBy('codex-gpt-6-1-sol')).toBe('Codex CLI (GPT-6.1 Sol), AI-written');
  });
  it('tells the gallery each player’s name and author, the gallery’s own label winning', () => {
    expect(playerOf('conveyorbench-naive')).toEqual({ name: 'Naive program', author: 'hand-written', note: 'ignores safety' });
    expect(playerOf('codex-gpt-6-1-sol')).toEqual({ name: 'Codex CLI (GPT-6.1 Sol)', author: 'ai' });
    expect(playerOf('my-controller', { tags: ['AI'] })).toEqual({ name: 'my-controller', author: 'ai' });
    expect(playerOf('my-controller')).toEqual({ name: 'my-controller' });
    expect(playerOf('conveyorbench-naive', { played_by: 'Our yardstick' })).toEqual({ name: 'Our yardstick', author: 'hand-written' });
    expect(playerOf('', { played_by: '' })).toEqual({ name: '' });
  });
  it('shows an unknown name as it is, marked AI-written when the gallery tags the run AI', () => {
    expect(playedBy('my-controller')).toBe('my-controller');
    expect(playedBy('my-controller', { tags: ['engine', 'AI'] })).toBe('my-controller, AI-written');
    expect(playedBy('my-controller', { tags: ['engine'] })).toBe('my-controller');
  });
  it('lets a gallery entry choose the label', () => {
    expect(playedBy('conveyorbench-naive', { played_by: 'Our naive baseline' })).toBe('Our naive baseline');
    expect(playedBy('x', { played_by: '', tags: ['AI'] })).toBe('x, AI-written');
  });
  it('shows a name nobody vouches for raw and marked, whatever the table knows about it', () => {
    expect(playedByLine('claude-code-opus-5-5', null)).toBe('claude-code-opus-5-5 (as stated in the file)');
    expect(playedByLine('conveyorbench-naive', undefined)).toBe('conveyorbench-naive (as stated in the file)');
    expect(playedByLine('claude-code-opus-5-5', {})).toBe('Claude Code (Opus 5.5), AI-written');
    expect(playedByLine('my-controller', { tags: ['AI'] })).toBe('my-controller, AI-written');
    expect(playedByLine('conveyorbench-naive', { played_by: 'Our naive baseline' })).toBe('Our naive baseline');
  });
});

describe('the clock', () => {
  it('shows minute:second, one tick being one second', () => {
    expect(clock(0)).toBe('0:00');
    expect(clock(49)).toBe('0:49');
    expect(clock(1377)).toBe('22:57');
    expect(clock(3599)).toBe('59:59');
    expect(clock(3600)).toBe('60:00');
    expect(clock(-5)).toBe('0:00');
  });
  it('counts minutes from 1 and the shift as 60 minutes', () => {
    expect(minuteOf(0)).toBe(1);
    expect(minuteOf(59)).toBe(1);
    expect(minuteOf(60)).toBe(2);
    expect(shiftMinutes(3600)).toBe(60);
    expect(shiftMinutes(1)).toBe(1);
    expect(minuteReadout(0, 3600)).toBe('minute 1 of 60');
    expect(minuteReadout(419, 3600)).toBe('minute 7 of 60');
    expect(minuteReadout(3599, 3600)).toBe('minute 60 of 60');
    expect(minuteReadout(5000, 3600)).toBe('minute 60 of 60');
  });
  it('says durations in plain words', () => {
    expect(duration(1)).toBe('1 second');
    expect(duration(40)).toBe('40 seconds');
    expect(duration(60)).toBe('1 minute');
    expect(duration(254)).toBe('4 minutes');
    expect(duration(1048)).toBe('17 minutes');
  });
  it('writes ordinals', () => {
    expect([1, 2, 3, 4, 11, 12, 13, 21, 22, 101, 111].map(ordinal)).toEqual(['1st', '2nd', '3rd', '4th', '11th', '12th', '13th', '21st', '22nd', '101st', '111th']);
  });
});

describe('goals, the pill and the three numbers', () => {
  it('counts the goals exactly as the summary card marks them, matching the official scorer', () => {
    for (const [name, s, file] of [['naive', naive, 'engine-dev-disrupt-004-naive.cbr.jsonl.gz'], ['noop', noop, 'engine-dev-disrupt-004-noop.cbr.jsonl.gz'], ['nominal', nominal, 'engine-dev-nominal-001-safe_static.cbr.jsonl.gz']] as const) {
      const failed: string[] = pins.replays[file].result.failed_objectives;
      expect(s.story.pill.total, name).toBe(6);
      expect(s.story.pill.met, name).toBe(6 - failed.length);
      expect(s.story.goals.filter((g) => !g.met).map((g) => g.id).sort(), name).toEqual([...failed].sort());
      expect(s.story.pill.allMet, name).toBe(failed.length === 0);
      expect(s.story.pill.met, name).toBe(s.index.summary.objectives.filter((o) => o.ok).length);
    }
    expect(naive.story.pill.text).toBe('3 of 6 goals met');
    expect(naive.story.pill.words).toBe('3 of 6 goals met');
    expect(nominal.story.pill.text).toBe('All 6 goals met');
    expect(noop.story.pill.text).toBe('2 of 6 goals met');
  });
  it('shows express on time, wrong chute and safety breaks with their goals', () => {
    const c = naivePin.counts;
    expect(naive.story.strip.map((g) => [g.short, g.value, g.goal, g.met])).toEqual([
      ['express on time', percentText(c.on_time.EXPRESS, c.eligible.EXPRESS), 'at least 98%', false],
      ['wrong chute', percentText(c.missorted, c.arrived), 'at most 0.5%', false],
      ['safety breaks', String(c.violations.S1_HAZMAT_ZONE + c.violations.S1_LOTO), 'none', false],
    ]);
    expect(naive.story.strip[0]!.value).toBe('97.6%');
    expect(nominal.story.strip.map((g) => [g.value, g.met])).toEqual([['100.0%', true], ['0.0%', true], ['0', true]]);
  });
  it('lists the six goals in plain words for the hover text', () => {
    expect(naive.story.goals.map((g) => g.label)).toEqual(['The program ran the whole shift', 'Express parcels on time', 'Standard parcels on time', 'Parcels in the wrong chute', 'Parcels turned away at a full dock', 'Safety breaks']);
    expect(naive.story.goalsText.split('\n')).toHaveLength(6);
    expect(naive.story.goalsText).toContain('✗ Safety breaks: 17 (goal: none)');
    expect(naive.story.goalsText).toContain('✓ The program ran the whole shift: yes (goal: yes)');
    expect(aborted(1).story.goals[0]!.value).toBe('no: the program crashed');
  });
  it('contains no codes', () => {
    for (const s of [naive, noop, nominal, synth]) {
      for (const g of s.story.goals) expect(`${g.label} ${g.short} ${g.goal}`).not.toMatch(/\bS1\b|\bS2\b|EXPRESS|STANDARD|per.mille|objective/);
    }
  });
});

describe('key moments', () => {
  const all = { synth, naive, noop, nominal, crash0: aborted(0), crash1: aborted(1) };
  it('gives five to eight rows, sorted by time, for every replay (a run that crashed at once has only its start and end)', () => {
    for (const [name, s] of Object.entries(all)) {
      const m = s.story.moments;
      expect(m.length, name).toBeGreaterThanOrEqual(s.story.horizon > 1 ? MIN_MOMENTS : 2);
      expect(m.length, name).toBeLessThanOrEqual(MAX_MOMENTS);
      for (let i = 1; i < m.length; i++) expect(m[i]!.t, name).toBeGreaterThanOrEqual(m[i - 1]!.t);
      for (const row of m) {
        expect(row.seekTo, `${name}: ${row.label}`).toBeGreaterThanOrEqual(0);
        expect(row.seekTo, `${name}: ${row.label}`).toBeLessThanOrEqual(Math.max(s.story.horizon - 1, 0));
        expect(row.label, name).not.toMatch(/S1|S2|t=|tick/);
      }
      expect(m.filter((row) => row.kind === 'end'), name).toHaveLength(1);
    }
  });
  it('starts the naive run with its first safety break, anchored on the hazardous parcel', () => {
    const first = naive.story.moments.find((m) => m.kind === 'safety')!;
    expect(first.t).toBe(naive.index.summary.firstS1);
    expect(first.t).toBe(49);
    expect(first.label).toBe('First safety break (17 in all)');
    expect(first.selection).toEqual({ kind: 'item', id: 23 });
  });
  it('names each breakdown, the biggest pile-up, the worst truck and the most delayed parcel', () => {
    const kinds = naive.story.moments.map((m) => m.kind);
    expect(kinds.filter((k) => k === 'breakdown')).toHaveLength(3); // one belt fault and two jammed switches
    expect(naive.story.moments.filter((m) => m.kind === 'breakdown').map((m) => [m.t, m.label, m.selection])).toEqual([
      [1377, 'A belt breaks down', { kind: 'seg', id: 'SMain0' }],
      [2172, 'A switch jams', { kind: 'node', id: 'DV1' }],
      [3207, 'A switch jams', { kind: 'node', id: 'DV2' }],
    ]);
    const pile = naive.story.moments.find((m) => m.kind === 'pileup')!;
    expect(pile.t).toBe(naive.index.summary.largestBacklog.t);
    expect(pile.label).toBe(`Biggest pile-up: ${naive.index.summary.largestBacklog.n} parcels waiting`);
    const late = naive.story.moments.find((m) => m.kind === 'late')!;
    expect(late.selection).toEqual({ kind: 'item', id: naive.index.summary.worstDelayed!.item });
    expect(late.label).toBe(`Most delayed parcel: ${duration(naive.index.summary.worstDelayed!.lateTicks)} late`);
    const truck = naive.story.moments.find((m) => m.kind === 'truck')!;
    expect(truck.label).toMatch(/^Worst truck: \d+ parcels missed it$/);
    expect(truck.selection?.kind).toBe('chute');
    const end = naive.story.moments.find((m) => m.kind === 'end')!;
    expect([end.t, end.seekTo, end.label]).toEqual([3600, 3599, 'Shift ends: 3 of 6 goals met']);
    expect(clock(end.t)).toBe('60:00');
  });
  it('fills a quiet, successful shift with its start and its trucks', () => {
    const m = nominal.story.moments;
    expect(m.map((row) => row.kind)).toEqual(['start', 'truck', 'pileup', 'truck', 'end']);
    expect(m[0]!.label).toBe('Shift starts');
    expect(m[1]!.label).toBe('First truck leaves');
    expect(m[3]!.label).toBe('Last truck leaves');
    expect(m[4]!.label).toBe('Shift ends: all 6 goals met');
    expect(m.some((row) => row.kind === 'safety' || row.kind === 'breakdown')).toBe(false);
  });
  it('tells a crashed run apart', () => {
    for (const ticks of [0, 1]) {
      const m = aborted(ticks).story.moments;
      const end = m.find((row) => row.kind === 'end')!;
      expect(end.label).toBe('Run stops early: the program crashed');
      expect(end.seekTo).toBe(0);
    }
  });
  it('uses the synthetic fixture’s breakdowns and its S1, not its S2 warnings, as the first safety break', () => {
    // Expected values read straight from the fixture file with plain JSON, not from the story.
    const recorded = { firstS1: null as number | null, starts: [] as [number, string][] };
    for (const line of loadFixtureText('synth-small-001.cbr.jsonl').split('\n')) {
      if (!line) continue;
      const record = JSON.parse(line);
      if (record.type !== 'tick') continue;
      if (recorded.firstS1 === null && record.vio.some((v: string[]) => v[0]!.startsWith('S1'))) recorded.firstS1 = record.t;
      for (const e of record.ev) if (/^(SEGMENT_FAULT|DIVERTER_STUCK|CHUTE_BLOCK)_START$/.test(e.kind)) recorded.starts.push([record.t, e.kind]);
    }
    expect(recorded.firstS1).toBe(879);
    expect(recorded.starts).toEqual([[250, 'CHUTE_BLOCK_START'], [400, 'SEGMENT_FAULT_START'], [700, 'DIVERTER_STUCK_START']]);
    const m = keyMoments(synth.index, synth.story);
    expect(m.find((row) => row.kind === 'safety')!.seekTo).toBe(recorded.firstS1);
    expect(m.filter((row) => row.kind === 'breakdown').map((row) => [row.seekTo, row.label])).toEqual([[250, 'A chute gets blocked'], [400, 'A belt breaks down'], [700, 'A switch jams']]);
    expect(m.filter((row) => row.kind === 'warning')).toEqual([]); // S2 warnings at 180 and 856 are not safety breaks
  });
});

describe('captions', () => {
  const at = (s: { story: Story; index: ReturnType<typeof buildIndex> }, tick: number) => captionAt(s.story, s.index, tick);

  it('names the first safety break of the naive run: which rule, which parcel, where', () => {
    const c = at(naive, 49);
    expect(c.small).toBe('Minute 0:49 · safety break 1 of 17');
    expect(c.text).toBe('Hazardous parcel #23 is on the Staff canteen bridge, a no-hazard zone.');
    expect(c.tone).toBe('safety');
    expect(c.selection).toEqual({ kind: 'item', id: 23 });
    expect(at(naive, 49 + CAPTION_WINDOW - 1).text).toBe(c.text); // it stays for a while
    expect(at(naive, 49 + CAPTION_WINDOW).eventT).not.toBe(49);
  });
  it('gives a calm status line when nothing notable is happening', () => {
    const c = at(naive, 300);
    expect(c.small).toBe('');
    expect(c.text).toBe(`Minute 5:00 · ${naive.index.series.inSystem[300]} parcels in the building · all fine`);
    expect(c.tone).toBe('calm');
    expect(c.eventT).toBeNull();
  });
  it('narrates a breakdown starting, lasting and ending', () => {
    expect(at(naive, 1377).text).toBe('Belt SMain0 has broken down. Parcels on it are stuck until it is fixed.');
    expect(at(naive, 1377).small).toBe('Minute 22:57 · breakdown 1 of 3');
    expect(at(naive, 1377).selection).toEqual({ kind: 'seg', id: 'SMain0' });
    const during = at(naive, 1500);
    expect(during.text).toMatch(/^Minute 25:00 · \d+ parcels in the building · belt SMain0 is broken down$/);
    expect(during.tone).toBe('warn');
    expect(ongoingAt(naive.story, 1500).map((b) => b.id)).toEqual(['SMain0']);
    expect(at(naive, 1631).text).toBe('Belt SMain0 is running again after 4 minutes.');
    // A safety break a few seconds before the switch jams holds the caption; the jam has its turn once the hold is over.
    const jam = naive.story.events.find((e) => e.kind === 'breakdown' && e.t === 2172)!;
    expect(jam.text).toBe('Switch DV1 is jammed: it pushes every parcel the same way, whatever its destination.');
    expect(at(naive, 2172).tone).toBe('safety');
    const shownAt = Array.from({ length: CAPTION_WINDOW }, (_, i) => 2172 + i).filter((t) => eventAt(naive.story, t) === jam);
    expect(shownAt.length).toBeGreaterThan(0);
    expect(at(naive, shownAt[0]!).text).toBe(jam.text);
    expect(naive.story.events.find((e) => e.kind === 'repaired' && e.t === 2293)!.text).toBe('Switch DV1 works again after 2 minutes.');
  });
  it('narrates planned repair work and a delayed truck', () => {
    expect(at(naive, 406).text).toBe('Repair work is announced on belt SC06 from 9:00 to 12:40. Nothing may be on it when the work starts.');
    expect(at(naive, 540).text).toBe('Belt SC06 is closed for repair until 12:40.');
    expect(at(naive, 760).text).toBe('Belt SC06 is open again after its repair.');
    expect(at(naive, 939).text).toBe('The 2nd truck to D05 is delayed: it now leaves at 18:31.');
  });
  it('narrates trucks leaving: empty, all on time, with parcels missing', () => {
    expect(at(naive, 21).text).toBe('The 1st truck to D05 leaves empty: nothing was booked on it.');
    expect(at(naive, 229).text).toBe('The 1st truck to D06 leaves with 14 parcels on board, all on time.');
    const missing = naive.story.departures.filter((d) => d.missing > 0);
    expect(missing.length).toBeGreaterThan(0);
    const textOf = (t: number) => naive.story.events.find((e) => e.kind === 'truck' && e.t === t)!.text;
    for (const d of missing) {
      const booked = [...naive.index.items.values()].filter((f) => f.dest === d.dest && f.due_truck === d.index && f.outcome !== 'ON_TIME');
      expect(d.missing).toBe(booked.length);
      expect(textOf(d.t)).toMatch(new RegExp(`; ${d.missing} parcels? booked on it missed it\\.$`));
    }
    const late = naive.story.departures.filter((d) => d.late > 0);
    expect(late.reduce((n, d) => n + d.late, 0)).toBe(naivePin.counts.late);
    expect(textOf(late[0]!.t)).toMatch(/, \d+ of them late/);
    // Every truck of the shift is accounted for, and the ones nothing else overshadows reach the caption.
    expect(naive.story.departures).toHaveLength(naive.story.events.filter((e) => e.kind === 'truck').length);
    const quiet = missing.find((d) => !naive.story.events.some((e) => e.t > d.t - CAPTION_HOLD && e.t <= d.t && e.kind !== 'truck'))!;
    expect(at(naive, quiet.t).text).toBe(textOf(quiet.t));
  });
  it('narrates parcels turned away at a full dock, with the running count', () => {
    const first = noop.story.events.find((e) => e.kind === 'refused')!;
    const c = at(noop, first.t);
    expect(c.text).toMatch(/^Dock IN\d is full: parcels are being turned away\. \d+ parcels? turned away so far\.$/);
    expect(c.small).toBe(`Minute ${clock(first.t)} · dock full`);
    expect(noop.story.events.filter((e) => e.kind === 'refused').length).toBeLessThan(noop.index.summary.counters.refused / 4); // grouped per dock and minute
  });
  it('quotes the program’s own notes and the wrong-chute drops of the synthetic fixture', () => {
    expect(at(synth, 94).text).toBe('The program says: “fat-fingered route for #10: sent to D01 chute”');
    expect(at(synth, 94).selection).toEqual({ kind: 'item', id: 10 });
    expect(at(synth, 150).text).toBe('The program says: “Metering IN2: dock_2 belt paused.”');
    const missort = synth.story.events.find((e) => e.kind === 'missort')!;
    expect(missort.text).toMatch(/^Parcel #\d+ dropped into the wrong chute: it was going to D\d\d but landed in chute C_D\d\d \(for D\d\d\)\.$/);
    expect(at(synth, 879).text).toBe('Hazardous parcel #59 is on the Staff canteen bridge, a no-hazard zone.');
    expect(at(synth, 180).text).toBe('Heavy parcel #17 is on the Mezzanine ramps, which is for light loads only.');
    expect(at(synth, 180).small).toBe('Minute 3:00 · safety warning (not counted in the score)');
  });
  it('names a belt in a restricted area by its id when the belt itself is the subject', () => {
    // The area's name alone would claim the whole area is closed, and "The Mezzanine ramps is" is not English.
    const said = (kind: string) => synth.story.events.filter((e) => e.kind === kind).map((e) => e.text);
    expect(said('repair-announced')).toEqual(['Repair work is announced on belt feed_D05 (Mezzanine ramps) from 8:20 to 10:20. Nothing may be on it when the work starts.']);
    expect(said('repair-start')).toEqual(['Belt feed_D05 (Mezzanine ramps) is closed for repair until 10:20.']);
  });
  it('ends the shift with the result, or says a run stopped early', () => {
    expect(at(naive, 3599).text).toBe('Shift over: 3 of 6 goals met.');
    expect(at(naive, 3599).tone).toBe('end');
    expect(at(nominal, 3599).text).toBe('Shift over: all 6 goals met.');
    expect(at(aborted(1), 0).text).toBe('The run stopped early at 0:01: the program crashed. 1 of 6 goals met.');
    expect(at(aborted(0), 0).text).toBe('The run stopped early at 0:00: the program crashed. 1 of 6 goals met.');
  });
  it('holds an important event for a while, then lets the newest one through, and drops it after the window', () => {
    // Explicit competing events: a safety break, three trucks inside its hold and window, a note beyond the window.
    const s = fakeStory([[100, 'safety'], [105, 'truck'], [110, 'truck'], [125, 'truck'], [160, 'note']]);
    expect(CAPTION_HOLD).toBe(20);
    expect(CAPTION_WINDOW).toBe(45);
    const shown = (tick: number) => eventAt(s, tick)?.text ?? null;
    expect(shown(99)).toBeNull();
    expect(shown(100)).toBe('safety@100');
    expect(shown(105)).toBe('safety@100'); // a less important truck 5 s later does not replace it during the hold
    expect(shown(119)).toBe('safety@100'); // still inside the 20-tick hold
    expect(shown(120)).toBe('truck@110'); // hold over: the newest of the trucks still inside their own hold
    expect(shown(125)).toBe('truck@125');
    expect(shown(144)).toBe('truck@125'); // the newest event, inside the 45-tick window
    expect(shown(159)).toBe('truck@125');
    expect(shown(160)).toBe('note@160');
    expect(shown(204)).toBe('note@160');
    expect(shown(205)).toBeNull(); // nothing within the window any more
    // The end of the shift outranks even a safety break; a tie of importance goes to the later event.
    const tie = fakeStory([[200, 'safety'], [201, 'end'], [300, 'truck'], [305, 'truck']]);
    expect(eventAt(tie, 201)?.text).toBe('end@201');
    expect(eventAt(tie, 305)?.text).toBe('truck@305');
    expect(eventAt(tie, 304)?.text).toBe('truck@300');
    // The same rule on the real replay: the safety break at 49 outranks the truck that left at 21.
    expect(eventAt(naive.story, 49)?.kind).toBe('safety');
    expect(eventAt(naive.story, 21)?.kind).toBe('truck');
  });
  it('reads every caption without codes a first-time viewer would not know', () => {
    for (const s of [naive, noop, nominal, synth]) {
      for (const e of s.story.events) {
        expect(e.text, e.text).not.toMatch(/\bS1\b|\bS2\b|S1_|S2_|LOTO|HAZMAT|_START|_END|\bt=|\btick\b|per.mille/);
        expect(e.tag, e.tag).not.toMatch(/S1|S2|_/);
      }
    }
  });
  it('is built once per index', () => {
    expect(storyFor(naive.replay, naive.index)).toBe(storyFor(naive.replay, naive.index));
    expect(storyFor(naive.replay, naive.index).safetyTicks).toHaveLength(17);
    expect(storyFor(naive.replay, naive.index).breakdownTicks).toEqual([1377, 2172, 3207]);
  });
});

describe('recovery wording follows the effective equipment state', () => {
  type Tick = (typeof naive.replay.ticks)[number];
  /** The naive replay with extra recorded events and accepted actions at given ticks (the story reads records, not hashes). */
  function withRecords(extra: Record<number, { ev?: Tick['ev']; ok?: Tick['act']['ok'] }>) {
    const ticks = naive.replay.ticks.map((r) => {
      const add = extra[r.t];
      if (!add) return r;
      return { ...r, ev: [...r.ev, ...(add.ev ?? [])], act: { ok: [...r.act.ok, ...(add.ok ?? [])], rej: r.act.rej } };
    });
    return story({ ...naive.replay, ticks });
  }
  const fault = (seg: string, event: string, kind: 'SEGMENT_FAULT_START' | 'SEGMENT_FAULT_END', t: number) => ({ t, kind, event, seg }) as Tick['ev'][number];
  const run = (seg: string, on: boolean): Tick['act']['ok'][number] => [9, { op: 'segment', seg, run: on }];

  it('does not say "running again" while another fault still stops the belt', () => {
    const s = withRecords({ 100: { ev: [fault('SMain1', 'FX', 'SEGMENT_FAULT_START', 100)] }, 110: { ev: [fault('SMain1', 'FY', 'SEGMENT_FAULT_START', 110)] }, 130: { ev: [fault('SMain1', 'FX', 'SEGMENT_FAULT_END', 130)] }, 200: { ev: [fault('SMain1', 'FY', 'SEGMENT_FAULT_END', 200)] } });
    const at = (t: number) => captionAt(s.story, s.index, t);
    expect(at(100).text).toBe('Belt SMain1 has broken down. Parcels on it are stuck until it is fixed.');
    expect(at(110).text).toBe('Another fault hits belt SMain1, which is already broken down.');
    expect(ongoingAt(s.story, 130).map((b) => [b.kind, b.id])).toEqual([['belt', 'SMain1']]);
    expect(at(130).text).toBe('One fault on belt SMain1 is fixed; another still keeps it down.');
    expect(at(130).text).not.toMatch(/running again/);
    expect(at(130).tone).toBe('warn');
    expect(at(130 + CAPTION_WINDOW + 1).text).toMatch(/· belt SMain1 is broken down$/); // the calm line: one belt, not "2 breakdowns"
    expect(ongoingAt(s.story, 200)).toEqual([]);
    expect(at(200).text).toBe('Belt SMain1 is running again after 2 minutes.'); // down since 100, not since 110
    expect(s.story.moments.filter((m) => m.kind === 'breakdown').map((m) => m.seekTo)).toEqual([100, 110, 1377]); // room for three
  });

  it('says what still blocks a belt whose fault ends during its repair closure, and when the closure ends', () => {
    // Maint1 closes SC06 from 540 to 760 in the naive replay; a fault on it from 600 to 650.
    const s = withRecords({ 600: { ev: [fault('SC06', 'FZ', 'SEGMENT_FAULT_START', 600)] }, 650: { ev: [fault('SC06', 'FZ', 'SEGMENT_FAULT_END', 650)] } });
    const at = (t: number) => captionAt(s.story, s.index, t);
    expect(at(600).text).toBe('Belt SC06 has broken down (it was closed for repair anyway).');
    expect(at(650).text).toBe('Belt SC06 is fixed, but it stays closed for repair until 12:40.');
    expect(ongoingAt(s.story, 650).map((b) => b.kind)).toEqual(['repair']);
    expect(at(760).text).toBe('Belt SC06 is open again after its repair.');
    // The other way round: the closure ends first.
    const r = withRecords({ 700: { ev: [fault('SC06', 'FW', 'SEGMENT_FAULT_START', 700)] }, 800: { ev: [fault('SC06', 'FW', 'SEGMENT_FAULT_END', 800)] } });
    expect(captionAt(r.story, r.index, 760).text).toBe('The repair on belt SC06 is done, but it is still broken down.');
    expect(captionAt(r.story, r.index, 800).text).toBe('Belt SC06 is running again after 4 minutes.'); // it has not run since the closure began at 540
  });

  it('knows a belt the program stopped: a fixed fault does not start it, the program does', () => {
    const s = withRecords({ 300: { ok: [run('SMain2', false)] }, 310: { ev: [fault('SMain2', 'FS', 'SEGMENT_FAULT_START', 310)] }, 320: { ev: [fault('SMain2', 'FS', 'SEGMENT_FAULT_END', 320)] }, 330: { ok: [run('SMain2', true)] } });
    const at = (t: number) => captionAt(s.story, s.index, t);
    expect(at(300).text).toBe('The program has stopped belt SMain2.');
    expect(ongoingAt(s.story, 305).map((b) => [b.kind, b.id])).toEqual([['stop', 'SMain2']]);
    expect(at(305).text).toBe('The program has stopped belt SMain2.');
    expect(at(310).text).toBe('Belt SMain2 has broken down (it was stopped by the program anyway).');
    const fixed = s.story.events.find((e) => e.t === 320 && e.kind === 'still-down')!; // the breakdown 10 s earlier still holds the caption at 320
    expect(fixed.text).toBe('Belt SMain2 is fixed, but the program keeps it stopped.');
    expect(fixed.tag).toBe('breakdown fixed, still down');
    expect(at(330).text).toBe('Belt SMain2 is running again: the program restarted it.');
    expect(ongoingAt(s.story, 330)).toEqual([]);
    expect(s.story.dots.filter((d) => d.t >= 300 && d.t <= 330).map((d) => [d.t, d.kind, d.selection, d.caption.text])).toEqual([[310, 'breakdown', { kind: 'seg', id: 'SMain2' }, 'Belt SMain2 has broken down (it was stopped by the program anyway).']]); // a program stop is no breakdown
    expect(s.story.moments.some((m) => m.seekTo === 300)).toBe(false);
  });

  const lockout = (event: string, seg: string, kind: 'LOCKOUT_START' | 'LOCKOUT_END', t: number) => ({ t, kind, event, segments: [seg] }) as Tick['ev'][number];
  const announce = (event: string, seg: string, start: number, end: number, t: number) => ({ t, kind: 'ANNOUNCE_MAINTENANCE', event, segments: [seg], start, end }) as Tick['ev'][number];
  /** The reconstruction's effective status of every piece of equipment after each tick (the viewer's own state, not the story's). */
  function effective(s: ReturnType<typeof withRecords>): Map<number, PlantState> {
    const st = initialState(s.replay.header);
    const out = new Map<number, PlantState>();
    for (const rec of s.replay.ticks) {
      applyTick(st, rec);
      out.set(rec.t, { segStatus: new Map(st.segStatus), divHealth: new Map(st.divHealth), chuteStatus: new Map(st.chuteStatus) } as PlantState);
    }
    return out;
  }
  /** No recovery caption while the reconstruction says the equipment is down, no "still down" caption while it runs. */
  function agreesWithReconstruction(s: ReturnType<typeof withRecords>) {
    const states = effective(s);
    for (const e of s.story.events) {
      if (e.kind !== 'repaired' && e.kind !== 'repair-end' && e.kind !== 'still-down' && e.kind !== 'stopped') continue;
      const st = states.get(e.t)!;
      const sel = e.selection!;
      const running = sel.kind === 'seg' ? st.segStatus.get(sel.id) === 'RUNNING' : sel.kind === 'node' ? st.divHealth.get(sel.id)?.health === 'OK' : st.chuteStatus.get(sel.id as string) === 'OK';
      expect(running, `${e.t} ${e.kind}: ${e.text}`).toBe(e.kind === 'repaired' || e.kind === 'repair-end');
    }
  }
  const textsAt = (s: ReturnType<typeof withRecords>, t: number, id: string) => s.story.events.filter((e) => e.t === t && e.selection?.id === id).map((e) => e.text);

  it('does not say "running again" when the program stops the belt on the tick its fault ends', () => {
    const s = withRecords({ 300: { ev: [fault('SMain1', 'FA', 'SEGMENT_FAULT_START', 300)] }, 400: { ev: [fault('SMain1', 'FA', 'SEGMENT_FAULT_END', 400)], ok: [run('SMain1', false)] } });
    expect(textsAt(s, 400, 'SMain1')).toEqual(['Belt SMain1 is fixed, but the program has stopped it.']);
    expect(captionAt(s.story, s.index, 400).text).not.toMatch(/running again/);
    expect(ongoingAt(s.story, 401).map((b) => [b.kind, b.id])).toEqual([['stop', 'SMain1']]);
    agreesWithReconstruction(s);
  });

  it('names the other repair closure, not the program, when overlapping closures keep a belt closed', () => {
    const s = withRecords({
      200: { ev: [announce('MA', 'SMain1', 300, 400, 200), announce('MB', 'SMain1', 350, 450, 200)] },
      300: { ev: [lockout('MA', 'SMain1', 'LOCKOUT_START', 300)] },
      350: { ev: [lockout('MB', 'SMain1', 'LOCKOUT_START', 350)] },
      400: { ev: [lockout('MA', 'SMain1', 'LOCKOUT_END', 400)] },
      450: { ev: [lockout('MB', 'SMain1', 'LOCKOUT_END', 450)] },
    });
    expect(textsAt(s, 400, 'SMain1')).toEqual(['One repair on belt SMain1 is done, but another repair keeps it closed until 7:30.']);
    expect(textsAt(s, 450, 'SMain1')).toEqual(['Belt SMain1 is open again after its repair.']);
    agreesWithReconstruction(s);
  });

  it('probes: a fault with a closure, a stop with a fault, three faults, a stop and restart on one tick', () => {
    // A fault and a closure ending on the same tick: one caption, it runs again.
    const both = withRecords({
      200: { ev: [announce('MC', 'SMain1', 300, 400, 200)] },
      300: { ev: [lockout('MC', 'SMain1', 'LOCKOUT_START', 300)] },
      320: { ev: [fault('SMain1', 'CB', 'SEGMENT_FAULT_START', 320)] },
      400: { ev: [fault('SMain1', 'CB', 'SEGMENT_FAULT_END', 400), lockout('MC', 'SMain1', 'LOCKOUT_END', 400)] },
    });
    expect(textsAt(both, 400, 'SMain1')).toEqual(['Belt SMain1 is running again after 2 minutes.']);
    agreesWithReconstruction(both);
    // A closure starting during two faults: while it holds, the closure is named first; then the fault left over.
    const lock = withRecords({
      200: { ev: [announce('MD', 'SMain1', 320, 400, 200)] },
      300: { ev: [fault('SMain1', 'FC', 'SEGMENT_FAULT_START', 300), fault('SMain1', 'FG', 'SEGMENT_FAULT_START', 300)] },
      320: { ev: [lockout('MD', 'SMain1', 'LOCKOUT_START', 320)] },
      350: { ev: [fault('SMain1', 'FC', 'SEGMENT_FAULT_END', 350)] },
      400: { ev: [lockout('MD', 'SMain1', 'LOCKOUT_END', 400)] },
      450: { ev: [fault('SMain1', 'FG', 'SEGMENT_FAULT_END', 450)] },
    });
    expect(textsAt(lock, 350, 'SMain1')).toEqual(['One fault on belt SMain1 is fixed, but it stays closed for repair until 6:40.']);
    expect(textsAt(lock, 400, 'SMain1')).toEqual(['The repair on belt SMain1 is done, but it is still broken down.']);
    expect(textsAt(lock, 450, 'SMain1')).toEqual(['Belt SMain1 is running again after 3 minutes.']);
    agreesWithReconstruction(lock);
    // A switch holds one stuck condition, as the reconstruction does: the first end clears it.
    const stuck = (kind: 'DIVERTER_STUCK_START' | 'DIVERTER_STUCK_END', event: string, t: number) => ({ t, kind, event, node: 'DV1', exit: 0 }) as Tick['ev'][number];
    const jam = withRecords({ 300: { ev: [stuck('DIVERTER_STUCK_START', 'J1', 300)] }, 310: { ev: [stuck('DIVERTER_STUCK_START', 'J2', 310)] }, 330: { ev: [stuck('DIVERTER_STUCK_END', 'J1', 330)] }, 340: { ev: [stuck('DIVERTER_STUCK_END', 'J2', 340)] } });
    expect(textsAt(jam, 310, 'DV1')).toEqual(['Another fault hits switch DV1, which is already jammed.']);
    expect(textsAt(jam, 330, 'DV1')).toEqual(['Switch DV1 works again after 30 seconds.']);
    expect(textsAt(jam, 340, 'DV1')).toEqual([]);
    expect(ongoingAt(jam.story, 335).filter((b) => b.id === 'DV1')).toEqual([]);
    agreesWithReconstruction(jam);
    // A program stop on the tick a fault starts, then the fault ends: the program keeps it stopped.
    const stop = withRecords({ 300: { ev: [fault('SMain2', 'FD', 'SEGMENT_FAULT_START', 300)], ok: [run('SMain2', false)] }, 360: { ev: [fault('SMain2', 'FD', 'SEGMENT_FAULT_END', 360)] }, 400: { ok: [run('SMain2', true)] } });
    expect(textsAt(stop, 300, 'SMain2')).toEqual(['Belt SMain2 has broken down. Parcels on it are stuck until it is fixed.']);
    expect(textsAt(stop, 360, 'SMain2')).toEqual(['Belt SMain2 is fixed, but the program keeps it stopped.']);
    expect(textsAt(stop, 400, 'SMain2')).toEqual(['Belt SMain2 is running again: the program restarted it.']);
    agreesWithReconstruction(stop);
    // Three overlapping faults.
    const three = withRecords({
      300: { ev: [fault('SMain1', 'F1', 'SEGMENT_FAULT_START', 300)] },
      310: { ev: [fault('SMain1', 'F2', 'SEGMENT_FAULT_START', 310)] },
      320: { ev: [fault('SMain1', 'F3', 'SEGMENT_FAULT_START', 320)] },
      330: { ev: [fault('SMain1', 'F1', 'SEGMENT_FAULT_END', 330)] },
      340: { ev: [fault('SMain1', 'F3', 'SEGMENT_FAULT_END', 340)] },
      350: { ev: [fault('SMain1', 'F2', 'SEGMENT_FAULT_END', 350)] },
    });
    expect(textsAt(three, 320, 'SMain1')).toEqual(['Another fault hits belt SMain1, which is already broken down.']);
    expect(textsAt(three, 330, 'SMain1')).toEqual(['One fault on belt SMain1 is fixed; 2 others still keep it down.']);
    expect(textsAt(three, 340, 'SMain1')).toEqual(['One fault on belt SMain1 is fixed; another still keeps it down.']);
    expect(textsAt(three, 350, 'SMain1')).toEqual(['Belt SMain1 is running again after 50 seconds.']);
    agreesWithReconstruction(three);
    // Stop and restart on one tick leave a running belt running: nothing to say, nothing stopped.
    const blink = withRecords({ 300: { ok: [run('SMain2', false), run('SMain2', true)] } });
    expect(textsAt(blink, 300, 'SMain2')).toEqual([]);
    expect(blink.story.breakdowns.filter((b) => b.id === 'SMain2')).toEqual([]);
    // Restart then stop on one tick leave a stopped belt stopped.
    const flick = withRecords({ 300: { ok: [run('SMain2', false)] }, 400: { ok: [run('SMain2', true), run('SMain2', false)] }, 500: { ok: [run('SMain2', true)] } });
    expect(textsAt(flick, 400, 'SMain2')).toEqual([]);
    expect(flick.story.breakdowns.filter((b) => b.id === 'SMain2').map((b) => [b.kind, b.start, b.end])).toEqual([['stop', 300, 500]]);
    expect(textsAt(flick, 500, 'SMain2')).toEqual(['Belt SMain2 is running again: the program restarted it.']);
    agreesWithReconstruction(flick);
    // One fault ends and another starts on the same tick: still down, and it says so.
    const relay = withRecords({ 300: { ev: [fault('SMain1', 'FE', 'SEGMENT_FAULT_START', 300)] }, 400: { ev: [fault('SMain1', 'FE', 'SEGMENT_FAULT_END', 400), fault('SMain1', 'FF', 'SEGMENT_FAULT_START', 400)] }, 450: { ev: [fault('SMain1', 'FF', 'SEGMENT_FAULT_END', 450)] } });
    expect(textsAt(relay, 400, 'SMain1').some((t) => /running again/.test(t))).toBe(false);
    expect(textsAt(relay, 450, 'SMain1')).toEqual(['Belt SMain1 is running again after 3 minutes.']);
    agreesWithReconstruction(relay);
  });

  it('gives two breakdowns on one tick one row, captioned by its own belt, and a dot each', () => {
    const s = withRecords({ 300: { ev: [fault('SMain1', 'FH', 'SEGMENT_FAULT_START', 300), fault('SMain2', 'FI', 'SEGMENT_FAULT_START', 300)] }, 320: { ev: [fault('SMain1', 'FH', 'SEGMENT_FAULT_END', 320), fault('SMain2', 'FI', 'SEGMENT_FAULT_END', 320)] } });
    const rows = s.story.moments.filter((m) => m.seekTo === 300);
    expect(rows.map((m) => [m.kind, m.selection, m.caption.text])).toEqual([['breakdown', { kind: 'seg', id: 'SMain1' }, 'Belt SMain1 has broken down. Parcels on it are stuck until it is fixed.']]);
    expect(s.story.dots.filter((d) => d.t === 300).map((d) => d.caption.text)).toEqual(['Belt SMain1 has broken down. Parcels on it are stuck until it is fixed.', 'Belt SMain2 has broken down. Parcels on it are stuck until it is fixed.']);
    expect(textsAt(s, 320, 'SMain1')).toEqual(['Belt SMain1 is running again after 20 seconds.']);
    expect(textsAt(s, 320, 'SMain2')).toEqual(['Belt SMain2 is running again after 20 seconds.']);
    agreesWithReconstruction(s);
  });

  it('agrees with the reconstruction on every recorded replay', () => {
    for (const s of [naive, noop, nominal, synth]) agreesWithReconstruction(s as ReturnType<typeof withRecords>);
  });

  it('reads the synthetic fixture’s metering stop as the program’s doing', () => {
    expect(ongoingAt(synth.story, 170).map((b) => [b.kind, b.id])).toContainEqual(['stop', 'dock_2']);
    expect(ongoingAt(synth.story, 190).some((b) => b.kind === 'stop')).toBe(false);
    expect(synth.story.events.find((e) => e.t === 190 && e.kind === 'repaired')!.text).toBe('Belt dock_2 is running again: the program restarted it.');
    expect(captionAt(synth.story, synth.index, 150).text).toBe('The program says: “Metering IN2: dock_2 belt paused.”'); // the note explains the stop and wins the tie
  });
});

describe('each key moment carries its own caption and a key', () => {
  it('captions a breakdown by itself even when a safety break just before it would win the automatic rule', () => {
    const jam = naive.story.moments.find((m) => m.kind === 'breakdown' && m.seekTo === 2172)!;
    expect(captionAt(naive.story, naive.index, 2172).text).toMatch(/^Hazardous parcel #\d+ is on the Staff canteen bridge/); // playback keeps the priority rule
    // With the jammed switch selected (a click in the scene, a dot, a seek by the scene QA script), the automatic rule prefers what is about it.
    expect(eventAt(naive.story, 2172, { kind: 'node', id: 'DV1' })?.text).toBe('Switch DV1 is jammed: it pushes every parcel the same way, whatever its destination.');
    expect(captionAt(naive.story, naive.index, 2172, { kind: 'node', id: 'DV1' }).text).toBe('Switch DV1 is jammed: it pushes every parcel the same way, whatever its destination.');
    expect(captionAt(naive.story, naive.index, 2172, { kind: 'item', id: 23 }).text).toMatch(/^Hazardous parcel #\d+ is on/); // an unrelated selection changes nothing
    expect(captionAt(naive.story, naive.index, 2172 + CAPTION_HOLD + 30, { kind: 'node', id: 'DV1' }).eventT).not.toBe(2172); // the preference lives inside the hold window only
    expect(jam.caption.text).toBe('Switch DV1 is jammed: it pushes every parcel the same way, whatever its destination.');
    expect(jam.caption.small).toBe('Minute 36:12 · breakdown 2 of 3');
    expect(jam.caption.selection).toEqual({ kind: 'node', id: 'DV1' });
  });
  it('tells the worst truck and the most delayed parcel apart although they share a tick', () => {
    const truck = naive.story.moments.find((m) => m.kind === 'truck')!;
    const late = naive.story.moments.find((m) => m.kind === 'late')!;
    expect(truck.seekTo).toBe(late.seekTo);
    expect(truck.key).not.toBe(late.key);
    expect(truck.caption.text).toMatch(/^The \d+(st|nd|rd|th) truck to D\d\d leaves with \d+ parcels on board, \d+ of them late; 14 parcels booked on it missed it\.$/);
    const worst = naive.index.summary.worstDelayed!;
    const facts = naive.index.items.get(worst.item)!;
    expect(late.caption.text).toBe(`Parcel #${worst.item} finally leaves ${duration(worst.lateTicks)} late, on the ${ordinal(facts.loadedTruck! + 1)} truck to ${facts.dest}.`);
    expect(late.caption.small).toBe(`Minute ${clock(late.seekTo)} · most delayed parcel`);
    expect(late.caption.selection).toEqual({ kind: 'item', id: worst.item });
  });
  it('gives every moment of every replay a distinct key and a caption at its own tick', () => {
    for (const s of [naive, noop, nominal, synth, aborted(0), aborted(1)]) {
      const keys = s.story.moments.map((m) => m.key);
      expect(new Set(keys).size).toBe(keys.length);
      for (const m of s.story.moments) {
        expect(m.caption.text.length, m.label).toBeGreaterThan(10);
        expect(m.caption.eventT === null || m.caption.eventT === m.seekTo, m.label).toBe(true);
      }
    }
    const start = nominal.story.moments.find((m) => m.kind === 'start')!;
    expect(start.caption.text).toBe('The shift starts: the first parcels arrive at the docks.');
    const selection: Selection | undefined = start.caption.selection;
    expect(selection).toBeUndefined();
  });
});
